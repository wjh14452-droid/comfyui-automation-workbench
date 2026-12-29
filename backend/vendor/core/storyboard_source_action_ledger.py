"""Offline candidate: source-bound English action ledger, one model output.

No API, DB opening, queue or production access. A supplied DB connection is
used only for immutable birth reads. The ledger proves
source allocation, not cross-language semantic equivalence or video execution.
"""
from copy import deepcopy
import hashlib
import html
import json
import math
import re

KEY='storyboard_source_action_ledger_policy'
POLICY='SOURCE_ACTION_LEDGER_SINGLE_OUTPUT_V1'
ACTION_KINDS=frozenset(('action','stage_direction','scene_action'))
ENTRY_FIELDS=frozenset(('paragraph_id','source_start','source_end','shot_index','start','end','entry_kind','action_direction'))
ENTRY_KINDS=frozenset(('action','state','performance_note'))
DERIVED=('canonical_video_prompt','source_action_ledger_receipt')
META_FIELDS=('subject_definitions','summary','retention_analysis','overall_soundscape','non_diegetic_music')
RULE=('SOURCE ACTION LEDGER single output v1: Copy paragraph IDs and original source offsets; never calculate SHA. '
 'For every consumed ledger span output exactly one English action_direction with its shot_index and seconds, '
 'and entry_kind=action|state|performance_note chosen from full source meaning. There is no skip/nonfilmed kind. '
 'Static environment/appearance/position states and performance/voice notes may share an overlapping time window; '
 'they do not require sequential animations or extra clips. Actual actions keep source-ordered start times. '
 'All consumed spans must appear once in source order; choose an earlier safe punctuation boundary if necessary. '
 'Write the physical action once, in action_direction. camera_direction/staging supplies camera and geometry only, '
 'not a second action plan. Preserve source actor, ownership, contact, release, result and order. '
 'The original Chinese ledger is evidence, never dialogue or display text. Only exact original speech belongs in dialogue. '
 'No self-reported semantic PASS; a source reference is not proof of correct translation.')

class SourceActionLedgerRejected(ValueError):
    request_started=False
    local_input_failure=True
    def __init__(self,code,message):
        self.code=code
        super().__init__(code+': '+message)
        self.diagnostic={'code':'SOURCE_ACTION_'+code,'path':'source_actions','message':str(self)}

def _reject(code,message):raise SourceActionLedgerRejected(code,message)
def _sha(text):return hashlib.sha256(text.encode('utf-8')).hexdigest()
def _json(value):
    try:return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
    except (ValueError,TypeError):_reject('FINITE_JSON','Finite JSON required')
def new_markers():return {KEY:POLICY}
def validate_marker(value):
    if not isinstance(value,dict):_reject('FROZEN_SCOPE','Policy container must be an object')
    if KEY in value and value[KEY]!=POLICY:_reject('FROZEN_SCOPE','Unsupported source action ledger policy')
    return value.get(KEY)==POLICY

def enabled(job=None,context=None):
    if job is None:return validate_marker(context or {})
    if not isinstance(job,dict):_reject('FROZEN_SCOPE','Native job object required')
    p,v=job.get('payload',{}),job.get('versions',{})
    if not isinstance(p,dict) or not isinstance(v,dict):_reject('FROZEN_SCOPE','Frozen payload/versions required')
    present=KEY in p or KEY in v
    if not present:
        if context is not None and KEY in context:_reject('FROZEN_SCOPE','Cannot inject new policy into an old job')
        return False
    if p.get(KEY)!=POLICY or v.get(KEY)!=POLICY:_reject('FROZEN_SCOPE','New policy must match both frozen job sides')
    if context is not None and context.get(KEY)!=POLICY:_reject('FROZEN_SCOPE','Runtime context lost/changed frozen action policy')
    if job.get('job_type') not in ('STORYBOARD_EPISODE','STORYBOARD_QUALITY'):
        _reject('FROZEN_SCOPE','Source action ledger requires a frozen storyboard episode or quality task')
    for part in (p,v)+((context,) if context is not None else ()):
        if type(part.get('storyboard_data_contract')) is not int or part['storyboard_data_contract']!=1:
            _reject('FROZEN_SCOPE','Source action ledger requires its frozen storyboard data contract')
    from storyboard_source_speech import KEY as speech_key,POLICY as speech_policy
    if any(part.get(speech_key)!=speech_policy for part in (p,v)+((context,) if context is not None else ())):
        _reject('FROZEN_SCOPE','New action ledger requires its paired exact source-speech policy')
    return True

def frozen_markers(inputs):return new_markers() if validate_marker(inputs) else {}
def verify_frozen(job,inputs):
    expected=frozen_markers(inputs)
    if enabled(job,inputs)!=bool(expected):_reject('FROZEN_SCOPE','Input and native job scope differ')
    return deepcopy(expected)
def context_for(job,context):
    if not enabled(job):
        if KEY in context:_reject('FROZEN_SCOPE','Old job cannot receive a new action-ledger marker')
        return context
    if KEY in context:validate_marker(context)
    return {**context,**new_markers()}

def _end(context,end):
    interval=context.get('source_interval')
    if interval is not None:
        if not isinstance(interval,dict) or _json(interval.get('start'))!=_json(context.get('source_cursor')):
            _reject('SOURCE_INTERVAL','Frozen source interval start differs from current source cursor')
        if end is None:end=interval.get('end')
        elif _json(end)!=_json(interval.get('end')):
            _reject('SOURCE_INTERVAL','Explicit end differs from frozen source interval')
    if end is None:_reject('SOURCE_INTERVAL','Actual consumed source end required, never inferred from candidate claims')
    return end

def _source(context):
    from storyboard_cursor import blocks_of
    script=context.get('production_script')
    if not isinstance(script,dict):_reject('SOURCE','Locked production script required')
    blocks=blocks_of(script)
    if any(not isinstance(b,dict) or not isinstance(b.get('id'),str) or not isinstance(b.get('text'),str) for b in blocks):
        _reject('SOURCE','Exact typed source blocks required')
    if len({b['id'] for b in blocks})!=len(blocks):_reject('SOURCE','Unique paragraph IDs required')
    return script,blocks

def safe_boundaries(text):
    """Punctuation boundaries outside quoted/bracketed text; no action-word rules.

    These are lexical clause boundaries, not a claim of semantic action completion.
    Whitespace is attached to the preceding clause so no source char is removed.
    """
    if not isinstance(text,str):_reject('SOURCE','Source text must be a string')
    stack=[];cuts=[0];pairs={'（':'）','(':')','[':']','【':'】','{':'}','“':'”','‘':'’','「':'」','『':'』'}
    for i,char in enumerate(text):
        if stack:
            if char==stack[-1]:stack.pop()
            elif char in pairs:stack.append(pairs[char])
        elif char in pairs:stack.append(pairs[char])
        elif char=='"':stack.append('"')
        elif char in '，,。；;！？!?\n':
            # Do not call decimal/grouped digits a safe comma boundary.
            if char==',' and i and i+1<len(text) and text[i-1].isdigit() and text[i+1].isdigit():continue
            j=i+1
            while j<len(text) and text[j].isspace():j+=1
            cuts.append(j)
    cuts.append(len(text))
    return sorted(set(cuts))

def _leading_ranges(block,context=None):
    if block.get('kind') not in ('dialogue','speech'):return []
    from storyboard_source_directions import enabled as structural_enabled,ranges as structural_ranges
    if structural_enabled(context or {}):
        from storyboard_cast_image_planning import marker as cast_marker
        try:return structural_ranges(block,numbered=cast_marker(context or {}))
        except ValueError as error:_reject('DIRECTION_UNRESOLVED',str(error))
    from storyboard_source_speech import _HEADER,_body_start,_PREFIX
    result=[];base=0
    for line in block['text'].splitlines(keepends=True):
        header=_HEADER.match(line);at=header.end() if header else 0;issues=[]
        _,notes=_body_start(line,at,path='source.'+block['id'],issues=issues)
        if issues:_reject('DIRECTION_UNRESOLVED','Existing frozen grammar cannot resolve a leading source direction')
        for note in notes:
            match=_PREFIX.match(line[at:])
            if match is None or (match.group(1) if match.group(1) is not None else match.group(2))!=note:
                _reject('DIRECTION_UNRESOLVED','Original leading direction span changed')
            result.append((base+at,base+at+match.end(),'speech_leading_direction'))
            at+=match.end()
        base+=len(line)
    return result

def coverage(context,end=None,*,job=None):
    if not enabled(job,context):return None
    end=_end(context,end)
    from storyboard_cursor import position,fragments
    script,blocks=_source(context)
    try:
        a,b=position(context['source_cursor'],blocks),position(end,blocks)
        if b<=a:_reject('SOURCE_INTERVAL','Actual source interval must advance')
        fragments_=fragments(context['source_cursor'],end,blocks)
    except (ValueError,TypeError,KeyError,IndexError) as exc:
        if isinstance(exc,SourceActionLedgerRejected):raise
        _reject('SOURCE_INTERVAL',str(exc))
    byid={b['id']:(i,b) for i,b in enumerate(blocks)};spans=[];unclassified=[];voice_projections=[]
    from storyboard_source_type_projection import enabled as source_type_enabled, UNTYPED_KINDS, UNTYPED_SCOPE, pending_span_fields
    model_source_types=source_type_enabled(context,job)
    for piece in fragments_:
        index,block=byid[piece['paragraph_id']]
        if block.get('analysis_only') is True:continue
        kind=block.get('kind');lo,hi=piece['start'],piece['end']
        if kind in ACTION_KINDS:
            cuts=safe_boundaries(block['text'])
            if lo not in cuts or hi not in cuts:
                _reject('UNSAFE_ACTION_BOUNDARY','Action cursor must use a supplied original punctuation boundary, not a word interior')
            ranges=[(l,r,'typed_visual_action') for l,r in zip(cuts,cuts[1:])]
        else:
            view=block
            if kind in (None,'','unknown') and len([line for line in block['text'].splitlines() if line.strip()])==1:
                from asset_source_speaker_policy import explicit_label
                label=explicit_label(block['text'])
                if label is not None:
                    # Copy-only new-policy interpretation. Original block,
                    # text/kind/offset/hash and ordinary-name grammar stay put.
                    view={**block,'kind':'dialogue'};kind='dialogue'
                    voice_projections.append({'paragraph_id':block['id'],'source_label':label['source_label'],
                        'name':label['name'],'mode':label['mode'],'source_sha256':_sha(block['text'])})
            pending_source_type=(kind in UNTYPED_KINDS and model_source_types)
            if pending_source_type:
                cuts=safe_boundaries(block['text'])
                if lo not in cuts or hi not in cuts:
                    _reject('UNSAFE_ACTION_BOUNDARY','Untyped source must use a supplied original punctuation boundary, not a word interior')
                ranges=[(left,right,UNTYPED_SCOPE) for left,right in zip(cuts,cuts[1:])]
            else:ranges=_leading_ranges(view,context)
            if kind not in ('dialogue','speech','scene','episode','blank','title','context','synopsis','characterinfo'):
                if not pending_source_type:unclassified.append(deepcopy(piece))
        for left,right,scope in ranges:
            if right<=lo or left>=hi:continue
            if left<lo or right>hi:_reject('UNSAFE_ACTION_BOUNDARY','A leading source direction cannot be split inside its original span')
            text=block['text'][left:right]
            if not text.strip():continue
            item={'paragraph_id':block['id'],'source_start':left,'source_end':right,
                'source_text':text,'source_sha256':_sha(text),'paragraph_index':index,'scope':scope}
            if scope==UNTYPED_SCOPE:item.update(pending_span_fields(block))
            if type(block.get('start')) is int:
                item.update(absolute_start=block['start']+left,absolute_end=block['start']+right)
            spans.append(item)
    if unclassified:_reject('SOURCE_KIND_UNRESOLVED','Untyped original source remains; do not silently certify it as metadata')
    return {'policy':POLICY,'source_hash':_sha(_json(script)),'episode_id':context.get('episode_id'),
      'source_interval':{'start':deepcopy(context['source_cursor']),'end':deepcopy(end)},'spans':spans,
      'explicit_voice_projections':voice_projections}

ledger=coverage

def request_shape(context,end=None,*,job=None):
    facts=coverage(context,end,job=job)
    if facts is None:return None
    from storyboard_source_type_projection import RULE as source_type_rule, UNTYPED_SCOPE
    pending_types=any(s['scope']==UNTYPED_SCOPE for s in facts['spans'])
    return {'policy':POLICY,'rule':RULE+('\n'+source_type_rule if pending_types else ''),'original_action_ledger':[{
      k:s[k] for k in ('paragraph_id','source_start','source_end','source_text','scope','source_kind','source_type_status') if k in s} for s in facts['spans']],
      'response_shape':{'duration':10.0,'shots':[{'start':0.0,'end':10.0,'camera_direction':'<English camera>',
       'staging':'<English composition only>','dialogue':[]}],
       'source_actions':[{'paragraph_id':'<copy>','source_start':0,'source_end':1,'shot_index':0,
          'start':0.0,'end':1.0,'entry_kind':'action','action_direction':'<English direction exactly once>'}],
       'video_prompt_fields':{k:'<actual metadata>' for k in META_FIELDS}},
      'source_preservation':'Original script remains separately supplied in full; this ledger does not replace or delete source.'}

def _number(x):
    if isinstance(x,bool) or not isinstance(x,(float,int)) or not math.isfinite(x):_reject('TIMELINE','Finite numeric non-boolean times required')
    return x

def _text(value,path):
    if not isinstance(value,str) or not value.strip():_reject('TEXT',path+' must be nonempty English direction text')
    if re.search(r'<\s*/?\s*d(?:\s|>)',value,re.I):_reject('SPEECH_CHANNEL','Only structured source speech may create dialogue tags')
    if not re.search('[A-Za-z]',value):_reject('DIRECTION_LANGUAGE',path+' must contain English directions, not source-only Chinese')
    return value

def _source_order(candidate,context,end,spans,entries):
    from storyboard_source_speech import source_interval
    utterances=source_interval(context,end)['utterances'];byid={b['id']:i for i,b in enumerate(_source(context)[1])}
    events=[((s['paragraph_index'],s['source_start']),e['start'],e['shot_index'])
        for s,e in zip(spans,entries) if e['entry_kind']=='action']
    at=offset=0
    for si,shot in enumerate(candidate['shots']):
        for line in shot['dialogue']:
            remaining=line['text'].strip()
            while remaining:
                source=utterances[at];take=min(len(remaining),len(source['text'][offset:]))
                events.append(((byid[source['paragraph_id']],source['start']+offset),line['start'],si))
                remaining=remaining[take:];offset+=take
                if offset==len(source['text']):at+=1;offset=0
            if at<len(utterances):
                tail=utterances[at]['text'][offset:];offset+=len(tail)-len(tail.lstrip())
                if offset==len(utterances[at]['text']):at+=1;offset=0
    ordered=sorted(events,key=lambda x:x[0]);starts=[x[1] for x in ordered];shotids=[x[2] for x in ordered]
    if starts!=sorted(starts) or shotids!=sorted(shotids):_reject('SOURCE_ORDER','Action/speech declared starts must preserve original source order')

def project(candidate,context,end=None,*,job=None):
    facts=coverage(context,end,job=job)
    if facts is None:return deepcopy(candidate)
    end=_end(context,end)
    if not isinstance(candidate,dict):_reject('CANDIDATE','Structured candidate required')
    # A new task may consume only dialogue. Keep its established legacy
    # container/tag path untouched; those existing validators still run next.
    # UNKNOWN source was already rejected by coverage, never treated as empty.
    if not facts['spans'] and 'source_actions' not in candidate:
        return deepcopy(candidate)
    if any(k in candidate for k in DERIVED):
        if not all(k in candidate for k in DERIVED) or not isinstance(candidate.get('shots'),list):
            _reject('DERIVED_REPLAY','Legacy or partial derived authority cannot bypass regeneration')
        raw=deepcopy(candidate)
        for k in DERIVED:raw.pop(k)
        for shot in raw['shots']:
            if not isinstance(shot,dict) or not all(k in shot for k in ('description','video_direction')):
                _reject('DERIVED_REPLAY','Complete generated shot projection required')
            shot.pop('description');shot.pop('video_direction')
        rebuilt=project(raw,context,end,job=job)
        if _json(candidate)!=_json(rebuilt):_reject('DERIVED_REPLAY','Source/English rendering changed; caller reconstruction differs')
        return rebuilt
    shots=candidate.get('shots');actions=candidate.get('source_actions')
    if not isinstance(shots,list) or not shots or not isinstance(actions,list):_reject('SHAPE','New shots and source_actions arrays required')
    duration=_number(candidate.get('duration'))
    if not 0<duration<=10:_reject('TIMELINE','Positive segment duration <=10 seconds required')
    prior=0.0
    for shot in shots:
        if not isinstance(shot,dict):_reject('SHAPE','Shot object required')
        if any(k in shot for k in ('description','video_direction','source_action_refs','source_action_authority')):
            _reject('DUAL_ACTION_OUTPUT','Legacy full action prose cannot coexist with single-output action ledger')
        start,stop=_number(shot.get('start')),_number(shot.get('end'))
        if abs(start-prior)>1e-6 or stop<=start or stop>duration+1e-6:_reject('TIMELINE','Positive contiguous shots required')
        prior=stop;_text(shot.get('camera_direction'),'camera_direction');_text(shot.get('staging'),'staging')
        if not isinstance(shot.get('dialogue'),list):_reject('SPEECH_CHANNEL','Structured dialogue required')
        prior_line=start
        for line in shot['dialogue']:
            if not isinstance(line,dict) or not isinstance(line.get('text'),str):_reject('SPEECH_CHANNEL','Structured source utterance required')
            lo,hi=_number(line.get('start')),_number(line.get('end'))
            if lo<start or hi>stop or hi<=lo or lo<prior_line:_reject('TIMELINE','Ordered source speech must be inside shot')
            prior_line=hi
    if abs(prior-duration)>1e-6:_reject('TIMELINE','Final shot must end at segment duration')
    spans=facts['spans']
    if len(actions)!=len(spans):_reject('ACTION_COVERAGE','Every consumed ledger span needs exactly one English action entry')
    previous_start=-1;previous_physical_end=-1;previous_physical_paragraph=None;previous_shot=-1
    for span,entry in zip(spans,actions):
        if not isinstance(entry,dict) or set(entry)!=ENTRY_FIELDS:_reject('ACTION_REFS','Exact new action-entry fields required; caller computes SHA')
        if any(type(entry.get(k)) is not int for k in ('source_start','source_end','shot_index')):_reject('ACTION_REFS','Source offsets and shot_index must be integers, not booleans')
        if any(entry[k]!=span[k] for k in ('paragraph_id','source_start','source_end')):_reject('ACTION_COVERAGE','Source ledger spans must be covered exactly once in order; unsafe subspans rejected')
        if not isinstance(entry['entry_kind'],str) or entry['entry_kind'] not in ENTRY_KINDS:_reject('ENTRY_KIND','Entry kind must be action, state or performance_note; no source skipping')
        si=entry['shot_index']
        if not 0<=si<len(shots):_reject('ACTION_REFS','Actual shot_index required')
        lo,hi=_number(entry['start']),_number(entry['end'])
        if lo<shots[si]['start'] or hi>shots[si]['end'] or hi<=lo:_reject('TIMELINE','Positive action time inside assigned shot required')
        if entry['entry_kind']=='action':
            if si<previous_shot or lo<previous_start:_reject('SOURCE_ORDER','Action entries must preserve source and shot order')
            if span['scope'] in ('typed_visual_action','untyped_original_source'):
                if previous_physical_paragraph is not None and span['paragraph_id']!=previous_physical_paragraph and lo<previous_physical_end:
                    _reject('SOURCE_ORDER','Independent source action paragraphs cannot overlap their declared physical sequence')
                previous_physical_end=max(previous_physical_end,hi) if span['paragraph_id']==previous_physical_paragraph else hi
                previous_physical_paragraph=span['paragraph_id']
            previous_shot,previous_start=si,lo
        _text(entry['action_direction'],'action_direction')
    from storyboard_source_speech import issues,KEY as speech_key,POLICY as speech_policy
    errors=issues(candidate,{**context,speech_key:speech_policy},end)
    if errors:_reject('SOURCE_SPEECH',json.dumps(errors,ensure_ascii=False))
    _source_order(candidate,context,end,spans,actions)
    fields=candidate.get('video_prompt_fields')
    if not isinstance(fields,dict) or set(fields)!=set(META_FIELDS) or any(not isinstance(fields[k],str) or not fields[k].strip() for k in META_FIELDS):
        _reject('PROMPT_SHAPE','Exactly five nonempty metadata fields required')
    if fields['non_diegetic_music']!='N/A':_reject('PROMPT_SHAPE','No non-diegetic music')
    for text in list(fields.values())+[s[k] for s in shots for k in ('camera_direction','staging')]+[e['action_direction'] for e in actions]:
        if re.search(r'<\s*/?\s*d(?:\s|>)',text,re.I):_reject('SPEECH_CHANNEL','No dialogue tag injection outside structured source speech')
        for span in spans:
            needle=span['source_text'].strip().lstrip('△▲').strip()
            if len(needle)>=4 and needle in text:_reject('SOURCE_TEXT_IN_PROMPT','Original Chinese source belongs only to audit, not English prompt fields')
    for shot in shots:
        for text in (shot['camera_direction'],shot['staging']):
            if any(e['action_direction'] in text for e in actions):_reject('DUPLICATE_ACTION_OUTPUT','English action was copied into camera/staging')
    for text in fields.values():
        if any(e['action_direction'] in text for e in actions):_reject('DUPLICATE_ACTION_OUTPUT','English action was copied into prompt metadata')
    out=deepcopy(candidate);assigned=[]
    for si,shot in enumerate(out['shots']):
        local=[e for e in actions if e['shot_index']==si]
        text='Camera: '+html.escape(shot['camera_direction'],quote=False)+'\nComposition/staging: '+html.escape(shot['staging'],quote=False)
        if local:text+='\nSource-bound visual directions (silent; never display; states/notes may overlap):\n'+'\n'.join(str(e['start'])+'–'+str(e['end'])+' seconds ['+e['entry_kind']+']: '+html.escape(e['action_direction'],quote=False) for e in local)
        shot['video_direction']=text
        # Chinese source is a local UI/audit projection, never API duplicate
        # output and never part of the final English direction compiler.
        ui_source=''.join(s['source_text'] for s,e in zip(spans,actions) if e['shot_index']==si)
        shot['description']=ui_source.strip() if ui_source.strip() else '镜头构图：'+shot['camera_direction']
    for span,e in zip(spans,actions):assigned.append({**deepcopy(span),'shot_index':e['shot_index'],'entry_kind':e['entry_kind'],'start_seconds':e['start'],'end_seconds':e['end'],'english_action_sha256':_sha(e['action_direction'])})
    from storyboard_single_output import directions,SCREEN_POLICY
    from v2_h3_prompt_envelope import format_envelope
    detailed=directions(out)+'\n\n'+SCREEN_POLICY
    out['canonical_video_prompt']=format_envelope({**fields,'detailed_description':detailed})
    out['source_action_ledger_receipt']={**facts,'assignments':assigned,'comparison':'SOURCE_ALLOCATION_AND_DECLARED_TIMING_NOT_CROSS_LANGUAGE_SEMANTIC_PASS'}
    return out

def require_coverage(candidate,context,end=None,*,job=None):
    return project(candidate,context,end,job=job)

def issues(candidate,context,end=None,*,job=None):
    try:project(candidate,context,end,job=job)
    except SourceActionLedgerRejected as exc:return [deepcopy(exc.diagnostic)]
    return []

def acceptance_evidence(candidate,context,end=None,*,job=None):
    if not enabled(job,context):return None
    rebuilt=project(candidate,context,end,job=job)
    facts=coverage(context,end,job=job)
    if not facts['spans'] and 'source_actions' not in rebuilt:
        # Caller derives the empty ledger, ignoring any supplied receipt claim.
        source_ledger={**facts,'assignments':[],
          'comparison':'SOURCE_ALLOCATION_AND_DECLARED_TIMING_NOT_CROSS_LANGUAGE_SEMANTIC_PASS'}
    else:source_ledger=deepcopy(rebuilt['source_action_ledger_receipt'])
    canonical=rebuilt.get('canonical_video_prompt')
    final_text=isinstance(canonical,str) and bool(canonical.strip())
    return {'policy':POLICY,'source_ledger':source_ledger,
        'source_actions_sha256':_sha(_json(rebuilt.get('source_actions',[]))),
        'canonical_prompt_sha256':_sha(canonical) if final_text else None,
        'canonical_prompt_hash_state':'FINAL_TEXT' if final_text else 'DEFERRED_UNTIL_FINAL_BIND',
        'candidate_projection_sha256':_sha(_json(rebuilt))}

def verify_acceptance_evidence(evidence,candidate,context,end=None,*,job=None):
    expected=acceptance_evidence(candidate,context,end,job=job)
    if _json(evidence)!=_json(expected):_reject('ACCEPTANCE_EVIDENCE','Recomputed source/English allocation evidence differs')
    return deepcopy(expected)
