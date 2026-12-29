"""One required property per outstanding segment. Reuse the locked native shot schema."""
import json
import re
from .response_json import decode_response
from .storyboard_expansion import _object

KEY = '_prompts_by_id_v1'


def _fields(request):
    fmt = request['response_format']['json_schema']
    if fmt['name']!='locked_video_prompt_expansion_v3_fixed_shots':
        return {}
    items = fmt['schema']['properties']['segments']['items']
    result = {}
    for branch in items.get('anyOf', [items]):
        fields = branch['properties']
        value = _object({k:v for k,v in fields.items() if k!='segment_id'})
        for sid in fields['segment_id']['enum']:
            if sid in result:
                return {}
            result[sid] = value
    held = request.get('_accepted_expansion_rows') or {}
    ids = [row['segment_id'] for row in request['payload']['segments'] if row['segment_id'] not in held]
    return {sid:result[sid] for sid in ids} if set(result)==set(ids) else {}


def attach(request):
    if not request.get('shot_authority_contract') or not _fields(request):
        return False
    request[KEY] = True
    return True


def outgoing(request):
    if not request.get(KEY):
        return request
    fields = _fields(request)
    if not fields:
        raise ValueError('未生成固定的提示词片段清单。')
    fmt = {'type':'json_schema','json_schema':{'name':'locked_video_prompts_by_id','strict':True,
                                              'schema':_object(fields)}}
    from .text_delivery_pages import KEY as PAGE
    system=request['system']+' Reply with JSON only, no Markdown or commentary.'
    if not request.get(PAGE):
        system+=' Output a single object indexed by the issued SEG keys. Do not wrap this map in an array.'
    system += (' Do not repeat the segment ID inside its value. Each shots property contains only the numbered '
               'keys issued for that segment. Translate each shot separately from its locked director_plan. '
               'Copy its exact actor tokens, including OFFSCREEN(...), even if the same person appears in an adjacent shot. '
               'Never add the image binding of someone addressed or heard from outside the frame.')
    for item in request['payload']['segments']:
        shots = item['plan']['shots']
        scope = item['shot_identity_scope']
        for index, shot in (shots.items() if isinstance(shots,dict) else enumerate(shots)):
            shot['allowed_cast_tokens'] = {k:scope[index].get(k,[]) for k in ('visible_bindings','offscreen_markers')}
    return {**request, 'system':system, 'response_format':fmt}


def assemble(request, raw):
    rows, _ = decode_response(raw)
    ids = _fields(request)
    if not ids or not isinstance(rows,dict) or set(rows)!=set(ids):
        raise ValueError('片段键与本次发放清单不一致。')
    segments = []
    for sid in ids:
        row = rows[sid]
        if not isinstance(row,dict) or 'segment_id' in row:
            raise ValueError('提示词段号重复或镜头格式无效。')
        segments.append({'segment_id':sid, **row})
    return json.dumps({'episode_id':request['payload']['episode_id'],'segments':segments},
                      ensure_ascii=False, separators=(',',':'))


def retry_source(source):
    """Hand complete, individually verifiable rows to the usual scoped repair.

    Keep the terminal journal untouched. This never publishes a prefix or
    confirms an unknown charge. The resumed batch must still validate every
    requested segment against the same frozen plan.
    """
    request=source.get('request') or {}
    if not request.get(KEY) or not source.get('raw'):return source
    from .response_repair import provider_blocked
    diagnostic=(source.get('artifacts') or {}).get('diagnostic') or {}
    if provider_blocked(source) or diagnostic.get('refusal') or source.get('response_repair_blocked'):return source
    status=source.get('status')
    if status not in ('UNKNOWN','FAILED'):return source
    # Some HTTP 200 streams end with an upstream error after several complete
    # segment objects. Recover the same validated prefix as on a socket reset.
    if status!='FAILED' or source.get('stage')!='response_format':
        category=diagnostic.get('category')
        if category=='upstream_unavailable':
            if diagnostic.get('phase')!='read_response' or diagnostic.get('http_status')!=200:return source
        elif category not in ('incomplete_stream','connection_error','timeout'):return source
    try:
        rows=_finished_values(source['raw'],_fields(request))
        if not rows:return source
        data={'episode_id':request['payload']['episode_id'],'segments':rows}
        return dict(source,raw=json.dumps(data,ensure_ascii=False),status='FAILED',stage='response_format')
    except (KeyError,TypeError,ValueError,RecursionError):
        return source


def _finished_values(raw,issued):
    from .catalog_update_slots import _distinct
    decoder=json.JSONDecoder(object_pairs_hook=_distinct)
    raw=raw.strip()
    if not raw.startswith('{'):return []
    index=1
    completed={}
    while index<len(raw):
        head=re.compile(r'\s*"(SEG\d+)"\s*:\s*').match(raw,index)
        if not head:return []
        key=head[1]
        if key not in issued or key in completed:return []
        try:
            value,index=decoder.raw_decode(raw,head.end())
        except json.JSONDecodeError:
            break
        if not isinstance(value,dict) or 'segment_id' in value:return []
        completed[key]={'segment_id':key,**value}
        while index<len(raw) and raw[index].isspace():index+=1
        if index>=len(raw) or raw[index:]=='}':break
        if raw[index]!=',':return []
        index+=1
        if not raw[index:].strip():break
    if not completed or len(completed)>=len(issued):return []
    return [completed[k] for k in issued if k in completed]
