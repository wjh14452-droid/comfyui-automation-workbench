"""New-task complete attributable cast and authorized support wardrobe designs.

The sealed native quantity snapshot binds this policy; old task inputs/results
are never enrolled, relabelled, merged or given new asset identifiers.
"""
from copy import deepcopy
import hashlib
import json

KEY='asset_support_cast_policy'
HASH_KEY='asset_support_cast_policy_sha256'
POLICY='ATTRIBUTABLE_SPEAKERS_SUPPORT_DESIGN_V1'
RULE='''COMPLETE ATTRIBUTABLE CAST AND AUTHORIZED SUPPORT DESIGN v1:
Register EVERY source-attributable speaking character, including a one-turn named
or unnamed role. Frequency, episode count and a top-four ranking neither exclude
a real attributable speaker nor promote ordinary support. IMPORTANT requires
an explicitly author/user-designated important supporting role, not an AI
judgment of plot impact. Preserve explicitly designated male/female LEAD first.
When the source supplies no lead list, identify its actual male/female main-story
leads from the complete original main line and give a source-grounded reason;
do not relabel an important supporter as LEAD to evade the support rule. Every
LEAD has lead_role male_lead|female_lead; do not infer gender from a name alone.
Preserve explicit IMPORTANT; all remaining attributable speakers are ORDINARY. One actual identity
keeps one stable identity_key across aliases, titles, OS, VO and costume changes.
Do not infer sameness from shared occupation/spelling; preserve distinct people.
An explicitly attributable speaking animal/nonhuman character is registered in
its actual source species/form, never designed as a human face. Ordinary animal
cries, narration, unknown/unattributable voices, devices and non-character sounds
do not authorize invented faces or person identities. Keep genuine unknown
identity/source conflicts unresolved with their complete original evidence.
excluded_source_groups may contain genuinely NON_CHARACTER or inseparable
COLLECTIVE_GROUP evidence; it must not hide an attributable named/unnamed person
as INCIDENTAL_NAMED_PERSON or INCIDENTAL_UNNAMED_PERSON. Shared author directory
material may support several explicit identities; it is not itself a person.
ORDINARY keeps one complete look, IMPORTANT keeps two total. Their garment,
cut, fabric, color and period details may be designed from era, identity,
occupation and the actual occasion without invented per-garment source evidence.
Use design_suggestion for these authorized additions. Preserve every explicitly
written clothing constraint; real source clothes/events remain source_fact only
when supported by the actual original references. Person/scene context alone
does not prove the script specified a particular garment. Support design plans
may have empty clothing evidence_refs/event_ids; this is not missing person
evidence, and never creates an actual clothing-change event. Keep actual episode
IDs for intended design use without falsely claiming clothes were worn there.
If IMPORTANT has only one actual continuous appearance suitable for one outfit,
keep its two design slots but mark ONLY the second as assignment_status
UNASSIGNED_DESIGN, episode_ids:[], evidence_refs:[], event_ids:[] with an explicit
spare-design reason. Do not invent a change to activate it; the first slot still
needs its actual episode use. The spare remains a design image for optional
review, never a storyboard wardrobe reference until explicitly assigned later.
If two support LOOKs share an episode, give each an exact non-overlapping
evidence_refs paragraph usage range from the supplied source appearances. These
are planned use ranges, not proof that the source described the designed clothes.
Do not leave an overlapping two-design choice for the storyboard to redesign.
LEAD retains the unchanged three caller-balanced daily episode ranges plus only
source-occurring needed special garments; IMPORTANT specials occupy its two
existing slots, ORDINARY its one. Actual special-event ownership/evidence,
all original source text/hash, identity/parent IDs and reference gates remain.
No standalone face image for ORDINARY; image-required LEAD/IMPORTANT face/LOOK
rules stay intact. Caller-derived visual_scope_proof, not an API declaration,
decides whole-drama VOICE_ONLY. That identity remains a CHARACTER with no face
and zero LOOKs/wardrobe; ON_SCREEN_REQUIRED means conservatively require images,
not a claim that the source explicitly showed them. A role visibly present
anywhere in the full drama needs images despite OS/VO in another scene.
Return only the existing usable schema, without an extra analysis/audit call.
'''
FINGERPRINT=hashlib.sha256((POLICY+'\n'+RULE).encode('utf8')).hexdigest()

def validate_binding(job,quantity):
    p,v=job.get('payload',{}),job.get('versions',{})
    claimed=any(k in x for x in (p,v) for k in (KEY,HASH_KEY))
    sealed=isinstance(quantity,dict) and (KEY in quantity or HASH_KEY in quantity)
    if not claimed and not sealed:return False
    if (not sealed or quantity.get(KEY)!=POLICY or quantity.get(HASH_KEY)!=FINGERPRINT
            or p.get(KEY)!=POLICY or v.get(KEY)!=POLICY
            or p.get(HASH_KEY)!=FINGERPRINT or v.get(HASH_KEY)!=FINGERPRINT):
        raise ValueError('Support cast policy differs from paired fields or sealed native quantity birth')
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
    if quantity.get(KEY)!=POLICY or quantity.get(HASH_KEY)!=FINGERPRINT:
        raise ValueError('Support policy requires its sealed native quantity snapshot')
    payload[KEY]=versions[KEY]=POLICY
    payload[HASH_KEY]=versions[HASH_KEY]=FINGERPRINT

def current_version(job,versions):
    if enabled(job):versions.update({KEY:POLICY,HASH_KEY:FINGERPRINT})

def default_roles(value):
    value=deepcopy(value)
    for row in value.get('characters',[]):
        if not isinstance(row,dict):continue
        if 'outline_important' not in row:row['outline_important']=False
        if 'role_tier' in row:continue
        if row.get('lead_role') in ('male_lead','female_lead'):row['role_tier']='LEAD'
        elif row.get('outline_important') is True:row['role_tier']='IMPORTANT'
        else:row['role_tier']='ORDINARY'
    return value

def support_design(job,row,use):
    return (enabled(job) and row.get('role_tier') in ('IMPORTANT','ORDINARY')
        and use.get('reason_kind') in ('BASE','USER_PHASE_DESIGN','USER_DESIGN'))

def rewrite_official_rule(text):
    """Upgrade only a caller-recognized official body, never custom Skill prose."""
    lines=[]
    for line in text.splitlines():
        if line.startswith('- 男女主和重要配角各有**一份**独立脸部基图描述'):
            line='- 仅需图的男女主和重要配角各有一份独立脸部基图描述，供生图环节使用。任何级别只要本次完整原生全剧证据为 VOICE_ONLY，就只保留声源人物，不设计脸部、身体图或 LOOK；此免图分支优先于一般服装及脸图数量。'
        elif line.startswith('生图：男女主和重要配角先做脸部基图'):
            line=line.replace('生图：男女主和重要配角先做脸部基图','生图：仅需图的男女主和重要配角先做脸部基图').replace('普通配角直接按','需图的普通配角直接按')+' 全剧 VOICE_ONLY 保留实际人物声源但不安排服装、图片或图像引用；不能因一般生图步骤补造脸部或 LOOK。'
        elif line.startswith('- `major_support`：'):
            line='- `major_support`：仅原稿人物资料或用户明确指定的重要配角；AI不得仅按剧情作用、出场数量或一次关键行为自动晋级。'
        elif line.startswith('- `minor_support`：'):
            line='- `minor_support`：其余所有可明确归属的说话角色默认普通配角，包括只说一句、只出现一次的有名或无名角色。'
        elif line.startswith('- `extra`：'):
            line='- `extra`：仅无可明确归属实体的背景群体或非人物声源；不得以一次发言、无名或低频排除可归属说话角色。'
        elif line.startswith('剧情作用优先，出现集数仅辅助'):
            line='全部可明确归属的说话角色均登记；别名、OS、VO依据原稿归并同一实体。保留明确的主角和重要配角，其余按本次冻结分级策略处理；不得按出场数量自动晋级或筛掉。人物身份、原稿和引用校验继续保留。'
        elif line.startswith('每套造型保留逻辑 ID'):
            line+=' 普通及重要配角的衣料、颜色、剪裁和时代身份细节可作 design_suggestion，无需虚构逐项衣着证据；其人物来源和原稿明确衣着约束必须保留。'
        lines.append(line)
    return '\n'.join(lines)
