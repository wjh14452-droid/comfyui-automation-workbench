"""Conservative storyboard projections and single-owner request assembly."""
from copy import deepcopy
import re

# Only explicit episode-qualified evidence can be scoped safely. Bare paragraph
# IDs may recur between episodes and are retained, as are all design fields.
_QUALIFIED = re.compile(r'^(EP\d+):P\d+$')


SCENE_REFERENCE_INSTRUCTION = (
    '\nUse formal_scene_relationships.episode.scenes as the reference plan. Find the current scene by '
    'its source_paragraph_ids before choosing a binding. For people actually in frame use only their '
    'binding_refs from that scene. Carry the same person and LOOK across shots and segment cuts. '
    'Change a look only at a source-backed change of dress, physical form or timeline. '
    'Keep each turn with its source speaker through listener reactions, quoted names and costume changes. '
    'The episode directory is for lookup by ID. Select the actual '
    'location_ref and required explicit prop_refs from the same scene. The main location is not a fallback for '
    'characters whose action occurs in a separately established location. Use location_evidence and the character '
    'location_refs to choose the location for those paragraphs. Use a prop image only when that exact '
    'item appears in this shot. A prop that is merely discussed, absent, or has no locked image stays out of '
    'prop_refs; retain any depicted physical object and action in the plan. The scene cast and locations describe '
    'eligibility within a scene, so a nearby room or an off-camera person does not supply a shot image. '
    'In a continuing scene, reuse a group only if the current scene has locked that group and its LOOK; '
    'a shared LOCATION alone does not extend the previous cast. Show the locked group only in shots whose framing includes it. '
    'When an older scene does not declare prop_refs, keep the existing source-supported prop rules. '
    'voice_refs describe speaking identities only. Asset reference_status reports media availability; '
    'keep the correct locked ID when its image is unavailable so it can be supplied later. '
    'The reference plan is input only. Use the existing output schema.'
)


def apply_scene_reference_instruction(system, payload):
    scenes = ((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('scenes')
    if not scenes:
        return system
    system = system.replace(
        'eligible_binding_refs and visual_binding_directory issue the currently selectable visual identities.',
        'eligible_binding_refs and visual_binding_directory list identities issued for the episode; '
        'formal_scene_relationships.episode.scenes determines their eligibility in each shot.')
    system = re.sub(r'\nUse formal_scene_relationships\.episode\.scenes as the reference plan\.[^\n]*', '', system)
    return system + SCENE_REFERENCE_INSTRUCTION


def constrain_storyboard_prop_schema(payload, response_format, *, restore_empty=False):
    """Expose only the union of the episode's locked prop-image assignments."""
    episode = ((payload.get('formal_scene_relationships') or {}).get('episode') or {})
    scenes = list(_rows(episode.get('scenes')))
    if (not scenes or episode.get('unresolved') or any((payload.get('input_unresolved_hints') or {}).values())
            or any(not isinstance(scene.get('prop_refs'), list)
                   or any(not isinstance(ref, str) or not ref for ref in scene['prop_refs']) for scene in scenes)):
        return
    prop_ids = {asset.get('asset_id') for asset in _rows(payload.get('asset_roster')) if asset.get('asset_type') == 'PROP'}
    allowed = {ref for scene in scenes for ref in _distinct_refs(scene['prop_refs'])}
    if not allowed <= prop_ids:
        return

    def visit(node):
        if isinstance(node, dict):
            refs = node.get('properties', {}).get('prop_refs') if isinstance(node.get('properties'), dict) else None
            if isinstance(refs, dict) and refs.get('type') == 'array':
                if allowed:
                    refs['items']['enum'] = sorted(allowed)
                    if restore_empty and refs.get('maxItems') == 0:
                        refs.pop('maxItems')
                else:
                    refs['maxItems'] = 0
                    refs['items'].pop('enum', None)
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(response_format)


def _distinct_refs(value):
    return list(dict.fromkeys(ref for ref in value if isinstance(ref, str) and ref)) if isinstance(value, list) else []


def _rows(value):
    return (row for row in value if isinstance(row, dict)) if isinstance(value, list) else ()


def scene_reference_index(project, *, episode_id=None, asset_id=None):
    """Trace registered image assets to current scene assignments without opening files."""
    from .assets import catalog
    from .presence import presence_type
    from group_vehicle_asset_policy import look_allows_person

    by_id = catalog(project)
    table = project.get('relationships')
    relations = table.get('episodes') if isinstance(table, dict) else {}
    if not isinstance(relations, dict):
        relations = {}
    if episode_id is not None:
        relations = {episode_id: relations.get(episode_id)}
    from .scene_timeline import resolve
    relations=resolve(project,relations)
    episodes = {}
    by_asset = {}
    for eid, episode in relations.items():
        if not isinstance(episode, dict):
            continue
        projected_scenes = []
        for scene in _rows(episode.get('scenes')):
            if not isinstance(scene.get('scene_id'), str):
                continue
            locations = [ref for ref in _distinct_refs(scene.get('location_refs'))
                         if by_id.get(ref, {}).get('asset_type') == 'LOCATION']
            props = [ref for ref in _distinct_refs(scene.get('prop_refs'))
                     if by_id.get(ref, {}).get('asset_type') == 'PROP']
            people = []
            voices = {}
            for person in _rows(scene.get('people')):
                if not isinstance(person.get('person_ref'), str):
                    continue
                ref = person['person_ref']
                if by_id.get(ref, {}).get('asset_type') != 'CHARACTER':
                    continue
                presence = presence_type(person)
                if presence == 'offscreen':
                    voices[ref] = None
                # Older locked relationship rows used a LOOK assignment to record
                # visual presence. An explicit invalid marker supplies no evidence.
                if presence != 'visible' and (presence is not None or person.get('presence_type') is not None):
                    continue
                looks = []
                for look in _distinct_refs(person.get('look_refs')):
                    try:
                        if look_allows_person(by_id.get(look, {}), ref):
                            looks.append(look)
                    except (ValueError, TypeError, KeyError):
                        continue
                if looks:
                    people.append({'person_ref': ref, 'look_refs': looks})
            image_refs = list(dict.fromkeys(locations + [look for person in people for look in person['look_refs']] + props))
            if asset_id is not None and asset_id not in image_refs:
                continue
            summary = {'scene_id': scene['scene_id'], 'location_refs': locations, 'people': people,
                       'prop_refs': props, 'voice_refs': list(voices)}
            projected_scenes.append(summary)
            for ref in image_refs:
                if asset_id is None or ref == asset_id:
                    by_asset.setdefault(ref, []).append(
                        {'episode_id': eid, 'scene_id': scene['scene_id'], 'asset_type': by_id[ref]['asset_type']})
        if projected_scenes or asset_id is None:
            episodes[eid] = {'scenes': projected_scenes}
    return {'episodes': episodes, 'by_asset': by_asset}


def _binding_lookup(payload):
    bindings = {}
    for row in payload.get('visual_binding_directory', []):
        if not row.get('binding_ref'):
            continue
        for person_ref in {row.get('person_ref'), row.get('character_id')} - {None}:
            bindings.setdefault((person_ref, row.get('look_ref')), []).append(row['binding_ref'])
    return bindings


def _binding_refs(bindings, person, looks):
    return list(dict.fromkeys(ref for look in looks for ref in bindings.get((person, look), [])))


def missing_scene_bindings(payload):
    """Check the actual issued directory against the frozen visible cast."""
    from .presence import presence_type
    scenes = ((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('scenes', [])
    bindings = _binding_lookup(payload)
    assets = {row['asset_id']: row for row in payload.get('asset_roster', [])}
    issues = []
    for scene in scenes:
        for person in scene.get('people', []):
            if presence_type(person) != 'visible':
                continue
            ref = person.get('person_ref')
            looks = _distinct_refs(person.get('look_refs'))
            if _binding_refs(bindings, ref, looks):
                continue
            name = assets.get(ref, {}).get('name') or ref
            statuses = [{'look_ref': look, 'definition_status': assets.get(look, {}).get('definition_status')}
                        for look in looks]
            issues.append({'code': 'STORYBOARD_BINDING_MISSING', 'scene_id': scene.get('scene_id'),
                           'person_ref': ref, 'looks': statuses,
                           'message': f"{scene.get('scene_id')} 的{name}没有可用的场次造型绑定（{'、'.join(looks) or '未指定造型'}）。"})
    return issues


def fill_retained_scene_bindings(payload):
    """Derive missing lookup IDs in a legacy repair payload from its frozen LOOK rows."""
    from .presence import presence_type

    relations = payload.get('formal_scene_relationships') or {}
    scenes = (relations.get('episode') or {}).get('scenes') or []
    if not scenes:
        return
    bindings = _binding_lookup(payload)
    for scene in scenes:
        for person in _rows(scene.get('people')):
            if 'binding_refs' in person:
                continue
            looks = [] if presence_type(person) in ('offscreen', 'mentioned') else _distinct_refs(person.get('look_refs'))
            person['binding_refs'] = _binding_refs(bindings, person.get('person_ref'), looks)


def attach_scene_reference_plan(payload, project, episode_id):
    """Extend the existing scene rows with their issued executable binding IDs."""
    relations = payload.get('formal_scene_relationships') or {}
    scenes = (relations.get('episode') or {}).get('scenes') or []
    if not scenes:
        return
    plan = scene_reference_index(project, episode_id=episode_id)
    reference_scenes = {scene['scene_id']: scene for scene in plan['episodes'].get(episode_id, {}).get('scenes', [])}
    bindings = _binding_lookup(payload)
    voices_by_paragraph = {}
    for turn in payload.get('required_dialogue', []):
        if turn.get('speaker_ref') and not turn.get('ambiguous_visual'):
            voices_by_paragraph.setdefault(turn.get('source_paragraph_id'), []).append(turn['speaker_ref'])
    for scene in scenes:
        reference_scene = reference_scenes.get(scene.get('scene_id'))
        if reference_scene is None:
            continue
        if isinstance(scene.get('prop_refs'), list):
            scene['prop_refs'] = reference_scene['prop_refs']
        looks = {row['person_ref']: row['look_refs'] for row in reference_scene['people']}
        for person in scene.get('people', []):
            ref = person.get('person_ref')
            person['binding_refs'] = _binding_refs(bindings, ref, looks.get(ref, []))
        scene['voice_refs'] = list(dict.fromkeys(reference_scene['voice_refs'] + [
            speaker for paragraph in scene.get('source_paragraph_ids', [])
            for speaker in voices_by_paragraph.get(paragraph, [])]))


def attach_scene_image_status(payload, media, project, episode_id):
    """Check only image IDs planned in this episode through the video selector."""
    ids = scene_reference_index(project, episode_id=episode_id)['by_asset']
    if not ids:
        return
    state = media._project_media(project['id']).get('assets', {})
    mode = media._profile('video')['mode']
    for row in _rows(payload.get('asset_roster')):
        aid = row.get('asset_id')
        if aid not in ids:
            continue
        record = state.get(aid, {})
        candidates = record.get('candidates') or []
        selected = next((item for item in candidates if item.get('id') == record.get('selected_candidate_id')), None)
        if not candidates:
            status = 'not_uploaded'
        elif selected and selected.get('status') == 'APPROVED':
            try:
                current, error = media._selected(project, aid, mode)
                status = 'approved' if current and error is None else 'unavailable'
            except (OSError, KeyError):
                status = 'unavailable'
        elif any(item.get('status') == 'PENDING_REVIEW' for item in candidates):
            status = 'pending_review'
        elif any(item.get('status') == 'APPROVED' for item in candidates):
            status = 'not_selected'
        else:
            status = 'not_approved'
        row['reference_status'] = status


def episode_unresolved_hints(table, episode_id):
    episodes=table.get('episodes',{}) if isinstance(table,dict) else {}
    entry=episodes.get(episode_id,{}) if isinstance(episodes,dict) else {}
    return {episode_id:deepcopy(entry.get('unresolved',[])) if isinstance(entry,dict) else []}


def project_storyboard_payload(payload, episode_id):
    return _project_evidence(deepcopy(payload), episode_id)


def _project_evidence(result, episode_id):
    roster = result.get('asset_roster')
    if not isinstance(roster, list) or not re.fullmatch(r'EP\d+', str(episode_id)):
        return result
    def current_or_unqualified(item):
        return (not isinstance(item, str) or not (match := _QUALIFIED.fullmatch(item))
                or match.group(1) == episode_id)
    for asset in roster:
        if not isinstance(asset, dict):continue
        if isinstance(asset.get('evidence'), list):
            asset['evidence'] = [item for item in asset['evidence'] if current_or_unqualified(item)]
        definition=asset.get('definition')
        usage=definition.get('usage_rules') if isinstance(definition,dict) else None
        if isinstance(usage,dict) and isinstance(usage.get('evidence_paragraph_ids'),list):
            usage['evidence_paragraph_ids']=[item for item in usage['evidence_paragraph_ids'] if current_or_unqualified(item)]
    return result


def scope_episode_assets(payload, response_format, episode_id):
    return _scope_assets(deepcopy(payload), episode_id), deepcopy(response_format)


def project_episode_input(payload, episode_id):
    """Only for a fresh outgoing payload. Standalone projections copy their input."""
    _project_evidence(payload, episode_id)
    _scope_assets(payload, episode_id)


def _references(payload):
    def strings(value):
        if isinstance(value,str):yield value
        elif isinstance(value,dict):
            for child in value.values():yield from strings(child)
        elif isinstance(value,list):
            for child in value:yield from strings(child)
    return {s for key,value in payload.items() if key not in ('asset_roster','input_unresolved_hints') for s in strings(value)}


def _eligible_here(usage, episode_id):
    episodes=usage.get('episode_ids') if isinstance(usage,dict) else None
    return (not isinstance(episodes,list) or not episodes
            or not all(isinstance(e,str) and re.fullmatch(r'EP\d+',e) for e in episodes)
            or any(int(e[2:])==int(episode_id[2:]) for e in episodes))


def _episode_scenes(result, episode_id, *, confirmed=False):
    relations=result.get('formal_scene_relationships')
    episode=relations.get('episode') if isinstance(relations,dict) else None
    scenes=episode.get('scenes') if isinstance(episode,dict) else None
    if (not isinstance(result.get('asset_roster'),list) or not isinstance(scenes,list)
        or not scenes or not re.fullmatch(r'EP\d+',str(episode_id))):return []
    if confirmed:
        hints=result.get('input_unresolved_hints') or {}
        units=result.get('source_units')
        if (not isinstance(hints,dict) or any(hints.values()) or episode.get('unresolved')
            or not isinstance(units,list) or not units
            or any(not isinstance(x,dict) or not isinstance(x.get('text'),str) for x in units)):return []
    return scenes


def _scope_assets(result, episode_id):
    """Keep uncertain locations, offscreen identities and group assets."""
    if not _episode_scenes(result, episode_id):return result
    referenced=_references(result)
    retained=[]
    for row in result['asset_roster']:
        if not isinstance(row,dict) or row.get('asset_type')!='LOCATION':
            retained.append(row);continue
        usage=row.get('definition',{}).get('usage_rules',{}) if isinstance(row.get('definition'),dict) else {}
        if row.get('asset_id') in referenced or _eligible_here(usage, episode_id):retained.append(row)
    result['asset_roster']=retained
    _scope_bound_people(result, episode_id)
    return _scope_bound_props(result, episode_id)


def scope_bound_people(payload, episode_id):
    return _scope_bound_people(deepcopy(payload), episode_id)


def _scope_bound_people(result, episode_id):
    """Use confirmed current-episode bindings; retain uncertain or group cases."""
    roster=result.get('asset_roster');people=result.get('person_roster')
    scenes=_episode_scenes(result, episode_id, confirmed=True)
    if not scenes or not isinstance(people,list) or not isinstance(result.get('visual_binding_directory'),list):return result
    if any(not isinstance(x,dict) or not isinstance(x.get('people'),list)
           or not isinstance(x.get('source_paragraph_ids'),list) or not x['source_paragraph_ids'] for x in scenes):return result
    if any(not isinstance(x,dict) or x.get('asset_type') in ('GROUP','CROWD','GROUP_LOOK','VOICE')
           or (isinstance(x.get('definition'),dict) and any(k in x['definition'] for k in ('members','group_members','fixed_members')))
           for x in roster):return result
    required_people=set();required_looks=set()
    def collect(value):
        if isinstance(value,dict):
            for key,child in value.items():
                if key in ('person_ref','speaker_ref','character_id','addressee_ref') and isinstance(child,str):required_people.add(child)
                elif key=='look_ref' and isinstance(child,str):required_looks.add(child)
                elif key=='look_refs' and isinstance(child,list):required_looks.update(x for x in child if isinstance(x,str))
                collect(child)
        elif isinstance(value,list):
            for child in value:collect(child)
    for key in ('visual_binding_directory','formal_scene_relationships','required_dialogue','speaker_roster','nonvisual_scene_people','source_scene_roster'):
        collect(result.get(key))
    # A name within an actual source turn is spoken content, not evidence of
    # that person's presence. Keep the source and speech ledger verbatim.
    spoken_by_paragraph={}
    for turn in result.get('required_dialogue',[]):
        if isinstance(turn,dict) and isinstance(turn.get('text'),str) and turn['text']:
            spoken_by_paragraph.setdefault(turn.get('source_paragraph_id'),set()).add(turn['text'])
    visual_text=[]
    for row in result['source_units']:
        if row.get('analysis_only') or row.get('kind')=='dialogue':
            continue
        text=row['text']
        for speech in sorted(spoken_by_paragraph.get(row.get('paragraph_id'),()),key=len,reverse=True):
            if text.count(speech)==1:
                text=text.replace(speech,' ',1)
        visual_text.append(text)
    source='\n'.join(visual_text).casefold()
    for person in people:
        if not isinstance(person,dict) or not isinstance(person.get('person_ref'),str):return result
        aliases=[person.get('name'),*(person.get('names_and_aliases') or [])]
        if not any(isinstance(alias,str) and alias.strip() for alias in aliases):return result
        for alias in aliases:
            if not isinstance(alias,str) or not alias.strip():continue
            alias=alias.strip().casefold()
            if (re.search(r'(?<!\w)'+re.escape(alias)+r'(?!\w)',source) if alias.isascii() else alias in source):
                required_people.add(person['person_ref']);break
    asset_by_id={x.get('asset_id'):x for x in roster}
    person_ids={x.get('person_ref') for x in people}|{x.get('character_id') for x in people}
    if not required_people.issubset(person_ids) or any(ref not in asset_by_id for ref in required_looks):return result
    parents_with_bound_look={asset_by_id[ref].get('parent_asset_id') for ref in required_looks}
    projected=[]
    for asset in roster:
        typ,aid,parent=asset.get('asset_type'),asset.get('asset_id'),asset.get('parent_asset_id')
        if typ=='CHARACTER' and aid not in required_people:continue
        if typ=='LOOK' and isinstance(parent,str) and parent and aid not in required_looks:
            if parent not in required_people or parent in parents_with_bound_look:continue
        projected.append(asset)
    retained_ids={x.get('asset_id') for x in projected}
    projected_people=[]
    for person in people:
        if person.get('person_ref') not in required_people and person.get('character_id') not in required_people:continue
        person=deepcopy(person)
        if isinstance(person.get('owned_look_refs'),list):person['owned_look_refs']=[x for x in person['owned_look_refs'] if x in retained_ids]
        projected_people.append(person)
    result['asset_roster']=projected;result['person_roster']=projected_people
    return result


def scope_bound_props(payload, episode_id):
    return _scope_bound_props(deepcopy(payload), episode_id)


def _scope_bound_props(result, episode_id):
    """Use explicit scene prop bindings only; legacy/incomplete tables fall back."""
    scenes=_episode_scenes(result, episode_id, confirmed=True)
    if not scenes:return result
    if any(not isinstance(s,dict) or not isinstance(s.get('prop_refs'),list)
           or any(not isinstance(ref,str) for ref in s['prop_refs']) for s in scenes):return result
    roster=result['asset_roster']
    props={x.get('asset_id'):x for x in roster if isinstance(x,dict) and x.get('asset_type')=='PROP'}
    bound={ref for scene in scenes for ref in scene['prop_refs']}
    if not bound.issubset(props):return result
    explicit=_references(result)
    source='\n'.join(x['text'] for x in result['source_units']).casefold()
    projected=[]
    for asset in roster:
        if not isinstance(asset,dict) or asset.get('asset_type')!='PROP':projected.append(asset);continue
        aid=asset.get('asset_id');definition=asset.get('definition') or {};usage=definition.get('usage_rules') if isinstance(definition,dict) else None
        name=asset.get('name');source_name=definition.get('source_name') if isinstance(definition,dict) else None
        terms={x.strip().casefold() for x in (name,source_name) if isinstance(x,str) and x.strip()}
        terms.update(x.rsplit('的',1)[-1] for x in tuple(terms) if '的' in x and len(x.rsplit('的',1)[-1])>=2)
        mentioned=any((re.search(r'(?<!\w)'+re.escape(t)+r'(?!\w)',source) if t.isascii() else t in source) for t in terms)
        if aid in bound or aid in explicit or mentioned or not terms or _eligible_here(usage, episode_id):
            projected.append(asset)
    result['asset_roster']=projected
    return result
