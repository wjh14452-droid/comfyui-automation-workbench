"""Strict schemas for newly issued requests; retained receipts use their original contract."""

from .text_stage_schema import array, obj as _obj, response as response_format

def obj(properties):
    return _obj(properties)

STRING={'type':'string'}
STRINGS=array(STRING)

def prompts(count, *, with_casting=False):
    fields={'asset_id':STRING,'image_prompt':{**STRING,'minLength':1}}
    if with_casting:fields['casting_gender']=STRING
    item=obj(fields)
    return obj({'prompts':array(item,minItems=count,maxItems=count)})

def _refs(available):
    return STRINGS if available else {**STRINGS, 'maxItems':0}

def relationship_fields(schema):
    """A compact field map, derived from the actual per-episode response shape."""
    def shape(value):
        if 'anyOf' in value:return shape(value['anyOf'][0])
        if value.get('type')=='object':return {k:shape(v) for k,v in value['properties'].items()}
        if value.get('type')=='array':return [shape(value['items'])]
        if value.get('enum') and value['enum'][0] in ('visible','MISSING_CHARACTER'):
            return ' | '.join(value['enum'])
        kind=value.get('type','string')
        return ' | '.join(kind) if isinstance(kind,list) else kind
    episodes=schema['properties']['relationships']['properties']['episodes']['properties']
    return shape(next(iter(episodes.values()))) if episodes else {}


def relationships(episode_ids, *, scene_patch=None, location_evidence=False, gap_objects=False,
                  numbered_scene_counts=None, has_looks=True, has_props=True, has_locations=True, look_ids=()):
    # Keep the response shape strict. Issued IDs and scene boundaries are in the
    # request data and checked against the same frozen inputs when saving.
    locations = _refs(has_locations)
    choices=list(dict.fromkeys(look_ids))
    # The serialized wire schema repeats scenes per episode (or per patch target).
    # Keep the enum inside structured-output budgets even on long catalogues.
    copies=sum(max(1,len((scene_patch or {}).get(eid,{}).get('scenes',()))) for eid in episode_ids)
    looks=_refs(has_looks)
    if (has_looks and choices and copies*(len(choices)+7)<=900
            and sum(map(len,choices))*copies<=48000):
        looks=array({**STRING,'enum':choices})
    person=obj({'person_ref':STRING,'look_refs':looks,'location_refs':locations,
                'presence_type':{'type':'string','enum':['visible','offscreen','mentioned']},'presence_rule':STRING})
    scene=obj({'scene_id':STRING,'place':STRING,'time_layer':STRING,
               'return_to':{'type':['string','null']},'source_end_id':STRING,
               'source_evidence_ids':STRINGS,'location_refs':locations,'prop_refs':_refs(has_props),'people':array(person)})
    if location_evidence:
        evidence=array(obj({'location_ref':locations['items'],'source_evidence_ids':{**STRINGS,'minItems':1}}))
        if not has_locations:
            evidence['maxItems']=0
        scene=obj({**scene['properties'],'location_evidence':evidence})
    unresolved=obj({'kind':{'type':'string','enum':['MISSING_CHARACTER','MISSING_LOOK','MISSING_LOCATION','MISSING_GROUP']},
                    'description':STRING,'source_evidence_ids':STRINGS})
    if gap_objects:
        unresolved=obj({**unresolved['properties'],'target_ref':{'type':'string','minLength':1},
                        'source_evidence_ids':{**STRINGS,'minItems':1}})
    episode=obj({'scenes':{**array(scene),'minItems':1},'unresolved':array(unresolved)})
    episodes = {eid: episode for eid in episode_ids}
    for eid, count in (numbered_scene_counts or {}).items():
        if eid in episodes and count > 1:
            episodes[eid] = obj({**episode['properties'],
                                 'scenes': {**episode['properties']['scenes'], 'minItems': count}})
    for eid, patch in (scene_patch or {}).items():
        def frozen_props(row):
            if 'prop_refs' not in row:return {}
            chosen=row['prop_refs']
            locked=array({**STRING,'enum':chosen} if chosen else STRING)
            return {'prop_refs':{**locked,'minItems':len(chosen),'maxItems':len(chosen)}}
        targets = [obj({**scene['properties'],**frozen_props(row),
                        'scene_id': {**STRING, 'const': row['scene_id']},
                        'source_end_id': {**STRING, 'const': row['source_end_id']}})
                   for row in patch['scenes']]
        count = len(targets)
        item = targets[0] if count == 1 else {'anyOf': targets}
        episodes[eid]=obj({'scenes':{**array(item),'minItems':count,'maxItems':count},
                           'unresolved':array(unresolved)})
    return obj({'relationships':obj({'episodes':obj(episodes)})})

