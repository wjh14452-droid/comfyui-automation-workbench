"""Check unambiguous scene-to-shot character and prop reference bindings."""

from .presence import presence_type


def issues(result, request):
    payload = request.get('payload') or {}
    relations = payload.get('formal_scene_relationships') or {}
    episode = relations.get('episode') if isinstance(relations, dict) else None
    scenes = episode.get('scenes') if isinstance(episode, dict) else None
    if not isinstance(scenes, list) or not scenes:
        return []
    from .scene_continuity import boundaries
    windows = boundaries(payload)
    from .shot_form_contract import transitions
    edges=transitions(payload)
    by_paragraph = {}
    for scene in scenes:
        if not isinstance(scene, dict):
            continue
        for pid in scene.get('source_paragraph_ids') or []:
            by_paragraph.setdefault(pid, []).append(scene)
    bindings = {x.get('binding_ref'): x for x in payload.get('visual_binding_directory', []) if isinstance(x, dict)}
    nonvisual = {}
    locked_cast = set(payload.get('locked_scene_cast_ids', []))
    respect_nonvisual = payload.get('respect_nonvisual_presence') is True
    if respect_nonvisual:
        for entry in payload.get('nonvisual_scene_people', []):
            nonvisual.setdefault(entry['scene_id'], set()).update(
                person.get('person_ref') for person in entry.get('people', [])
                if presence_type(person) in ('mentioned', 'offscreen'))
    nonvisual_ids = {unit.get('paragraph_id') for unit in payload.get('source_units', [])
                     if unit.get('analysis_only') or unit.get('kind') in ('episode', 'blank')}
    from .storyboard_scene_scope import enabled as scoped_wire, locked, matched_scenes
    strict_scope=scoped_wire(request) and locked(payload)
    found = []
    for si, item in enumerate(result.get('segments') or []):
        for hi, shot in enumerate(item.get('segment', item).get('shots') or []):
            ids = set(shot.get('source_paragraph_ids') or ()) - nonvisual_ids
            proven=matched_scenes(shot,payload)
            visible_refs={bindings.get(x.get('binding_ref'),{}).get('person_ref')
                          for x in shot.get('visible_characters') or []}
            if strict_scope:
                if not proven:
                    found.append({'segment_index':si,'shot_index':hi,'scene_id':None,
                                  'unresolved_scene_scope':True,'source_paragraph_ids':sorted(ids)})
                    continue
                selected=proven
            elif len(proven)>1:
                selected=proven
            else:
                if not ids or any(len(by_paragraph.get(pid, [])) != 1 for pid in ids):
                    continue
                matches={id(by_paragraph[pid][0]):by_paragraph[pid][0] for pid in ids}
                if len(matches)>1 and shot.get('scene_ref'):
                    matches={key:scene for key,scene in matches.items() if shot['scene_ref'] in (scene.get('location_refs') or ())}
                if len(matches)!=1:continue
                selected=list(matches.values())
            for scene in selected:
                scene_id = scene.get('scene_id')
                allowed_props = scene.get('prop_refs')
                if isinstance(allowed_props, list) and all(isinstance(ref, str) for ref in allowed_props):
                    for ref in dict.fromkeys(shot.get('prop_refs') or ()):
                        if ref not in allowed_props:
                            found.append({'segment_index': si, 'shot_index': hi, 'scene_id': scene_id,
                                          'prop_ref': ref, 'locked_prop_refs': list(allowed_props)})
                people = {}
                hidden = nonvisual.get(scene_id, set()).copy()
                for entry in scene.get('people') or ():
                    if not isinstance(entry, dict):
                        continue
                    person_ref = entry.get('person_ref')
                    if respect_nonvisual and presence_type(entry) in ('mentioned', 'offscreen'):
                        hidden.add(person_ref)
                    else:
                        people[person_ref] = entry
                for visible in shot.get('visible_characters') or []:
                    binding = bindings.get(visible.get('binding_ref')) or {}
                    person, look = binding.get('person_ref'), binding.get('look_ref')
                    owners = {person, binding.get('character_id')} - {None}
                    if owners & hidden and not owners.intersection(people):
                        found.append({'segment_index': si, 'shot_index': hi, 'scene_id': scene_id,
                                      'person_ref': person, 'nonvisual_presence': True})
                        continue
                    if person and scene_id in locked_cast and not owners.intersection(people):
                        found.append({'segment_index': si, 'shot_index': hi, 'scene_id': scene_id,
                                      'person_ref': person, 'binding_ref': visible['binding_ref'],
                                      'outside_scene_cast': True})
                        continue
                    actor = people.get(person) or people.get(binding.get('character_id')) or {}
                    if strict_scope and actor.get('location_refs') and shot.get('scene_ref') not in actor['location_refs']:
                        found.append({'segment_index':si,'shot_index':hi,'scene_id':scene_id,
                                      'person_ref':person,'binding_ref':visible['binding_ref'],
                                      'location_mismatch':True,'locked_location_refs':list(actor['location_refs'])})
                        continue
                    allowed = actor.get('look_refs') or []
                    timeline = windows.get((scene_id, actor.get('person_ref')))
                    if timeline and ids:
                        choices = {timeline[pid] for pid in ids if pid in timeline}
                        if choices=={None} and len(ids)==1:
                            target=edges.get((scene_id,next(iter(ids)),person))
                            if target and target in visible_refs and len(allowed)==1:
                                choices={allowed[0]}
                        if None in choices:
                            found.append({'segment_index':si,'shot_index':hi,'scene_id':scene_id,
                                          'person_ref':person,'binding_ref':visible['binding_ref'],
                                          'outside_form_window':True})
                            continue
                        if len(choices)>1:
                            found.append({'segment_index':si,'shot_index':hi,'scene_id':scene_id,
                                          'person_ref':person,'binding_ref':visible['binding_ref'],
                                          'crossed_look_boundary':True})
                            continue
                        if len(choices) == 1:
                            allowed = list(choices)
                    if person and look and allowed and look not in allowed:
                        found.append({'segment_index': si, 'shot_index': hi, 'scene_id': scene_id,
                                      'person_ref': person, 'binding_ref': visible['binding_ref'], 'look_ref': look,
                                      'locked_look_refs': list(allowed), 'locked_binding_refs': actor.get('binding_refs') or []})
    return found


def resolve_locked_looks(result, request):
    """Use the single issued LOOK for the same identity when a shot cites the wrong one."""
    from .shot_identity import POLICY

    payload = request.get('payload') or {}
    if payload.get('shot_identity_policy') != POLICY:
        return []
    directory = {row['binding_ref']: row for row in payload.get('visual_binding_directory', [])}
    changes = []
    for mismatch in issues(result, request):
        allowed = mismatch.get('locked_look_refs')
        if not allowed or len(set(allowed)) != 1:
            continue
        si, hi = mismatch['segment_index'], mismatch['shot_index']
        item = result['segments'][si]
        shot = item.get('segment', item)['shots'][hi]
        before = mismatch['binding_ref']
        old = directory[before]
        candidates = [ref for ref in mismatch['locked_binding_refs'] if ref in directory
                      and directory[ref].get('look_ref') == allowed[0]
                      and directory[ref].get('person_ref') == old['person_ref']
                      and directory[ref].get('character_id') == old.get('character_id')]
        if len(candidates) != 1:
            continue
        visible = shot['visible_characters']
        same_identity = [row for row in visible
                         if directory.get(row.get('binding_ref'), {}).get('person_ref') == old['person_ref']]
        if len(same_identity) != 1:
            continue
        after = candidates[0]
        plan = shot.get('director_plan')
        if isinstance(plan, str) and before in plan:
            # Only the exact visual token in the camera plan, never dialogue,
            # names, historical receipts or an overlapping binding identifier.
            import re
            if not re.fullmatch(r'BIND_[A-Za-z0-9_]+', before):
                continue
            shot['director_plan'] = re.sub(r'(?<![a-zA-Z0-9_])' + re.escape(before) +
                                           r'(?![a-zA-Z0-9_])', lambda _: after, plan)
        same_identity[0]['binding_ref'] = after
        changes.append({'segment_index': si, 'shot_index': hi, 'scene_id': mismatch['scene_id'],
                        'person_ref': old['person_ref'], 'before': before, 'after': after})
    return changes


def check(result, request):
    rows = issues(result, request)
    if rows:
        raise ValueError(issue_detail(rows[0]))


def issue_detail(row):
    shot = f"第{row['segment_index']+1}段第{row['shot_index']+1}镜"
    if row.get('unresolved_scene_scope'):
        return f'场次范围冲突：{shot}未能关联同一锁定场次或已确认的连续共享场次；请按实际原文和地点拆镜。'
    if row.get('location_mismatch'):
        return f"场次位置绑定冲突：{shot}人物{row['person_ref']}不在本镜锁定位置，允许位置为{row['locked_location_refs']}。"
    if 'prop_ref' in row:
        allowed = '、'.join(row['locked_prop_refs']) or '无道具图'
        return (f"场次道具绑定冲突：{shot}引用{row['prop_ref']}，"
                f"场次{row['scene_id']}的锁定道具图为{allowed}。请按该镜实际动作选择道具图。")
    person, scene = row['person_ref'], row['scene_id']
    if row.get('outside_form_window') or row.get('crossed_look_boundary'):
        return f'场次形态冲突：{shot}人物{person}不符合本镜原文界点，请按实际切换位置分镜。'
    if row.get('nonvisual_presence'):
        return f'场次出镜绑定冲突：{shot}人物{person}在场次{scene}仅被提及或画外发声，不能绑定出镜。'
    if row.get('outside_scene_cast'):
        return (f'场次出镜绑定冲突：{shot}人物或群像{person}不在场次{scene}的出镜表。'
                '按本场锁定名单选造型；若原稿明确支持本场出镜，先在场次关系确认并锁定引用。')
    allowed = '、'.join(row['locked_look_refs'])
    refs = '、'.join(row['locked_binding_refs'])
    binding_hint = f'，可用绑定编号为{refs}' if refs else ''
    return f"场次造型绑定冲突：{shot}人物{person}使用{row['look_ref']}，但场次{scene}锁定{allowed}{binding_hint}；请按本场关系选择。"
