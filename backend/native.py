"""R52 native text-flow adapter and reviewed reference data."""
from pathlib import Path
from functools import lru_cache
import copy, hashlib, json, re, sys
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
CORE = ROOT / 'vendor' / 'core'
if str(CORE) not in sys.path: sys.path.insert(0, str(CORE))

def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

def baseline_skill_text(stage):
    """Expose copied, validated native rule text; never replace it with a UI-authored summary."""
    if stage in ('arrange','production'):
        from .text_rules import arrange_instruction
        return arrange_instruction()
    if stage in ('assets','plan_catalog'):
        from .planning_batches import catalog_request
        return catalog_request([],[])['system']
    if stage=='plan_rel_batch':
        from .planning_batches import relationships_request
        return relationships_request({'catalog':[], 'catalog_sha256':''},[])['system']
    if stage=='plan':
        from .engine import Engine
        context={'assets':[],'episodes':[],'draft':{'analysis_materials':''}}
        return Engine.__new__(Engine).request_for(context,'plan')['system']
    if stage in ('asset_prompts','asset_image'):
        from .assets import request
        return request({'draft':{'confirmed_version':None},'assets':[],'episodes':[]},[])['system']
    if stage=='storyboard':
        source=json.loads((ROOT/'policies/storyboard_defaults.json').read_text('utf-8'))['skill']['content']
        decoded=json.loads(source) if isinstance(source,str) else source
        from .visual_style import storyboard_system
        from .storyboard_prompt_contract import preview
        return preview(storyboard_system(decoded.get('system',source if isinstance(source,str) else json.dumps(source,ensure_ascii=False))))
    raise ValueError('Unknown new-text stage')

def structure(text, source_projection=None):
    from production_draft_format import build_structure
    from production_source_projection import CURRENT_POLICY as POLICY
    return build_structure(text, source_projection=source_projection or POLICY)

SOURCE_VISUAL_LABEL_POLICY = 'R52_SOURCE_VISUAL_LABEL_V2'
VISUAL_LABEL_POLICIES = ('R52_SOURCE_VISUAL_LABEL_V1', SOURCE_VISUAL_LABEL_POLICY)
def visual_label_projection(parsed, policy=SOURCE_VISUAL_LABEL_POLICY):
    """Flag the new policy only; ambiguous video text remains verbatim source."""
    result=copy.deepcopy(parsed)
    result['source_visual_label_policy']=policy
    return result

# Scene numbering and an explicit day/night + interior/exterior marker are
# syntax, not a judgment about the story. Only use this projection for new
# projects; older frozen source hashes and saved results stay untouched.
SCENE_HEADER_POLICY = 'R52_SCENE_HEADER_SYNTAX_V1'
_EXPLICIT_SCENE_HEADING = re.compile(
    r'^\s*\d{1,3}\s*[-—－]\s*\d{1,3}\s*'
    r'(?:[【\[（(](?:闪回|回忆|梦境|过去|现在)[】\]）)]\s*)?'
    r'(?:日|夜|晨|早|晚|黄昏|傍晚|清晨|白天|晚上)\s*'
    r'(?:[/／]\s*|\s+)(?:内|外)\s+[^\r\n：:]+\s*$')
_BRACKETED_SCENE_HEADING = re.compile(
    r'^\s*【\s*\d{1,3}\s*[-—－]\s*\d{1,3}\s*'
    r'[^】\r\n]{1,160}】[^\r\n]*$')

def scene_header_projection(value):
    result=copy.deepcopy(value)
    _set_scene_headings(result)
    return result

def _set_scene_headings(result):
    for block in result.get('blocks',[]):
        if _is_scene_heading(block):
            block['kind']='scene'

def _is_scene_heading(block):
    return (block.get('kind') in ('unknown','narration') and isinstance(block.get('text'),str)
            and (_EXPLICIT_SCENE_HEADING.fullmatch(block['text'].strip())
                 or _BRACKETED_SCENE_HEADING.fullmatch(block['text'].strip())))

def scene_header_hints(blocks):
    """Locate explicit headings in legacy projections without changing them."""
    return [{'paragraph_id':b.get('paragraph_id') or b.get('id'),'text':b['text']}
            for b in blocks if _is_scene_heading(b)]

def split_episodes(text):
    from .episode_headers import headings, number
    matches = headings(text)
    if not matches: return [{'id': 'EP001', 'title': '第1集', 'text': text, 'status': 'draft'}]
    result = []
    for i, match in enumerate(matches):
        start = 0 if i == 0 else match.start()
        end = matches[i+1].start() if i+1 < len(matches) else len(text)
        result.append({'id': f'EP{number(match.group(1),i+1):03}', 'title': match.group().strip(), 'text': text[start:end], 'status': 'draft'})
    return result

@lru_cache(maxsize=128)
def _frozen_draft(text, source_policy, visual_policy, mark_scenes):
    """Share only the immutable JSON string and digest across requests."""
    parsed = structure(text, source_policy)
    if visual_policy:
        parsed['source_visual_label_policy'] = visual_policy
    if mark_scenes:
        _set_scene_headings(parsed)
    draft = json.dumps(parsed, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return draft, hashlib.sha256(draft.encode()).hexdigest()

def _row_spec(p, e):
    source_policy = (p.get('_storyboard_source_projection') if p.get('_storyboard_source_projection_episode') == e['id']
                     else p.get('source_projection_policy'))
    policy=(p.get('_new_storyboard_policy_version','R52_SOURCE_VISUAL_LABEL_V1') if p.get('_new_storyboard_policy_episode')==e['id']
            else p.get('_storyboard_policy_value') if p.get('_storyboard_policy_episode')==e['id']
            else p.get('source_visual_label_policy'))
    return (e['text'], source_policy, policy if policy in VISUAL_LABEL_POLICIES else None,
            p.get('scene_header_policy') == SCENE_HEADER_POLICY)


def _draft_row(eid, spec):
    draft, version = _frozen_draft(*spec)
    return {'episode_id': eid, 'draft': draft, 'locked_version': version}


def rows_for(p):
    return [_draft_row(e['id'], _row_spec(p, e)) for e in p['episodes']]


def visual_policy_for_episode(p,episode_id):
    if p.get('_new_storyboard_policy_episode')==episode_id:return p.get('_new_storyboard_policy_version','R52_SOURCE_VISUAL_LABEL_V1')
    board=(p.get('storyboards') or {}).get(episode_id) or {}
    if 'source_visual_label_policy' in board:return board['source_visual_label_policy']
    return p.get('source_visual_label_policy')

def bound_table(p, rows=None):
    from formal_scene_relationships import freeze
    from .presence import presence_type
    # freeze owns the deep copy. Only replace the lists being filtered here.
    episodes = {}
    from .scene_timeline import resolve
    for eid, entry in resolve(p).items():
        scenes = [{**scene, 'people': [person for person in scene.get('people', [])
                                      if presence_type(person) not in ('offscreen', 'mentioned')]}
                  for scene in entry.get('scenes', [])]
        episodes[eid] = {**entry, 'scenes': scenes} if 'scenes' in entry else entry
    return freeze(rows if rows is not None else rows_for(p), p['assets'], episodes, 'R50_CURRENT_CONFIRMED_INPUT')

def _saved_turns(board):
    return sorted({
        line['turn_ref']
        for item in board.get('technical', {}).get('segments', [])
        for shot in item.get('segment', item).get('shots', [])
        for line in shot.get('dialogue', [])
        if isinstance(line.get('turn_ref'), str)
    })


def _agent_relationships(p):
    return {r.get('episode_id') for r in p.get('agent_stage_receipts', {}).values()
                      if r.get('stage') == 'relationships'}


def storyboard_projection_key(p):
    """In-memory dependencies for both scheduled coverage and UI payloads.
    This is deliberately separate from persisted plan IDs and input fingerprints.
    """
    from .storyboard_language import language
    options = (
        'id', 'project_type', 'source_projection_policy', 'scene_header_policy', 'source_visual_label_policy',
        'scene_timeline_policy',
        '_new_storyboard_policy_episode', '_new_storyboard_policy_version', '_storyboard_policy_episode',
        '_storyboard_policy_value', '_storyboard_source_projection_episode', '_storyboard_source_projection',
        '_storyboard_language_sha256', 'speaker_resolution_policy', 'video_aspect', 'visual_style', 'visual_style_revision',
    )
    return digest({
        'episodes': [(e['id'], e['text']) for e in p['episodes']],
        'relationships': p['relationships']['episodes'],
        'assets': p['assets'],
        'agent_relationships': sorted(_agent_relationships(p).intersection(p['relationships']['episodes'])),
        'language': language(p),
        'setting': (p.get('draft') or {}).get('analysis_materials'),
        'options': {k: p[k] for k in options if k in p},
        'template': _defaults()[0],
    })


def storyboard_episode_key(p, eid):
    board = p['storyboards'][eid]
    return digest({
        'source_policy': visual_policy_for_episode(p, eid),
        'scene_timeline_policy':board.get('scene_timeline_policy'),
        'source_projection_policy': board.get('source_projection_policy'),
        'source_dialogue_translation_sha256': board.get('source_dialogue_translation_sha256'),
        'saved_turns': _saved_turns(board),
        **{k: (p.get(k) or {}).get(eid) for k in (
            'restricted_effective_episodes', 'storyboard_dialogue_translations', 'dialogue_supplements')},
    })


def _storyboard_scope(p):
    entries = p['relationships']['episodes']
    agent_episodes = _agent_relationships(p)
    if entries and agent_episodes.intersection(entries):
        # The Agent saves one episode at a time. Keep the full shared catalog
        # and freeze only the episodes with saved scene relationships.
        p = {**p, 'episodes': [episode for episode in p['episodes'] if episode['id'] in entries]}
    return p


def storyboard_shared(p):
    """Standalone compatibility API: return caller-owned, editable rows and table."""
    p = _storyboard_scope(p)
    rows = rows_for(p)
    return rows, bound_table(p, rows)


def storyboard_batch(p):
    """Within a read-only pass, obtain a private projection once for all episodes."""
    from .storyboard_series import get
    return get(p)


def storyboard_cache_clear():
    import storyboard_v4_wire as wire
    from . import storyboard_series
    storyboard_series.clear()
    wire._verified_skill.cache_clear()
    _cached_template.cache_clear()


def _defaults():
    path = ROOT / 'policies/storyboard_defaults.json'
    stat = path.stat()
    return _cached_template(path, stat.st_mtime_ns, stat.st_size, stat.st_ino)


@lru_cache(maxsize=2)
def _cached_template(path, mtime, size, inode):
    return _template(path)


def _template(path):
    raw = path.read_text('utf-8')
    template = json.loads(raw)
    allowed = {k for k in template if (k.endswith('_policy') or k.endswith('_contract') or k in (
        'drama_region', 'visual_style', 'skill', 'storyboard_v4_contract', 'text_request_capacity'))}
    allowed -= {'storyboard_local_source_review_policy', 'source_review_contract'}
    return raw, {k: template[k] for k in allowed}

def _project_episode(payload, p, episode_id, style, hints):
    from .storyboard_input_projection import project_episode_input
    payload['project_style'] = style
    payload['input_unresolved_hints'] = hints
    from .presence import presence_type
    payload['nonvisual_scene_people']=[{'scene_id':scene.get('scene_id'),'people':[copy.deepcopy(person) for person in scene.get('people',[]) if presence_type(person) in ('offscreen','mentioned')]} for scene in p['relationships']['episodes'][episode_id].get('scenes',[]) if any(presence_type(person) in ('offscreen','mentioned') for person in scene.get('people',[]))]
    project_episode_input(payload, episode_id)


def _prepare_turns(payload, p, episode_id, supplemented):
    from .dialogue_boundaries import prepare
    from .source_content import prepare_listeners
    prepare(payload)
    if supplemented:
        from .dialogue_supplement import apply
        apply(p, episode_id, payload)
    prepare_listeners(payload)


def storyboard_request(p, episode_id, shared=None, payload_only=False, *, for_expansion=False, with_source=False, defer_guide=False):
    """Preserve the API used by existing workers and saved jobs."""
    view = 'expansion' if for_expansion else ('source' if with_source else 'compact') if payload_only else 'request'
    return _storyboard(p, episode_id, shared, view, defer_guide)


def storyboard_payload(p, episode_id):
    """Read the same full episode data for local tools, without rendering a model request."""
    return _storyboard(p, episode_id, None, 'director', True)['payload']


def _director_facts(payload, p, episode_id, supplemented):
    from .storyboard_input_projection import attach_scene_reference_plan
    attach_scene_reference_plan(payload, p, episode_id)
    heading_hints=scene_header_hints(payload.get('source_units',[]))
    if heading_hints:
        payload['source_scene_header_hints']=heading_hints
    _prepare_turns(payload, p, episode_id, supplemented)


def _storyboard(p, episode_id, shared, view, defer_guide):
    payload_only = view in ('source','compact','expansion')
    from . import storyboard_series
    batch = shared if isinstance(shared, storyboard_series.Series) else None
    original_episodes = p['episodes']
    import storyboard_v4_wire as wire
    from . import dialogue_supplement
    if episode_id not in ((p.get('relationships') or {}).get('episodes') or {}):
        raise ValueError(f'{episode_id} 尚未保存本集场次关系')
    supplemented = dialogue_supplement.active(p, episode_id)
    policy=visual_policy_for_episode(p,episode_id)
    if policy in VISUAL_LABEL_POLICIES and p.get('source_visual_label_policy')!=policy:
        p={**p, '_storyboard_policy_episode':episode_id, '_storyboard_policy_value':policy}
        shared=None
    board = (p.get('storyboards') or {}).get(episode_id) or {}
    if p.get('_storyboard_source_projection_episode') == episode_id:
        shared = None
    elif board.get('source_projection_policy') and board['source_projection_policy'] != p.get('source_projection_policy'):
        p = {**p, '_storyboard_source_projection_episode':episode_id,
             '_storyboard_source_projection':board['source_projection_policy']}
        shared = None
    from .storyboard_language import effective as effective_dialogue
    translation = effective_dialogue(p, episode_id)
    translation_sha = (p.get('_storyboard_language_sha256') if p.get('_new_storyboard_policy_episode') == episode_id
                       else board.get('source_dialogue_translation_sha256'))
    if translation and translation['translation_sha256'] == translation_sha:
        p = {**p, 'episodes': [{**e, 'text': translation['effective_text']} if e['id'] == episode_id else e
                                for e in p['episodes']]}
        shared = None
    revision=(p.get('restricted_effective_episodes') or {}).get(episode_id)
    original=next((e for e in p.get('episodes',[]) if e.get('id')==episode_id),None)
    if (revision and original and revision.get('source_sha256')==digest(original.get('text',''))
            and isinstance(revision.get('effective_text'),str)):
        from .restricted_rewrite import dialogue_signature
        roster=[{'name':asset.get('name'),'asset_id':asset.get('asset_id'),'asset_type':asset.get('asset_type')}
                for asset in p.get('assets',[])]
        try:
            compatible = dialogue_signature(structure(original['text']),roster)==dialogue_signature(
                structure(revision['effective_text']),roster)
        except ValueError:
            compatible=False
        if compatible:
            p={**p, 'episodes': [{**e, 'text': revision['effective_text']} if e is original else e
                                 for e in p['episodes']]}
            shared=None
    from .visual_style import snapshot, storyboard_system
    style = snapshot(p)
    generic = {**_defaults()[1], 'visual_style': style['text']}
    if p.get('project_type') in ('domestic', 'overseas'):
        generic['drama_region'] = p['project_type']
    if batch is not None or shared is None:
        batch = batch or storyboard_series.get(p, original_episodes)
        ctx, hints = batch.context(generic, p, episode_id, compact=payload_only and not supplemented)
    else:
        # Legacy callers may pass their own mutable rows and table. Revalidate them.
        from formal_scene_relationships import prepare_context
        from .storyboard_input_projection import episode_unresolved_hints
        rows, table = shared
        hints = episode_unresolved_hints(table, episode_id)
        ctx, _ = prepare_context(generic, rows, p['assets'], storyboard_series.clean_table(table), episode_id)
    ctx['_saved_source_turn_refs'] = _saved_turns(board)
    from .catalog_contract import normalize_frozen_status
    scenes = ctx['formal_scene_relationships']['episode']['scenes']
    scene_assets = {ref for scene in scenes for ref in (*scene.get('location_refs', ()), *scene.get('prop_refs', ()))}
    for scene in scenes:
        for person in scene['people']:
            scene_assets.add(person['person_ref'])
            scene_assets.update(person.get('look_refs', ()))
    ctx['global_asset_registry'] = normalize_frozen_status(ctx['global_asset_registry'], scene_assets)
    if p.get('speaker_resolution_policy')=='scene_scoped_v1':
        ctx['speaker_resolution_policy']='scene_scoped_v1'
        # The same resolved cast owns shot scopes, image bindings and audible
        # forms. Retain the original offscreen speakers without adding bodies.
        from .presence import presence_type
        voice=copy.deepcopy(ctx['formal_scene_relationships']['episode'])
        source={s['scene_id']:s for s in p['relationships']['episodes'][episode_id]['scenes']}
        for sc in voice.get('scenes',()):
            sc['people'].extend(copy.deepcopy(row) for row in source[sc['scene_id']].get('people',())
                                if presence_type(row) in ('offscreen','mentioned'))
        ctx['_speaker_scene_relationships']=voice
    if wire.enabled(ctx):
        prepared = batch.cast(ctx) if batch is not None else None
        if (payload_only or view == "director") and not supplemented:
            # Resolve listeners from the same episode roster as the full request.
            # Only schema, examples and directions can be skipped for a read.
            from formal_scene_relationships import attach
            snapshot=wire.build_snapshot(ctx, prepared=prepared)
            _, data=attach('',snapshot['wire'],ctx)
            _project_episode(data, p, episode_id, style, hints)
            if view == 'director':
                _director_facts(data,p,episode_id,False)
                return _finish_director('',data,None)
            _prepare_turns(data, p, episode_id, False)
            compact={k:data[k] for k in ('visual_binding_directory','required_dialogue',
                                         'locked_appearance_descriptions','dialogue_boundary_policy','collective_speakers') if k in data}
            from .storyboard_repair import attach_initial_pacing
            attach_initial_pacing({'payload':compact,'system':''})
            if view in ('source','expansion'):
                compact['source_units']=data.get('source_units', [])
            if view == 'expansion':
                # Do not expose the shared cast or any mutable series state.
                # Keep this private snapshot out of the model request and job.
                from .snapshot_copy import copy_data
                reference={**snapshot,'wire':{'image_reference_limit':snapshot['wire']['image_reference_limit']}}
                return {'payload':compact, '_reference_snapshot':copy_data(reference)}
            return {'payload':compact}
        system, payload, response_format = wire.request(ctx, with_format=True, prepared=prepared, director=True)
    else:
        if batch is not None and payload_only and not supplemented:
            from .snapshot_copy import copy_data
            ctx['global_asset_registry'] = copy_data(ctx['global_asset_registry'])
        import storyboard_episode_plan as ep
        system, payload = ep.request(ctx)
        response_format=ep.response_format(ctx)
    if policy in VISUAL_LABEL_POLICIES:
        system+='\n对于 required_dialogue 中 ambiguous_os=true 的原文 OS：结合该场上下文判断。电话、设备播放或画外真人发声使用 delivery=off_screen；明确内心独白使用 delivery=source。保留说话人和原文。原文是内心、心声等明确标注时仍按原类型处理。'
        system+='\n对于 ambiguous_visual=true 的视频方括号原文，结合完整场次语境判断：若确为屏幕/视频画面标签而非朗读，选 visual_only 并保留原始画面内容；若是视频中实际说出的对白则选 off_screen 并原文发声；不确定时选 source 保留声音。不得仅凭方括号判定，也不得删减原文。其他对白不可用 visual_only。'
        if policy==SOURCE_VISUAL_LABEL_POLICY and any(t.get('ambiguous_visual') for t in payload.get('required_dialogue',[])):
            system+='\n仅对 ambiguous_visual 的有声区间，原文明确支持时可在 speaker_choice 选择已发放人物身份；没有明确依据时填 null，作为未确认设备声音；画面和普通对白均填 null。禁止猜测说话人。'
        if policy==SOURCE_VISUAL_LABEL_POLICY:
            system+='\n同一原文区间如果既须显示为源画面又被朗读，使用 visual_and_audio；同一对白只发声一次，不得复制原文区间。标记 ambiguous_visual_mixed 的同一来源可能同时包含画面描述和声音。结合上下文判断并按原文 Unicode 字符位置切成连续且不遗漏的区间；画面使用 visual_only，实际对白使用 source 或 off_screen，切勿念出仅属画面的描述，也不得将对白当作画面省略。无法确定某部分时保留声音。' 
    system = storyboard_system(system)
    if 'video_aspect' in p:
        from .video_format import aspect
        system += '\nThe final video frame is '+aspect(p)+'. Compose all shot framing and camera movement for this frame orientation.'
    _project_episode(payload, p, episode_id, style, hints)
    system+='\nFor each shot use the current scene presence_type. A mentioned person is part of the original spoken words only. Do not select that person as a visible actor, speaker, voice reference or listener on the basis of a name in dialogue. An actual offscreen speaker keeps their own turn and voice without a body-image binding.'
    # The frozen context and response schema remain complete; only the outgoing
    # payload drops explicitly other-episode technical evidence identifiers.
    from .storyboard_input_projection import apply_scene_reference_instruction, constrain_storyboard_prop_schema
    _director_facts(payload, p, episode_id, supplemented)
    system = apply_scene_reference_instruction(system, payload)
    constrain_storyboard_prop_schema(payload, response_format)
    if payload.get('source_scene_header_hints'):
        system+='\nSource scene-header hints identify exact unchanged source paragraphs; treat them as scene headings without adding story facts.'
    # Extend only the current compact turn allocation. The model supplies a
    # source-linked voice age in the same episode call; old saved schemas and
    # receipts remain readable without these fields.
    from .storyboard_source_bindings import evidence_assets
    voice_assets = evidence_assets(p, payload)
    evidence_ids = sorted({u['paragraph_id'] for u in payload.get('source_units', [])
                           if u.get('paragraph_id') and not u.get('analysis_only')} | voice_assets.keys())
    addressee_ids=sorted({row['person_ref'] for row in payload.get('person_roster',[]) if row.get('person_ref')})
    def extend_schema(node):
        if isinstance(node, dict):
            props = node.get('properties', {})
            if isinstance(props,dict) and isinstance(props.get('scene_image_required'),dict):
                props['scene_image_required']['enum']=[True]
            if 'turn_ref' in props and 'part_start' in props and 'delivery' in props:
                props['voice_stage'] = {'type': 'string', 'enum': ['unknown','infant','child','teen','adult','elder'],
                    'description': 'Age of this exact dialogue speaker at this moment, supported by the source or locked assets; unknown if unresolved.'}
                props['voice_evidence_ref'] = {'type': 'string', 'enum': [''] + evidence_ids,
                    'description': 'Source paragraph or locked asset supporting known age and/or gender; empty when both are unknown.'}
                props['voice_gender'] = {'type': 'string', 'enum': ['unknown','male','female'],
                    'description': 'Source-supported gender of this exact speaker; unknown if unspecified.'}
                props['addressee_ref']={'type':['string','null'],'enum':[None]+addressee_ids,
                    'description':'The issued person_ref this part of the turn addresses when supported by the source; null when unknown, self-talk, narration or no definite addressee. Never infer from the number of visible people.'}
                node['required'].extend(['voice_stage', 'voice_gender', 'voice_evidence_ref','addressee_ref'])
            for value in node.values(): extend_schema(value)
        elif isinstance(node, list):
            for value in node: extend_schema(value)
    extend_schema(response_format)
    # The first stage is a locked director plan, not the video prompt.
    schema = response_format['json_schema']['schema']
    segment_schema = schema['properties']['segments']['items']['properties']['segment']
    segment_schema['properties'].pop('video_prompt_fields')
    segment_schema['required'].remove('video_prompt_fields')
    segment_schema['properties']['opening_frame_mode'] = {
        'type':'string', 'enum':['independent','previous_tail'],
        'description':'For new plans use independent. Continue action and eyelines in the new framing. Preserve any existing explicit anchor in a locked repair.'}
    segment_schema['required'].append('opening_frame_mode')
    shot_schema = segment_schema['properties']['shots']['items']
    shot_schema['properties'].pop('video_direction')
    shot_schema['properties']['director_plan'] = {'type':'string', 'description':'中文详细导演计划：本镜的站位、原稿动作及结果、景别、既定运镜、日夜和必要自然声音；不写英文视频提示词或对白。'}
    shot_schema['required'] = ['director_plan' if key == 'video_direction' else key for key in shot_schema['required']]
    from .storyboard_prompt_contract import director_prose
    system=director_prose(system)
    from .shot_count_policy import current_format
    response_format = current_format(response_format)
    if supplemented:
        response_format = dialogue_supplement.schema_with_turns(response_format, payload)
        system += ('\nThe authoritative source order is the order of the required_dialogue array. '
                   'source_turn_index preserves previously issued identifiers and can be nonconsecutive.')
    system += ('\nFor every dialogue entry provide voice_stage, voice_gender and voice_evidence_ref. Determine the actual speaker age and gender at this turn from supplied source or locked assets, including off-screen, internal and voice-over speech. Check the speaker’s own identity and individual LOOK for explicit voice facts. Keep them consistent across reactions and costume changes. Never take them from the listener, a group portrait, clothing style, a job title or a name. Choose unknown for any uncertain dimension. If both dimensions are unknown use an empty evidence ref; otherwise cite its own source paragraph, a paragraph shown in this shot, or an issued CHARACTER, LOOK or VOICE belonging to the exact speaker. Evidence absence means use unknown, never cite an unrelated asset. Keep voice identity and dialogue unchanged. For each dialogue entry set addressee_ref to the issued person_ref addressed when the source and scene context support it; otherwise null, including self-talk, narration and unresolved cases. Never infer a recipient from the number of visible people. Express this direction in the shot plan. Other visible people remain silent unless speaking their own turn.')
    request = _finish_director(system,payload,response_format,defer_guide)
    request.update(response_format=response_format, context=ctx,
        voice_evidence_assets={aid: {key: asset.get(key) for key in ('asset_type','parent_asset_id')}
                               for aid,asset in voice_assets.items()})
    return request


def _finish_director(system,payload,response_format,defer_guide=True):
    from .request_compaction import storyboard_bindings
    from .storyboard_prompt_contract import apply, field_guide
    from .shot_count_policy import current_text
    if payload.get('collective_speakers'):
        system+=('\ncollective_speakers maps each source-confirmed unison turn to the named people already in this scene. '
                 'Keep that single turn and its speaker ID. Show the indicated members together for their shared line, '
                 'with other people listening silently. Keep each individual turn separate.')
    payload,system=storyboard_bindings(payload,system)
    system=apply(system,payload,response_format)
    if not defer_guide:
        system=field_guide(system,response_format,local=True)
    request={'system':current_text(system),'payload':payload}
    from .storyboard_repair import attach_initial_pacing
    attach_initial_pacing(request)
    return request
