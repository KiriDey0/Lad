# SPDX-License-Identifier: AGPL-3.0-only
import sys, asyncio
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import pytest
import app as module
from app import App
from test_core import tr

@pytest.fixture
async def engine(monkeypatch):
    events = []
    monkeypatch.setattr(module, 'emit', lambda kind, data: events.append((kind, data)))
    engine = App(); await engine.setup(); engine.events = events
    engine.queue.replace([tr(9)])
    engine.playback.update(track=tr(9), duration=100)
    yield engine
    await engine.close()

async def pending_play(engine):
    entered, release = asyncio.Event(), asyncio.Event()
    async def stream(_):
        entered.set(); await release.wait(); return 'https://cdn.example/fixture.mp3'
    engine.stream = stream
    task = asyncio.create_task(engine.rpc('play', {'tracks':[tr(1)], 'index':0}))
    await asyncio.wait_for(entered.wait(), 2)
    return task, release

@pytest.mark.asyncio
async def test_logout_cannot_be_undone_by_late_stream(engine):
    task, release = await pending_play(engine)
    await engine.rpc('logout', {})
    engine.events.clear(); release.set()
    await asyncio.gather(task, return_exceptions=True)
    assert engine.profile is None
    assert engine.queue.tracks == []
    assert engine.playback['track'] is None
    assert not any(kind == 'local' and data.get('action') == 'load' for kind,data in engine.events)

@pytest.mark.asyncio
async def test_pause_while_loading_cannot_autoplay_late_result(engine):
    task, release = await pending_play(engine)
    await engine.control('pause')
    engine.events.clear(); release.set()
    await asyncio.gather(task, return_exceptions=True)
    assert not any(kind == 'local' and data.get('action') == 'load' and not data.get('paused') for kind,data in engine.events)

@pytest.mark.asyncio
async def test_content_filter_change_cancels_inflight_start(engine):
    task, release = await pending_play(engine)
    await engine.rpc('setContentFilter', {'enabled':True})
    engine.events.clear(); release.set()
    await asyncio.gather(task, return_exceptions=True)
    assert engine.block_explicit
    assert not any(kind == 'local' and data.get('action') == 'load' and not data.get('paused') for kind,data in engine.events)


@pytest.mark.asyncio
async def test_selecting_an_occurrence_survives_shuffle_during_async_start(engine, monkeypatch):
    engine.queue.replace([tr(i) for i in range(1, 6)], 0)
    selected = engine.queue.tracks[-1]['queueEntryId']
    entered, release = asyncio.Event(), asyncio.Event()

    async def gate(_):
        entered.set()
        await release.wait()
        return 'https://cdn.example/fixture.mp3'

    engine.stream = gate
    monkeypatch.setattr('core.random.shuffle', lambda values: values.reverse())
    task = asyncio.create_task(engine.rpc('queue', {'action':'jump', 'entryId':selected}))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await engine.control('shuffle', True)
    finally:
        release.set()
        await asyncio.wait_for(task, 2)
    assert engine.playback['track']['queueEntryId'] == selected
    assert engine.queue.current['queueEntryId'] == selected
    assert engine.queue.index == 1


@pytest.mark.asyncio
async def test_history_and_rating_requests_do_not_hold_next_track(engine):
    from types import SimpleNamespace
    entered_history, entered_ratings, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def history(*args, **kwargs):
        entered_history.set()
        await release.wait()
        return True

    async def ratings():
        entered_ratings.set()
        await release.wait()
        return SimpleNamespace(tracks=[])

    async def stream(_):
        return 'https://cdn.example/fixture.mp3'

    engine.queue.add([tr(10)])
    engine.play_id = 'first-play'
    engine.total_played = 30
    engine.music.client = SimpleNamespace(play_audio=history, users_likes_tracks=ratings, users_dislikes_tracks=ratings)
    engine.stream = stream
    try:
        await asyncio.wait_for(engine.advance(), 1)
        assert engine.playback['track']['id'] == '10'
        await asyncio.wait_for(entered_history.wait(), 1)
        await asyncio.wait_for(entered_ratings.wait(), 1)
    finally:
        release.set()


@pytest.mark.asyncio
async def test_local_position_update_does_not_snapshot_the_queue(engine, monkeypatch):
    def no_snapshot():
        pytest.fail('A position update serialized the queue')

    engine.events.clear()
    monkeypatch.setattr(engine.queue, 'snapshot', no_snapshot)
    await engine.rpc('localState', {'generation': engine.generation, 'playing': True, 'position': 25, 'duration': 100})
    assert [(kind, data['position']) for kind, data in engine.events] == [('playback', 25)]


@pytest.mark.asyncio
async def test_cdn_error_refreshes_once_and_play_can_retry_with_a_new_link(engine):
    links = []

    async def stream(_):
        link = f'https://cdn.example/track-{len(links)}.mp3'
        links.append(link)
        return link

    engine.stream = stream
    await engine.start_track(0)
    play_id = engine.play_id
    await engine.rpc('localError', {'generation': engine.generation, 'code': 2})
    assert len(links) == 2 and engine.play_id == play_id
    await engine.rpc('localError', {'generation': engine.generation, 'code': 2})
    assert len(links) == 2
    await engine.control('play')
    assert len(links) == 3 and engine.play_id == play_id


@pytest.mark.asyncio
async def test_advance_does_not_deepcopy_the_queue(engine, monkeypatch):
    from copy import deepcopy

    engine.queue.add([tr(10)])

    def guarded_copy(value):
        assert value is not engine.queue
        return deepcopy(value)

    async def stream(_):
        return 'https://cdn.example/track.mp3'

    monkeypatch.setattr(module.copy, 'deepcopy', guarded_copy)
    engine.stream = stream
    await engine.advance()
    assert engine.queue.current['id'] == '10'
