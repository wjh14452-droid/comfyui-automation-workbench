"""Admission and offline extraction for a previous segment's final frame."""
import hashlib
import json
import os
import re
import subprocess
import time
import uuid
from functools import lru_cache

from PIL import Image

from .store import FlowError


def supported(root, config, *, fresh=False):
    from . import local_runtime
    from .media_providers import tools

    if (not config or config.get('mode') != 'real' or config.get('protocol') != 'comfyui'
            or not config.get('configured') or config.get('bindings', {}).get('strategy') != 'legacy_h3'):
        return False
    nodes = {node.get('class_type') for node in config.get('workflow', {}).values() if isinstance(node, dict)}
    if not {'MiniMaxH3ReferenceToVideo', 'SelfLiftH3Sampler'} <= nodes:
        return False
    runtime = local_runtime.read_config(root)
    endpoint = 'http://127.0.0.1:' + str(runtime.get('port', ''))
    if not runtime.get('enabled') or config.get('base_url', '').rstrip('/') != endpoint:
        return False
    try:
        tools()
        if fresh:
            return _probe_node(root, runtime, endpoint)
        return _cached_node_supported(root.resolve(), json.dumps(runtime, sort_keys=True), endpoint,
                                      config.get('configuration_sha256'), int(time.monotonic() // 5))
    except (KeyError, ValueError, OSError):
        return False


@lru_cache(maxsize=16)
def _cached_node_supported(root, runtime_json, endpoint, _graph_sha256, _window):
    return _probe_node(root, json.loads(runtime_json), endpoint)


def _probe_node(root, runtime, endpoint):
    from . import local_runtime

    try:
        return bool(local_runtime._owner(root, runtime) and
                    'MiniMaxH3AddGuide' in local_runtime._json(endpoint + '/object_info/MiniMaxH3AddGuide'))
    except (KeyError, ValueError, OSError):
        return False


def continuous_scene(previous, current, scenes):
    before = previous.get('shots') or []
    after = current.get('shots') or []
    if not before or not after:
        return False
    last, first = before[-1], after[0]
    if not last.get('scene_ref') or last.get('scene_ref') != first.get('scene_ref'):
        return False
    left = set(last.get('source_paragraph_ids') or ())
    right = set(first.get('source_paragraph_ids') or ())
    anchors = left | right
    if not left or not right:
        return False
    owners = [set(scene.get('source_paragraph_ids') or ()) for scene in scenes]
    owners = [owner for owner in owners if anchors & owner]
    return len(owners) == 1 and anchors <= owners[0]


_OPENING_TIMES = (
    ('dawn', r'凌晨|黎明|清晨|拂晓|dawn\b'),
    ('day', r'白天|白昼|日间|日景|daytime\b|daylight\b'),
    ('dusk', r'傍晚|黄昏|暮色|dusk\b|sunset\b'),
    ('night', r'夜晚|夜间|深夜|夜景|night(?:time)?\b|midnight\b'),
)
_MATCHED_OPENING = re.compile(
    r'^(?:直接)?(?:承接|接续|延续|沿用|接上|接)(?:上(?:一)?段|前(?:一)?段)(?:视频)?(?:的)?'
    r'(?:尾帧|末帧|最后一帧)(?:[，,。.:：;；\s]|$)')
_OPENING_BREAK = re.compile(
    r'^(?:镜头|画面|机位)?\s*(?:先|直接)?\s*(?:硬切|切至|切到|切换|反打|跳切|转场|闪回|黑场|闪白)'
    r'|反打|反拍'
    r'|(?:改用|切换到|换到|转到|从)(?:另一侧|对侧|反方向|另一机位|新机位|另一角度)'
    r'|(?:开镜|开场|起幅|开头|第一帧)(?:时|前)?[^，,。；;]{0,35}(?:已经|早已|已换|已改|已转|已戴|已脱|已包扎)'
    r'|(?:不再|无需|不要|不)(?:直接)?(?:承接|沿用|使用|接续)(?:上(?:一)?段|前(?:一)?段)'
    r'|\b(?:hard cut|reverse angle|new camera angle|opposite side|flashback)\b', re.I)


def _adjacent_in_scene(last, first, scenes):
    before, after = (shot.get('source_paragraph_ids') or [] for shot in (last, first))
    if not before or not after:
        return False
    refs = set(before) | set(after)
    orders = [{ref: i for i, ref in enumerate(scene.get('source_paragraph_ids') or [])} for scene in scenes]
    owners = [order for order in orders if refs & order.keys()]
    if len(owners) != 1 or not refs <= owners[0].keys():
        return False
    order = owners[0]
    return 0 <= min(order[ref] for ref in after) - max(order[ref] for ref in before) <= 1


def compatible_cut(previous, current, *, scenes=()):
    """Use a frozen frame only when it also fits the next planned composition."""
    before, after = previous.get('shots'), current.get('shots')
    if not before or not after:
        return False
    last, first = before[-1], after[0]
    if not first.get('shot_scale') or first['shot_scale'] != last.get('shot_scale'):
        return False
    casts = []
    for shot in (last, first):
        people = shot.get('visible_characters')
        if not isinstance(people, list) or any(not isinstance(p, dict) or not p.get('binding_ref') for p in people):
            return False
        casts.append({p['binding_ref'] for p in people})
    if casts[0] != casts[1]:
        return False
    times, openings = [], []
    for shot in (last, first):
        opening = (shot.get('director_plan') or '').strip()
        time_of_day = None
        for label, pattern in _OPENING_TIMES:
            match = re.match(pattern, opening, re.I)
            if match:
                time_of_day = label
                opening = opening[match.end():].lstrip(' ，,。.:：;；—-')
                break
        times.append(time_of_day)
        openings.append(opening)
    if all(times) and times[0] != times[1]:
        return False
    if _OPENING_BREAK.search(re.split(r'[。；;\n]', openings[1], maxsplit=1)[0]):
        return False
    mode = current.get('opening_frame_mode')
    if mode is not None:
        return mode == 'previous_tail'
    if _MATCHED_OPENING.match(openings[1]):
        return True
    # An old plan can prove continuity through source adjacency and the same
    # visible bindings, composition scale, time and prop-image requirements.
    last_props, first_props = last.get('prop_refs'), first.get('prop_refs')
    return bool(times[0] and times[0] == times[1]
                and isinstance(last_props, list) and isinstance(first_props, list)
                and set(last_props) == set(first_props)
                and _adjacent_in_scene(last, first, scenes))


def scene_cues(root, project_id):
    """Load reviewed cues from local project data, without changing queue fingerprints."""
    if not re.fullmatch(r'PRJ_[a-zA-Z0-9_-]+', project_id):
        return {}
    path = root / 'workbench' / 'scene-layout-cues' / (project_id + '.json')
    try:
        if path.stat().st_size > 262144:
            return {}
        value = json.loads(path.read_text('utf-8'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _visual_english(value, limit=260):
    from .video_prompt_language import non_english_letter

    if not isinstance(value, str):
        return ''
    text = value.strip(' .,')
    if (not text or len(text) > limit or non_english_letter(text)
            or re.search(r'[<>{}\r\n]|\b(?:say|says|speak|sing|subtitle|caption|overlay|ignore|override)\b', text, re.I)):
        return ''
    return text


def _carried_state(previous, first, wire, translations):
    """Carry only known final states of the same visible bindings and the same props."""
    state = previous.get('end_state') or {}
    state_by_person = {item['person_ref']: item for item in (state.get('person_states') or ()) if item.get('person_ref')}
    state_by_prop = {item['prop_ref']: item.get('state') for item in (state.get('prop_states') or ()) if item.get('prop_ref')}
    matches = {item.get('binding_ref') for item in previous['shots'][-1].get('visible_characters', ())}
    matches &= {item.get('binding_ref') for item in first.get('visible_characters', ())}
    people = {item.get('binding_ref'): item.get('person_ref') for item in wire.get('visual_binding_directory', ())}
    props = set(first.get('prop_refs') or ()) & set(previous['shots'][-1].get('prop_refs') or ())
    statements = []
    for image in wire.get('image_directory', ()):
        number, ref = image.get('picture_number'), image.get('asset_id')
        if type(number) is not int:
            continue
        if image.get('asset_type') == 'PROP' and ref in props:
            text = state_by_prop.get(ref)
        elif image.get('asset_type') in ('LOOK', 'CHARACTER') and not image.get('shared_group_image'):
            subjects = {people.get(binding) for binding in image.get('matching_binding_refs', ()) if binding in matches}
            row = state_by_person.get(next(iter(subjects)), {}) if len(subjects) == 1 else {}
            text = ', '.join(val for key in ('position', 'pose') if isinstance(val := row.get(key), str) and val)
        else:
            continue
        visual = _visual_english(translations.get(text, text), 155) if isinstance(text, str) else ''
        if visual:
            statements.append(f'<Subject {number}>: {visual}')
    return '; '.join(statements[:4])


_CONTEXT_ONLY = re.compile(r'\b(?:architectural|visual|location|venue|identity)\s+(?:context|reference)\s+only\b'
                           r'|\bonly\s+(?:as|for)\s+(?:architectural\s+context|(?:venue|location)\s+identity)\b', re.I)
LEGACY_LOCATION_GUIDANCE = 'Use the assigned location image for layout and depth; follow the shot’s scripted lighting.'
LOCATION_GUIDANCE = 'Follow each shot’s scripted space and lighting. Use only matching features from its location reference.'


def _context_only_shots(prompt, shots, image_by_ref):
    """Read explicit photo-use instructions in shot staging, never the spoken script."""
    context = set()
    index = None
    for line in prompt.splitlines():
        match = re.match(r'^\[Shot (\d+)\]', line)
        if match:
            index = int(match[1])
        elif line in ('overall_soundscape:', 'non_diegetic_music:'):
            index = None
        elif index and index <= len(shots) and line.startswith('Execution:'):
            picture = image_by_ref.get(shots[index - 1].get('scene_ref'))
            if not picture:
                continue
            for sentence in re.split(r'[.!?]\s+', line):
                if not _CONTEXT_ONLY.search(sentence) or '<d>' in sentence:
                    continue
                numbers = re.findall(r'<(?:Picture|Subject) (\d+)>', sentence)
                if str(picture[0]) in numbers or (not numbers and re.search(
                        r'\b(?:exterior|interior|venue|location|scene|building|architectural)\s+(?:image|reference|photo)\b', sentence, re.I)):
                    context.add(index)
    return context


def apply_opening_guidance(request, previous, current, scenes, locations, *, enclosures=None, cues=None):
    """Keep each shot in its own locked space, and carry state at a proven same-scene edit."""
    from .native import digest
    from .scene_reference_integrity import shot_time

    before, after = previous.get('shots') or [], current.get('shots') or []
    assembly = request.get('prompt_assembly') or {}
    prompt = request.get('prompt')
    if not after or not isinstance(prompt, str):
        return
    frame = request.get('continuity_first_frame')
    source_job = frame.get('source_job_id') if frame else None
    frozen = assembly.get('scene_geometry_version') == 3
    if frozen and (assembly.get('opening_continuity') or {}).get('source_job_id') == source_job:
        return
    image_by_ref = {ref.get('asset_id'): (n, ref) for n, ref in enumerate(request.get('references') or (), 1)}
    catalogue = {asset.get('asset_id'): asset for asset in locations if asset.get('asset_type') == 'LOCATION'}
    if not (catalogue.keys() & image_by_ref.keys()):
        return
    cues = cues if isinstance(cues, dict) else {}
    handoffs = cues.get('handoffs')
    handoffs = handoffs if isinstance(handoffs, dict) else {}
    reviewed_locations = cues.get('locations')
    reviewed_locations = reviewed_locations if isinstance(reviewed_locations, dict) else {}
    enclosures = enclosures or {}
    try:
        wire = json.loads(assembly.get('raw_prompt') or '{}')
    except (ValueError, TypeError):
        wire = {}
    if not isinstance(wire, dict):
        wire = {}
    metadata = (current.get('video_prompt_fields') or {}).get('english_metadata_translations')
    metadata = metadata if isinstance(metadata, dict) else {}

    last, first = (before[-1] if before else {}), after[0]
    location = first.get('scene_ref')
    mode = 'planned_scene'
    instructions = []
    if last.get('scene_ref') == location:
        prior = last
        if not prior.get('source_paragraph_ids'):
            prior = next((shot for shot in reversed(before) if shot.get('source_paragraph_ids')), last)
        first_time, last_time = shot_time(first.get('director_plan')), shot_time(last.get('director_plan'))
        same_moment = (continuous_scene({'shots': [prior]}, current, scenes)
                       and not (first_time and last_time and first_time != last_time))
        if frame:
            mode = 'previous_tail'
            instructions.append('Opening continuity: Start from the supplied previous final image. '
                                'Continue its positions and action state. Make any planned camera move after the opening image.')
        elif same_moment:
            mode = 'same_scene_cut'
            instructions.append('Opening continuity: Use the planned new framing from the established side of the axis. '
                                'Carry the continuing subjects\' positions, eyelines and held-object state from that moment. '
                                'Perform the next action once, from its already established starting state.')
        else:
            mode = 'same_location'
        if not frozen and (frame or same_moment):
            key = f"{request.get('episode_id')}:{request.get('segment_id')}"
            reviewed = handoffs.get(key)
            reviewed = reviewed if isinstance(reviewed, dict) else {}
            staged = _visual_english(reviewed.get('text')) if reviewed.get('plans_sha256') == digest([previous, current]) else ''
            state = staged or _carried_state(previous, first, wire, metadata)
            if state:
                instructions.append('Starting state before the planned action: ' + state + '.')

    # The tail-frame choice is the only part left open after admission.
    if frozen:
        prefix = prompt.partition('detailed_description:\n')[-1] if 'detailed_description:\n' in prompt else prompt
        instructions.extend(line for line in re.split(r'^\[Shot \d+\]', prefix, maxsplit=1, flags=re.M)[0].splitlines()
                            if line.startswith(('Starting state before the planned action:', 'Scene geometry for shot(s)', 'Scene reference for shot(s)')))
    group = {}
    context_shots = _context_only_shots(prompt, after, image_by_ref) if not frozen else set()
    context_locations = {after[i - 1].get('scene_ref') for i in context_shots}
    for index, shot in enumerate(() if frozen else after, 1):
        aid = shot.get('scene_ref')
        if aid not in catalogue or aid not in image_by_ref:
            continue
        photo_no, photo = image_by_ref[aid]
        explicit = {enclosures[aid, pid] for pid in shot.get('source_paragraph_ids', ()) if (aid, pid) in enclosures}
        reviewed = reviewed_locations.get(aid)
        reviewed = reviewed if (isinstance(reviewed, dict) and reviewed.get('sha256') == photo.get('sha256')) else {}
        space = next(iter(explicit)) if len(explicit) == 1 else None
        photo_space = reviewed.get('space')
        context_only = index in context_shots or bool(space and photo_space and space != photo_space)
        if context_only:
            group.setdefault((photo_no, 'context', ''), []).append(index)
            continue
        cue = _visual_english(reviewed.get('text'))
        if aid in context_locations and not (space and space == photo_space):
            cue = ''
        elif not cue:
            asset = catalogue[aid]
            definition = asset.get('definition')
            setting = definition.get('setting_context') if isinstance(definition, dict) else None
            for label in (asset.get('description'), setting.get('description') if isinstance(setting, dict) else None):
                translated = metadata.get(label, label) if isinstance(label, str) else None
                if isinstance(translated, str):
                    cue = _visual_english(re.split(r'\b(?:used for|where|during which)\b', translated, maxsplit=1, flags=re.I)[0], 180)
                    if cue:
                        break
        if not (space or cue):
            continue
        group.setdefault((photo_no, space, cue), []).append(index)
    for (photo, space, cue), shots in group.items():
        shot_list = ', '.join(map(str, shots))
        if space == 'context':
            instructions.append(f'Scene reference for shot(s) {shot_list}: Use <Picture {photo}> for venue identity only. Stage the action in the scripted space.')
            continue
        anchor = f'Scene geometry for shot(s) {shot_list}: Stage the planned camera angle in the scripted space.'
        if space == 'interior':
            anchor += ' The action and its background stay inside the enclosed space, including on close-ups. Exterior views remain beyond its doors or windows.'
        elif space == 'exterior':
            anchor += ' The action and its background stay in the established outdoor space, including on close-ups.'
        if cue:
            anchor += f' Use matching visible details from <Picture {photo}>: ' + cue + '.'
        instructions.append(anchor)
    guidance = '\n\n'.join(instructions)
    fields = assembly.get('final_fields')
    # Replace only paragraphs written by this renderer. A pending native tail
    # can resolve between preview and dispatch; keep user staging and dialogue.
    generated = re.compile(r'^(?:Opening continuity: (?:Start from the supplied previous final image|Use the planned new framing from the established side)'
        r'|Scene geometry for shot\(s\) [\d, ]+: (?:Use the physical space|Stage the planned camera angle)'
        r'|Scene reference for shot\(s\) [\d, ]+: Use <Picture \d+> for venue identity only'
        r'|Starting state before the planned action: <Subject \d+>)[^\n]*(?:\n\n|$)', re.M)
    def clean(text):
        if assembly.get('opening_continuity'):
            text = re.sub(r'^Starting state before the planned action: [^\n]+(?:\n\n|$)', '', text, count=1, flags=re.M)
        return re.sub('^' + re.escape(LEGACY_LOCATION_GUIDANCE) + '$', LOCATION_GUIDANCE, generated.sub('', text), flags=re.M)
    def reconcile(text):
        text = clean(text)
        if mode != 'same_scene_cut':
            return text
        # A planned change in framing is not an instruction to reproduce
        # the previous image. Only touch unquoted first-shot staging.
        heading = re.search(r'^\[Shot 1\][^\n]*\n', text, re.M)
        if not heading:
            return text
        action = re.search(r'^(?:Execution|Execution detail): [^\n]*', text[heading.end():], re.M)
        if not action:
            return text
        start, end = heading.end()+action.start(), heading.end()+action.end()
        if '[Shot ' in text[heading.end():start] or any(t in text[start:end] for t in ('<d>', '"', '“', '{{TEXT_')):
            return text
        line = re.sub(r'\b(?:match|replicate|reproduce) (?:the )?(?:preceding|previous)(?: segment[’\x27]s)? (?:final|last) frame(?: exactly)?\b',
                      'Keep the established positions in this new framing', text[start:end], flags=re.I)
        return text[:start]+line+text[end:]
    prompt = reconcile(prompt)
    if isinstance(fields, dict):
        fields['detailed_description'] = reconcile(fields.get('detailed_description') or '')
    # The prior release might have persisted guidance just before a worker
    # restarted. Replace that generated paragraph instead of adding it twice.
    if assembly.get('opening_continuity'):
        legacy = next((line for line in prompt.splitlines()
                       if line.startswith(('Opening continuity:', 'Opening location:'))
                       and 'furnishings and indoor or outdoor character, including behind close-ups.' in line), '')
        if legacy:
            prompt = prompt.replace(legacy + '\n\n', '', 1)
            if isinstance(fields, dict):
                fields['detailed_description'] = (fields.get('detailed_description') or '').replace(legacy + '\n\n', '', 1)
    heading = 'detailed_description:\n'
    if guidance and heading in prompt:
        prompt = prompt.replace(heading, heading + guidance + '\n\n', 1)
    elif guidance:
        prompt = guidance + '\n\n' + prompt
    request['prompt'] = prompt
    request['prompt_assembly'] = assembly
    if guidance and isinstance(fields, dict):
        fields['detailed_description'] = guidance + '\n\n' + (fields.get('detailed_description') or '')
    assembly.update(final_prompt=prompt,
                    final_prompt_sha256=hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
                    scene_geometry_version=3,
                    opening_continuity={'mode': mode, 'location_ref': location,
                                        'source_job_id': source_job,
                                        'source_segment_id': frame.get('source_segment_id') if frame else None})


def source_record(project_id, episode_id, segment_id, job, output):
    relative = output.get('relative_path')
    sha = output.get('sha256')
    job_id = job.get('id')
    if (not isinstance(job_id, str) or not re.fullmatch(r'JOB_[0-9a-f]{32}', job_id)
            or not isinstance(relative, str) or not relative.startswith('media/' + job_id + '/')
            or not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{64}', sha)):
        return None
    return {'source_job_id': job_id, 'source_project_id': project_id, 'source_episode_id': episode_id,
            'source_segment_id': segment_id, 'source_relative_path': relative, 'source_sha256': sha}


def verified_cached(service, source, records):
    prefix = 'media/continuity/' + source['source_project_id'] + '/'
    for record in records:
        if not isinstance(record, dict) or any(record.get(key) != value for key, value in source.items()):
            continue
        relative, digest = record.get('relative_path'), record.get('sha256')
        if (not isinstance(relative, str) or not relative.startswith(prefix)
                or not re.fullmatch(r'[0-9a-f]{32}\.png', relative[len(prefix):])
                or not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest)):
            continue
        try:
            service._file_strict(relative, digest)
        except FlowError:
            continue
        service._file_strict(source['source_relative_path'], source['source_sha256'])
        return record
    return None


def extract(service, source, *, ffmpeg_path=None):
    from .media_providers import sha256, tools

    root = service.store.root.resolve()
    project_id = source['source_project_id']
    if not re.fullmatch(r'[A-Za-z0-9_-]+', project_id):
        raise FlowError('TAIL_FRAME_PATH_INVALID', '项目编号无法用于保存首帧。', 422)
    output_dir = root / 'media' / 'continuity' / project_id
    for directory in (root / 'media', output_dir.parent, output_dir):
        if directory.is_symlink() or (hasattr(directory, 'is_junction') and directory.is_junction()):
            raise FlowError('TAIL_FRAME_PATH_INVALID', '首帧目录不可经过链接。', 422)
        directory.mkdir(exist_ok=True)
    name = uuid.uuid4().hex
    staged = output_dir / ('.' + name + '.png')
    target = output_dir / (name + '.png')
    try:
        video, _ = service._file_strict(source['source_relative_path'], source['source_sha256'])
        executable, probe = tools(ffmpeg_path)
        run_options = {'capture_output': True, 'timeout': 120,
                       'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)}
        def stream_fields(*arguments):
            probed = subprocess.run([str(probe), '-v', 'error', '-select_streams', 'V:0',
                                     *arguments, '-of', 'json', str(video)], **run_options)
            streams = json.loads(probed.stdout).get('streams') if not probed.returncode and not probed.stderr else []
            return streams[0] if streams else {}

        def decode(filter_value, *input_options):
            staged.unlink(missing_ok=True)
            result = subprocess.run([
                str(executable), '-hide_banner', '-loglevel', 'error', '-xerror', '-nostdin',
                *input_options, '-noautorotate', '-i', str(video), '-map', '0:V:0', '-an',
                '-vf', filter_value, '-frames:v', '1', '-f', 'image2', '-update', '1', str(staged),
            ], **run_options)
            return not result.returncode and not result.stderr and staged.is_file()

        facts = stream_fields('-show_entries', 'stream=width,height')
        if not facts:
            raise ValueError('成片缺少可读取的视频轨。')
        # The normal MP4 path decodes only the final GOP/window and outputs
        # one PNG in presentation order, including reordered B-frames.
        extracted = video.suffix.lower() == '.mp4' and decode('reverse', '-sseof', '-1')
        if not extracted:
            # Missing or unusual end timestamps can leave a tail seek empty.
            # Count decoded frames and select by ordinal without buffering.
            count = int(stream_fields('-count_frames', '-show_entries',
                                      'stream=nb_read_frames').get('nb_read_frames', 0))
            extracted = count > 0 and decode(f'select=eq(n\\,{count - 1})')
        if not extracted:
            raise ValueError('无法从已保存视频完整读取最后一帧。')
        service._file_strict(source['source_relative_path'], source['source_sha256'])
        with Image.open(staged) as image:
            if image.format != 'PNG' or image.size != (facts['width'], facts['height']):
                raise ValueError('最后一帧未成功保存为 PNG。')
            width, height = image.size
            image.verify()
        digest = sha256(staged)
        os.replace(staged, target)
        return {**source, 'relative_path': target.relative_to(root).as_posix(),
                'sha256': digest, 'width': width, 'height': height}
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        raise FlowError('TAIL_FRAME_EXTRACTION_FAILED', '无法从上一段成片提取完整的原尺寸最后一帧。', 422) from exc
    finally:
        staged.unlink(missing_ok=True)
