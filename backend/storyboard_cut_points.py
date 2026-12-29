"""Keep API-authored cut points separate from the saved frame intervals."""
from .snapshot_copy import copy_data
import math
import re

from .shot_count_policy import MAX_SHOTS, MIN_SHOTS, TARGET, current_text

KEY = 'storyboard_cut_points'
ORDERED_SPEECH = 'storyboard_ordered_speech'
INLINE_CUTS = 'storyboard_inline_cuts'
_INVALID = '镜头切换点无效'
# Some compatible providers turn numeric bounds into regular expressions.
# Use stable decimal endpoints on the wire; materialize enforces the open interval.
_CUT_MIN = 0
_CUT_MAX = 10
_CUT_INSTRUCTION = (
    'Plan the original action, dialogue, pauses and reactions at a natural pace before placing cuts. '
    + TARGET + ' The first shot starts implicitly without a timestamp. '
    'Return cut_points in shot order: one time in seconds from the segment start for each subsequent shot. '
    'For three shots, [3.2, 6.8] means cut to shot 2 at 3.2 seconds and shot 3 at 6.8 seconds. '
    'Those numbers are illustrative. Choose your own strictly increasing cut points between 0 and 10. '
    'Never return start/end for a shot or add 0 or 10 to cut_points. The final shot ends implicitly at 10. '
)
TIMED_INSTRUCTION = (
    _CUT_INSTRUCTION + 'Dialogue start/end uses the segment clock, within the containing shot. An audible turn can '
    'continue over a cut with its exact consecutive words and same owner. Add another ten-second segment '
    'if the content cannot fit naturally.'
)
_ORDERED_INSTRUCTION = (
    'In each shot list the assigned original dialogue parts in source order, using turn_ref, exact part_start/part_end, '
    'the supported addressee, and the allowed delivery. The frozen turn identifies its speaker and original voice. '
    'Leave actual speech onset and end to the video model. Plan complete natural speech, pauses and visible actions '
    'within the segment before choosing its cuts. Estimate conversational reading time per shot, with space for punctuation, '
    'speaker changes, scripted pauses and actions that must happen before or after the line. Reallocate cuts within the ten seconds first. '
    'When a turn continues across a listener or empty-scene cut, keep the original voice audible over the cut; '
    'listeners keep their mouths closed. When the segment still cannot fit the action and speech naturally, '
    'continue at a natural phrase boundary in the next ten-second segment with the same voice from the next exact '
    'source word. Before returning, check that each turn starts at character 0, reaches its full char_length without '
    'a gap or repeat, and is finished before the next turn. Do not output speech timestamps in JSON or directions.'
)
INSTRUCTION = _CUT_INSTRUCTION + _ORDERED_INSTRUCTION
INLINE_LAYOUT = (
    TARGET + ' Return first_shot without a time field, followed by one to three following_shots. '
    'Each following shot has one cut_at in seconds from the segment start, strictly increasing and inside (0, 10). '
    'A cut_at starts the shot that owns it. The first shot starts at 0 and the last shot ends at 10 implicitly. '
    'Do not return a separate cut_points array or shot start/end. '
)
INLINE_INSTRUCTION = INLINE_LAYOUT + _ORDERED_INSTRUCTION


def use_current(request):
    """One contract for any newly issued plan or repair."""
    request.update({KEY: True, ORDERED_SPEECH: True, INLINE_CUTS: True})
    ordered_dialogue_schema(request['response_format'])
    return request


def ordered_dialogue_schema(response_format):
    """Keep cut boundaries and source-character intervals in the local contract."""
    def visit(node):
        if isinstance(node, dict):
            properties = node.get('properties', {})
            if {'director_plan', 'source_paragraph_ids'} <= properties.keys():
                properties['director_plan']['minLength'] = 1
            if {'turn_ref', 'part_start', 'part_end'} <= properties.keys():
                for key in ('start', 'end'):
                    properties.pop(key, None)
                    if key in node['required']:
                        node['required'].remove(key)
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(response_format)


def _schema_format(response_format, *, inline=False):
    result = copy_data(response_format)

    def visit(node):
        if isinstance(node, dict):
            properties = node.get('properties', {})
            if 'duration' in properties and properties.get('shots', {}).get('type') == 'array':
                shots = properties['shots']['items']
                for key in ('start', 'end'):
                    del shots['properties'][key]
                    shots['required'].remove(key)
                if inline:
                    following = copy_data(shots)
                    following['properties']['cut_at'] = {
                        'type': 'number', 'minimum': _CUT_MIN, 'maximum': _CUT_MAX, 'description': 'Start of this shot, strictly in (0, 10).'}
                    following['required'].append('cut_at')
                    del properties['shots']
                    properties['first_shot'] = shots
                    properties['following_shots'] = {'type': 'array', 'minItems': MIN_SHOTS - 1,
                                                     'maxItems': MAX_SHOTS - 1, 'items': following}
                    node['required'].remove('shots')
                    node['required'].extend(('first_shot', 'following_shots'))
                else:
                    properties['cut_points'] = {
                        'type': 'array', 'minItems': MIN_SHOTS - 1, 'maxItems': MAX_SHOTS - 1,
                        'items': {'type': 'number', 'minimum': _CUT_MIN, 'maximum': _CUT_MAX},
                        'description': 'Exactly one increasing cut point for each shot after the first; exclude 0 and 10.',
                    }
                    node['required'].append('cut_points')
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(result)
    return result


def _candidate_view(value, *, inline=False, ordered=False):
    """Display retained shot plans in the same shape the model must return."""
    if isinstance(value, list):
        return [_candidate_view(item, inline=inline, ordered=ordered) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: _candidate_view(item, inline=inline, ordered=ordered) for key, item in value.items()}
    if ordered and {'turn_ref', 'part_start', 'part_end'} <= result.keys():
        result.pop('start', None)
        result.pop('end', None)
    shots = result.get('shots')
    if isinstance(shots, list) and shots and all(isinstance(shot, dict) and 'dialogue' in shot for shot in shots):
        cuts = ([shot.get('start') for shot in shots[1:]] if any('start' in shot or 'end' in shot for shot in shots)
                else result.get('cut_points'))
        if cuts is not None:
            # An invalid legacy array supplies no reliable shot-to-cut mapping.
            # Its exact values remain visible separately in technical_issues.
            use_cuts = isinstance(cuts, list) and len(cuts) == len(shots) - 1
            for shot in shots:
                shot.pop('start', None)
                shot.pop('end', None)
            if inline:
                result.pop('cut_points', None)
                del result['shots']
                result['first_shot'] = shots[0]
                result['following_shots'] = [{**shot, 'cut_at': cuts[index] if use_cuts else None}
                                             for index, shot in enumerate(shots[1:])]
            else:
                result['cut_points'] = cuts
    return result


def outgoing(request):
    if not request.get(KEY):
        return request
    from .storyboard_prompt_contract import current_spatial_rules, field_guide

    inline = request.get(INLINE_CUTS, False)
    ordered = request.get(ORDERED_SPEECH, False)
    response_format = _schema_format(request['response_format'], inline=inline)
    payload = request['payload']
    if request.get('patch_contract'):
        payload = {**payload}
        for key in ('candidate', 'candidate_segment', 'affected_segments', 'next_segment', 'preceding_segment',
                    'previous_final_shot', 'zero_duration_shot', 'timing_repair_groups'):
            if key in payload:
                payload[key] = _candidate_view(payload[key], inline=inline, ordered=ordered)
    from .storyboard_wire_ownership import prepare_outgoing
    response_format,payload = prepare_outgoing(request,response_format,payload, private_schema=True)
    from .storyboard_locked_pacing import COUNT_CONTRACT, KEY as PACING_WIRE, enabled as locked_pacing, outgoing as pacing_outgoing, rule as pacing_rule
    from .director_brief import MARKER
    from .storyboard_scene_scope import CAST_SCOPE_RULE
    scope_rule=('\n'+CAST_SCOPE_RULE) if payload.get('shot_reference_scopes') else ''
    if (not locked_pacing(request) and not request.get('patch_contract') and inline and ordered
            and request.get('director_instruction') == MARKER and payload.get('task_mode') == 'PLAN_EPISODE'):
        from .storyboard_scene_scope import text_only_props
        if payload.get('shot_reference_scopes'):
            from .director_brief import prop_note
            scope_rule += '\n'+prop_note(text_only_props(request))
        # This brief already speaks the issued shot/speech format. Reapplying
        # the archived offset grammar here used to provide conflicting fields.
        return {**request, 'system': current_spatial_rules(request['system'])+scope_rule,
                'payload': payload, 'response_format': response_format}
    if locked_pacing(request):
        response_format,payload=pacing_outgoing(request,response_format,payload)
        # Free-form dialogue and root metadata are incompatible with the
        # locked per-shot allocation. Keep just the issued scope rules.
        system=pacing_rule(request)
        if payload.get('retained_action_paragraph_ids'):
            system+=' retained_action_paragraph_ids中的动作要落实到实际镜头，保留对应出处；已经在该范围外完成的动作不用重演。'
        if request.get(PACING_WIRE)==COUNT_CONTRACT and any(
                g.get('speech_pacing_windows') for g in payload.get('timing_repair_groups',[]) or [payload.get('locked_range') or {}]):
            system+=(' speech_pacing_windows按原稿场次和自然停顿建议各十秒段领取第first_part到last_part项。'
                     'parts是该段建议合计，分到各镜，不整段重复填。rough_spoken_seconds按这些项合读估算，余量留给不能同时完成的动作。'
                     '改切点时从未分配的下一项续接，原文段落与镜头对应，不把对白挤到前段、末段空等。')
        elif request.get(PACING_WIRE)!=COUNT_CONTRACT and (
                payload.get('segments_needing_more_than_ten_seconds') or
                (payload.get('locked_range') or {}).get('suggested_segment_end_refs')):
            system+=(' 对白已经超过十秒的原段，先在已发放的自然断点把实际台词分配到相邻十秒段。'
                     'suggested_segment_end_refs逐段给出建议结束项；下一段从下一项接着说。'
                     '可随动作调整这些建议，但不能将对白都挤在前段，再用全静默段凑段数。'
                     '原稿确有的无声动作镜头仍可填 SILENT。')
        if request.get('locked_range_group') is not None:
            system=system.replace('时间返修仅返回 operations，每个已发放组只填 replacement。','范围返修仅返回 replacement，参考 locked_range。')
        if request.get('truncated_suffix_repair') or request.get('append_only'):
            system+=' 这是断流接续：保留锁定前段；replacement只修受影响的已收片段并接完缺失结尾。结尾动作按source_units拍全，不重演前段。'
        cut_rules=(INLINE_INSTRUCTION if inline else INSTRUCTION).split(_ORDERED_INSTRUCTION,1)[0]
        instruction=cut_rules + (
            '\nUse each issued shot reference scope with its original location, visible bindings and props. '
            'Use a visible character only with its allowed existing binding. Preserve the source-supported movement, axis, time of day and exact actions. '
            'If the same source paragraph explicitly shows a person triggering playback followed by the recording, use the actual physical location for the trigger and the recording location only for an interior camera view of that recording. '
            'Do not add dialogue to visual directions. Follow each group’s issued issues and minimum_replacement_segments. '
            'Only for an issued VIDEO_REQUIRED_IMAGE_CAPACITY issue, preserve actual actors, actions and mandatory image bindings; the caller applies eligible text-only props, then eligible silent roles in order: non-fixed background crowds, ordinary supporting roles, important supporting roles. Split only the affected clip when these cannot fit the required image union. '
            'Return one JSON object satisfying the schema. No music, subtitles or editorial text.'
        )
        from .shot_identity import CAST_ALIGNMENT_RULE, POLICY as SHOT_IDENTITY, SOURCE_VISUAL_GROUP_RULE
        if payload.get('shot_identity_policy')==SHOT_IDENTITY:
            instruction+='\n'+CAST_ALIGNMENT_RULE
        if payload.get('source_visual_groups_by_scene'):
            instruction+=SOURCE_VISUAL_GROUP_RULE
    else:
        system, instruction = _instructions(request, payload, inline, ordered)
        # Render only after speech, shot references and repair scope have their
        # final shape. Never rewrite exact fields or issued enums as prose.
        system = field_guide(system, response_format)
    return {**request, 'system': current_spatial_rules(system) + scope_rule + '\n' + instruction, 'payload': payload,
            'response_format': response_format}


def _instructions(request, payload, inline, ordered):
    """Timing-only patches have their own schema and never need this conversion."""
    from .storyboard_prompt_contract import SEGMENT_CLOCK
    from .storyboard_wire_ownership import enabled as owned_wire, choices_enabled, group_choices_enabled, OWNED_RULE, CHOICE_RULE
    from .text_rules import normalize_reference_budget_instruction
    system = normalize_reference_budget_instruction(current_text(request['system']))
    if inline:
        system = system.replace('每个shots数组项严格对应一个连续镜头', 'first_shot及following_shots中的每个镜头对象严格对应一个连续镜头')
    system = system.replace(SEGMENT_CLOCK, '')
    system = system.replace('Keep exact start/end values for shots and dialogue in their structured fields.',
                            'Use the structured cut points and dialogue fields.')
    system = system.replace('并分配连续时间；', '；')
    system = re.sub(r'每个十秒段独立从0计时：[^\n]*?每个新段才重新从0计时。', '', system)
    system = system.replace(TARGET, '')
    if ordered:
        system = _ordered_instructions(system)
    instruction = INLINE_INSTRUCTION if inline else INSTRUCTION if ordered else TIMED_INSTRUCTION
    if owned_wire(request):
        from .dialogue_boundaries import INSTRUCTION as RAW_OFFSETS
        system = system.replace(RAW_OFFSETS,'')
        system = system.replace('Use whole_part for unsplit speech. Offsets are Unicode codepoints in the exact source text, including punctuation and spaces. For a split consider pause_candidate_offsets first, then another natural phrase boundary in safe_split_offsets when supplied.',
            'Use the supplied source_slice protocol and prefer a complete phrase at a natural pause.')
        system = system.replace('The supplied safe_split_offsets only protect lexical boundaries; they do not prove that a phrase is natural or that the time is sufficient.',
            'The issued source_boundaries protect lexical boundaries; choose only a natural phrase that fits.')
        system = system.replace('pause_candidate_offsets','preferred_boundary_indices').replace('safe_split_offsets','source_boundaries')
        # The rebuilt schema owns field names. Legacy prose still refers to
        # character offsets in source evidence; never request those as output.
        def wire_line(line):
            if line.lstrip().startswith('$.') or line.startswith('SCHEMA-DERIVED'):
                return line
            line = re.sub(r'(?<!source_)(?:part_start\s*/\s*part_end|whole_part\.part_start|whole_part\.part_end)',
                          'source_slice',line)
            line = re.sub(r'(?<![A-Za-z_])(?:part_start|part_end)(?![A-Za-z_])','source_slice',line)
            line = re.sub(r'(?<![A-Za-z_])prop_refs(?![A-Za-z_])','scene_prop_refs',line) if 'scene_prop_directory' in payload else line
            return line
        system = '\n'.join(wire_line(line) for line in system.split('\n'))
        if choices_enabled(request):
            # Only the issued speech choice is a writable reference. Remove the
            # old numeric offset vocabulary from every newly dispatched repair.
            replacements={
                'Use the supplied source_slice protocol and prefer a complete phrase at a natural pause.':
                    'Use the issued speech_ref choices and prefer a complete phrase at a natural pause.',
                'The issued source_boundaries protect lexical boundaries; choose only a natural phrase that fits.':
                    'The issued speech choices protect lexical boundaries; choose only a natural phrase that fits.',
                '按原文 Unicode 字符位置切成连续且不遗漏的区间':'按发放的speech_ref选择连续且不遗漏的原文区间',
                'turn_ref和半开字符范围':'speech_ref所对应的原文范围',
                'turn_ref和连续的原文字符范围':'speech_ref及其连续原文',
                '使用whole_part或已提供的source_boundaries，在完整词句边界拆分。':'选择发放的完整句或自然意群speech_ref。',
                'whole_part':'完整句speech_ref',
                'source_slice':'speech_ref',
                'source_boundaries':'speech_choices',
                'preferred_boundary_indices':'speech_choices中的自然意群',
                'char_length':'完整原句',
                '半开字符范围':'已发放的原文范围',
                '字符偏移':'原文范围',
                '字符下标':'原文范围',
                '连续字符范围':'连续原文范围',
                'Allocate consecutive exact ranges from offset 0, consume the entire current sentence before starting the next.':
                    'Choose consecutive issued speech_ref values, consuming each sentence exactly once before the next.',
                'Allocate consecutive exact ranges from offset 0':'Choose consecutive issued speech_ref values from the sentence beginning',
            }
            for old,new in replacements.items():system=system.replace(old,new)
            if group_choices_enabled(request) and payload.get('timing_repair_groups'):
                rule=CHOICE_RULE.replace('在required_dialogue的speech_choices中','只在当前timing_repair_groups项自己的speech_choices中')
                # The old patch prose described independently chosen numeric
                # operations. The new wire has exact fixed keys and no such fields.
                system=system.replace('每组返回一个operations项，start_index与组一致，delete_count等于replace_count。segments只包含本组待替换片段；',
                    'operations为对象，逐个返回已发放的group_key，组内只填replacement数组；')
                rule+='operations使用每个已发放group_key作为固定属性，组内只填replacement。不得填写start_index或delete_count，不得遗漏、复制或新增组。严禁使用其他组的speech_ref，组间不连续。recommended_speech_sequence是完整且不重叠的建议交付顺序，优先逐项用完，不得只使用拆句的前半句；可按自然语速重新组合本组其他合法编号，但必须覆盖全部锁定原文。'
            else:rule=CHOICE_RULE
            instruction = instruction.split(_ORDERED_INSTRUCTION,1)[0] + rule
        else:
            instruction = instruction.split(_ORDERED_INSTRUCTION,1)[0] + OWNED_RULE
    if payload.get('shot_reference_scopes'):
        system=system.replace('scene_prop_refs','shot_references.prop_refs')
        for old,new in {
            'Select the logical scene_ref/scene_image_required':'Select shot_references.scope_ref and scene_image_required',
            "Use source_scene_roster's logical scene_ref and its supplied locked LOCATION.":"Use the scope_ref in shot_reference_scopes and its locked LOCATION; source_scene_roster is lookup context.",
            'same place retains its scene_ref/LOC':'same place retains its locked LOCATION',
            'while retaining scene_ref':'while retaining the locked LOCATION',
            '每个镜头的scene_ref必须取自其原稿范围对应场次的实际LOCATION':'每个镜头的shot_references.scope_ref必须对应原稿范围所属场次的实际LOCATION',
            '提示词展开沿用锁定scene_ref及其场景图':'提示词展开沿用已锁定实际LOCATION及其场景图',
            'Each visible_characters row':'Each shot_references.visible_characters row',
            '出镜造型只在visible_characters选择':'出镜造型只在shot_references.visible_characters选择',
            'visible_characters is the sole shot visibility':'shot_references.visible_characters is the sole shot visibility',
        }.items():system=system.replace(old,new)
        instruction=instruction.replace('scene_prop_refs只从本镜原文所属场次已发放的scene_prop_directory选择，没有时填[]。','')
        instruction+=('\n每镜只填一次shot_references对象：先按实际原文来源选择shot_reference_scopes中的scope_ref，'
            '再从同一scope_ref的source_paragraph_ids、binding_refs和prop_refs选择本镜所需的原文、出镜造型和道具。'
            'scope_ref已经唯一包含场次及实际地点，不再另外填写scene_ref。禁止在顶层镜头重复source_paragraph_ids、visible_characters或prop_refs。'
            '整集人物及造型目录仅用于名称和外观查询，不是其他场次的可选范围。'
            '同地点同日夜连续场标题时，可以选择已发放的共享scope_ref，但仅使用全部关联场次均锁定的共同造型和道具；'
            '其他跨场镜头应在实际转场处切开。原稿中走向、望向某人属于方向，未独立出镜者只保留该方向动作；'
            '不能把对白提名或方向对象当成新增出镜者。真正明确出镜但本场漏绑时先修场次关系，不猜选其他场次造型。')
    return system, instruction


def _ordered_instructions(system):
    """Remove legacy timestamp directions while keeping the frozen source ranges."""
    system = system.replace('delivery, start, end, voice_stage', 'delivery, voice_stage')
    system = re.sub(r'start/end are (?:audible|the API-planned)[^.]*\.(?: A visual_only entry likewise stays inside its containing shot\.)?',
                    'Dialogue parts are listed in source order inside their assigned shot.', system)
    for old in (
        '片段内对白时间属于其镜头，有声对白不得重叠',
        '对白时间落在所属镜头内，有声对白不得重叠',
        '对白处于所属镜头内，有声对白不得重叠',
    ):
        system = system.replace(old, '逐镜按原稿顺序保留有声对白')
    return system


def _layout(node):
    if 'first_shot' in node or 'following_shots' in node:
        following = node.get('following_shots')
        if isinstance(following, list) and all(isinstance(shot, dict) for shot in following):
            first = node.get('first_shot')
            if isinstance(first, dict) and 'cut_at' not in first and 'shots' not in node and 'cut_points' not in node:
                return [first, *following], [shot.get('cut_at') for shot in following]
        return [], []
    if 'cut_points' in node:
        return node.get('shots'), node['cut_points']
    return None


def _valid_layout(shots, cuts):
    return (isinstance(shots, list) and isinstance(cuts, list) and MIN_SHOTS <= len(shots) <= MAX_SHOTS
            and len(cuts) == len(shots) - 1
            and all(type(cut) in (int, float) and math.isfinite(cut) for cut in cuts)
            and all(left < right for left, right in zip([0, *cuts], [*cuts, 10]))
            and all(isinstance(shot, dict) and not {'start', 'end'}.intersection(shot) for shot in shots))


def invalid_segment_cuts(candidate):
    """Locate every invalid segment without inventing an assignment."""
    issues = []
    for index, item in enumerate(candidate.get('segments', [])):
        segment = item.get('segment', item) if isinstance(item, dict) else None
        layout = _layout(segment) if isinstance(segment, dict) else None
        if layout is None or _valid_layout(*layout):
            continue
        shots, cuts = layout
        count = len(shots) if isinstance(shots, list) else 0
        issues.append({'code': 'INVALID_SEGMENT_CUTS', 'segment_index': index, 'shot_count': count,
                       'received_cuts': copy_data(cuts),
                       'detail': f'第{index+1}段有{count}镜，切点必须与后续镜头逐一对应、按顺序递增且在0与10秒之间。'})
    return issues


def materialize(candidate, request, *, strict=True):
    """Derive adjoining intervals without changing any model-authored cut."""
    if not request.get(KEY):
        return False
    changed = False

    def visit(node):
        nonlocal changed
        if isinstance(node, dict):
            layout = _layout(node)
            if layout is not None:
                shots, cuts = layout
                if not _valid_layout(shots, cuts):
                    if strict:
                        raise ValueError(_INVALID + '：每个10秒段需要2至4镜，后续每镜一个切换点，按顺序递增且位于0与10秒之间。')
                    if 'first_shot' in node and shots:
                        node.pop('first_shot', None)
                        node.pop('following_shots', None)
                        for shot in shots:
                            shot.pop('cut_at', None)
                        node.update(shots=shots, cut_points=cuts)
                    return
                for key in ('cut_points', 'first_shot', 'following_shots'):
                    node.pop(key, None)
                node['shots'] = shots
                bounds = [0, *cuts, 10]
                for index, shot in enumerate(shots):
                    shot.pop('cut_at', None)
                    shot.update(start=bounds[index], end=bounds[index + 1])
                changed = True
                return
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    if strict:
        issues = invalid_segment_cuts(candidate)
        if issues:
            raise ValueError(_INVALID + '：' + '；'.join(issue['detail'] for issue in issues))
    visit(candidate)
    return changed
