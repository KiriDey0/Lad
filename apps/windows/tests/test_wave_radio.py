# SPDX-License-Identifier: AGPL-3.0-only
import sys
from pathlib import Path
from types import SimpleNamespace as Model

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from test_wave import model
from wave_radio import STATION, WAVE_AHEAD, WaveRadio, wave_seeds
from yandex_music.exceptions import UnauthorizedError


def batch(ids, session=None, batch_id='batch', **kwargs):
    return Model(sequence=[Model(track=model(i)) for i in ids],
                 radio_session_id=session, batch_id=batch_id, **kwargs)


@pytest.mark.asyncio
async def test_reserve_keeps_preview_at_four_and_uses_same_session():
    calls = []

    async def new(seeds, **kwargs):
        calls.append(('new', seeds, kwargs))
        return batch(range(1, 8), 'session', 'first')

    async def next_tracks(session, **kwargs):
        calls.append(('tracks', session, kwargs))
        return batch([1, 2, 8, 9], batch_id='second')

    async def feedback(session, event, **kwargs):
        calls.append(('feedback', session, event, kwargs))

    client = Model(rotor_session_new=new, rotor_session_tracks=next_tracks, rotor_session_feedback=feedback)
    wave = WaveRadio(client, [STATION, 'settingDiversity:favorite'], [])
    visible = await wave.fill(lambda: [], lambda: WAVE_AHEAD + 1, False, 4, lambda: True)
    assert [t['id'] for t in visible] == ['1', '2', '3', '4', '5']
    assert calls == [('new', [STATION, 'settingDiversity:favorite'],
                      {'queue': [], 'allow_explicit': True, 'include_tracks_in_response': True})]

    for _ in range(3):
        wave.remember(visible.pop(0)['id'])
        visible += await wave.fill(lambda: visible, lambda: 1, False, 1, lambda: True)
        assert len(visible) == WAVE_AHEAD + 1
    assert calls[1] == ('tracks', 'session', {'queue': list(map(str, range(1, 8)))})
    assert [t['id'] for t in visible] == ['4', '5', '6', '7', '8']

    wave.queue_feedback(visible[0]['_wave'], 'trackFinished', '4', 9.5)
    assert await wave.flush_feedback()
    _, session, event, meta = calls[-1]
    assert session == 'session' and meta['batch_id'] == 'first'
    assert event.type == 'trackFinished' and event.total_played_seconds == 9.5


@pytest.mark.asyncio
async def test_recent_window_allows_track_after_fifty_new_plays():
    async def new(*args, **kwargs):
        assert len(kwargs['queue']) == 50 and '1' not in kwargs['queue']
        return batch(['2:900', '1'], 'session')

    wave = WaveRadio(Model(rotor_session_new=new), [STATION], [])
    for id_ in range(1, 52):
        wave.remember(str(id_))
    assert wave.recent == list(map(str, range(2, 52)))
    result = await wave.fill(lambda: [], lambda: 1, False, 1, lambda: True)
    assert [track['id'] for track in result] == ['1']


@pytest.mark.asyncio
async def test_expired_session_is_recreated_with_same_seeds_and_recent_tracks():
    calls = []

    async def new(seeds, **kwargs):
        calls.append((seeds, kwargs))
        return batch([len(calls)], 'session-' + str(len(calls)))

    async def expired(*args, **kwargs):
        return batch([], unknown_session=True)

    seeds = [STATION, 'settingDiversity:favorite']
    wave = WaveRadio(Model(rotor_session_new=new, rotor_session_tracks=expired), seeds, [])
    first, = await wave.fill(lambda: [], lambda: 1, False, 1, lambda: True)
    wave.remember(first['id'])
    new_track, = await wave.fill(lambda: [], lambda: 1, False, 2, lambda: True)
    assert new_track['_wave'][0] == 'session-2'
    assert calls[1][0] == seeds and calls[1][1]['queue'] == ['1']


@pytest.mark.asyncio
async def test_auth_error_does_not_fall_back():
    async def new(*args, **kwargs):
        raise UnauthorizedError('expired')

    wave = WaveRadio(Model(rotor_session_new=new), [STATION], [])
    with pytest.raises(UnauthorizedError):
        await wave.fill(lambda: [], lambda: 1, False, 4, lambda: True)


@pytest.mark.asyncio
async def test_favorite_and_preference_change_use_server_serialized_seeds():
    async def info(*args):
        return [Model(
            settings2=Model(diversity='favorite', mood_energy='calm', language='russian'),
            station=Model(restrictions2=Model(diversity=Model(possible_values=[
                Model(value='favorite', serialized_seed='settingDiversity:favorite'),
                Model(value='default', serialized_seed='station:defaults'),
            ]))),
        )]

    client = Model(rotor_station_info=info)
    seeds, mode = await wave_seeds(client)
    assert mode == 'favorite'
    assert seeds == [STATION, 'settingDiversity:favorite', 'settingMoodEnergy:calm', 'settingLanguage:russian']
    seeds, mode = await wave_seeds(client, {'diversity': 'default'})
    assert mode == 'default' and seeds[1] == 'station:defaults'
