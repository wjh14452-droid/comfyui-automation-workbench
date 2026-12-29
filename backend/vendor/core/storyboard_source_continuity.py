"""Pure, deliberately narrow source-continuity prototype; no APP integration.

Only supported explicit opening-scene language and a unique shared fixed-space
anchor can prove an edge. Similar place labels, model booleans and costume do
not prove it. Original source/draft objects are never rewritten.
"""
from copy import deepcopy
import hashlib,json,re
KEY='storyboard_source_continuity_policy'
POLICY='SOURCE_BOUND_CROSS_EPISODE_CONTINUITY_V1'
HASH_KEY='storyboard_source_continuity_snapshot_sha256'
_SCENE=re.compile(r'^\s*\d+\s*[-.]\s*\d+\s+(?P<place>.+?)\s+(?P<io>内|外|内外)\s+(?P<time>日|夜|晨|黄昏)(?P<suffix>[^\r\n]*)\s*$')
_CUE=re.compile(r'^[（(]\s*(?P<cue>紧接上集\s*[，,]\s*同一时刻\s*[，,]\s*动作未中断)\s*[）)]$')
_GENERIC={'客厅','房间','室内','室外','门口','街道','屋内','屋外','桌前'}
_AMBIGUOUS_ANCHOR=re.compile(r'(?:另一|第二|两|三|多|数)张(?:桌子|桌)')
_CONFLICTING_ENTRY=re.compile(r'次日|隔日|闪回|回忆|不是上集|并非上集|另一间|换到|动作已中断|时间已经跳转')
class ContinuityError(ValueError):pass
def text_sha(value):return hashlib.sha256(value.encode('utf8')).hexdigest()
def digest(value):return text_sha(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False))

def _rows(rows):
    if not isinstance(rows,list) or len(rows)<2:raise ContinuityError('TWO_OR_MORE_COMPLETE_EPISODES_REQUIRED')
    ordered=sorted(deepcopy(rows),key=lambda r:r['episode_order'])
    if len({r['episode_order'] for r in ordered})!=len(ordered) or len({r['episode_id'] for r in ordered})!=len(ordered):raise ContinuityError('EPISODE_ORDER_OR_ID_DUPLICATE')
    if len({r['project_id'] for r in ordered})!=1 or len({r['source_version'] for r in ordered})!=1:raise ContinuityError('CROSS_PROJECT_OR_SOURCE_VERSION')
    end=0;whole='';out=[]
    for row in ordered:
        if row['status']!='LOCKED' or row['source_start']!=end or row['source_end']!=end+len(row['source_text']):raise ContinuityError('SOURCE_OFFSETS_OR_LOCK_INVALID')
        if text_sha(row['draft'])!=row['locked_version']:raise ContinuityError('LOCKED_DRAFT_SHA_MISMATCH')
        draft=json.loads(row['draft'])
        if draft.get('production_mode') not in ('domestic_source_passthrough','original_source_passthrough') or draft.get('source_sha256')!=text_sha(row['source_text']):raise ContinuityError('EXACT_ORIGINAL_PASSTHROUGH_REQUIRED')
        blocks=draft.get('blocks');at=0
        if not isinstance(blocks,list):raise ContinuityError('SOURCE_BLOCKS_REQUIRED')
        for b in blocks:
            if b.get('start')!=at or b.get('end')!=at+len(b['text']) or row['source_text'][b['start']:b['end']]!=b['text']:raise ContinuityError('SOURCE_BLOCK_SPAN_MISMATCH')
            at=b['end']
        if at!=len(row['source_text']):raise ContinuityError('SOURCE_BLOCK_COVERAGE_MISMATCH')
        whole+=row['source_text'];end=row['source_end'];out.append((row,draft))
    if text_sha(whole)!=ordered[0]['source_version']:raise ContinuityError('FULL_ORIGINAL_SOURCE_SHA_MISMATCH')
    return out
def _span(row,block,start=0,end=None):
    end=len(block['text']) if end is None else end;left=block['start']+start;right=block['start']+end;excerpt=row['source_text'][left:right]
    return {'episode_id':row['episode_id'],'paragraph_id':block['id'],'local_char_span':[left,right],'global_char_span':[row['source_start']+left,row['source_start']+right],'excerpt':excerpt,'excerpt_sha256':text_sha(excerpt)}
def _scenes(row,draft):
    result=[]
    for i,b in enumerate(draft['blocks']):
        if b.get('kind')!='scene':continue
        m=_SCENE.fullmatch(b['text'].strip())
        if not m:continue
        result.append((i,b,m))
    return result
def _edge(left,right):
    previous,pdraft=left;current,cdraft=right;ps=_scenes(previous,pdraft);cs=_scenes(current,cdraft)
    def reject(reason):return None,{'previous_episode_id':previous['episode_id'],'next_episode_id':current['episode_id'],'status':'NOT_PROVEN','reason':reason}
    if not ps or not cs:return reject('EXPLICIT_SOURCE_SCENE_HEADING_REQUIRED')
    pi,pblock,pm=ps[-1];ci,cblock,cm=cs[0]
    # A dialogue quotation or later scene is never the opening scene cue.
    if any(b.get('kind') not in ('episode','context','blank') for b in cdraft['blocks'][:ci]):return reject('ACTION_OR_DIALOGUE_PRECEDES_OPENING_SCENE')
    cue=_CUE.fullmatch(cm['suffix'].strip())
    if not cue:return reject('EXACT_SAME_TIME_UNINTERRUPTED_PREVIOUS_EPISODE_CUE_REQUIRED')
    pplace=' '.join(pm['place'].split());cplace=' '.join(cm['place'].split())
    if pplace!=cplace or pm['io']!=cm['io']:return reject('DIFFERENT_PHYSICAL_SOURCE_SCENE')
    if pm['time']!=cm['time']:return reject('SOURCE_TIME_OF_DAY_CONTRADICTS_SAME_MOMENT')
    if pplace in _GENERIC:return reject('GENERIC_PLACE_NOT_UNIQUE_PHYSICAL_IDENTITY')
    if sum(' '.join(m['place'].split())==pplace and m['io']==pm['io'] for _,_,m in ps)!=1:return reject('PREVIOUS_SCENE_NAME_REUSED_AMBIGUOUSLY')
    stop=cs[1][0] if len(cs)>1 else len(cdraft['blocks'])
    pactions=[b for b in pdraft['blocks'][pi+1:] if b.get('kind')=='action' or b['text'].lstrip().startswith('△')]
    cactions=[b for b in cdraft['blocks'][ci+1:stop] if b.get('kind')=='action' or b['text'].lstrip().startswith('△')]
    if any(_CONFLICTING_ENTRY.search(b['text']) for b in cactions):return reject('EXPLICIT_SOURCE_ENTRY_CONTRADICTION')
    if any(_AMBIGUOUS_ANCHOR.search(b['text']) for b in pactions+cactions):return reject('MULTIPLE_FIXED_SPACE_ANCHORS_AMBIGUOUS')
    # Supported physical coreference is intentionally finite. Same place alone
    # fails: require explicit same-table source reference into unique exit set.
    cref=next(((b,re.search(r'同一张桌子',b['text'])) for b in cactions if re.search(r'同一张桌子',b['text'])),None)
    pref=next(((b,re.search(r'桌子',b['text'])) for b in reversed(pactions) if re.search(r'桌子',b['text'])),None)
    if cref is None or pref is None:return reject('SAME_PHYSICAL_FIXED_SPACE_COREFERENCE_NOT_PROVEN')
    cb,cma=cref;pb,pma=pref;cue_text=cue['cue'];cue_start=cblock['text'].find(cue_text)
    if cue_start<0:return reject('CUE_SPAN_NOT_EXACT')
    evidence={'previous_exit_scene':_span(previous,pblock),'next_entry_scene':_span(current,cblock),'continuity_cue':_span(current,cblock,cue_start,cue_start+len(cue_text)),'previous_fixed_anchor':_span(previous,pb,pma.start(),pma.end()),'next_same_fixed_anchor':_span(current,cb,cma.start(),cma.end())}
    identity={'source_named_place':pplace,'interior_exterior':pm['io'],'fixed_space_anchor':'唯一源场景中的桌子→同一张桌子','source_version':previous['source_version']}
    value={'previous_episode_id':previous['episode_id'],'next_episode_id':current['episode_id'],'qualification':'EXPLICIT_UNINTERRUPTED_SOURCE_WITH_UNIQUE_SHARED_FIXED_SPACE_REFERENCE','physical_scene_identity':identity,'evidence':evidence}
    value['edge_sha256']=digest(value);return value,None
def build_snapshot(rows):
    original=deepcopy(rows);validated=_rows(rows);bindings=[];edges=[];unproven=[]
    for row,draft in validated:
        bindings.append({k:deepcopy(row[k]) for k in ('project_id','source_version','episode_id','episode_order','source_start','source_end','locked_version')}|{'source_slice_sha256':text_sha(row['source_text']),'source_blocks_sha256':digest(draft['blocks'])})
    for pair in zip(validated,validated[1:]):
        edge,issue=_edge(*pair)
        if edge:edges.append(edge)
        else:unproven.append(issue)
    body={'policy':POLICY,'episode_bindings':bindings,'edges':edges,'not_proven':unproven}
    assert rows==original
    return {'snapshot':body,'snapshot_sha256':digest(body)}
def validate_snapshot(value,rows):
    if not isinstance(value,dict) or set(value)!= {'snapshot','snapshot_sha256'} or digest(value['snapshot'])!=value['snapshot_sha256']:raise ContinuityError('SNAPSHOT_DIGEST_MISMATCH')
    if value!=build_snapshot(rows):raise ContinuityError('SOURCE_OR_EDGE_SNAPSHOT_CHANGED')
    return value['snapshot']
def freeze_new(job_type,payload,versions,snapshot):
    if job_type not in ('STORYBOARD_EPISODE','STORYBOARD_QUALITY'):raise ContinuityError('FOREIGN_JOB_TYPE')
    p,v=deepcopy(payload),deepcopy(versions)
    if any(KEY in x or HASH_KEY in x for x in (p,v)):raise ContinuityError('EXISTING_TASK_POLICY_CANNOT_BE_REPLACED')
    if any(type(x.get('storyboard_data_contract')) is not int or x['storyboard_data_contract']!=1 for x in (p,v)):raise ContinuityError('PAIRED_STORYBOARD_DATA_CONTRACT_REQUIRED')
    for x in (p,v):x.update({KEY:POLICY,HASH_KEY:snapshot['snapshot_sha256']})
    return p,v
def validate_job(job,snapshot,rows,context=None):
    parts=[job.get('payload',{}),job.get('versions',{})]+([] if context is None else [context])
    if any(not isinstance(x,dict) for x in parts):raise ContinuityError('OBJECT_FIELDS_REQUIRED')
    if not any(KEY in x or HASH_KEY in x for x in parts):return False
    if job.get('job_type') not in ('STORYBOARD_EPISODE','STORYBOARD_QUALITY'):raise ContinuityError('FOREIGN_JOB_TYPE')
    for x in parts:
        if x.get(KEY)!=POLICY or x.get(HASH_KEY)!=snapshot.get('snapshot_sha256') or type(x.get('storyboard_data_contract')) is not int or x['storyboard_data_contract']!=1:raise ContinuityError('PAIRED_FROZEN_POLICY_OR_DATA_MISMATCH')
    body=validate_snapshot(snapshot,rows)
    binding=next((r for r in body['episode_bindings'] if r['episode_id']==job.get('target_id') and r['project_id']==job.get('project_id')),None)
    if binding is None:raise ContinuityError('JOB_PROJECT_OR_EPISODE_NOT_IN_SNAPSHOT')
    return True
def link_for(snapshot,previous_episode_id,next_episode_id):
    # No model continues_next_episode boolean is consulted or rewritten.
    return deepcopy(next((e for e in snapshot['snapshot']['edges'] if e['previous_episode_id']==previous_episode_id and e['next_episode_id']==next_episode_id),None))

# Native integration below is separate from the conservative pure source reader.
TABLE='storyboard_source_continuity_snapshots'
def validate_marker(context):
    if not isinstance(context,dict):raise ContinuityError('CONTINUITY_CONTEXT_OBJECT_REQUIRED')
    if KEY not in context and HASH_KEY not in context:return False
    value=context.get(HASH_KEY)
    if context.get(KEY)!=POLICY or not isinstance(value,str) or len(value)!=64 or any(ch not in '0123456789abcdef' for ch in value):raise ContinuityError('CONTINUITY_POLICY_OR_HASH_INVALID')
    return True
def frozen_markers(context):
    return {KEY:context[KEY],HASH_KEY:context[HASH_KEY]} if validate_marker(context) else {}
def enabled(job,context=None):
    parts=[job.get('payload',{}),job.get('versions',{})]+([] if context is None else [context])
    if any(not isinstance(x,dict) for x in parts):raise ContinuityError('CONTINUITY_JOB_FIELDS_OBJECT_REQUIRED')
    if not any(KEY in x or HASH_KEY in x for x in parts):return False
    if job.get('job_type') not in ('STORYBOARD_EPISODE','STORYBOARD_QUALITY'):raise ContinuityError('CONTINUITY_FOREIGN_JOB_TYPE')
    if not all(validate_marker(x) for x in parts) or len({x[HASH_KEY] for x in parts})!=1:raise ContinuityError('CONTINUITY_PAIRED_FIELDS_DIFFER')
    if any(type(x.get('storyboard_data_contract')) is not int or x['storyboard_data_contract']!=1 for x in parts):raise ContinuityError('CONTINUITY_PAIRED_DATA_CONTRACT_REQUIRED')
    return True
def ensure_schema(db):
    db.execute(f'''CREATE TABLE IF NOT EXISTS {TABLE}(snapshot_sha256 TEXT PRIMARY KEY,project_id TEXT NOT NULL,production_version TEXT NOT NULL,snapshot TEXT NOT NULL,created_at REAL NOT NULL)''')
    for operation in ('UPDATE','DELETE'):
        db.execute(f'''CREATE TRIGGER IF NOT EXISTS {TABLE}_no_{operation.lower()} BEFORE {operation} ON {TABLE} BEGIN SELECT RAISE(ABORT,'Immutable source continuity snapshot'); END''')
def _exists(db,name):return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone())
def _dump(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
def _bound_body(rows,project,production):
    if digest([(r['episode_id'],r['locked_version']) for r in rows])!=production:raise ContinuityError('CONTINUITY_PRODUCTION_CHANGED')
    if any('same_scene_as_previous_episode' in b or b.get('production_authority')=='manual' or b.get('_manual_override') is True for r in rows for b in json.loads(r['draft']).get('blocks',[])):
        raise ContinuityError('EXISTING_EXPLICIT_OR_MANUAL_CONTINUITY_ANNOTATION_RETAINS_OLD_PATH')
    body=build_snapshot(rows)['snapshot']
    if any(r['project_id']!=project for r in rows):raise ContinuityError('CONTINUITY_PROJECT_CHANGED')
    return {**body,'schema_version':1,'project_id':project,'production_version':production}
def _episode_id(job):
    return job.get('payload',{}).get('episode_id',job.get('target_id')) if job.get('job_type')=='STORYBOARD_QUALITY' else job.get('target_id')
def _brief_edge(edge):
    return {k:deepcopy(edge[k]) for k in ('edge_sha256','previous_episode_id','next_episode_id','physical_scene_identity')}|{'source_evidence':deepcopy(edge['evidence'])}

def _sha_value(value):return isinstance(value,str) and len(value)==64 and all(ch in '0123456789abcdef' for ch in value)

def _evidence_span(value,episode):
    keys={'episode_id','paragraph_id','local_char_span','global_char_span','excerpt','excerpt_sha256'}
    if not isinstance(value,dict) or set(value)!=keys or value.get('episode_id')!=episode or not isinstance(value.get('paragraph_id'),str) or not value['paragraph_id'] or not isinstance(value.get('excerpt'),str) or not value['excerpt']:
        raise ContinuityError('CONTINUITY_REQUEST_SOURCE_EVIDENCE_SHAPE')
    for key in ('local_char_span','global_char_span'):
        span=value[key]
        if not isinstance(span,list) or len(span)!=2 or any(type(n) is not int for n in span) or span[0]<0 or span[1]<=span[0] or span[1]-span[0]!=len(value['excerpt']):raise ContinuityError('CONTINUITY_REQUEST_SOURCE_EVIDENCE_OFFSETS')
    if value['global_char_span'][0]<value['local_char_span'][0] or value['excerpt_sha256']!=text_sha(value['excerpt']):raise ContinuityError('CONTINUITY_REQUEST_SOURCE_EVIDENCE_HASH')

def validate_request_metadata(context):
    """Pure wire checks, never a substitute for native snapshot/DB verification.

    Internal hashes prove only the supplied compact evidence is self-consistent.
    request_metadata/validate_frozen_job must still bind it to immutable sources.
    """
    if not validate_marker(context):
        if 'source_continuity' in context:raise ContinuityError('OLD_CONTEXT_CANNOT_GAIN_CONTINUITY_METADATA')
        return None
    metadata=context.get('source_continuity');episode=context.get('episode_id')
    if not isinstance(episode,str) or not episode or not isinstance(metadata,dict) or set(metadata)!={'policy','snapshot_sha256','episode_id','incoming','outgoing'} or metadata.get('policy')!=POLICY or metadata.get('snapshot_sha256')!=context[HASH_KEY] or metadata.get('episode_id')!=episode:
        raise ContinuityError('CONTINUITY_REQUEST_METADATA_BINDING')
    seen=set()
    for side in ('incoming','outgoing'):
        edges=metadata[side]
        if not isinstance(edges,list) or len(edges)>1:raise ContinuityError('CONTINUITY_REQUEST_EDGE_LIST')
        for edge in edges:
            if not isinstance(edge,dict) or set(edge)!={'edge_sha256','previous_episode_id','next_episode_id','physical_scene_identity','source_evidence'}:raise ContinuityError('CONTINUITY_REQUEST_EDGE_SHAPE')
            previous,next_=edge['previous_episode_id'],edge['next_episode_id']
            if not all(isinstance(x,str) and x for x in (previous,next_)) or previous==next_ or (next_ if side=='incoming' else previous)!=episode:raise ContinuityError('CONTINUITY_REQUEST_EDGE_ENDPOINTS')
            identity=edge['physical_scene_identity'];evidence=edge['source_evidence']
            if not isinstance(identity,dict) or set(identity)!={'source_named_place','interior_exterior','fixed_space_anchor','source_version'} or not isinstance(identity['source_named_place'],str) or not identity['source_named_place'] or identity['interior_exterior'] not in ('内','外','内外') or identity['fixed_space_anchor']!='唯一源场景中的桌子→同一张桌子' or not _sha_value(identity['source_version']):raise ContinuityError('CONTINUITY_REQUEST_PHYSICAL_SCENE_SHAPE')
            evidence_keys={'previous_exit_scene','next_entry_scene','continuity_cue','previous_fixed_anchor','next_same_fixed_anchor'}
            if not isinstance(evidence,dict) or set(evidence)!=evidence_keys:raise ContinuityError('CONTINUITY_REQUEST_SOURCE_EVIDENCE_KEYS')
            for key,value in evidence.items():_evidence_span(value,previous if key.startswith('previous_') else next_)
            for ep in (previous,next_):
                offsets={x['global_char_span'][0]-x['local_char_span'][0] for x in evidence.values() if x['episode_id']==ep}
                if len(offsets)!=1:raise ContinuityError('CONTINUITY_REQUEST_SOURCE_EVIDENCE_ORIGIN')
            cue,heading=evidence['continuity_cue'],evidence['next_entry_scene']
            delta=cue['local_char_span'][0]-heading['local_char_span'][0]
            if cue['paragraph_id']!=heading['paragraph_id'] or delta<0 or heading['excerpt'][delta:delta+len(cue['excerpt'])]!=cue['excerpt'] or not _CUE.fullmatch('（'+cue['excerpt']+'）'):raise ContinuityError('CONTINUITY_REQUEST_CUE_SPAN')
            reconstructed={'previous_episode_id':previous,'next_episode_id':next_,'qualification':'EXPLICIT_UNINTERRUPTED_SOURCE_WITH_UNIQUE_SHARED_FIXED_SPACE_REFERENCE','physical_scene_identity':identity,'evidence':evidence}
            if not _sha_value(edge['edge_sha256']) or edge['edge_sha256']!=digest(reconstructed) or edge['edge_sha256'] in seen:raise ContinuityError('CONTINUITY_REQUEST_EDGE_HASH')
            seen.add(edge['edge_sha256'])
    return deepcopy(metadata)
