"""Fixed-member visuals share one group LOOK; source voices remain individuals.

Only assets created under the explicit group contract enroll this behavior.
No inferred pronouns, source-name rewriting, image creation or voice merging.
"""
from copy import deepcopy
import json
from group_vehicle_asset_policy import POLICY, KEY as ASSET_KEY

KEY = 'fixed_group_visual_references'
RULE = '''FIXED GROUP VISUAL REFERENCES: The supplied fixed_group_visual_references
directory binds each distinguishable original member label to ONE group LOOK image.
When a generic source label is shared by multiple members, do not infer which
member it means; retain the original wording and use source context only when
it explicitly distinguishes the speaker or person.
It is a single 16:9 white-background front-facing picture of the same fixed
members together, not a three-view sheet. Use that same real LOOK for a member's
later close-up, independent action or spoken line. Select/crop the correct
member from the group reference using its member_key and appearance; do not
invent or request an individual image, rename a member or add another asset.
In visible_characters keep each actually visible member's ORIGINAL name and
its group CHARACTER/LOOK IDs. Several source people may share the group LOOK;
this never means that the entire group performs one person's action or speaks
one person's words. Keep giver/receiver, listener and speaker distinct.
Every dialogue keeps its exact source speaker, words, voice mode and timing.
Members share a VISUAL reference only. Each actual member is an independent
voice identity and receives its own S number at first audible speech, reused
for that same member only. Do not collapse distinct members to one S number
because they share a LOOK or group CHARACTER. Keep non-speaking members' lips
closed. canonical_video_prompt and each shot use the same group LOOK binding.
No new standalone group CHARACTER portrait may substitute for its group LOOK.
'''

def _definition(asset):
    value = asset.get('definition') or {}
    if isinstance(value, str): value = json.loads(value)
    return value if isinstance(value, dict) else {}

def directory(assets):
    by_id = {row['asset_id']: row for row in assets if isinstance(row, dict) and row.get('asset_id')}
    result = []
    for row in by_id.values():
        if row.get('asset_type') != 'LOOK': continue
        definition = _definition(row)
        if definition.get(ASSET_KEY) != POLICY: continue
        from group_vehicle_asset_policy import group_look
        group_look(row)
        group = definition['group_visual_policy']
        parent = by_id.get(row.get('parent_asset_id'))
        if not parent or parent.get('asset_type') != 'CHARACTER':
            raise ValueError('Fixed group LOOK lost its exact CHARACTER owner')
        parent_group = _definition(parent).get('group_visual_policy') or {}
        owner_members=parent_group.get('members') or []
        look_members=group['members']
        owner_by_key={m.get('member_key'):m for m in owner_members if isinstance(m,dict)}
        look_by_key={m.get('member_key'):m for m in look_members if isinstance(m,dict)}
        if (parent_group.get('group_key') != group['group_key']
            or parent_group.get('member_count')!=group['member_count']
            or len(owner_by_key)!=len(owner_members) or len(look_by_key)!=len(look_members)
            or set(owner_by_key)!=set(look_by_key)
            or any({k:v for k,v in owner_by_key[key].items() if k!='source_constraints'} !=
                   {k:v for k,v in look_by_key[key].items() if k!='source_constraints'} for key in look_by_key)):
            raise ValueError('Fixed group LOOK and CHARACTER membership differ')
        members=deepcopy(look_members)
        for member in members:
            notes=[owner_by_key[member['member_key']].get('source_constraints',''),member.get('source_constraints','')]
            if not all(isinstance(note,str) for note in notes):raise ValueError('Fixed group member constraints must be text')
            member['source_constraints']='\n'.join(dict.fromkeys(note for note in notes if note))
        result.append({'look_id': row['asset_id'], 'character_id': parent['asset_id'],
            'group_key': group['group_key'], 'group_name': group['name'],
            'member_count': group['member_count'], 'members': members,
            'only_group_reference': True})
    return result

def _plain(label):
    if not isinstance(label, str): return None
    from source_voice_syntax_v4 import parse_label
    value = parse_label(label, numbered=True)
    return value['name'] if value else label.strip()

def member_for_name(groups, name):
    name = _plain(name)
    matches = [(group, member) for group in groups for member in group['members']
               if name in member['source_labels']]
    if len(matches) > 1:
        raise ValueError('固定群像成员称谓存在歧义：'+str(name)+'；请依据当前场次原文区分说话人或出镜成员。')
    return matches[0] if matches else None

def voice_key(assets, line):
    """A member voice key is separate from its shared visual owner ID."""
    match = member_for_name(directory(list(assets.values()) if isinstance(assets, dict) else assets), line.get('speaker'))
    if not match: return None
    group, member = match
    if line.get('speaker_asset_id') not in (group['look_id'], group['character_id']):
        raise ValueError('Fixed group member speech must retain its shared visual owner')
    return 'group_member:' + group['character_id'] + ':' + member['member_key']

def request(system, payload, context):
    from format_usable_policy import enabled
    if not enabled(context=context): return system, payload
    assets = context.get('global_asset_registry') or []
    groups = directory(assets)
    if not groups: return system, payload
    payload = deepcopy(payload)
    payload[KEY] = groups
    from wardrobe_context import storyboard_registry
    details = {row['asset_id']: row for row in storyboard_registry(assets)}
    rows = payload.setdefault('global_asset_registry', [])
    known = {row['asset_id'] for row in rows}
    text = '\n'.join(str(row.get('original_text') or '') for row in payload.get('production_window', []))
    selected = json.dumps(payload.get('video_segment') or {}, ensure_ascii=False)
    for group in groups:
        labels = [group['group_name'], *[name for member in group['members'] for name in member['source_labels']]]
        if group['look_id'] in known or group['look_id'] in selected or any(name in text for name in labels if name):
            if group['look_id'] not in known:
                rows.append(deepcopy(details[group['look_id']]));known.add(group['look_id'])
            for row in rows:
                if row['asset_id'] == group['look_id']: row['fixed_group_visual_reference'] = deepcopy(group)
    # Supply exact member aliases after earlier index/scoping projections.
    for row in payload.get('project_asset_index', []):
        for group in groups:
            if row.get('asset_id') == group['look_id']:
                row['fixed_group_visual_reference'] = deepcopy(group)
    from storyboard_reference_overflow import marker as overflow_marker
    rule=RULE
    if overflow_marker(context):
        rule=rule.replace('canonical_video_prompt and each shot use the same group LOOK binding.',
            'canonical_video_prompt and each shot use the same group LOOK binding, except\nwhen this complete group image is explicitly selected by the over-cap secondary\ntext-only plan: retain every actually visible member and independent voice in\nnatural prose, with no uploaded-image Subject/Picture for that omitted LOOK.')
    return system + '\n' + rule, payload

def bind(segment, context):
    # Canonical prompt and shot bindings come from the same original response.
    # Do not patch one after the other was accepted under a different identity.
    return segment

def issues(segment, context):
    from format_usable_policy import enabled
    if not enabled(context=context): return []
    groups = directory(context.get('global_asset_registry') or [])
    if not groups: return []
    errors = []
    def add(path, message): errors.append({'code': 'FIXED_GROUP_VISUAL_REFERENCE', 'path': path, 'message': message})
    for i, shot in enumerate(segment.get('shots') or []):
        if not isinstance(shot, dict): continue
        for j, person in enumerate(shot.get('visible_characters') or []):
            if not isinstance(person, dict): continue
            match = member_for_name(groups, person.get('name'))
            if match:
                group, member = match
                if person.get('look_id') != group['look_id'] or person.get('character_id') != group['character_id']:
                    add(f'shots[{i}].visible_characters[{j}]', 'Exact member ' + member['member_key'] + ' must use its one shared group LOOK and retain the original person name')
                from storyboard_reference_overflow import text_only_person
                if group['look_id'] not in shot.get('visible_asset_ids', []) and not text_only_person(segment,context,i,person):
                    add(f'shots[{i}].visible_asset_ids', 'Visible fixed-group member requires its shared group LOOK reference')
        for j, line in enumerate(shot.get('dialogue') or []):
            if not isinstance(line, dict): continue
            match = member_for_name(groups, line.get('speaker'))
            if match and line.get('speaker_asset_id') not in (match[0]['look_id'], match[0]['character_id']):
                add(f'shots[{i}].dialogue[{j}].speaker_asset_id', 'Keep original member voice owner with its shared group visual reference; never borrow a listener')
    return errors
