# SPDX-License-Identifier: AGPL-3.0-only
"""Device-local Yandex Music downloads. Only completed audio is published."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sqlite3
import stat
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
import mutagen
from mutagen.aac import AAC
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4
from yandex_music.exceptions import BadRequestError, NetworkError, NotFoundError, UnauthorizedError

from core import track_key
from local_library import LocalFileUnavailable


QUALITY = {'low': (64, 'aac'), 'high': (320, 'mp3')}
CODECS = {'mp3': 'mp3', 'aac': 'aac', 'he-aac': 'aac', 'heaac': 'aac', 'aac-he': 'aac'}


@dataclass(frozen=True)
class AudioVariant:
    url: str
    codec: str
    bitrate: int


class AudioUnavailable(ValueError):
    """The catalog has no full playable version of this track."""


def select_audio(values, quality):
    target, preferred = QUALITY[quality]
    candidates = [value for value in values
                  if value.codec in CODECS and isinstance(value.bitrate_in_kbps, int)
                  and value.bitrate_in_kbps > 0 and not getattr(value, 'preview', False)]
    if not candidates:
        raise AudioUnavailable('Яндекс не вернул доступный поток для этого трека.')
    return min(candidates, key=lambda value: (
        abs(value.bitrate_in_kbps - target), value.bitrate_in_kbps > target,
        CODECS[value.codec] != preferred,
    ))


def target_key(kind, id_, owner=''):
    id_, owner = str(id_), str(owner or '')
    if kind not in ('track', 'album', 'playlist') or not re.fullmatch(r'[0-9]{1,32}', id_):
        raise ValueError('Некорректный ID загрузки.')
    if kind == 'playlist' and not re.fullmatch(r'[0-9]{1,32}', owner):
        raise ValueError('Нужен ID владельца плейлиста.')
    return f'{kind}:{owner if kind == "playlist" else ""}:{id_}'


class Downloads:
    def __init__(self, directory, changed):
        self.directory = directory / 'downloads'
        self.directory.mkdir(exist_ok=True)
        self.db = sqlite3.connect(self.directory / 'catalog.sqlite')
        self.db.row_factory = sqlite3.Row
        self.changed = changed
        self.active = None
        self.wake = asyncio.Event()
        self.cover_url = lambda _: None
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tracks(
                id TEXT PRIMARY KEY, data TEXT NOT NULL, pinned INTEGER NOT NULL DEFAULT 0,
                request TEXT, account TEXT, quality TEXT, error TEXT, file TEXT, codec TEXT,
                bitrate INTEGER, bytes INTEGER, cover TEXT, saved REAL
            );
            CREATE TABLE IF NOT EXISTS groups(
                key TEXT PRIMARY KEY, title TEXT NOT NULL, art TEXT, cover TEXT,
                account TEXT NOT NULL, created REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS members(
                key TEXT NOT NULL REFERENCES groups(key) ON DELETE CASCADE,
                position INTEGER NOT NULL, track TEXT NOT NULL REFERENCES tracks(id),
                PRIMARY KEY(key, position)
            );
            CREATE INDEX IF NOT EXISTS members_track ON members(track);
        """)
        with self.db:
            self.db.execute("UPDATE settings SET value='low' WHERE key='quality' AND value='medium'")
            self.db.execute("UPDATE tracks SET quality='low' WHERE quality='medium'")
            for row in self.db.execute('SELECT id,file,bytes FROM tracks WHERE file IS NOT NULL').fetchall():
                if not self._present(row):
                    self.db.execute("UPDATE tracks SET file=NULL, error='Аудиофайл отсутствует.' WHERE id=?", (row['id'],))
        self._clean_files()

    @property
    def quality(self):
        row = self.db.execute("SELECT value FROM settings WHERE key='quality'").fetchone()
        return row[0] if row and row[0] in QUALITY else 'high'

    def set_quality(self, value):
        if not isinstance(value, str) or value not in QUALITY:
            raise ValueError('Неизвестное качество аудио.')
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES('quality',?)", (value,))

    def _row(self, id_):
        return self.db.execute('SELECT * FROM tracks WHERE id=?', (track_key(id_),)).fetchone()

    def _present(self, row):
        if not row or not row['file']:
            return False
        try:
            info = (self.directory / row['file']).stat()
            return stat.S_ISREG(info.st_mode) and info.st_size == row['bytes'] > 0
        except OSError:
            return False

    def has(self, id_):
        return self._present(self._row(id_))

    def path(self, id_):
        row = self._row(id_)
        if not self._present(row):
            raise LocalFileUnavailable('Скачанный аудиофайл отсутствует.')
        return self.directory / row['file']

    def cover_path(self, name):
        if re.fullmatch(r'[a-f0-9]{64}\.(jpg|png|webp)', name):
            return self.directory / name
        raise LocalFileUnavailable('Скачанная обложка отсутствует.')

    def _track(self, row):
        ready = self._present(row)
        status = ('ready' if ready else 'downloading' if row['request'] and row['request'] == self.active
                  else 'queued' if row['request'] else 'failed' if row['error'] or row['file'] else 'missing')
        return {**json.loads(row['data']), 'cover': self.cover_url(row['cover']) if row['cover'] else None,
                'downloaded': ready, 'downloadStatus': status, 'downloadError': row['error'],
                'codec': row['codec'] if ready else None, 'bitrate': row['bitrate'] if ready else None,
                'bytes': row['bytes'] if ready else 0}

    def cached(self, id_):
        row = self._row(id_)
        return self._track(row) if self._present(row) else None

    def pin(self, id_):
        row = self._row(id_)
        if not self._present(row):
            return None
        if not row['pinned']:
            with self.db:
                self.db.execute('UPDATE tracks SET pinned=1 WHERE id=?', (row['id'],))
            self.notify()
        return self._track(row)

    def summary(self):
        total, size, queued = self.db.execute(
            'SELECT COUNT(file), COALESCE(SUM(CASE WHEN file IS NOT NULL THEN bytes END),0), COUNT(request) FROM tracks'
        ).fetchone()
        return {'total': total, 'bytes': size, 'queued': queued}

    def notify(self):
        self.changed(self.summary())

    def _members(self, key):
        return self.db.execute('SELECT t.* FROM members m JOIN tracks t ON t.id=m.track WHERE m.key=? ORDER BY m.position', (key,))

    def _group(self, row, tracks):
        kind, owner, id_ = row['key'].split(':')
        total = len(tracks)
        ready = sum(item['downloaded'] for item in tracks)
        active = any(item['downloadStatus'] in ('queued', 'downloading') for item in tracks)
        cover = self.cover_url(row['cover']) if row['cover'] else next((t['cover'] for t in tracks if t['cover']), None)
        return {'type': kind, 'id': id_, 'owner': owner or None, 'title': row['title'], 'cover': cover,
                'total': total, 'downloadedCount': ready,
                'downloadStatus': 'ready' if ready == total else 'downloading' if active else 'partial'}

    def detail(self, key):
        row = self.db.execute('SELECT * FROM groups WHERE key=?', (key,)).fetchone()
        if not row:
            return None
        tracks = [self._track(track) for track in self._members(key)]
        return {**self._group(row, tracks), 'tracks': tracks}

    def _tracks(self):
        return self.db.execute('SELECT * FROM tracks WHERE file IS NOT NULL ORDER BY saved DESC, id')

    def browse(self, kind, offset, limit):
        if kind == 'tracks':
            values = [self._track(row) for row in self._tracks() if self._present(row)]
            return {'cards': [], 'tracks': values[offset:offset+limit], 'total': len(values)}
        if kind not in ('albums', 'playlists'):
            raise ValueError('Неизвестный раздел загрузок.')
        pattern = kind[:-1] + ':%'
        total = self.db.execute('SELECT COUNT(*) FROM groups WHERE key LIKE ?', (pattern,)).fetchone()[0]
        rows = self.db.execute('SELECT * FROM groups WHERE key LIKE ? ORDER BY created DESC LIMIT ? OFFSET ?',
                               (pattern, limit, offset))
        cards = [self._group(row, [self._track(t) for t in self._members(row['key'])]) for row in rows]
        return {'cards': cards, 'tracks': [], 'total': total}

    def status(self, key):
        if not key.startswith('track:'):
            detail = self.detail(key)
            return {k: v for k, v in detail.items() if k != 'tracks'} if detail else None
        row = self._row(key.rsplit(':', 1)[1])
        return self._track(row) if row else None

    def enqueue(self, key, data, account):
        tracks = [(track_key(track['id']), track) for track in data['tracks']]
        if any(not re.fullmatch(r'[0-9]{1,32}', id_) for id_, _ in tracks):
            raise ValueError('Яндекс вернул некорректный ID аудиотрека.')
        if not tracks:
            raise ValueError('В коллекции нет треков для скачивания.')
        standalone = key.startswith('track:')
        with self.db:
            if not standalone:
                self.db.execute("""INSERT INTO groups(key,title,art,account,created) VALUES (?,?,?,?,?)
                    ON CONFLICT(key) DO UPDATE SET title=excluded.title, account=excluded.account,
                    cover=CASE WHEN groups.art IS excluded.art THEN groups.cover ELSE NULL END, art=excluded.art""",
                    (key, data['title'], data.get('cover'), account, time.time()))
                self.db.execute('DELETE FROM members WHERE key=?', (key,))
            quality = self.quality
            for position, (id_, track) in enumerate(tracks):
                self.db.execute("""INSERT INTO tracks(id,data,pinned) VALUES (?,?,?)
                    ON CONFLICT(id) DO UPDATE SET data=excluded.data, pinned=MAX(tracks.pinned,excluded.pinned)""",
                    (id_, json.dumps(dict(track, id=id_), ensure_ascii=False), int(standalone)))
                if not standalone:
                    self.db.execute('INSERT INTO members VALUES (?,?,?)', (key, position, id_))
                self._schedule(self._row(id_), account, quality)
            removed = self._drop_orphans()
        self._unlink(removed)
        self.wake.set()
        self.notify()
        return self.status(key)

    def _schedule(self, row, account, quality):
        if self._present(row) or (row['request'] and row['account'] == account):
            return
        data = json.loads(row['data'])
        self.db.execute('UPDATE tracks SET request=?, account=?, quality=?, error=?, file=NULL WHERE id=?',
                        (uuid.uuid4().hex if data.get('available', True) else None,
                         account, quality, None if data.get('available', True) else 'Трек недоступен.', row['id']))

    def retry(self, key, account):
        if not self.status(key):
            raise ValueError('Загрузка не найдена.')
        with self.db:
            rows = [self._row(key.rsplit(':', 1)[1])] if key.startswith('track:') else list(self._members(key))
            quality = self.quality
            for row in rows:
                self._schedule(row, account, row['quality'] or quality)
        self.wake.set()
        self.notify()
        return self.status(key)

    def remove(self, key):
        removed = []
        with self.db:
            if key.startswith('track:'):
                row = self._row(key.rsplit(':', 1)[1])
                if row:
                    removed.append(row['file'])
                    self.db.execute('UPDATE tracks SET file=NULL, pinned=0, request=NULL, error=NULL, cover=NULL WHERE id=?',
                                    (row['id'],))
            else:
                self.db.execute('DELETE FROM groups WHERE key=?', (key,))
            removed.extend(self._drop_orphans())
        self._unlink(removed)
        self._clean_covers()
        self.wake.set()
        self.notify()
        return self.summary()

    def _drop_orphans(self):
        where = 'pinned=0 AND NOT EXISTS(SELECT 1 FROM members WHERE track=tracks.id)'
        removed = [row[0] for row in self.db.execute('SELECT file FROM tracks WHERE ' + where)]
        self.db.execute('DELETE FROM tracks WHERE ' + where)
        return removed

    def _unlink(self, names):
        for name in filter(None, names):
            try:
                (self.directory / name).unlink(missing_ok=True)
            except OSError:
                # A player can still hold an open handle on Windows. Retry during startup.
                pass

    def _clean_covers(self):
        referenced = {r[0] for r in self.db.execute('SELECT cover FROM tracks UNION SELECT cover FROM groups')}
        self._unlink(p.name for p in self.directory.iterdir()
                     if re.fullmatch(r'[a-f0-9]{64}\.(jpg|png|webp)', p.name) and p.name not in referenced)

    def _clean_files(self):
        referenced = {r[0] for r in self.db.execute('SELECT file FROM tracks')}
        self._unlink(p.name for p in self.directory.iterdir()
                     if re.fullmatch(r'[0-9]+-[a-f0-9]{32}\.(mp3|aac|m4a|part)', p.name) and p.name not in referenced)
        self._clean_covers()

    def playable(self, key=None):
        rows = self._tracks() if key is None else self._members(key)
        return [dict(self._track(row), offlineOnly=True) for row in rows if self._present(row)]

    async def _cover(self, session, url):
        try:
            parsed = urlsplit(url or '')
            if parsed.scheme != 'https' or not (parsed.hostname or '').endswith(('.yandex.net', '.yandex.ru', '.yandex.com')):
                return None
            stem = hashlib.sha256(url.encode()).hexdigest()
            for ext in ('jpg', 'png', 'webp'):
                if (self.directory / f'{stem}.{ext}').is_file():
                    return f'{stem}.{ext}'
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=5), allow_redirects=False) as response:
                if response.status != 200:
                    return None
                image = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    image.extend(chunk)
                    if len(image) > 5 * 1024 * 1024:
                        return None
            ext = ('jpg' if image.startswith(b'\xff\xd8\xff') else 'png' if image.startswith(b'\x89PNG\r\n\x1a\n')
                   else 'webp' if image[:4] == b'RIFF' and image[8:12] == b'WEBP' else None)
            if ext:
                name = f'{stem}.{ext}'
                (self.directory / name).write_bytes(image)
                return name
        except (aiohttp.ClientError, TimeoutError, OSError, ValueError):
            pass
        return None

    async def _fetch(self, session, resolve, row):
        variant = await resolve(row['id'], row['quality'])
        stem = f"{row['id']}-{row['request']}"
        temp = self.directory / (stem + '.part')
        try:
            timeout = aiohttp.ClientTimeout(total=None, sock_connect=12, sock_read=20)
            async with session.get(variant.url, timeout=timeout) as response:
                if response.status != 200 or response.url.scheme != 'https':
                    response.raise_for_status()
                    raise ValueError('Сервер не вернул полный аудиофайл.')
                with temp.open('wb') as file:
                    async for chunk in response.content.iter_chunked(128 * 1024):
                        file.write(chunk)
                    file.flush()
            info = mutagen.File(temp)
            data = json.loads(row['data'])
            codec_matches = (isinstance(info, MP3) if variant.codec == 'mp3'
                             else isinstance(info, AAC) or (isinstance(info, MP4) and (info.info.codec or '').startswith('mp4a')))
            if not codec_matches or not getattr(info.info, 'length', 0):
                raise ValueError('Сервер вернул повреждённый аудиофайл или другой формат.')
            duration = data.get('duration', 0)
            if info.info.length + max(3, duration * .05) < duration:
                raise ValueError('Яндекс вернул только фрагмент трека.')
            extension = 'm4a' if isinstance(info, MP4) else variant.codec
            cover = await self._cover(session, data.get('cover'))
            current = self._row(row['id'])
            if not current or current['request'] != row['request']:
                return
            audio = self.directory / f'{stem}.{extension}'
            temp.replace(audio)
            try:
                with self.db:
                    self.db.execute("""UPDATE tracks SET request=NULL,error=NULL,file=?,codec=?,bitrate=?,
                        bytes=?,cover=?,saved=? WHERE id=? AND request=?""",
                        (audio.name, variant.codec, variant.bitrate, audio.stat().st_size,
                         cover, time.time(), row['id'], row['request']))
            except BaseException:
                audio.unlink(missing_ok=True)
                raise
        finally:
            temp.unlink(missing_ok=True)

    async def run(self, account, resolve, session):
        delay = 10
        while True:
            row = self.db.execute('SELECT * FROM tracks WHERE account=? AND request IS NOT NULL ORDER BY rowid LIMIT 1',
                                  (account,)).fetchone()
            if not row:
                group = self.db.execute('SELECT * FROM groups WHERE account=? AND art IS NOT NULL AND cover IS NULL LIMIT 1',
                                        (account,)).fetchone()
                if not group:
                    return
                cover = await self._cover(session, group['art'])
                with self.db:
                    self.db.execute('UPDATE groups SET cover=? WHERE key=? AND art=?',
                                    (cover or '', group['key'], group['art']))
                self.notify()
                continue
            self.wake.clear()
            self.active = row['request']
            self.notify()
            try:
                await self._fetch(session, resolve, row)
                delay = 10
            except UnauthorizedError:
                return
            except (NetworkError, aiohttp.ClientError, TimeoutError, OSError, ValueError, mutagen.MutagenError) as error:
                transient = ((isinstance(error, NetworkError) and not isinstance(error, (NotFoundError, BadRequestError)))
                             or isinstance(error, (aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, TimeoutError))
                             or (isinstance(error, aiohttp.ClientResponseError) and (error.status == 429 or error.status >= 500)))
                if transient:
                    self.active = None
                    self.notify()
                    try:
                        await asyncio.wait_for(self.wake.wait(), delay)
                    except TimeoutError:
                        delay = min(delay * 2, 60)
                    continue
                message = str(error) if isinstance(error, ValueError) else 'Не удалось скачать трек.'
                with self.db:
                    self.db.execute('UPDATE tracks SET request=NULL,error=? WHERE id=? AND request=?',
                                    (message, row['id'], row['request']))
            finally:
                self.active = None
                self.notify()

    def close(self):
        self.db.close()
