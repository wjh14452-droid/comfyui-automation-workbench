"""New-task wardrobe decisions: one frozen mode, explicit provenance, no quotas by default."""
from copy import deepcopy
import hashlib,json,re
from rule_stage_scope import validate_snapshot,fingerprint as rule_fingerprint
KEY='asset_quantity_policy'
LEGACY_POLICY='PHASED_DAILY_AND_SOURCE_SPECIAL_V1'
POLICY='EPISODE_THIRDS_DAILY_AND_SOURCE_SPECIAL_V1'
SUPPORTED=(LEGACY_POLICY,POLICY)
SNAPSHOT_KEY='asset_quantity_snapshot'
HASH_KEY='asset_quantity_snapshot_sha256'
SCAN_KEY='asset_wardrobe_scan_fields_contract'
KNOWN_STANDARD_HASH='5686941982c81fa3bcb9fa35416d472398a8a4b5eeebe20af8a55d063f0a9333'
KNOWN_SUPPORT_STANDARD_HASH='ec62f5f4fc73007175b841305d290a66930659eed8e200123b9723f3476eaa3a'
# Exact formal seq24/frozen B3 system rule body; recognition only for the new
# support policy. Old tasks and arbitrary customer prose retain their path.
KNOWN_PREVIOUS_SUPPORT_BODY_HASH='5ef5ba52d541e75a453fe9cfafaeb89da13a6c721146d4b9b735afb676f32db3'
LEGACY_SKILL_VERSION='asset-analysis-phased-daily-source-special-v1'
EFFECTIVE_SKILL_VERSION='asset-analysis-episode-thirds-source-special-v2'

def _hash(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf8')).hexdigest()
def _seal(value):
 value=deepcopy(value);value['snapshot_sha256']=_hash({k:v for k,v in value.items() if k!='snapshot_sha256'});return value
class InvalidOutput(ValueError):
 """Invalid output from the frozen quantity contract."""

class QuantityConfigurationConflict(ValueError):
 code='ASSET_QUANTITY_RULE_CONFLICT';request_started=False
class QuantityPlanIncomplete(InvalidOutput):
 code='ASSET_QUANTITY_PLAN_INCOMPLETE';needs_user_action=True;retryable=False
class QuantityResponseIssue(QuantityPlanIncomplete):
 """Only the current supplier object may change; frozen caller facts cannot."""
 code='ASSET_QUANTITY_RESPONSE_INVALID';needs_user_action=False;retryable=True
 error_category='OUTPUT_INVALID'
 def __init__(self,message,*,field):
  self.issues=[{'field':field,'code':self.code,'instruction':message}]
  label=('原稿扫描覆盖' if field=='scanned_unit_ids' else '服装来源与身份' if field.startswith('wardrobe_events') else '服装使用范围' if field.startswith('usage_rules') else '角色服装计划')
  super().__init__('正在自动修正'+label+'；原稿、已确认资料与原响应保留。')

class WardrobeScanFieldsInvalid(InvalidOutput):
 """Only a supplied scan JSON field shape is repairable, not source identity."""
 code='ASSET_WARDROBE_SCAN_FIELDS_INVALID';needs_user_action=False;retryable=True
 def __init__(self,message,field):
  self.issues=[{'field':field,'code':self.code,'instruction':message}]
  super().__init__(message)

# Detection is a conservative preflight, never a text-removal operation.
_HARD_QUANTITY=re.compile(r'(?:恰好|固定为?|必须|exactly|fixed\s+(?:count|number))[^\n。]{0,32}(?:[0-9一二三四五六七八九十]+|one|two|three|five)[^\n。]{0,12}(?:套|outfits?|looks?)',re.I)

def derive_episode_allocations(ordered_episode_ids):
 """Balance actual locked order, without interpreting/sorting episode labels."""
 if not isinstance(ordered_episode_ids,(list,tuple)) or any(not isinstance(x,str) or not x.strip() for x in ordered_episode_ids) or len(set(ordered_episode_ids))!=len(ordered_episode_ids):
  raise ValueError('Wardrobe episode allocation requires unique IDs in actual locked episode order')
 ids=list(ordered_episode_ids);base,extra=divmod(len(ids),3);result={};start=0
 for index,phase in enumerate(('EARLY','MIDDLE','LATE')):
  size=base+(index<extra);result[phase]=ids[start:start+size];start+=size
 return result

def _standard_version(text,mode,policy=LEGACY_POLICY):
 lines=[]
 for line in text.splitlines():
  if line.startswith('[Skill: '):line='[Skill: 资产分析-剧情分期与真实特殊场合版-v1]'
  elif line=='name: asset-analysis':line='name: '+LEGACY_SKILL_VERSION
  elif line.startswith('description: AI 漫剧全剧角色资产分析：'):line='description: 角色身份按全剧统一；服装数量由唯一冻结数量策略决定，原稿事实与创作建议分开。'
  elif line=='# V2 工作台角色资产分析规则：固定造型数量':line='# V2 工作台角色资产分析规则：唯一冻结数量与用途计划'
  elif line.startswith('- 每位男女主**恰好五套**'):line='- 男女主日常服装及剧情分期由唯一冻结数量策略决定；不得再使用旧五套硬配额。已有显式项目数量配置优先生效。'
  elif line.startswith('- 每位重要配角**恰好两套**'):line='- 重要配角及普通配角数量由同一冻结策略决定，不同时套用旧 Skill 数量。所需服装设计属于设计建议，不得虚构为原稿明确换装。'
  elif line.startswith('- 两套特殊服装须'):line='- 特殊服装不预设两套，仅按实际发生且原稿有证据的特殊场合需要；同一人物同类场合复用。同样保留真实事件段落引用；仅提及或未来意图不等于事件发生。日常设计与未写明服装细节标为 design_suggestion，不得说成原稿事实。' if mode=='PHASED_DAILY_SOURCE_SPECIAL' else '- 显式项目数量按原配置执行；服装用途据实际剧情安排，不强制日常分期或特殊套数，不编造换装或特殊事件。未写明服装细节标为 design_suggestion。'
  line=line.replace('只保留一套代表造型','按原稿实际需要保留完整造型').replace('生唯一整人图','生成对应整人图').replace('普通配角不因换衣建立第二套；重要配角仅使用规定的两套。','服装是否增加仅由唯一冻结数量策略决定。').replace('每套造型保留逻辑 ID、适用集 ID、集内段落使用范围。','每套造型保留逻辑 ID；仅实际已分配的用途保留适用集 ID、集内段落范围。尚未出现的授权阶段设计可未分配，不捏造原稿穿衣事件。')
  lines.append(line)
 text='\n'.join(lines)
 if policy==POLICY:
  text=text.replace('资产分析-剧情分期与真实特殊场合版-v1','资产分析-集数三等分与真实特殊场合版-v2').replace(LEGACY_SKILL_VERSION,EFFECTIVE_SKILL_VERSION)
  text=text.replace('男女主日常服装及剧情分期由唯一冻结数量策略决定','男女主日常服装默认按冻结总集数三等分分配，实际集ID和顺序由调用方提供')
  text=text.replace('同一人物同类场合复用。','同一人物同件服装可跨场合复用；同类场合原稿明确不同服装时保留不同设计。')
  text=text.replace('日常设计与未写明服装细节标为 design_suggestion','未有完整原稿依据的新增设计和未写明服装细节标为 design_suggestion')
 return text

def prepare(original,project_policy=None,*,episode_ids=None,policy=POLICY,support_policy=None,visual_policy=None):
 if support_policy is not None:
  from asset_support_cast_policy import KEY as support_key,HASH_KEY as support_hash,POLICY as support_version,FINGERPRINT
  if support_policy!=support_version:raise ValueError('Unsupported support cast policy')
 if policy not in SUPPORTED:raise ValueError('Unsupported frozen quantity policy')
 if policy==POLICY:
  if episode_ids is None:raise ValueError('New wardrobe policy requires actual locked episode order')
  allocation=derive_episode_allocations(episode_ids)
 validate_snapshot(original,stage='asset')
 mode='EXPLICIT_PROJECT_COUNTS' if project_policy is not None else 'PHASED_DAILY_SOURCE_SPECIAL'
 effective=deepcopy(original);text=effective['content'];transform='UNCHANGED_CUSTOM_RULE_TEXT'
 if original['content_sha256']==KNOWN_SUPPORT_STANDARD_HASH:
  if support_policy is None:raise QuantityConfigurationConflict('New complete-cast official rule requires its new paired support policy')
  transform='OFFICIAL_COMPLETE_CAST_SUPPORT_DESIGN_V1'
 elif support_policy is not None and original['content_sha256']==KNOWN_PREVIOUS_SUPPORT_BODY_HASH:
  text=_standard_version(text,mode,policy);transform='PREVIOUS_OFFICIAL_BODY_TO_COMPLETE_CAST_SUPPORT_V1'
 elif original['content_sha256']==KNOWN_STANDARD_HASH:
  text=_standard_version(text,mode,policy);transform='KNOWN_STANDARD_V6_TO_UNIFIED_EPISODE_THIRDS_V2' if policy==POLICY else 'KNOWN_STANDARD_V6_TO_UNIFIED_PHASED_V1'
 elif support_policy is not None and (parts:=__import__('asset_official_rule_compat')._parts(original)) is not None and len(parts)==1 and hashlib.sha256(parts[0][2].replace('\r\n','\n').encode()).hexdigest()==KNOWN_SUPPORT_STANDARD_HASH:
  transform='SCOPED_OFFICIAL_COMPLETE_CAST_SUPPORT_DESIGN_V1'
 elif _HARD_QUANTITY.search(text):
  # Extend only previously rejected inputs. The original accepted hash path,
  # all old successful snapshots and their deterministic re-derivation stay unchanged.
  from asset_official_rule_compat import upgrade_official_scope,conflict_message
  upgraded=upgrade_official_scope(original,lambda body:_standard_version(body,mode,policy),lambda body:bool(_HARD_QUANTITY.search(body)))
  if upgraded is None:raise QuantityConfigurationConflict(conflict_message(original))
  text=upgraded;transform='PUBLISHED_V6_DOCUMENT_BODY_TO_UNIFIED_QUANTITY_V1'
 if support_policy is not None and transform!='UNCHANGED_CUSTOM_RULE_TEXT':
  from asset_support_cast_policy import rewrite_official_rule
  text=rewrite_official_rule(text)
 effective['content']=text;effective['content_sha256']=hashlib.sha256(text.encode('utf8')).hexdigest()
 skill_version=EFFECTIVE_SKILL_VERSION if policy==POLICY else LEGACY_SKILL_VERSION
 effective['diagnostics']=[*effective['diagnostics'],{'code':'ASSET_QUANTITY_EFFECTIVE_RULE_VERSION','mode':mode,'version':skill_version,'transformation':transform,'original_content_sha256':original['content_sha256']}]
 effective['snapshot_sha256']=rule_fingerprint(effective)
 value={'version':1,'policy':policy,'mode':mode,'original_rule_snapshot':deepcopy(original),'effective_rule_snapshot_sha256':effective['snapshot_sha256'],'effective_content_sha256':effective['content_sha256'],'effective_skill_version':skill_version,'transformation':transform,'explicit_project_policy':deepcopy(project_policy)}
 if policy==POLICY:value.update(episode_ids=list(episode_ids),daily_episode_allocations=allocation)
 if support_policy is not None:value.update({support_key:support_version,support_hash:FINGERPRINT})
 if support_policy is not None:
  from asset_cast_visual_scope import KEY as visual_key,HASH_KEY as visual_hash,CURRENT_POLICY as new_visual_policy,SUPPORTED as visual_policies
  selected_visual=new_visual_policy if visual_policy is None else visual_policy
  if selected_visual not in visual_policies:raise ValueError('Unsupported frozen cast visual preparation policy')
  value.update({visual_key:selected_visual,visual_hash:visual_policies[selected_visual]})
 value=_seal(value)
 return effective,value

def freeze(payload,versions,value):
 payload.update({KEY:value['policy'],SNAPSHOT_KEY:deepcopy(value),HASH_KEY:value['snapshot_sha256']});versions.update({KEY:value['policy'],HASH_KEY:value['snapshot_sha256']})
 payload[SCAN_KEY]=versions[SCAN_KEY]=1

def frozen(job):
 p,v=job.get('payload',{}),job.get('versions',{})
 if any(SCAN_KEY in part for part in (p,v)) and any(type(part.get(SCAN_KEY)) is not int or part[SCAN_KEY]!=1 for part in (p,v)):raise ValueError('Wardrobe source scan field contract differs from frozen versions')
 if not any(k in x for x in (p,v) for k in (KEY,SNAPSHOT_KEY,HASH_KEY)):
  if any(SCAN_KEY in part for part in (p,v)):raise ValueError('Wardrobe scan field contract requires its complete frozen asset quantity policy')
  return None
 if p.get(KEY) not in SUPPORTED or v.get(KEY)!=p.get(KEY):raise ValueError('Asset quantity policy differs from frozen task versions')
 value=p.get(SNAPSHOT_KEY)
 if not isinstance(value,dict) or value.get('policy')!=p[KEY] or value.get('version')!=1 or value.get('mode') not in {'PHASED_DAILY_SOURCE_SPECIAL','EXPLICIT_PROJECT_COUNTS'}:raise ValueError('Missing frozen asset quantity decision snapshot')
 if value.get('snapshot_sha256')!=_seal(value)['snapshot_sha256'] or p.get(HASH_KEY)!=value['snapshot_sha256'] or v.get(HASH_KEY)!=value['snapshot_sha256']:raise ValueError('Asset quantity snapshot fingerprint mismatch')
 from asset_rule_stage_scope import frozen as frozen_rule_scope
 effective=frozen_rule_scope(job)
 if effective is None:raise ValueError('Quantity policy requires the complete frozen asset rule scope')
 from asset_source_speaker_policy import enabled as source_speaker_enabled
 from format_usable_policy import enabled as format_enabled
 from asset_execution_contract import frozen_asset_execution_contract
 if not source_speaker_enabled(job) or not format_enabled(job) or frozen_asset_execution_contract(job)!=1:raise ValueError('Quantity policy requires its frozen source speaker, format and asset execution policies')
 if any(type(part.get('asset_location_scan_contract')) is not int or part['asset_location_scan_contract']!=1 for part in (p,v)):raise ValueError('Quantity policy requires its frozen complete source scan contract')
 if value['explicit_project_policy']!=p.get('wardrobe_policy') or (value['mode']=='PHASED_DAILY_SOURCE_SPECIAL')!=(p.get('wardrobe_policy') is None):raise ValueError('Explicit project quantity configuration changed')
 from asset_support_cast_policy import KEY as support_key,validate_binding as validate_support_binding
 validate_support_binding(job,value)
 from asset_cast_visual_scope import validate_binding as validate_visual_binding,KEY as visual_key
 validate_visual_binding(job,value)
 expected_effective,expected_value=prepare(value['original_rule_snapshot'],value['explicit_project_policy'],episode_ids=value.get('episode_ids'),policy=value['policy'],support_policy=value.get(support_key),visual_policy=value.get(visual_key))
 if expected_effective!=effective or expected_value!=value:raise ValueError('Quantity rule derivation differs from its original frozen source or algorithm')
 return deepcopy(value)

def enabled(job):return frozen(job) is not None

def current_version(job,versions):
 value=frozen(job)
 if value is not None:versions.update({KEY:value['policy'],HASH_KEY:value['snapshot_sha256']})
 if SCAN_KEY in job.get('payload',{}):versions[SCAN_KEY]=1

SOURCE_RULE='''UNIFIED PHASED DAILY AND SOURCE SPECIAL WARDROBE v1:
For each LEAD use exactly THREE reusable daily designs for the actual story EARLY, MIDDLE,
and LATE phases. This is the user's design instruction, NOT evidence of three actual outfit
changes. Infer phase usage from plot progression, never mechanically divide episode numbers.
IMPORTANT keeps exactly TWO designs total (a real special may occupy one, never add a third); ORDINARY keeps exactly ONE design total. Preserve the
existing explicit source-supported infant-form exception: that form has ONE baseline only.
Only LEAD may add special outfits in this default mode, when actually needed for a source-
occurring special occasion supported by ALL supplied original wardrobe evidence/coverage.
A mention, hypothetical event or future intent is not an occurred occasion. For one person,
reuse a source-chosen reusable_wardrobe_key for the same garment across repeated occasions. special_type is only an occasion label: explicitly different garments at the same wedding/banquet may have different keys with actual event/change evidence and a reason. Do not preallocate two specials.
Damage, dirt, wetness, emotion and accessories alone are states, not additional outfits.
Each character plan MUST contain wardrobe_look_count (positive integer) and wardrobe_plan:
[{"look_slot":"outfit_001","reason_kind":"USER_PHASE_DESIGN|BASE|SPECIAL_OCCASION",
"phase":"EARLY|MIDDLE|LATE|BASE|SPECIAL","special_type":"occasion label for a special","reusable_wardrobe_key":"source-chosen garment identity for a special",
"reason":"source/authorized design explanation","episode_ids":["real episode IDs"],
"evidence_refs":["real paragraph references"],"event_ids":["supplied wardrobe event IDs"]}].
LEAD daily plans are the ordered EARLY/MIDDLE/LATE phases. IMPORTANT uses EARLY/LATE daily design phases or an evidence-supported SPECIAL occupying an existing slot; ORDINARY uses BASE or one actually needed SPECIAL. Infant uses BASE only. When a short/continuous source has no actual three-phase boundaries, daily design episode_ids may be empty and remain explicitly unassigned design_suggestion. Never change clothes inside a continuous same-clothing scene merely to assign all designs. Daily USER_PHASE_DESIGN need no invented event_ids. A special
requires actual supplied SPECIAL_OCCASION/EXPLICIT_CHANGE event IDs for this person. Distinguish design_suggestion
from source_fact. Use consecutive outfit_001..outfit_N with N equal to the saved total.
This is the single wardrobe quantity authority. Missing count/usage is unusable output, not
permission for a local default. Definitions return this saved plan or its exact current subset.
'''
FIXED_RULE='''UNIFIED EXPLICIT PROJECT WARDROBE v1:
The caller explicitly configured the project counts below. Keep those quantities active;
do not substitute a role-based default or a source-needed flag. Treat unmentioned garments
as design_suggestion, never as original events. Return wardrobe_look_count and wardrobe_plan
with consecutive outfit_001..outfit_N, reason_kind BASE|USER_DESIGN|EXPLICIT_CHANGE|SPECIAL_OCCASION,
reason, real episode_ids/evidence_refs and supplied event_ids when applicable. LEAD also
requires source-based lead_role male_lead|female_lead so the exact existing setting applies.
USER_DESIGN may have empty episode_ids when it is only an authorized unassigned design; do not fabricate actual clothing assignments. A real special must have actual event and assigned episode references. Saved identity/slots are technical reference boundaries, not new plot facts.
'''

EPISODE_THIRDS_RULE=SOURCE_RULE.replace('UNIFIED PHASED DAILY AND SOURCE SPECIAL WARDROBE v1:', 'UNIFIED EPISODE THIRDS DAILY AND SOURCE SPECIAL WARDROBE v2:').replace(
 'For each LEAD use exactly THREE reusable daily designs for the actual story EARLY, MIDDLE,\nand LATE phases. This is the user\'s design instruction, NOT evidence of three actual outfit\nchanges. Infer phase usage from plot progression, never mechanically divide episode numbers.',
 'For each LEAD use exactly THREE reusable daily designs for EARLY, MIDDLE and LATE.\nThe caller already allocated actual locked episode IDs into three balanced consecutive ranges.\nCopy daily_episode_allocations EXACTLY; never sort IDs, infer numeric gaps or move a boundary.\n30 episodes use 10/10/10; 31 use 11/10/10; 2 use 1/1/0. These are user design ranges,\nNOT evidence that the source contains clothing changes. Preserve continuous source actions.').replace(
 'When a short/continuous source has no actual three-phase boundaries, daily design episode_ids may be empty and remain explicitly unassigned design_suggestion.',
 'Only a phase with zero allocated episodes may have empty episode_ids and remain an unassigned design.\nIf continuous source clothing spans a default boundary, keep its actual continuity when generating; do not alter the frozen default episode ranges or invent a mid-scene change.').replace(
 'requires actual supplied SPECIAL_OCCASION/EXPLICIT_CHANGE event IDs for this person.',
 'requires actual supplied SPECIAL_OCCASION/EXPLICIT_CHANGE event IDs with an explicitly approved identity label for this person.\nIts episode_ids and evidence_refs must be EXACTLY those actual event episodes/paragraphs; never assign a special across a whole daily range.\nUnknown/pronominal labels may remain source evidence, but cannot be assigned to a person without an explicit source-grounded name association.\nDistinct garments at the same occasion require their distinct original garment/change evidence, not invented keys or a generic occasion alone.')

def _labels(row):
 values=[row.get('name'),row.get('identity_key')]
 for key in ('aliases','source_groups','source_names'):
  part=row.get(key,[])
  if isinstance(part,list):values.extend(part)
 return {v.strip() for v in values if isinstance(v,str) and v.strip()}

AGE_ROSTER_PROOF='child_identity_roster_proof'

def _continuity_text_list(value,label,*,unique=False,native=False):
 if not isinstance(value,list) or any(not isinstance(x,str) or not x.strip() for x in value) or unique and len(value)!=len(set(value)):
  error=QuantityPlanIncomplete if native else QuantityResponseIssue
  if native:raise error('Source continuity '+label+' must be a controlled list of nonempty text')
  raise error('Source continuity '+label+' must be a controlled list of nonempty text',field='usage_rules.'+label)
 return list(value)

def _default_daily_usage(actual,row,use,plan,value,materials):
 """Separate caller default ranges from a bounded original-source wear claim."""
 reported=_continuity_text_list(actual.get('episode_ids'),'episode_ids',unique=True)
 phases=_continuity_text_list(actual.get('phases',[]),'reported phases')
 phase_usage=_continuity_text_list(row.get('phase_usage',[]),'reported phase_usage')
 actual_refs=_continuity_text_list(actual.get('evidence_paragraph_ids',[]),'source paragraph references')
 defaults=_continuity_text_list(use.get('episode_ids'),'approved default episode_ids',unique=True,native=True)
 known=value['episode_ids'];phase=use.get('phase')
 if phase not in value['daily_episode_allocations'] or defaults!=value['daily_episode_allocations'][phase]:raise QuantityPlanIncomplete('Daily source continuity requires the unchanged caller-approved default range')
 if any(ep not in known for ep in reported) or reported!=[ep for ep in known if ep in reported] or any(ep not in reported for ep in defaults):raise QuantityResponseIssue('Source continuity cannot remove/reorder a default episode or cite an unknown episode', field='usage_rules.episode_ids')
 if not defaults and reported:raise QuantityResponseIssue('An unassigned daily design cannot be activated by a source continuity claim', field='usage_rules.episode_ids')
 derived={k:deepcopy(v) for k,v in actual.items() if not k.startswith(('source_continuity_','wardrobe_continuity_'))}
 additional=[ep for ep in reported if ep not in defaults]
 if additional:
  approved_refs=set(_continuity_text_list(use.get('evidence_refs'),'approved source paragraph references',native=True))
  approved_ids=_continuity_text_list(use.get('event_ids'),'approved event IDs',unique=True,native=True)
  events=(materials or {}).get('events')
  if events is None:raise QuantityResponseIssue('No accepted original event materials authorize additional episode usage; retain the saved default range',field='usage_rules.episode_ids')
  if not isinstance(events,list):raise QuantityPlanIncomplete('Source continuity requires complete accepted original event materials')
  by_id={event.get('event_id'):event for event in events if isinstance(event,dict) and isinstance(event.get('event_id'),str)}
  if not approved_ids:raise QuantityResponseIssue('Additional episode usage has no approved original event IDs; retain the saved default range',field='usage_rules.episode_ids')
  if any(event not in by_id for event in approved_ids):raise QuantityPlanIncomplete('Source continuity requires this LOOK\'s approved original event IDs')
  labels=_labels(plan)-{'__AUTHOR_OUTLINE__'};supported=[];source_refs=[];covered=set()
  for event_id in approved_ids:
   event=by_id[event_id];sources=event.get('original_sources')
   if not isinstance(sources,list):raise QuantityPlanIncomplete('Source continuity event original sources must be a list')
   selected=[]
   for source in sources:
    if not isinstance(source,dict):raise QuantityPlanIncomplete('Source continuity event original source must be an object')
    ref=source.get('paragraph_id')
    if not isinstance(ref,str) or ref not in approved_refs or ref not in actual_refs:continue
    ep=source.get('episode_id')
    if ep is None:
     matches=[candidate for candidate in known if ref.startswith(candidate+':')]
     if len(matches)!=1:raise QuantityPlanIncomplete('Source continuity paragraph episode is ambiguous or unknown')
     ep=matches[0]
    if not isinstance(ep,str) or ep not in known or not ref.startswith(ep+':'):raise QuantityPlanIncomplete('Source continuity original paragraph and episode identity differ')
    if ep in additional:
     if source.get('analysis_only') is True or source.get('kind') in {'context','episode','author_outline','character_outline','author'}:raise QuantityResponseIssue('Analysis-only material cannot authorize actual source clothing continuity', field='usage_rules.evidence_paragraph_ids')
     selected.append((ep,ref))
   if not selected:continue
   if event.get('event_kind') not in {'BASE_CLOTHING','EXPLICIT_CHANGE'}:raise QuantityResponseIssue('A special occasion cannot masquerade as default daily source continuity', field='usage_rules.episode_ids')
   shared=event.get('person_labels',[])
   if not isinstance(shared,list) or any(not isinstance(x,str) for x in shared):raise QuantityPlanIncomplete('Source continuity event identity labels must be a text list')
   event_labels=[event.get('person_label'),*shared]
   if not any(isinstance(label,str) and label in labels for label in event_labels):raise QuantityResponseIssue('Source continuity event has no explicitly approved identity association for this LOOK', field='usage_rules.episode_ids')
   supported.append(event_id)
   for ep,ref in selected:
    covered.add(ep)
    if ref not in source_refs:source_refs.append(ref)
  if set(additional)!=covered or not source_refs:raise QuantityResponseIssue('Additional source continuity episodes exceed this LOOK\'s approved actual event paragraph scope', field='usage_rules.episode_ids')
  derived['source_continuity_claim']={'policy':'APPROVED_SOURCE_CONTINUITY_V1',HASH_KEY:value['snapshot_sha256'],'planned_look_slot':use['look_slot'],'reported_episode_ids':reported,'reported_phases':phases,'reported_phase_usage':phase_usage,'additional_episode_ids':additional,'event_ids':supported,'source_paragraph_ids':source_refs}
 derived['episode_ids']=defaults;derived['phases']=[phase]
 return derived

SCAN_RULE='''In this SAME generation also extract every original clothing baseline, actual outfit
change and special occasion from all supplied source units, including author/context material.
Do not use frequency or keyword-hit filtering. Return wardrobe_events:[{person_label, person_labels:[exact explicitly participating names when shared], event_kind:
BASE_CLOTHING|EXPLICIT_CHANGE|SPECIAL_OCCASION, source_unit_ids:[exact supplied unit IDs],
source_summary:literal source-grounded note}]. Return scanned_unit_ids containing EVERY supplied
unit_id exactly once in order, even when it contains no clothing event. Unknown facts remain
unknown; do not infer an outfit change merely from a new scene/time. This is source extraction
in the existing asset request, not a second audit or a semantic PASS. locations[] still follows
the original scene-extraction contract; author mentions do not create filmed places.
'''

def validate_scan(value,batch,*,field_contract=0):
 if type(field_contract) is not int or field_contract not in (0,1):raise ValueError('Unknown wardrobe scan field contract')
 units={x['unit_id']:x for x in batch}
 if value.get('scanned_unit_ids')!=list(units):raise QuantityResponseIssue('Wardrobe source scan must account for every original unit exactly once in order', field='scanned_unit_ids')
 events=value.get('wardrobe_events')
 if not isinstance(events,list):raise WardrobeScanFieldsInvalid('Return wardrobe_events as an array, including [] when there is no event','wardrobe_events')
 result=[]
 for event in events:
  if not isinstance(event,dict) or event.get('event_kind') not in {'BASE_CLOTHING','EXPLICIT_CHANGE','SPECIAL_OCCASION'} or not isinstance(event.get('person_label'),str) or not isinstance(event.get('source_summary'),str) or not event['source_summary'].strip():raise WardrobeScanFieldsInvalid('Return an event object with event_kind enum, original person_label and nonempty source_summary; do not invent source facts','wardrobe_events')
  labels=event.get('person_labels')
  if labels is not None and (not isinstance(labels,list) or any(not isinstance(x,str) or not x.strip() for x in labels)):raise WardrobeScanFieldsInvalid('person_labels must be an array of nonempty original participant labels; omit it for a single person','wardrobe_events.person_labels')
  ids=event.get('source_unit_ids')
  if not isinstance(ids,list) or not ids or any(x not in units for x in ids):raise QuantityResponseIssue('Wardrobe source event must cite actual supplied original units', field='wardrobe_events.source_unit_ids')
  row=deepcopy(event)
  if labels is not None:
   # Nonempty legacy vectors were already accepted, including duplicates and
   # singletons. Preserve their event IDs exactly. Only the previously rejected
   # [] optional field has a legacy compatibility derivation.
   if not labels:
    if not event['person_label'].strip():raise QuantityResponseIssue('Wardrobe source event identity is unresolved; retain original units, never fabricate a name', field='wardrobe_events.person_label')
    row.pop('person_labels',None)
   elif field_contract==1:
    labels=list(dict.fromkeys(labels))
    if labels==[event['person_label']]:row.pop('person_labels',None)
    elif len(labels)<2:raise QuantityResponseIssue('Shared wardrobe event has conflicting single-person identity labels; retain source and resolve the identity explicitly', field='wardrobe_events.person_labels')
    else:row['person_labels']=labels
  if field_contract==1 and not event['person_label'].strip():raise QuantityResponseIssue('Wardrobe source event identity is unresolved; retain original units, never fabricate a name', field='wardrobe_events.person_label')
  row['original_sources']=[deepcopy(units[x]) for x in ids]
  row['event_id']='WE_'+_hash(row)[:20];result.append(row)
 return result
