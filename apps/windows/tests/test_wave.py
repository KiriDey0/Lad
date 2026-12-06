# SPDX-License-Identifier: AGPL-3.0-only
import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from app import App
from test_core import tr
from wave_radio import STATION, WaveRadio


def model(id_, available=True, explicit=False):
    return SimpleNamespace(id=str(id_),title='Track '+str(id_),artists=[],albums=[],duration_ms=100000,
        cover_uri=None,available=available,explicit=explicit,content_warning=None)


@pytest.fixture
async def wave(monkeypatch):
    import app as module
    notices=[]
    monkeypatch.setattr(module,'emit',lambda event,data:notices.append((event,data)))
    engine=App();await engine.setup()
    for task in list(engine.tasks):task.cancel()
    await asyncio.gather(*list(engine.tasks),return_exceptions=True)
    played=[];feedback=[];requests=[];commands=[]
    async def batch(*args,**kwargs):
        requests.append(kwargs)
        await many('session', kwargs.get('feedbacks', []))
        return SimpleNamespace(sequence=[SimpleNamespace(track=model(3)),SimpleNamespace(track=model(4))],batch_id='new')
    async def info(*args):
        return [SimpleNamespace(settings2=None, station=SimpleNamespace(restrictions2=None))]
    async def new(*args, **kwargs):
        result = await engine.music.client.rotor_session_tracks('session', **kwargs)
        result.radio_session_id = 'session'
        return result
    async def report(session, event, **kwargs):
        feedback.append((event.type, dict(kwargs, session=session, track_id=event.track_id,
                                          total_played_seconds=event.total_played_seconds)))
    async def many(session, events):
        for item in events:
            await report(session, item.event, batch_id=item.batch_id, from_=item.from_)

    class Station:
        async def play_track(self,id_,position,paused):
            played.append(str(id_))
            return {'playing':not paused,'playerState':{'id':str(id_),'duration':100,'progress':position}}
        async def command(self,payload):commands.append(payload)
        async def stop_confirmed(self): commands.append({'command': 'stop'})
        async def close(self):pass
    engine.music.client=SimpleNamespace(rotor_session_new=new, rotor_session_tracks=batch,
                                        rotor_session_feedback=report, rotor_session_feedbacks=many,
                                        rotor_station_info=info)
    engine.output='station';engine.connection='connected';engine.station=Station()
    engine.queue.replace([dict(tr(i), _wave=('session', 'old')) for i in (1, 2)], 0, 'Моя волна')
    engine.radio = WaveRadio(engine.music.client, [STATION], [])
    engine.radio.session = 'session'
    engine.radio.block_explicit = False
    engine.play_id = 'started'
    engine.wave_started_play = engine.play_id
    engine.wave_started_sessions.add('session')
    engine.playback.update(track=engine.queue.current,duration=100,position=0,playing=False,positionAt=time.time()*1000)
    engine.test=SimpleNamespace(played=played,feedback=feedback,requests=requests,commands=commands,notices=notices)
    yield engine
    await engine.close()


@pytest.mark.asyncio
async def test_jump_to_last_preserves_wave_tops_up_and_next_plays_managed_track(wave):
    await wave.rpc('queue',{'action':'jump','index':1})
    assert wave.radio.seeds == [STATION]
    assert wave.queue.owned
    await wave.radio.refill_task
    assert [t['id'] for t in wave.queue.tracks]==['1','2','3','4']
    assert wave.test.requests[0]['queue']==['2']
    await wave.advance(1)
    assert wave.test.played==['2','3']
    assert wave.queue.current['id']=='3'
    assert wave.queue.owned


@pytest.mark.asyncio
async def test_finished_track_after_last_jump_still_uses_wave(wave):
    await wave.rpc('queue',{'action':'jump','index':1})
    await wave.advance(automatic=True)
    assert wave.queue.current['id']=='3'
    assert wave.queue.owned and wave.radio is not None


@pytest.mark.asyncio
async def test_duplicate_native_reports_during_topup_do_not_release_ownership(wave):
    wave.queue.index=1;wave.expected='2';wave.starting_until=0
    old={'track':wave.queue.current,'playing':True,'position':100,'duration':100,'volume':.4,'positionAt':time.time()*1000,'transitioning':False}
    wave.playback=old.copy();wave.station_playback=old.copy()
    loading=asyncio.Event();release=asyncio.Event()
    async def batch(*args,**kwargs):
        loading.set();await release.wait()
        return SimpleNamespace(sequence=[SimpleNamespace(track=model(3))],batch_id='new')
    wave.music.client.rotor_session_tracks=batch
    native={'playing':True,'playerState':{'id':'999','title':'Native continuation','duration':100,'progress':0}}
    wave.station_state(native)
    await asyncio.wait_for(loading.wait(),1)
    wave.station_state(native)
    assert wave.queue.owned and wave.radio is not None
    assert wave.playback['track']['id']=='2'
    release.set()
    while wave.advancing:await asyncio.sleep(.01)
    assert wave.test.played==['3']
    assert wave.queue.owned
    assert not any('вне' in data.get('message','') for event,data in wave.test.notices if event=='notice')


@pytest.mark.asyncio
async def test_user_switch_to_another_song_during_topup_is_respected(wave):
    wave.queue.index=1;wave.expected='2';wave.starting_until=0
    old={'track':wave.queue.current,'playing':True,'position':100,'duration':100,'volume':.4,'positionAt':time.time()*1000,'transitioning':False}
    wave.playback=old.copy();wave.station_playback=old.copy()
    loading=asyncio.Event();release=asyncio.Event()
    async def batch(*args,**kwargs):
        loading.set();await release.wait()
        return SimpleNamespace(sequence=[SimpleNamespace(track=model(3))],batch_id='new')
    wave.music.client.rotor_session_tracks=batch
    wave.station_state({'playing':True,'playerState':{'id':'999','duration':100,'progress':0}})
    await asyncio.wait_for(loading.wait(),1)
    wave.station_state({'playing':True,'playerState':{'id':'888','duration':100,'progress':0}})
    assert not wave.queue.owned
    release.set()
    while wave.advancing:await asyncio.sleep(.01)
    assert wave.test.played==[]
    assert wave.playback['track']['id']=='888'


@pytest.mark.asyncio
async def test_empty_batch_pauses_without_forgetting_wave_and_can_retry(wave):
    wave.queue.index=1
    async def empty(*args,**kwargs):return SimpleNamespace(sequence=[],batch_id='empty')
    wave.music.client.rotor_session_tracks=empty
    await wave.advance(automatic=True)
    assert wave.queue.owned and wave.radio is not None
    assert {'command':'stop'} in wave.test.commands
    async def next_batch(*args,**kwargs):return SimpleNamespace(sequence=[SimpleNamespace(track=model(3))],batch_id='new')
    wave.music.client.rotor_session_tracks=next_batch
    await wave.advance()
    assert wave.test.played==['3']


@pytest.mark.asyncio
async def test_feedback_uses_previous_batch_before_replenishment(wave):
    wave.queue.index=1
    wave.playback.update(track=wave.queue.current,position=90,duration=100,playing=False,positionAt=time.time()*1000)
    wave.wave_played = 7
    await wave.advance()
    if wave.radio.feedback_task:
        await wave.radio.feedback_task
    skip=[kwargs for kind,kwargs in wave.test.feedback if kind=='skip'][0]
    assert skip['batch_id']=='old' and skip['track_id']=='2'
    assert skip['total_played_seconds']==7
    started=[kwargs for kind,kwargs in wave.test.feedback if kind=='trackStarted'][0]
    assert started['batch_id']=='new' and started['track_id']=='3'


@pytest.mark.asyncio
async def test_explicit_only_tail_fetches_past_multiple_filtered_batches(wave):
    wave.block_explicit=True
    wave.queue.replace([tr(1),*[dict(tr(i),explicit=True) for i in range(2,8)]],0,'Моя волна')
    calls=[]
    async def metadata(id_):return [model(id_,explicit=2<=int(id_)<12)]
    async def batch(*args,**kwargs):
        calls.append(kwargs.get('queue'))
        ids=[8,9] if len(calls)==1 else [10,11] if len(calls)==2 else [12,13]
        return SimpleNamespace(sequence=[SimpleNamespace(track=model(i,explicit=i<12)) for i in ids],batch_id=str(len(calls)))
    wave.music.client.tracks=metadata;wave.music.client.rotor_session_tracks=batch
    await wave.advance()
    assert wave.test.played==['12']
    assert calls == [list(map(str, range(1, j))) for j in (8, 10, 12)]
    assert wave.queue.owned and wave.radio is not None
    assert not any('В очереди нет' in data.get('message','') for event,data in wave.test.notices if event=='notice')


@pytest.mark.asyncio
async def test_explicit_radio_search_is_bounded_and_next_retries_from_cursor(wave):
    wave.block_explicit=True;wave.queue.index=1
    async def metadata(id_):return [model(id_)]
    count=0;calls=[]
    async def batch(*args,**kwargs):
        nonlocal count
        count+=1;calls.append(kwargs.get('queue'))
        return SimpleNamespace(sequence=[SimpleNamespace(track=model(10+count,explicit=count<=20))],batch_id=str(count))
    wave.music.client.tracks=metadata;wave.music.client.rotor_session_tracks=batch
    await wave.advance(automatic=True)
    assert count==20 and wave.test.played==[]
    assert wave.queue.owned and wave.radio is not None
    assert {'command':'stop'} in wave.test.commands
    await wave.advance()
    assert wave.test.played==['31'] and calls[-1][-1]=='30'


@pytest.mark.asyncio
async def test_start_wave_searches_beyond_initial_explicit_only_batch(wave):
    wave.block_explicit=True
    async def metadata(id_):return [model(id_)]
    calls=[]
    async def batch(*args,**kwargs):
        calls.append(kwargs.get('queue'))
        i=10+len(calls)
        return SimpleNamespace(sequence=[SimpleNamespace(track=model(i,explicit=len(calls)<3))],batch_id=str(i))
    wave.music.client.tracks=metadata;wave.music.client.rotor_session_tracks=batch
    await wave.rpc('wave',{})
    assert wave.test.played==['13']
    assert calls==[[], ['11'], ['11', '12']]
    assert wave.queue.owned and wave.radio is not None


@pytest.mark.asyncio
async def test_native_pause_after_exhausted_radio_search_keeps_wave_retryable(wave):
    wave.queue.index=1;wave.expected='2';wave.starting_until=0
    old={'track':wave.queue.current,'playing':True,'position':100,'duration':100,'volume':.4,'positionAt':time.time()*1000,'transitioning':False}
    wave.playback=old.copy();wave.station_playback=old.copy()
    async def empty(*args,**kwargs):return SimpleNamespace(sequence=[],batch_id='empty')
    wave.music.client.rotor_session_tracks=empty
    native={'playing':True,'playerState':{'id':'999','duration':100,'progress':0}}
    wave.station_state(native)
    await asyncio.sleep(.01)
    assert not wave.advancing
    wave.station_state({**native,'playing':False})
    assert wave.queue.owned and wave.radio is not None
    assert wave.playback['track']['id']=='2' and not wave.playback['playing']
    assert not wave.playback['transitioning']
    async def refill(*args,**kwargs):return SimpleNamespace(sequence=[SimpleNamespace(track=model(3))],batch_id='new')
    wave.music.client.rotor_session_tracks=refill
    await wave.advance()
    assert wave.test.played==['3'] and wave.station_continuation is None

@pytest.mark.asyncio
async def test_wave_preferences_replace_only_upcoming_tracks_without_restarting_current(wave):
    async def settings(selected):return {'groups':[]}
    wave.music.wave_settings=settings
    wave.playback.update(position=46,playing=True)
    old=wave.playback.copy()
    await wave.rpc('waveSettings',{'settings':{'diversity':'discover'}})
    assert wave.playback==old
    assert wave.queue.index==0
    assert [t['id']for t in wave.queue.tracks]==['1','3','4']
    assert not wave.test.played
    assert wave.queue.owned


@pytest.mark.asyncio
async def test_allowed_track_in_twentieth_batch_starts_without_another_click(wave):
    wave.block_explicit=True;wave.queue.index=1
    calls=[]
    async def metadata(id_):return [model(id_)]
    async def batch(*args,**kwargs):
        calls.append(kwargs.get('queue'))
        n=len(calls)
        return SimpleNamespace(sequence=[SimpleNamespace(track=model(100+n,explicit=n<20))],batch_id=str(n))
    wave.music.client.tracks=metadata;wave.music.client.rotor_session_tracks=batch
    await wave.advance()
    assert len(calls)==20 and wave.test.played==['120']
    assert calls[-1][-1]=='119'


@pytest.mark.asyncio
async def test_pause_during_batch_fetch_does_not_start_or_keep_searching(wave):
    from app import ActionSuperseded
    wave.block_explicit=True;wave.queue.index=1
    calls=[]
    async def batch(*args,**kwargs):
        calls.append(1)
        await wave.control('pause')
        return SimpleNamespace(sequence=[SimpleNamespace(track=model(3))],batch_id='late')
    wave.music.client.rotor_session_tracks=batch
    with pytest.raises(ActionSuperseded):await wave.advance()
    assert len(calls)==1 and not wave.test.played


@pytest.mark.asyncio
async def test_refill_does_not_wait_for_feedback_already_in_flight(wave):
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_feedback(*args, **kwargs):
        entered.set()
        await release.wait()

    wave.music.client.rotor_session_feedback = slow_feedback
    wave.queue.index = 1
    wave.radio_feedback('like', wave.queue.current)
    try:
        await asyncio.wait_for(entered.wait(), 1)
        await asyncio.wait_for(wave.advance(automatic=True), 1)
        assert wave.test.played == ['3']
        events = wave.test.requests[0]['feedbacks']
        assert [(item.event.type, item.event.track_id, item.batch_id) for item in events] == [
            ('trackFinished', '2', 'old')
        ]
    finally:
        release.set()


@pytest.mark.asyncio
async def test_switch_output_preserves_logical_playing_time(wave):
    async def stream(_):
        return 'https://cdn.example/fixture.mp3'

    wave.stream = stream
    await wave.start_track(0)
    wave.wave_played = 42
    play_id = wave.play_id
    transfer = asyncio.create_task(wave.rpc('output', {'output': 'local'}))
    for _ in range(20):
        if wave.output == 'local':
            break
        await asyncio.sleep(.01)
    assert wave.output == 'local' and {'command': 'stop'} not in wave.test.commands
    await wave.rpc('localState', {'generation': wave.generation, 'playing': True, 'position': 42, 'duration': 100})
    await asyncio.wait_for(transfer, 1)
    assert {'command': 'stop'} in wave.test.commands
    await wave.radio.feedback_task
    starts = [event for kind, event in wave.test.feedback if kind == 'trackStarted' and event['track_id'] == '1']
    assert len(starts) == 1 and wave.play_id == play_id
    assert wave.wave_seconds() >= 42


@pytest.mark.asyncio
async def test_long_wave_rolls_preview_and_history_without_restarting_session(wave):
    next_id = 1
    created = []
    requests = []

    async def batch(session, *, queue, **kwargs):
        nonlocal next_id
        requests.append((session, queue))
        for item in kwargs.get('feedbacks', []):
            wave.test.feedback.append((item.event.type, {
                'track_id': item.event.track_id, 'batch_id': item.batch_id,
            }))
        # Deliberately offer the most recent track again in every continuation.
        ids = ([next_id - 1] if next_id > 1 else []) + list(range(next_id, next_id + 6))
        next_id += 6
        return SimpleNamespace(sequence=[SimpleNamespace(track=model(i)) for i in ids],
                               batch_id=f'batch-{next_id}', radio_session_id=session)

    async def new(seeds, **kwargs):
        created.append(seeds)
        return await batch('long-session', **kwargs)

    wave.music.client.rotor_session_new = new
    wave.music.client.rotor_session_tracks = batch
    await wave.rpc('wave', {})
    for index in range(1, 66):
        if wave.radio.refill_task:
            await wave.radio.refill_task
        assert wave.queue.current['id'] == str(index)
        assert [t['id'] for t in wave.queue.tracks[wave.queue.index + 1:]] == [
            str(i) for i in range(index + 1, index + 5)
        ]
        if index < 65:
            await wave.advance(automatic=True)

    if wave.radio.feedback_task:
        await wave.radio.feedback_task
    assert created == [[STATION]]
    assert all(session == 'long-session' and len(queue) <= 54 for session, queue in requests)
    assert '1' not in requests[-1][1]
    assert wave.radio.recent == [str(i) for i in range(16, 66)]
    starts = [event for kind, event in wave.test.feedback if kind == 'trackStarted']
    assert [event['track_id'] for event in starts] == [str(i) for i in range(1, 66)]
    assert [event['batch_id'] for event in starts] == [f'batch-{((i - 1) // 6 + 1) * 6 + 1}' for i in range(1, 66)]


@pytest.mark.asyncio
@pytest.mark.parametrize('expired', [False, True])
async def test_resume_saved_wave_continues_or_renews_rotor_session(wave, expired):
    client = wave.music.client
    prior_requests = []
    first_batch = [dict(tr(1), duration=100, _wave=['saved-session', 'saved-batch'], queueEntryId='saved-entry')]
    progress = {'uid': '42', 'entry': 'saved-entry', 'playId': 'saved-play', 'started': True,
                'position': 10, 'played': 5, 'updatedAt': 100}
    saved = {
        'queue': {'tracks': first_batch, 'index': 0, 'source': 'Моя волна'},
        'waveHistory': {'42': {'favorite': ['1']}},
        'wave': {'uid': '42', 'mode': 'favorite', 'seeds': [STATION, 'settingDiversity:favorite'],
                 'session': 'saved-session', 'filter': False, 'started': ['saved-session'], 'progress': progress},
        'waveProgress': {**progress, 'position': 37, 'played': 30, 'updatedAt': 120},
    }

    async def login(_):
        wave.profile = {'uid': '42'}
        wave.radio = None

    async def stream(_):
        return 'https://cdn.example/fixture.mp3'

    async def more(session, **kwargs):
        prior_requests.append((session, kwargs['queue']))
        if expired and len(prior_requests) == 1:
            return SimpleNamespace(unknown_session=True)
        return SimpleNamespace(sequence=[SimpleNamespace(track=model(2))],
                               batch_id='next-batch', radio_session_id=session)

    async def new(seeds, **kwargs):
        assert seeds == [STATION, 'settingDiversity:favorite']
        return await more('renewed-session', **kwargs)

    wave.output = 'local'
    wave.login_music = login
    wave.stream = stream
    client.rotor_session_tracks = more
    client.rotor_session_new = new
    await wave.rpc('boot', {'saved': saved, 'credentials': {'musicToken': 'fixture'}})
    assert wave.playback['position'] == 37 and not wave.playback['playing']
    assert not prior_requests
    await wave.control('play')
    assert wave.play_id == 'saved-play' and wave.wave_seconds() == 30
    if wave.radio.refill_task:
        await wave.radio.refill_task
    assert prior_requests[0] == ('saved-session', ['1'])
    await wave.advance()
    assert wave.queue.current['id'] == '2'
    sessions = [session for session, _ in prior_requests]
    if expired:
        assert sessions[:2] == ['saved-session', 'renewed-session']
    else:
        assert set(sessions) == {'saved-session'}


@pytest.mark.asyncio
async def test_bad_catalog_track_does_not_hold_the_rest_of_the_wave(wave):
    from yandex_music.exceptions import NotFoundError

    wave.output = 'local'
    wave.queue.add([tr(3)])
    tried = []

    async def stream(id_):
        tried.append(id_)
        if id_ == '2':
            raise NotFoundError('No stream available for 2')
        return 'https://cdn.example/track.mp3'

    wave.stream = stream
    await wave.advance(automatic=True)
    assert tried == ['2', '3']
    assert wave.queue.current['id'] == '3'


@pytest.mark.asyncio
async def test_reserve_track_plays_before_optional_refill_returns(wave):
    wave.queue.index = 1
    wave.radio.reserve = [dict(tr(3), _wave=('session', 'reserve'), explicit=False)]
    refill_entered, release_refill = asyncio.Event(), asyncio.Event()

    async def next_tracks(*args, **kwargs):
        refill_entered.set()
        await release_refill.wait()
        return SimpleNamespace(sequence=[SimpleNamespace(track=model(4))], batch_id='next')

    wave.music.client.rotor_session_tracks = next_tracks
    try:
        await asyncio.wait_for(wave.advance(automatic=True), 1)
        await asyncio.wait_for(refill_entered.wait(), 1)
        assert wave.test.played == ['3'] and wave.queue.current['id'] == '3'
    finally:
        release_refill.set()
    await wave.radio.refill_task
    assert wave.queue.tracks[-1]['id'] == '4'


@pytest.mark.asyncio
async def test_transfer_keeps_local_playing_until_station_acknowledges(wave):
    wave.output = 'local'
    wave.playback.update(track=wave.queue.current, playing=True)
    entered, release = asyncio.Event(), asyncio.Event()

    async def station_start(*args):
        entered.set()
        await release.wait()
        return {'playing': True, 'playerState': {'id': '1', 'progress': 0, 'duration': 100}}

    wave.station.play_track = station_start
    task = asyncio.create_task(wave.rpc('output', {'output': 'station'}))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert not any(kind == 'local' and data.get('action') == 'pause' for kind, data in wave.test.notices)
        assert wave.output == 'local'
    finally:
        release.set()
        await asyncio.wait_for(task, 1)
    assert wave.output == 'station'
    assert any(kind == 'local' and data.get('action') == 'pause' for kind, data in wave.test.notices)


@pytest.mark.asyncio
@pytest.mark.parametrize('stop_fails', [False, True])
async def test_station_handoff_confirms_target_then_stops_source(wave, monkeypatch, stop_fails):
    import app
    wave.device_id = 'old'
    wave.devices = [{'id': 'new', 'host': '192.168.1.3'}]
    wave.music_token = 'fixture'
    wave.playback.update(track=wave.queue.current, playing=True)
    order = []
    old = wave.station

    async def stop_old():
        order.append('stop old')
        assert wave.station is old
        if stop_fails:
            raise ValueError('old stop failed')

    async def close_old():
        order.append('close old')

    old.stop_confirmed = stop_old
    old.close = close_old

    class Candidate:
        latest_state = None

        def __init__(self, _session, _headers, device, *_callbacks, **_kwargs):
            self.device = device

        async def connect(self):
            order.append('connect new')

        async def play_track(self, id_, position, paused):
            order.append('ready new')
            assert wave.station is old
            return {'playing': not paused, 'playerState': {'id': id_, 'progress': position, 'duration': 100}}

        async def command(self, payload):
            assert payload == {'command': 'stop'}
            order.append('stop new')

        async def close(self):
            order.append('close new')

    monkeypatch.setattr(app, 'Station', Candidate)
    if stop_fails:
        with pytest.raises(ValueError, match='old stop failed'):
            await wave.connect('new')
        assert wave.station is old
        assert order == ['connect new', 'ready new', 'stop old', 'stop new', 'close new']
    else:
        await wave.connect('new')
        assert wave.device_id == 'new'
        assert order == ['connect new', 'ready new', 'stop old', 'close old']
