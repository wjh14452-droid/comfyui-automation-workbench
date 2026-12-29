"""Assemble the effective video prompt once for preview, editing and dispatch."""
import hashlib
import json
import re
from . import video_english_metadata as metadata
from .prompt_compaction import compact_generated_retention, compact_prompt, refresh_reference_voice_prose
from .video_prompt_language import manual_labels, validate_prompt
from .video_reference_binding import validate_final_ordinals
from .video_six_fields import look_subject, compile_fields, compile_manual_prompt, refresh_sound_rules, render_fields, speech_cadence
from .wardrobe_guard import clean_visual, pictured_subjects


_SUBJECT_PICTURE = re.compile(r'^(<Subject (\d+)>) is [^\r\n]+? (?:in|from) (<Picture \d+>)(?=[\s;,.:]|$)[^\r\n]*', re.M)
_SHOT_HEADER = re.compile(r'^\[Shot (\d+)\][^\r\n]*\r?\n', re.M)


def _event_outfit(project, episode_id, wire, image, match):
    """A single portrait may stand for the face, but never impose its
    conflicting medical/sleep outfit on an explicitly dressed participant.
    Require the script, that person's scene binding, the visible shot and
    a continuous venue. A wedding setting by itself is not evidence."""
    if not episode_id or not re.search(r'病号服|病服|睡衣|hospital gown|pajamas',image.get('name') or '',re.I):
        return None
    owner = image.get('parent_character_id')
    key = image['asset_id']
    actor = match.get('name') or ''
    actor = re.split(r'[（(]', actor)[0].strip()
    if len(actor)<2:return None
    shots=[s for s in (wire.get('segment') or {}).get('shots',())
           if any(v.get('binding_ref')==match['binding_ref'] for v in s.get('visible_characters',()))]
    locations={s.get('scene_ref') for s in shots}
    if len(locations)!=1 or not all(locations):return None
    sources=project.get('episodes') or []
    ix=next((i for i,ep in enumerate(sources) if ep['id']==episode_id),None)
    if ix is None:return None
    catalog=(project.get('relationships') or {}).get('episodes') or {}
    history=[(ep,scene) for ep in sources[max(0,ix-1):ix+1]
             for scene in catalog.get(ep['id'],{}).get('scenes',())]
    matches={i for i,(ep,scene) in enumerate(history) if ep['id']==episode_id and any(
             set(s.get('source_paragraph_ids') or ()).intersection(scene.get('source_paragraph_ids') or ()) for s in shots)}
    if not matches:return None
    # Only the same individual's explicit clothing is eligible; never use
    # what a nearby bride, groom, or speaker is wearing.
    for i in range(max(matches),-1,-1):
        ep,scene=history[i]
        if (scene.get('time_layer') not in (None,'PRESENT')
                or not locations.intersection(scene.get('location_refs') or ())):break
        people=[p for p in scene.get('people',()) if p.get('person_ref')==owner and p.get('presence_type')=='visible']
        if len(people)!=1 or people[0].get('look_refs')!=[key]:break
        rule=people[0].get('presence_rule') or ''
        if re.search(r'换衣|换下|换回|脱下|睡衣|病号服|次日|翌日|闪回',rule):break
        if not re.search(r'穿|身着|一袭|wearing',rule,re.I):continue
        if i>min(matches):return None
        from . import native
        source=native.scene_header_projection(native.structure(ep['text'],project.get('source_projection_policy')))
        ids=set(scene.get('source_paragraph_ids') or ())
        for row in source.get('blocks',()):
            if row.get('kind')!='action' or row.get('id') not in ids or row.get('analysis_only') or row.get('uncertain'):continue
            cue=re.search(re.escape(actor)+r'(?:此时|仍|已)?(?:穿着|身穿|身着|穿上|一袭)([^。！？；\n]{1,55})',row.get('text',''),re.I)
            if not cue:continue
            for item,eng in ((r'黑色.{0,5}西装(?!裤)','a black suit'), (r'白色.{0,5}西装(?!裤)','a white suit'),
                             (r'婚纱','a wedding gown'),(r'黑色.{0,5}礼服','a black formal outfit')):
                if re.search(item,cue[1]) and re.search(item,rule):
                    tie=' with a bow tie' if '领结' in rule and '领结' in cue[1] else ''
                    return 'Use the face and build only. In this scene this person wears '+eng+tie+'.'
        break
    return None


def attach_costume_directions(wire, project, references, visible, *, episode_id=None, segment_id=None):
    """Optional visual deltas are bound to an approved image and its on-camera owner."""
    policy = project.get('video_reference_directions')
    records = policy.get('looks') if isinstance(policy, dict) else None
    if not isinstance(records, dict):records={}
    excluded = {ref for group in (wire.get('navy_wardrobe_shots') or {}).values() for ref in group}
    entries = {}
    for image, ref in zip(wire['image_directory'], references):
        key = image['asset_id']
        record = records.get(key)
        if image['asset_type'] != 'LOOK' or image.get('shared_group_image'):
            continue
        if key not in records:
            matches = [b for b in visible if b.get('binding_ref') in (image.get('matching_binding_refs') or ())
                       and b.get('look_ref') == key and b.get('person_ref') == image.get('parent_character_id')]
            if len(matches)!=1:continue
            direction = _event_outfit(project,episode_id,wire,image,matches[0])
            if not direction:continue
            record = {'direction':direction,'person_ref':matches[0]['person_ref'],'sha256':ref.get('sha256')}
        if not isinstance(record, dict):continue
        # An identity image may be reused for a scripted outfit only at its
        # assigned appearances. An invalid/empty scope must never become global.
        if any(field in record and (not isinstance(record[field], list) or not current
                or current not in record[field]) for field, current in (
                ('episode_ids', episode_id), ('segment_ids', segment_id))):
            continue
        owner = image.get('parent_character_id')
        matches = image.get('matching_binding_refs') or []
        if (not owner or record.get('person_ref') != owner or key != ref.get('asset_id')
                or not ref.get('sha256') or record.get('sha256') != ref['sha256']
                or image.get('candidate_id') != ref.get('candidate_id')
                or excluded.intersection(matches) or not matches):
            continue
        people = {b.get('person_ref') for b in visible if b.get('binding_ref') in matches and b.get('look_ref') == key}
        direction = record.get('direction')
        if (people == {owner} and isinstance(direction, str)
                and re.fullmatch(r"[A-Za-z][A-Za-z ,.'-]{1,239}", direction)):
            entries[image['tag']] = direction
    if entries:
        wire['costume_directions'] = entries
        wire['execution_instructions'][0] = (
            'Use the exact image directory and keep the face, hair and build of each person. '
            'Use the pictured clothing except for the specified costume changes on that subject.')


def _picture_cast(wire, index):
    images=wire.get('image_directory') or []
    return look_subject(images[int(index)-1] if 1<=int(index)<=len(images) else {})


def _costume_subjects(text, wire):
    changes = wire.get('costume_directions') or {}
    if not changes:
        return text
    def replace(match):
        subject, index, picture = match.groups()
        if picture != f'<Picture {index}>' or picture not in changes:
            return match[0]
        return (f'{subject} is {_picture_cast(wire,index)} in {picture}; keep the face, hair and build. '
                + changes[picture])
    # Restrict substitutions to the reference directory. Locked dialogue and screen text are opaque.
    definitions, separator, body = text.partition('\nsummary:')
    return _SUBJECT_PICTURE.sub(replace, definitions) + separator + body


def _duty_visuals(text, wire):
    from .uniform_visual_rules import NAVY_PLAIN, UNMARKED_VEHICLE, map_visual_prose, mask_locked_text, unmarked_vehicle_prose

    workwear = wire.get('navy_wardrobe_shots') or {}
    vehicles = set(wire.get('navy_vehicle_shots') or ())
    local = wire.get('local_attire_shots') or {}
    if not (workwear or vehicles or local):
        return text
    from .uniform_visual_rules import private_role, refresh_service_lines, private_text_wardrobe
    text = private_text_wardrobe(refresh_service_lines(text), wire)
    bindings = {ref for roles in workwear.values() for ref in roles}
    # A pictured outfit stays authoritative unless this binding has a real scene-specific exception.
    alternate = set(bindings)
    alternate.update(ref for roles in local.values() for mode,group in roles.items()
                     if mode not in ('source','modern','suit') for ref in group)
    private = {v.get('binding_ref') for v in wire.get('visual_binding_directory',())
               if private_role(v.get('name'))}

    bindings.update(ref for roles in local.values() for group in roles.values() for ref in group)
    portraits = {str(index) for index, image in enumerate(wire.get('image_directory') or (), 1)
                 if image.get('asset_type') == 'LOOK' and bindings.intersection(image.get('matching_binding_refs') or ())}

    def identity(match):
        subject, index, picture = match.groups()
        if index not in portraits or picture != f'<Picture {index}>' or picture in (wire.get('costume_directions') or {}):
            return match[0]
        image = wire['image_directory'][int(index)-1]
        actor = f'{subject} is {_picture_cast(wire,index)} in {picture}; '
        refs = set(image.get('matching_binding_refs') or ())
        if refs & alternate:
            return actor + 'retain facial identity, age, hair, build and outfit. Apply only the specific wardrobe changes assigned to this person in the listed shots.'
        job = 'Private protection staff. ' if private.intersection(refs) or private_role(image.get('name')) else ''
        return (actor + job + 'Match the pictured face, hair, age, build and complete outfit exactly in every view. '
                'Keep the same layers, neckline, headwear state and accessories.')

    if portraits:
        definitions, sep, body = text.partition('\nsummary:')
        text = map_visual_prose(definitions, lambda part: _SUBJECT_PICTURE.sub(identity, part)) + sep + body
    hidden = mask_locked_text(text)
    end = hidden.find('\noverall_soundscape:\n')
    if end < 0:
        end = len(text)
    headers = list(_SHOT_HEADER.finditer(hidden, 0, end))
    prefix = text[:headers[0].start() if headers else end]
    parts = [unmarked_vehicle_prose(prefix) if vehicles else prefix]
    for index, match in enumerate(headers):
        limit = headers[index+1].start() if index+1 < len(headers) else end
        shot, body = match[1], text[match.end():limit]
        if shot in workwear:
            body = map_visual_prose(body, lambda part: part.replace(
                'Cap front, chest, shoulders and sleeves are solid unmarked fabric.', NAVY_PLAIN))
        if shot in vehicles:
            body = unmarked_vehicle_prose(body)
            if UNMARKED_VEHICLE not in body:
                body = UNMARKED_VEHICLE + '\n' + body
        parts.extend((text[match.start():match.end()], body))
    tail = text[end:]
    parts.append(unmarked_vehicle_prose(tail) if vehicles else tail)
    return ''.join(parts)


def apply_queued_duty_visuals(request, project, row):
    """Refresh only the visual directions of a video that has not been sent."""
    from .uniform_visual_rules import domestic_modern_wardrobe, navy_vehicle_shots

    assembly = request.get('prompt_assembly') or {}
    final = request.get('prompt')
    if not assembly.get('model_language_policy') or not isinstance(final, str):
        return
    try:
        wire = json.loads(assembly.get('raw_prompt') or '{}')
    except (TypeError, ValueError):
        return
    if not isinstance(wire, dict):
        return
    if 'navy_vehicle_shots' not in wire and domestic_modern_wardrobe(project):
        shots = row['_segment'].get('shots') or ()
        locations = {shot.get('scene_ref') for shot in shots}
        wire['navy_vehicle_shots'] = navy_vehicle_shots(project, shots,
            {a['asset_id']:a for a in project.get('assets', ()) if a.get('asset_id') in locations},
            episode_id=request.get('episode_id'))
    rendered = _duty_visuals(final, wire)
    if rendered == final:
        return
    fields = assembly.get('final_fields')
    if isinstance(fields, dict):
        for key, value in fields.items():
            if isinstance(value, str):
                fields[key] = _duty_visuals(value, wire)
    request['prompt'] = rendered
    assembly.update(final_prompt=rendered, final_prompt_sha256=hashlib.sha256(rendered.encode('utf-8')).hexdigest())


def assemble(wire, style_prefix, video_aspect, reference_count, manual_text=None):
    translations = wire['segment'].get('video_prompt_fields', {}).get('english_metadata_translations', {})
    metadata.apply(wire, translations)
    style = wire.get('visual_style')
    if style and style_prefix.startswith('Project visual style: ' + style + '.'):
        style_prefix = style_prefix.replace(style, metadata.style_text(style, translations), 1)
    speech = {} if manual_text is not None else None
    fields = compile_fields(wire, speech)
    fields['subject_definitions'] = style_prefix + '\nFrame composition: ' + video_aspect + '.\n' + fields['subject_definitions']
    pictured = pictured_subjects(fields['subject_definitions'], wire.get('image_directory') or [])
    for field in ('summary', 'retention_analysis', 'detailed_description', 'overall_soundscape'):
        fields[field] = clean_visual(fields.get(field), pictured)
    compact_generated_retention(fields)
    fields['detailed_description'] = compact_prompt(fields['detailed_description'])
    if manual_text is not None:
        manual_text = manual_labels(manual_text, fields, wire)
        final = _duty_visuals(clean_visual(compile_manual_prompt(manual_text, wire, fields, speech), pictured), wire)
        final = _costume_subjects(final, wire)
    for key, value in fields.items():
        if isinstance(value, str):
            fields[key] = _duty_visuals(value, wire)
    fields['subject_definitions'] = _costume_subjects(fields['subject_definitions'], wire)
    if manual_text is None:
        final = render_fields(fields)
    final = compact_prompt(final)
    validate_final_ordinals(fields, final, reference_count)
    validate_prompt(final, wire)
    return fields, final



def _pending_location_sound(text, wire, mix, *, field=None):
    """Update only renderer-owned sound in a structured, never-sent prompt."""
    from .shot_sound_rules import overlaps_voice, sound_row, scoped_cue
    from .uniform_visual_rules import mask_locked_text
    from .video_six_fields import SILENT_SHOT
    original, clean, cues = mix
    hidden = mask_locked_text(text)
    marker = '\noverall_soundscape:\n'
    boundary = hidden.find(marker)
    if clean and (boundary >= 0 or field == 'overall_soundscape'):
        off = boundary + len(marker) if boundary >= 0 else 0
        end = text.find('\n', off)
        end = end if end >= 0 else len(text)
        # Preserve manual edits. References in the raw field have already been
        # translated to ordinal Subject labels by the original renderer.
        if re.sub(r'BIND_\w+', '@', original) == re.sub(r'<Subject \d+>', '@', text[off:end]):
            text = text[:off]+clean+text[end:]
    if field == 'overall_soundscape':
        return text
    shots = (wire.get('segment') or {}).get('shots') or ()
    if not shots:
        return text
    finish = boundary if boundary >= 0 else len(text)
    headers = list(_SHOT_HEADER.finditer(hidden, 0, finish))
    if [int(h[1]) for h in headers] != list(range(1, len(shots)+1)):
        return text
    for i in reversed(range(len(shots))):
        start = headers[i].end()
        end = headers[i+1].start() if i+1 < len(shots) else finish
        body = hidden[start:end]
        if re.search(r'(?m)^Location sound:',body):
            continue
        voice = SILENT_SHOT not in body and ('<d>' in text[start:end] or overlaps_voice(shots[i],wire.get('dialogue') or ()))
        cue = scoped_cue('', cues.get(i+1, ()))
        pos = start + len(text[start:end].rstrip('\r\n'))
        text = text[:pos]+'\n'+sound_row(cue,voice)+text[pos:]
    return text

def apply_queued_speech_cadence(request):
    """Update the model-facing prose of queued requests without changing their locked inputs."""
    assembly = request.get('prompt_assembly') or {}
    prompt = request.get('prompt')
    if not assembly.get('model_language_policy') or not isinstance(prompt, str):
        return
    heading = 'detailed_description:\n'
    if heading not in prompt:
        return
    try:
        wire = json.loads(assembly.get('raw_prompt') or '{}')
    except (TypeError, ValueError):
        return
    if not isinstance(wire, dict):
        return
    rules = speech_cadence(wire, frozen_legacy='clip_speech_links' not in wire)
    from .shot_sound_rules import location_mix
    mix = location_mix(wire)
    def with_cadence(text):
        text = _pending_location_sound(refresh_sound_rules(text, wire), wire, mix)
        existing = set(text.splitlines())
        return ''.join(rule + '\n' for rule in rules if rule not in existing) + text
    prefix, _, details = refresh_reference_voice_prose(prompt).partition(heading)
    final = prefix + heading + with_cadence(details)
    if final == prompt:
        return
    fields = assembly.get('final_fields')
    if isinstance(fields, dict):
        for field in ('subject_definitions', 'detailed_description', 'retention_analysis'):
            if isinstance(fields.get(field), str):
                fields[field] = refresh_reference_voice_prose(fields[field])
        if isinstance(fields.get('detailed_description'), str):
            fields['detailed_description'] = with_cadence(fields['detailed_description'])
        if isinstance(fields.get('overall_soundscape'), str):
            fields['overall_soundscape'] = _pending_location_sound(
                refresh_sound_rules(fields['overall_soundscape'], wire), wire, mix, field='overall_soundscape')
    request['prompt'] = final
    assembly.update(final_prompt=final, final_prompt_sha256=hashlib.sha256(final.encode('utf-8')).hexdigest())
