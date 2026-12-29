"""Recomputable location options for an unaccepted physical transition interval.

No source/project/birth mutation and no image substitution. The model chooses
between exact locked source/prior/destination IDs; the validator limits scope.
"""
import json
from v2_text_repair_protocol import canonical_hash as sha

POLICY='SOURCE_INTERVAL_LOCATION_TRANSITION_V1'

def _refs(asset):
 value=asset.get('evidence')
 if not value:
  definition=asset.get('definition')
  if isinstance(definition,str):
   try:definition=json.loads(definition)
   except (TypeError,ValueError):definition=None
  value=definition.get('evidence') if isinstance(definition,dict) else None
 if isinstance(value,str):
  try:value=json.loads(value)
  except ValueError:return []
 return [r for r in value if isinstance(r,str)] if isinstance(value,list) else []

def derive(context,end):
 from storyboard_scene_continuity_v2 import marker,KEY,POLICY as V3,_source_motion
 from storyboard_cursor import blocks_of,position
 if not marker(context) or context.get(KEY)!=V3 or end is None:return []
 script=context.get('production_script')
 if not isinstance(script,dict):return []
 blocks=blocks_of(script);start=position(context.get('source_cursor'),blocks);stop=position(end,blocks)
 if stop<=start:return []
 projected={b.get('id'):b for b in context.get('_scene_anchor_blocks',[]) if isinstance(b,dict)}
 mappings=context.get('scene_location_bindings',{})
 assets={a.get('asset_id'):a for a in context.get('global_asset_registry',[]) if isinstance(a,dict)
  and a.get('asset_type')=='LOCATION' and a.get('definition_status')=='LOCKED'}
 index={b['id']:i for i,b in enumerate(blocks)}
 result=[]
 for at,block in enumerate(blocks):
  if at==0 or block.get('analysis_only') is True:continue
  source=projected.get(block['id'],{});before=projected.get(blocks[at-1]['id'],{})
  key=source.get('_scene_location_instance_key');old_key=before.get('_scene_location_instance_key')
  if not key or key==old_key or block.get('kind') not in ('action','narration','unknown','state',None,''):continue
  moved,exited=_source_motion(block.get('text',''))
  if not moved and not exited:continue
  origin=mappings.get(old_key,[]);target=mappings.get(key,[])
  if len(origin)!=1 or origin[0] not in assets or len(target)>1:continue
  origin=origin[0];destination=target[0] if target else None
  if destination is not None and (destination not in assets or destination==origin):continue
  next_boundary=next((i for i in range(at+1,len(blocks)) if projected.get(blocks[i]['id'],{}).get('_scene_location_instance_key')!=key),len(blocks))
  evidence=_refs(assets[destination]) if destination else []
  candidates=[index[ref.split(':',1)[1]] for ref in evidence if ref.startswith(context['episode_id']+':') and ref.split(':',1)[1] in index]
  evidence_at=min((i for i in candidates if at<=i<next_boundary),default=None)
  # No old location allowance after the first destination evidence is already
  # consumed at the start of this new unit. Completed earlier segments are not
  # retagged, and unrelated/future scenes never become options.
  until=evidence_at if evidence_at is not None else next_boundary
  if start[0]>=until or stop<=(at,0) or start>=(next_boundary,0):continue
  consumed=bool(evidence_at is not None and stop>(evidence_at,0))
  value={'policy':POLICY,'scene_instance_key':key,'boundary_paragraph_id':block['id'],
   'origin_location_asset_id':origin,'destination_location_asset_id':destination,
   'destination_evidence_paragraph_id':blocks[evidence_at]['id'] if evidence_at is not None else None,
   'destination_evidence_source_index':evidence_at,'consumed_destination':consumed,
   'source_interval':{'start':context['source_cursor'],'end':end},
   'source_sha256':sha(script),'native_mapping_sha256':sha(mappings),
   'frozen_scene_policy':context[KEY],
   'native_image_pins_sha256':sha(context.get('scene_location_approved_images',{})),
   'allowed_existing_location_asset_ids':[origin]+([destination] if destination else []),
   'no_semantic_verdict_or_image_substitution':True}
  value['proof_sha256']=sha(value);result.append(value)
 return result

def _arrival_voice_shots(transition,segment,context,by_id):
 """Locate already source-validated speech, without inferring new grammar."""
 from storyboard_source_speech import source_interval
 try:facts=source_interval(context,transition['source_interval']['end'])
 except (ValueError,KeyError,TypeError,IndexError):return None
 if facts['issues']:return None
 utterances=facts['utterances'];at=offset=0;arrival=[]
 shots=segment.get('shots')
 if not isinstance(shots,list):return None
 for si,shot in enumerate(shots):
  if not isinstance(shot,dict) or not isinstance(shot.get('dialogue'),list):return None
  for line in shot['dialogue']:
   if not isinstance(line,dict) or not isinstance(line.get('text'),str):return None
   remaining=line['text'].strip()
   while remaining:
    if at>=len(utterances):return None
    source=utterances[at];tail=source['text'][offset:];take=min(len(remaining),len(tail))
    if not take or remaining[:take]!=tail[:take]:return None
    if by_id.get(source['paragraph_id'],-1)>=transition['destination_evidence_source_index']:arrival.append(si)
    remaining=remaining[take:];offset+=take
    if offset==len(source['text']):at+=1;offset=0
   if at<len(utterances):
    tail=utterances[at]['text'][offset:];offset+=len(tail)-len(tail.lstrip())
    if offset==len(utterances[at]['text']):at+=1;offset=0
 return arrival


def allowed_for_shot(transition,segment,shot_index,context):
 """A consumed destination cannot unconditionally keep the departing LOC."""
 if not transition['consumed_destination']:return transition['allowed_existing_location_asset_ids']
 from storyboard_cursor import blocks_of
 by_id={b['id']:i for i,b in enumerate(blocks_of(context['production_script']))}
 destination_at=transition['destination_evidence_source_index']
 destination_shots=[row.get('shot_index') for row in segment.get('source_actions',[]) if isinstance(row,dict)
  and row.get('paragraph_id') in by_id and by_id[row['paragraph_id']]>=destination_at
  and type(row.get('shot_index')) is int]
 # Native action-ledger validation independently proves all these spans and
 # ordered shot assignments. Missing/invalid evidence earns no old-LOC waiver.
 voice_shots=_arrival_voice_shots(transition,segment,context,by_id)
 if voice_shots is None:first=0
 else:
  destination_shots+=voice_shots
  first=min(destination_shots) if destination_shots else 0
 return ([transition['destination_location_asset_id']] if shot_index>=first
         else transition['allowed_existing_location_asset_ids'])

def permits(transition,segment,shot_index,context):
 shot=segment['shots'][shot_index]
 visible=shot.get('visible_asset_ids')
 if not isinstance(visible,list):return False
 ids=[a for a in visible if isinstance(a,str) and a.startswith('LOC_')]
 allowed=allowed_for_shot(transition,segment,shot_index,context)
 if not ids:
  person=shot.get('shot_scale')=='close_up' and shot.get('scene_image_required') is not True and any(isinstance(a,str) and a.startswith(('LOOK_','CHR_')) for a in visible)
  return person or transition['destination_location_asset_id'] is None
 return len(ids)==1 and ids[0] in allowed

def request(system,payload,context,end):
 transitions=derive(context,end)
 if not transitions:return system,payload
 rule=('\nNATIVE SOURCE-INTERVAL LOCATION TRANSITION: native_scene_transitions supplies only existing source-grounded '
  'origin and destination options, not a local story verdict. A physical departure opens a new scene key but does not '
  'prove arrival at a later place before its source paragraph is consumed. Choose each shot location from its actual '
  'source action and dialogue; the departing room can remain visible while leaving. A destination paragraph outside '
  'source_interval is future context, never permission to depict that event early. Once destination evidence is consumed, '
  'shots assigned to it or later must use the destination, not silently carry the origin. Retain the supplied new scene key. '
  'A pure person close_up may omit the image, keeping logical setting continuity; other real unbound/unknown places need '
  'source-grounded scene_base_description, never an invented LOC. Do not swap images blindly or omit source to satisfy a binding.\n')
 return system+rule,{**payload,'native_scene_transitions':transitions}

