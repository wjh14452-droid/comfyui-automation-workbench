"""Private, process-local projection of a confirmed series. Never persist it in a job."""
from collections import OrderedDict
from hashlib import sha256
import json
from threading import RLock

from .snapshot_copy import copy_data

_cache = OrderedDict()
_lock = RLock()


def clear():
    with _lock:
        _cache.clear()


def clean_table(table):
    # Hints are issued separately and only for the requested episode.
    if all(entry.get('unresolved') == [] for entry in table['episodes'].values()):
        return table
    from formal_scene_relationships import digest
    clean = {k: v for k, v in table.items() if k != 'snapshot_sha256'}
    clean['episodes'] = {eid: {**entry, 'unresolved': []} for eid, entry in table['episodes'].items()}
    clean['snapshot_sha256'] = digest(clean)
    return clean


def get(p, source_episodes=None):
    """Key by inputs, not mutable project identity, unrelated saves or board progress."""
    from . import native
    episodes = p['episodes'] if source_episodes is None else source_episodes
    p = native._storyboard_scope(p)
    # Preserve input ordering as well as content, including in-place edits on the same revision.
    raw = json.dumps([p['assets'], p['relationships']['episodes']], ensure_ascii=False,
                     separators=(',', ':'), allow_nan=False).encode()
    # The stable key uses the actual source, before any episode-only translation.
    # Routine dispatch/job versions don't invalidate the series. A script edit does.
    source = tuple((e['id'], e['text']) for e in episodes)
    key = (p.get('id'), source, tuple(e['id'] for e in p['episodes']), p.get('speaker_resolution_policy'),
           p.get('source_projection_policy'), p.get('scene_header_policy'), p.get('source_visual_label_policy'),
           p.get('scene_timeline_policy'),
           tuple(sorted(eid for eid,b in p.get('storyboards',{}).items()
                        if b and b.get('scene_timeline_policy')=='R52_SCENE_TIMELINE_V1'
                        and p.get('_new_storyboard_policy_episode')!=eid)),
           tuple(sorted(eid for eid,b in p.get('storyboards',{}).items()
                        if not p.get('scene_timeline_policy') and b and not b.get('scene_timeline_policy')
                        and p.get('_new_storyboard_policy_episode')!=eid)),
           sha256(raw).digest())
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
        result = Series(p)
        # Retain the most recent large project on its own instead of preparing
        # it on every episode. The limit applies to retention, never admission.
        result.weight = len(raw) + sum(len(row['draft']) * 4 for row in result._rows.values())
        _cache[key] = result
        while len(_cache) > 1 and (len(_cache) > 2 or sum(s.weight for s in _cache.values()) > 12 * 1024 * 1024):
            _cache.popitem(last=False)
        return result


class Series:
    """One validated table and cast. No caller-owned dicts, final requests or live image choices."""
    def __init__(self, p):
        from . import native
        from formal_scene_relationships import corrected_catalog
        rows = native.rows_for(p)
        self._rows = {row['episode_id']: row for row in rows}
        self._specs = {e['id']: native._row_spec(p, e) for e in p['episodes']}
        table = native.bound_table(p, rows)  # freeze also validates every scene and source span
        self._hints = {eid: entry.get('unresolved', []) for eid, entry in table['episodes'].items()}
        self._table = clean_table(table)
        self._assets, _ = corrected_catalog(p['assets'], self._table)
        self._by_id = {a['asset_id']: a for a in self._assets}
        self._cast = None
        self._lock = RLock()

    def cast(self, context):
        import storyboard_v4_wire as wire
        key = (wire.revision_for(context), context.get('speaker_resolution_policy'))
        with self._lock:
            if self._cast is None or self._cast[0] != key:
                self._cast = key, wire.prepare_catalog(context)
            return self._cast[1]

    def context(self, template, p, eid, *, compact):
        from . import native
        from formal_scene_relationships import confirmed_source, digest, episode_context, validate_episode
        table = self._table
        row = self._rows[eid]
        sources = None
        # Translation, approved rewrites and historical policies can override one
        # draft without changing scene ownership. Preserve the full snapshot hash.
        for e in p['episodes']:
            ref = e['id']
            if ref not in self._specs:  # Agent may have only a subset confirmed
                continue
            spec = native._row_spec(p, e)
            if spec == self._specs[ref]:
                continue
            current = native._draft_row(ref, spec)
            if current['locked_version'] == self._rows[ref]['locked_version']:
                continue
            validate_episode(table['episodes'][ref], current, self._by_id)
            if sources is None:
                sources = table['sources'].copy()
            sources[ref] = confirmed_source(current)
            if ref == eid:
                row = current
        if sources is not None:
            table = {k: v for k, v in table.items() if k != 'snapshot_sha256'}
            table['sources'] = sources
            table['snapshot_sha256'] = digest(table)
        # A compact read never exposes its context. The wire copies all outgoing
        # data before projection. Full callers own a separate mutable registry.
        catalog = self._assets if compact else copy_data(self._assets)
        return (episode_context(template, row, catalog, table),
                {eid: copy_data(self._hints[eid])})
