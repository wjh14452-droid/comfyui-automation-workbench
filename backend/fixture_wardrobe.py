"""Deterministic fixture responses for the issued wardrobe-finalization contract."""
import re

from .catalog_contract import encode_catalog
from .catalog_scope_evidence import _person_names, person_anchor
from .missing_look import _evidence, _source_blocks
from .outfit_policy import STAGES


_DESIGNS = {
    'EARLY': ('立领棉夹克与直筒裤', '沙灰色'),
    'MIDDLE': ('针织开衫与休闲长裤', '栗棕色'),
    'LATE': ('翻领衬衫与斜纹长裤', '石蓝色'),
}


def _signature(garment, color):
    return tuple(re.sub(r'[^\w]+','',str(value or '')).casefold() for value in (garment,color))


def _daily_design(person, stage, asset_id, blocks, used_designs):
    refs = _evidence(person, blocks)
    if not refs:
        names = _person_names({'name':person.get('name'),'definition':{'source_name':person.get('source_name')}})
        refs = [eid+':'+pid for eid, rows in blocks.items() for pid, row in rows.items() if person_anchor(row,names)]
    if not refs:
        raise ValueError('离线定稿样例缺少已登记主角的确认稿证据：'+person['asset_id'])
    garment, color = next(design for design in [_DESIGNS[stage],*_DESIGNS.values()]
                          if _signature(*design) not in used_designs)
    used_designs.add(_signature(garment,color))
    return {'asset_type':'LOOK','asset_id':asset_id,'parent_asset_id':person['asset_id'],
                       'name':person['name']+'离线日常装 '+stage,'scope':'GLOBAL','definition_status':'LOCKED',
                       'evidence':[refs[0]],'definition':{'look_slot':'DAILY_'+stage,'character_name':person['name'],
                       'wardrobe_base':garment,'color':color,'usage_rules':{'episode_ids':[]}}}


def response(request):
    payload = request['payload']
    fields = request['response_format']['json_schema']['schema']['properties']
    answer = {'assignments':[],'new_assets':[]}
    if 'event_scene_reviews' in fields:
        answer['event_scene_reviews'] = [
            {'scene_ref':scene['scene_ref'],'look_refs':[],'note':'离线样例未判定独立特殊造型。'}
            for scene in payload.get('event_scene_candidates',())]
    if 'lead_review' in fields:
        answer['lead_review'] = {role:{'person_ref':None,'reason':'离线样例未确认额外主角。'}
                                 for role in fields['lead_review']['properties']}
    slots = {(s['person_ref'],s['stage']):s['asset_id'] for s in payload.get('new_daily_slots',())
             if not s.get('only_if_lead')}
    blocks = _source_blocks(payload.get('confirmed_sources',()))
    episodes = list(blocks)
    for person in payload.get('lead_characters',()):
        owner = person['asset_id']
        existing = [look for look in payload.get('existing_lead_looks',())
                    if look['parent_asset_id']==owner and not look.get('special')]
        selected = {}
        used_designs = set()

        def choose(stage, exact):
            for look in existing:
                design = look['definition']
                if exact and design.get('look_slot')!='DAILY_'+stage:
                    continue
                signature = _signature(design.get('wardrobe_base'),design.get('color'))
                if signature[0] and signature in used_designs:
                    continue
                used_designs.add(signature)
                selected[stage] = look
                existing.remove(look)
                break

        # Reserve explicitly labelled stages before distributing the remaining bases.
        for stage in STAGES:
            choose(stage,True)
        for stage in STAGES:
            if stage not in selected:
                choose(stage,False)
        assignment = {'person_ref':owner}
        previous_start = 0
        for stage in STAGES:
            look = selected.get(stage)
            if look is None:
                ref = slots[owner,stage]
                answer['new_assets'].append(_daily_design(person,stage,ref,blocks,used_designs))
            else:
                ref = look['asset_id']
            assignment[stage] = ref
            if stage!='EARLY':
                start = None
                if look and look['definition'].get('look_slot')=='DAILY_'+stage:
                    scope = look['definition'].get('usage_rules') or {}
                    first = next((i for i,eid in enumerate(episodes) if eid in (scope.get('episode_ids') or ())),None)
                    if first is not None and first>previous_start:
                        start,previous_start = episodes[first],first
                assignment[stage+'_START'] = start
        answer['assignments'].append(assignment)
    if answer['new_assets']:
        delta = {'new_assets':answer['new_assets'],'existing_updates':[]}
        answer['new_assets'] = encode_catalog(delta,request['catalog_wire_contract'])['new_assets']
    return answer
