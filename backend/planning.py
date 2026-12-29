"""One-call joint planning field guide, including native asset definitions for empty catalogs."""
import json
from functools import cache

from .snapshot_copy import copy_data
from .text_rules import ASSET_RULES


def location_conflict_candidates(episode_id, entry, catalog):
    """Find explicit same-source reference/missing claims for model recheck only.

    This identifies a technical contradiction; it does not decide which place
    the source depicts, drop unresolved claims, or change asset references.
    """
    if not isinstance(entry,dict):return []
    locations={a.get('asset_id'):a for a in catalog if isinstance(a,dict) and a.get('asset_type')=='LOCATION'}
    from .source_evidence_refs import expanded_refs,local_evidence_ids
    ordered=list(dict.fromkeys(sid for row in entry.get('scenes',[]) if isinstance(row,dict)
                               for sid in row.get('source_paragraph_ids',[]) if isinstance(sid,str)))
    source_index={episode_id:ordered}

    @cache
    def cited_ids(loc_id):
        asset=locations.get(loc_id)
        if not asset:return ()
        refs=asset.get('evidence') or []
        if isinstance(refs,str):
            try:refs=json.loads(refs)
            except ValueError:return ()
        if not isinstance(refs,list):return ()
        definition=asset.get('definition') or {}
        usage=definition.get('usage_rules') if isinstance(definition,dict) else {}
        usage_refs=usage.get('evidence_paragraph_ids') if isinstance(usage,dict) else []
        if isinstance(usage_refs,list):refs=refs+usage_refs
        return {ref for ref in expanded_refs(refs,source_index) if isinstance(ref,str)}

    result=[]
    for hint in entry.get('unresolved',[]):
        if not isinstance(hint,dict) or hint.get('kind')!='MISSING_LOCATION':continue
        evidence=hint.get('source_evidence_ids')
        if not isinstance(evidence,list) or not evidence or not all(isinstance(x,str) for x in evidence):continue
        local=None
        for scene in entry.get('scenes',[]):
            if not isinstance(scene,dict):continue
            scene_ids=set(scene.get('source_paragraph_ids') or [])
            if local is None:local=set(local_evidence_ids(evidence,episode_id,ordered))
            common=scene_ids.intersection(local)
            if not common:continue
            for loc_id in scene.get('location_refs') or []:
                refs=cited_ids(loc_id)
                matched=sorted(x for x in common if episode_id+':'+x in refs)
                if matched:
                    result.append({'scene_id':scene.get('scene_id'),'location_ref':loc_id,
                                   'shared_source_ids':matched,'unresolved':copy_data(hint)})
    return result


SCENE_PROP_CONTRACT = 'SCENE_PROP_IMAGE_REFS_V1'


def available_scene_prop_ids(catalog):
    from .assets import availability
    by_id = {asset['asset_id']: asset for asset in catalog
             if isinstance(asset, dict) and isinstance(asset.get('asset_id'), str)}
    return [asset_id for asset_id, asset in by_id.items()
            if asset.get('asset_type') == 'PROP' and availability(asset, by_id)[0]]


def validate_scene_prop_refs(scene, episode_id, prop_ids, *, required=False):
    if 'prop_refs' not in scene:
        if required:
            raise ValueError(f'关系批次 {episode_id} 场次 {scene.get("scene_id")} 缺少 prop_refs；无道具参考图时使用空数组。')
        return
    refs = scene['prop_refs']
    if (not isinstance(refs, list)
            or any(not isinstance(ref, str) or ref not in prop_ids for ref in refs)
            or len(refs) != len(set(refs))):
        raise ValueError(f'关系批次 {episode_id} 场次 {scene.get("scene_id")} 的道具引用无效或重复。')

def expand_compact_people(relationships):
    """Expand exact wire tuples without inferring identities or story facts."""
    result = copy_data(relationships)
    episodes = result.get('episodes') if isinstance(result, dict) else None
    if not isinstance(episodes, dict):return result
    keys = ('person_ref', 'look_refs', 'location_refs', 'presence_type', 'presence_rule')
    for eid, entry in episodes.items():
        scenes = entry if isinstance(entry, list) else entry.get('scenes', []) if isinstance(entry, dict) else []
        for scene in scenes if isinstance(scenes, list) else []:
            if not isinstance(scene, dict) or not isinstance(scene.get('people'), list):continue
            for i, person in enumerate(scene['people']):
                if not isinstance(person, list):continue
                if len(person) != 5 or not isinstance(person[0], str) or not isinstance(person[1], list) or not isinstance(person[2], list) or not isinstance(person[3], str) or not isinstance(person[4], str):
                    raise ValueError(f'集{eid}场次{scene.get("scene_id")}人物紧凑格式必须为[人物编号,造型编号数组,地点编号数组,出场类型,出场说明]。')
                scene['people'][i] = dict(zip(keys, person))
    return result

def _redundant_mention(first, second):
    fields = {'person_ref', 'look_refs', 'location_refs', 'presence_type', 'presence_rule'}
    if set(first) != fields or set(second) != fields:
        return None
    visible, mention = (first, second) if first['presence_type'] == 'visible' else (second, first)
    if visible['presence_type'] != 'visible' or mention['presence_type'] != 'mentioned':
        return None
    if not isinstance(visible['presence_rule'], str) or not visible['presence_rule'].strip():
        return None
    if not visible['look_refs'] or mention['look_refs'] != [] or mention['presence_rule'] != '':
        return None
    for refs in (visible['look_refs'], visible['location_refs'], mention['location_refs']):
        if not isinstance(refs, list) or any(not isinstance(item, str) or not item for item in refs):
            return None
    return visible if set(mention['location_refs']) <= set(visible['location_refs']) else None


def _unambiguous_source_names(catalog):
    from .missing_look import definition
    owners = {}
    for asset in catalog:
        if not isinstance(asset, dict) or asset.get('asset_type') != 'CHARACTER':
            continue
        design = definition(asset)
        aliases = design.get('aliases')
        for label in [design.get('source_name'), asset.get('name')] + (aliases if isinstance(aliases, list) else []):
            if isinstance(label, str) and label.strip():
                owners.setdefault(label.strip(), set()).add(asset.get('asset_id'))
    return {name: next(iter(ids)) for name, ids in owners.items() if len(ids) == 1}


def _cast_evidence(source_ids, blocks, owners, person):
    import re
    for ref in source_ids:
        block = blocks.get(ref, {})
        if block.get('kind') not in ('context', 'cast') or block.get('uncertain'):
            continue
        match = re.fullmatch(r'(?:出场人物|人物|角色|cast)\s*[:：]\s*(.+)', str(block.get('text', '')).strip(), re.I)
        if match and any(owners.get(name.strip()) == person for name in re.split('[、，,；;]', match[1])):
            return ref
    return None


def _paragraph_lookup(ids):
    """Keep list.index's first-match behavior for duplicate or nonstandard IDs."""
    positions={pid:i for i,pid in enumerate(ids) if type(pid) is str}
    def position(pid):
        if len(positions)==len(ids) and type(pid) is str:
            return positions.get(pid,-1)
        return ids.index(pid) if pid in ids else -1
    return position


def _recover_numbered_bounds(eid, scenes, sources):
    from scene_titles import numbered_scene_locations
    from .source_evidence_refs import local_evidence_ids

    source = next((row for row in sources if row["episode_id"] == eid), None)
    if not source or not scenes or not all(isinstance(row, dict) for row in scenes):
        return []
    blocks = source["draft"]["blocks"]
    headers = [i for i, row in enumerate(blocks) if row.get("kind") == "scene"]
    if (len(headers) != len(scenes) or not headers or
            not all(numbered_scene_locations(blocks[i]["text"], include_time_first=True) for i in headers)):
        return []
    ids = [row["id"] for row in blocks]
    position = _paragraph_lookup(ids)
    actual = [position(row.get("source_end_id")) for row in scenes]
    if -1 not in actual and actual == sorted(set(actual)) and actual[-1] == len(ids) - 1:
        return []
    starts, ends = [0, *headers[1:]], [*headers[1:], len(ids)]
    projected = []
    for row,start,end in zip(scenes,starts,ends):
        allowed = ids[start:end]
        refs = row.get("source_evidence_ids") or []
        grounded = local_evidence_ids(refs, eid, allowed)
        if (not refs or len(grounded) != len(set(refs)) or
                row.get("source_paragraph_ids", allowed) != allowed):
            return []
        if row.get("source_end_id") != allowed[-1]:
            projected.append((row, allowed[-1], grounded))
    audit = []
    for row,end,evidence in projected:
        audit.append({"operation": "restore_explicit_scene_bound", "episode_id": eid,
                      "scene_id": row.get("scene_id"), "original": row.get("source_end_id"),
                      "source_end_id": end, "source_evidence_ids": evidence})
        row["source_end_id"] = end
    return audit


def normalize_relationship_entries(relationships, *, sources=(), catalog=(), references=None, scene_scope=None):
    """Project redundant response fields without inferring story facts."""
    source_blocks = source_owners = None
    result=copy_data(relationships);proof=[]
    episodes=result.get('episodes') if isinstance(result,dict) else None
    if not isinstance(episodes,dict):raise ValueError('relationships.episodes必须为按集编号索引的对象。')
    for eid,entry in episodes.items():
        if isinstance(entry,list):
            if any(not isinstance(scene,dict) for scene in entry):
                raise ValueError('场次数组包含非对象条目：'+str(eid))
            episodes[eid]={'scenes':entry,'unresolved':[]}
            proof.append({'episode_id':eid,'operation':'wrap_episode_scene_array','scene_count':len(entry)})
        elif not isinstance(entry,dict):
            raise ValueError('每集关系必须为包含scenes的对象：'+str(eid))
        # A literal duplicate can never introduce a new range or reference.
        # Preserve conflicting rows for normal validation rather than guessing.
        scenes=episodes[eid].get('scenes')
        if isinstance(scenes,list):
            unique=[];by_scene={}
            for scene in scenes:
                if isinstance(scene,dict):
                    sid=scene.get('scene_id')
                    if references and (not scene_scope or eid not in scene_scope or (isinstance(sid,str) and sid in scene_scope[eid])):
                        proof.extend(references.normalize_scene(eid,scene))
                    peers=by_scene.setdefault(sid if isinstance(sid,str) else None,[])
                    if scene in peers:
                        proof.append({'episode_id':eid,'operation':'remove_identical_scene_duplicate','scene_id':sid})
                        continue
                    peers.append(scene)
                unique.append(scene)
            episodes[eid]['scenes']=unique
            from .scene_evidence import normalize_returns
            proof.extend(normalize_returns(eid,unique,(scene_scope or {}).get(eid)))
            proof.extend(_recover_numbered_bounds(eid, unique, sources))
            spans = None
            for scene in unique:
                if not isinstance(scene,dict):
                    continue
                refs=scene.get('prop_refs')
                if isinstance(refs,list) and all(isinstance(ref,str) for ref in refs):
                    props=list(dict.fromkeys(refs))
                    if props!=refs:
                        scene['prop_refs']=props
                        proof.append({'episode_id':eid,'scene_id':scene.get('scene_id'),
                                      'operation':'deduplicate_prop_refs','removed':len(refs)-len(props)})
                if not isinstance(scene.get('people'),list):
                    continue
                people=[]
                per_person={}
                for person in scene['people']:
                    aid=person.get('person_ref') if isinstance(person,dict) else None
                    if not isinstance(aid,str) or not aid or aid not in per_person:
                        people.append(person)
                        if isinstance(aid,str) and aid:per_person[aid]=person
                        continue
                    previous=per_person[aid]
                    selected = _redundant_mention(previous, person)
                    if selected is not None and sources and catalog:
                        if source_blocks is None:
                            from .missing_look import _source_blocks
                            source_blocks = _source_blocks(sources)
                            source_owners = _unambiguous_source_names(catalog)
                        if spans is None:
                            bounded, _ = expand_source_spans({'episodes': {eid: {'scenes': unique}}}, sources)
                            spans = {row.get('scene_id'): row.get('source_paragraph_ids', [])
                                     for row in bounded['episodes'][eid]['scenes']}
                        ref = _cast_evidence(spans.get(scene.get('scene_id'), []),
                                             source_blocks.get(eid, {}), source_owners, aid)
                        if ref:
                            previous.update(selected)
                            proof.append({'episode_id':eid, 'scene_id':scene.get('scene_id'), 'person_ref':aid,
                                          'operation':'discard_empty_duplicate_mention', 'source_evidence_ids':[ref]})
                            continue
                    merged=copy_data(previous)
                    if (person.get('presence_type')!=previous.get('presence_type')
                            or set(previous)!=set(person)):
                        raise ValueError(f'{eid} 场次 {scene.get("scene_id")} 人物 {aid} 的重复出场类型或结构冲突。')
                    for key in person:
                        a,b=previous[key],person[key]
                        if a==b:continue
                        if key in ('look_refs','location_refs') and isinstance(a,list) and isinstance(b,list):
                            if all(isinstance(x,str) for x in a+b) and (not a or not b or set(a)==set(b)):
                                merged[key]=a or b
                                continue
                        if key=='presence_rule' and isinstance(a,str) and isinstance(b,str) and (not a or not b):
                            merged[key]=a or b
                            continue
                        raise ValueError(f'{eid} 场次 {scene.get("scene_id")} 人物 {aid} 的重复记录 {key} 存在冲突。')
                    previous.update(merged)
                    proof.append({'episode_id':eid,'scene_id':scene.get('scene_id'),'person_ref':aid,
                                  'operation':'merge_compatible_person_duplicate'})
                scene['people']=people
                for index,person in enumerate(scene['people']):
                    if not isinstance(person,dict) or person.get('presence_type') not in ('offscreen','mentioned'):
                        continue
                    refs=person.get('look_refs')
                    if isinstance(refs,list) and refs:
                        proof.append({'episode_id':eid,'scene_id':scene.get('scene_id'),
                                      'operation':'remove_nonvisual_look_refs','person_index':index,
                                      'person_ref':person.get('person_ref'),'presence_type':person['presence_type'],
                                      'source_evidence_ids':copy_data(scene.get('source_evidence_ids',[])),
                                      'original_look_refs':refs})
                        person['look_refs']=[]
    return result,proof

def compact_sources(sources):
    """Lossless paragraph projection: no repeated parser production/review copies."""
    return [{**{k:copy_data(v) for k,v in source.items() if k!='draft'},
        'projection':'PARAGRAPH_ID_TEXT_KIND_SPEAKER_V1',
        'draft':{'blocks':[{k:copy_data(block[k]) for k in ('id','kind','speaker','text','uncertain','voice_source','source_chibi_form') if k in block}
                           for block in source['draft']['blocks']]}}
        for source in sources]

def expand_source_spans(relationships,sources):
    """Wire projection only: the model chooses ends; caller owns ordered IDs."""
    result=copy_data(relationships);proof=[]
    by_episode={s['episode_id']:s for s in sources}
    for eid,entry in result.get('episodes',{}).items():
        scenes=entry.get('scenes',[])
        if not any(isinstance(s,dict) and 'source_end_id' in s for s in scenes):continue
        if eid not in by_episode:raise ValueError('场次范围引用未知集数：'+eid)
        blocks=by_episode[eid]['draft']['blocks'];ids=[b['id'] for b in blocks];cursor=0
        position=_paragraph_lookup(ids)
        for scene in scenes:
            end=scene.get('source_end_id')
            last=position(end)
            if last<0:raise ValueError('source_end_id不是本集原始段落：'+str(end))
            if last<cursor:raise ValueError(f'{eid} 场次 {scene.get("scene_id")} 的 source_end_id {end} 不大于前一场结束编号 {ids[cursor-1]}；场次结束编号必须严格递增。')
            expanded=ids[cursor:last+1]
            if 'source_paragraph_ids' in scene and scene['source_paragraph_ids']!=expanded:
                raise ValueError('显式source_paragraph_ids与source_end_id范围冲突。')
            scene['source_paragraph_ids']=expanded
            proof.append({'episode_id':eid,'scene_id':scene.get('scene_id'),
                'start_id':expanded[0],'end_id':end,'count':len(expanded),
                'locked_version':by_episode[eid]['locked_version']})
            cursor=last+1
        if cursor!=len(ids):
            remaining=blocks[cursor:]
            if scenes and remaining and all(b.get('kind')=='blank' and isinstance(b.get('text'),str) and not b['text'].strip() for b in remaining):
                scene=scenes[-1];original_end=scene['source_end_id']
                scene['source_paragraph_ids'].extend(ids[cursor:]);scene['source_end_id']=ids[-1]
                proof[-1].update({'model_end_id':original_end,'end_id':ids[-1],
                    'count':len(scene['source_paragraph_ids']),'trailing_blank_ids':ids[cursor:]})
            else:
                raise ValueError(f'{eid} 最后一行source_end_id必须覆盖本集最后原始段落；未覆盖起点 {ids[cursor]}。')
    return result,proof

def assemble_location_refs(relationships):
    """Derive redundant parent indexes from model-chosen actor locations.

    Preserve the model's first/main location and all people exactly. Only add
    already explicit child references to the row's allowed-location index.
    """
    result=copy_data(relationships);proof=[]
    for eid,entry in result.get('episodes',{}).items():
        for scene in entry.get('scenes',[]):
            if not isinstance(scene,dict) or not isinstance(scene.get('location_refs'),list):continue
            prior=copy_data(scene['location_refs']);refs=scene['location_refs']
            for person in scene.get('people',[]) if isinstance(scene.get('people'),list) else []:
                if not isinstance(person,dict) or not isinstance(person.get('location_refs'),list):continue
                for ref in person['location_refs']:
                    if isinstance(ref,str) and ref not in refs:refs.append(ref)
            if prior!=refs:proof.append({'episode_id':eid,'scene_id':scene.get('scene_id'),
                'original_location_refs':prior,'assembled_location_refs':copy_data(refs)})
    return result,proof

def field_guide(*, base_wardrobe=False):
    from asset_definition_contract import character_definition_template
    slots=['LOOK_A'] if base_wardrobe else ['LOOK_A','LOOK_B','LOOK_C']
    example=character_definition_template(
        {'name':'<真实原稿姓名>','source_groups':['<真实原稿身份>'],'role_tier':'LEAD','lead_role':'female_lead','wardrobe_look_count':len(slots)},
        'CHR_EXAMPLE', 'LEAD', slots, {key:'LOOK_EXAMPLE_'+key[-1] for key in slots})
    examples=[]
    for candidate in example['assets']:
        definition=copy_data(candidate)
        if base_wardrobe and definition.get('asset_type')=='LOOK':
            definition['phase_usage']=['base']
            definition['usage_rules'].update(phases=['base'],special_trigger=None)
        aid=definition.pop('candidate_id');parent=definition.pop('parent_candidate_id',None)
        record={'asset_id':aid,'asset_type':definition['asset_type'],'name':definition['name'],
            'parent_asset_id':parent,'scope':'GLOBAL','description':definition['description'],
            'evidence':definition['evidence'],'definition_status':'LOCKED','definition':definition}
        for redundant in ('scope','asset_type','name','description','evidence'):definition.pop(redundant,None)
        examples.append(record)
    examples.append({'asset_id':'LOC_EXAMPLE','asset_type':'LOCATION','name':'<原稿地点名>',
        'parent_asset_id':None,'scope':'GLOBAL','description':'<原稿空间结构与可视设计>','evidence':['EPxxx:Pxxxxxx'],
        'definition_status':'LOCKED','definition':{'description':'<具体地点说明>','description_origin':'source_fact',
            'source_name':'<原稿地点名>','usage_rules':{'episode_ids':['EPxxx'],'evidence_paragraph_ids':['EPxxx:Pxxxxxx']}}})
    return {
        'protocol':'R50_JOINT_ASSET_RELATIONSHIP_PLANNING_V1',
        'response_root':{'assets':'array of asset records described below','relationships':{'episodes':'object keyed by exact supplied episode_id'}},
        'asset_record_fields':{
            'asset_id':'nonempty globally unique stable string, e.g. CHR_001, LOOK_CHR001_A, LOC_001; preserve existing IDs',
            'asset_type':'CHARACTER | LOOK | LOCATION | PROP | GROUP | VOICE',
            'name':'readable Chinese source name or explicit source-compatible design name',
            'parent_asset_id':'LOOK: exact owning CHARACTER.asset_id; otherwise null unless source requires native ownership',
            'scope':'GLOBAL','description':'source-grounded readable visual/identity description',
            'evidence':'array of exact episode_id:paragraph_id source citations',
            'definition_status':'LOCKED means this current planning result, not a fabricated image/API approval',
            'definition':'object of typed fields for the declared asset_type'},
        'definition_examples_are_shapes_only':examples,
        'character_definition_rules':[
            'A source-explicit Q/chibi version has its own CHARACTER identity with definition.representation=chibi. Give a visible form one fixed owned LOOK. source_chibi_form on an action paragraph marks an explicit visible form even without dialogue; cite that paragraph in the asset. An offscreen speaker does not imply a visible form. source_character_ref links provenance only: keep speaker ID, dialogue ownership and reference audio separate. Q appearance does not imply childhood.',
            'For a source-established fixed group create one CHARACTER visual owner and one owned LOOK. Both definitions must contain group_visual_policy with identical group_key, name, member_count, members and policy FIXED_GROUP_AND_VEHICLE_LOCATION_V1; each member has member_key, source_labels and source_constraints. The LOOK definition must also set group_vehicle_asset_policy to FIXED_GROUP_AND_VEHICLE_LOCATION_V1 and group_visual_policy.only_group_reference to true. Source labels distinguish members; never combine their speech. Do not use this contract for a temporary crowd.',
            'If a fixed-group member is explicitly the same person as a separate catalog CHARACTER, put its exact character_ref on that member in both identical membership lists. Do not infer identity from a shared name or occupation; omit the field if unresolved.',
            'For an anonymous crowd that needs a reusable image, create a CHARACTER visual owner and one owned LOOK with definition.crowd_reference=true on both. This represents only the collective image. Omit entity_kind=FIXED_GROUP, group_vehicle_asset_policy and group_visual_policy on both records. Fixed-member groups require complete source-established members and must omit crowd_reference. Record source evidence and do not invent a fixed headcount or bind anyone’s voice to an anonymous crowd. Named or individually speaking people retain their own identities.',
            'When the source establishes the same recognizable background individual across continuous appearances or repeated scenes, create or reuse one ordinary CHARACTER and one individually owned fixed LOOK even without personal dialogue or a distinct action. Set definition.continuity_image_required=true only on an ordinary CHARACTER whose individual image is needed for continuity. Record the source evidence and the appearances where continuity matters. A generic crowd or repeated use of the word passerby does not establish one person.',
            'role_tier LEAD/IMPORTANT/ORDINARY and source_name; LEAD has lead_role male_lead/female_lead when established by source.',
            'Stable face_description and stable_visual_attributes belong to CHARACTER; LOOK owns clothing/phase_usage/usage_rules.',
            'A source-confirmed childhood version has its own CHARACTER ID and a display name distinct from the adult asset. Prefer the source forms of address; add a childhood label to the display name when the source uses the same name, and retain the original name or alias. Give the childhood form one fixed base everyday LOOK. Keep the same childhood CHARACTER ID and voice across evidenced outfits. Shared form_identity records a link only. Each form owns its own dialogue and audio reference. Keep adult wardrobe rules and use distinct visual_form values with source evidence. Do not infer identities or reveal a later reveal in the current scene.',
            'Each LOOK definition has character_name,look_slot,wardrobe_base,color,condition,phase_usage,usage_rules; usage_rules contains phases,episode_ids,start_event,end_event,special_trigger,evidence_paragraph_ids.',
            *([] if base_wardrobe else [
              'Allocate actual story phases, not equal episode slices. Spare planned LOOK slots may have empty episode_ids; do not activate every look in every episode.']),
            'Use source_fact/design_suggestion provenance; age/form ambiguity stays unresolved with no fabricated new identity or stage fact.',
            'LOCATION is physical identity: same place day/night keeps same location ID. Record lighting and physical states; ordinary day/night differences do not create a second location. Plan an additional image state only for a materially changed appearance that actually needs a visual reference. Source-grounded props only; do not create assets for ordinary scene dressing.',
            'Enumerate each distinctly portrayed physical room before assigning references. A bedroom is not a living room; different households are different locations. Add a missing source-grounded location rather than substituting a nearby room. Only genuine aliases of the same physical place share an ID.',
            'Do not merge similar props into the same physical object across different owners or historical events unless the screenplay establishes that identity. A current killer knife and a historical murder knife are separate when their continuity is not established.',
            'Include visibly used plot-critical instruments even when they appear only once and their decorative details are unspecified; e.g. a distinct historical murder weapon is not omitted merely because a present-day knife exists.',
            'Existing locked assets are inputs: preserve their identity and descriptions unless the current user-edited catalog explicitly changes them.'],
        'relationship_entry':{'scenes':[{'scene_id':'unique within episode','place':'original readable place',
            'time_layer':'PRESENT | FLASHBACK | DREAM or explicit source layer','return_to':'earlier scene_id in this same episode only for an explicit return, otherwise null (including cross-episode continuity)',
            'source_end_id':'exact last supplied block ID of this contiguous span; strictly increases, final row ends at final block; the caller expands from previous end + 1, including headings/blanks',
            'source_evidence_ids':['exact source block IDs supporting this row'],'location_refs':['issued LOCATION.asset_id'],
            'prop_refs':['existing PROP.asset_id actually needed in this scene; omit unavailable or incompatible items'],
            'people':[{'person_ref':'issued CHARACTER.asset_id','look_refs':['visible: owned LOOK.asset_id valid for this actual phase, or frozen fixed-group LOOK explicitly linked to this CHARACTER via members[].character_ref; offscreen/mentioned: empty'],
                'location_refs':['one of this scene row location_refs'],'presence_type':'visible | offscreen | mentioned; use visible if entering the frame at any point in this scene','presence_rule':'中文说明该人物在本场的出场、画外说话或仅被提及情况'}]}],
            'unresolved':['explicit user/source decisions; hints, not local semantic audit verdicts']},
        'joint_consistency':'One single authored asset scope and relationship table for all confirmed episodes. All references resolve to returned assets and each used LOOK scope includes that episode and actual age/phase. Full paragraph coverage in original order. A source scene heading is not the whole relationship row: split contiguous room/time spans when action enters another room, a flashback/dream starts, or the story returns. Parallel actor locations do not move the entire scene: a paragraph is allocated once, even when multiple actors occupy different rooms; declare multiple locations in that one row instead of duplicating the paragraph. For each scene, distinguish visible, offscreen speech and mentioned people using presence_type. A person entering the frame during the scene is visible and needs a LOOK; an offscreen or mentioned person has no LOOK binding in that scene. Preserve each speaker identity and original dialogue. Return_to points to the prior scene when the action explicitly resumes that earlier physical place or reality; never point to the next ordinary scene. No second planning request or repair is implied.'}
