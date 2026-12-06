# SPDX-License-Identifier: AGPL-3.0-only
"""Playback state for a single Rotor wave."""
import asyncio
import sys
from datetime import datetime

from core import track_key
from music import track
from yandex_music import SessionEvent, SessionFeedback
from yandex_music.exceptions import BadRequestError, NotFoundError

WAVE_AHEAD = 4
WAVE_HISTORY = 50
STATION = 'user:onyourwave'
FEEDBACK_TIMEOUT = 3
ORIGIN = {'darwin': 'lad-macos', 'win32': 'lad-windows'}.get(sys.platform, 'lad-desktop')


def search_limit(block_explicit):
    return 20 if block_explicit else 4


async def wave_seeds(client, selected=None):
    info = await client.rotor_station_info(STATION)
    if not info or not info[0].station:
        raise ValueError('Яндекс пока не вернул настройки волны.')
    current = info[0].settings2
    restrictions = info[0].station.restrictions2
    values = selected or {}
    seeds = [STATION]
    for key, prefix in (
        ('diversity', 'settingDiversity'), ('mood_energy', 'settingMoodEnergy'), ('language', 'settingLanguage')
    ):
        value = values.get(key, getattr(current, key, None))
        options = getattr(getattr(restrictions, key, None), 'possible_values', None) or []
        if not value:
            continue
        choice = next((option for option in options if option.value == value), None)
        seed = getattr(choice, 'serialized_seed', None)
        # Some responses omit serializedSeed for a setting they already returned.
        seeds.append(seed or f'{prefix}:{value}')
    return seeds, values.get('diversity', getattr(current, 'diversity', None)) or 'default'


class WaveRadio:
    def __init__(self, client, seeds, recent, mode="default"):
        self.client = client
        self.seeds = seeds
        self.mode = mode
        self.recent = recent
        self.session = None
        self.block_explicit = None
        self.reserve = []
        self.rejected = []
        self.lock = asyncio.Lock()
        self.refill_task = None
        self.feedback_task = None
        self.pending_feedback = []
        self.bundle_feedback = True

    def remember(self, id_):
        key = track_key(id_)
        self.recent[:] = [old for old in self.recent if track_key(old) != key][-WAVE_HISTORY + 1:]
        self.recent.append(id_)

    def queue_feedback(self, ref, kind, id_=None, played=None):
        session, batch = ref
        event = SessionEvent(kind, datetime.now().astimezone().isoformat(),
                             track_id=id_, total_played_seconds=played)
        self.pending_feedback.append((session, SessionFeedback(event, batch, ORIGIN)))
        self.pending_feedback[:] = self.pending_feedback[-128:]

    def take_feedback(self, session):
        events = [event for owner, event in self.pending_feedback if owner == session]
        self.pending_feedback[:] = [(owner, event) for owner, event in self.pending_feedback if owner != session]
        return events

    async def flush_feedback(self):
        failed = False
        while self.pending_feedback:
            session = self.pending_feedback[0][0]
            events = self.take_feedback(session)
            try:
                if len(events) == 1:
                    event = events[0]
                    send = self.client.rotor_session_feedback(
                        session, event.event, batch_id=event.batch_id, from_=event.from_,
                    )
                else:
                    send = self.client.rotor_session_feedbacks(session, events)
                if await asyncio.wait_for(send, FEEDBACK_TIMEOUT) is False:
                    failed = True
            except Exception:
                # A timeout leaves delivery ambiguous. Do not send the same events twice.
                failed = True
        return not failed

    async def fill(self, visible, needed, block_explicit, max_batches, valid, start_early=False):
        """Keep the rest of each Rotor batch in reserve for the next transition."""
        async with self.lock:
            if not valid():
                return []
            if self.block_explicit != block_explicit:
                self.block_explicit = block_explicit
                self.session = None
                self.rejected.clear()
            for attempt in range(max_batches + 1):
                ids = [*self.recent, *(t['id'] for t in visible())]
                keys = {track_key(id_) for id_ in ids}
                self.reserve[:] = [t for t in self.reserve if track_key(t['id']) not in keys
                                   and not (block_explicit and t['explicit'])]
                count = needed()
                if len(self.reserve) >= count or (start_early and self.reserve) or attempt == max_batches:
                    additions = self.reserve[:count]
                    del self.reserve[:count]
                    return additions
                queue = list({track_key(id_): id_ for id_ in
                              [*ids, *(t['id'] for t in self.reserve), *self.rejected]}.values())
                await self.fetch(queue)
                if not valid():
                    return []
        return []

    async def fetch(self, queue):
        session = self.session
        if session:
            events = self.take_feedback(session) if self.bundle_feedback else []
            try:
                if events:
                    try:
                        result = await self.client.rotor_session_tracks(session, queue=queue, feedbacks=events)
                    except BadRequestError:
                        # Some versions of Rotor may reject the optional feedbacks field.
                        self.bundle_feedback = False
                        self.pending_feedback[0:0] = [(session, event) for event in events]
                        result = await self.client.rotor_session_tracks(session, queue=queue)
                else:
                    result = await self.client.rotor_session_tracks(session, queue=queue)
            except NotFoundError:
                self.session = None
                return
            if result and getattr(result, 'unknown_session', False):
                self.session = None
                return
        else:
            result = await self.client.rotor_session_new(
                self.seeds, queue=queue, allow_explicit=not self.block_explicit,
                include_tracks_in_response=True,
            )
            session = getattr(result, 'radio_session_id', None)
            if not session:
                raise ValueError('Яндекс не создал сессию «Моей волны».')
            self.session = session
        if result is None:
            return
        if getattr(result, 'terminated', False):
            self.session = None
        batch = result.batch_id
        if not batch:
            return
        seen = {track_key(id_) for id_ in queue}
        for item in result.sequence or []:
            if not item.track:
                continue
            candidate = track(item.track)
            id_ = candidate['id']
            key = track_key(id_)
            if not key or key in seen:
                continue
            seen.add(key)
            if not candidate['available'] or (self.block_explicit and candidate['explicit']):
                self.rejected.append(id_)
                continue
            self.reserve.append(dict(candidate, _wave=(session, batch)))
        self.rejected[:] = self.rejected[-WAVE_HISTORY:]
