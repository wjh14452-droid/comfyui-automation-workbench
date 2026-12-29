"""Identify explicitly delimited inline flashbacks in the locked script."""
import re

_OPEN = re.compile(r'(?:(?:插入|切入|进入)(?:一段)?(?:回忆|闪回)|(?:回忆|闪回)开始|flashback (?:starts?|begins?))', re.I)
_CLOSE = re.compile(r'(?:(?:回忆|闪回)(?:结束|结束了)|结束(?:回忆|闪回)|end (?:of )?flashback|flashback ends?)', re.I)

def inline_ranges(blocks):
    start = None
    for index, block in enumerate(blocks):
        if block.get('kind') == 'scene':
            start = None
        if block.get('kind') != 'action' or block.get('uncertain') or block.get('analysis_only'):
            continue
        text = str(block.get('text') or '').strip('△▲◆【】[] \t\r\n。！.!')
        if _OPEN.fullmatch(text):
            start = index
        elif start is not None and _CLOSE.fullmatch(text):
            yield start, index
            start = None

def boundary_hints(sources, *, indexed=None, frozen_scenes=()):
    """Issue time cuts only for full, ordered sources, never concatenated scene patches."""
    if indexed is None:
        from .missing_look import _source_blocks
        indexed = _source_blocks(sources)
    result = {}
    for eid, by_id in indexed.items():
        if eid in frozen_scenes or not by_id:
            continue
        blocks = list(by_id.values())
        hints = []
        for start, end in inline_ranges(blocks):
            hint = {'flashback_start':blocks[start]['id'], 'flashback_end':blocks[end]['id']}
            if start:
                hint['previous_scene_end'] = blocks[start-1]['id']
            if end+1 < len(blocks):
                hint['return_start'] = blocks[end+1]['id']
            hints.append(hint)
        if hints:
            result[eid] = hints
    return result
