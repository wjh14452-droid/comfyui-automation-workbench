"""Compile standalone flashback boundaries without altering the frozen script."""
import re

RULE = ('kind=transition 是闪回进出点。按原文拍全其中的动作和对白，'
        '工作台把边界自动关联到闪回内的首镜和末镜。边界不单独成镜，不作动作编号或台词。')

_OPEN = re.compile(r'闪回开始|进入闪回|(?:begin|start) flashback|flashback (?:begins?|starts?)', re.I)
_CLOSE = re.compile(r'闪回结束|结束闪回|(?:end|exit) flashback|flashback ends?', re.I)


def boundaries(payload):
    """Yield (marker, edge, adjacent content). Ambiguous or empty spans stay intact."""
    stack = []
    units = payload.get('source_units', ())
    speaking = {t.get('source_paragraph_id') for t in payload.get('required_dialogue', ())}
    for i, unit in enumerate(units):
        pid = unit.get('paragraph_id')
        if (not pid or unit.get('analysis_only') or pid in speaking
                or unit.get('kind') not in ('action', 'transition')):
            continue
        text = (unit.get('text') or '').strip().lstrip('▲△●◆').strip().rstrip('.。').strip()
        if _OPEN.fullmatch(text):
            stack.append(i)
        elif _CLOSE.fullmatch(text) and stack:
            start = stack.pop()
            body = [u['paragraph_id'] for u in units[start+1:i] if not u.get('analysis_only')
                    and u.get('paragraph_id') and u.get('kind') in ('action','dialogue','narration')]
            if body:
                yield units[start]['paragraph_id'], 'enter', body[0]
                yield pid, 'exit', body[-1]


def classify(payload):
    """New orders and older receipts share a private storyboard-only projection."""
    edges = {pid:edge for pid,edge,_ in boundaries(payload)}
    if not edges:
        return payload
    result = dict(payload)
    result['source_units'] = [
        dict(u,kind='transition',flashback=edges[u['paragraph_id']]) if u.get('paragraph_id') in edges else u
        for u in payload['source_units']]
    if 'required_action_clauses' in payload:
        result['required_action_clauses'] = {k:v for k,v in payload['required_action_clauses'].items() if k not in edges}
    return result


def link(obj, payload, *, apply=False):
    """Use the first/last occurrence of the adjacent source, including split speech."""
    edges = list(boundaries(payload))
    if not edges:
        return {}
    from .storyboard_scene_scope import scenes
    turns = {t['turn_ref']:t.get('source_paragraph_id') for t in payload.get('required_dialogue', ()) if t.get('turn_ref')}
    shots = [(si,hi,s) for si,r in enumerate(obj.get('segments',()),1)
             for hi,s in enumerate(r.get('segment',r).get('shots',()),1)]
    linked = {}
    for marker,edge,anchor in edges:
        # A broad source window can cover several shots. For a dialogue edge
        # prefer the shot actually playing that part of the locked turn.
        candidates = [row for row in shots if any(turns.get(d.get('turn_ref'))==anchor
                      for d in row[2].get('dialogue',()))]
        if not candidates:
            candidates = [row for row in shots if anchor in row[2].get('source_paragraph_ids',())]
        if not candidates:
            continue
        si,hi,shot = candidates[0 if edge=='enter' else -1]
        owners = [s for s in scenes(payload) if marker in s.get('source_paragraph_ids',())]
        if scenes(payload) and not any(anchor in s['source_paragraph_ids'] and
                (not s.get('location_refs') or shot.get('scene_ref') in s['location_refs']) for s in owners):
            continue
        linked[marker] = dict(edge=edge,anchor=anchor,segment=si,shot=hi)
        if apply:
            ids = shot['source_paragraph_ids']
            if marker not in ids:
                ids.insert(0 if edge=='enter' else len(ids),marker)
            # Older orders could ask the director to tag the boundary as an
            # action. Only retire that exact tag on its verified boundary shot.
            text=shot.get('director_plan') or ''
            tag=f'[ACTION {marker}.1]'
            if tag in text and text.replace(tag,'').strip():
                shot['director_plan']=text.replace(tag,'')
    return linked
