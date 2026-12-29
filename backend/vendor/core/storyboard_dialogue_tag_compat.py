"""Frozen, source-bound conversion of complete dialogue tags; no inference/I/O."""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import hashlib,html,json,re

KEY='storyboard_dialogue_tag_compat_policy'
POLICY='SOURCE_BOUND_D_TAG_ATTRIBUTES_V1'
_ATTR=re.compile(r'''\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:"([^"<>]*)"|'([^'<>]*)')''')
_TAG=re.compile(r'''<d(?=\s|>)(?P<attrs>(?:[^<>"']|"[^"<>]*"|'[^'<>]*')*)>(?P<body>.*?)</d>''',re.S)
_TOKEN=re.compile(r'</?d(?=\s|/|>|$)',re.S)
_ALLOWED={'speaker','start','end','voice_mode','shot','speaker_asset_id','time'}

def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def validate_marker(context):
    if not isinstance(context,dict):raise ValueError('Dialogue compatibility context must be an object')
    if KEY not in context:return False
    if context[KEY]!=POLICY:raise ValueError('Dialogue tag compatibility policy differs from frozen task')
    return True

def enabled(job,context=None):
    parts=[job.get('payload',{}),job.get('versions',{})]
    if context is not None:parts.append(context)
    if any(not isinstance(p,dict) for p in parts):raise ValueError('Dialogue compatibility task fields must be objects')
    if not any(KEY in p for p in parts):return False
    if not all(validate_marker(p) for p in parts):raise ValueError('Dialogue tag compatibility missing frozen field')
    # Native episode inputs also carry this policy into queued quality work.
    # A matching pair cannot upgrade a legacy/foreign task into that contract.
    if job.get('job_type') not in ('STORYBOARD_EPISODE','STORYBOARD_QUALITY'):
        raise ValueError('Dialogue tag compatibility requires a frozen storyboard episode or quality task')
    if any(type(p.get('storyboard_data_contract')) is not int or p['storyboard_data_contract']!=1 for p in parts):
        raise ValueError('Dialogue tag compatibility requires its frozen storyboard data contract')
    return True

def _decimal(value):
    try:
        out=Decimal(str(value))
        if not out.is_finite():raise ValueError('Nonfinite dialogue time')
        return out
    except InvalidOperation as exc:raise ValueError('Invalid dialogue tag time') from exc

def _attributes(text):
    out={};offset=0
    while offset<len(text):
        if not text[offset:].strip():break
        m=_ATTR.match(text,offset)
        if not m:raise ValueError('Malformed dialogue tag attributes')
        key=m[1]
        if key not in _ALLOWED or key in out:raise ValueError('Unknown or duplicate dialogue tag attribute')
        out[key]=html.unescape(m[2] if m[2] is not None else m[3]);offset=m.end()
    return out

def normalize(segment,prompt):
    from video_dialogue_integrity import lines,require
    from v2_h3_prompt_envelope import parse_envelope,format_envelope
    from h3_speech_render_policy import enabled as speech_enabled,project_prompt
    if speech_enabled(segment):
        derived=project_prompt(segment,prompt)
        require(segment,derived)
        return derived,{'policy':POLICY,'changed':derived!=prompt,'source_sha256':digest(prompt),'derived_sha256':digest(derived),'transformations':[]}
    fields=parse_envelope(prompt)
    if fields is None:raise ValueError('Six-field prompt required for dialogue compatibility')
    detail=fields['detailed_description'];matches=list(_TAG.finditer(detail));tokens=list(_TOKEN.finditer(detail))
    if len(tokens)!=2*len(matches):raise ValueError('Incomplete or nested dialogue tags')
    expected=lines(segment)
    if not tokens:
        require(segment,prompt)
        return prompt,{'policy':POLICY,'changed':False,'source_sha256':digest(prompt),'derived_sha256':digest(prompt),'transformations':[]}
    # Physical shot order, not an optional user-supplied line.shot field.
    shots=segment.get('shots') or []
    if isinstance(shots,str):shots=json.loads(shots)
    if not isinstance(shots,list):raise ValueError('Dialogue shots must be a list')
    shot_numbers=[n for n,shot in enumerate(shots,1) for _line in shot.get('dialogue') or []]
    expected=[{**line,'shot':number} for line,number in zip(expected,shot_numbers)]
    if len(matches)!=len(expected):raise ValueError('Dialogue tag count differs from structured dialogue')
    replacements=[];changes=[]
    for index,(m,line) in enumerate(zip(matches,expected),1):
        if '<' in m['body'] or '>' in m['body']:raise ValueError('Nested or unescaped dialogue markup')
        if html.unescape(m['body'])!=line['text']:raise ValueError('Dialogue tag text differs from structured dialogue')
        attrs=_attributes(m['attrs'])
        for key in ('speaker','voice_mode','speaker_asset_id'):
            if key in attrs and attrs[key]!=line.get(key):raise ValueError('Dialogue tag '+key+' conflicts with structured dialogue')
        for key in ('start','end','shot'):
            if key in attrs and _decimal(attrs[key])!=_decimal(line[key]):raise ValueError('Dialogue tag '+key+' conflicts with structured dialogue')
        if 'time' in attrs:
            span=re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*(?:–|-)\s*(\d+(?:\.\d+)?)\s*',attrs['time'])
            if not span or _decimal(span[1])!=_decimal(line['start']) or _decimal(span[2])!=_decimal(line['end']):raise ValueError('Dialogue time range conflicts with structured dialogue')
        canonical_body=html.escape(line['text'],quote=False)
        if attrs or m['attrs'] or m['body']!=canonical_body:
            # Metadata moves out of the spoken tag; it is not discarded.
            label=(f"Utterance {index}, Shot {line['shot']}, {line['start']}–{line['end']} seconds; "
                   f"speaker={html.escape(json.dumps(line['speaker'],ensure_ascii=False),quote=False)}; voice_mode={line['voice_mode']}"
                   +(f"; speaker_asset_id={html.escape(json.dumps(line['speaker_asset_id'],ensure_ascii=False),quote=False)}" if 'speaker_asset_id' in attrs else '')
                   +'. Metadata is not spoken or displayed.\n')
            replacements.append((m.start(),m.end(),label+'<d>'+canonical_body+'</d>'))
            changes.append({'utterance':index,'path':'canonical_video_prompt.detailed_description','original_open_tag':detail[m.start():m.start('body')],'attributes':attrs,'speech_sha256':digest(line['text'])})
    for start,end,text in reversed(replacements):detail=detail[:start]+text+detail[end:]
    fields['detailed_description']=detail;derived=format_envelope(fields) if replacements else prompt;require(segment,derived)
    return derived,{'policy':POLICY,'changed':derived!=prompt,'source_sha256':digest(prompt),'derived_sha256':digest(derived),'transformations':changes}

def project(candidate,context):
    if not validate_marker(context):return deepcopy(candidate)
    result=deepcopy(candidate)
    if not isinstance(result,dict) or not isinstance(result.get('canonical_video_prompt'),str):raise ValueError('Complete segment prompt required')
    result['canonical_video_prompt'],_receipt=normalize(result,result['canonical_video_prompt'])
    return result
