"""Revisit missing leads once, inside the full-script wardrobe call."""
from collections import defaultdict
import re
from .catalog_scope_evidence import _person_names, contextual_role
from .missing_look import definition, _source_blocks, _name_key
from .outfit_policy import LEAD_ROLES
from .speaker_voice_gender import _owner_gender


def candidates(catalog, sources, locked, single_form):
    missing=set(LEAD_ROLES)-{definition(row).get('lead_role') for row in locked}
    if not missing or not sources:
        return {}
    owners={row.get('parent_asset_id') for row in catalog if row.get('asset_type')=='LOOK'}
    by_id={}
    aliases=defaultdict(set)
    for row in catalog:
        if row.get('asset_type')!='CHARACTER':
            continue
        aid=row['asset_id']
        for name in _person_names(row):
            if name:
                aliases[name.casefold()].add(aid)
        fields=definition(row)
        if (aid not in owners or fields.get('role_tier') not in ('IMPORTANT','ORDINARY','LEAD')
                or fields.get('lead_role') in LEAD_ROLES or fields.get('visual_reference_required') is False
                or fields.get('crowd_reference') or fields.get('group_visual_policy')
                or fields.get('entity_kind') in ('GROUP','CROWD','FIXED_GROUP') or single_form(row)):
            continue
        by_id[aid]=row
    names={n:next(iter(ids)) for n,ids in aliases.items() if len(ids)==1}
    names={n:aid for n,aid in names.items() if aid in by_id and not contextual_role(n)}
    if not names:
        return {}
    pattern=re.compile('|'.join(('(?<![a-z])'+re.escape(n)+'(?![a-z])' if n.isascii() else re.escape(n))
                                for n in sorted(names,key=lambda n:(-len(n),n)) if len(n)>1) or r'(?!)')
    stats=defaultdict(lambda:dict(actions=set(),speech=set(),turns=0,chars=0))
    for eid,blocks in _source_blocks(sources).items():
        for block in blocks.values():
            if block.get('uncertain') or block.get('analysis_only'):
                continue
            text=block.get('text') or ''
            if block.get('kind')=='action':
                for aid in {names[hit[0]] for hit in pattern.finditer(text.casefold())}:
                    stats[aid]['actions'].add(eid)
            elif block.get('kind')=='dialogue':
                label=_name_key(block.get('speaker'))
                if label in names:
                    stat=stats[names[label]]
                    stat['speech'].add(eid)
                    stat['turns']+=1
                    stat['chars']+=len(re.split('[:：]',text,maxsplit=1)[-1].strip())
    output={}
    for aid, row in by_id.items():
        st=stats[aid]
        # Coverage nominates a role, it never changes anyone's identity or voice.
        if len(st['actions'])<min(len(sources),max(2,(len(sources)+4)//5)) or not st['turns']:
            continue
        gender=_owner_gender(row)
        options=[role for role in LEAD_ROLES if role in missing and (not gender or role==gender+'_lead')]
        if not options:
            continue
        output[aid]={'name':row['name'],'role_tier':definition(row).get('role_tier'),
                     'description':str(definition(row).get('description') or row.get('description') or '')[:140],
                     'eligible_roles':options,'action_episodes':len(st['actions']),
                     'speaking_episodes':len(st['speech']),'lines':st['turns'],'dialogue_chars':st['chars']}
    return dict(sorted(output.items(),key=lambda item:(-item[1]['action_episodes'],-item[1]['lines'],item[0])))


def attach(payload,schema,nominees):
    if not nominees:
        return ''
    payload['lead_candidates']=nominees
    review={}
    for role in LEAD_ROLES:
        choices=[aid for aid,stats in nominees.items() if role in stats['eligible_roles']]
        if not choices:
            continue
        fields={'person_ref':{'anyOf':[{'type':'null'},{'type':'string','enum':choices}]},'reason':{'type':'string'}}
        review[role]={'type':'object','properties':fields,'additionalProperties':False,'required':list(fields)}
    schema['properties']['lead_review']={'type':'object','properties':review,'required':list(review),'additionalProperties':False}
    schema['required'].append('lead_review')
    schema['properties']['assignments']['maxItems']+=len(review)
    return REVIEW_RULE+'只有lead_review确认的人才能启用其only_if_lead日常编号和extra_slots_if_lead备用特殊装编号。'


REVIEW_RULE=('另交lead_review，按全剧原文复核尚未确认的主角。lead_candidates的动作涉及集数、对白覆盖集数、句数和字数只是线索，'
            '结合人物身份、剧情主线、冲突和人物转变确定是否为承担全剧主线的成年主角；早期批次的配角分级可以纠正。'
            '不可仅凭姓名、性别、排行、配偶关系或出场多就升为主角。每个待核角色在eligible_roles内选本人编号，'
            '确无对应主角则person_ref填null，reason说明剧情依据。assignments仅交原有lead_characters和新确认者，每人一行。'
            '新确认者原有基础装纳入三套日常装，特殊装按原稿另列；其余候选人仍按配角总上限，不填assignments。')


def event_slots(payload,promoted):
    """Only confirmed leads gain the contingent choices."""
    available=list(payload.get('new_event_slots') or ())
    for aid,row in (payload.get('lead_candidates') or {}).items():
        if aid in promoted:available.extend(row.get('extra_slots_if_lead') or ())
    return available


def promotions(original,obj):
    nominees=original['payload'].get('lead_candidates')
    if not nominees:
        return {}
    from .catalog_contract import matches
    schema=original['response_format']['json_schema']['schema']['properties']['lead_review']
    review=obj.get('lead_review')
    if not matches(review,schema):
        raise ValueError('请逐项复核全剧主角，未确立的角色填空值。')
    chosen={}
    for role,choice in review.items():
        aid=choice['person_ref']
        if not choice['reason'].strip() or aid in chosen or (aid and role not in nominees[aid]['eligible_roles']):
            raise ValueError('主角复核需提供剧情依据，不能让同一身份占用两个角色。')
        if aid:
            chosen[aid]=role
    return chosen
