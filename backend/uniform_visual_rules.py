"""Shared directions for visual markings on people, gear and props."""
import re
import hashlib
from pathlib import Path
from functools import lru_cache
from .service_scene_context import image_scenes, shot_facts, scene_headings

# Share the same occupational vocabulary across catalogue, image and shot resolution.
# A bare guard is deliberately ambiguous. Venue context, the period and the employer decide.
_DUTY_ZH = (r'保安|安保|警方|公安(?:人员|人員|民警|干警)|警察|警[官员員長长探衛卫]|刑警|'
            r'[民辅輔交武特女狱獄干幹巡]警|巡[逻邏]警(?:员|員)?|经侦|經偵|门卫|門衛|治安员|治安員|'
            r'(?:场地|场馆|会场|酒店|商场|校园|学校|大楼|小区|车站|展馆|机场|门口|门岗|医院)(?:的)?(?:护卫|守卫|護衛|守衛)')
_DUTY_EN = (r'\b(?:police(?:man|woman|men|women)?|patrol (?:officers?|constables?)|'
            r'security[- ](?:guards?|staff|personnel|teams?|details?|officers?|chief|lead)|'
            r'(?:venue|hotel|site|school|mall|building|gate|hospital) guards?|detectives?)\b')
_DUTY_ROLE = re.compile(_DUTY_ZH+'|'+_DUTY_EN,re.I)
_CIVILIAN_ROLE = re.compile(_DUTY_ROLE.pattern+r'|保[镖鏢]|\bbody[- ]?guards?\b',re.I)
_UNIFORM_ROLE = re.compile(
    r'保[镖鏢安]|警察|警官|警[员員衛卫]|[民辅輔交武特女]警|公安|安保(?:人员|人員|员|員|队|隊)|'
    r'守[卫衛門门]|军人|軍人|士兵|侍[卫衛]|护卫|護衛|卫兵|近卫|护城卫|巡卫|城卫|卫队|禁军|巡捕|捕快|衙役|治安官|骑士|巡逻官'
    r'|\b(?:body[- ]?guards?|police(?:man|woman|men|women)?|uniformed officers?|'
    r'security (?:guards?|staff|personnel|teams?|details?)|guards?|soldiers?|military|constables?|sheriffs?|watchmen|watchman|knights?|city watch|royal sentries)\b',
    re.I,
)
_MARKABLE_PROP = re.compile(
    r'公文|文书|证件|證件|执照|许可证|身份证|护照|工作证|通行证|印章|官印|公章|盖章|印玺|'
    r'牌匾|门牌|标牌|路牌|铭牌|告示牌|诏书|圣旨|文牒|逮捕令|搜查令|国徽|政府徽记|政府徽标'
    r'|\b(?:documents?|paperwork|credentials?|(?:id|identity)[- ]cards?|passports?|certificates?|licen[cs]es?|'
    r'warrants?|decrees?|placards?|signage|signboards?|nameplates?|doorplates?|'
    r'(?:door|street|road|office|government|public|wall|posted|hanging|wooden|metal) signs?|'
    r'(?:a|the|this|that) sign(?!\s+(?:of|that)\b)|'
    r'(?:official|government|agency|imperial|royal|wax|rubber|ink) (?:seals?|stamps?)|'
    r'seal impressions?|stamp pads?|national (?:emblems?|coats? of arms)|'
    r'(?:government|government[- ]agency|state) (?:emblems?|insignia|logos?))\b',
    re.I,
)


# This applies to people on camera, including unnamed modern security extras.
_NONLOCAL_OR_PERIOD = re.compile(
    r'古代|古装|古裝|古风|古風|皇宫|皇宮|王朝|朝代|先秦|[秦汉漢隋唐宋元明清]朝|民国|民國|'
    r'前现代|中世纪|中世紀|未来时代|反乌托邦|架空古|海外|境外|美国|美國|英国|英國|'
    r'法国|法國|日本|韩国|韓國|伦敦|倫敦|纽约|紐約|巴黎|洛杉矶|洛杉磯|'
    r'\b(?:ancient|imperial|medieval|historical|pre[- ]modern|feudal|Victorian|'
    r'early-20th-century|Republican-era|overseas|London|New York|Paris|Tokyo|'
    r'United States|United Kingdom|France)\b',
    re.I,
)
_DISGUISE_LOOK = re.compile(r'便衣|伪装|偽裝|乔装|喬裝|化装|'
                            r'\b(?:undercover|plainclothes|plain clothes|disguise[d]?|off[- ]duty)\b', re.I)

_DUTY_VEHICLE = re.compile(
    r'警车|警車|警用(?:车辆|車輛|面包车|车|車)|'
    r'\b(?:(an?)\s+)?(?:police|patrol|law[- ]enforcement)[- ](cruisers?|cars?|vehicles?|vans?|suvs?|trucks?|wagons?)\b',
    re.I,
)
_LOCKED_VISUAL_TEXT = re.compile(r'(<d\b[^>]*>.*?</d>|“[^”]*”|「[^」]*」|"[^"\r\n]*")', re.I | re.S)
_AUDIBLE_VEHICLE = re.compile(
    r'只听|只闻|警笛|\.\s*Only audible|\b(?:the )?(?:roar|sound|siren|horn|engine noise) of\b|'
    r'\b(?:heard|audible|sounds? of|listening to)\b', re.I,
)
UNMARKED_VEHICLE = ('Vehicle appearance: Keep the same vehicle with a plain, unlettered hood, doors and body panels. '
                    'Retain its scripted lights, siren and motion and any locked on-object writing.')
NAVY_PLAIN = ('Show a smooth cap front, chest and sleeves in uninterrupted plain fabric, with flat shoulder seams. '
              'Use identical matte navy cloth from collar to cuffs. Keep both pocket flaps the same solid navy, '
              'with small matching buttons and an uninterrupted shoulder line in every view.')

NAVY_GARMENTS = (
    'a solid dark navy curved-brim baseball cap, a matching button-front long-sleeved shirt with a flat collar '
    'and two buttoned chest flap pockets, matching dark navy cargo trousers, a plain black belt with small '
    'unmarked pouches, and black lace-up boots'
)
NAVY_IMAGE = (
    'For the assigned look, show ' + NAVY_GARMENTS + '. ' + NAVY_PLAIN +
    ' Keep the person, age, facial identity and body from the locked asset design. '
    'This clothing takes precedence over a conflicting older service outfit.'
)
NAVY_SHOT_PREFIX = 'Dark navy workwear for '
NAVY_REFERENCE_FILE = 'modern-cn-duty-wardrobe.png'
_NAVY_FILE = Path(__file__).with_name('policies') / NAVY_REFERENCE_FILE
NAVY_REFERENCE_SHA256 = hashlib.sha256(_NAVY_FILE.read_bytes()).hexdigest() if _NAVY_FILE.is_file() else None
NAVY_PERSON_USE = (
    'Use the attached approved image as the identity reference. Preserve the person’s facial features, '
    'age, complexion, hair and build. Dress them in the plain dark navy outfit specified above, '
    'including the curved-brim cap. Show one head-to-toe front view including the boots.')
# Read-only marker for unsent requests queued by the previous version.
_LEGACY_PAIRED_USE = (
    'Use image 1 only for the person, keeping their own face, age, hair, complexion and build. '
    'Use the front, side and back in image 2 only for garment construction, including the cap, '
    'shirt, flat shoulder seam, two chest pockets, belt, trousers and boots. '
    'Show the person from image 1 wearing that full outfit, head to toe, in a single front view.')
NAVY_REFERENCE_USE = (
    'Use the attached three-view image as the garment reference. Reproduce the cap, shirt, trousers, belt, pouches '
    'and boots. Depict only the person specified by the locked design, with their own face and body. The three views '
    'show one sample garment design.'
)

CIVILIAN = ('Dress each present-day security guard, bodyguard and police officer in a plain black tailored civilian suit '
            'with a lapel jacket and matching trousers. If a plain Zhongshan suit is already assigned to that person, '
            'use its stand collar, button front and matching trousers instead. Keep that one outfit across shots. '
            'Show the head uncovered and the chest, shoulders and sleeves in plain fabric. '
            'Keep clothing and headwear free of badges, patches, agency lettering and real or imitation state emblems. '
            'This outfit overrides any service uniform or insignia in reference images or shot descriptions; '
            'preserve each face, role and action.')
# The image renderer identifies occupations; the video renderer stages their visible clothes.
CIVILIAN_VIDEO = ('Keep the assigned protection, search or escort personnel in their established positions. '
                  'Their hair is uncovered. Show plain black business suits with open notch-lapel jackets, '
                  'white shirt collars and matching black trousers. If a person already has a plain Zhongshan suit, '
                  'keep its stand collar, button front and matching trousers throughout. '
                  'The chest, shoulders and sleeves are uninterrupted plain fabric.')
CIVILIAN_SHOT_DIRECTION = ('In every shot showing these people, attach the selected civilian outfit directly '
                           'to its visible binding or to the already established background group, beside its action. '
                           'Use the binding or its story function such as the search team or the escort in visual prose. '
                           'Write concrete visible garments in that shot. Do not copy a list of occupation names or '
                           'prohibited insignia into the shot. Keep original roles, positions, actions and exact dialogue.')
def _definition(asset):
    fields = (asset or {}).get('definition')
    return fields if isinstance(fields, dict) else {}


def _role_fields(asset):
    item = asset or {}
    design = _definition(item)
    aliases = design.get('aliases')

    # Some named staff have an explicit job as an appositive in the
    # character record rather than in the display name. Never classify a
    # relative, employer or eyewitness from incidental mentions.
    primary = re.match(
        r'^(?:[\w·]{1,15}的)?(?:私人|贴身|随行)?(?:保镖队长|保镖|安保队长|警官|警察)(?=$|[，。；、,;])'
        r'|^(?:[\w .\-]{1,35}[’\x27]s )?(?:head bodyguard|bodyguard|security chief|police officer)(?=$|[.,;])',
        str(design.get('description') or '').strip(), re.I
    ) if item.get('asset_type')=='CHARACTER' else None
    return [item.get('name'), design.get('source_name'), design.get('occupation'), design.get('role'), primary[0] if primary else None,
            *(aliases if isinstance(aliases, list) else [])]


def _has_duty_role(text):
    return isinstance(text, str) and bool(_DUTY_ROLE.search(text))


def _is_duty_role(asset):
    if not asset or asset.get('asset_type') not in ('CHARACTER', 'LOOK', 'GROUP'):
        return False
    return any(_has_duty_role(value) and not re.search(
        r'(?:的(?:父母|儿子|女儿|妻子|丈夫|家属|亲属|朋友)|\b(?:wife|husband|mother|father|family) of\b)', value, re.I)
        for value in _role_fields(asset))


def _setting_facts(asset):
    design = _definition(asset)
    setting = design.get('setting_context')
    return [setting.get('description') if isinstance(setting, dict) and setting.get('evidence_paragraph_ids') else None,
            (asset or {}).get('name'), design.get('wardrobe_base')]


# Language, names and market are never evidence of the country or period.
_FANTASY = re.compile(
    r'魔法|魔幻|奇幻|西幻|玄幻|仙侠|修仙|神魔|异世界|魔界|精灵王|兽人|狼族王|狼王宫|狼人|龙族|巫师国度|神话世界|亚特兰蒂斯|海王圣殿|'
    r'\b(?:fantasy|magic(?:al)?|wizard(?:ing|s)?|sorcerers?|elven|faerie|Atlantis|Atlantean|wolf kingdom|enchanted|sea king)\b',re.I)
_HISTORICAL = re.compile(
    r'古代|古装|古裝|古风|古風|古时|古国|古城王宫|封建时代|先秦|[秦汉漢隋唐宋元明清]朝|民国|民國|前现代|中世纪|中世紀|架空古|'
    r'(?<!\d)(?:1[0-9]{3}|[1-9]\d{2})\s*年|(?<!\d)(?:1[0-9]|20)\s*世[纪紀]|'
    r'(?:上个?|上個|十九|二十|一九|二〇)\s*世[纪紀]|一[八九][〇零○一二三四五六七八九]{2}\s*年|'
    r'(?<![0-9一二])(?:[三四五六七八九][十零〇]|[3-9]0)\s*年代|'
    r'\b(?:ancient(?=\s+(?:era|times|civilization|court|world|China|Greece|Rome|Egypt|kingdom|empire))|medieval|historical|pre[- ]modern|feudal|Victorian|Republican-era|1[0-9]{3}s?|(?:1[0-9]|20)th[ -]century)\b',re.I)
_FUTURE = re.compile(r'科幻|未来世界|未来时代|星际|反乌托邦|赛博朋克|\b(?:futuristic|cyberpunk|science fiction|sci-fi|interstellar|dystopian)\b',re.I)
_MODERN = re.compile(r'当代|现代|現代|当今|(?<!\d)20[0-2][0-9]\s*年|\b(?:present[- ]day|contemporary|modern(?:-day)?)\b',re.I)
_COURT = re.compile(r'皇宫|皇宮|王宫|王宮|宫廷|王庭|禁军|侍卫|御前|皇家|王朝|朝代|\b(?:royal court|imperial court|palace guard)\b',re.I)
_DECLARED_SETTING = re.compile(
    r'^[ \t]*(?:【(?:世界观设定|故事背景|时代背景|世界观|时空设定|时代|年代)】[ \t]*[:：]?[ \t]*(?:\r?\n)?|'
    r'(?:(?:剧本|故事|世界|时空|年代)?(?:时代|年代|时空|世界观(?:设定)?|背景|背景设定|故事背景|时代背景)|'
    r'world setting|setting|era|time period)[ \t]*[:：][ \t]*)([^\n]{1,360})',re.I|re.M)
_WORLD_STYLE = {
    'fantasy': 'Use this fantasy realm\'s own watch or retinue dress. Match local tailoring, materials and rank to the court or community shown. Keep the silhouette and fastenings native to this world.',
    'period': 'Match the local period, status and duties through historically appropriate cuts, materials, closures and headwear. Use only details supported by this era.',
    'future': 'Use the established future society\'s own service dress, materials and technology level.',
    'disguise': 'Keep the exact scripted civilian or disguised appearance. Do not reveal the concealed occupation.',
    'court': 'Follow the established court and the assigned rank and duties. Match the cut, fabric and fastenings of this household.',
    'modern': 'Keep the assigned clothing unchanged throughout the shot, including when someone steps forward or turns.',
    'source': 'Keep the assigned local dress exactly as established in this story.',
}
PREVIOUS_PLAIN_SERVICE = ('For on-camera duty personnel only, keep headwear, chest, shoulders, sleeves and accessories plain, free of real or imitation insignia, emblems, flags, '
                 'political symbols, numbers and agency lettering. Preserve each role, identity, source action and any explicit disguise.')
PLAIN_SERVICE = ('Keep the existing clothing and accessories plain. Chest, shoulders and sleeves are uninterrupted blank fabric. '
                 'Keep headwear exactly as assigned, with a plain surface. Preserve the scripted action and disguise.')
WORLD_IMAGES = {key: 'Setting-specific service attire. ' + desc + ' ' + PLAIN_SERVICE +
                ' Honor the explicitly scripted disguise or civilian dress. Apply this setting over any incompatible stock uniform.'
                for key,desc in _WORLD_STYLE.items()}
WORLD_SHOT_PREFIX = 'Local service attire for '
# These strings only identify lines produced by earlier renderers, never new instructions.
_PREVIOUS_STYLES = {'modern':'Follow the established contemporary locality and employer. Distinguish private staff from public officers by their assigned job and plain local dress.', 'source':"Use the story's own local occupational dress, materials and level of technology. Leave any unstated country, service and period unspecified."}
_PRIVATE_ROLE = re.compile(
    r'保[镖鏢]|(?:贴身|私人|随行|家族|庄园|别墅|赌场|私宅|业主|随身).{0,8}(?:守卫|护卫|安保|保安)|'
    r'\b(?:body[- ]?guards?|(?:personal|private|estate|household|family|casino|villa|executive) '
    r'(?:security|guards?|escorts?|protection))\b', re.I)
_PRIVATE_IMAGE = ('Private personal protection staff. Keep the scripted civilian outfit. '
                  'Where the script leaves the clothing open, use understated civilian tailoring appropriate to the wearer, place and period. '
                  'Preserve the same face and build, with simple uninterrupted fabric and only the scripted accessories.')
WORLD_IMAGES['private'] = _PRIVATE_IMAGE

def previous_image_presets():
    # Replace exactly the saved generated wrapper even when the service style changed.
    for mode,style in _WORLD_STYLE.items():
        yield ('Setting-specific service attire. ' + _PREVIOUS_STYLES.get(mode,style) + ' ' + PREVIOUS_PLAIN_SERVICE +
               ' Honor the explicitly scripted disguise or civilian dress. Apply this setting over any incompatible stock uniform.')


def private_role(*values):
    return any(isinstance(v,str) and _PRIVATE_ROLE.search(v) and not _ROLE_RELATIVE.search(v) for v in values)


def refresh_service_lines(text):
    # Only whole, machine-owned lines. Dialogue, screen text and edited prose are opaque.
    if (PREVIOUS_PLAIN_SERVICE not in text and PROP_MARKS_AND_WRITING_EN not in text
            and not any(s in text for s in _PREVIOUS_STYLES.values())):
        return text
    def replace(m):
        line=m[0]
        if line==PROP_MARKS_AND_WRITING_EN:
            return PROP_ON_OBJECT_ONLY
        if line==PREVIOUS_PLAIN_SERVICE:
            return PLAIN_SERVICE
        for mode,old in _PREVIOUS_STYLES.items():
            if line.startswith(WORLD_SHOT_PREFIX) and line.endswith('. '+old):
                return line[:-len(old)]+_WORLD_STYLE[mode]
        return line
    return map_visual_prose(text,lambda part:re.sub(r'(?m)^[^\r\n]+',replace,part))

_ROLE_RELATIVE = re.compile(r'(?:'+_DUTY_ZH+r'|保镖|守卫|护卫|侍卫)的?(?:父母|儿子|女儿|妻子|丈夫|家属|亲属|朋友)|'
                            r'\b(?:wife|husband|mother|father|family|friend|son|daughter) of\b|\b(?:bodyguard|security guard|police officer)[’\x27]s (?:wife|husband|mother|father|family|friend|son|daughter)\b', re.I)


def _era(values):
    for value in values:
        if not isinstance(value,str):
            continue
        for code,pattern in (('future',_FUTURE),('fantasy',_FANTASY),('period',_HISTORICAL),('modern',_MODERN),('court',_COURT)):
            if pattern.search(value):
                return code
    return ''


@lru_cache(maxsize=8)
def _world_facts(preface):
    declared = tuple(_DECLARED_SETTING.findall(preface))
    if declared:
        return declared
    first = preface.lstrip().split('\n',1)[0][:180]
    if _HISTORICAL.match(first):
        return (first,)
    # A translated cast sheet can name a realm without a setting header.
    if not (_MODERN.search(preface) or _FUTURE.search(preface) or _HISTORICAL.search(preface)):
        clues = {m[0].casefold() for m in _FANTASY.finditer(preface)}
        if len(clues) >= 2:
            return ('fantasy',)
    return ()


def _declared(project):
    preface = (project.get('draft') or {}).get('analysis_materials')
    return _world_facts(preface[:7000]) if isinstance(preface,str) else ()


def _role_asset(asset):
    if not asset or asset.get('asset_type') not in ('CHARACTER','LOOK','GROUP'):
        return False
    names = _role_fields(asset) + [_definition(asset).get('character_name')]
    if any(isinstance(v,str) and _ROLE_RELATIVE.search(v) for v in names):
        return False
    return (any(has_uniform_role(v) or has_civilian_role(v) for v in names)
            or asset_needs_civilian_suit(asset))


def _context(project, asset=None, parent=None, location=None, visual=(), scene=()):
    # Binding-specific context is more reliable than a word in the synopsis.
    # A location with its own time layer outranks a series-wide setting.
    place = _setting_facts(location)
    look,actor = _setting_facts(asset),_setting_facts(parent)
    # A court is a setting, not a date. Its guards may belong to a fantasy
    # kingdom or to a contemporary royal household.
    details = [_definition(item).get('description') for item in (location,asset,parent)]
    fallback='source'
    for facts in (scene, place, [look[0],actor[0]], _declared(project), visual, details, look[1:]+actor[1:]):
        mode = _era(facts)
        if mode == 'court':
            fallback=mode
        elif mode:
            return mode
    return fallback


def domestic_modern_wardrobe(project, *setting_facts):
    """A bounded preference for contemporary domestic, Mandarin-language scenes."""
    if project.get('project_type') != 'domestic' or (project.get('source') or {}).get('dialogue_language') != 'zh':
        return False
    if any(isinstance(text,str) and _NONLOCAL_OR_PERIOD.search(text) for text in setting_facts):
        return False
    local = _era(setting_facts)
    if local == 'modern':
        return True
    declared = _declared(project)
    return not local and not any(_NONLOCAL_OR_PERIOD.search(s) for s in declared) and _era(declared) in ('','modern')


def _local_workwear(project, context, scene, location, visual, *assets):
    if context not in ('source','modern'):
        return False
    facts = (*scene, *_setting_facts(location))
    if not _era(facts):
        facts += tuple(value for asset in assets for value in _setting_facts(asset)) + tuple(visual)
    return domestic_modern_wardrobe(project, *facts)


_DATED_OBJECT = re.compile(
    r'照片|证件|档案|报纸|日历|邮票|落款|出生日期|票据|合同|书页|海报|相册|'
    r'\b(?:photo(?:graph)?s?|posters?|documents?|certificates?|calendars?|newspapers?|passports?|date of birth)\b',re.I)


def _visual_setting(values):
    # Keep the staging intact. Ignore dates on depicted objects only while
    # deriving fallback time hints from prose, never in the actual heading.
    return [part for text in values if isinstance(text,str)
            for part in re.split(r'[。！？;；\n]',mask_locked_text(text))
            if not _DATED_OBJECT.search(part)]


def _wardrobe(project, asset, parent=None, location=None, visual=(), scene=()):
    if not _role_asset(parent) and not _role_asset(asset):
        return ''
    look = ' '.join(str(x or '') for x in ((asset or {}).get('name'),_definition(asset).get('wardrobe_base')))
    if _DISGUISE_LOOK.search(look):
        return 'disguise'
    context = _context(project,asset,parent,location,visual,scene)
    if _local_workwear(project,context,scene,location,visual,asset,parent):
        # An old LOOK name such as "security uniform" cannot turn a personal escort into site staff.
        if private_role(*_role_fields(parent),*_role_fields(asset),_definition(asset).get('character_name')):
            return 'suit'
        if (_is_duty_role(asset) or _is_duty_role(parent) or
                any(re.search(r'(?:^|[（(])(?:护卫|護衛|守卫|守衛)(?:[甲乙丙丁]|队长|隊長|员|員)?(?:$|[）)（(·])', v)
                    for v in (*_role_fields(parent), *_role_fields(asset)) if isinstance(v,str))
                and re.search(r'会场|场馆|酒店|商场|学校|校园|小区|展馆|车站|机场|医院',
                              ' '.join(str(v or '') for v in (*scene,*_setting_facts(location))))):
            return 'navy'
        if asset_needs_civilian_suit(asset) or asset_needs_civilian_suit(parent):
            return 'suit'
    return context


_DATE_DIGITS = str.maketrans('〇零○一二三四五六七八九十','0001234567890')
_YEAR_OR_DECADE = re.compile(
    r'(?<!\d)(1[0-9]{3}|一[八九][〇零○一二三四五六七八九]{2})\s*(年代|年|s\b)|'
    r'(?<![\d一二])([三四五六七八九][十零〇]|[3-9]0)\s*年代', re.I)


def _period_label(facts):
    for text in facts:
        if not isinstance(text, str):
            continue
        match = _YEAR_OR_DECADE.search(text)
        if match:
            if match[3]:
                if re.search(r'十九世纪|19世纪|二十一世纪|21世纪',text):
                    return ''
                return '19' + match[3].translate(_DATE_DIGITS) + 's'
            return match[1].translate(_DATE_DIGITS) + ('' if match[2] == '年' else 's')
        if _era([text]) in ('period', 'fantasy', 'future'):
            break
    return ''


def scene_service_look(scene, rows, person, catalog, headings):
    """Protect a proven same-owner match against a conflicting continuity/default carry."""
    refs = person.get('look_refs') or ()
    if len(refs) != 1:
        return None
    owner = person.get('person_ref')
    selected = catalog.get(refs[0]) or {}
    if selected.get('parent_asset_id') != owner or not (_role_asset(catalog.get(owner)) or _role_asset(selected)):
        return None
    rule = person.get('presence_rule') or ''
    explicit = ' '.join(r.get('text') or '' for r in rows if r.get('kind') in ('action','narration'))
    if _DISGUISE_LOOK.search(rule + explicit) or re.search(
            r'穿越|仍穿|换上|身穿|穿着|换装|乔装|time travel|still wearing|changes? into', rule + explicit, re.I):
        return refs[0]
    locations = person.get('location_refs') or scene.get('location_refs') or ()
    place = _setting_facts(catalog.get(locations[0])) if len(locations)==1 else []
    facts = (*scene_headings(headings,scene.get('source_paragraph_ids') or ()), scene.get('place'), *place)
    mode = _era(facts)
    if not mode or mode == 'court':
        return None
    era = _period_label(facts)[:3] if mode == 'period' else ''

    def match(look):
        details = _setting_facts(look)
        if any(_DISGUISE_LOOK.search(t) for t in details if isinstance(t,str)):
            return None
        kind = _era(details)
        if not kind or kind == 'court':
            return None
        if mode != kind:
            return False
        other = _period_label(details)[:3]
        if era and other:
            return era == other
        return True

    compatible = match(selected)
    if compatible is None:
        return None
    owned = [look for look in catalog.values() if look.get('asset_type') == 'LOOK'
             and look.get('parent_asset_id') == owner]
    if compatible:
        # Only protect against a cross-era carry. Ordinary continuity and
        # daily-stage selection between compatible looks still apply.
        return refs[0] if any(match(look) is False for look in owned) else None
    original = _definition(selected)
    choices = [look['asset_id'] for look in owned if match(look)
               and not any(_definition(look).get(field) != original.get(field)
                           for field in ('identity_reference_mode','group_visual_policy','visual_stage','visual_age'))]
    return choices[0] if len(choices)==1 else None


def _setting_note(value):
    return ' Match local clothing of the ' + value + '.' if value.endswith('s') else ' Match local clothing of ' + value + '.'


def compatible_image_setting(wardrobe, setting):
    """An obsolete LOOK annotation must not contradict the actual scene."""
    kind = _era([setting])
    if not kind or not wardrobe:
        return True
    if wardrobe in (NAVY_IMAGE, CIVILIAN):
        return kind == 'modern'
    mode = next((k for k, v in WORLD_IMAGES.items() if v == wardrobe), '')
    return mode in ('disguise',kind) or kind == 'court' or (mode == 'private' and kind == 'modern')


def image_wardrobe(project, asset, parent=None):
    if project is None:
        # Legacy assembly callers without a project still recognize saved image drafts.
        return CIVILIAN if asset_needs_civilian_suit(asset) or asset_needs_civilian_suit(parent) else ''
    if not (_role_asset(asset) or _role_asset(parent)):
        return ''
    # A single reference may be used across time layers. Never bake one
    # conflicting uniform into all uses. The shot still has its own assignment.
    assignments = set()
    labels = set()
    for scene, location in image_scenes(project,asset or {}):
        mode = _wardrobe(project,asset,parent,location,scene=scene)
        assignments.add(mode)
        if mode == 'period':
            labels.add(_period_label((*scene,*_setting_facts(location))))
    if len(assignments) > 1:
        return WORLD_IMAGES['source']
    mode = next(iter(assignments)) if assignments else _wardrobe(project,asset,parent)
    if mode in ('modern','source') and private_role(*_role_fields(parent),*_role_fields(asset),_definition(asset).get('character_name')):
        return WORLD_IMAGES['private']
    if mode == 'navy':return NAVY_IMAGE
    if mode == 'suit':return CIVILIAN
    if mode == 'period':
        label = next(iter(labels)) if len(labels)==1 else ''
        if not label and len(labels) < 2:
            label = _period_label((*_setting_facts(asset), *_declared(project)))
        if label:
            return WORLD_IMAGES[mode] + _setting_note(label)
    return WORLD_IMAGES.get(mode,'')


def duty_shots(project, shots, bindings, catalog, source_actions, *, episode_id=None, period_labels=None):
    """Only this shot's visible bindings or an existing on-camera background role."""
    directory = {item['binding_ref']: item for item in bindings}
    workwear,world = {},{}
    for index, shot in enumerate(shots, 1):
        key = str(index)
        location = catalog.get(shot.get('scene_ref'))
        visual = [mask_locked_text(shot.get(field) or '') for field in ('description','director_plan','video_direction')]
        scene = None
        registered = False
        roles = {}
        for row in shot.get('visible_characters') or ():
            ref = row.get('binding_ref')
            item = directory.get(ref, {})
            person = catalog.get(item.get('person_ref')) or catalog.get(item.get('character_id'))
            look = catalog.get(item.get('look_ref'))
            if not (_role_asset(person) or _role_asset(look)):
                continue
            if scene is None:
                scene = shot_facts(project, episode_id, shot)
            registered = True
            mode = _wardrobe(project,look,person,location,_visual_setting(visual),scene)
            if mode:
                roles.setdefault(mode,[]).append(ref)
        if not registered:
            # A name in dialogue, a sound or an instruction to someone outside the
            # frame never authorizes the appearance of a new background actor.
            cues = [v for v in visual if v and shot_has_uniform_role({'description':v}) and not _DISGUISE_LOOK.search(v)]
            # Script ranges may straddle a cut. A siren in this shot and a patrol
            # entering in the next must not add people to the sound-only shot.
            sound_only = any(re.search(r'警笛|警铃|警报声|\bsirens?\b',v,re.I) for v in visual)
            source_cues = () if sound_only else ((source_actions or {}).get(key) or ())
            visible_duty = any(shot_has_uniform_role({'description':v},civilian=True,navy=True)
                               for v in [*visual, *source_cues])
            if not cues and not visible_duty:
                continue
            scene = shot_facts(project, episode_id, shot)
            context = _context(project,location=location,visual=_visual_setting(cues),scene=scene)
            domestic = _local_workwear(project,context,scene,location,_visual_setting(visual))
            if domestic and visible_duty:
                roles['navy']=[]
            else:
                roles[context]=[]
        if 'navy' in roles:
            workwear[key]=list(dict.fromkeys(roles.pop('navy')))
        if roles:
            world[key]={mode:list(dict.fromkeys(refs)) for mode,refs in roles.items()}
            if period_labels is not None and 'period' in roles:
                label = _period_label((*scene,*_setting_facts(location),*_declared(project)))
                if label:
                    period_labels[key] = label
    return workwear,world


def navy_shots(project, shots, bindings, catalog, source_actions, *, episode_id=None):
    return duty_shots(project,shots,bindings,catalog,source_actions,episode_id=episode_id)[0]


# Restrict conversion to a visual uniform noun. Quoted text, locked speech,
# actions and original script data are never rewritten.
_WORLD_UNIFORM = re.compile(
    r"\b(?:(?:standard|modern|contemporary|present-day|American|U\.?S\.?|dark[- ]blue|navy[- ]blue|navy|blue)\s+)*"
    r"(?:(?:NYPD|LAPD|SWAT)(?:\s+police)?|police(?:\s+officer(?:'s)?)?|security guard)\s+"
    r"(?:duty\s+)?(?:uniforms?|service caps?|duty shirts?)\b"
    r"|(?:美式|美国|现代|当代)*(?:警察制服|警服|公安制服|安保制服)",re.I)


def world_visual_prose(text, modes):
    if set(modes) == {'navy'}:
        def workwear(part):
            part=_WORLD_UNIFORM.sub('assigned plain workwear',part)
            part=re.sub(r'\ba second (<Subject \d+>)',lambda m:
                        'a second staff member with a distinct face in the same outfit as '+m[1]
                        if m[1] in part[:m.start()] else m[0],part,flags=re.I)
            return re.sub(r'\b(?:police officers?|patrol officers?|policemen|policewomen|patrolmen|policeman|policewoman|(?<=another )officer)\b',
                          lambda m: 'staff members' if m[0].lower().endswith(('s','men')) else 'staff member',part,flags=re.I)
        return map_visual_prose(text,workwear)
    if not modes or not set(modes) <= {'period','fantasy','court','future'}:
        return text
    return map_visual_prose(text,lambda part:_WORLD_UNIFORM.sub('local service uniform',part))


def world_shot_instructions(roles, subjects, period_label=''):
    rows=[]
    for mode,refs in roles.items():
        targets = [subjects[ref] for ref in refs if ref in subjects]
        if refs and not targets:
            continue
        role = ', '.join(targets) or 'the existing on-camera staff in this shot'
        style = ('Keep the assigned plain civilian suit for this private escort.' if mode=='suit'
                 else _WORLD_STYLE[mode])
        if mode in ('fantasy','court','period'):
            style += ' Preserve the era-specific layers and fastening details from the assigned wardrobe picture. Keep the headwear, chest, arms and shoulders plain and consistent with the rest of the scene.'
        if mode=='period' and re.fullmatch(r'1\d{3}s?',period_label or ''):
            style += _setting_note(period_label)
        rows.append(WORLD_SHOT_PREFIX + role + '. ' + style)
    return rows


def duty_reference_enabled(project, asset, parent, profile, *, recipe=None):
    """Same scope for base-image admission, single-image rendering and queued requests."""
    if (profile.get('mode')!='real' or asset.get('asset_type')!='LOOK'
            or not (profile.get('supports_outfit_reference') or profile.get('protocol')=='openai-images')):
        return False
    from .chibi_identity import is_chibi
    from . import assets
    from group_vehicle_asset_policy import group_look
    if group_look(asset) or assets.anonymous_crowd_look(asset) or is_chibi(asset) or is_chibi(parent or {}):
        return False
    return NAVY_IMAGE in recipe if recipe is not None else image_wardrobe(project, asset, parent)==NAVY_IMAGE


def stage_navy_reference(root):
    """Stage the approved reference as an immutable input in the media root."""
    from hashlib import sha256
    from pathlib import Path
    from tempfile import NamedTemporaryFile

    original = Path(__file__).with_name('policies') / NAVY_REFERENCE_FILE
    raw = original.read_bytes()
    if sha256(raw).hexdigest() != NAVY_REFERENCE_SHA256:
        raise ValueError('深蓝造型参考图校验失败。')
    relative = Path('media') / 'common-wardrobe' / f'{original.stem}-{NAVY_REFERENCE_SHA256[:12]}.png'
    target = root / relative
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError('固定深蓝造型参考图超出媒体目录。')
    if not target.is_file() or sha256(target.read_bytes()).hexdigest() != NAVY_REFERENCE_SHA256:
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=target.parent, suffix='.part', delete=False) as pending:
            pending.write(raw)
        temporary = Path(pending.name)
        try:
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    asset_id = 'R52_MODERN_CN_DUTY_WARDROBE'
    return {'asset_id':asset_id, 'id':asset_id, 'candidate_id':asset_id,
            'relative_path':relative.as_posix(), 'sha256':NAVY_REFERENCE_SHA256, 'provider_mode':'real'}


def navy_shot_instruction(roles):
    anyone = ', '.join(roles) or 'the on-camera search or security personnel already present in this shot'
    return (NAVY_SHOT_PREFIX + anyone + ': ' + NAVY_GARMENTS +
            '. ' + NAVY_PLAIN + ' '
            'Maintain all assigned faces, places and actions; the stated workwear takes priority over older clothes in references.')


def shows_duty_vehicle(shot):
    for field in ('description', 'director_plan', 'video_direction'):
        text = shot.get(field)
        if not isinstance(text, str):
            continue
        for clause in re.split(r'[。！？.!?;；\n]+', _LOCKED_VISUAL_TEXT.sub('', text)):
            match = _DUTY_VEHICLE.search(clause)
            if (match and not _OFF_CAMERA.search(clause)
                    and not _AUDIBLE_VEHICLE.search(clause[:match.start()])
                    and not re.match(r'\s*(?:警笛|的警笛|声|\bsirens?\b)', clause[match.end():], re.I)):
                return True
    return False


def navy_vehicle_shots(project, shots, catalog, *, episode_id=None):
    return [str(index) for index, shot in enumerate(shots, 1)
            if shows_duty_vehicle(shot) and domestic_modern_wardrobe(
                project, *shot_facts(project,episode_id,shot), *_setting_facts(catalog.get(shot.get('scene_ref'))),
                *(shot.get(key) for key in ('description', 'director_plan', 'video_direction')))]


def map_visual_prose(text, transform):
    parts = _LOCKED_VISUAL_TEXT.split(text)
    parts[::2] = [transform(part) for part in parts[::2]]
    return ''.join(parts)


def mask_locked_text(text):
    return _LOCKED_VISUAL_TEXT.sub(lambda match: ' ' * len(match[0]), text)


def unmarked_vehicle_prose(text):
    def vehicle(match):
        article, body = match.groups()
        if not body:
            return match[0]
        body = body.lower().replace('cruiser', 'car')
        if body.startswith('suv'):
            body = 'SUV' + body[3:]
        description = ('an ' if article else '') + 'unmarked ' + body
        return description[0].upper() + description[1:] if match[0][0].isupper() else description

    return map_visual_prose(text, lambda part: _DUTY_VEHICLE.sub(vehicle, part))


def legacy_duty_frame_risk(prompt):
    """Old motion prompts could leave marked vehicles on the automatically carried frame."""
    if not isinstance(prompt, str):
        return False
    motion = prompt.split('\noverall_soundscape:', 1)[0].splitlines()
    return any(shows_duty_vehicle({'description':line}) for line in motion
               if line.startswith(('Execution:', 'Execution detail,', 'Locked directing plan,')))


def has_civilian_role(value):
    return isinstance(value, str) and (value.strip().casefold() == 'security' or bool(_CIVILIAN_ROLE.search(value)))


def asset_needs_civilian_suit(asset):
    if not asset or asset.get('asset_type') not in ('CHARACTER', 'LOOK', 'GROUP'):
        return False
    design = _definition(asset)
    if any(has_civilian_role(v) and not _ROLE_RELATIVE.search(v) for v in _role_fields(asset)):
        return True
    # A description of this person may state the occupation explicitly.
    return any(isinstance(v, str) and not _ROLE_RELATIVE.search(v) and re.match(r'^(?:一[名位个]|一群|an? |the )?(?:年轻|年輕|中年|老年)?'
               r'(?:安保|保安|保镖|警察|警官|警员|民警|刑警|police officer\b|security guard\b|bodyguard\b)', v, re.I)
               for v in (asset.get('description'), design.get('description')))


def has_uniform_role(visual_text):
    return isinstance(visual_text, str) and bool(_UNIFORM_ROLE.search(visual_text) or _DUTY_ROLE.search(visual_text))


_VISIBLE_ROLE = re.compile(
    r'(?:保镖|保安|警察|警员|经侦|狱警|护卫|侍卫|守卫|近卫|卫兵|卫队|城卫|治安官|禁军|巡捕|骑士|士兵).{0,16}'
    r'(?:入场|走进|进入|进门|冲进|上前|押着|押送|押住|拖着|拽住|站|列队|排开|包围|按住|架住|抬起|退到|离开|跟在|封锁|守在|围住|背影|制服|剪影|身影)'
    r'|(?:跟着|身后跟着|身后站着|镜头带到|露出|看见|拍到).{0,12}(?:'+_DUTY_ZH+r'|保镖|护卫|侍卫|士兵)'
    r'|\b(?:officers?|bodyguards?|guards?|soldiers?|constables?|sheriffs?|knights?|sentries|watchmen|police|security (?:staff|personnel))'
    r'(?:\s+(?:in|at|by|near)\s+[^,;.]{1,32})?\s+'
    r'(?:enter|stand|step|stride|remain|march|walk|follow|escort|approach|file|move|hold|push|restrain|wait|rush|advance|appear|patrol|flank|take|carry|draw|drag|lift|retreat|are visible|come into view)\w*\b'
    r'|\b(?:shows?|reveals?|includes?|follows?|shows a glimpse of)\s+(?:(?:the|two|several|uniformed|a|one|four|blurred|background)\s+)*(?:officers?|bodyguards?|guards?|soldiers?|police)\b',
    re.I,
)
_OFF_CAMERA = re.compile(r'画外|未出镜|不出镜|看不见|没出现|只听见|仅听|听见|提及|谈及|说起|台词|'
                         r'\b(?:off[- ]?(?:screen|camera)|unseen|out of frame|not visible|never shown|mentioned|'
                         r'without showing|no (?:bodyguards?|guards?|officers?|soldiers?|police))\b', re.I)
_HEARD_OR_REFERRED = re.compile(r'下令|吩咐|呼叫|喊来|命令.{0,8}(?:保安|护卫|警察)|'
                                r'\b(?:tells?|calls? for|orders?|asks?|waits? for|talks? about)\b',re.I)


def shot_has_uniform_role(shot, *, civilian=False, navy=False):
    """Detect action by an unbound on-camera extra using visual shot fields only."""
    for field in ('description', 'video_direction'):
        text = shot.get(field)
        if not isinstance(text, str):
            continue
        text = re.sub(r'<d>.*?</d>|“[^”]*”|"[^"]*"', '', text, flags=re.I|re.S)
        for clause in re.split(r'[。！？.!?;；\n]+', text):
            if _OFF_CAMERA.search(clause) or _HEARD_OR_REFERRED.search(clause):
                continue
            if navy and (not _has_duty_role(clause) or _DISGUISE_LOOK.search(clause) or private_role(clause)):
                continue
            if civilian and not (has_civilian_role(clause) or (
                    re.search(r'\bofficers?\b', clause, re.I)
                    and not re.search(r'\b(?:army|military|naval|navy|royal|imperial)\b', clause, re.I))):
                continue
            if _VISIBLE_ROLE.search(clause) or _VISIBLE_CIVILIAN.search(clause):
                return True
    return False


_VISIBLE_CIVILIAN = re.compile(
    r'(?:'+_DUTY_ZH+r'|保镖)'
    r'.{0,14}(?:站|走|冲|拉|押|按|看守|列队|列成|入场|围住|鞠躬|敬礼|跨上|踏上|戴上手铐|搜寻|搜索|搜查|出现|到场|上前|入画|进入|进门|制服|持手电|举起手电|赶到|拦住|现身|带走)|'
    r'\b(?:visible (?:[\w-]+ ){0,4}(?:guards?|staff|officers?)|(?:security|police) officers?'
    r'|security (?:staff|guards?|personnel))\s+(?:wear|retain|stand|walk|escort|enter|approach|file|stride|arrest)\w*\b',
    re.I,
)


_PHYSICAL_PROP = re.compile(
    r'出示|举起|放下|递给|递出|翻开|展开|拍到|特写|印有|印着|印下|盖(?:章|印)|贴在|揭下|'
    r'\b(?:displays?|holds?|hands?|opens?|flashes?|raises?|places?|sets?|stamps?|shows?|reveals?|'
    r'close[- ]up|visible|passes?|picks? up|reaches? for|reads? from|posted|engraved|printed)\b', re.I,
)


def shot_has_markable_prop(shot):
    for field in ('description', 'video_direction'):
        text = shot.get(field)
        if not isinstance(text, str):
            continue
        text = re.sub(r'<d>.*?</d>|“[^”]*”|"[^"]*"', '', text, flags=re.I|re.S)
        for clause in re.split(r'[。！？.!?;；\n]+', text):
            if not _OFF_CAMERA.search(clause) and _PHYSICAL_PROP.search(clause) and has_markable_prop(clause):
                return True
    return False


def asset_has_uniform_role(asset):
    if not asset:
        return False
    role_fields = [asset.get('name'), asset.get('description')]
    design = asset.get('definition')
    if isinstance(design, dict):
        role_fields.extend(design.get(key) for key in ('source_name', 'description', 'occupation', 'role'))
        aliases = design.get('aliases')
        if isinstance(aliases, list):
            role_fields.extend(aliases)
    return any(has_uniform_role(value) for value in role_fields)


_LEGACY_SUIT_CUES = {
    'The visible summit security staff wear consistent plain contemporary private venue-security uniforms with blank badge areas. Use private event security attire rather than police clothing.': 'The venue team wears its assigned plain civilian suits, with bare heads and smooth, unmarked lapels and sleeves.',
    'The visible private security guards wear plain contemporary private-security work uniforms. Avoid police-style attire for the guards.': 'The protection team wears its assigned plain civilian suits, with bare heads and smooth, unmarked jackets.',
    'The visible school security guards retain plain contemporary school-security work uniforms. Avoid police-style attire for the guards.': 'The school team wears its assigned plain civilian suits, with bare heads and smooth, unmarked jackets.',
    'Keep the school security guards and police in the blurred background in their respective plain contemporary duty clothes.':
        'The search team remains in soft focus in the background, bareheaded in plain black business suits. '
        'Their open notch-lapel jackets show white shirt collars above matching black tailored trousers. '
        'Smooth plain fabric covers their shoulders, chest and sleeves.',
    'The visible officers wear neutral contemporary police duty clothing.': 'The team carrying out the investigation wears its assigned civilian suits, bareheaded, with plain jackets and matching trousers.',
    'The visible escorting officers wear neutral contemporary duty clothing.': 'The escort team wears its assigned civilian suits, bareheaded, with plain jackets and matching trousers.',
    'Four armed police officers in neutral uniforms': 'Four armed police officers in their assigned civilian suits',
}


# Reuse only workbench-authored legacy wardrobe clauses. Dialogue and plot prose are excluded.
_NAVY_COMPATIBLE_POSES = (
    'The venue team continues its assigned action.',
    'The protection team keeps its established positions.',
    'The school team keeps its established positions.',
    'The search team remains in soft focus in the background.',
    'The investigating team keeps its established positions.',
    'The escort keeps its established positions.',
    'Four members of the investigating team',
)


def navy_visual_prose(text):
    text = world_visual_prose(text, ('navy',))
    before = text
    for (old, prior), pose in zip(_LEGACY_SUIT_CUES.items(), _NAVY_COMPATIBLE_POSES):
        text = text.replace(old, pose).replace(prior, pose)
    return _remove_legacy_marks(text, before)


def _remove_legacy_marks(text, before):
    if before != text:
        return text.replace(' Leave the badge areas on caps, chest and sleeves blank and keep equipment unmarked. '
                            'Omit insignia, identifying numbers, agency lettering, flags, and government or political marks.',
                            ' Keep their equipment unmarked.')
    return text


def civilian_visual_prose(text):
    before = text
    for old, current in _LEGACY_SUIT_CUES.items():
        text = text.replace(old, current)
    return _remove_legacy_marks(text, before)


def has_markable_prop(visual_text):
    return isinstance(visual_text, str) and bool(_MARKABLE_PROP.search(visual_text))


def asset_has_markable_prop(asset):
    if not asset:
        return False
    name = str(asset.get('name') or '').strip()
    design = asset.get('definition')
    return (has_markable_prop(name) or has_markable_prop(asset.get('description'))
            or (isinstance(design, dict) and any(has_markable_prop(design.get(key))
                                               for key in ('description', 'source_name')))
            or (asset.get('asset_type') == 'PROP' and name.casefold() in {'seal', 'sign', 'stamp'}))


def has_locked_prop_writing(directory):
    return any(row.get('carrier') in ('door sign', 'physical sign or document')
               for rows in (directory or {}).values() for row in rows)


SCENE_SETTING_ZH = ('仅对原稿实际出镜的护卫、警察、安保等，按本场原文明确的年代、地域和世界观确定穿着，闪回、穿越按所到时代，回到当下恢复原场依据。'
                    '中文年代与数字年份同等有效，如上世纪八十年代与1980年代。对白提及、旧照片或道具上的年份不改变当前场景。')
SETTING_ZH = (SCENE_SETTING_ZH +
              '警察、安保、护卫按原稿本场世界观、时代、地域、职务和明确的便衣或乔装设计，跨时代转场按本场依据。'
              '职业造型只依据实际穿着场次的时代和地点，不跨时代硬套同一制服。'
              '海外发行、英文对白和人物姓名都不能推定是美国。奇幻世界按当地城卫、宫廷或随从的实际职责，以本世界已有的剪裁、材质和装饰区分职级，'
              '不用现实警服、制式配饰或现代西装模板。服装与形象只依据原稿，未说明国家、朝代或人种就不补设。'
              '私人保镖、随行保镖和家族护卫依雇主与原稿着装，区别于公职人员和场地安保。'
              '原稿已有衣着按原稿，同一人同一造型复用原设计。现代私人保镖无明确要求时用符合当地的素面便装，不套用执勤制服。'
              '不要把服装模板当作出镜依据。')
DOMESTIC_ZH = ('仅现代国内、中文对白剧本中的警察、保安及场地安保，统一用素面深蓝弯檐棒球帽、'
      '深蓝翻领纽扣双袋上衣、同色工装裤、素面黑腰带和黑靴。保留每个角色原定的脸、体型、年龄与性别，'
      '连续镜头沿用其造型。国内当代私人保镖可沿用已定素面便装。')
ZH = (SETTING_ZH +
      '制服、帽子、配饰和随身职业装备上的标识位置保持留白，不呈现警徽、帽徽、胸章、有标记的肩章或臂章、警号、警衔标识、公安、警察、POLICE、SWAT 等部门字样，以及真实或仿制的政府或政治徽记、国徽、党徽、国旗和政治口号。'
      '古代护卫、侍卫使用符合时代的衣装和装备，禁止出现现代公安或安保制服。原稿无具体朝代不臆造。'
      '参考图中的上述标识同样留白，保留人物身份、面容、体型和基础造型。本规则不改原稿动作、对白、说话人或其他剧情物件上的原字。')

def scoped_design_rules(project, system):
    if SETTING_ZH in system and DOMESTIC_ZH not in system and domestic_modern_wardrobe(project):
        return system.replace(SETTING_ZH, SETTING_ZH + DOMESTIC_ZH, 1)
    return system


_PERIOD = ('For bodyguards, security guards, police, historical guards, military and similar roles, use neutral occupational clothing and gear that fit the script period and region. '
           'Historical guards use period-appropriate attire and equipment with no modern police or security uniforms. Avoid inventing a dynasty.')
_MARKS = ('Leave insignia areas blank on uniforms, headwear, accessories and occupational equipment. Exclude police badges, cap or chest badges, marked shoulder or sleeve patches, badge numbers, rank insignia and agency lettering such as POLICE, SWAT or equivalents in any language. Exclude real or imitation government or political insignia, coats of arms, party emblems, flags and political slogans on those items.')
IMAGE_WRITING_EXCEPTION = ' Preserve script-required writing on other scene objects.'
EN = (_PERIOD + ' ' + _MARKS + ' Preserve the locked identity and base design while leaving these areas plain in any supplied reference. Keep source actions and exact dialogue.' + IMAGE_WRITING_EXCEPTION)
VIDEO_EN = (_PERIOD + ' ' + _MARKS + ' Even when the selected reference shows these marks, render those areas plain while preserving the person and base outfit. Use the reference for appearance without restating its clothing details. Keep source actions and exact dialogue.')

PROP_MARKS_EN = (
    'On depicted documents, credentials, stamps, seals and signs, leave the area of any real national emblem '
    'or real government-agency emblem, insignia or logo blank, including impressions of those marks. '
    'This takes precedence over references or visual directions showing those marks. Keep each prop and its scripted use.'
)
PROP_MARKS_AND_WRITING_EN = (
    PROP_MARKS_EN + ' Preserve exact script-required lettering on the prop itself, '
    'with priority over uniform and equipment lettering rules for these props.'
)

# Joint cast/object prompts: specify the carrier so a seal never becomes a costume detail.
PROP_ON_OBJECT_ONLY = ('On documents, identity cards, seals and signs only, leave the official graphics and seal impressions blank. '
                       'Keep the actual object, its scripted use and the exact required lettering on that object alone.')

# Exact renderer text recognized only when reusing an already assembled draft.
PREVIOUS_IMAGE_WRITING_EXCEPTION = ', and does not prohibit all physical scene writing.'
PREVIOUS_IMAGE_RULE = ('For guards, police, military and similar uniformed people, use neutral fictional occupational uniforms without national coats of arms, party emblems, national flags, political slogans or real government/political institution insignia on clothing or accessories. '
                       'Match the established script period, region and occupation. Historical guards wear period-appropriate neutral attire and necessary equipment, never modern police/security uniforms or insignia; do not invent a dynasty. Keep their occupational identity, face, body and source actions. This visual-only direction does not remove or rewrite source dialogue, speakers, events or relationships' + PREVIOUS_IMAGE_WRITING_EXCEPTION)
_RETIRED_VIDEO_OPENING = 'For guards, police, military and similar uniformed people, do not depict national coats of arms, party emblems, national flags, political slogans or real government or political institution insignia. '
RETIRED_VIDEO_RULES = (
    _RETIRED_VIDEO_OPENING + 'Follow the established script period and region: do not turn historical guards into modern police/security personnel or introduce out-of-period equipment. If a person has a selected reference image, follow it without repeating clothing appearance; for an unpictured person, use only the necessary neutral, period-appropriate occupational appearance. Preserve source actions and exact dialogue.',
    _RETIRED_VIDEO_OPENING + 'If a person has a selected reference image, follow it without describing clothing appearance; for a person without an image, describe only the necessary neutral occupational appearance. Preserve source actions and exact dialogue.',
)


# Keep the selected LOOK when the reference budget takes away its picture.
# Only rewrite renderer-owned lines; the story, spoken lines and screen text stay opaque.
_STATED_HEADWEAR = re.compile(r'帽|头盔|头巾|面罩|兜帽|头饰|\b(?:caps?|hats?|helmets?|hood(?:ed|s)?|headscar(?:f|ves)|masks?|headgear|headwear|turbans?)\b', re.I)
_EXPLICIT_COLOR = re.compile(r'[红白蓝青金灰紫绿黄棕]色?(?:衣|装|衫)|\b(?:blue|red|white|gray|green|brown|grey)[ -]clad\b',re.I)
_STATED_CLOTHES = re.compile(r'身穿|身着|制服|着装|套装|西装|衬衫|礼服|上衣|风衣|外套|大衣|夹克|袍|盔甲|皮衣|背心|\b(?:dressed|wearing|wears?|uniforms?|coats?|shirts?|suits?|jackets?|robes?|armor|armour|vests?)\b', re.I)
_PUBLIC_ROLE = re.compile(r'警察|警官|警员|刑警|警方|民警|军人|士兵|\b(?:police|officers?|constables?|soldiers?|military|detectives?)\b',re.I)


def _guard_clauses(text, ref=None):
    return ' '.join(piece for piece in re.split(r'[，,。.!?；;\n]+', mask_locked_text(text))
                    if (re.search(r'保[鏢镖]|随扈|\b(?:body[- ]?)?guards?\b',piece,re.I)
                        or (ref and ref in piece))
                    and not _OFF_CAMERA.search(piece) and not _HEARD_OR_REFERRED.search(piece))


def private_text_wardrobe(text, wire):
    '''Retain the approved textual look, without converting private staff to a public service.'''
    local = wire.get('local_attire_shots') or {}
    if not local or ('without an image reference.' not in text and WORLD_SHOT_PREFIX not in text):
        return text
    images = wire.get('image_directory') or ()
    pictured = {r for im in images for r in (im.get('matching_binding_refs') or ())}
    offset = len(images) + len(wire.get('text_only_props') or {})
    unpictured = {(p.get('person_ref'),p.get('look_ref')): (i,p.get('text_description') or '')
                   for i,p in enumerate(wire.get('text_only_people') or (),offset+1)
                   if p.get('person_ref') and p.get('look_ref')}
    directory = {b['binding_ref']:b for b in wire.get('visual_binding_directory') or () if b.get('binding_ref')}
    shots = (wire.get('segment') or {}).get('shots') or []
    edits = {}
    background = {}
    for index, shot in enumerate(shots,1):
        key=str(index)
        roles=local.get(key,{})
        if 'modern' not in roles or key in (wire.get('navy_wardrobe_shots') or {}):
            continue
        source = ' '.join(s for s in (wire.get('source_actions') or {}).get(key,()) if isinstance(s,str))
        motion = mask_locked_text(shot.get('video_direction') or '')
        context = _guard_clauses(source+'。'+motion)
        if not roles['modern']:
            # No named actor in this slot. Do not put a suit on a bystander merely
            # mentioned in dialogue, a second group, or on another visible Subject.
            if (not shot_has_uniform_role({'video_direction':motion}) or
                    not private_role(context) or _PUBLIC_ROLE.search(source+' '+motion) or _DISGUISE_LOOK.search(context)):
                continue
            target = 'Opposing private guards only. ' if re.search(r'\bopposing guards\b',motion,re.I) else 'Visible private guards only. '
            head = '' if _STATED_HEADWEAR.search(context) else ' They are bareheaded.'
            outfit = ('keep their specified civilian clothing' if _STATED_CLOTHES.search(context) or _EXPLICIT_COLOR.search(context) else
                      'wear plain black civilian jackets with dark trousers')
            background[key] = (target + 'They ' + outfit + '.' + head +
                               ' Keep the same faces and clothing as they move.')
            continue
        visible = {v.get('binding_ref') for v in shot.get('visible_characters') or ()}
        for ref in roles['modern']:
            b = directory.get(ref)
            if not b or ref in pictured or ref not in visible:
                continue
            val = unpictured.get((b.get('person_ref'),b.get('look_ref')))
            if not val:
                continue
            number,desc=val
            if (not desc or not private_role(b.get('name'),desc)
                or _PUBLIC_ROLE.search((b.get('name') or '')+' '+desc) or _DISGUISE_LOOK.search(desc) or _DISGUISE_LOOK.search(context)):
                continue
            edits.setdefault(number, (desc,[]))[1].append(_guard_clauses(source+'。'+motion,ref))
    if not edits and not background:
        return text
    current = None
    def update(m):
        nonlocal current
        line=m.group()
        header=re.match(r'^\[Shot (\d+)\]',line)
        if header:
            current=header[1]
            return line
        if current in background and line==WORLD_SHOT_PREFIX+'the existing on-camera staff in this shot. '+_WORLD_STYLE['modern']:
            return background[current]
        match=re.fullmatch(r'(<Subject (\d+)> is a visible (?:anonymous crowd|person) without an image reference\. )(.+)',line)
        if not match or int(match[2]) not in edits:
            return line
        original,contexts=edits[int(match[2])]
        if original.strip()!=match[3].strip():
            return line
        desc=original.strip()
        context=' '.join(contexts)
        if not re.search(r'制服|\buniforms?\b',context,re.I):
            desc=re.sub(r'\ba uniform appearance\b','the same clothing',desc,flags=re.I)
            desc=re.sub(r'\ban unmarked uniform of\b','an outfit of plain',desc,flags=re.I)
        head = '' if _STATED_HEADWEAR.search(context+' '+desc) else ' Bareheaded.'
        if not _STATED_CLOTHES.search(desc+' '+context) and not _EXPLICIT_COLOR.search(context):
            desc += ' Plain dark civilian jackets and matching trousers.'
        return match[1]+'Private civilian protection staff. '+desc+head+' Keep each person distinct and consistent.'
    return map_visual_prose(text,lambda part:re.sub(r'(?m)^[^\r\n]+',update,part))

