"""Technical image-order binding; never infer identities from story prose."""
import copy
import re

from .missing_look import definition
from .dialogue_binding import clean_part, turn_owner

POLICY = 'R52_ORDERED_VIDEO_REFERENCES_V1'
LEGACY_BUDGET_POLICY = 'R52_REFERENCE_BUDGET_V1'
BUDGET_POLICY = 'R52_REFERENCE_BUDGET_V2'
ADAPTIVE_BUDGET_POLICIES = (LEGACY_BUDGET_POLICY, BUDGET_POLICY)
ORDINAL = re.compile(r'<\s*(Subject|Picture)\s+(\d+)\s*>', re.I)
DEFINITION = re.compile(r'^\s*(<Subject\s+\d+>)\s+is\s+.*?\s(?:from|in)\s+(<Picture\s+\d+>)', re.I)
SPEECH = re.compile(r'(<\s*d(?:\s[^>]*)?>.*?</\s*d\s*>)', re.I | re.S)


def _visual_values(segment):
    for shot in segment.get('shots', []):
        for key in ('director_plan', 'video_direction', 'shot_scale'):
            if isinstance(shot.get(key), str):yield shot, key, shot
    fields = segment.get('video_prompt_fields') or {}
    for key in ('summary', 'retention_analysis', 'overall_soundscape'):
        if isinstance(fields.get(key), str):yield fields, key, None


def has_legacy_ordinals(segment):
    return any(ORDINAL.search(SPEECH.sub('', obj[key])) for obj, key, _ in _visual_values(segment))


def prepare_locked_reference_check(request, project, episode_id):
    """Prepare the reference evidence used at the saved-plan submission boundary."""
    from .presence import presence_type
    from .scene_reference_integrity import prepare

    check_request = {'payload': dict(request['payload'])}
    payload = check_request['payload']
    scene_rows = project.get('relationships', {}).get('episodes', {}).get(episode_id, {}).get('scenes', [])
    payload['respect_nonvisual_presence'] = True
    payload['locked_scene_cast_ids'] = [
        row['scene_id'] for row in scene_rows if row.get('scene_id')
        and all(person.get('presence_type') and presence_type(person) for person in row.get('people', []))
    ]
    from .scene_timeline import legacy_return_scopes
    legacy_return_scopes(payload, project, episode_id)
    prepare(check_request, project=project)
    # Only location evidence belongs to this gate; timing validation happens
    # at plan authoring.
    payload['issued_scene_evidence'] = {
        'locations': payload.get('issued_scene_evidence', {}).get('locations', {})
    }
    check_request.pop('scene_time_prefix_contract', None)
    return check_request


def locked_reference_issues(segment, request, assets_by_id):
    """Report deterministic mismatches in the sources for a locked video plan."""
    from .scene_look_integrity import issue_detail, issues as scene_binding_issues
    from .scene_reference_integrity import check as check_locations
    from .storyboard_source_bindings import binding_mentions

    payload = request['payload']
    issued_bindings = {row['binding_ref']: row for row in payload.get('visual_binding_directory', [])}
    location_anchors = {paragraph for row in payload.get('source_scene_roster', [])
                        if row.get('scene_ref') in (row.get('location_asset_ids') or [])
                        for paragraph in row.get('source_paragraph_ids', [])}
    visual_anchors = {unit.get('paragraph_id') for unit in payload.get('source_units', [])
                      if not unit.get('analysis_only') and unit.get('kind') not in ('episode', 'blank')}
    known_anchors = location_anchors & visual_anchors
    issues = []
    for index, shot in enumerate(segment.get('shots', []), 1):
        scene_ref = shot.get('scene_ref')
        if shot.get('scene_image_required') and assets_by_id.get(scene_ref, {}).get('asset_type') != 'LOCATION':
            issues.append({'code': 'VIDEO_SHOT_LOCATION_INVALID', 'shot_index': index,
                           'asset_id': scene_ref, 'message': f'第{index}镜需要已登记的地点图片。'})
        for ref in shot.get('prop_refs', []):
            if assets_by_id.get(ref, {}).get('asset_type') != 'PROP':
                issues.append({'code': 'VIDEO_SHOT_PROP_INVALID', 'shot_index': index,
                               'asset_id': ref, 'message': f'第{index}镜的道具引用不是已登记道具。'})

        anchors = set(shot.get('source_paragraph_ids', [])) & visual_anchors
        if anchors and anchors <= known_anchors:
            try:
                check_locations({'segments': [{'shots': [shot]}]}, request)
            except ValueError as exc:
                detail = str(exc).replace('第1段第1镜', f'第{index}镜', 1)
                issues.append({'code': 'VIDEO_SHOT_LOCATION_MISMATCH', 'shot_index': index,
                               'asset_id': scene_ref, 'message': detail})

        visible = {row.get('binding_ref') for row in shot.get('visible_characters', [])}
        visible_people = {issued_bindings[ref].get('person_ref') for ref in visible if ref in issued_bindings}
        cited, offscreen = binding_mentions(SPEECH.sub('', shot.get('director_plan') or ''))
        offscreen_people = {issued_bindings.get(ref, {}).get('person_ref', ref) for ref in offscreen}
        wrong_shot_refs = (cited - visible) | (offscreen & visible)
        if wrong_shot_refs or (offscreen_people & visible_people):
            issues.append({'code': 'VIDEO_SHOT_PERSON_SCOPE_MISMATCH', 'shot_index': index,
                           'binding_refs': sorted(wrong_shot_refs),
                           'message': f'第{index}镜的导演计划存在本镜未列为出镜或同时标记画外的人物绑定。'})
        for ref in sorted(visible & issued_bindings.keys()):
            look_ref = issued_bindings[ref].get('look_ref')
            if look_ref and assets_by_id.get(look_ref, {}).get('asset_type') != 'LOOK':
                issues.append({'code': 'VIDEO_SHOT_LOOK_INVALID', 'shot_index': index,
                               'binding_ref': ref, 'asset_id': look_ref,
                               'message': f'第{index}镜的人物造型绑定不是已登记造型。'})

    for row in scene_binding_issues({'segments': [segment]}, request):
        index = row['shot_index'] + 1
        detail = issue_detail(row).replace(f'第1段第{index}镜', f'第{index}镜', 1)
        if 'prop_ref' in row:
            ref = row['prop_ref']
            if assets_by_id.get(ref, {}).get('asset_type') == 'PROP':
                issues.append({'code': 'VIDEO_SHOT_PROP_SCOPE_MISMATCH', 'shot_index': index,
                               'asset_id': ref, 'scene_id': row['scene_id'], 'message': detail})
            continue
        code = ('VIDEO_SHOT_PERSON_SCOPE_MISMATCH' if row.get('nonvisual_presence') or row.get('outside_scene_cast')
                else 'VIDEO_SHOT_LOOK_MISMATCH')
        issues.append({'code': code, 'shot_index': index, 'person_ref': row['person_ref'],
                       'scene_id': row['scene_id'], 'message': detail})
    return issues


def restore_legacy_ordinals(segment, frozen=None):
    """Restore only provable old ordinals to stable IDs on a render copy.

    A frozen wire must describe this exact saved segment. Group/member ordinals
    without a unique identity are deliberately not guessed.
    """
    result = copy.deepcopy(segment)
    if not has_legacy_ordinals(result):return result
    if not isinstance(frozen, dict) or frozen.get('segment') != segment:
        raise ValueError('旧提示词参考图编号缺少匹配的冻结映射，请重新展开本段提示词。')
    bindings = {b['binding_ref']: b for b in frozen.get('visual_binding_directory', [])}
    mapping = {}
    images = frozen.get('image_directory') or []
    for number, item in enumerate(images, 1):
        if item.get('picture_number', number) != number or item.get('tag', f'<Picture {number}>') != f'<Picture {number}>':
            raise ValueError('旧参考图冻结顺序不一致，请重新展开本段提示词。')
        asset = item.get('asset_id')
        if not isinstance(asset, str) or not asset:continue
        mapping[('picture', number)] = asset
        if item.get('asset_type') == 'LOOK':
            refs = item.get('matching_binding_refs') or []
            valid = [ref for ref in refs if ref in bindings and bindings[ref].get('look_ref') == asset]
            if len(valid) == 1 and item.get('shared_group_image') is not True:
                mapping[('subject', number)] = valid[0]
        elif item.get('asset_type') in ('LOCATION', 'PROP'):
            mapping[('subject', number)] = asset
    for number, person in enumerate(frozen.get('text_only_people') or [], len(images) + 1):
        refs = [ref for ref, b in bindings.items() if b.get('person_ref') == person.get('person_ref') and b.get('look_ref') == person.get('look_ref')]
        if len(refs) == 1:mapping[('subject', number)] = refs[0]
    for obj, key, shot in _visual_values(result):
        allowed = None
        if shot is not None:
            visible = {row.get('binding_ref') for row in shot.get('visible_characters', [])}
            looks = {bindings[ref].get('look_ref') for ref in visible if ref in bindings}
            allowed = visible | looks | {shot.get('scene_ref')} | set(shot.get('prop_refs', []))

        def replace(match):
            target = mapping.get((match[1].lower(), int(match[2])))
            if not target:
                raise ValueError('旧提示词人物编号不能唯一还原到冻结身份，请重新展开本段提示词。')
            if allowed is not None and target not in allowed:
                raise ValueError('旧提示词参考图编号不属于本镜的出镜人物、地点或道具，请重新展开本段提示词。')
            return target

        # Preserve speech verbatim, even in a legacy visual field.
        obj[key] = ''.join(part if i % 2 else ORDINAL.sub(replace, part)
                           for i, part in enumerate(SPEECH.split(obj[key])))
    return result


def validate_directory(references, directory, bindings):
    if len(references) != len(directory):raise ValueError('参考图片与图号目录数量不一致。')
    seen = set()
    by_ref = {b['binding_ref']: b for b in bindings}
    for number, (ref, item) in enumerate(zip(references, directory), 1):
        asset = ref.get('asset_id')
        if not asset or asset in seen:raise ValueError('最终参考图资产编号缺失或重复。')
        seen.add(asset)
        if (item.get('picture_number') != number or item.get('tag') != f'<Picture {number}>'
                or item.get('asset_id') != asset or item.get('candidate_id') != ref.get('candidate_id')):
            raise ValueError('最终参考图片顺序或候选图片与图号目录不一致。')
        for binding in item.get('matching_binding_refs') or []:
            if binding not in by_ref or by_ref[binding].get('look_ref') != asset:
                raise ValueError('最终人物绑定与参考造型图片不一致。')


def anonymous_crowd(person, look):
    """Only a non-fixed anonymous crowd can share a text appearance at capacity."""
    owner, costume = definition(person), definition(look)
    return (owner.get('crowd_reference') is True and costume.get('crowd_reference') is True
            and not any(row.get('fixed_group') or row.get('group_visual_policy') for row in (owner, costume)))


def catalog_text_appearance(person, look):
    """Copy visual facts from the exact cataloged character and selected LOOK."""
    face = definition(person)
    outfit = definition(look)
    wardrobe = outfit.get('wardrobe_base')
    if not isinstance(wardrobe, str) or not wardrobe.strip():
        return None
    stable = face.get('stable_visual_attributes')
    fields = [face.get('face_description'), *(stable if isinstance(stable, list) else []), wardrobe]
    details = []
    for field in fields:
        if not isinstance(field, str):
            continue
        value = ' '.join(field.split())
        value = re.sub(r'原文未描述[^。；;]*[。；;]\s*|(?:设计建议|原文明确)[:：]\s*', '', value)
        if value.strip():
            details.append(value.strip(' 。.;；'))
    return '；'.join(details) or None


def shot_image_requirements(segment, bindings, catalog, dialogue=(), *, crowd_text_pairs=(), text_prop_ids=()):
    """Keep the same mandatory set in selection and submission."""
    from .chibi_identity import is_chibi
    turns={line.get('turn_ref'):line for line in dialogue}
    by_ref={row['binding_ref']:row for row in bindings}
    for shot in segment.get('shots', []):
        speaking={turn_owner(turns.get(l.get('turn_ref')), l)
                  for l in shot.get('dialogue',()) if l.get('delivery') not in ('visual_only','off_screen')}
        required=set(shot.get('prop_refs') or ())-set(text_prop_ids)
        if shot.get('scene_image_required'):required.add(shot.get('scene_ref'))
        for visible in shot.get('visible_characters',[]):
            binding=by_ref.get(visible.get('binding_ref'),{})
            person_ref, look_ref = binding.get('person_ref'), binding.get('look_ref')
            person = catalog.get(person_ref) or {}
            attributes = definition(person)
            tier = attributes.get('role_tier', person.get('role_tier'))
            if (is_chibi(person) or (person_ref and person_ref in speaking) or tier == 'LEAD'
                    or attributes.get('continuity_image_required') is True):
                required.add(look_ref)
            elif tier == 'ORDINARY' and ((person_ref, look_ref) not in crowd_text_pairs
                                        or not anonymous_crowd(person, catalog.get(look_ref) or {})):
                required.add(look_ref)
        yield required


def reference_budget(segment,bindings,catalog,dialogue=(),*,adaptive=True,limit=None,policy=BUDGET_POLICY):
    """Shared local projection of the frozen shot facts; no script/identity edits."""
    from .h3_staged.policy import MAX_IMAGE_REFERENCES
    from .chibi_identity import is_chibi
    limit=MAX_IMAGE_REFERENCES if limit is None else limit
    by_ref={row.get('binding_ref'):row for row in bindings}
    shots=segment.get('shots') or []
    candidate=set()
    look_bindings={}
    for sh in shots:
        if sh.get('scene_image_required') and sh.get('scene_ref'):candidate.add(sh['scene_ref'])
        candidate.update(sh.get('prop_refs') or ())
        for v in sh.get('visible_characters') or ():
            b=by_ref.get(v.get('binding_ref')) or {}
            look=b.get('look_ref')
            if look:
                candidate.add(look)
                look_bindings.setdefault(look,{})[(b.get('person_ref'),look)]=b
    base=set().union(*shot_image_requirements(segment,bindings,catalog,dialogue))-{None}
    important={aid for aid,pairs in look_bindings.items() for person,_ in pairs
               if definition(catalog.get(person) or {}).get('role_tier',
                              (catalog.get(person) or {}).get('role_tier'))=='IMPORTANT'} if adaptive else set()
    base.update(important)
    speaking=set()
    if adaptive and policy==BUDGET_POLICY:
        turns={l.get('turn_ref'):l for l in dialogue}
        for sh in shots:
            for line in sh.get('dialogue', ()):
                if line.get('delivery')=='visual_only':
                    continue
                turn=turns.get(line.get('turn_ref'),{})
                speaking.add(turn_owner(turn, line))
        for aid,pairs in look_bindings.items():
            look=definition(catalog.get(aid) or {})
            if any(person in speaking or any(
                    d.get('continuity_image_required') or d.get('require_reference_image')
                    or d.get('fixed_group') or d.get('group_visual_policy')
                    for d in (definition(catalog.get(person) or {}),look)) for person,_ in pairs):
                base.add(aid)
    props={}; support=[]; crowd=set()
    def mentions(aid):
        return [s for s in shots if aid in (s.get('prop_refs') or ())]
    if adaptive and len(base)>limit:
        for aid in sorted(base):
            a=catalog.get(aid) or {}
            if a.get('asset_type')!='PROP':continue
            d=definition(a)
            text=d.get('visual_description') or d.get('description') or a.get('description')
            if not isinstance(text,str) or not text.strip():continue
            # Identity- or state-defining props and focal close-ups need their
            # actual image, unless explicitly approved as text-compatible.
            if (d.get('require_reference_image') is True or (d.get('reference_text_fallback') is not True
                    and (d.get('identity_rules') or d.get('physical_states')
                         or any(s.get('shot_scale') in ('close','close_up') for s in mentions(aid))))):
                continue
            props[aid]=' '.join(text.strip().split())
            base.remove(aid)
            if len(base)<=limit:break
        if len(base)>limit and policy==LEGACY_BUDGET_POLICY:
            speaking={turn_owner(l, {}) for l in dialogue
                      if l.get('delivery')!='visual_only'}
            turns={l.get('turn_ref'):l for l in dialogue}
            speaking.update(turn_owner(turns.get(l.get('turn_ref')),l)
                            for sh in shots for l in (sh.get('dialogue') or ())
                            if l.get('delivery') not in ('off_screen','visual_only'))
            for aid in sorted(base):
                people=look_bindings.get(aid,{})
                if len(people)!=1:continue
                (person,_),=people
                owner=catalog.get(person) or {}
                look=catalog.get(aid) or {}
                d=definition(owner)
                ld=definition(look)
                if (d.get('role_tier',owner.get('role_tier'))!='IMPORTANT' or person in speaking
                    or is_chibi(owner) or d.get('continuity_image_required') is True
                    or any(x.get('fixed_group') or x.get('group_visual_policy') or x.get('crowd_reference')
                           for x in (d,ld))
                    or not catalog_text_appearance(owner,look)):
                    continue
                base.remove(aid);support.append(aid)
                if len(base)<=limit:break
    if adaptive and len(base)>limit and policy==BUDGET_POLICY:
        # A picture can be omitted only if every occurrence of that LOOK
        # keeps a unique, describable identity and none requires the image.
        eligible=[]
        # Within a tier, keep the face that actually carries the close reaction.
        focus={by_ref.get(v.get('binding_ref'),{}).get('look_ref') for sh in shots
               if sh.get('shot_scale') in ('close_up','extreme_close_up','detail')
               for v in sh.get('visible_characters') or ()}
        for aid,pairs in look_bindings.items():
            if aid not in base or len(pairs)!=1:
                continue
            (person,_),=pairs
            owner,look=catalog.get(person) or {},catalog.get(aid) or {}
            d,ld=definition(owner),definition(look)
            tier=d.get('role_tier',owner.get('role_tier'))
            if (tier not in ('ORDINARY','IMPORTANT') or person in speaking or is_chibi(owner)
                    or any(x.get('continuity_image_required') or x.get('require_reference_image')
                           or x.get('fixed_group') or x.get('group_visual_policy') for x in (d,ld))
                    or not catalog_text_appearance(owner,look)):
                continue
            is_crowd=anonymous_crowd(owner,look)
            if (d.get('crowd_reference') or ld.get('crowd_reference')) and not is_crowd:
                continue
            rank=0 if is_crowd else 1 if tier=='ORDINARY' else 2
            eligible.append(((rank,aid in focus),aid,person,is_crowd))
        for _,aid,person,is_crowd in sorted(eligible):
            base.remove(aid)
            support.append(aid)
            if is_crowd:
                crowd.add((person,aid))
            if len(base)<=limit:
                break
    if len(base)>limit and policy==LEGACY_BUDGET_POLICY:
        crowd={(p,aid) for aid,pairs in look_bindings.items() for p,aid in pairs
               if anonymous_crowd(catalog.get(p) or {},catalog.get(aid) or {})}
        base=(set().union(*shot_image_requirements(segment,bindings,catalog,dialogue,
              crowd_text_pairs=crowd,text_prop_ids=props))-{None} | important)-set(support)
    return {'required':base,'candidate':candidate,'text_props':props,'support_looks':support,
            'crowd_text_pairs':crowd,'limit':limit}

def render_reference_budget(segment,bindings,catalog,dialogue=(),*,adaptive,limit,policy=BUDGET_POLICY):
    """Use the same reference fallback for translation and final rendering."""
    budget=reference_budget(segment,bindings,catalog,dialogue,adaptive=adaptive,limit=limit,policy=policy)
    if not adaptive and len(budget['required'])>budget['limit']:
        # Legacy locked plans can use the established fallback only when
        # it resolves a real overflow without changing the locked shots.
        fallback=reference_budget(segment,bindings,catalog,dialogue,limit=limit,policy=policy)
        if len(fallback['required'])<=fallback['limit']:
            return fallback,True
    return budget,adaptive


def budget_issues(candidate,request):
    catalog=request.get('reference_budget_catalog') or {}
    if not catalog:return []
    payload=request.get('payload') or {}
    bindings=payload.get('visual_binding_directory') or []
    turns={t.get('turn_ref'):t for t in payload.get('required_dialogue',[]) if isinstance(t,dict)}
    result=[]
    for index,item in enumerate(candidate.get('segments',[])):
        segment=item.get('segment',item)
        dialogue=[{**(turns.get(l.get('turn_ref')) or {}), **clean_part(turns.get(l.get('turn_ref')),l)}
                  for shot in segment.get('shots',[])
                  for l in shot.get('dialogue',[])]
        budget=reference_budget(segment,bindings,catalog,dialogue)
        needed=sorted(budget['required'])
        if len(needed)<=budget['limit']:continue
        detail=f"第{index+1}段去重后有{len(needed)}张必需参考图，超过{budget['limit']}张："+'、'.join(
            f"{aid} {catalog.get(aid,{}).get('name') or ''}".rstrip() for aid in needed)
        result.append({'code':'VIDEO_REQUIRED_IMAGE_CAPACITY','segment_index':index,
                       'asset_ids':needed,'detail':detail+'。只拆本段，保留原对白、动作与引用身份。'})
    return result


def require_shot_images(segment, references, bindings, catalog, dialogue=(), *, text_people=(), text_props=(), adaptive=False, policy=BUDGET_POLICY):
    selected = {row['asset_id'] for row in references}
    crowd_text_pairs = {(row['person_ref'], row['look_ref']) for row in text_people
                        if row.get('text_description') and row.get('crowd_reference') is True}
    budget=reference_budget(segment,bindings,catalog,dialogue,policy=policy) if adaptive else None
    support_looks={row.get('look_ref') for row in text_people if row.get('budget_text_support')}
    if budget and (dict(text_props)!=budget['text_props'] or support_looks!=set(budget['support_looks'])
            or not budget['required'] <= selected or selected & (support_looks|set(dict(text_props)))):
        raise ValueError('最终参考图或文字替代与分镜参考图预算不一致。')
    if not adaptive and (text_props or support_looks):
        raise ValueError('旧分镜没有允许道具或配角文字替代的预算凭证。')
    requirements=(refs-support_looks for refs in shot_image_requirements(
        segment, bindings, catalog, dialogue, crowd_text_pairs=crowd_text_pairs,text_prop_ids=dict(text_props)))
    for index, required in enumerate(requirements, 1):
        missing=required-selected
        if missing:
            ids=', '.join(sorted(str(a) for a in missing))
            raise ValueError(f'第{index}镜的必需参考图没有进入实际图片清单：{ids}。')


def validate_final_ordinals(fields, prompt, image_count):
    """Check numbering only; names, actions and recipients stay model-owned."""
    subjects = set(re.findall(r'^\s*<Subject\s+(\d+)>\s+is\s+', fields.get('subject_definitions', ''), re.I | re.M))
    expected = {m[1].lower(): m[2].lower() for line in fields.get('subject_definitions', '').splitlines()
                if (m := DEFINITION.search(line))}
    for line in prompt.splitlines():
        match = DEFINITION.search(line)
        if match and expected.get(match[1].lower()) != match[2].lower():
            raise ValueError('最终提示词的 Subject 与冻结 Picture 绑定不一致。')
    for match in ORDINAL.finditer(SPEECH.sub('', prompt)):
        if (match[1].lower() == 'picture' and not 1 <= int(match[2]) <= image_count
                or match[1].lower() == 'subject' and match[2] not in subjects):
            raise ValueError('最终提示词包含未定义的 Subject 或 Picture 编号。')
