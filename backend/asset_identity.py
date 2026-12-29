"""One role label for the asset list, image prompts and exported names.

All values here are projections. The stored catalog, names, aliases and references
are kept untouched. Do not use a casting suggestion as a dialogue or voice fact.
"""
import re
from collections import defaultdict

from .character_audio import definition
from .speaker_voice_gender import _individual, _TYPED, _ROLES, _declared_identity, look_identity_label

SEX = {'male':'男', 'female':'女'}
MARK = re.compile(r'\s*[（(]\s*(男|女|男性|女性|性别未明)\s*[）)]\s*$')
TAG = re.compile(r'(角色性别|性别|选角建议|gender|casting)\s*[：:]\s*(男|女|男性|女性|male|female)',re.I)
# A subject must be the role itself. A bystander, uniform or style isn't evidence.
AGE = r'(?:(?:约|年约)?[零一二三四五六七八九十百两\d]+岁(?:左右)?|成年|中老年|年长|年迈|年幼|年轻|中年|老年|青年|少年|幼年|儿童|婴幼儿|幼龄|青少年)*'
ZH = re.compile(r'^(?:(?:原稿未设定[；;，,]\s*)?设计建议(?:为|[：:])\s*)?'+AGE+r'(男性|女性|男孩|女孩|男童|女童|男人|女人|男|女)(?=$|[，、,。；;（(\s])')
KIN = re.compile(r'^(?:[^。；，,、的与和及]{1,18}的)?(前女友|前男友|丈夫|妻子|前夫|前妻|父亲|母亲|哥哥|妹妹|姐姐|弟弟|女儿|儿子|奶奶|爷爷)(?=$|[，、,。；;（(\s])')
FEMALE = frozenset(('前女友','妻子','前妻','母亲','妹妹','姐姐','女儿','奶奶'))
# The initial clause is the subject of a single-person image prompt. Don't
# infer from an unanchored pronoun or from a description of another person.
SUBJECT = re.compile(
    r"^(?:(?:dress |depict |show |portray |create (?:a portrait of )?)?"
    r"(?:[A-Z][\w'’-]*(?: [A-Z][\w'’-]*){0,3},\s*)?(?:an? |the |one |single )?"
    r"(?:(?:young|adult|middle[- ]aged|older|elderly|teenage|little|\d+[- ]year[- ]old) )*"
    r"|the (?:character|subject) is |cast a )"
    r"(?P<word>woman|man|girl|boy|female|male)\b"
    r"(?!['’]s|\s+(?:outfit|costume|clothing|fashion|garment|attire|uniform|suit|jacket|clothes)\b)",re.I)
SUGGESTED = re.compile(r'^Cast a (male|female) performer for this role\.',re.I)
def individual(a):
    if not isinstance(a,dict) or a.get('asset_type') not in ('CHARACTER','LOOK') or not _individual(a):return False
    d=definition(a)
    return not (d.get('group_vehicle_asset_policy')=='FIXED_GROUP_AND_VEHICLE_LOCATION_V1'
        or re.search(r'crowd|group|creature|animal|群像|群体|动物|兽形|狼形|(?:^|[_ ])(?:wolf|dog|vehicle|object|non_human)(?:$|[_ ])',
                     str(d.get('entity_kind') or '')+' '+str(d.get('visual_form') or ''),re.I))

def typed(v):
    return _TYPED.get(str(v or '').strip().lower())

def subject(text):
    if not isinstance(text,str):return None
    m=SUBJECT.match(text.strip())
    return typed(m['word']) if m else None

# Some legacy prompts introduce a named subject in an imperative and describe
# that same person in the following sentence. Require both parts, and do not
# infer identity from one isolated pronoun or from the type of clothing.
_OTHER = re.compile(
    r"\b(?:other|second|beside|behind|alongside|another|together|pair|two people|background figures?|"
    r"father|mother|parent|son|daughter|wife|husband|brother|sister|spouse|partner|friend|boss|"
    r"(?:next to|in front of|accompanied by|holding (?:a )?(?:portrait|picture) of|together with|standing with|talking to)|"
    r"grand(?:mother|father|parent|child)|cousin|uncle|aunt|relative|sibling|fianc[eé]e?|"
    r"disguis\w*|impersonat\w*|posing as|dressed as|masquerad\w*|cross[- ]dress\w*)\b",re.I)
_DIRECTIVE = re.compile(
    r"^(?:dress\s+(?!the (?:crowd|group|pair|team|family|couple)\b|(?:him|her|them)\b)|"
    r"(?:create|design|show|depict|portray)\s+(?=[^.!?\n]{1,96}(?:['’]s |(?:look|outfit|portrait|wardrobe) for )))", re.I)
_PERSONAL = re.compile(
    r"(?:^|[.!?]\s+)(?:(?P<is>he|she)\s+(?:is|has|wears|stands|appears)\b|"
    r"(?:preserve|keep|retain|maintain|match|show|give|style|render|depict)?\s*"
    r"(?P<has>his|her)\s+(?:[\w-]+[ ,]+){0,6}(?:hair|face|brows?|eyes?|features|build|height|"
    r"hairstyle|outfit|clothing|attire|wardrobe|costume|jacket|shirt|coat|trousers|uniform)\b)",re.I)
_REFERENT = re.compile(r"\b(he|she|her|him|his|hers|herself|himself)\b",re.I)
def _pronoun_gender(word):
    return 'male' if word.lower() in ('he','his','him','himself') else 'female'

def _linked_person(text):
    # Do not jump over a sentence that could introduce a different wearer.
    if not _DIRECTIVE.match(text):return False
    boundary=re.search(r'[.!?]\s+',text)
    return bool(boundary and _PERSONAL.match(text,boundary.start()))

def _prompt_evidence(text):
    """Resolve current individual prompts only. Resolve mixed evidence as a conflict."""
    if not isinstance(text,str) or not text.strip():return set()
    text=text.strip()
    primary=subject(text)
    found={primary} if primary else set()
    if _OTHER.search(text):
        return found
    if not primary and not _linked_person(text):return found
    linked={_pronoun_gender(m['is'] or m['has']) for m in _PERSONAL.finditer(text)}
    if linked:
        found.update(linked)
        found.update(_pronoun_gender(m[0]) for m in _REFERENT.finditer(text))
    return found

def _owner_evidence(a):
    """Strong identity evidence and design proposals are distinct."""
    d=definition(a)
    facts={typed(a.get('gender')), typed(d.get('gender')), _ROLES.get(d.get('lead_role') or a.get('lead_role'))}
    choices=set()
    if m:=MARK.search(str(a.get('name',''))):facts.add(typed(m[1]))
    tags=d.get('stable_visual_attributes') or []
    for v in tags if isinstance(tags,(list,tuple)) else ():
        if not isinstance(v,str):continue
        m=TAG.fullmatch(v.strip())
        if m:
            (choices if m[1].casefold() in ('选角建议','casting') else facts).add(typed(m[2]))
        elif g:=typed(v):facts.add(g)
        elif m:=ZH.fullmatch(v.strip()):choices.add('female' if m[1].startswith('女') else 'male')
    facts.discard(None)
    if facts:return facts,choices
    # Retain the existing explicit age/sex semantics for old catalogs.
    known,_=_declared_identity(a)
    if known:choices.add(known)
    for v in (d.get('description'),a.get('description'),d.get('face_description'),d.get('visual_form')):
        if not isinstance(v,str):continue
        v=v.strip()
        if re.search('女扮男装|男扮女装|反串|乔装成|假扮|disguised as|posing as',v,re.I):continue
        if r:=KIN.match(v):
            facts.add('female' if r[1] in FEMALE else 'male')
        elif m:=ZH.match(v):
            target=choices if '设计建议' in m[0] or d.get('description_origin')=='design_suggestion' else facts
            target.add('female' if m[1].startswith('女') else 'male')
    return facts,choices

def identity_key(owner_id,owner):
    """Share only a declared cross-age identity, never a name or a generic stage."""
    d=definition(owner)
    key=d.get('form_identity')
    if (isinstance(key,str) and key.strip() and d.get('representation')!='chibi'
            and key.strip().casefold() not in {'adult','child','human','person','unknown','default','成人','成年','儿童','人物','真人','幼年'}):
        return 'form/'+key.strip()
    return 'id/'+owner_id

def casting_key(asset,by_id,labels):
    """Only an individual look without a usable identity needs a model decision."""
    if asset.get('asset_type')!='LOOK' or not individual(asset):return None
    oid=asset.get('parent_asset_id')
    if oid not in labels or labels[oid]['gender'] in SEX:return None
    return identity_key(oid,by_id[oid])

def casting_choices(rows,by_id,labels):
    """Keep one API choice per owner. This metadata never gates publication."""
    decisions={}
    keys={}
    for row in rows:
        aid=row['asset_id']
        asset=by_id[aid]
        if not individual(asset) or asset.get('asset_type')!='LOOK':continue
        oid=asset.get('parent_asset_id')
        prior=labels.get(oid)
        if not prior:continue
        key=identity_key(oid,by_id[oid])
        if prior['basis']=='API 选角建议':
            decisions[key]=prior['gender']
            keys[aid]=key
        elif prior['gender']=='unknown':
            keys[aid]=key
            choice=typed(row.get('casting_gender'))
            if choice in SEX:decisions.setdefault(key,choice)
    return {aid:decisions[k] for aid,k in keys.items() if k in decisions}

def character_labels(project, context=None, prompt_rows=None):
    """Read established facts and current model decisions without rewriting prompts."""
    if context is not None and getattr(context,'_character_labels',None) is not None:
        return context._character_labels
    from .assets import catalog, FingerprintContext
    by_id=context.by_id if context else catalog(project)
    looks=defaultdict(list)
    for a in by_id.values():
        if a.get('asset_type')=='LOOK' and individual(a):
            looks[a.get('parent_asset_id')].append(a)
    result={}
    prompts=prompt_rows if prompt_rows is not None else project.get('asset_prompts') or {}
    probe=context
    linked=defaultdict(list)
    for owner_id,owner in by_id.items():
        if owner.get('asset_type')!='CHARACTER' or not individual(owner):continue
        name=str(owner.get('name') or '').strip()
        if not name:continue
        linked[identity_key(owner_id,owner)].append(owner_id)
        facts,choices=_owner_evidence(owner)
        prior=set()
        selected=set()
        decisions=[]
        for look in looks.get(owner_id,()):
            direct=typed(definition(look).get('gender') or look.get('gender'))
            if direct and not facts:choices.add(direct)
            if len(facts)==1:continue
            aid=look['asset_id']
            row=prompts.get(aid) or {}
            text=row.get('text') or ''
            if not text:continue
            if prompt_rows is not None:
                if row.get('status')!='current':continue
            else:
                if not row.get('input_sha256') or not (project.get('draft') or {}).get('confirmed'):continue
                if not probe:probe=FingerprintContext(project,by_id)
                if probe.fingerprint(aid)!=row['input_sha256']:continue
            decision=typed(row.get('api_casting_gender'))
            if decision in SEX:
                decisions.append(decision)
                continue
            # Existing projects may have only the model's English prompt.
            evidence=_prompt_evidence(text)
            if evidence:
                (selected if SUGGESTED.match(text.strip()) else prior).update(evidence)
        values=facts or choices or prior|selected
        gender=next(iter(values)) if len(values)==1 else None
        tags=definition(owner).get('stable_visual_attributes')
        suggested=isinstance(tags,(tuple,list)) and any(isinstance(s,str) and re.match(r'\s*(选角建议|casting)\s*[：:]',s,re.I) for s in tags)
        if decisions and len(facts or choices)!=1:
            gender=decisions[0]
            basis='API 选角建议'
        elif not gender:basis='设定冲突' if values else '性别未明'
        elif facts:basis='角色设定'
        elif choices:basis='选角建议' if suggested else '造型设定'
        elif prior:basis='原提示词'
        else:basis='选角建议'
        raw=MARK.sub('',name).strip() or name
        result[owner_id]={'name':raw+'（'+SEX.get(gender,'性别未明')+'）',
                          'gender':gender or 'unknown','basis':basis}
    for ids in linked.values():
        if len(ids)<2:continue
        known={result[k]['gender'] for k in ids}-{'unknown'}
        if len(known)!=1:continue
        gender=known.pop()
        sources={result[k]['basis'] for k in ids if result[k]['gender']==gender}
        basis=('API 选角建议' if sources=={'API 选角建议'} else
               '选角建议' if sources=={'选角建议'} else '同一人物')
        for k in ids:
            if result[k]['gender']=='unknown':
                result[k]={'name':MARK.sub('',result[k]['name'])+'（'+SEX[gender]+'）','gender':gender,'basis':basis}
    if context is not None:context._character_labels=result
    return result

def entry(asset,by_id,labels):
    if not individual(asset):return {}
    oid=asset.get('asset_id') if asset.get('asset_type')=='CHARACTER' else asset.get('parent_asset_id')
    info=labels.get(oid)
    if not info:return {}
    fields={'character_label':info}
    if info['gender'] in SEX:
        label=look_identity_label(asset,by_id.get(oid))
        short=SEX[info['gender']]+'性'
        fields['expected_identity']=label if label.endswith(short) else short
    return fields

def render_hint(info):
    if not info or info['gender'] not in SEX:return ''
    return (' The character is '+info['gender']+'. Make this explicit for the same person in this outfit, '
            'keeping the specified age and any disguise. Do not print a gender label in the image.')

def sync_prompt(text, info=None):
    """Retain the model response verbatim, including any disguise or relative."""
    return text

def apply_manifest_name(item,info):
    """Decorate only the owner component of an already-normalized V2 filename."""
    from asset_manifest_export import _safe_filename
    owner,shown=item['character_name'],info['name']
    suffix=item['name'].removeprefix(owner).lstrip('-')
    if suffix==shown or suffix.startswith(shown+'-'):
        suffix=suffix[len(shown):].lstrip('-')
    item['name']=shown+('-'+suffix if suffix else '')
    item['character_name']=shown
    item['export_name']=_safe_filename('-'.join((item['asset_id'],item['category'],item['name'])),item['asset_id'],160)
