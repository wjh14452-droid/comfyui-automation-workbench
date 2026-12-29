"""Frozen new-job policy for recurring fixed groups and vehicle locations.

The old asset types and identifiers are deliberately retained. A fixed group
uses one CHARACTER parent and one LOOK image; vehicles use LOCATION context.
"""
from copy import deepcopy
import hashlib
import json

KEY = 'group_vehicle_asset_policy'
HASH_KEY = KEY + '_sha256'
POLICY = 'FIXED_GROUP_AND_VEHICLE_LOCATION_V1'
RULE = '''For new asset analyses, keep every attributable speaking person as an
individual ordinary character unless the original/user expressly makes them a
lead or important character. Only whole-drama explicit voice-only proof waives
an image. Also register a repeatedly appearing, fixed, non-speaking group as
one visual identity with one group LOOK image. Preserve the exact member count,
recognizable members and source constraints. The single 16:9 image has a pure
white background, all members standing front-facing together, and no alternate
views. A later individual close-up, action or line normally continues to use the
group LOOK. Plan an additional individual reference only when the story actually
requires it; a close-up alone is not sufficient reason. AI may design missing
appearance from era and source context, labelled as design, without changing
the known member count or plot facts. Cars, aircraft, trains and boats have no
standalone PROP/VEHICLE card or image. Their exterior is a stable part of the
relevant LOCATION; an interior with action/dialogue is its own LOCATION. Keep
exterior/interior identity and appearance consistent. Never erase screenplay
vehicle mentions or old frozen asset IDs, references, images or results.'''
FINGERPRINT = hashlib.sha256((POLICY + '\n' + RULE).encode('utf8')).hexdigest()
# Previously issued jobs retain their exact frozen policy; new jobs use RULE above.
HISTORICAL_FINGERPRINTS = frozenset({'1c4b42f097286305bd2ea19957e697168b32e8fcd73e99270693606a99e3d0b7'})


def freeze_new(payload, versions):
    for part in (payload, versions):
        part[KEY] = POLICY
        part[HASH_KEY] = FINGERPRINT


def enabled(job):
    if not isinstance(job, dict):
        return False
    parts = [job.get('payload') or {}, job.get('versions') or {}]
    claimed = any(KEY in part or HASH_KEY in part for part in parts)
    fingerprints = {part.get(HASH_KEY) for part in parts}
    if claimed and (len(fingerprints) != 1 or any(
            part.get(KEY) != POLICY or part.get(HASH_KEY) not in HISTORICAL_FINGERPRINTS | {FINGERPRINT}
            for part in parts)):
        raise ValueError('Fixed-group/vehicle policy differs from frozen job birth')
    return claimed


def current_version(job, versions):
    if enabled(job):
        versions.update({KEY: POLICY, HASH_KEY: job['versions'][HASH_KEY]})


SCAN_RULE = '''FIXED GROUP SOURCE SCAN: Alongside locations, return fixed_groups[]:
{"group_key":"stable exact source label", "name":"Chinese group name",
 "member_count":positive integer, "evidence_refs":["exact supplied paragraph_id"],
 "recurring":true|false,"membership_stable":true,
 "members":[{"member_key":"stable group-local member key","source_labels":["exact original member name/title if attributable; otherwise empty"],"source_constraints":"source facts or empty"}],
 "source_constraints":"concise source-grounded visual/identity facts"}.
Report source-established fixed-member candidates even if this bounded batch
shows only one appearance: set recurring=false until repeated appearance is
actually supported. The caller combines their exact stable group_key across
all batches and creates group assets only for recurring groups, including
silent groups. Do not use a count of bystanders as a fixed identity. Preserve
source distinctions and quote exact evidence IDs. Do not guess a member count.
Return exactly member_count stable member slots, even when no member is named.
A member who later speaks/acts alone still belongs to this same group reference.
Source_labels must distinguish an actual member from a non-member bystander.
Do not invent names, facts or per-member individual assets. Empty fixed_groups
means no qualifying fixed group in this batch, not a requirement to invent one.
Identify a car/train/plane/boat interior as a distinct LOCATION if action or
dialogue occurs there. Exterior vehicles stay in the enclosing scene LOCATION.
Also return vehicles[] (empty if none):
{"vehicle_key":"stable physical vehicle identity","source_names":["exact source vehicle labels"],
"evidence_refs":["exact supplied paragraph_id"],"exterior_locations":["exact locations[].name enclosing exterior"],
"interior_locations":["exact locations[].name of cabin with actual action/dialogue"],
"visual_identity":"source-known model/shape/color/material/era, or explicitly unspecified"}.
Car, aircraft, train and boat means every transport subtype, including taxis,
buses, trucks, helicopters, yachts and ships. These are contextual vehicle facts,
not standalone PROP/VEHICLE targets. Different vehicles keep different keys;
the same vehicle interior/exterior reuses one key. Do not turn a merely mentioned
vehicle cabin into a filmed scene. Never discard actions, dialogue or physical
continuity. Evidence must come from filmed story paragraphs, not cast notes.'''


def validate_scan_groups(value, batch):
    rows = value.get('fixed_groups') if isinstance(value, dict) else None
    if not isinstance(rows, list):
        raise ValueError('Fixed group scan requires fixed_groups[]')
    allowed = {item['paragraph_id'] for item in batch if not item.get('analysis_only')}
    result = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Fixed group scan row must be an object')
        key, name, count = row.get('group_key'), row.get('name'), row.get('member_count')
        refs = row.get('evidence_refs')
        facts = row.get('source_constraints')
        members = row.get('members')
        if (not isinstance(key, str) or not key.strip() or len(key) > 128
                or not isinstance(name, str) or not name.strip() or len(name) > 128
                or type(count) is not int or count < 2
                or not isinstance(refs, list) or not refs
                or any(not isinstance(ref, str) or ref not in allowed for ref in refs)
                or not isinstance(facts, str)
                or type(row.get('recurring')) is not bool or row.get('membership_stable') is not True
                or not isinstance(members, list) or len(members) != count):
            raise ValueError('Fixed group source/identity/count/evidence is invalid')
        clean_members = []
        for member in members:
            if (not isinstance(member, dict) or not isinstance(member.get('member_key'), str)
                    or not member['member_key'].strip() or not isinstance(member.get('source_labels'), list)
                    or any(not isinstance(x, str) or not x.strip() for x in member['source_labels'])
                    or not isinstance(member.get('source_constraints'), str)):
                raise ValueError('Fixed group members require stable slots and exact original labels')
            clean_members.append({'member_key': member['member_key'].strip(),
                'source_labels': list(dict.fromkeys(member['source_labels'])),
                'source_constraints': member['source_constraints']})
        if len({x['member_key'] for x in clean_members}) != count:
            raise ValueError('Fixed group member keys must be unique')
        member_labels = [label for member in clean_members for label in member['source_labels']]
        if len(member_labels) != len(set(member_labels)):
            raise ValueError('An exact source label cannot identify two fixed-group members')
        stable = key.strip().casefold()
        if stable in seen:
            raise ValueError('Fixed group appears twice in one source batch')
        seen.add(stable)
        result.append({'group_key': key.strip(), 'name': name.strip(),
                       'member_count': count, 'evidence_refs': list(dict.fromkeys(refs)),
                       'source_constraints': facts.strip(), 'members': clean_members,
                       'recurring': row['recurring'], 'membership_stable': True})
    return result


def aggregate_groups(batches, paragraph_order):
    """No source occurrence or member-count conflict may be silently merged."""
    merged = {}
    for rows in batches:
        for row in rows:
            key = row['group_key'].casefold()
            current = merged.get(key)
            if current is None:
                current = deepcopy(row)
                merged[key] = current
            elif current['member_count'] != row['member_count']:
                raise ValueError('Fixed group member count conflicts across source batches')
            else:
                current['recurring'] = current['recurring'] or row['recurring']
                old = {m['member_key']: m for m in current['members']}
                if set(old) != {m['member_key'] for m in row['members']}:
                    raise ValueError('Fixed group member slots conflict across source batches')
                for member in row['members']:
                    saved = old[member['member_key']]
                    saved['source_labels'] = list(dict.fromkeys(saved['source_labels'] + member['source_labels']))
                    if member['source_constraints'] and member['source_constraints'] not in saved['source_constraints']:
                        saved['source_constraints'] += '; ' + member['source_constraints']
                current['evidence_refs'] = list(dict.fromkeys(
                    current['evidence_refs'] + row['evidence_refs']))
                if row['source_constraints'] and row['source_constraints'] not in current['source_constraints']:
                    current['source_constraints'] += '; ' + row['source_constraints']
    result = [row for row in merged.values() if row['recurring'] or len(row['evidence_refs']) >= 2]
    for row in result:
        row['evidence_refs'].sort(key=lambda ref: paragraph_order.get(ref, 10**9))
    return sorted(result, key=lambda row: min(
        paragraph_order.get(ref, 10**9) for ref in row['evidence_refs']))


WORLD_RULE = '''Never select a standalone VEHICLE asset or a PROP that is a car,
aircraft, train or boat. Keep all vehicle evidence in the source and in scene
descriptions. The exterior vehicle belongs to its enclosing LOCATION; a vehicle
interior with action or dialogue needs its own LOCATION. Match exterior and
interior appearance using the supplied evidence. Do not merge a vehicle cabin
with a building room merely because the same dialogue mentions both.
In this SAME world-plan response return vehicle_designs[] with exactly one row
for every supplied vehicle_source_context vehicle_key:
{"vehicle_key":"exact supplied stable identity", "exterior_design":"consistent full exterior visual design",
"interior_design":"matching cabin materials/layout/design; empty only when no interior scene exists",
"design_origin":"source_fact|design_suggestion"}.
This is one shared vehicle design used by EVERY enclosing exterior and cabin
LOCATION, never separately reinvented per scene. Preserve all explicit source
facts; missing era-appropriate appearance may be design_suggestion, not an
invented event. Return vehicle_designs:[] when no vehicle contexts are supplied.'''


def validate_world_plan(rows):
    if any(row.get('asset_type') == 'VEHICLE' for row in rows):
        raise ValueError('New vehicle policy forbids standalone VEHICLE assets')
    return rows


GROUP_IMAGE_RULE = '''This LOOK is one fixed group reference image. Produce one
16:9 composition on a pure white background. Show exactly the frozen number of
recognizable members standing front-facing together, head to toe, with no
extra person, no typography, no panels and no side/back/three-view layout.
Preserve known source facts. Design unspecified appearance from the story era,
clearly as visual design rather than invented plot fact. The same group image
remains the default member reference for later individual close-ups, actions or
dialogue. This image-prompt stage expands the locked design only: do not add an
individual image here. A separate individual reference may be planned upstream
only when the story actually requires it.'''


def group_look(asset):
    if asset.get('asset_type') != 'LOOK':
        return False
    value = asset.get('definition') or {}
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict) or value.get(KEY) != POLICY:
        return False
    group = value.get('group_visual_policy')
    if (not isinstance(group, dict) or group.get('policy') != POLICY
            or group.get('only_group_reference') is not True
            or type(group.get('member_count')) is not int or group['member_count'] < 2
            or not isinstance(group.get('members'), list) or len(group['members']) != group['member_count']):
        raise ValueError('Fixed group LOOK lost its complete frozen membership')
    return True


def look_allows_person(asset, person_ref):
    """Only an explicit frozen member-to-CHARACTER reference permits sharing."""
    if asset.get('asset_type') != 'LOOK': return False
    if asset.get('parent_asset_id') == person_ref: return True
    if not group_look(asset): return False
    value = asset.get('definition') or {}
    if isinstance(value, str): value = json.loads(value)
    return any(isinstance(member, dict) and member.get('character_ref') == person_ref
               for member in value['group_visual_policy']['members'])


def looks_by_character(assets, owners):
    """Index ordinary outfits once. Shared outfits still need frozen membership."""
    result = {owner: [] for owner in owners}
    if not result:
        return result
    for asset in assets:
        if asset.get('asset_type') != 'LOOK':
            continue
        parent = asset.get('parent_asset_id')
        if isinstance(parent, str) and parent in result:
            result[parent].append(asset)
            if len(result) == 1:
                continue
        if group_look(asset):
            for owner in result:
                if owner != parent and look_allows_person(asset, owner):
                    result[owner].append(asset)
    return result


def image_instruction(asset):
    if not group_look(asset):
        return ''
    value = asset.get('definition') or {}
    if isinstance(value, str): value = json.loads(value)
    return GROUP_IMAGE_RULE + '\nFrozen member count: ' + str(value['group_visual_policy']['member_count']) + '.'


def validate_scan_vehicles(value, batch, locations):
    rows = value.get('vehicles') if isinstance(value, dict) else None
    if not isinstance(rows, list):
        raise ValueError('Vehicle context scan requires vehicles[]')
    allowed = {unit['paragraph_id'] for unit in batch if not unit.get('analysis_only')}
    names = {row['name'] for row in locations}
    result = []
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get('vehicle_key'), str)
                or not row['vehicle_key'].strip() or not isinstance(row.get('visual_identity'), str)
                or not row['visual_identity'].strip()):
            raise ValueError('Vehicle context needs a stable physical identity and visual facts')
        for field, choices, empty in (('source_names', None, False), ('evidence_refs', allowed, False),
                ('exterior_locations', names, True), ('interior_locations', names, True)):
            data = row.get(field)
            if (not isinstance(data, list) or (not empty and not data)
                    or any(not isinstance(x, str) or not x.strip() or choices is not None and x not in choices for x in data)):
                raise ValueError('Vehicle context has invalid source/location binding: ' + field)
        result.append({k: deepcopy(row[k]) for k in ('vehicle_key', 'visual_identity',
            'source_names', 'evidence_refs', 'exterior_locations', 'interior_locations')})
    return result


def aggregate_vehicles(batches):
    merged = {}
    for rows in batches:
        for row in rows:
            key = row['vehicle_key']
            if key not in merged:
                merged[key] = deepcopy(row)
                continue
            saved = merged[key]
            for field in ('source_names', 'evidence_refs', 'exterior_locations', 'interior_locations'):
                saved[field] = list(dict.fromkeys(saved[field] + row[field]))
            if row['visual_identity'] not in saved['visual_identity']:
                saved['visual_identity'] += '; ' + row['visual_identity']
    return list(merged.values())


def validate_vehicle_designs(value, vehicles):
    if not vehicles: return []
    designs = value.get('vehicle_designs') if isinstance(value, dict) else None
    expected = {vehicle['vehicle_key'] for vehicle in vehicles}
    if (not isinstance(designs, list) or len(designs) != len(expected)
            or any(not isinstance(row, dict) or row.get('vehicle_key') not in expected
                or not isinstance(row.get('exterior_design'), str) or not row['exterior_design'].strip()
                or not isinstance(row.get('interior_design'), str)
                or row.get('design_origin') not in ('source_fact', 'design_suggestion') for row in designs)
            or {row['vehicle_key'] for row in designs} != expected):
        raise ValueError('One complete shared visual design is required for every source vehicle')
    for vehicle in vehicles:
        row = next(row for row in designs if row['vehicle_key'] == vehicle['vehicle_key'])
        if vehicle['interior_locations'] and not row['interior_design'].strip():
            raise ValueError('Source vehicle interior requires its matching shared cabin design')
    return deepcopy(designs)


def project_world(rows, vehicles, designs=None, *, ensure_locations=True):
    """Move structured vehicle cards into their source-bound locations only.

    Source text, transport facts and every original plan row remain in the
    frozen plan data. No source paragraph or keyword is removed or rewritten.
    """
    rows = deepcopy(rows)
    labels = {name for vehicle in vehicles for name in vehicle['source_names']}
    retained, projected = [], []
    for row in rows:
        sources = row.get('source_names', [])
        vehicle_sources = [name for name in sources if name in labels]
        if row.get('asset_type') == 'VEHICLE' and not vehicle_sources:
            raise ValueError('Vehicle plan needs source-bound vehicle contexts before projection')
        if row.get('asset_type') == 'VEHICLE' or row.get('asset_type') == 'PROP' and vehicle_sources:
            projected.append(deepcopy(row))
            others = [name for name in sources if name not in labels]
            if others and row['asset_type'] == 'PROP':
                row['source_names'] = others
                retained.append(row)
        else:
            retained.append(row)
    for vehicle in vehicles:
        for mode in ('exterior', 'interior'):
            for name in vehicle[mode + '_locations']:
                matches = [row for row in retained if row.get('asset_type') == 'LOCATION'
                           and name in [row.get('name'), *row.get('source_names', [])]]
                if not matches:
                    if not ensure_locations: continue
                    target = {'asset_type': 'LOCATION', 'name': name, 'source_names': [name],
                        'physical_identity_key': 'source-location:' + name,
                        'identity_reason': 'Accepted AI source scan identifies this vehicle ' + mode + ' location',
                        'state_variants': []}
                    retained.append(target); matches = [target]
                context = {**deepcopy(vehicle), 'view_context': mode,
                    'projected_vehicle_plan_rows': [row for row in projected
                        if set(row.get('source_names', [])) & set(vehicle['source_names'])]}
                if designs is not None:
                    context['shared_vehicle_design'] = deepcopy(next(
                        row for row in designs if row['vehicle_key'] == vehicle['vehicle_key']))
                for target in matches:
                    target.setdefault('vehicle_context', []).append(context)
    return validate_world_plan(retained)


def group_plan(group, individual_rows, episode_ids):
    labels = {name for member in group['members'] for name in member['source_labels']}
    labels.update([group['name'], group['group_key']])
    members, remaining = [], []
    for row in individual_rows:
        row_labels = {row.get('name'), *row.get('source_groups', []), *row.get('aliases', [])}
        if row_labels & labels:
            members.append(row)
        else:
            remaining.append(row)
    refs = group['evidence_refs']
    eps = [ep for ep in episode_ids if any(ref.startswith(ep + ':') for ref in refs)]
    visual = {**deepcopy(group), 'policy': POLICY, 'only_group_reference': True}
    identity = 'FIXED_GROUP:' + group['group_key']
    plan = {'name': group['name'], 'identity_key': identity,
        'identity_kind': 'UNNAMED_OTHER_PERSON', 'role_tier': 'ORDINARY',
        'outline_important': False, 'source_groups': list(dict.fromkeys(
            key for row in members for key in row.get('source_groups', []))),
        'aliases': sorted(labels), 'identity_note': group['source_constraints'],
        'wardrobe_look_count': 1, 'wardrobe_plan': [{'look_slot': 'outfit_001',
            'phase': 'BASE', 'reason_kind': 'BASE', 'reason': '固定成员群像统一参考设计，不创建独立成员图',
            'episode_ids': eps, 'evidence_refs': deepcopy(refs), 'event_ids': []}],
        'group_visual_policy': visual, KEY: POLICY}
    return remaining, plan


def bind_group_plans(rows, groups, job, statistics, source_groups, episode_ids, audit):
    result = deepcopy(rows)
    grouped = []
    for group in groups:
        result, plan = group_plan(group, result, episode_ids)
        grouped.append(plan)
    result.extend(grouped)
    if not grouped: return result, audit
    from asset_cast_visual_scope import bind_plans, PROOF
    result = bind_plans([{k: v for k, v in row.items() if k != PROOF} for row in result],
        statistics.get('wardrobe_source_materials', {}), job, source_groups)
    if audit is not None:
        audit = deepcopy(audit)
        owner = {key: row for row in result for key in row.get('source_groups', [])}
        for decision in audit['decisions']:
            if decision.get('source_group') in owner:
                row = owner[decision['source_group']]
                decision.update(disposition='INCLUDE', identity_key=row['identity_key'],
                    identity_kind=row['identity_kind'], role_tier=row['role_tier'],
                    outline_important=row['outline_important'])
        audit['identities'] = [{'identity_key': row['identity_key'],
            'identity_kind': row['identity_kind'], 'role_tier': row['role_tier'],
            'outline_important': row['outline_important'], 'source_groups': row['source_groups'],
            'display_names': [row['name']]} for row in result]
    return result, audit


IMAGE_KEY = 'fixed_group_image_policy'
IMAGE_HASH = 'fixed_group_image_policy_sha256'


def freeze_image(asset, payload, versions):
    if not group_look(asset): return
    definition = asset['definition']
    if isinstance(definition, str): definition = json.loads(definition)
    anchor = {'policy': POLICY, 'asset_id': asset['asset_id'],
        'group_visual_policy': deepcopy(definition['group_visual_policy'])}
    digest = hashlib.sha256(json.dumps(anchor, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode()).hexdigest()
    for part in (payload, versions):
        part[IMAGE_KEY] = deepcopy(anchor); part[IMAGE_HASH] = digest
    payload['aspect'] = '16:9'


def check_image(asset, job):
    p, v = job['payload'], job['versions']
    claimed = any(key in part for key in (IMAGE_KEY, IMAGE_HASH) for part in (p, v))
    if not claimed:
        if group_look(asset): raise ValueError('Group image lost its frozen membership policy')
        return False
    expected_p, expected_v = {}, {}
    freeze_image(asset, expected_p, expected_v)
    if (not expected_v or any(p.get(key) != value or v.get(key) != value for key, value in expected_v.items())
            or p.get('aspect') != '16:9'):
        raise ValueError('Group image membership differs from frozen job versions')
    return True


def vehicle_instruction(asset):
    value = asset.get('definition') or {}
    if isinstance(value, str): value = json.loads(value)
    contexts = value.get('vehicle_context', []) if isinstance(value, dict) else []
    if not contexts: return ''
    instructions = ['VEHICLE IN LOCATION: render each supplied stable vehicle identity as an integrated part of this empty location. Preserve its one shared exterior/cabin design across all scenes. Never introduce a standalone vehicle reference sheet, person or driver.']
    for context in contexts:
        design = context.get('shared_vehicle_design')
        if not isinstance(design, dict): continue
        instructions.append(json.dumps({'vehicle_key': context['vehicle_key'],
            'view_context': context['view_context'], 'source_facts': context['visual_identity'],
            'shared_design': design}, ensure_ascii=False, sort_keys=True))
    return '\n'.join(instructions)


# Bind the complete structured generation and image contracts, not only a label.
FINGERPRINT = hashlib.sha256(('\n'.join((POLICY, RULE, SCAN_RULE, WORLD_RULE,
    GROUP_IMAGE_RULE))).encode('utf8')).hexdigest()
