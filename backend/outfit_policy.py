"""Shared classification, independent of planning, storage and model providers."""
import re

from .missing_look import definition
from .outfit_selection_rules import SOURCE_SCENE_LOOK

STAGES = ('EARLY', 'MIDDLE', 'LATE')
DAILY_SLOTS = frozenset('DAILY_'+stage for stage in STAGES)
SCRIPT_WARDROBE = 'R52_SCRIPT_WARDROBE_V1'
LEAD_ROLES = ('male_lead','female_lead')
TOTAL_LIMITS = {'IMPORTANT':3, 'ORDINARY':2}


def wardrobe_tier(person):
    fields=definition(person)
    if fields.get('lead_role') in LEAD_ROLES:
        return 'LEAD'
    return 'IMPORTANT' if fields.get('role_tier') in ('IMPORTANT','LEAD') else 'ORDINARY'


def inventory(catalog, owners=None, *, with_designs=False):
    """Count LOOK IDs, never the model's estimate, even for legacy/scene-only rows."""
    result={}
    for person in catalog:
        aid=person.get('asset_id')
        if person.get('asset_type')!='CHARACTER' or owners is not None and aid not in owners:
            continue
        tier=wardrobe_tier(person)
        result[aid]={'tier':tier,'total_limit':TOTAL_LIMITS.get(tier),'look_ids':[]}
    for asset in catalog:
        entry=result.get(asset.get('parent_asset_id'))
        if entry and asset.get('asset_type')=='LOOK' and asset['asset_id'] not in entry['look_ids']:
            entry['look_ids'].append(asset['asset_id'])
            if with_designs:
                fields=definition(asset)
                # The same compact visual description is used when deciding
                # whether to reuse a picture at either planning stage.
                details={k:fields[k] for k in ('daily_story_stage','daily_phase_start_episode','look_slot',
                                               'wardrobe_base','color') if fields.get(k)}
                entry.setdefault('designs',{})[asset['asset_id']]={'name':asset.get('name'),**details}
    for entry in result.values():
        limit=entry['total_limit']
        entry['remaining']=None if limit is None else max(0,limit-len(entry['look_ids']))
    return result


def design_key(look):
    """Only identical substantive designs, with age and colour intact, are interchangeable."""
    fields=definition(look)
    def clean(key):
        text=str(fields.get(key) or '').casefold()
        return re.sub(r'[\W_]+','',re.sub(r'^(?:设计建议|设计|design suggestion)\s*[:：]\s*','',text))
    base=clean('wardrobe_base')
    if len(base)<3 or base in ('日常装','普通服装','基础服装','普通便装','casualoutfit'):
        return None
    return base,clean('color'),clean('visual_age'),clean('visual_stage')


# These cues select evidence for the planning model. They never determine who
# owns a garment from speech, or treat a held item as a change of clothes.
WEARING = re.compile(
    r'身穿|身披|穿着|穿上|穿回|换上|改穿|裹着|套着|系着|披着|身着|一袭|一身[^，。！？；\n]{0,12}(?:服|衣|裙|袍|衫|裤|装|袄|外套|马甲)|(?<![拿端托捧抱提拎推举握拉背])着装(?!满|有)|破衣烂衫|'
    r'换好(?:了)?[^，。！？；\n]{0,10}(?:服|衣|裙|袍|衫|裤|装|袄|外套|马甲)|'
    r'穿(?:了|一件|一条|一套|的是|的)?[^，。！？；\n]{0,12}(?:服|衣|裙|袍|衫|裤|装|袄|外套|马甲)|'
    r'\b(?:wear(?:s|ing)?|wore|worn|dressed in|clad in|changes? into|puts? on|in (?:an?|his|her|the) (?:\w+ ){0,3}(?:suit|coat|dress|robe|uniform|jacket|gown))\b',re.I)
STATE_ONLY = re.compile(
    r'脱下|脱去|脱掉|解下|取下|摘下|摘掉|脱了|脱外套|脱去外层|内搭|卷起袖|挽起袖|'
    r'湿透|打湿|淋湿|污渍|沾满|褶皱|弄脏|积尘|沾灰|沾血|沾上|'
    r'\b(?:removes?|takes? off|took off|without (?:her|his|the)|unbuttons?|stained|soaked|dusty|wrinkled)\b',re.I)
DISTINCT = re.compile(r'另一[袭身件套条]|不同款|新做|另换|换了款|全新|(?:another|different|brand new)\s+(?:\w+\s*){1,3}',re.I)


def state_change(text):
    return bool(STATE_ONLY.search(text) and not WEARING.search(text) and not DISTINCT.search(text))
EVENT_LOOKS = {
    'SPECIAL_WEDDING': ('婚纱 / 婚礼装', re.compile(r'婚纱|婚服|婚礼|新娘|新郎|花童(?:礼服|装|裙装)|\b(?:wedding|bridal|bride|groom|flower[- ]girl (?:dress|gown)|ring[- ]bearer (?:suit|outfit))\b', re.I)),
    'SPECIAL_BANQUET': ('宴会装', re.compile(r'宴会|晚宴|酒宴|酒会|舞会|庆功宴|订婚(?:宴|典礼|礼服)|晚礼服|\b(?:banquet|gala|formal dance|evening gown|dinner party)\b', re.I)),
    'SPECIAL_SLEEPWEAR': ('睡衣', re.compile(r'睡衣|睡袍|睡裙|睡服|\b(?:p[ay]jamas?|nightgown|nightdress|sleepwear|nightshirt)\b', re.I)),
    'SPECIAL_GRADUATION': ('毕业礼服', re.compile(
        r'毕业礼服|毕业袍|学位[服袍]|学[士位]服|硕士服|博士服|\b(?:academic regalia|graduation (?:gown|robe|outfit))\b', re.I)),
    'SPECIAL_HOSPITAL': ('病号服', re.compile(
        r'病号服|病服|病员服|病人服|患者服|\b(?:hospital gown|patient (?:gown|uniform))\b', re.I)),
}


# Only the staging pass can establish a sole suggested base. The field is
# derived locally and survives freezing, scene validation and receipt replay.
BASE_CONTEXT = 'verified_base_context'
BASE_SUGGESTIONS = ('SPECIAL_SLEEPWEAR','SPECIAL_HOSPITAL')


def explicit_trigger(fields):
    usage=fields.get('usage_rules') or {}
    trigger=str(usage.get('special_trigger') or '').strip() if isinstance(usage,dict) else ''
    return '' if re.fullmatch(r'无|无特殊触发|none|n/a|not applicable|no special trigger',trigger,re.I) else trigger


def event_slot(look):
    if look.get('asset_type') != 'LOOK':
        return None
    fields = definition(look)
    slot = str(fields.get('look_slot') or '').upper()
    if slot in EVENT_LOOKS:
        return slot
    label = ' '.join(str(value or '') for value in (slot, fields.get('look_kind'), look.get('name'))).replace('_', ' ')
    garment = str(fields.get('wardrobe_base') or '')
    if re.search(r'订婚礼服|订婚宴礼服|晚礼服|\bevening gown\b', label+' '+garment, re.I):
        return 'SPECIAL_BANQUET'
    if (slot=='LOOK_A' and fields.get('description_origin')=='design_suggestion'
            and not explicit_trigger(fields) and fields.get(BASE_CONTEXT) in BASE_SUGGESTIONS
            and EVENT_LOOKS[fields[BASE_CONTEXT]][1].search(label+' '+garment)
            and not any(EVENT_LOOKS[key][1].search(label+' '+garment)
                        for key in ('SPECIAL_WEDDING','SPECIAL_BANQUET','SPECIAL_GRADUATION'))):
        return None
    # Explicit daily stages still cannot smuggle a real event garment into
    # the three daily slots. Inspect the garment, never a later change note.
    if slot in DAILY_SLOTS or slot==SOURCE_SCENE_LOOK:
        garment_slot=next((k for k,(_,pattern) in EVENT_LOOKS.items() if pattern.search(garment)),None)
        if garment_slot:return garment_slot
    for key in ('SPECIAL_GRADUATION','SPECIAL_HOSPITAL'):
        if EVENT_LOOKS[key][1].search(garment):
            return key
    return next((key for key, (_, words) in EVENT_LOOKS.items() if words.search(label)), None)


def special(look):
    if event_slot(look):
        return True
    fields=definition(look)
    if fields.get('look_slot')==SOURCE_SCENE_LOOK:
        return True
    trigger='' if fields.get('look_slot') in DAILY_SLOTS else explicit_trigger(fields)
    s=' '.join(str(fields.get(key) or '') for key in ('look_slot','look_kind'))+' '+trigger
    return bool(re.search(r'SPECIAL|婚礼|婚纱|宴会|毕业礼|病号服|浴袍|wedding|banquet|formal.gown|graduation|coronation|\bdisguise\b',s,re.I))
