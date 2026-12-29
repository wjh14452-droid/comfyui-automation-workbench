"""Read the scene anchors for a visible service role without changing the script or the cast."""
import json
import re
from functools import lru_cache


_SHIFT = re.compile(
    r'^[▲△◆【（( \t\[]*(?:闪回|回忆|穿越|回到|切回|时空转换|时间切至|故事发生在|'
    r'flashback\b|back to\b|cut to\b|time jump\b)', re.I)
_RETURN = re.compile(r'闪回结束|回忆结束|回到当下|切回现实|end (?:of )?flashback|back to (?:the )?present', re.I)
_NUMBERED = re.compile(r'^\s*【?\d{1,3}\s*[-—－]\s*\d{1,3}(?!\d)')
_DATE_OPENING = re.compile(r'^[▲△◆【（( \t\[]*((?:上个?世纪|二十世纪|20世纪)?(?:[一二三四五六七八九][十〇零]|\d{2,4})年代|(?:1\d{3}|一[八九][〇零○一二三四五六七八九]{2})年)(?=[初中末，,。 \t】）)]|$)')


def _heading(block):
    if block.get('analysis_only') or block.get('uncertain') or block.get('kind') == 'dialogue':
        return ''
    text = (block.get('text') or '').strip()
    if block.get('kind') == 'scene' or _NUMBERED.match(text):
        return text
    if block.get('kind') in ('action', 'narration', 'context', 'unknown') and _SHIFT.match(text):
        return re.split(r'[。；，,;“「"]', text, 1)[0]
    if block.get('kind') in ('action', 'narration'):
        date = _DATE_OPENING.match(text)
        if date:
            return date[1]
    return ''


def paragraph_headings(rows):
    """Scope headings and time transitions within one episode, never across a scene cut."""
    result = {}
    heading = shift = ''
    for row in rows:
        cue = _heading(row)
        if cue:
            if row.get('kind') == 'scene' or _NUMBERED.match(cue):
                heading, shift = cue, ''
            else:
                shift = '' if _RETURN.search(cue) else cue
        result[row['id']] = tuple(filter(None, (shift, heading)))
    return result


@lru_cache(maxsize=64)
def _paragraph_headings(spec):
    from .native import _frozen_draft
    return paragraph_headings(json.loads(_frozen_draft(*spec)[0]).get('blocks', []))


def scene_headings(index, ids):
    # A numbered heading can precede an explicit flashback in the same range.
    # The paragraphs staging the action carry the more specific time layer.
    return tuple(dict.fromkeys(v for key in reversed(ids) if isinstance(key,str)
                               for v in index.get(key.split(':')[-1], ())))


def _source(project, eid, ids):
    from .native import _row_spec
    e = next((item for item in project.get('episodes', ()) if item.get('id') == eid), None)
    if not e or not e.get('text') or not ids:
        return ()
    index = _paragraph_headings(_row_spec(project, e))
    # A transition may occur inside one numbered scene. Do not carry a date
    # from an earlier paragraph into the next independent scene.
    return scene_headings(index, ids)


def _scenes(project, eid):
    return ((project.get('relationships') or {}).get('episodes') or {}).get(eid, {}).get('scenes', ())


def shot_facts(project, eid, shot):
    if not eid:
        return ()
    ids = [key.split(':')[-1] for key in shot.get('source_paragraph_ids') or ()
           if isinstance(key,str) and (':' not in key or key.startswith(eid+':'))]
    location = shot.get('scene_ref')
    scenes = [scene for scene in _scenes(project, eid)
              if (not location or location in (scene.get('location_refs') or ()))
              and ((ids and set(ids).intersection(scene.get('source_paragraph_ids') or ()))
                   or (shot.get('scene_id') and scene.get('scene_id') == shot['scene_id']))]
    scene = scenes[0] if len(scenes) == 1 else {}
    return _source(project, eid, ids or scene.get('source_paragraph_ids')) + (scene.get('place'),)


def image_scenes(project, asset):
    """Yield only actual uses of this exact LOOK, not all scenes of its wearer."""
    from .presence import presence_type
    aid = asset.get('asset_id')
    if not aid:
        return
    look = asset.get('asset_type') == 'LOOK'
    locations = {a['asset_id']: a for a in project.get('assets', ()) if a.get('asset_type') == 'LOCATION'}
    found = False
    for eid in ((project.get('relationships') or {}).get('episodes') or {}):
        for scene in _scenes(project, eid):
            for person in scene.get('people', ()):
                if presence_type(person) != 'visible':
                    continue
                if look and aid not in (person.get('look_refs') or ()):
                    continue
                if not look and person.get('person_ref') != aid:
                    continue
                found = True
                facts = _source(project, eid, scene.get('source_paragraph_ids')) + (scene.get('place'),)
                refs = person.get('location_refs') or scene.get('location_refs') or ()
                for ref in refs or (None,):
                    yield facts, locations.get(ref)
    if not found and look:
        # Before relationships have been saved, only qualified source IDs
        # are safe. A local P000003 alone can belong to every episode.
        design = asset.get('definition') or {}
        context = design.get('setting_context')
        if not isinstance(context,dict):
            context = {}
        for ref in context.get('evidence_paragraph_ids') or asset.get('evidence') or ():
            if isinstance(ref, str) and re.fullmatch(r'EP\d+:P\d+', ref):
                facts = _source(project, ref.split(':')[0], [ref])
                if facts:
                    yield facts, None
