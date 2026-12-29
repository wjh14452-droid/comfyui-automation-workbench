"""Full original-unit coverage for new native cast visual/voice-only decisions."""
from copy import deepcopy
import hashlib
import json

KEY='asset_cast_visual_scope_policy'
HASH_KEY='asset_cast_visual_scope_policy_sha256'
POLICY='FULL_SOURCE_ATTRIBUTABLE_VISUAL_SCOPE_V1'
PROOF='visual_scope_proof'
STATUSES=('ON_SCREEN','VOICE_ONLY','ON_SCREEN_REQUIRED')
TABLE='asset_cast_policy_births'
JOB_TYPES=('GLOBAL_ASSET_ANALYSIS','ASSET_DEFINITION_PLAN','ASSET_DEFINITION_UNIT','CONTENT_CHANGE_IMPACT')
RULE='''FULL-SOURCE CAST VISIBILITY v1, in this SAME original-unit scan:
Return cast_presence_units in exactly the supplied unit_id order, one per unit:
[{"unit_id":"exact supplied ID","entities":[{"person_label":"exact original
attributable identity label","presence":"ON_SCREEN|OFF_SCREEN|UNRESOLVED|CONTEXT_ONLY",
"entity_kind":"HUMAN|ANIMAL|NONHUMAN|NON_CHARACTER|UNRESOLVED","evidence_text":"exact nonempty
substring of this original unit"}]}]. Include silent visible characters and
source-resolved pronouns as well as actual speakers. Use [] only when this unit
contains no attributable character. Do not mistake a name mentioned in speech
for an on-screen person. Mere OS/VO in one shot never proves the person is absent
from the WHOLE drama: preserve every later/earlier visual appearance. Original
action showing an animal/nonhuman character retains its actual form. Abstract
narration, unowned voices, device noises or normal animal cries do not create a
person/face: record their explicit source labels as NON_CHARACTER instead of
inventing an attributable body. An inseparable background collective may likewise
be NON_CHARACTER; distinct attributable people may not. Source analysis-only
units use CONTEXT_ONLY, never filmed presence.
An uncertain action/attribution stays UNRESOLVED, not invented OFF_SCREEN. The
caller aggregates ALL scanned units and verified aliases once for whole-drama
scope; every original unit is still supplied, even units without clothing/events.
This is additional data in the existing bounded scan, not a separate model call.
'''
FINGERPRINT=hashlib.sha256((POLICY+'\n'+RULE).encode()).hexdigest()
QUOTE_POLICY='FULL_SOURCE_ATTRIBUTABLE_VISUAL_SCOPE_V2'
RULE_V2=RULE+'''For this new frozen V2 only, evidence remains original-unit text.
Copy quotation marks exactly. The caller may derive an exact whole-unit evidence
value only for a unique same-unit paired-quote-only representation difference;
letters, names, negation, other punctuation and source order cannot be changed.
Return the original five entity fields only; never return caller proof metadata.
'''
from cast_evidence_quote_projection import FINGERPRINT as QUOTE_FINGERPRINT
QUOTE_POLICY_FINGERPRINT=hashlib.sha256((QUOTE_POLICY+'\n'+RULE_V2+'\n'+QUOTE_FINGERPRINT).encode()).hexdigest()
CURRENT_POLICY='FULL_SOURCE_ATTRIBUTABLE_VISUAL_SCOPE_V3'
RULE_V3=RULE_V2.replace('FULL-SOURCE CAST VISIBILITY v1','FULL-SOURCE CAST VISIBILITY v3').replace('For this new frozen V2 only','For this frozen V3').replace(
 'ON_SCREEN|OFF_SCREEN|UNRESOLVED|CONTEXT_ONLY','ON_SCREEN|OFF_SCREEN|UNRESOLVED|CONTEXT_ONLY|MENTION_ONLY')+'''
V3 PRESENCE DEFINITIONS: MENTION_ONLY means this attributable identity is only
mentioned in this exact unit: the unit neither shows this entity nor contains
their actual speech. Retain its exact label/evidence in the scan; a mere mention
is not a visual appearance, off-screen speaker, ambiguity or analysis material.
CONTEXT_ONLY remains exclusively for analysis_only units. A filmed dialogue may
contain ON_SCREEN/OFF_SCREEN/UNRESOLVED for its actual speaker and MENTION_ONLY
for a different identity merely discussed. Never label the actual source_speaker
MENTION_ONLY to evade speaker coverage. NON_CHARACTER retains its original narrow
use for genuinely unattributed voices, device noises and normal animal cries;
never use it to exclude an attributable speaking person. Distinct silent visible
people still require ON_SCREEN, even without a speech prefix. An actual speaker's
uncertain visibility remains UNRESOLVED. Do not infer absence from being mentioned:
if the action shows that person, keep ON_SCREEN. All earlier/later units still count.
Whole-drama character plans must retain all actual speakers and visual actors.
A person who occurs ONLY as MENTION_ONLY/CONTEXT_ONLY stays in the source scan,
and must not receive a fabricated CHARACTER/LOOK asset plan. Literal name matches
inside another person's dialogue are retrieval hints, never proof of appearance.
'''
CURRENT_FINGERPRINT=hashlib.sha256((CURRENT_POLICY+'\n'+RULE_V3+'\n'+QUOTE_FINGERPRINT).encode()).hexdigest()
AGGREGATE_POLICY='NO_DIALOGUE_LITERAL_VISIBILITY_INFERENCE_V1'
AGGREGATE_RULE='Literal identity labels inside another speaker dialogue are retrieval hints only; retain every accepted scan decision, actual speaker, visible occurrence, alias collision and unresolved visual evidence.'
AGGREGATE_FINGERPRINT=hashlib.sha256((AGGREGATE_POLICY+'\n'+AGGREGATE_RULE).encode()).hexdigest()
SUPPORTED={POLICY:FINGERPRINT,QUOTE_POLICY:QUOTE_POLICY_FINGERPRINT,CURRENT_POLICY:CURRENT_FINGERPRINT}
def policy_for(job):
 p,v=job.get('payload',{}),job.get('versions',{})
 value=p.get(KEY)
 if value not in SUPPORTED or v.get(KEY)!=value or p.get(HASH_KEY)!=SUPPORTED[value] or v.get(HASH_KEY)!=SUPPORTED[value]:
  raise ValueError('Visual cast scope differs from paired frozen policy/hash')
 return value
def scan_rule(job):return {POLICY:RULE,QUOTE_POLICY:RULE_V2,CURRENT_POLICY:RULE_V3}[policy_for(job)]
class CastScanOutputInvalid(ValueError):
 code='CAST_VISUAL_SCAN_INVALID'
 error_category='OUTPUT_INVALID'
 def __init__(self,message,*,unit_id=None,entity_index=None,field='cast_presence_units',issue_code='CAST_SCAN_FIELDS_INVALID'):
  super().__init__(message)
  self.issues=[{'unit_id':unit_id,'entity_index':entity_index,'field':field,'code':issue_code}]

def _model_error(policy,message,**coordinates):
 # V1/V2 retain their original plain ValueError/PERMANENT taxonomy. Only the
 # explicit V3 response vocabulary owns the new located, repairable failures.
 if policy==CURRENT_POLICY:return CastScanOutputInvalid(message,**coordinates)
 return ValueError(message)

class CastEvidenceInvalid(ValueError):
 code='CAST_VISUAL_EVIDENCE_INVALID'
 error_category='OUTPUT_INVALID'
 def __init__(self,unit_id,entity_index,code):
  super().__init__('Cast visual evidence cannot be proven within its bound original unit')
  self.issues=[{'unit_id':unit_id,'entity_index':entity_index,'field':'evidence_text','code':code}]

def record_quote_projection(jobs,db,job,stage,decisions):
 """Diagnostic only after native accepted scan; raw stage/output stay exact."""
 policy=policy_for(job)
 if policy not in (QUOTE_POLICY,CURRENT_POLICY):return
 proofs=[{'unit_id':row['unit_id'],'proof_sha256':e['_cast_quote_projection']['proof_sha256']}
  for row in decisions for e in row['entities'] if '_cast_quote_projection' in e]
 if not proofs:return
 if stage['job_id']!=job['job_id'] or stage['status']!='PASSED':raise ValueError('Quote projection requires its accepted native source stage')
 event='CAST_EVIDENCE_QUOTE_PROJECTION_V2' if policy==QUOTE_POLICY else 'CAST_EVIDENCE_QUOTE_PROJECTION_V3'
 detail={'policy':policy,'policy_sha256':SUPPORTED[policy],
  'stage_id':stage['stage_id'],'raw_result_sha256':digest(json.loads(stage['result'])),
  'projection_count':len(proofs),'proofs':proofs,'provider_calls':0,
  'raw_rewritten':False,'budget_reset':False,'semantic_verdict':'NOT_GRANTED'}
 prior=db.execute("SELECT detail FROM job_events WHERE job_id=? AND event=? AND json_extract(detail,'$.stage_id')=?",
  (job['job_id'],event,stage['stage_id'])).fetchall()
 if prior:
  if len(prior)!=1 or json.loads(prior[0]['detail'])!=detail:raise ValueError('Native quote projection diagnostic binding changed')
  return
 jobs._event(db,job,event,detail=detail)

def digest(v):return hashlib.sha256(json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def validate_binding(job,quantity):
 p,v=job.get('payload',{}),job.get('versions',{})
 claimed=any(k in x for x in (p,v) for k in (KEY,HASH_KEY))
 sealed=isinstance(quantity,dict) and any(k in quantity for k in (KEY,HASH_KEY))
 if not claimed and not sealed:return False
 if (not sealed or quantity.get(KEY) not in SUPPORTED or quantity.get(HASH_KEY)!=SUPPORTED[quantity[KEY]]
     or p.get(KEY)!=quantity[KEY] or v.get(KEY)!=quantity[KEY] or p.get(HASH_KEY)!=SUPPORTED[quantity[KEY]] or v.get(HASH_KEY)!=SUPPORTED[quantity[KEY]]):
  raise ValueError('Visual cast scope differs from paired markers or sealed native quantity birth')
 return True
def enabled(job):
 if job is None:return False
 # A completely legacy quantity fixture must not activate a new policy or
 # validate unrelated future contracts. Native birth still detects deletion.
 p,v=job.get('payload',{}),job.get('versions',{})
 raw=p.get('asset_quantity_snapshot')
 if not any(k in part for part in (p,v) for k in (KEY,HASH_KEY)) and not (isinstance(raw,dict) and any(k in raw for k in (KEY,HASH_KEY))):return False
 from asset_quantity_policy import frozen
 return validate_binding(job,frozen(job))
def freeze_new(payload,versions,quantity):
 if quantity.get(KEY) not in SUPPORTED or quantity.get(HASH_KEY)!=SUPPORTED[quantity[KEY]]:raise ValueError('Visual scope requires its native sealed quantity input')
 value={KEY:quantity[KEY],HASH_KEY:quantity[HASH_KEY]};payload.update(value);versions.update(value)
def current_version(job,versions):
 if enabled(job):
  policy=policy_for(job);versions.update({KEY:policy,HASH_KEY:SUPPORTED[policy]})

def _binding(job):
 from asset_quantity_policy import SNAPSHOT_KEY,HASH_KEY as QHASH
 from asset_rule_stage_scope import SNAPSHOT_KEY as RKEY,HASH_KEY as RHASH
 from asset_support_cast_policy import KEY as SKEY,HASH_KEY as SHASH
 p,v=job.get('payload',{}),job.get('versions',{})
 fields=(KEY,HASH_KEY,SKEY,SHASH,QHASH,RHASH)
 from group_vehicle_asset_policy import KEY as GKEY,HASH_KEY as GHASH,enabled as group_enabled
 if any(k in part for k in (GKEY,GHASH) for part in (p,v)):
  group_enabled(job)
  fields=fields+(GKEY,GHASH)
 return {'project_id':job['project_id'],'job_type':job['job_type'],
  'production_version':p.get('production_version'),
  'payload':{k:p.get(k) for k in fields},'versions':{k:v.get(k) for k in fields},
  'quantity_snapshot_sha256':digest(p.get(SNAPSHOT_KEY)),
  'rule_snapshot_sha256':digest(p.get(RKEY))}

def ensure_schema(db):
 """Pure DDL, usable during explicit application schema bootstrap."""
 db.execute('CREATE TABLE IF NOT EXISTS '+TABLE+'(job_id TEXT PRIMARY KEY REFERENCES jobs(job_id) ON DELETE CASCADE,project_id TEXT NOT NULL,binding TEXT NOT NULL,binding_sha256 TEXT NOT NULL)')
 db.execute("CREATE TRIGGER IF NOT EXISTS asset_cast_birth_no_update BEFORE UPDATE ON "+TABLE+" BEGIN SELECT RAISE(ABORT,'ASSET_CAST_POLICY_BIRTH_IMMUTABLE'); END")
 # Native project/job deletion may cascade after its owning jobs row is gone.
 # Deleting only a receipt while retaining the task is never a downgrade.
 db.execute("CREATE TRIGGER IF NOT EXISTS asset_cast_birth_no_delete BEFORE DELETE ON "+TABLE+" WHEN EXISTS(SELECT 1 FROM jobs WHERE job_id=OLD.job_id) BEGIN SELECT RAISE(ABORT,'ASSET_CAST_POLICY_BIRTH_IMMUTABLE'); END")

def record_birth(db,job):
 """Called only by native INSERT in its transaction; never enroll old rows."""
 from group_vehicle_asset_policy import enabled as group_enabled
 group_marked=group_enabled(job)
 if job.get('job_type') not in JOB_TYPES:
  if group_marked:raise ValueError('Fixed-group policy requires a native asset cast owner')
  return
 marked=enabled(job)
 if group_marked and not marked:raise ValueError('Fixed-group policy requires the paired native cast policy')
 if not marked:return
 if not db.in_transaction:raise ValueError('Cast policy birth requires the original enqueue transaction')
 ensure_schema(db)
 binding=_binding(job);encoded=json.dumps(binding,ensure_ascii=False,sort_keys=True,separators=(',',':'))
 db.execute('INSERT INTO '+TABLE+' VALUES(?,?,?,?)',(job['job_id'],job['project_id'],encoded,digest(binding)))

def validate_native_job(db,job):
 """Readonly: the native birth detects removal of ALL mutable policy fields."""
 from group_vehicle_asset_policy import enabled as group_enabled
 group_marked=group_enabled(job)
 if job.get('job_type') not in JOB_TYPES:
  if group_marked:raise ValueError('Fixed-group policy requires a native asset cast owner')
  return False
 exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(TABLE,)).fetchone()
 row=db.execute('SELECT * FROM '+TABLE+' WHERE job_id=?',(job['job_id'],)).fetchone() if exists else None
 marked=enabled(job)
 if group_marked and (not marked or row is None):raise ValueError('Fixed-group policy has no paired immutable native cast birth')
 if row is None:
  if marked:raise ValueError('Cast policy has no immutable native enqueue receipt')
  return False
 value=json.loads(row['binding'])
 if not marked or row['project_id']!=job['project_id'] or row['binding_sha256']!=digest(value) or value!=_binding(job):
  raise ValueError('Cast policy differs from immutable native enqueue receipt')
 return True

def source_units(episodes):
 """Exact new-policy scan input, shared by the writer and readonly verifier."""
 from script_adapter import production_block_text
 from source_numbered_speaker_compat import parse_label
 units=[]
 for episode in episodes:
  draft=episode.get('draft',{});explicit=set(draft.get('analysis_material_paragraph_ids',[]))
  for block in draft.get('blocks',[]):
   text=str(production_block_text(block) or '')
   if not text.strip():continue
   paragraph_id=f"{episode['episode_id']}:{block['id']}"
   speaker=str(block.get('speaker') or '');parsed=parse_label(speaker) if speaker else None
   for offset in range(0,len(text),8000):
    units.append({'episode_id':episode['episode_id'],'paragraph_id':paragraph_id,
     'kind':block.get('kind') or 'unknown','text':text[offset:offset+8000],
     'unit_id':paragraph_id+':'+str(offset),'source_start':offset,'source_end':min(len(text),offset+8000),
     'paragraph_sha256':hashlib.sha256(text.encode('utf8')).hexdigest(),
     'analysis_only':bool(block.get('analysis_only') or block.get('id') in explicit),
     'source_speaker':parsed['name'] if parsed else speaker})
 labels={u['source_speaker'] for u in units if u['source_speaker']}
 for unit in units:unit['literal_character_labels']=sorted(label for label in labels if label in unit['text'])
 return units
def materialize(units,decisions,receipts,*,policy=POLICY):
 if policy not in SUPPORTED:raise ValueError('Unsupported visual cast materialization policy')
 return {'policy':policy,'coverage_sha256':digest(units),
   'units':[{k:v for k,v in unit.items() if k!='text'} for unit in units],
   'decisions':deepcopy(decisions),'receipts':deepcopy(receipts)}

def request_materials(materials,*,include_cast=False):
 """Do not resend native technical coverage ledgers as story context.

 All original wardrobe event contents/references remain supplied unchanged;
 the complete source scan and its receipts remain in the immutable native plan.
 """
 result={k:deepcopy(v) for k,v in materials.items() if k not in ('coverage','cast_visual_materials')}
 result['coverage_unit_count']=len(materials.get('coverage',[]))
 if include_cast:
  scan=materials.get('cast_visual_materials',{});units={u['unit_id']:u for u in scan.get('units',[])}
  catalog={}
  for decision in scan.get('decisions',[]):
   for entity in decision['entities']:
    item=catalog.setdefault(entity['person_label'],{'person_label':entity['person_label'],'source_presence':[]})
    item['source_presence'].append({'paragraph_id':units[decision['unit_id']]['paragraph_id'],
       'presence':entity['presence'],'entity_kind':entity['entity_kind']})
  result['cast_presence_catalog']=list(catalog.values())
 return result
def _base(label):
 from source_numbered_speaker_compat import parse_label
 try:parsed=parse_label(label)
 except ValueError:return str(label).strip()
 return parsed['name'] if parsed else str(label).strip()

def material_policies(scan,job):
 """Mixed schemas require an explicit stage-scoped recovery receipt.

 Native readonly verification subsequently re-proves each authorization in DB.
 Unmarked legacy material can never acquire the new presence vocabulary.
 """
 original=policy_for(job)
 policies={unit['unit_id']:original for unit in scan['units']}
 recovered=set()
 for receipt in scan.get('receipts',[]):
  names=('cast_recovery_authorization_sha256','cast_presence_schema_policy','cast_presence_schema_sha256','cast_presence_unit_ids','cast_aggregate_policy','cast_aggregate_policy_sha256')
  if not any(name in receipt for name in names):continue
  if (original==CURRENT_POLICY or not all(name in receipt for name in names)
      or receipt['cast_presence_schema_policy']!=CURRENT_POLICY
      or receipt['cast_presence_schema_sha256']!=CURRENT_FINGERPRINT
      or receipt['cast_aggregate_policy']!=AGGREGATE_POLICY or receipt['cast_aggregate_policy_sha256']!=AGGREGATE_FINGERPRINT
      or not isinstance(receipt['cast_recovery_authorization_sha256'],str)
      or len(receipt['cast_recovery_authorization_sha256'])!=64
      or not isinstance(receipt['cast_presence_unit_ids'],list) or not receipt['cast_presence_unit_ids']
      or any(unit not in policies or unit in recovered for unit in receipt['cast_presence_unit_ids'])):
   raise ValueError('Cast material mixed original and derived presence schemas')
  for unit in receipt['cast_presence_unit_ids']:policies[unit]=CURRENT_POLICY;recovered.add(unit)
 for decision in scan['decisions']:
  if any(entity.get('presence')=='MENTION_ONLY' for entity in decision['entities']) and policies.get(decision['unit_id'])!=CURRENT_POLICY:
   raise ValueError('MENTION_ONLY requires its exact new or authorized failed-batch schema')
 return policies

def validate_scan(value,batch,*,policy=POLICY):
 if policy not in SUPPORTED:raise ValueError('Unsupported frozen visual cast scan policy')
 error_policy=policy
 rows=value.get('cast_presence_units') if isinstance(value,dict) else None
 if not isinstance(rows,list) or [r.get('unit_id') if isinstance(r,dict) else None for r in rows]!=[u['unit_id'] for u in batch]:
  raise _model_error(error_policy,'Cast visual scan must cover every complete original unit exactly once in order',issue_code='CAST_UNIT_COVERAGE_INVALID')
 result=[]
 for row,unit in zip(rows,batch):
  entities=row.get('entities')
  if not isinstance(entities,list):raise _model_error(error_policy,'Cast presence entities must be a list, including [] only when absent',unit_id=unit['unit_id'],field='entities',issue_code='CAST_ENTITIES_INVALID')
  seen=set();accepted=[]
  for entity_index,entity in enumerate(entities):
   if (not isinstance(entity,dict) or not isinstance(entity.get('person_label'),str) or not entity['person_label'].strip()
       or entity.get('presence') not in (('ON_SCREEN','OFF_SCREEN','UNRESOLVED','CONTEXT_ONLY','MENTION_ONLY') if policy==CURRENT_POLICY else ('ON_SCREEN','OFF_SCREEN','UNRESOLVED','CONTEXT_ONLY'))
       or entity.get('entity_kind') not in ('HUMAN','ANIMAL','NONHUMAN','NON_CHARACTER','UNRESOLVED')):
    raise _model_error(error_policy,'Cast visual decision needs a real original-unit substring and controlled source fields',unit_id=unit['unit_id'],entity_index=entity_index,field='entity',issue_code='CAST_ENTITY_FIELDS_INVALID')
   if not isinstance(entity.get('evidence_text'),str) or not entity['evidence_text']:
    if policy in (QUOTE_POLICY,CURRENT_POLICY):raise CastEvidenceInvalid(unit['unit_id'],entity_index,'CAST_QUOTE_EVIDENCE_TEXT_INVALID')
    raise _model_error(error_policy,'Cast visual decision needs a real original-unit substring and controlled source fields',unit_id=unit['unit_id'],entity_index=entity_index,field='evidence_text',issue_code='CAST_EVIDENCE_INVALID')
   evidence=entity['evidence_text'];projection=None
   if policy in (QUOTE_POLICY,CURRENT_POLICY):
    if '_cast_quote_projection' in entity:raise ValueError('CAST_QUOTE_EVIDENCE_CALLER_PROOF_FORBIDDEN')
    from cast_evidence_quote_projection import project
    try:evidence,projection=project(evidence,unit)
    except ValueError as exc:
     if str(exc)=='CAST_QUOTE_EVIDENCE_UNIT_INVALID':raise
     raise CastEvidenceInvalid(unit['unit_id'],entity_index,str(exc)) from exc
   elif evidence not in unit['text']:
    raise _model_error(error_policy,'Cast visual decision needs a real original-unit substring and controlled source fields',unit_id=unit['unit_id'],entity_index=entity_index,field='evidence_text',issue_code='CAST_EVIDENCE_INVALID')
   if unit.get('analysis_only') and entity['presence']!='CONTEXT_ONLY':raise _model_error(error_policy,'Analysis material cannot establish a filmed character appearance',unit_id=unit['unit_id'],entity_index=entity_index,field='presence',issue_code='CAST_FILMED_PRESENCE_IN_ANALYSIS')
   if not unit.get('analysis_only') and entity['presence']=='CONTEXT_ONLY':raise _model_error(error_policy,'Filmed source cannot be discarded as analysis material',unit_id=unit['unit_id'],entity_index=entity_index,field='presence',issue_code='CAST_CONTEXT_ONLY_IN_FILMED_SOURCE')
   label=_base(entity['person_label'])
   if label in seen:raise _model_error(error_policy,'One source identity label cannot receive conflicting decisions in one unit',unit_id=unit['unit_id'],entity_index=entity_index,field='person_label',issue_code='CAST_DUPLICATE_IDENTITY')
   seen.add(label)
   accepted.append({'person_label':label,'presence':entity['presence'],'entity_kind':entity['entity_kind'],
      'evidence_text_sha256':hashlib.sha256(evidence.encode()).hexdigest()})
   if projection is not None:accepted[-1]['_cast_quote_projection']=projection
  speaker=_base(unit.get('source_speaker',''))
  from asset_source_speaker_policy import _NON_PEOPLE
  if speaker and speaker.casefold() not in _NON_PEOPLE and not unit.get('analysis_only') and speaker not in seen:
   raise _model_error(error_policy,'Explicit original source speaker was omitted from the full visual scan',unit_id=unit['unit_id'],field='entities',issue_code='CAST_SOURCE_SPEAKER_OMITTED')
  if policy==CURRENT_POLICY and speaker and speaker.casefold() not in _NON_PEOPLE and not unit.get('analysis_only'):
   own=[entity for entity in accepted if entity['person_label']==speaker]
   if any(entity['presence']=='MENTION_ONLY' for entity in own):
    raise _model_error(error_policy,'Actual source speaker cannot be replaced by a mere mention',unit_id=unit['unit_id'],field='presence',issue_code='CAST_SOURCE_SPEAKER_MISCLASSIFIED')
  result.append({'unit_id':unit['unit_id'],'entities':accepted})
 return result
def bind_plans(rows,materials,job,groups):
 if not enabled(job):return rows
 scan=(materials or {}).get('cast_visual_materials')
 if not isinstance(scan,dict) or scan.get('policy')!=policy_for(job):raise ValueError('Full original cast visual scan is missing')
 units=scan['units'];decisions=scan['decisions']
 if [u['unit_id'] for u in units]!=[d['unit_id'] for d in decisions]:raise ValueError('Full cast visual unit coverage changed')
 schemas=material_policies(scan,job)
 # A failed-scan sidecar changes only that scan response schema. The plan
 # and exclusions retain their own original paired frozen policy.
 error_policy=policy_for(job)
 derived_aggregation=any(receipt.get('cast_aggregate_policy')==AGGREGATE_POLICY for receipt in scan.get('receipts',[]))
 if not isinstance(rows,list) or any(not isinstance(r,dict) for r in rows):raise _model_error(error_policy,'Cast visual scope requires complete character-plan object rows',field='characters',issue_code='CAST_CHARACTER_PLAN_ROWS_INVALID')
 bygroup={g['name_hint']:g for g in groups};result=[]
 known_labels={entity['person_label'] for decision in decisions for entity in decision['entities']}
 def exact_labels(row):
  labels=set()
  if not isinstance(row.get('identity_key'),str) or not row['identity_key'].strip():raise _model_error(error_policy,'Cast visual identity needs its complete plan identity_key',field='identity_key',issue_code='CAST_PLAN_IDENTITY_INVALID')
  if not isinstance(row.get('source_groups'),list):raise _model_error(error_policy,'Cast visual source_groups must be exact label arrays',field='source_groups',issue_code='CAST_PLAN_SOURCE_GROUPS_INVALID')
  for group in row['source_groups']:
   if not isinstance(group,str):raise _model_error(error_policy,'Cast visual source_group must be text',field='source_groups',issue_code='CAST_PLAN_SOURCE_GROUP_INVALID')
   if group=='__AUTHOR_OUTLINE__':continue
   labels.add(_base(group))
   for variant in bygroup.get(group,{}).get('speaker_variants',[]):
    name=variant.get('label') or variant.get('speaker') or variant.get('name') if isinstance(variant,dict) else variant
    if isinstance(name,str):labels.add(_base(name))
  if isinstance(row.get('name'),str) and _base(row['name']) in known_labels:labels.add(_base(row['name']))
  for field in ('aliases','source_names'):
   values=row.get(field,[])
   if not isinstance(values,list):raise _model_error(error_policy,'Cast aliases/source_names must be exact text arrays',field=field,issue_code='CAST_PLAN_ALIASES_INVALID')
   for label in values:
    if isinstance(label,str) and _base(label) in known_labels:labels.add(_base(label))
  return labels
 row_labels=[exact_labels(row) for row in rows];identity_labels={};owners={}
 for row,labels in zip(rows,row_labels):identity_labels.setdefault(row['identity_key'],set()).update(labels)
 row_labels=[identity_labels[row['identity_key']] for row in rows]
 for row,labels in zip(rows,row_labels):
  for label in labels:owners.setdefault(label,set()).add(row['identity_key'])
 for original,labels in zip(rows,row_labels):
  row=deepcopy(original)
  # A known independent actor's unmarked speech does not make an explicitly
  # offscreen telephone owner ambiguous. Unbound pronouns/aliases, collisions
  # and this identity's own uncertainty remain conservative image requirements.
  unknown=any(len(owners[label])>1 for label in labels) or any(e['presence'] in ('UNRESOLVED','ON_SCREEN') and e['entity_kind']!='NON_CHARACTER' and e['person_label'] not in labels
    and not (len(owners.get(e['person_label'],set()))==1 and row['identity_key'] not in owners[e['person_label']])
    for d in decisions for e in d['entities'])
  occurrences=[]
  for unit,decision in zip(units,decisions):
   matches=[e for e in decision['entities'] if e['person_label'] in labels]
   for entity in matches:occurrences.append({'unit_id':unit['unit_id'],**entity})
   literal=set(unit.get('literal_character_labels',[]))&labels
   if (schemas[unit['unit_id']]==CURRENT_POLICY or derived_aggregation) and unit.get('kind')=='dialogue':literal=set()
   if not unit.get('analysis_only') and (unit.get('source_speaker') in labels or literal) and not matches:unknown=True
  visible=any(o['presence']=='ON_SCREEN' for o in occurrences)
  offscreen=[o for o in occurrences if o['presence'] not in ('CONTEXT_ONLY','MENTION_ONLY')]
  if occurrences and not offscreen and any(o['presence']=='MENTION_ONLY' for o in occurrences):
   raise _model_error(error_policy,'Mention-only identity must remain in the source scan without a fabricated CHARACTER/LOOK plan',field='characters',issue_code='CAST_MENTION_ONLY_ASSET_PLAN')
  if offscreen and all(o['entity_kind']=='NON_CHARACTER' for o in offscreen):raise _model_error(error_policy,'A source-classified non-character voice cannot be given a fabricated character face/wardrobe',field='characters',issue_code='CAST_NON_CHARACTER_ASSET_PLAN')
  status='ON_SCREEN' if visible else ('VOICE_ONLY' if offscreen and not unknown and all(o['presence']=='OFF_SCREEN' and o['entity_kind']!='UNRESOLVED' for o in offscreen) else 'ON_SCREEN_REQUIRED')
  proof={'policy':policy_for(job),'status':status,'identity_key':row.get('identity_key'),'source_groups':deepcopy(row.get('source_groups',[])),
   'full_source_coverage_sha256':scan['coverage_sha256'],'occurrences':occurrences,'scan_receipts':deepcopy(scan['receipts'])}
  proof['proof_sha256']=digest(proof)
  if PROOF in row and row[PROOF]!=proof:raise ValueError('Supplier cannot replace caller-derived whole-drama visual authority')
  row[PROOF]=proof
  if status=='VOICE_ONLY':row['wardrobe_look_count']=0;row['wardrobe_plan']=[]
  result.append(row)
 return result

def validate_dispositions(value,materials,job,groups):
 """Keep same accepted source classification and global disposition coherent.

 This does not classify a name, pronoun, animal cry or story role locally.
 """
 if not enabled(job):return
 scan=(materials or {}).get('cast_visual_materials',{})
 schemas=material_policies(scan,job)
 # A failed-scan sidecar changes only that scan response schema. The plan
 # and exclusions retain their own original paired frozen policy.
 error_policy=policy_for(job)
 if not isinstance(value,dict) or not isinstance(value.get('excluded_source_groups',[]),list):raise _model_error(error_policy,'Character exclusions must be a structured list',field='excluded_source_groups',issue_code='CAST_EXCLUSIONS_INVALID')
 decisions=scan.get('decisions',[]);bygroup={g['name_hint']:g for g in groups}
 for exclusion in value.get('excluded_source_groups',[]):
  if not isinstance(exclusion,dict) or not isinstance(exclusion.get('source_group'),str):raise _model_error(error_policy,'Character exclusion needs its exact source group',field='excluded_source_groups',issue_code='CAST_EXCLUSION_GROUP_INVALID')
  label=exclusion.get('source_group');group=bygroup.get(label,{})
  labels={_base(label)}
  for row in group.get('speaker_variants',[]):
   if isinstance(row,dict) and row.get('label'):labels.add(_base(row['label']))
  matched=[e for d in decisions for e in d['entities'] if e['person_label'] in labels and e['presence'] not in ('CONTEXT_ONLY','MENTION_ONLY')]
  if any(e['entity_kind'] in ('HUMAN','ANIMAL','NONHUMAN') for e in matched):
   raise _model_error(error_policy,'An attributable source entity in the complete scan cannot be excluded as a non-character/background group',field='excluded_source_groups',issue_code='CAST_ATTRIBUTABLE_ACTOR_EXCLUDED')
def plan_scope(plan,job):
 if not enabled(job):return None
 proof=plan.get(PROOF)
 if (not isinstance(proof,dict) or proof.get('policy')!=policy_for(job) or proof.get('status') not in STATUSES
    or proof.get('identity_key')!=plan.get('identity_key') or proof.get('source_groups')!=plan.get('source_groups')
    or proof.get('proof_sha256')!=digest({k:v for k,v in proof.items() if k!='proof_sha256'})):
  raise ValueError('Whole-drama visual scope proof differs from the saved identity plan')
 return proof['status']
