"""One index for the relationship prompt, scene assembly and shot projection."""

import re
from collections import defaultdict

from .missing_look import definition

from .outfit_policy import STAGES, special


def episode_number(value):
    match = re.fullmatch(r'EP(\d+)', str(value or ''))
    return int(match[1]) if match else None


def daily_stage(look):
    """Only a person's own daily assignment can establish a default."""
    if look.get('asset_type') != 'LOOK' or not look.get('parent_asset_id'):
        return None
    design = definition(look)
    stage = design.get('daily_story_stage')
    if stage not in STAGES:
        return None
    if special(look):
        return None
    return stage


def _window(look):
    d = definition(look)
    start = episode_number(d.get('daily_phase_start_episode'))
    if 'daily_phase_start_episode' in d:
        return (start, start) if start is not None else None
    # For older catalogs use only explicit applicability of this daily LOOK.
    # Paragraph citations and appearance order in the catalog are not boundaries.
    usage = d.get('usage_rules')
    if not isinstance(usage, dict):
        return None
    event = re.match(r'^(EP\d+)(?=[:：\s]|$)', str(usage.get('start_event') or ''))
    if event:
        n = episode_number(event[1])
        return n, n
    ids = usage.get('episode_ids')
    if isinstance(ids, list):
        nums = [n for eid in ids if (n := episode_number(eid)) is not None]
        if nums:
            return min(nums), max(nums)
    return None


def before_start(look, episode_id):
    """With no default (incomplete timeline), never infer an early debut."""
    window = _window(look) if daily_stage(look) else None
    n = episode_number(episode_id)
    return window is not None and n is not None and n < window[0]


def _intervals(rows):
    """No ID tie-breaks, guessed thirds, or unbounded EARLY across missing phases."""
    if any(len(looks) > 1 for looks in rows.values()):
        return ()
    ordered = [(s, rows[s][0], _window(rows[s][0])) for s in STAGES if rows.get(s)]
    windows = [w for _, _, w in ordered if w]
    if any(a[1] >= b[0] for a, b in zip(windows, windows[1:])):
        return ()
    intervals = []
    for index, (stage, look, span) in enumerate(ordered):
        if span is None:
            continue
        after = ordered[index + 1:]
        # A missing boundary must not undo a later phase actually chosen in
        # this scene. A later known interval remains independently usable.
        if after and after[0][2] is None:
            continue
        design = definition(look)
        if 'daily_phase_start_episode' not in design and not re.match(
                r'^EP\d+(?=[:：\s]|$)', str(design['usage_rules'].get('start_event') or '')):
            # Legacy lists may be sparse evidence, not a license to extend a
            # late appearance to every subsequent episode.
            intervals.extend((n, n+1, look['asset_id']) for eid in design['usage_rules']['episode_ids']
                             if (n := episode_number(eid)) is not None)
        else:
            intervals.append((span[0], after[0][2][0] if after else None, look['asset_id']))
    return intervals


def defaults(catalog, episode_ids):
    by_person = defaultdict(lambda: defaultdict(list))
    for look in catalog:
        stage = daily_stage(look)
        if stage:
            by_person[look['parent_asset_id']][stage].append(look)
    timelines = {ref: _intervals(rows) for ref, rows in by_person.items()}
    resolved = {}
    for eid in episode_ids:
        number = episode_number(eid)
        if number is None:
            continue
        current = {ref: look for ref, windows in timelines.items() for start, end, look in windows
                   if start <= number and (end is None or number < end)}
        if current:
            resolved[eid] = current
    return resolved
