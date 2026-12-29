"""Reconcile explicit cast evidence without rewriting a shot or a source turn."""
from copy import deepcopy
import re

from .presence import presence_type

_VISIBLE_ACTION = re.compile(
    r'^(?:\s*(?:跟在|追上|追来|走(?:进|来|到|出|过|向)|跑(?:进|来|到|出|过|向)|'
    r'站(?:在|起|定)|坐(?:在|下)|起身|转身|回头|抬(?:头|手)|低头|点头|摇头|'
    r'伸手|推开|拉住|抓住|拿起|放下|抱住|转向|看向|走近|进门|推门|跨步|'
    r'enters\b|steps\b|walks\b|runs\b|sits\b|stands\b|turns\b|nods\b|reaches\b|follows\b))',
    re.I,
)
_VISUAL_EXCLUSION = re.compile(r'画外|不入画|未出镜|画面之外|镜头之外|不在画面|off[ -]?screen|out of frame|not visible', re.I)
_VISIBLE_ARRIVAL = re.compile(r'^(?:正|正在)?(?:一步步|缓缓|快步|径直|慢慢)?(?:往[^，。；！？]{1,12})?(?:走来|迎面走来|走近|走进|跑来|奔来|逼近|出现|进来|站在|站定|陆续上岸)')


def _scenes(payload):
    return (payload.get('formal_scene_relationships', {}).get('episode') or {}).get('scenes', [])


def _alias_index(payload):
    from .shot_identity import roster_labels
    names = {}
    for row in payload.get('person_roster', []):
        ref = row.get('person_ref')
        if not ref:
            continue
        for label in roster_labels(row):
            alias = label.split('（', 1)[0].strip().casefold()
            if len(alias) >= 2:
                names.setdefault(alias, set()).add(ref)
    return names


def _mentions(text, aliases):
    text = text.casefold()
    return any(re.search(r'(?<!\w)' + re.escape(a) + r'(?!\w)', text) if a.isascii() else a in text
               for a in aliases)


def _explicit_action(unit, aliases):
    if unit.get('kind') != 'action' or unit.get('analysis_only'):
        return False
    text = unit['text'].lstrip(' \t▲△●【[（(').casefold()
    return not _VISUAL_EXCLUSION.search(text) and any(
        text.startswith(alias) and _VISIBLE_ACTION.match(text[len(alias):]) for alias in aliases)


def _has_source_presence(units, turns, ids, person, aliases):
    return (any(t.get('speaker_ref') == person and t.get('source_paragraph_id') in ids
                and t.get('voice_mode') == 'spoken' for t in turns)
            or any(_mentions(u.get('text', ''), aliases)
                   for u in units if u.get('paragraph_id') in ids
                   and u.get('kind') not in ('dialogue', 'episode', 'blank', 'context') and not u.get('analysis_only')))


def _first_entrances(payload, scene, units, names):
    """Use a unique owned look only for a catalogue-anchored on-camera entrance."""
    if len(scene['location_refs']) != 1:
        return []
    sid = scene['scene_id']
    existing = {p['person_ref'] for p in scene['people']}
    existing.update(p['person_ref'] for row in payload.get('nonvisual_scene_people', [])
                    if row['scene_id'] == sid for p in row.get('people', []))
    episode = payload.get('episode_id')
    from .missing_look import definition
    prefix = str(episode)+':'
    location, = scene['location_refs']
    paragraphs = set(scene['source_paragraph_ids'])
    result = []
    for asset in payload.get('asset_roster', []):
        if asset.get('asset_type') != 'CHARACTER' or asset['asset_id'] in existing:
            continue
        person = asset['asset_id']
        data = definition(asset)
        usage = data.get('usage_rules')
        usage = usage if isinstance(usage, dict) else {}
        evidence = [ref[len(prefix):] for refs in (asset.get('evidence'), usage.get('evidence_paragraph_ids'))
                    if isinstance(refs, list) for ref in refs
                    if isinstance(ref, str) and ref.startswith(prefix) and ref[len(prefix):] in paragraphs]
        if not evidence:
            continue
        issued = {(b['look_ref'], b['binding_ref']) for b in payload.get('visual_binding_directory', [])
                  if b.get('person_ref') == b.get('character_id') == person and b.get('look_ref') and b.get('eligible')}
        if len(issued) != 1:
            continue
        unique_aliases = [name for name, owners in names.items() if owners == {person}]
        anchors = []
        for pid in dict.fromkeys(evidence):
            unit = units.get(pid)
            if not unit or unit.get('kind') != 'action' or unit.get('analysis_only'):
                continue
            body = unit['text'].casefold()
            if not _VISUAL_EXCLUSION.search(body) and any(
                    _explicit_action(unit, [alias]) or any(_VISIBLE_ARRIVAL.match(tail)
                      for tail in body.split(alias)[1:]) for alias in unique_aliases):
                anchors.append(pid)
        if anchors:
            (look, binding), = issued
            result.append({'scene_id': sid, 'person_ref': person, 'binding_ref': binding,
                           'source_paragraph_ids': anchors,
                           'entry': {'person_ref': person, 'presence_type': 'visible', 'look_refs': [look],
                                     'location_refs': [location], 'presence_rule': '原稿出镜动作 ' + '、'.join(anchors)}})
    return result


def restrict_candidates(request):
    """Drop episode-wide binding options with neither scene nor source support."""
    payload = request['payload']
    scenes = _scenes(payload)
    if not scenes or set(payload.get('locked_scene_cast_ids', [])) != {s['scene_id'] for s in scenes}:
        return
    if (payload.get('formal_scene_relationships', {}).get('episode') or {}).get('unresolved'):
        return
    units = payload.get('source_units', [])
    if not units:
        return
    ids = {u['paragraph_id'] for u in units}
    names = _alias_index(payload)
    cast = {p['person_ref'] for s in scenes for p in s.get('people', []) if presence_type(p) == 'visible'}
    allowed = set()
    for row in payload.get('visual_binding_directory', []):
        ref, person = row['binding_ref'], row['person_ref']
        aliases = {a for a, owners in names.items() if person in owners}
        if (not aliases or row.get('character_id') != person or person in cast
                or _has_source_presence(units, payload.get('required_dialogue', []), ids, person, aliases)):
            allowed.add(ref)
    schema = request['response_format']['json_schema']['schema']
    segment = schema['properties']['segments']['items']['properties']['segment']['properties']
    visible = segment['shots']['items']['properties'].get('visible_characters', {})
    appearance = schema['properties'].get('appearance_candidates', {})
    for array in (visible, appearance):
        ref = array.get('items', {}).get('properties', {}).get('binding_ref', {})
        enum = ref.get('enum')
        if not enum:
            continue
        retained = [value for value in enum if value in allowed]
        if retained:
            ref['enum'] = retained
        else:
            ref.pop('enum')
            array['maxItems'] = 0
    refs = payload.get('appearance_candidate_binding_refs')
    if isinstance(refs, list):
        payload['appearance_candidate_binding_refs'] = [ref for ref in refs if ref in allowed]
    payload['visual_binding_directory'] = [b for b in payload['visual_binding_directory'] if b['binding_ref'] in allowed]
    for person in payload.get('person_roster', []):
        if isinstance(person.get('eligible_binding_refs'), list):
            person['eligible_binding_refs'] = [ref for ref in person['eligible_binding_refs'] if ref in allowed]


def source_additions(request):
    """Reconcile only uniquely evidenced entrants with an already issued look."""
    payload = request['payload']
    scenes = _scenes(payload)
    if not scenes or set(payload.get('locked_scene_cast_ids', [])) != {s['scene_id'] for s in scenes}:
        return []
    aliases = _alias_index(payload)
    units = {u['paragraph_id']: u for u in payload['source_units']}
    from .scene_reference_integrity import _time_by_paragraph
    times = _time_by_paragraph(payload.get('issued_scene_evidence', {}), list(units.values()))
    bindings = {(b['person_ref'], b.get('look_ref')): b['binding_ref']
                for b in payload.get('visual_binding_directory', []) if b.get('character_id') == b.get('person_ref')}
    nonvisual = {row['scene_id']: {p['person_ref'] for p in row.get('people', [])}
                 for row in payload.get('nonvisual_scene_people', [])}
    found = []
    for previous, scene in zip(scenes, scenes[1:]):
        locations = scene['location_refs']
        if len(locations) != 1 or scene.get('time_layer') != previous.get('time_layer'):
            continue
        previous_times = {times[pid] for pid in previous['source_paragraph_ids'] if pid in times}
        scene_times = {times[pid] for pid in scene['source_paragraph_ids'] if pid in times}
        if previous_times and scene_times and (previous_times != scene_times or len(scene_times) != 1):
            continue
        existing = {person['person_ref'] for person in scene['people']} | nonvisual.get(scene['scene_id'], set())
        for person in previous['people']:
            ref = person['person_ref']
            looks = person.get('look_refs', [])
            if (ref in existing or presence_type(person) != 'visible' or len(looks) != 1
                    or locations[0] not in person.get('location_refs', []) or (ref, looks[0]) not in bindings):
                continue
            names = {name for name, owners in aliases.items() if owners == {ref}}
            anchors = [pid for pid in scene['source_paragraph_ids']
                       if pid in units and _explicit_action(units[pid], names)]
            if anchors:
                found.append({'scene_id': scene['scene_id'], 'person_ref': ref,
                              'binding_ref': bindings[ref, looks[0]], 'source_paragraph_ids': anchors,
                              'entry': {'person_ref': ref, 'presence_type': 'visible', 'look_refs': list(looks),
                                        'location_refs': list(locations), 'presence_rule': '原稿出镜动作 ' + '、'.join(anchors)}})
                existing.add(ref)
    occupied = {(row['scene_id'], row['person_ref']) for row in found}
    return found + [row for scene in scenes for row in _first_entrances(payload, scene, units, aliases)
                    if (row['scene_id'], row['person_ref']) not in occupied]


def request_with_additions(request, additions):
    if not additions:
        return request
    payload = {**request['payload'], 'formal_scene_relationships': deepcopy(request['payload']['formal_scene_relationships'])}
    scenes = {s['scene_id']: s for s in _scenes(payload)}
    for repair in additions:
        scene = scenes[repair['scene_id']]
        if 'prop_ref' in repair:
            if repair['prop_ref'] not in scene['prop_refs']:
                scene['prop_refs'].append(repair['prop_ref'])
            continue
        person = repair['person_ref']
        people = scene['people']
        if any(row['person_ref'] == person for row in people):
            continue
        people.append({**deepcopy(repair['entry']), 'binding_refs': [repair['binding_ref']]})
    return {**request, 'payload': payload, 'scene_cast_reconciled': True}


def apply_to_project(project, episode_id, additions):
    """Prepare the exact episode relation update for the worker transaction."""
    from group_vehicle_asset_policy import look_allows_person
    from .assets import catalog

    entry = deepcopy(project.get('relationships', {}).get('episodes', {}).get(episode_id))
    if not entry:
        return None
    scenes = {s['scene_id']: s for s in entry['scenes']}
    assets = catalog(project)
    from .scene_prop_repair import selected_ids
    eligible_props = selected_ids(project)
    if eligible_props is None:
        eligible_props = {ref for scene in scenes.values() for ref in (scene.get('prop_refs') or [])}
    for repair in additions:
        scene = scenes.get(repair['scene_id'])
        if 'prop_ref' in repair:
            from .scene_prop_repair import apply
            if not scene or not apply(scene, assets, episode_id, repair, eligible=eligible_props):
                return None
            evidence = scene.setdefault('source_evidence_ids', [])
            evidence.extend(pid for pid in repair['source_paragraph_ids'] if pid not in evidence)
            continue
        person = repair['person_ref']
        row = repair['entry']
        if (not scene or assets.get(person, {}).get('asset_type') != 'CHARACTER'
                or not look_allows_person(assets.get(row['look_refs'][0], {}), person)
                or not set(row['location_refs']) <= set(scene.get('location_refs', []))
                or not set(repair['source_paragraph_ids']) <= set(scene['source_paragraph_ids'])
                or any(existing['person_ref'] == person for existing in scene['people'])):
            return None
        scene['people'].append(deepcopy(row))
        evidence = scene.setdefault('source_evidence_ids', [])
        evidence.extend(pid for pid in repair['source_paragraph_ids'] if pid not in evidence)
    return entry


def reconcile(candidate, request, *, add_missing=False):
    """Return only provable changes, leaving ambiguous evidence for ordinary repair."""
    from .scene_look_integrity import issues

    payload = request['payload']
    scenes = {s['scene_id']: s for s in _scenes(payload)}
    conflicts = [r for r in issues(candidate, request) if r.get('outside_scene_cast')]
    if not conflicts:
        return [], []
    names = _alias_index(payload)
    units = {u['paragraph_id']: u for u in payload.get('source_units', [])}
    turns = {t['turn_ref']: t for t in payload.get('required_dialogue', [])}
    bindings = {b['binding_ref']: b for b in payload.get('visual_binding_directory', [])}
    removals, additions = [], {}
    entrance_by_scene = {
        (scene_id, row['person_ref'], row['binding_ref']): row
        for scene_id in {r['scene_id'] for r in conflicts}
        for row in _first_entrances(payload, scenes[scene_id], units, names)
    } if add_missing else {}
    # Classify from the frozen inputs first. One added actor can cover several affected shots.
    for conflict in conflicts:
        person, ref, scene_id = (conflict[k] for k in ('person_ref', 'binding_ref', 'scene_id'))
        si, hi = conflict['segment_index'], conflict['shot_index']
        row = candidate['segments'][si]
        segment = row.get('segment', row)
        shot = segment['shots'][hi]
        scene = scenes[scene_id]
        binding = bindings[ref]
        aliases = {a for a, owners in names.items() if person in owners}
        if not aliases or binding.get('character_id') != person:
            continue
        scene_ids = set(scene['source_paragraph_ids'])
        shot_scene = shot.get('scene_ref')
        entrant = entrance_by_scene.get((scene_id, person, ref))
        if entrant and shot_scene in entrant['entry']['location_refs'] and set(entrant['source_paragraph_ids']).intersection(shot.get('source_paragraph_ids', [])):
            addition = additions.setdefault((scene_id, person), {**conflict, **entrant, 'affected_shots': []})
            addition['affected_shots'].append([si, hi])
            continue
        unique_aliases = {a for a in aliases if names[a] == {person}}
        anchors = [pid for pid in shot.get('source_paragraph_ids', []) if pid in scene_ids and pid in units
                   and _explicit_action(units[pid], unique_aliases)]
        if add_missing and anchors and shot_scene in scene.get('location_refs', []):
            compatible = {look for other in scenes.values() if other is not scene
                          and other.get('time_layer') == scene.get('time_layer')
                          for b in other.get('people', []) if b.get('person_ref') == person
                          and presence_type(b) == 'visible' and shot_scene in b.get('location_refs', [])
                          for look in b.get('look_refs', [])}
            look = binding.get('look_ref')
            if look and compatible == {look}:
                key = scene_id, person
                entry = {'person_ref':person, 'presence_type':'visible', 'look_refs':[look],
                         'location_refs':[shot_scene], 'presence_rule':'原稿出镜动作 '+ '、'.join(anchors)}
                addition = additions.setdefault(key, {**conflict, 'entry':entry,
                    'source_paragraph_ids':anchors, 'affected_shots':[]})
                if addition['entry']['location_refs'] == [shot_scene]:
                    addition['affected_shots'].append([si, hi])
                continue
        if _has_source_presence(units.values(), turns.values(), scene_ids, person, aliases):
            continue
        prose = ' '.join(str(shot.get(k, '')) for k in ('director_plan', 'description', 'video_direction'))
        if ref in prose or person in prose or _mentions(prose, aliases):
            continue
        if any((line.get('speaker_choice') or turns.get(line.get('turn_ref'), {}).get('speaker_ref')) == person
               or line.get('addressee_ref') == person for line in shot.get('dialogue', [])):
            continue
        if any(row.get('person_ref') == person for row in (segment.get('end_state') or {}).get('person_states', [])):
            continue
        shot['visible_characters'] = [row for row in shot['visible_characters'] if row.get('binding_ref') != ref]
        removals.append(conflict)
    return removals, list(additions.values())
