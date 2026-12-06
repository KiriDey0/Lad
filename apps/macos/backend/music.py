# SPDX-License-Identifier: AGPL-3.0-only
"""Yandex Music catalog, library and lyrics, using yandex-music (LGPL-3.0)."""
import asyncio
import re
import time
from collections import Counter
from datetime import date, timedelta
from yandex_music import ClientAsync
from core import cover_url, parse_lrc, track_key


def track(t):
    return {'id': str(t.id), 'title': t.title or 'Без названия',
            'artist': ', '.join(a.name for a in (t.artists or [])) or 'Неизвестный исполнитель',
            'artistId': str(t.artists[0].id) if t.artists else None,
            'artists': [{'id': str(a.id), 'name': a.name} for a in (t.artists or [])],
            'albumId': str(t.albums[0].id) if t.albums else None,
            'album': t.albums[0].title if t.albums else '',
            'duration': (t.duration_ms or 0) / 1000, 'cover': cover_url(t.cover_uri),
            'available': t.available is not False,
            'explicit': bool(getattr(t, 'explicit', False) or t.content_warning == 'explicit')}


def playlist(p):
    cover = getattr(p, 'cover', None)
    uri = getattr(cover, 'uri', None) or next(iter(getattr(cover, 'items_uri', None) or []), None)
    owner = getattr(p, 'owner', None)
    return {'type': 'playlist', 'id': str(p.kind), 'owner': str(owner.uid) if owner else '',
            'ownerLogin': getattr(owner, 'login', None) if owner else None,
            'title': p.title, 'subtitle': f'{p.track_count or 0} треков', 'cover': cover_url(uri)}


def album(a):
    return {'type': 'album', 'id': str(a.id), 'title': a.title,
            'subtitle': ', '.join(x.name for x in (a.artists or [])), 'cover': cover_url(a.cover_uri),
            'likesCount': getattr(a, 'likes_count', None),
            'year': a.year, 'releaseDate': getattr(a, 'release_date', None),
            'releaseType': a.type or 'album',
            'artists': [artist(x) for x in (a.artists or [])]}


def artist(a):
    return {'id': str(a.id), 'type': 'artist', 'title': a.name,
            'cover': cover_url(getattr(getattr(a, 'cover', None), 'uri', None))}


class Music:
    def __init__(self):
        self.client = None
        self.cache = {}
        self.rating_revision = 0
        self.rating_refresh = asyncio.Lock()

    async def login(self, token):
        client = await ClientAsync(token).init()
        self.client = client
        self.cache.clear()
        status = await client.account_status()
        return {'name': status.account.display_name or status.account.login,
                'uid': str(status.account.uid), 'plus': bool(status.plus and status.plus.has_plus)}

    def apply_cached_ratings(self, tracks):
        cached = self.cache.get('ratings')
        if not cached:
            return tracks
        for t in tracks:
            for name, ids in zip(('liked', 'disliked'), cached[1]):
                if ids is not None:
                    t[name] = track_key(t['id']) in ids
        return tracks

    async def ratings(self, tracks):
        client, revision = self.client, self.rating_revision
        if not client:
            return tracks
        async with self.rating_refresh:
            if self.client is not client or revision != self.rating_revision:
                return tracks
            cached = self.cache.get('ratings')
            if not cached or time.monotonic() - cached[0] > 30:
                async def fetch(name):
                    return await getattr(client, name)()
                values = await asyncio.gather(fetch('users_likes_tracks'), fetch('users_dislikes_tracks'),
                                              return_exceptions=True)
                if self.client is not client or revision != self.rating_revision:
                    return tracks
                sets = [None if isinstance(v, Exception) else {track_key(t.id) for t in (v.tracks if v else []) or []}
                        for v in values]
                self.cache['ratings'] = (time.monotonic(), sets)
        return self.apply_cached_ratings(tracks)

    async def set_rating(self, id_, kind, enabled):
        if not str(id_).isdigit() or not isinstance(enabled, bool):
            raise ValueError('Некорректная отметка трека.')
        prefix = 'users_likes_tracks' if kind == 'liked' else 'users_dislikes_tracks'
        method = getattr(self.client, prefix + ('_add' if enabled else '_remove'))
        if not await method(id_):
            raise ValueError('Яндекс не подтвердил изменение отметки.')
        # Yandex's add endpoints atomically clear the opposite mark.
        self.rating_revision += 1
        self.cache.pop('ratings', None)
        self.cache.pop('releases', None)
        return True

    async def dislikes(self, offset=0, limit=100):
        data = await self.client.users_dislikes_tracks()
        ids = [str(t.id) for t in (data.tracks if data else []) or []]
        found = await self.client.tracks(ids[offset:offset + limit]) if ids[offset:offset + limit] else []
        by_id = {str(t.id): t for t in found}
        return {'tracks': [{**(track(by_id[id_]) if id_ in by_id else {
                    'id': id_, 'title': 'Недоступный трек', 'artist': '', 'duration': 0, 'available': False}),
                    'disliked': True} for id_ in ids[offset:offset + limit]],
                'total': len(ids), 'offset': offset, 'nextOffset': min(len(ids), offset + limit)}

    async def artist_info(self, id_):
        info, ranked, followed = await asyncio.gather(self.client.artists_brief_info(id_),
            self.client.artists_direct_albums(id_, page_size=9, sort_by='rating'),
            self.client.users_likes_artists(), return_exceptions=True)
        if isinstance(info, Exception):
            raise info
        if not info or not info.artist:
            raise ValueError('Исполнитель недоступен.')
        a = info.artist
        return {'artist': artist(a), 'title': a.name,
                'tracks': await self.ratings([track(t) for t in info.popular_tracks or []]),
                'albums': [] if isinstance(ranked, Exception) else [album(x) for x in (ranked.albums if ranked else [])[:9]],
                'albumsError': 'Не удалось загрузить популярные альбомы' if isinstance(ranked, Exception) else '',
                'followed': None if isinstance(followed, Exception) else any(str((getattr(x, 'artist', None) or x).id) == str(id_) for x in followed or []),
                'listeners': getattr(info.stats, 'last_month_listeners', None)}

    async def artist_tracks(self, id_, page=0):
        result = await self.client.artists_tracks(id_, page=page, page_size=50)
        if result is None:
            raise ValueError('Не удалось загрузить треки исполнителя.')
        pager = result.pager
        return {'tracks': await self.ratings([track(t) for t in result.tracks or []]), 'page': page,
                'hasMore': bool(pager and (page + 1) * pager.per_page < pager.total)}

    async def artist_albums(self, id_, page=0):
        result = await self.client.artists_direct_albums(id_, page=page, page_size=24, sort_by='year')
        if result is None:
            raise ValueError('Дискография пока недоступна.')
        pager = result.pager
        return {'albums': [album(x) for x in result.albums or []], 'page': page,
                'hasMore': bool(pager and (page + 1) * pager.per_page < pager.total)}

    async def releases(self):
        cached = self.cache.get('releases')
        if cached and time.monotonic() - cached[0] < 900:
            return cached[1]
        # The generic new-releases landing is not a personal artist feed.
        # Build a bounded personal selection from explicit follows, history and liked tracks.
        followed, history, likes = await asyncio.gather(self.client.users_likes_artists(),
            self.client.music_history(full_models_count=100), self.liked(0, 100), return_exceptions=True)
        if all(isinstance(x, Exception) for x in (followed, history, likes)):
            raise ValueError('Не удалось загрузить исполнителей для новых релизов.')
        weights, artists = Counter(), {}
        def add(a, weight):
            key = str(a['id'])
            if not key.isdigit(): return
            artists[key] = {**artists.get(key, {}), **{k: v for k, v in a.items() if v is not None}}
            weights[key] += weight
        if not isinstance(followed, Exception):
            for x in followed or []:
                add(artist(getattr(x, 'artist', None) or x), 5)
        if not isinstance(history, Exception):
            for tab in getattr(history, 'history_tabs', None) or []:
                for group in tab.items or []:
                    for item in group.tracks or []:
                        model = getattr(item.data, 'full_model', None)
                        for a in getattr(model, 'artists', None) or []:
                            add(artist(a), 2)
        if not isinstance(likes, Exception):
            for t in likes['tracks']:
                for a in t['artists']:
                    add({'id': a['id'], 'type': 'artist', 'title': a['name']}, 1)
        gate = asyncio.Semaphore(4)
        today = date.today()
        cutoff = (today - timedelta(days=90)).isoformat()
        async def latest(id_):
            async with gate:
                result = await self.client.artists_direct_albums(id_, page_size=8, sort_by='year')
            releases = []
            for a in (result.albums if result else []) or []:
                released = (getattr(a, 'release_date', None) or '')[:10]
                if not cutoff <= released <= today.isoformat(): continue
                primary = next((artist(x) for x in a.artists or [] if str(x.id) == id_), {})
                releases.append({**album(a), 'releaseArtist': {**artists[id_], **{k: v for k, v in primary.items() if v is not None}}})
            return releases
        results = await asyncio.gather(*(latest(id_) for id_, _ in weights.most_common(24)), return_exceptions=True)
        if results and all(isinstance(r, Exception) for r in results):
            raise ValueError('Не удалось загрузить новые релизы. Попробуй ещё раз.')
        seen, releases = set(), []
        for result in results:
            if isinstance(result, Exception): continue
            for a in result:
                if a['id'] not in seen:
                    seen.add(a['id']); releases.append(a)
        releases.sort(key=lambda x: x['releaseDate'] or '', reverse=True)
        value = {'releases': releases[:36], 'partial': any(isinstance(r, Exception) for r in (*results, followed, history, likes)),
                 'basis': 'За последние 90 дней · исполнители из подписок, лайков и недавней истории'}
        self.cache['releases'] = (time.monotonic(), value)
        return value

    async def wave_settings(self, selected=None):
        info = await self.client.rotor_station_info('user:onyourwave')
        if not info or not info[0].station:
            raise ValueError('Яндекс пока не вернул настройки волны.')
        result = info[0]
        restrictions = result.station.restrictions2
        current = result.settings2
        groups = []
        for key, title in [('diversity', 'Характер волны'), ('mood_energy', 'Настроение'), ('language', 'Язык')]:
            restriction = getattr(restrictions, key, None)
            values = [{'value': str(v.value), 'name': v.name} for v in (getattr(restriction, 'possible_values', None) or [])]
            if values:
                groups.append({'key': key, 'name': title, 'values': values, 'selected': getattr(current, key, '') or ''})
        if not groups:
            raise ValueError('Настройки волны сейчас недоступны у Яндекса.')
        if selected is not None:
            if not isinstance(selected, dict) or set(selected) != {g['key'] for g in groups}:
                raise ValueError('Некорректные настройки волны.')
            for group in groups:
                if selected[group['key']] not in {v['value'] for v in group['values']}:
                    raise ValueError('Яндекс не поддерживает выбранную настройку.')
            values = {key: getattr(current, key, None) for key in ('mood_energy', 'diversity', 'language')}
            values.update(selected)
            if not all(isinstance(v, str) and v for v in values.values()):
                raise ValueError('Яндекс не вернул полный набор настроек волны.')
            if not await self.client.rotor_station_settings2('user:onyourwave', **values):
                raise ValueError('Яндекс не подтвердил настройки волны.')
            for group in groups:
                group['selected'] = selected[group['key']]
        return {'groups': groups}

    async def search(self, query, page=0, type_='all'):
        result = await self.client.search(query, type_=type_, page=page)
        def items(name):
            return getattr(getattr(result, name, None), 'results', None) or []
        return {'tracks': await self.ratings([track(t) for t in items('tracks')]),
                'albums': [album(a) for a in items('albums')],
                'playlists': [playlist(p) for p in items('playlists')],
                'artists': [{'id': str(a.id), 'type': 'artist', 'title': a.name,
                    'subtitle': 'Исполнитель', 'cover': cover_url(getattr(a.cover, 'uri', None))} for a in items('artists')],
                'page': page, 'total': getattr(getattr(result, 'tracks', None), 'total', 0)}

    async def liked(self, offset=0, limit=100):
        likes = await self.client.users_likes_tracks()
        short = (likes.tracks if likes else []) or []
        ids = [str(t.id) for t in short[offset:offset + limit]]
        found = []
        for start in range(0, len(ids), 150):
            found.extend(await self.client.tracks(ids[start:start + 150]))
        by_id = {str(t.id): t for t in found}
        return {'tracks': [{**track(by_id[id_]), 'liked': True} for id_ in ids if id_ in by_id],
                'total': len(short), 'offset': offset}

    async def library(self):
        async def artists(): return await self.client.users_likes_artists()
        own, liked, saved, artist_data = await asyncio.gather(self.client.users_playlists_list(),
            self.client.users_likes_albums(), self.client.users_likes_playlists(), artists(), return_exceptions=True)
        if all(isinstance(x, Exception) for x in (own, liked, saved)):
            raise own
        albums = [album(x.album) for x in (liked if not isinstance(liked, Exception) else []) if getattr(x, 'album', None)]
        own_playlists = [playlist(p) for p in (own if not isinstance(own, Exception) else [])]
        playlists, liked_playlists = own_playlists.copy(), []
        for item in (saved if not isinstance(saved, Exception) else []):
            if getattr(item, 'playlist', None):
                candidate = playlist(item.playlist)
                liked_playlists.append(candidate)
                if not any(p['id'] == candidate['id'] and p['owner'] == candidate['owner'] for p in playlists):
                    playlists.append(candidate)
        artist_cards = []
        if not isinstance(artist_data, Exception):
            for item in artist_data or []:
                a = getattr(item, 'artist', None) or item
                if getattr(a, 'id', None) is not None and getattr(a, 'name', None):
                    artist_cards.append({'id': str(a.id), 'type': 'artist', 'title': a.name,
                        'subtitle': 'Исполнитель', 'cover': cover_url(getattr(getattr(a, 'cover', None), 'uri', None))})
        return {'playlists': playlists, 'albums': albums, 'ownPlaylists': own_playlists,
                'likedPlaylists': liked_playlists, 'artists': artist_cards,
                'artistsError': 'Не удалось загрузить исполнителей' if isinstance(artist_data, Exception) else ''}

    async def home(self):
        result, history = await asyncio.gather(self.client.landing(['personalplaylists', 'new-releases']),
            self.client.music_history(full_models_count=30), return_exceptions=True)
        cards, tracks, seen = [], [], set()
        if not isinstance(result, Exception):
            for block in (result.blocks if result else []) or []:
                for entity in block.entities or []:
                    data = entity.data
                    if getattr(data, 'playlist', None):
                        cards.append(playlist(data.playlist))
                    elif getattr(data, 'kind', None) is not None:
                        cards.append(playlist(data))
        if not isinstance(history, Exception):
            for tab in (getattr(history, 'history_tabs', None) or [])[:3]:
                for group in tab.items or []:
                    for item in group.tracks or []:
                        t = getattr(item.data, 'full_model', None)
                        if t and hasattr(t, 'title') and str(t.id) not in seen:
                            seen.add(str(t.id)); tracks.append(track(t))
                        if len(tracks) >= 20:
                            break
                    if len(tracks) >= 20:
                        break
                if len(tracks) >= 20:
                    break
        title = 'Продолжить слушать'
        if not tracks:
            title = 'Сейчас в чарте'
            try:
                chart = await self.client.chart('russia')
                tracks = [track(x.track) for x in (chart.chart.tracks or [])[:20]] if chart and chart.chart else []
            except Exception:
                if not cards:
                    raise
        return {'cards': cards, 'tracks': await self.ratings(tracks), 'tracksTitle': title}

    async def collection(self, kind, id_, owner=None, page=0):
        if kind == 'album':
            data = await self.client.albums_with_tracks(id_)
            return {'title': data.title, 'tracks': await self.ratings([track(t) for volume in (data.volumes or []) for t in volume]), 'cover': cover_url(data.cover_uri)}
        if kind == 'playlist':
            data = await self.client.users_playlists(id_, user_id=owner)
            if not data:
                raise ValueError('Плейлист недоступен.')
            short = data.tracks or []
            # Some playlists have only IDs; request missing metadata in bounded batches.
            ids = [str(x.id) for x in short if not x.track]
            resolved = {}
            for start in range(0, len(ids), 150):
                for t in await self.client.tracks(ids[start:start + 150]):
                    resolved[str(t.id)] = t
            tracks = [track(x.track or resolved[str(x.id)]) for x in short if x.track or str(x.id) in resolved]
            return {'title': data.title, 'tracks': await self.ratings(tracks), 'cover': playlist(data)['cover']}
        if kind == 'artist':
            return await self.artist_info(id_)
        raise ValueError('Неизвестный тип коллекции.')

    async def from_link(self, url):
        # Only extract identifiers. Never fetch an arbitrary user-provided URL.
        from urllib.parse import urlparse, parse_qs
        parsed = urlparse(url)
        if parsed.scheme != 'https' or parsed.hostname not in ('music.yandex.ru', 'music.yandex.com', 'music.yandex.kz', 'music.yandex.by'):
            raise ValueError('Вставь ссылку на трек, альбом или плейлист Яндекс Музыки.')
        path = parsed.path
        if m := re.search(r'/track/(\d+)', path):
            return {'title': 'По ссылке', 'tracks': [track(t) for t in await self.client.tracks(m[1])]}
        if m := re.search(r'/album/(\d+)', path):
            return await self.collection('album', m[1])
        if m := re.search(r'/users/([^/]+)/playlists/(\d+)', path):
            return await self.collection('playlist', m[2], m[1])
        if m := re.search(r'/playlists/([a-zA-Z0-9-]+)', path):
            p = await self.client.playlists_list([m[1]])
            if p:
                return await self.collection('playlist', str(p[0].kind), str(p[0].owner.uid))
        raise ValueError('Этот формат ссылки пока не поддерживается. Найди запись через поиск.')

    async def lyrics(self, id_):
        if id_ in self.cache:
            return self.cache[id_]
        # Request timed lyrics first; a plain-text fallback must not invent timing.
        errors = []
        for format_ in ('LRC', 'TEXT'):
            try:
                response = await self.client.tracks_lyrics(id_, format_=format_)
                if response:
                    text = await response.fetch_lyrics_async()
                    timed = parse_lrc(text) if format_ == 'LRC' else []
                    result = {'lines': timed or [{'time': None, 'text': line} for line in text.splitlines()],
                              'synced': bool(timed), 'writers': response.writers or [],
                              'provider': getattr(response.major, 'name', None)}
                    self.cache[id_] = result
                    return result
            except Exception as error:
                from yandex_music.exceptions import NotFoundError, BadRequestError
                if not isinstance(error, (NotFoundError, BadRequestError)):
                    errors.append(error)
        if errors:
            raise errors[0]
        return {'lines': [], 'synced': False, 'writers': [], 'provider': None}
