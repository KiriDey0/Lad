# SPDX-License-Identifier: AGPL-3.0-only
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import app as module
from app import App
from downloads import AudioVariant, select_audio
from test_wave import model


def song(id_):
    return {'id': str(id_), 'title': f'Трек {id_}', 'artist': 'Музыкант', 'duration': 2, 'available': True}


def test_quality_selection():
    variants = [SimpleNamespace(codec=codec, bitrate_in_kbps=rate)
                for codec, rate in [('aac', 64), ('mp3', 128), ('aac', 192), ('mp3', 320)]]
    assert [select_audio(variants, q).bitrate_in_kbps for q in ('low', 'high')] == [64, 320]
    assert select_audio([variants[1], variants[-1]], 'low') is variants[1]
    preview = SimpleNamespace(codec='mp3', bitrate_in_kbps=320, preview=True)
    assert select_audio([preview, variants[1]], 'high') is variants[1]


class Response:
    status = 200
    url = SimpleNamespace(scheme='https')

    def __init__(self, body):
        self.body = body
        self.content = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def iter_chunked(self, _):
        yield self.body


class Cdn:
    # MPEG-1 Layer III frames, no media or ffmpeg dependency.
    audio = (b'\xff\xfb\x90\x64' + bytes(413)) * 80

    def __init__(self, body=None):
        self.body = body if body is not None else self.audio
        self.calls = []

    def get(self, url, **_):
        self.calls.append(url)
        return Response(self.body)


@pytest.mark.asyncio
async def test_downloaded_collection_restarts_offline_and_wave_uses_disk(tmp_path, monkeypatch):
    monkeypatch.setenv('LAD_DATA_DIR', str(tmp_path))
    events = []
    monkeypatch.setattr(module, 'emit', lambda event, data: events.append((event, data)))
    app = App()
    app.downloads.set_quality('low')
    app.downloads.enqueue('album::12', {'title': 'Альбом', 'tracks': [song(2), song(1)]}, '7')
    app.downloads.enqueue('playlist:7:13', {'title': 'Плейлист', 'tracks': [song(1), song(2), song(1)]}, '7')

    resolved = []

    async def resolve(id_, quality):
        resolved.append((id_, quality))
        return AudioVariant(f'https://cdn.test/{id_}', 'mp3', 128)

    cdn = Cdn()
    await app.downloads.run('7', resolve, cdn)
    assert resolved == [('2', 'low'), ('1', 'low')]
    assert len(cdn.calls) == 2
    app.downloads.close()
    await app.local_library.close()

    app = App()
    await app.setup()
    try:
        assert (await app.rpc('snapshot', {}))['audioQuality'] == 'low'
        assert (await app.rpc('downloadSummary', {}))['total'] == 2
        album = await app.rpc('downloadPlay', {'kind': 'album', 'id': '12'})
        assert album['queue']['source'] == 'Альбом'
        assert [t['id'] for t in album['queue']['tracks']] == ['2', '1']
        playlist = await app.rpc('downloadPlay', {'kind': 'playlist', 'id': '13', 'owner': '7'})
        assert [t['id'] for t in playlist['queue']['tracks']] == ['1', '2', '1']
        await app.rpc('control', {'action': 'next'})
        assert app.playback['track']['id'] == '2'

        # The catalog entry (including a track ID with an album suffix) also
        # gets the local bytes. A cache hit needs neither session nor ratings.
        state = await app.rpc('play', {'tracks': [dict(song(1), id='1:12')]})
        assert state['playback']['track']['downloaded']
        assert state['playback']['track']['id'] == '1:12'

        refilling = asyncio.Event()
        release_refill = asyncio.Event()

        class MusicClient:
            async def tracks_download_info(self, *_):
                pytest.fail('cache hit reached Yandex for audio')

            async def rotor_station_info(self, _):
                return [SimpleNamespace(settings2=None, station=SimpleNamespace(restrictions2=None))]

            async def rotor_session_new(self, _seeds, **_):
                return SimpleNamespace(sequence=[SimpleNamespace(track=model(i)) for i in (2, 1)],
                                       batch_id='batch', radio_session_id='session')

            async def rotor_session_tracks(self, _session, **_):
                refilling.set()
                await release_refill.wait()
                return SimpleNamespace(sequence=[], batch_id='empty')

        app.music.client = MusicClient()
        state = await app.rpc('wave', {})
        assert state['playback']['track']['downloaded']
        payload = next(data for name, data in reversed(events) if name == 'local' and data['action'] == 'load')
        assert payload['localAsset']
        async with app.session.get(payload['url'], headers={'Range': 'bytes=0-15'}) as response:
            assert response.status == 206
            assert await response.read() == cdn.audio[:16]

        await asyncio.wait_for(refilling.wait(), 1)
        try:
            await asyncio.wait_for(app.rpc('control', {'action': 'next'}), 1)
        finally:
            release_refill.set()
        assert app.playback['track']['id'] == '1'
        assert app.playback['track']['downloaded']

        await app.rpc('downloadRemove', {'kind': 'album', 'id': '12'})
        assert (await app.rpc('downloadSummary', {}))['total'] == 2
        await app.rpc('downloadRemove', {'kind': 'playlist', 'id': '13', 'owner': '7'})
        assert (await app.rpc('downloadSummary', {}))['total'] == 0
    finally:
        await app.close()


@pytest.mark.asyncio
async def test_interrupted_download_resumes_and_invalid_media_is_not_published(tmp_path, monkeypatch):
    monkeypatch.setenv('LAD_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(module, 'emit', lambda *_: None)
    app = App()
    key = 'track::1'
    app.downloads.enqueue(key, {'tracks': [song(1)]}, '7')
    fetching = asyncio.Event()

    async def interrupted(*_):
        fetching.set()
        await asyncio.Future()

    task = asyncio.create_task(app.downloads.run('7', interrupted, Cdn()))
    await fetching.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert app.downloads.status(key)['downloadStatus'] == 'queued'
    app.downloads.close()
    await app.local_library.close()

    app = App()

    async def resolve(*_):
        return AudioVariant('https://cdn.test/audio', 'mp3', 128)

    try:
        await app.downloads.run('7', resolve, Cdn(b'<html>error</html>'))
        assert app.downloads.status(key)['downloadStatus'] == 'failed'
        assert app.downloads.summary()['total'] == 0
        assert not list(app.downloads.directory.glob('*.part'))
        app.downloads.retry(key, '7')
        await app.downloads.run('7', resolve, Cdn())
        assert app.downloads.status(key)['downloadStatus'] == 'ready'
    finally:
        app.downloads.close()
        await app.local_library.close()
