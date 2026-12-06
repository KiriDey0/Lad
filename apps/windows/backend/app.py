# SPDX-License-Identifier: AGPL-3.0-only
"""JSON-lines RPC sidecar. Secrets travel only over inherited process pipes."""
from __future__ import annotations
import asyncio
from datetime import date
import copy
import json
import logging
import math
import os
import random
import re
import sys
import time
import ssl
import uuid
from contextlib import suppress
import certifi
os.environ.setdefault("SSL_CERT_FILE", certifi.where())
if os.environ.get("LAD_MUSIC_SOURCE"):
    # Packaged sources are part of the signed app bundle.
    sys.dont_write_bytecode = True
    sys.path.insert(0, os.environ["LAD_MUSIC_SOURCE"])
import aiohttp
from yandex_music import ClientAsync
from yandex_music.exceptions import NotFoundError
from power_status import saving_status
from core import Queue, cover_url, track_key
from downloads import AudioUnavailable, AudioVariant, CODECS, Downloads, select_audio, target_key
from music import Music, track
from wave_radio import WAVE_AHEAD, WAVE_HISTORY, WaveRadio, search_limit, wave_seeds
from device_identity import enrich_devices, device_ambiguous, AMBIGUOUS_DEVICE
from station import Station, discover, local_host
from local_library import LocalLibrary, LocalMediaServer, LocalFileUnavailable, local_id

logging.disable(logging.CRITICAL)


def emit(event, data):
    print(json.dumps({'event': event, 'data': data}, ensure_ascii=False), flush=True)


def safe_error(error):
    from yandex_music.exceptions import UnauthorizedError, NetworkError, NotFoundError
    if isinstance(error, UnauthorizedError):
        return 'Сессия Яндекс Музыки истекла. Войди в аккаунт ещё раз.'
    if isinstance(error, NotFoundError):
        return 'Эта запись недоступна в Яндекс Музыке.'
    if isinstance(error, (NetworkError, aiohttp.ClientError, asyncio.TimeoutError)):
        return 'Не удалось связаться с Яндексом. Проверь интернет или VPN и попробуй ещё раз.'
    if isinstance(error, ValueError):
        return str(error)[:300]
    return 'Не удалось выполнить действие. Попробуй ещё раз или войди в аккаунт заново.'


DEMO_TITLES = ['Первый свет', 'Тихий город', 'Между станциями', 'После полуночи', 'Ближе к свету', 'До следующего утра']
DEMO_TRACKS = [{'id': f'demo-{i}', 'title': title, 'artist': 'Лад Session', 'album': 'Тихий город',
                'artistId': 'demo-artist', 'artists': [{'id': 'demo-artist', 'name': 'Лад Session'}],
                'albumId': 'demo', 'duration': 216 + i * 9, 'cover': None, 'available': True, 'liked': i % 2 == 0,
                'art': i} for i, title in enumerate(DEMO_TITLES)]
DEMO_LINES = ['За окном засыпает город', 'И стихают его голоса', 'Мы останемся на своей орбите',
              'Пусть играет ещё одна', 'Свет проходит сквозь наши окна', 'И ведёт нас до самого утра']


class ActionSuperseded(ValueError):
    """A user action invalidated an earlier network operation."""
    pass


class ContentRestricted(ValueError):
    pass


class App:
    def __init__(self):
        self.music = Music()
        self.queue = Queue()
        self.profile = None
        self.cookie = ''
        self.music_token = ''
        self.refresh_token = ''
        self.demo = False
        self.demo_albums = []
        self.output = 'local'
        self.devices = []
        self.device_refresh_generation = 0
        self.devices_refreshing = False
        self.device_id = None
        self.hosts = {}
        self.station = None
        self.connection = 'disconnected'
        self.station_message = None
        self.playback = {'track': None, 'playing': False, 'position': 0, 'duration': 0, 'volume': .4,
                         'positionAt': time.time() * 1000, 'transitioning': False}
        self.station_playback = None
        self.expected = None
        self.starting_until = 0
        self.last_station_at = 0
        self.lock = asyncio.Lock()
        self.tasks = set()
        self.auth_code = None
        self.radio = None
        self.wave_history = {}
        self.wave_started_sessions = set()
        self.wave_started_play = None
        self.wave_ended_play = None
        self.wave_playing_at = None
        self.wave_played = 0
        self.wave_resume_pending = False
        self.wave_checkpoint_at = 0
        self.handoff_ready = None
        self.handoff_station_started = False
        self.failed_audio_generation = None
        self.retried_audio_play = None
        self.rating_task = None
        self.last_history_play_id = None
        self.rating_lock = asyncio.Lock()
        self.demo_followed = False
        self.advancing = False
        self.station_continuation = None
        self.operation_epoch = 0
        self.generation = 0
        self.play_id = None
        self.total_played = 0
        self.last_local_report = None
        self.feedback_error = None
        self.block_explicit = False
        self.sync_volume = False
        self.volume_device = None
        self.volume_seen = None
        self.volume_route = None
        self.volume_backup = None
        self.local_volume_backup = None
        self.local_library = LocalLibrary(os.environ.get('LAD_DATA_DIR'), lambda data: emit('libraryChanged', data))
        self.downloads = Downloads(self.local_library.directory.parent, lambda data: emit('downloadsChanged', data))
        self.download_job = None
        self.local_media = LocalMediaServer(self.local_library, self.downloads)
        self.downloads.cover_url = self.local_media.download_cover
        self.station_local_ended = False
        self.station_pause_until = 0

    def require_operation(self, epoch):
        if self.operation_epoch != epoch:
            raise ActionSuperseded('Действие отменено: состояние плеера изменилось.')

    async def check_content(self, t):
        if not self.block_explicit:
            return
        if not self.demo and not local_id(t.get('id')) and not t.get('downloaded'):
            self.require_music()
            values = await self.music.client.tracks(t['id'])
            if not values:
                raise ContentRestricted('Не удалось проверить маркировку трека. Фильтр 18+ включён.')
            t.update(track(values[0]))
        if t.get('explicit'):
            raise ContentRestricted('Трек 18+ пропущен: включён фильтр контента.')

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        def check(t):
            if not t.cancelled() and t.exception():
                emit('notice', {'message': safe_error(t.exception())})
        task.add_done_callback(check)
        return task

    async def setup(self):
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=18),
            connector=aiohttp.TCPConnector(ssl=ssl.create_default_context(cafile=certifi.where())))
        await self.local_media.start()
        self.spawn(self.tick())

    def snapshot(self):
        return {'profile': self.profile, 'demo': self.demo, 'output': self.output,
                'devices': [{k: d.get(k) for k in ('id', 'name', 'platform', 'host', 'port', 'model', 'room', 'household', 'metadataStatus')} for d in self.devices],
                'deviceId': self.device_id, 'connection': self.connection, 'stationMessage': self.station_message,
                'playback': self.playback, 'queue': self.queue.snapshot(), 'feedbackError': self.feedback_error,
                'hasStationSession': bool(self.cookie or self.music_token), 'hasMusicSession': bool(self.music_token),
                'blockExplicit': self.block_explicit, 'syncVolume': self.sync_volume,
                'audioQuality': self.downloads.quality}

    def wave_progress(self):
        current = self.queue.current
        uid = (self.profile or {}).get('uid')
        if not (self.radio and self.queue.owned and uid and self.play_id and current
                and (self.playback.get('track') or {}).get('queueEntryId') == current.get('queueEntryId')):
            return None
        return {'uid': uid, 'entry': current['queueEntryId'], 'playId': self.play_id,
                'position': self.current_position(), 'played': self.wave_seconds(), 'localPlayed': self.total_played,
                'updatedAt': time.time(),
                'started': self.wave_started_play == self.play_id, 'ended': self.wave_ended_play == self.play_id}

    def checkpoint_wave(self, force=False):
        now = time.monotonic()
        if force or now - self.wave_checkpoint_at >= 10:
            progress = self.wave_progress()
            if progress:
                self.wave_checkpoint_at = now
                emit('persistWaveProgress', progress)

    def publish(self, persist=False, playback_only=False):
        started = self.update_wave_playback()
        state = None if playback_only else self.snapshot()
        emit('playback' if playback_only else 'state', self.playback if playback_only else state)
        if (persist or started) and not self.demo:
            wave = None
            if self.radio and self.queue.owned and self.profile:
                wave = {'uid': self.profile['uid'], 'mode': self.radio.mode, 'seeds': self.radio.seeds,
                        'session': self.radio.session, 'filter': self.radio.block_explicit,
                        'started': list(self.wave_started_sessions)[-64:],
                        'progress': self.wave_progress()}
            emit('persist', {'queue': state['queue'] if state else self.queue.snapshot(),
                             'hosts': self.hosts, 'deviceId': self.device_id, 'output': self.output,
                             'blockExplicit': self.block_explicit, 'syncVolume': self.sync_volume,
                             'waveHistory': self.wave_history, 'wave': wave})
        elif playback_only and self.playback['playing']:
            self.checkpoint_wave()

    def restore_wave(self, saved, tracks):
        wave = saved.get('wave')
        uid = (self.profile or {}).get('uid')
        if not isinstance(wave, dict) or not uid or wave.get('uid') != uid or not self.queue.current:
            return
        seeds, mode = wave.get('seeds'), wave.get('mode')
        if (not isinstance(seeds, list) or not 1 <= len(seeds) <= 4 or seeds[0] != 'user:onyourwave'
                or not all(isinstance(seed, str) and 0 < len(seed) <= 256 for seed in seeds)
                or not isinstance(mode, str) or not mode):
            return
        history = self.wave_history.setdefault(uid, {}).setdefault(mode, [])
        self.radio = WaveRadio(self.music.client, seeds, history, mode)
        session = wave.get('session')
        if isinstance(session, str) and session and not any(c in session for c in '/?#'):
            self.radio.session = session
        self.radio.block_explicit = wave.get('filter')
        started_sessions = wave.get('started')
        self.wave_started_sessions = ({item for item in started_sessions[-64:] if isinstance(item, str)}
                                      if isinstance(started_sessions, list) else set())
        for saved_track, current in zip(tracks, self.queue.tracks):
            ref = saved_track.get('_wave')
            if isinstance(ref, (list, tuple)) and len(ref) == 2 and all(isinstance(v, str) and v for v in ref):
                current['_wave'] = tuple(ref)
        self.queue.owned = True
        current = self.queue.current
        progress = wave.get('progress')
        checkpoint = saved.get('waveProgress')
        progress = progress if isinstance(progress, dict) else {}
        checkpoint = checkpoint if isinstance(checkpoint, dict) else {}
        if (progress.get('playId') and all(checkpoint.get(k) == progress.get(k) for k in ('uid', 'entry', 'playId'))
                and checkpoint.get('updatedAt', 0) >= progress.get('updatedAt', 0)):
            progress = checkpoint
        if progress.get('entry') != current.get('queueEntryId'):
            progress = {}
        self.play_id = progress.get('playId') or str(uuid.uuid4())
        self.wave_started_play = self.play_id if progress.get('started') else None
        if self.wave_started_play and current.get('_wave'):
            self.wave_started_sessions.add(current['_wave'][0])
        self.wave_ended_play = self.play_id if progress.get('ended') else None
        played, local = progress.get('played'), progress.get('localPlayed')
        self.wave_played = max(0, played) if isinstance(played, (int, float)) and math.isfinite(played) else 0
        self.total_played = max(0, local) if isinstance(local, (int, float)) and math.isfinite(local) else 0
        self.last_local_report = None
        duration = current.get('duration') or 0
        position = progress.get('position')
        self.playback.update(track=current, duration=duration, playing=False, transitioning=False,
                             position=max(0, min(duration, position)) if isinstance(position, (int, float)) else 0,
                             positionAt=time.time() * 1000)
        self.wave_resume_pending = True

    def credentials(self):
        emit('credentials', {'musicToken': self.music_token, 'cookie': self.cookie, 'refreshToken': self.refresh_token})

    def current_position(self):
        p = self.playback
        extra = (time.time() * 1000 - p['positionAt']) / 1000 if p['playing'] else 0
        return min(p['duration'] or 0, max(0, p['position'] + extra))

    async def login_music(self, token):
        epoch = self.operation_epoch
        await self.stop_downloads()
        profile = await self.music.login(token)
        self.require_operation(epoch)
        if (self.profile or {}).get('uid') != profile.get('uid'):
            self.radio = None
            self.wave_started_sessions.clear()
        self.profile = profile
        self.music_token = token
        self.demo = False
        self.credentials()
        self.publish()
        self.start_downloads()
        return self.profile

    def quasar_auth(self):
        if self.music_token:
            return 'https://quasar.yandex.net', {'Authorization': f'OAuth {self.music_token}'}
        if self.cookie:
            return 'https://quasar.yandex.ru', {'Cookie': self.cookie}
        raise ValueError('Сначала войди в аккаунт Яндекса, к которому привязана Станция.')

    async def station_session(self, cookie):
        # Passport validates the browser session before we retain it. Glagol uses Music OAuth.
        async with self.session.post('https://mobileproxy.passport.yandex.net/1/bundle/oauth/token_by_sessionid',
            data={'client_id': 'c0ebe342af7d48fbbbfcf2d2eedb8f9e', 'client_secret': 'ad0a908f0aa341a182a37ecd75bc319e'},
            headers={'Ya-Client-Host': 'passport.yandex.ru', 'Ya-Client-Cookie': cookie}) as response:
            x_token = (await response.json(content_type=None)).get('access_token')
        if not x_token:
            raise ValueError('Яндекс не подтвердил сессию. Попробуй вход по коду устройства.')
        async with self.session.post('https://oauth.mobile.yandex.net/1/token',
            data={'grant_type': 'x-token', 'access_token': x_token, 'client_id': '23cabbbdc6cd418abb4b39c32c41195d',
                  'client_secret': '53bc75238f0c4d08a118e51fe9203300'}) as response:
            token = (await response.json(content_type=None)).get('access_token')
        if not token:
            raise ValueError('Не удалось получить доступ к Музыке. Попробуй вход по коду устройства.')
        await self.login_music(token)
        self.cookie = cookie
        self.credentials()
        try:
            await self.refresh_devices()
        except Exception:
            emit('notice', {'message': 'Вход в Музыку выполнен. Устройства можно обновить в меню выбора Станции.'})
        self.publish()
        return self.snapshot()

    async def refresh_devices(self):
        self.device_refresh_generation += 1
        generation = self.device_refresh_generation
        self.devices_refreshing = True
        try:
            return await self._refresh_devices(generation)
        finally:
            if generation == self.device_refresh_generation:
                self.devices_refreshing = False

    async def _refresh_devices(self, generation):
        epoch = self.operation_epoch
        base_url, headers = self.quasar_auth()
        async with self.session.get(base_url + '/glagol/device_list', headers=headers) as response:
            result = await response.json(content_type=None)
        if 'devices' not in result:
            raise ValueError('Яндекс не вернул список Станций. Обнови вход в аккаунт.')
        info = None
        if self.music_token:
            try:
                async with self.session.get('https://api.iot.yandex.net/v1.0/user/info',
                        headers={'Authorization': f'Bearer {self.music_token}'},
                        timeout=aiohttp.ClientTimeout(total=8), allow_redirects=False) as response:
                    if response.status == 200:
                        info = await response.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                pass
        devices = enrich_devices(result['devices'], info)
        for device in devices:
            device.get('glagol', {}).get('security', {}).pop('server_private_key', None)
        lan = await discover()
        self.require_operation(epoch)
        if generation != self.device_refresh_generation:
            return self.snapshot()['devices']
        for d in devices:
            if d['id'] in lan:
                d.update(lan[d['id']])
            elif self.hosts.get(d['id']):
                d.update(self.hosts[d['id']])
        self.devices = devices
        self.publish()
        return self.snapshot()['devices']

    async def connect(self, id_, host=None, identity=None, allow_ambiguous=False):
        if self.devices_refreshing:
            raise ValueError('Дождись обновления списка Станций')
        d = next((d for d in self.devices if d['id'] == id_), None)
        if not d:
            raise ValueError('Этой Станции нет в аккаунте. Обнови список.')
        if identity is not None and any((identity.get(k) or '') != (d.get(k) or '') for k in ('name', 'room', 'household')):
            raise ValueError('Имя или комната изменились. Выбери Станцию заново.')
        if device_ambiguous(d, self.devices) and not (allow_ambiguous is True and identity is not None):
            raise ValueError(AMBIGUOUS_DEVICE)
        if host:
            d['host'] = local_host(host)
            d['port'] = 1961
        if not d.get('host'):
            raise ValueError('Станция не найдена в локальной сети. Можно указать её IP вручную.')
        epoch = self.operation_epoch
        old = self.station
        if old and self.device_id == id_ and old.device.get('host') == d['host'] and self.connection == 'connected':
            return self.snapshot()
        base_url, headers = self.quasar_auth()
        candidate = Station(self.session, headers, d,
                            lambda state: self.station_state(state) if self.station is candidate else None,
                            lambda status, message: self.station_connection(status, message) if self.station is candidate else None,
                            base_url=base_url)
        started_candidate = False
        state = None
        try:
            await candidate.connect()
            self.require_operation(epoch)
            if old and self.output == 'station' and self.playback['track']:
                current = self.playback['track']
                position, was_playing = self.current_position(), self.playback['playing']
                await self.check_content(dict(current))
                self.require_operation(epoch)
                started_candidate = True
                if local_id(current['id']) or self.downloads.has(current['id']):
                    url = await self.local_media.audio(current['id'], candidate.device['host'])
                    state = await candidate.play_local(current, url, position, not was_playing)
                else:
                    state = await candidate.play_track(current['id'], position, not was_playing)
                self.require_operation(epoch)
                if was_playing and self.device_id != id_:
                    await old.stop_confirmed()
                    self.require_operation(epoch)
        except (Exception, asyncio.CancelledError):
            if started_candidate:
                with suppress(Exception):
                    await candidate.command({'command': 'stop'})
            await candidate.close()
            raise
        self.station = candidate
        self.device_id = id_
        self.connection = 'connected'
        self.station_message = None
        self.hosts[id_] = {'host': d['host'], 'port': d.get('port', 1961)}
        if state or candidate.latest_state:
            self.station_state(state or candidate.latest_state)
        if old:
            await old.close()
        self.publish(True)
        return self.snapshot()

    def station_connection(self, status, message):
        changed = status != self.connection or message != self.station_message
        self.connection, self.station_message = status, message
        if status != 'connected' and self.output == 'station':
            self.restore_device_volume()
            self.playback['playing'] = False
        if changed:
            self.publish()

    def station_state(self, data):
        p = data.get('playerState') or {}
        id_ = track_key(p.get('id'))
        current = self.queue.current
        t = current if current and track_key(current['id']) == id_ else next(
            (t for t in self.queue.tracks if track_key(t['id']) == id_), None
        )
        if not t and id_:
            t = {'id': id_, 'title': p.get('title') or 'Музыка на Станции', 'artist': p.get('subtitle') or '',
                 'duration': p.get('duration') or 0, 'cover': cover_url((p.get('extra') or {}).get('coverURI')),
                 'available': True}
        previous = self.station_playback
        if (self.output == 'station' and self.queue.owned and id_ == self.expected
                and (local_id(id_) or (current or {}).get('downloaded'))
                and previous and previous['playing'] and not data.get('playing')
                and float(p.get('duration') or 0) > 2
                and float(p.get('progress') or 0) >= float(p['duration']) - 1.5
                and time.monotonic() > self.station_pause_until):
            self.station_local_ended = True
        self.station_playback = {'track': t, 'playing': bool(data.get('playing')), 'position': float(p.get('progress') or 0),
            'duration': float(p.get('duration') or 0), 'volume': float(data.get('volume', .4)),
            'positionAt': time.time() * 1000, 'transitioning': False}
        self.last_station_at = time.monotonic()
        if self.output != 'station':
            return
        managed_playback = self.playback
        was_owned = self.queue.owned
        self.playback = self.station_playback.copy()
        if self.queue.owned and self.expected:
            if id_ == self.expected:
                self.starting_until = 0
                self.station_continuation = None
            elif time.monotonic() > self.starting_until and id_:
                # A native continuation immediately after a completed track is replaced by our queue.
                near_end = bool(previous and previous['playing'] and previous['duration'] and previous['position'] + (time.time() * 1000 - previous['positionAt']) / 1000 >= previous['duration'] - .2 and time.time() * 1000 - previous['positionAt'] < 2500)
                if self.station_continuation == id_:
                    # Repeated reports of the Station's native continuation while our next batch loads.
                    self.playback = {**managed_playback, 'volume': self.station_playback['volume'],
                        'playing': managed_playback['playing'] if self.advancing else self.station_playback['playing'],
                        'transitioning': self.advancing}
                elif near_end:
                    self.station_continuation = id_
                    self.playback = {**managed_playback, 'volume': self.station_playback['volume'], 'transitioning': True}
                    if not self.advancing:
                        self.spawn(self.continue_station_queue())
                else:
                    self.queue.owned = False
                    self.radio = None
                    self.station_continuation = None
                    emit('notice', {'message': 'Музыку переключили вне «Лада». Показываю Станцию; прежняя очередь сохранена.'})
        self.publish(persist=was_owned != self.queue.owned, playback_only=was_owned == self.queue.owned)
        if not self.playback['playing'] and (managed_playback['playing']
                or abs(self.playback['position'] - managed_playback['position']) > .25):
            self.checkpoint_wave(force=True)

    async def continue_station_queue(self):
        await self.advance(1, automatic=True)

    def require_music(self):
        if not self.music.client:
            raise ValueError('Сначала войди в Яндекс Музыку.')

    async def audio_variant(self, id_, quality):
        self.require_music()
        values = await self.music.client.tracks_download_info(id_)
        info = select_audio(values, quality)
        url = await info.get_direct_link_async()
        if url.startswith('http://'):
            url = 'https://' + url[7:]
        if not url.startswith('https://'):
            raise ValueError('Яндекс вернул неподдерживаемый адрес аудио.')
        return AudioVariant(url, CODECS[info.codec], info.bitrate_in_kbps)

    async def stream(self, id_):
        if local_id(id_) or self.downloads.has(id_):
            return await self.local_media.audio(id_)
        return (await self.audio_variant(id_, self.downloads.quality)).url

    def start_downloads(self):
        uid = (self.profile or {}).get('uid')
        if uid and self.music.client and not self.demo and (not self.download_job or self.download_job.done()):
            self.download_job = self.spawn(self.downloads.run(str(uid), self.audio_variant, self.session))

    async def stop_downloads(self):
        if self.download_job:
            self.download_job.cancel()
            await asyncio.gather(self.download_job, return_exceptions=True)
            self.download_job = None

    async def enqueue_download(self, key):
        self.require_music()
        if self.demo or not self.profile:
            raise ValueError('Сначала войди в Яндекс Музыку.')
        account = str(self.profile['uid'])
        client = self.music.client
        kind, owner, id_ = key.split(':')
        if kind == 'track':
            existing = self.downloads.pin(id_)
            if existing:
                return existing
            values = await client.tracks([id_])
            data = {'tracks': [track(t) for t in values if track_key(t.id) == id_]}
        else:
            data = await self.music.collection(kind, id_, owner or None)
        if self.music.client is not client:
            raise ValueError('Аккаунт изменился. Повтори скачивание.')
        result = self.downloads.enqueue(key, data, account)
        self.start_downloads()
        return result

    async def play_tracks(self, tracks, index, source, shuffle=False):
        epoch = self.operation_epoch
        async with self.lock:
            self.require_operation(epoch)
            old, old_radio = copy.deepcopy(self.queue), self.radio
            self.radio = None
            try:
                if shuffle:
                    if not tracks:
                        raise ValueError('В очереди нет доступных треков.')
                    tracks = list(tracks)
                    first = tracks.pop(random.randrange(len(tracks)))
                    self.queue.replace([first, *tracks], 0, source)
                    self.queue.shuffle(True)
                else:
                    self.queue.replace(tracks, index, source)
                await self.start_track(self.queue.index)
            except Exception:
                if self.operation_epoch == epoch:
                    self.queue, self.radio = old, old_radio
                    self.publish()
                raise
        return self.snapshot()

    def listening_report(self):
        track_ = self.playback['track']
        client, play_id, total = self.music.client, self.play_id, self.total_played
        if (self.demo or not client or not track_ or not play_id or play_id == self.last_history_play_id
                or local_id(track_['id']) or track_.get('offlineOnly') or total < .5):
            return None
        return client, play_id, track_['id'], track_.get('albumId') or '0', round(track_['duration']), total, self.current_position()

    def report_listen(self, report):
        if not report:
            return
        client, play_id, id_, album, length, total, end = report
        self.last_history_play_id = play_id

        async def send():
            try:
                accepted = await client.play_audio(id_, 'lad-desktop', album, play_id=play_id,
                    track_length_seconds=length, total_played_seconds=total, end_position_seconds=end)
                if accepted is False:
                    raise ValueError('История прослушивания не принята.')
            except Exception:
                if self.music.client is client:
                    self.feedback_error = 'Не удалось обновить историю прослушивания в Яндекс Музыке.'
                    self.publish()

        self.spawn(send())

    def schedule_ratings(self):
        client, revision = self.music.client, self.music.rating_revision
        if self.demo or not client or (self.rating_task and not self.rating_task.done()):
            return
        cached = self.music.cache.get('ratings')
        if cached and time.monotonic() - cached[0] <= 30:
            return

        async def refresh():
            await self.music.ratings([])
            if self.music.client is not client or self.music.rating_revision != revision:
                return
            current = self.playback.get('track')
            if current and not local_id(current['id']):
                tracks = [t for t in self.queue.tracks if track_key(t['id']) == track_key(current['id'])]
                before = current.get('liked'), current.get('disliked')
                self.music.apply_cached_ratings([*tracks, current])
                if before != (current.get('liked'), current.get('disliked')):
                    self.publish()

        self.rating_task = self.spawn(refresh())

    async def start_track(self, index, position=0, paused=False, resume_play=False, destination=None):
        epoch = self.operation_epoch
        target = destination or self.output
        if not 0 <= index < len(self.queue.tracks):
            raise ValueError('Выбери трек в очереди.')
        self.queue.ensure_entries()
        entry_id = self.queue.tracks[index]['queueEntryId']
        old_entry = (self.playback.get('track') or {}).get('queueEntryId')
        resume_play = bool(resume_play and self.play_id and old_entry == entry_id)
        report = None if resume_play else self.listening_report()
        index = self.queue.entry_index(entry_id)
        t = self.queue.tracks[index]
        if local_id(t.get('id')):
            t = dict(self.local_library.track(t['id'], self.local_media.cover, require=True), queueEntryId=t.get('queueEntryId', ''))
            self.queue.tracks[index] = t
        cached = self.downloads.cached(t['id']) if not self.demo else None
        if cached:
            t = {**t, **{k: v for k, v in cached.items() if k not in ('id', 'liked', 'disliked', '_wave')},
                 'available': True}
            self.queue.tracks[index] = t
        elif t.get('offlineOnly'):
            raise LocalFileUnavailable('Скачанный аудиофайл отсутствует.')
        elif not self.demo and not local_id(t.get('id')):
            t.pop('downloaded', None)
        try:
            await self.check_content(t)
        except NotFoundError as e:
            raise AudioUnavailable('Трек недоступен в каталоге Яндекса.') from e
        self.require_operation(epoch)
        if t.get('available') is False:
            raise AudioUnavailable('Этот трек недоступен для воспроизведения.')
        if target == 'station' and not self.demo and self.connection != 'connected':
            raise ValueError('Сначала подключи Станцию в меню устройств.')
        from_disk = bool(cached or local_id(t['id']))
        url = None
        if target == 'local' and not self.demo:
            try:
                url = await (self.local_media.audio(t['id']) if from_disk else self.stream(t['id']))
            except NotFoundError as e:
                raise AudioUnavailable('Яндекс не вернул аудио этого трека.') from e
        self.require_operation(epoch)
        self.expected = track_key(t['id'])
        self.station_local_ended = False
        self.station_continuation = None
        self.starting_until = time.monotonic() + 12
        station_state = None
        if target == 'station' and not self.demo:
            if from_disk:
                url_ = await self.local_media.audio(t['id'], self.station.device['host'])
                if destination == 'station':
                    self.handoff_station_started = True
                station_state = await self.station.play_local(t, url_, position, paused)
            else:
                if destination == 'station':
                    self.handoff_station_started = True
                station_state = await self.station.play_track(t['id'], position, paused)
            self.require_operation(epoch)
        index = self.queue.entry_index(entry_id)
        if not resume_play:
            self.report_listen(report)
            self.play_id = str(uuid.uuid4())
            self.wave_playing_at = None
            self.wave_played = 0
            self.total_played = 0
        elif destination is not None:
            self.wave_played = self.wave_seconds()
            self.wave_playing_at = None
        self.queue.index, self.queue.owned = index, True
        self.output = target
        self.generation += 1
        self.failed_audio_generation = None
        self.wave_resume_pending = False
        self.last_local_report = None
        if not from_disk and not self.demo and not local_id(t['id']):
            self.music.apply_cached_ratings([t])
            self.schedule_ratings()
        self.playback = {'track': t, 'playing': not paused if self.demo else False,
            'position': position, 'duration': t['duration'], 'volume': self.playback['volume'],
            'positionAt': time.time() * 1000, 'transitioning': not self.demo}
        if station_state:
            p = station_state.get('playerState') or {}
            self.playback.update({'playing': bool(station_state.get('playing')), 'position': float(p.get('progress') or 0),
                                  'duration': float(p.get('duration') or t['duration']), 'transitioning': False})
        if url:
            emit('local', {'action': 'load', 'url': url, 'track': t, 'position': position, 'paused': paused,
                           'localAsset': url.startswith(self.local_media.loopback + '/'), 'generation': self.generation, 'volume': 1 if self.sync_volume else self.playback['volume']})
        self.publish(True)
        self.schedule_wave_refill()

    async def advance(self, direction=1, automatic=False, expected_entry=None, failed_current=False, local_generation=None):
        async with self.lock:
            if local_generation is not None and (local_generation != self.generation or self.output != 'local'):
                return
            if expected_entry and (self.queue.current or {}).get('queueEntryId') != expected_entry:
                return
            if self.advancing:
                return
            self.advancing = True
            epoch = self.operation_epoch
            try:
                if self.output == 'station' and not self.queue.owned and not self.demo:
                    if self.block_explicit:
                        raise ContentRestricted('Для фильтра 18+ запусти музыку из каталога или сохранённой очереди Лада.')
                    if not self.station:
                        raise ValueError('Станция не подключена.')
                    await self.station.command({'command': 'next' if direction > 0 else 'prev'})
                    return
                current = self.queue.current
                if current and not failed_current and (direction > 0 or self.queue.next_index(direction) is not None):
                    self.end_wave_track('trackFinished' if automatic else 'skip', current)
                refills = 0
                refill_limit = search_limit(self.block_explicit)
                checked = set()
                missing = 0
                while True:
                    wrap = not (self.radio and direction > 0)
                    next_ = self.queue.next_index(direction, automatic, wrap=wrap)
                    walked = set()
                    while next_ is not None:
                        entry = self.queue.tracks[next_]['queueEntryId']
                        if entry in walked:
                            break
                        walked.add(entry)
                        if entry not in checked:
                            checked.add(entry)
                            try:
                                self.require_operation(epoch)
                                await self.start_track(next_)
                                if missing:
                                    emit('notice', {'message': f'Пропущено недоступных треков: {missing}.'})
                                return
                            except ContentRestricted:
                                pass
                            except (LocalFileUnavailable, AudioUnavailable):
                                missing += 1
                        # A background refill can trim the played prefix while a candidate loads.
                        try:
                            cursor = self.queue.entry_index(entry)
                        except ValueError:
                            cursor = self.queue.index
                        next_ = self.queue.next_index(direction, after=cursor, wrap=wrap)
                    if self.radio and direction > 0 and refills < refill_limit and not self.demo:
                        await self.topup_radio(max_batches=1)
                        self.require_operation(epoch)
                        refills += 1
                        if not self.queue.owned:
                            return
                        # Walk past already checked items to the newly appended batch.
                        continue
                    if self.radio and direction > 0:
                        await self.control('pause')
                        self.publish(True)
                        emit('notice', {'message': 'Моя волна пока не вернула подходящие треки. Нажми «Следующий», чтобы продолжить поиск.'})
                    elif checked:
                        await self.control('pause')
                        emit('notice', {'message': 'Следующие локальные файлы недоступны. Проверь папки в коллекции.' if missing else 'В очереди нет следующих треков без маркировки 18+.'})
                    elif automatic:
                        await self.control('pause')
                        self.queue.owned = False
                        self.radio = None
                        self.publish(True)
                    return
            finally:
                self.advancing = False

    async def control(self, action, value=None):
        if action in ('next', 'previous'):
            if action == 'previous' and not self.demo and self.current_position() > 5:
                return await self.control('seek', 0)
            return await self.advance(1 if action == 'next' else -1)
        if action == 'toggle':
            action = 'pause' if self.playback['playing'] else 'play'
        if action == 'pause':
            self.operation_epoch += 1
            self.station_pause_until = time.monotonic() + 3
            self.station_local_ended = False
        if action == 'play' and self.wave_resume_pending and self.radio and self.queue.current:
            async with self.lock:
                if self.wave_resume_pending and self.radio and self.queue.current:
                    return await self.start_track(self.queue.index, self.current_position(), resume_play=True)
        if action == 'play' and self.queue.owned and self.queue.current and track_key((self.playback.get('track') or {}).get('id')) != track_key(self.queue.current['id']):
            return await self.start_track(self.queue.index)
        if (action == 'play' and self.output == 'local' and self.failed_audio_generation == self.generation
                and self.queue.owned and self.queue.current):
            async with self.lock:
                if self.failed_audio_generation == self.generation and self.queue.current:
                    return await self.start_track(self.queue.index, self.current_position(), resume_play=True)
        if action == 'play' and self.playback.get('track'):
            epoch = self.operation_epoch
            await self.check_content(self.playback['track'])
            self.require_operation(epoch)
        if action == 'repeat':
            if value not in ('off', 'one', 'all'):
                raise ValueError('Неизвестный режим повтора.')
            self.queue.repeat = value
            self.publish(True)
            return
        if action == 'shuffle':
            self.queue.shuffle(bool(value))
            self.publish(True)
            return
        if not self.playback.get('track') and action in ('play', 'seek'):
            if action == 'play' and self.queue.tracks:
                return await self.start_track(max(0, self.queue.index))
            raise ValueError('Сначала выбери музыку.')
        if action in ('seek', 'volume'):
            value = float(value)
            if not math.isfinite(value):
                raise ValueError('Некорректное значение.')
            value = max(0, min(value, 1 if action == 'volume' else self.playback['duration']))
        if self.demo:
            self.playback['position'] = self.current_position()
            self.playback['positionAt'] = time.time() * 1000
            if action == 'seek':
                self.playback['position'] = value
            elif action == 'volume':
                self.playback['volume'] = value
            else:
                self.playback['playing'] = action == 'play'
        elif self.output == 'station':
            if (action == 'play' and self.queue.owned and self.queue.current
                    and (local_id(self.queue.current['id']) or self.queue.current.get('downloaded'))):
                return await self.start_track(self.queue.index, self.current_position())
            payload = {'play': {'command': 'play'}, 'pause': {'command': 'stop'},
                       'seek': {'command': 'rewind', 'position': value},
                       'volume': {'command': 'setVolume', 'volume': round(value or 0, 2)}}.get(action)
            if not payload or not self.station or self.connection != 'connected':
                raise ValueError('Станция не подключена.')
            await self.station.command(payload)
        else:
            emit('local', {'action': action, 'value': 1 if action == 'volume' and self.sync_volume else value, 'generation': self.generation})
            if action == 'volume':
                self.playback['volume'] = value
        if action == 'volume' and self.sync_volume and not self.demo:
            self.playback['volume'] = value
            self.volume_seen = self.volume_device.write(value)
        self.publish()

    async def new_wave(self, selected=None):
        client = self.music.client
        seeds, diversity = await wave_seeds(client, selected)
        uid = str((self.profile or {}).get('uid', ''))
        history = self.wave_history.setdefault(uid, {}).setdefault(diversity, [])
        return WaveRadio(client, seeds, history, diversity)

    def wave_seconds(self):
        running = time.monotonic() - self.wave_playing_at if self.wave_playing_at is not None else 0
        return self.wave_played + running

    def update_wave_playback(self):
        t = self.queue.current
        playing = (self.radio and self.queue.owned and t and t.get('_wave') and self.play_id
                   and self.playback['playing'] and not self.playback['transitioning']
                   and self.wave_ended_play != self.play_id
                   and track_key((self.playback.get('track') or {}).get('id')) == track_key(t['id']))
        now = time.monotonic()
        if not playing:
            if self.wave_playing_at is not None:
                self.wave_played += now - self.wave_playing_at
                self.wave_playing_at = None
            return False
        if self.wave_playing_at is None:
            self.wave_playing_at = now
        if self.wave_started_play == self.play_id:
            return False
        self.wave_started_play = self.play_id
        self.radio.remember(t['id'])
        self.start_wave_session(t)
        self.radio_feedback('trackStarted', t)
        return True

    def start_wave_session(self, t):
        session = t['_wave'][0]
        if session not in self.wave_started_sessions:
            self.wave_started_sessions.add(session)
            self.radio_feedback('radioStarted', t)

    def end_wave_track(self, kind, t):
        if not (self.radio and self.play_id and t.get('_wave') and self.wave_ended_play != self.play_id):
            return
        started = self.wave_started_play == self.play_id
        if not started and kind != 'skip':
            return
        self.start_wave_session(t)
        self.wave_ended_play = self.play_id
        self.radio_feedback(kind, t, self.wave_seconds() if started else 0)

    def radio_feedback(self, kind, t, played=None):
        ref = t.get('_wave')
        context = self.radio
        if not context or not ref or self.demo:
            return
        context.queue_feedback(ref, kind, None if kind == 'radioStarted' else t['id'], played)
        self.schedule_wave_feedback(context)

    def schedule_wave_feedback(self, context):
        if not context.pending_feedback or (context.feedback_task and not context.feedback_task.done()):
            return

        async def send():
            # Give an imminent refill a chance to take the events in its own request.
            await asyncio.sleep(.2)
            if not await context.flush_feedback() and self.music.client is context.client:
                self.feedback_error = 'Не удалось отправить обратную связь «Моей волне».'
                self.publish()

        context.feedback_task = self.spawn(send())

    def wave_tail(self):
        return self.queue.tracks[max(0, self.queue.index):]

    def wave_needed(self):
        ahead = sum(t['available'] and not (self.block_explicit and t.get('explicit')) for t in self.wave_tail()[1:])
        return max(0, WAVE_AHEAD - ahead)

    async def topup_radio(self, max_batches=1, fill_preview=False):
        context = self.radio
        if not context:
            return
        epoch = self.operation_epoch

        def valid():
            return self.radio is context and self.queue.owned and self.operation_epoch == epoch

        for _ in range(2 if fill_preview else 1):
            try:
                additions = await context.fill(self.wave_tail, self.wave_needed, self.block_explicit,
                                               max_batches, valid, start_early=True)
            finally:
                self.schedule_wave_feedback(context)
            if not additions or not valid():
                return
            trim = min(max(0, len(self.queue.tracks) + len(additions) - 5000), self.queue.index)
            if trim:
                self.queue.tracks = self.queue.tracks[trim:]
                self.queue.index -= trim
            self.queue.add(additions)
            self.publish(True)
            if not self.wave_needed():
                return

    def schedule_wave_refill(self):
        context = self.radio
        if not context or self.demo or (context.refill_task and not context.refill_task.done()):
            return
        if not self.wave_needed():
            return
        context.refill_task = self.spawn(self.topup_radio(fill_preview=True))

    def capture_device_volume(self):
        if self.volume_backup is None and self.volume_device is not None:
            capture = getattr(self.volume_device, 'capture', self.volume_device.read)
            self.volume_backup = capture()

    def restore_device_volume(self):
        if self.volume_backup is None or self.volume_device is None:
            return
        saved, self.volume_backup = self.volume_backup, None
        try:
            restore = getattr(self.volume_device, 'restore', self.volume_device.write)
            self.volume_seen = restore(saved)
        except Exception:
            emit('notice', {'message': 'Не удалось восстановить громкость прежнего аудиовыхода: проверь, подключён ли он.'})
        self.volume_route = None

    async def volume_tick(self):
        if not self.sync_volume or self.demo or self.volume_device is None:
            return
        if self.output == 'station' and self.connection != 'connected':
            self.restore_device_volume()
            return
        if self.output == 'local': self.restore_device_volume()
        route = (self.output, self.device_id if self.output == 'station' else None)
        level = self.volume_device.read()
        if route != self.volume_route:
            self.volume_route = route
            self.volume_seen = level
            if self.output == 'local':
                self.playback['volume'] = level
                emit('local', {'action': 'volume', 'value': 1})
                self.publish()
            elif self.connection == 'connected':
                self.capture_device_volume()
                self.volume_seen = self.volume_device.write(self.playback['volume'])
            return
        if self.volume_seen is not None and abs(level - self.volume_seen) > .004:
            self.volume_seen = level
            await self.control('volume', level)
        elif abs(self.playback['volume'] - level) > .009:
            self.volume_seen = self.volume_device.write(self.playback['volume'])

    async def tick(self):
        while True:
            await asyncio.sleep(.2)
            try:
                await self.volume_tick()
            except Exception:
                self.restore_device_volume()
                self.sync_volume = False
                emit('notice', {'message': 'Синхронизация громкости недоступна для этого аудиовыхода.'})
                emit('local', {'action': 'volume', 'value': self.playback['volume']})
                self.publish(True)
            if self.demo and self.playback['playing']:
                if self.current_position() >= self.playback['duration']:
                    await self.advance(automatic=True)
                self.publish(playback_only=True)
            elif self.output == 'station' and self.queue.owned and self.connection == 'connected' and not self.advancing:
                p = self.playback
                # Require fresh device evidence. Never advance a sleeping/disconnected Station on a wall-clock timer.
                fresh = time.monotonic() - self.last_station_at < 2.5
                finished = p['duration'] > 0 and self.current_position() >= p['duration'] - .12
                if fresh and (self.station_local_ended or (finished and (p['playing'] or p['position'] >= p['duration']))) and not p['transitioning'] and time.monotonic() > self.starting_until:
                    self.station_local_ended = False
                    self.spawn(self.advance(automatic=True))

    async def rpc(self, method, p):
        if method == "powerStatus":
            return {"saving": await asyncio.to_thread(saving_status)}
        epoch = self.operation_epoch
        if method == 'setAudioQuality':
            self.downloads.set_quality(p.get('quality'))
            self.publish()
            return self.snapshot()
        if method == 'downloadSummary':
            return self.downloads.summary()
        if method == 'downloadBrowse':
            return self.downloads.browse(p.get('kind', 'tracks'), max(0, int(p.get('offset', 0))),
                                         max(1, min(200, int(p.get('limit', 100)))))
        if method in ('downloadStart', 'downloadStatus', 'downloadDetail', 'downloadRetry', 'downloadRemove', 'downloadPlay'):
            kind = p.get('kind', 'track')
            id_ = track_key(p.get('id')) if kind == 'track' else p.get('id')
            owner = p.get('owner') or (self.profile or {}).get('uid')
            key = None if method == 'downloadPlay' and kind == 'tracks' else target_key(kind, id_, owner)
            if method == 'downloadStart':
                return await self.enqueue_download(key)
            if method == 'downloadStatus':
                return self.downloads.status(key)
            if method == 'downloadDetail':
                return self.downloads.detail(key)
            if method == 'downloadRetry':
                self.require_music()
                if self.demo or not self.profile:
                    raise ValueError('Сначала войди в Яндекс Музыку.')
                result = self.downloads.retry(key, str(self.profile['uid']))
                self.start_downloads()
                return result
            if method == 'downloadRemove':
                return self.downloads.remove(key)
            if self.demo:
                raise ValueError('Выйди из режима знакомства, чтобы слушать скачанное.')
            if kind == 'track':
                cached = self.downloads.cached(id_)
                tracks = [dict(cached, offlineOnly=True)] if cached else []
                source = 'Скачанное'
            else:
                detail = self.downloads.detail(key) if key else None
                tracks = self.downloads.playable(key)
                source = detail['title'] if detail else 'Скачанное'
            if not tracks:
                raise ValueError('Здесь пока нет скачанных треков.')
            if self.output == 'station' and self.connection != 'connected':
                await self.rpc('output', {'output': 'local', 'transfer': False})
            return await self.play_tracks(tracks, int(p.get('index', 0)), source, p.get('shuffle') is True)
        if method == 'localSummary': return self.local_library.summary()
        if method == 'localBrowse':
            if p.get('kind') == 'playlists': return {'cards': self.local_library.playlists(), 'tracks': []}
            return self.local_library.browse(kind=p.get('kind', 'albums'), query=str(p.get('query', ''))[:300], id_=p.get('id', ''), offset=p.get('offset', 0), limit=p.get('limit', 100), cover=self.local_media.cover)
        if method == 'localAddFolder':
            id_ = self.local_library.add_folder(p['path'])
            await self.local_library.scan(id_)
            return self.local_library.summary()
        if method == 'localRestoreFolder':
            await self.local_library.restore_folder(p['id'], p['path'])
            return self.local_library.summary()
        if method == 'localLocateFile':
            await asyncio.to_thread(self.local_library.locate_file, p['id'], p['path'])
            return self.local_library.track(p['id'], self.local_media.cover)
        if method == 'localAttachLyrics':
            self.local_library.attach_lyrics(p['id'], p['path'])
            return True
        if method == 'localFileInfo':
            return {**self.local_library.track(p['id'], self.local_media.cover), 'path': str(self.local_library.path(p['id'], require=False))}
        if method == 'localRescan':
            for folder in self.local_library.summary()['folders']:
                if not p.get('id') or folder['id'] == p['id']: await self.local_library.scan(folder['id'])
            return self.local_library.summary()
        if method == 'localRemoveFolder':
            await self.local_library.remove_folder(p['id'])
            return self.local_library.summary()
        if method == 'localLiked': return self.local_library.liked(self.local_media.cover)
        if method == 'localCreatePlaylist': return self.local_library.create_playlist(p['title'])
        if method == 'localPlaylistAdd':
            tracks = p.get('tracks') or []
            if any(not re_valid_track(t) for t in tracks): raise ValueError('Некорректные треки.')
            data = self.local_library.playlist(p['id'], self.local_media.cover, append=tracks)
            self.local_library.notify()
            return data
        if method == 'collection' and local_id(p.get('id')):
            if p['id'] == 'local-all-liked':
                local = self.local_library.liked(self.local_media.cover)
                remote = await self.music.liked(0, 5000) if self.music.client else {'tracks': [], 'total': 0}
                return {'title': 'Мне нравится', 'tracks': (remote['tracks'] + local['tracks'])[:5000], 'total': remote['total'] + local['total']}
            if p['id'] == 'local-liked': return self.local_library.liked(self.local_media.cover)
            if p['id'].startswith('local-playlist-'): return self.local_library.playlist(p['id'], self.local_media.cover)
            return self.local_library.browse(id_=p['id'], limit=5000, cover=self.local_media.cover)
        if method == 'lyrics' and local_id(p.get('id')): return self.local_library.lyrics(p['id'])
        if method == 'like' and local_id(p.get('id')):
            if not isinstance(p.get('liked'), bool): raise ValueError('Некорректное значение лайка.')
            self.local_library.like(p['id'], p['liked'])
            for t in self.queue.tracks:
                if t['id'] == p['id']: t['liked'] = p['liked']
            if self.playback.get('track') and self.playback['track']['id'] == p['id']: self.playback['track']['liked'] = p['liked']
            self.publish(True)
            return True
        if method == 'prepareShutdown':
            self.checkpoint_wave(force=True)
            await self.stop_downloads()
            self.restore_device_volume()
            return True
        if method == 'setVolumeSync':
            enabled = p.get('enabled') is True
            if enabled and not self.demo:
                if self.volume_device is None:
                    from system_volume import native_volume
                    self.volume_device = native_volume()
                self.volume_seen = self.volume_device.read()
                if self.output == 'local': self.playback['volume'] = self.volume_seen
                else:
                    self.capture_device_volume()
                    self.volume_seen = self.volume_device.write(self.playback['volume'])
            if not enabled: self.restore_device_volume()
            self.sync_volume = enabled
            self.volume_route = (self.output, self.device_id if self.output == 'station' else None)
            emit('local', {'action': 'volume', 'value': 1 if enabled else self.playback['volume']})
            self.publish(True)
            return self.snapshot()
        if method == 'waveStream':
            # A read-only analysis stream for the current remote track only.
            current = self.playback.get('track')
            id_ = str(p.get('trackId') or '')
            if self.demo or self.output != 'station' or self.connection != 'connected' or not current or str(current['id']) != id_:
                raise ValueError('Поток анализа больше не соответствует треку Станции.')
            url = await self.stream(id_)
            self.require_operation(epoch)
            if self.connection != 'connected' or self.output != 'station' or not self.playback.get('track') or str(self.playback['track']['id']) != id_:
                raise ActionSuperseded('Трек Станции изменился.')
            local = local_id(id_) or url.startswith(self.local_media.loopback + '/')
            return {'url': url, **({'local': True} if local else {})}
        if method == 'snapshot':
            return self.snapshot()
        if method == 'boot':
            saved = p.get('saved') or {}
            self.block_explicit = saved.get('blockExplicit') is True
            for uid, modes in (saved.get('waveHistory') or {}).items():
                if isinstance(modes, dict):
                    self.wave_history[uid] = {
                        mode: [id_ for id_ in ids[-WAVE_HISTORY:] if isinstance(id_, str)]
                        for mode, ids in modes.items() if isinstance(ids, list)
                    }
            if saved.get('syncVolume') is True:
                try:
                    from system_volume import native_volume
                    self.volume_device = native_volume()
                    self.volume_seen = self.volume_device.read()
                    self.sync_volume = True
                except Exception:
                    emit('notice', {'message': 'Системная громкость недоступна. Синхронизация выключена.'})
            q = saved.get('queue') or {}
            saved_tracks = q.get('tracks', [])
            self.queue.tracks = [{k: v for k, v in t.items() if k != '_wave'} for t in saved_tracks]
            self.queue.ensure_entries()
            self.queue.original = self.queue.tracks.copy()
            self.queue.index = min(max(-1, int(q.get('index', -1))), len(self.queue.tracks) - 1)
            self.queue.repeat = q.get('repeat', 'off')
            self.queue.source = q.get('source', 'Сохранённая очередь')
            self.hosts = saved.get('hosts', {})
            credentials = p.get('credentials') or {}
            self.cookie = credentials.get('cookie', '')
            self.refresh_token = credentials.get('refreshToken', '')
            token = credentials.get('musicToken', '')
            if token:
                try:
                    await self.login_music(token)
                    self.restore_wave(saved, saved_tracks)
                except Exception:
                    emit('notice', {'message': 'Сохранённый вход в Музыку истёк. Войди заново.'})
            if self.cookie or self.music_token:
                try:
                    await self.refresh_devices()
                    if saved.get('deviceId'):
                        await self.connect(saved['deviceId'])
                except Exception as e:
                    emit('notice', {'message': safe_error(e)})
            self.publish()
            return self.snapshot()
        if method == 'setContentFilter':
            if not isinstance(p.get('enabled'), bool):
                raise ValueError('Некорректное значение фильтра.')
            if self.block_explicit != p['enabled']:
                self.operation_epoch += 1
            self.block_explicit = p['enabled']
            self.publish(True)
            if self.block_explicit and self.playback.get('track') and self.playback['playing']:
                try:
                    await self.check_content(self.playback['track'])
                except Exception:
                    await self.control('pause')
            return self.snapshot()
        if method == 'demo':
            await self.stop_downloads()
            self.restore_device_volume()
            self.operation_epoch += 1
            if self.station:
                await self.station.close()
                self.station = None
            emit('local', {'action': 'pause'})
            self.demo = True
            self.demo_albums = []
            self.profile = {'name': 'Режим знакомства', 'uid': 'demo', 'plus': True}
            self.output = 'local'
            self.devices = [{'id': 'demo-midi', 'name': 'Станция Миди · пример', 'platform': 'yandexmidi'}]
            self.queue.replace(DEMO_TRACKS, 0, 'Лад Session · пример')
            self.radio = None
            self.playback.update({'track': DEMO_TRACKS[0], 'playing': False, 'position': 0, 'duration': 216, 'transitioning': False})
            self.publish()
            return self.snapshot()
        if method == 'logout':
            await self.stop_downloads()
            self.restore_device_volume()
            self.operation_epoch += 1
            emit('local', {'action': 'pause'})
            if self.station:
                await self.station.close()
                self.station = None
            self.demo = False
            self.music = Music()
            self.profile = None
            self.cookie = self.music_token = self.refresh_token = ''
            self.devices = []
            self.hosts = {}
            self.device_id = None
            self.output = 'local'
            self.connection = 'disconnected'
            self.queue = Queue()
            self.radio = None
            self.playback.update({'track': None, 'playing': False, 'position': 0, 'duration': 0})
            self.credentials()
            self.publish(True)
            return self.snapshot()
        if method == 'loginToken':
            profile = await self.login_music(p['token'].strip())
            self.spawn(self.refresh_devices())
            return profile
        if method == 'stationSession':
            return await self.station_session(p['cookie'])
        if method == 'authStart':
            self.auth_client = ClientAsync()
            self.auth_code = await self.auth_client.request_device_code(device_name='Лад · Music for Station')
            self.auth_deadline = time.monotonic() + self.auth_code.expires_in
            return {'url': self.auth_code.verification_url, 'code': self.auth_code.user_code,
                    'interval': self.auth_code.interval or 5, 'expiresIn': self.auth_code.expires_in}
        if method == 'authPoll':
            if not self.auth_code or time.monotonic() > self.auth_deadline:
                raise ValueError('Код входа истёк. Запроси новый.')
            token = await self.auth_client.poll_device_token(self.auth_code.device_code)
            if token:
                self.refresh_token = token.refresh_token or ''
                await self.login_music(token.access_token)
                self.auth_code = None
                self.spawn(self.refresh_devices())
                return {'done': True}
            return {'done': False}
        if method == 'devices':
            if self.demo:
                return [{'id': 'demo-midi', 'name': 'Станция Миди · пример', 'platform': 'yandexmidi', 'host': None}]
            return await self.refresh_devices()
        if method == 'connect':
            if self.demo:
                self.devices = [{'id': 'demo-midi', 'name': 'Станция Миди · пример', 'platform': 'yandexmidi'}]
                self.device_id = 'demo-midi'
                self.connection = 'connected'
                self.publish()
                return self.snapshot()
            async with self.lock:
                self.require_operation(epoch)
                return await self.connect(p['id'], p.get('host'), p.get('identity'), p.get('allowAmbiguous', False))
        if method == 'output':
            async with self.lock:
                self.require_operation(epoch)
                target = p['output']
                if target not in ('local', 'station'):
                    raise ValueError('Неизвестное устройство.')
                if target == self.output:
                    return self.snapshot()
                if (p.get('transfer', True) and self.output == 'station' and target == 'local'
                        and self.playback['track'] and not self.queue.owned and not self.demo):
                    self.require_music()
                    values = await self.music.client.tracks(self.playback['track']['id'])
                    if values:
                        self.queue.replace([track(values[0])], 0, 'Со Станции')
                if target == 'station' and not self.demo and self.connection != 'connected':
                    raise ValueError('Сначала выбери и подключи Станцию.')
                old = self.output
                pos, playing = self.current_position(), self.playback['playing']
                previous_playback = copy.deepcopy(self.playback)
                if old == 'local': self.local_volume_backup = self.playback['volume']
                if target == 'local':
                    self.restore_device_volume()
                    if self.sync_volume and self.volume_device is not None:
                        self.playback['volume'] = self.volume_device.read()
                    elif self.local_volume_backup is not None:
                        self.playback['volume'] = self.local_volume_backup
                transferring = p.get('transfer', True) and self.queue.current and self.queue.owned
                if transferring and target == 'local' and not self.demo:
                    self.handoff_ready = (asyncio.Event(), playing)
                try:
                    if transferring:
                        await self.start_track(self.queue.index, pos, paused=not playing, resume_play=True, destination=target)
                        if self.handoff_ready:
                            await asyncio.wait_for(self.handoff_ready[0].wait(), 10)
                            self.require_operation(epoch)
                            if self.failed_audio_generation == self.generation:
                                raise ValueError('Компьютер не смог открыть аудио.')
                        if old == 'station' and not self.demo and self.station and playing:
                            await self.station.stop_confirmed()
                            self.require_operation(epoch)
                    else:
                        self.output = target
                        if target == 'station' and self.station_playback:
                            self.playback = self.station_playback.copy()
                        else:
                            self.playback.update({'track': None, 'playing': False, 'position': 0, 'duration': 0})
                except (Exception, asyncio.CancelledError):
                    if target == 'local':
                        emit('local', {'action': 'pause'})
                    elif self.handoff_station_started and self.station and not self.demo:
                        with suppress(Exception):
                            await self.station.command({'command': 'stop'})
                    if self.operation_epoch == epoch:
                        self.output = old
                        self.playback = (self.station_playback or previous_playback).copy() if old == 'station' else previous_playback
                        self.publish(True)
                    raise
                finally:
                    self.handoff_ready = None
                    self.handoff_station_started = False
                if old == 'local':
                    emit('local', {'action': 'pause'})
                self.publish(True)
                return self.snapshot()
        if method == 'localState':
            if self.output != 'local' or self.demo or p.get('generation') != self.generation:
                return None
            was_playing, old_position = self.playback['playing'], self.playback['position']
            self.playback.update({'playing': bool(p.get('playing')), 'position': max(0, float(p.get('position', 0))),
                'duration': float(p.get('duration') or self.playback['duration']), 'positionAt': time.time() * 1000,
                'transitioning': bool(p.get('loading'))})
            now = time.monotonic()
            if self.last_local_report is not None:
                self.total_played += min(2, now - self.last_local_report)
            self.last_local_report = now if self.playback['playing'] and not self.playback['transitioning'] else None
            self.publish(playback_only=True)
            if self.handoff_ready and not self.playback['transitioning']:
                ready, must_play = self.handoff_ready
                if not must_play or self.playback['playing']:
                    ready.set()
            if not self.playback['playing'] and (was_playing or abs(self.playback['position'] - old_position) > .25):
                self.checkpoint_wave(force=True)
            return None
        if method == 'localEnded':
            if self.output == 'local' and p.get('generation') == self.generation:
                await self.advance(automatic=True, local_generation=p['generation'])
            return None
        if method == 'localError':
            if self.output != 'local' or p.get('generation') != self.generation or self.demo:
                return None
            self.failed_audio_generation = self.generation
            self.playback.update({'playing': False, 'transitioning': False})
            self.publish(playback_only=True)
            if self.handoff_ready:
                self.handoff_ready[0].set()
                return None
            current = self.queue.current
            if (self.queue.owned and current and not local_id(current['id']) and not self.downloads.has(current['id'])
                    and self.play_id and self.retried_audio_play != self.play_id and p.get('code') in (2, 4)):
                async with self.lock:
                    if (p.get('generation') != self.generation or self.operation_epoch != epoch
                            or self.retried_audio_play == self.play_id):
                        return None
                    self.retried_audio_play = self.play_id
                    try:
                        await self.start_track(self.queue.index, self.current_position(), resume_play=True)
                        return None
                    except AudioUnavailable:
                        if self.radio:
                            self.queue.current['available'] = False
                    except ActionSuperseded:
                        return None
                    except Exception:
                        pass
                if self.radio and self.queue.current and not self.queue.current['available']:
                    await self.advance(failed_current=True)
                    return None
            emit('notice', {'message': 'Не удалось воспроизвести аудио. Нажми Play, чтобы заново получить ссылку.'})
            return None
        if method == 'control':
            await self.control(p['action'], p.get('value'))
            return self.snapshot()
        if method == 'play':
            tracks = p.get('tracks') or []
            if p.get('collection') == 'liked' and not self.demo:
                first = await self.music.liked(0, 5000)
                tracks = first['tracks']
            if len(tracks) > 5000 or any(not re_valid_track(t, self.demo) for t in tracks):
                raise ValueError('Некорректный список треков.')
            self.require_operation(epoch)
            return await self.play_tracks(tracks, int(p.get('index', 0)), str(p.get('source', 'Очередь Лад'))[:200])
        if method == 'queue':
            async with self.lock:
                action = p['action']
                if action == 'jump':
                    self.require_operation(epoch)
                    self.queue.ensure_entries()
                    index = self.queue.entry_index(p['entryId']) if p.get('entryId') else int(p['index'])
                    if not 0 <= index < len(self.queue.tracks):
                        raise ValueError('Выбери трек в очереди.')
                    entry_id = self.queue.tracks[index]['queueEntryId']
                    if self.queue.current and index != self.queue.index:
                        self.end_wave_track('skip', self.queue.current)
                    self.require_operation(epoch)
                    # Resolve again after network waits: shuffle can move this occurrence.
                    await self.start_track(self.queue.entry_index(entry_id))
                elif action == 'move':
                    if p.get('entryId'):
                        from_ = self.queue.entry_index(p['entryId'])
                        if 'beforeEntryId' in p:
                            rest = [t for t in self.queue.tracks if t['queueEntryId'] != p['entryId']]
                            before = p['beforeEntryId']
                            to = len(rest) if before is None else next((i for i, t in enumerate(rest) if t['queueEntryId'] == before), -1)
                        else:
                            to = from_ + int(p.get('delta', 0))
                        if not 0 <= to < len(self.queue.tracks):
                            raise ValueError('Очередь изменилась. Выбери место ещё раз.')
                        self.queue.move(from_, to)
                    else:
                        self.queue.move(int(p['from']), int(p['to']))
                elif action == 'remove':
                    self.queue.remove(self.queue.entry_index(p['entryId']) if p.get('entryId') else int(p['index']))
                elif action == 'add':
                    tracks = p['tracks']
                    if len(self.queue.tracks) + len(tracks) > 5000 or any(not re_valid_track(t, self.demo) for t in tracks):
                        raise ValueError('Слишком большая очередь или некорректный трек.')
                    self.queue.add([{k: v for k, v in t.items() if k != '_wave'} for t in tracks], bool(p.get('next')))
                elif action == 'clear':
                    # Keep current song, clear only the upcoming queue.
                    current = self.queue.current
                    self.queue.tracks = [current] if current else []
                    self.queue.index = 0 if current else -1
                    self.radio = None
                self.publish(True)
            return self.snapshot()
        if method == 'lyrics':
            if self.demo:
                return {'synced': True, 'lines': [{'time': i * 32, 'text': t} for i, t in enumerate(DEMO_LINES)],
                        'writers': ['Демонстрационный текст Лад'], 'provider': None}
            self.require_music()
            return await self.music.lyrics(p['id'])
        if self.demo:
            if method == 'releases':
                return {'releases': [{**demo_cards()[0], 'type': 'album', 'id': 'demo-release',
                    'title': 'Первый свет', 'releaseDate': date.today().isoformat(), 'releaseType': 'single',
                    'releaseArtist': {'id': 'demo-artist', 'type': 'artist', 'title': 'Лад Session'}}],
                    'basis': 'Пример новых релизов · без данных аккаунта'}
            if method == 'artist':
                return {'title': 'Лад Session', 'artist': {'id': 'demo-artist', 'type': 'artist', 'title': 'Лад Session'},
                        'tracks': DEMO_TRACKS, 'albums': [{**demo_cards()[i % 4], 'id': f'demo-album-{i}', 'type': 'album', 'title': f'Альбом {i + 1}', 'year': 2026 - i} for i in range(9)],
                        'followed': self.demo_followed, 'listeners': None}
            if method == 'artistTracks':
                all_tracks = DEMO_TRACKS + [{**DEMO_TRACKS[i % len(DEMO_TRACKS)], 'id': f'demo-{i + len(DEMO_TRACKS)}',
                    'title': f'Ещё один трек {i + 1}'} for i in range(56)]
                page = max(0, int(p.get('page', 0)))
                return {'tracks': all_tracks[page * 50:(page + 1) * 50], 'page': page, 'hasMore': (page + 1) * 50 < len(all_tracks)}
            if method == 'artistAlbums':
                return {'albums': [{**demo_cards()[0], 'type': 'album', 'year': 2026}], 'page': 0, 'hasMore': False}
            if method == 'artistLike':
                if not isinstance(p.get('liked'), bool): raise ValueError('Некорректный лайк.')
                self.demo_followed = p['liked']
                return True
            if method == 'dislikes':
                values = [t for t in DEMO_TRACKS if t.get('disliked')]
                return {'tracks': values, 'total': len(values)}
            if method == 'search':
                matches = [t for t in DEMO_TRACKS if p['query'].lower() in (t['title'] + ' ' + t['artist']).lower()]
                return {'tracks': matches, 'albums': [], 'playlists': [], 'artists': [], 'page': 0, 'total': len(matches)}
            if method == 'liked':
                return {'tracks': [t for t in DEMO_TRACKS if t.get('liked')], 'total': 3}
            if method == 'library':
                return {'playlists': demo_cards(), 'albums': self.demo_albums, 'ownPlaylists': demo_cards(), 'likedPlaylists': [],
                        'artists': [{'id': 'demo-artist', 'type': 'artist', 'title': 'Лад Session', 'subtitle': 'Исполнитель'}]}
            if method == 'home':
                return {'cards': demo_cards(), 'tracks': DEMO_TRACKS, 'tracksTitle': 'Продолжить слушать'}
            if method in ('collection', 'link'):
                return {'title': ('Тихий город' if p.get('type') == 'album' else 'Лад Session'), 'tracks': DEMO_TRACKS}
            if method == 'albumLike':
                if not isinstance(p.get('liked'), bool):
                    raise ValueError('Некорректное значение лайка.')
                self.demo_albums = [a for a in self.demo_albums if a['id'] != p['id']]
                if p['liked']:
                    self.demo_albums.append({**p.get('card', {}), 'id': p['id'], 'type': 'album'})
                return True
            if method in ('like', 'dislike'):
                key = 'liked' if method == 'like' else 'disliked'
                if not isinstance(p.get(key), bool): raise ValueError('Некорректная отметка.')
                for t in [*DEMO_TRACKS, *self.queue.tracks]:
                    if t['id'] == p['id']:
                        t[key] = p[key]
                        if p[key]: t['disliked' if key == 'liked' else 'liked'] = False
                if (self.playback.get('track') or {}).get('id') == p['id']:
                    self.playback['track'][key] = p[key]
                    if p[key]: self.playback['track']['disliked' if key == 'liked' else 'liked'] = False
                self.publish(True)
                if method == 'dislike' and p[key] and (self.queue.current or {}).get('id') == p['id']:
                    await self.advance(1, expected_entry=(self.queue.current or {}).get('queueEntryId'))
                return True
            if method == 'wave':
                self.queue.replace(DEMO_TRACKS, 0, 'Моя волна · пример')
                await self.start_track(0)
                return self.snapshot()
        self.require_music()
        if method == 'waveSettings':
            async with self.lock:
                result = await self.music.wave_settings(p.get('settings'))
                if p.get('settings') is not None and self.radio and self.queue.owned and self.queue.current:
                    current = self.queue.current
                    context = await self.new_wave(p['settings'])
                    additions = await context.fill(lambda: [current], lambda: WAVE_AHEAD,
                                                   self.block_explicit, search_limit(self.block_explicit),
                                                   lambda: self.operation_epoch == epoch, start_early=True)
                    self.require_operation(epoch)
                    if not additions:
                        raise ValueError('Настройки сохранены. Яндекс пока не вернул новые треки; прежняя очередь сохранена.')
                    self.queue.tracks = self.queue.tracks[:self.queue.index + 1] + additions
                    self.queue.shuffled = False
                    self.queue.original = []
                    self.radio = context
                    if self.play_id and self.wave_started_play == self.play_id:
                        context.remember(current['id'])
                    self.publish(True)
                    self.schedule_wave_refill()
                return result
        if method == 'releases':
            if p.get('refresh'): self.music.cache.pop('releases', None)
            return await self.music.releases()
        if method == 'artist':
            return await self.music.artist_info(p['id'])
        if method == 'artistTracks':
            return await self.music.artist_tracks(p['id'], max(0, int(p.get('page', 0))))
        if method == 'artistAlbums':
            return await self.music.artist_albums(p['id'], max(0, int(p.get('page', 0))))
        if method == 'artistLike':
            if not str(p.get('id', '')).isdigit() or not isinstance(p.get('liked'), bool):
                raise ValueError('Некорректный исполнитель или лайк.')
            result = await (self.music.client.users_likes_artists_add(p['id']) if p['liked'] else self.music.client.users_likes_artists_remove(p['id']))
            if not result: raise ValueError('Яндекс не подтвердил лайк исполнителя.')
            self.music.cache.pop('releases', None)
            return True
        if method == 'dislikes':
            return await self.music.dislikes(max(0, int(p.get('offset', 0))), min(100, max(1, int(p.get('limit', 100)))))
        if method == 'search':
            return await self.music.search(p['query'][:300], int(p.get('page', 0)), p.get('type', 'all'))
        if method == 'liked':
            return await self.music.liked(max(0, int(p.get('offset', 0))), min(100, max(1, int(p.get('limit', 100)))))
        if method == 'home':
            return await self.music.home()
        if method == 'library':
            return await self.music.library()
        if method == 'collection':
            return await self.music.collection(p['type'], p['id'], p.get('owner'), int(p.get('page', 0)))
        if method == 'link':
            return await self.music.from_link(p['url'])
        if method == 'albumLike':
            if not isinstance(p.get('liked'), bool) or not str(p.get('id', '')).isdigit():
                raise ValueError('Некорректный альбом или значение лайка.')
            result = await (self.music.client.users_likes_albums_add(p['id']) if p['liked'] else self.music.client.users_likes_albums_remove(p['id']))
            if not result:
                raise ValueError('Яндекс Музыка не сохранила лайк альбома. Попробуй ещё раз.')
            return True
        if method in ('like', 'dislike'):
            key = 'liked' if method == 'like' else 'disliked'
            async with self.rating_lock:
                current = self.queue.current
                entry = current.get('queueEntryId') if self.queue.owned and current and current['id'] == p.get('id') else None
                await self.music.set_rating(p.get('id'), key, p.get(key))
                self.require_operation(epoch)
                for t in [*self.queue.tracks, self.playback.get('track') or {}]:
                    if t.get('id') == p['id']:
                        t[key] = p[key]
                        if p[key]: t['disliked' if key == 'liked' else 'liked'] = False
                if entry and current.get('_wave'):
                    self.radio_feedback(method if p[key] else f'un{method}', current,
                                        self.wave_seconds() if method == 'dislike' and p[key] else None)
                self.publish(True)
                skip = method == 'dislike' and p[key] and entry and (self.queue.current or {}).get('queueEntryId') == entry
            if skip:
                try:
                    await self.advance(1, expected_entry=entry)
                except Exception:
                    emit('notice', {'message': 'Дизлайк сохранён. Не удалось включить следующий трек.'})
            return True
        if method == 'wave':
            async with self.lock:
                context = await self.new_wave()
                tracks = await context.fill(lambda: [], lambda: WAVE_AHEAD + 1,
                                            self.block_explicit, search_limit(self.block_explicit),
                                            lambda: self.operation_epoch == epoch, start_early=True)
                self.require_operation(epoch)
                if not tracks:
                    raise ValueError('Моя волна пока не вернула подходящие треки. Попробуй ещё раз.')
                old, old_radio = copy.deepcopy(self.queue), self.radio
                self.require_operation(epoch)
                self.queue.replace(tracks, 0, 'Моя волна')
                self.radio = context
                try:
                    await self.start_track(0)
                except Exception:
                    if self.operation_epoch == epoch:
                        self.queue, self.radio = old, old_radio
                    raise
            return self.snapshot()
        raise ValueError('Неизвестное действие.')

    async def close(self):
        self.restore_device_volume()
        if self.station:
            await self.station.close()
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.local_media.close()
        self.downloads.close()
        await self.local_library.close()
        await self.session.close()


def demo_cards():
    return [{'type': 'playlist', 'id': f'demo-{i}', 'title': t, 'subtitle': 'Лад Session · пример', 'art': i, 'owner': 'demo'}
            for i, t in enumerate(['Плейлист дня', 'Тихий город', 'После полуночи', 'Ближе к свету'])]


def re_valid_track(t, demo=False):
    return isinstance(t, dict) and bool(re.fullmatch(r'(?:\d+(:\d+)?|local-track-[a-f0-9]{32})' if not demo else r'demo-\d+', str(t.get('id', '')))) and isinstance(t.get('duration'), (int, float)) and math.isfinite(t['duration'])


async def rpc_lines():
    # Windows Proactor cannot register an ordinary inherited stdin pipe using connect_read_pipe.
    # A single reader thread preserves the asynchronous command loop and works with packaged stdio.
    while True:
        line = await asyncio.to_thread(sys.stdin.buffer.readline, 8 * 1024 * 1024)
        if not line:
            return
        yield line


async def main():
    app = App()
    await app.setup()
    emit('ready', {})
    async def handle(data):
        try:
            value = await app.rpc(data['method'], data.get('params') or {})
            print(json.dumps({'id': data['id'], 'result': value}, ensure_ascii=False), flush=True)
        except ActionSuperseded:
            print(json.dumps({'id': data.get('id'), 'result': app.snapshot()}, ensure_ascii=False), flush=True)
        except Exception as error:
            print(json.dumps({'id': data.get('id'), 'error': safe_error(error)}, ensure_ascii=False), flush=True)
    pending = set()
    try:
        async for line in rpc_lines():
            try:
                data = json.loads(line)
                task = asyncio.create_task(handle(data))
                pending.add(task)
                task.add_done_callback(pending.discard)
            except (json.JSONDecodeError, KeyError):
                continue
    finally:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await app.close()


if __name__ == '__main__':
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    asyncio.run(main())
