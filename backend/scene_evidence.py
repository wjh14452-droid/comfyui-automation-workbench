"""Shared, source-bound evidence for scene requests, catalog checks and re-binding."""
import re
from functools import lru_cache

from .missing_look import definition

DISGUISE_RULE = (
    '本人在动作中明确扮成另一身份时，造型归扮演者，沿用本人的身份、声音与已有同款。'
    '只被模仿的人、旁观者、计划、引语、否认或拟态动作不能作为本人乔装证据。'
    '完整变形按已确认的同源身体形态切换，局部变化只记录状态。'
)
BACKGROUND_RULE = (
    '独立闪回或梦境只写了实际拍摄的动作、未交代具体地点时，仍需本段专用的背景参考。'
    '有本段证据对应的LOCATION则复用；没有时用added建立仅限该段的独立LOCATION，以动作和时间层中性命名。'
    '只引用该段原稿，description写明地点未指明。构图与布景仅列在design_suggestions，'
    '不用猜测建筑、内外景、归属或地名，不从当前现实场景借用地点。'
    '不能确认与某个已知地点相同，本身不构成unresolved。仅口述或屏幕内容仍按原规则。'
)
RETURN_RULE = (
    '明确回到本集先前的现实场景时，return_to填写本集该场scene_id。'
    '首场、跨集接戏、普通转场或本集没有对应前场时return_to=null。'
)

_MASK = re.compile(r'假扮|乔装|易容|伪装|扮作|扮做|扮成|冒充|化[妆装][成为]|'
                   r'\b(?:disguis(?:e[ds]?|ing)|impersonat(?:e[ds]?|ing|ion)|pos(?:e[sd]?|ing) as)\b',re.I)
_ZH = r'(?:假扮(?:成|为)?|(?:乔装|易容|伪装|化[妆装])(?:成|为)|扮作|扮做|扮成|冒充)'
_UNCERTAIN = re.compile(r'[?？]|计划|打算|假如|准备|试图|并未|并非|没有|声称|传言|据说|以为|误以为|似乎|想象|'
                       r'的(?:传闻|猜想|可能|念头|想法|谣言)|\b(?:if|not|never|might|may|could|would|plans?|intends?|rumou?rs?)\b',re.I)
_QUOTED = re.compile(r'“[^”]*”|「[^」]*」|"[^"\n]*"|‘[^’]*’')
_ROLE = r"[\w·\-’' ]{1,36}?"

def mark_disguise(look,actor,role):
    """The issued actor/action supplies provenance, never a free-text role guess."""
    trigger=actor+'乔装为'+role
    fields=look['definition']
    usage=fields.get('usage_rules') or {}
    if not isinstance(usage,dict):return
    fields['usage_rules']={**usage,'special_trigger':trigger}


def disguise_design(look):
    d=definition(look)
    rule=d.get('usage_rules')
    return any(_MASK.search(str(s or '')) for s in (
        look.get('name'),d.get('description'),d.get('wardrobe_base'),
        rule.get('special_trigger') if isinstance(rule,dict) else None))

@lru_cache(maxsize=512)
def _performer(names):
    # English names must end at a word boundary even in a Chinese sentence.
    who=r'(?<![a-z])(?:'+'|'.join(map(re.escape,names))+r')(?![a-z])'
    return re.compile(
        r'^\s*[△▲※◆]?\s*(?:'
        +_ZH+r'\s*(?P<before>'+_ROLE+r')的\s*'+who+
        '|'+who+r'\s*(?:已经|仍然|仍|正|继续|再次|已)?'+_ZH+r'\s*(?P<after>'+_ROLE+r')(?=[，、,。;；!！\n]|$)'
        '|'+who+r'\s*,?\s*(?:(?:is |was )?disguised as|(?:disguises?|disguised) (?:herself|himself|themselves) as|'
        r'impersonat(?:es?|ed|ing)|pos(?:es?|ed|ing) as)\s+(?P<english>[a-z][a-z ’\x27-]{0,40})(?=[,.!;]|$))',re.I)

def disguise_role(person,text):
    """Return a role only for a directly named performer in an affirmative action."""
    from .catalog_scope_evidence import _person_names
    text=str(text or '')
    if not _MASK.search(text):return None
    names=tuple(sorted((n for n in _person_names(person) if len(n)>=2),key=lambda n:(-len(n),n)))
    if not names:return None
    for clause in re.split(r'(?<=[。！？；\n.!?;])',_QUOTED.sub(' ',text)):
        if _UNCERTAIN.search(clause):continue
        match=_performer(names).match(clause)
        if match:
            role=next(v for v in match.groups() if v).strip()
            if match['after']:
                role=re.split(r'(?<=.)(?:走进|走入|进入|推门|进门|冲进|来到|向前|转身|抬头|回头|低头|站在|坐在|跑出|离开|露出|出现|正要)',role,1)[0]
            elif match['english']:
                role=re.split(r'\s+(?:and|then|walks?|enters?|steps?|opens?|turns?|moves?|leaves?|runs?|stands?|sits?)\b',role,1,flags=re.I)[0]
            if role and not role.startswith(('的','了')):return role
    return None

def performers(people,text):
    """Offer the event to its performer. A shared alias is not an assignment."""
    if not _MASK.search(text):return {}
    roles={p['asset_id']:role for p in people if (role:=disguise_role(p,text))}
    return roles if len(roles)==1 else {}

def source_scene_reasons(person,refs,blocks,historical):
    """The same evidence list is projected to the model and checked at publication."""
    from .catalog_wardrobe import _HISTORICAL_IMAGE
    from .wardrobe_evidence import wearing
    reasons={}
    for ref in refs:
        eid,pid=ref.split(':',1)
        row=blocks.get(eid,{}).get(pid) or {}
        if row.get('analysis_only') or row.get('uncertain'):continue
        kind=row.get('kind')
        text=row.get('text') or ''
        marked=bool(_HISTORICAL_IMAGE.search(text))
        if kind=='scene' and marked:
            reasons[ref]='historical'
        elif kind=='action':
            if disguise_role(person,text):reasons[ref]='performer'
            elif ref in historical or marked:reasons[ref]='historical'
            elif wearing(text):reasons[ref]='wearing'
    return reasons

def normalize_returns(eid,scenes,writable=None):
    """An optional link may only point back to an earlier real scene of this episode."""
    audit=[]
    earlier={}
    for row in scenes:
        if not isinstance(row,dict):continue
        sid=row.get('scene_id')
        if not isinstance(sid,str):continue
        link=row.get('return_to')
        real=str(row.get('time_layer') or 'PRESENT').strip().upper() in ('PRESENT','REALITY','现实')
        if (link is not None and (writable is None or sid in writable)
                and (not real or not isinstance(link,str) or link not in earlier or link==sid)):
            row['return_to']=None
            audit.append(dict(operation='clear_invalid_return',episode_id=eid,scene_id=sid,previous=link))
        if real:earlier[sid]=row
    return audit

# The layer, not a generated location label, controls eligibility. A named
# space, an insert on a device, or a witness's recollection cannot be turned
# into an isolated studio backdrop by the absence of a location ID.
_MEMORY = re.compile(r'闪回|回忆(?:开始|画面|片段|中)|往事浮现|切入回忆|梦境|梦中|入梦|梦里|'
                     r'\b(?:flashback|dream(?: sequence)?|in (?:a |the )?memory)\b',re.I)
_BOUNDARY = re.compile(r'^(?:插入|进入|切入|一段|开始|结束|画面切至|画面切到)?'
                       r'(?:往事浮现|回忆|闪回|梦境|梦中|入梦|梦里|flashback|dream(?: sequence)?)'
                       r'(?:开始|结束|画面|片段|中| begins?| starts?| ends?)?$|^end (?:of )?(?:flashback|dream)$',re.I)
_DISPLAY = re.compile(r'手机|屏幕|显示屏|录像|监控|电视画面|口述|讲述|谈起|转述|照片|仅听到|'
                      r'\b(?:screen|display|footage|recording|photo|recounts?|video|monitor|tells?)\b',re.I)
_SPACE = re.compile(
    r'内景|外景|室内|室外|门口|门外|窗外|身处|位于|走进|走入|来到|回到|进入[^梦回闪]|'
    r'(?:在|于|从|向)[^，。！？；\n]{0,18}(?:中|内|外|里|上|下|旁|间|前|后|边|口|处)|'
    r'卧室|客厅|房间|书房|病房|大厅|厨房|大殿|宫殿|城堡|办公室|教室|医院|酒店|街道|走廊|天台|'
    r'训练场|操场|广场|庭院|院子|花园|公园|山林|树林|森林|草地|山顶|山谷|湖边|海边|河边|'
    r'\b(?:int|ext|inside|outside|in|at|into|from|on|near|beside|by|across|through|room|hall|forest|street|park|castle)\b',re.I)
_NEUTRAL = re.compile(r'闪回背景|回忆背景|梦境背景|地点未明|地点未指明|未指明地点|地点不详|未明确地点|'
                      r'\b(?:unspecified|unidentified|unknown) (?:place|location|background)\b|(?:flashback|dream) backdrop',re.I)

def neutral_location(asset):
    return asset.get('asset_type')=='LOCATION' and bool(_NEUTRAL.search(str(asset.get('name') or '')))

_CARRIER=re.compile(r'手机(?:屏幕|屏)|LED\s*屏|屏幕|显示屏|电视画面|录像|监控(?:画面)?|screen|display|footage',re.I)
_INSERT=re.compile(r'仅|只|画面切到|画面仅|screen only|only .* display',re.I)

def screen_refs(target,text):
    """An explicit, cited visual carrier is the only exception with no physical place."""
    label=target.get('target_ref') or ''
    return [ref for ref in target['source_evidence_ids']
            if (fact:=str(text.get(ref,{}).get('text') or '')) and _CARRIER.search(fact)
            and (_CARRIER.search(label) or (not label and _INSERT.search(fact)))]

def isolated_background(scene,target,by_pid,locations):
    from .catalog_scope_evidence import physical_key,_location_names
    from .catalog_task_contract import look_evidence
    layer=scene.get('time_layer')
    if layer not in ('FLASHBACK','DREAM') or len(scene.get('location_refs') or ())>1:return None
    eid=target['episode_id']
    confirmed=False
    actions=[]
    labels=[]
    for pid in scene.get('source_paragraph_ids') or ():
        b=by_pid.get(pid) or {}
        if not b or b.get('uncertain') or b.get('analysis_only'):return None
        if b.get('kind') in ('dialogue','blank'):continue
        text=str(b.get('text') or '').strip(' △▲※◆【】[]（）()\t\r\n。！.!')
        if not text:continue
        if _DISPLAY.search(text):return None
        if _MEMORY.search(text):confirmed=True
        if _BOUNDARY.fullmatch(text):continue
        if b.get('kind')!='action' or _SPACE.search(text):return None
        if re.search(r'\w',text):
            actions.append(eid+':'+pid)
            labels.append(physical_key(text))
    if not confirmed or not actions:return None
    # A secondary-space claim alone is not evidence for a new main location.
    if target.get('unconfirmed_location_ref') and target.get('current_location_refs'):return None
    present=set(target['allowed_evidence_ids'])
    shared=[]
    for loc in locations:
        if neutral_location(loc):
            if look_evidence(loc).intersection(actions):shared.append(loc['asset_id'])
            continue
        if (look_evidence(loc)&present or
                any(len(name)>=2 and name in line for name in _location_names(loc) for line in labels)):
            return None
    if len(shared)>1:return None
    anchors=[r for r in actions if r in target['source_evidence_ids']] or actions[:1]
    return dict(layer=layer,action_refs=anchors,existing_ids=shared)

def bind_background(scene,decision,assets):
    """Only a reviewed single-space memory authorizes moving its visible cast."""
    layer=decision.get('isolated_background')
    ids=decision.get('asset_ids') or []
    if (layer not in ('FLASHBACK','DREAM') or layer!=scene.get('time_layer')
            or decision.get('source_end_id')!=scene.get('source_end_id')
            or decision.get('outcome') not in ('added','reuse') or len(ids)!=1
            or not neutral_location(assets.get(ids[0],{}))):
        return False
    eid=decision['episode_id']
    proof={a.get('source_ref') for a in decision.get('evidence',())}
    refs=[pid for pid in scene.get('source_paragraph_ids',()) if eid+':'+pid in proof]
    if not refs:return False
    scene.update(location_refs=list(ids),place=assets[ids[0]]['name'],
                 location_evidence=[dict(location_ref=ids[0],source_evidence_ids=refs)])
    for row in scene.get('people',()):
        if row.get('presence_type')=='visible':
            row['location_refs']=list(ids)
    return True
