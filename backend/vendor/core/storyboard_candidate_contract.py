"""Shared, versioned storyboard data boundaries; no I/O or content approval.

Only newly frozen jobs use this contract. Native responses remain untouched;
patch protocols still own their receipts and the API owns semantic decisions.
"""
from copy import deepcopy
from integrated_storyboard_prompt import (ACTION_PERFORMANCE_KEY, ACTION_PERFORMANCE_POLICY,
                                         SHOT_ALIGNMENT_KEY, SHOT_ALIGNMENT_POLICY)

from v2_text_repair_protocol import PatchProtocolError, canonical_hash as sha

FIELD = 'storyboard_data_contract'
VERSION = 1
FROZEN_FIELDS = ('storyboard_first_response_policy', 'storyboard_source_direction_policy', 'storyboard_source_action_ledger_policy', 'storyboard_source_continuity_policy', 'storyboard_source_continuity_snapshot_sha256', 'storyboard_dialogue_tag_compat_policy', 'rule_stage_scope_policy', 'storyboard_source_speech_policy', 'storyboard_output_normalization_policy', 'storyboard_prompt_container_policy', 'storyboard_single_output_policy', 'text_input_projection_policy', 'storyboard_actor_binding_policy', 'text_execution_policy', FIELD, ACTION_PERFORMANCE_KEY, SHOT_ALIGNMENT_KEY, 'text_capacity_contract', 'text_request_capacity',
                 'storyboard_reaction_prompt_policy', 'storyboard_local_source_review_policy',
                 'storyboard_scene_location_contract','h3_concrete_policy','storyboard_scene_reference_policy',
                 'text_result_policy','video_prompt_generation_policy')
CONTROLS = frozenset(('REPLAN_REQUIRED', 'NEEDS_EVIDENCE', 'UNRESOLVED', 'SOURCE_METADATA_ONLY'))
FROZEN_FIELDS=('storyboard_scene_continuity_policy','storyboard_scene_image_snapshot','storyboard_cast_image_plan_policy','storyboard_source_audio_policy','h3_speech_render_policy','storyboard_original_source_projection_policy',*FROZEN_FIELDS)
FROZEN_FIELDS=('storyboard_episode_plan_policy','storyboard_content_review_policy','storyboard_planned_reference_sha256','storyboard_reference_overflow_policy',*FROZEN_FIELDS)
_RESPONSE_FIELDS = frozenset(('status', 'segment', 'candidate', 'patches', 'issues',
    'repair_id', 'unit_id', 'base_sha256', 'binding_sha256', 'next_cursor', 'done'))


class StoryboardControlResponse(ValueError):
    """An explicit model control answer has no publishable candidate."""
    def __init__(self, response):
        self.code = response['status']
        self.response = deepcopy(response)
        super().__init__(str(response.get('reason') or self.code))
        self.diagnostic = {'code': self.code, 'path': 'response.status',
                           'message': str(self), 'candidate_available': False}


def enabled(job):
    from storyboard_episode_plan import enabled as episode_enabled
    episode_enabled(job)
    from storyboard_reference_scope_policy import check_job
    check_job(job)
    from storyboard_reference_overflow import check_job as overflow_job
    overflow_job(job)
    from storyboard_first_response import check_job
    first=check_job(job)
    from storyboard_cast_image_planning import check_job as cast_job
    from storyboard_source_audio_policy import check_job as music_job
    cast_enabled,music_enabled=cast_job(job),music_job(job)
    if (cast_enabled or music_enabled) and not first:raise ValueError('New cast/audio policies require native first-response policy')
    from h3_speech_render_policy import check_job as speech_job
    if speech_job(job) and not first:raise ValueError('H3 speech policy requires native first-response policy')
    from production_source_authority import check_job as source_view_job
    if source_view_job(job) and not first:raise ValueError('New source view requires frozen first-response policy')
    from storyboard_source_directions import check_job as direction_job
    direction_job(job)
    from storyboard_dialogue_tag_compat import enabled as dialogue_tag_enabled
    dialogue_tag_enabled(job)
    from storyboard_source_action_ledger import enabled as action_enabled
    from storyboard_source_continuity import enabled as continuity_enabled
    action_enabled(job); continuity_enabled(job)
    from storyboard_scene_continuity_v2 import enabled as scene_enabled
    scene_enabled(job)
    payload, versions = job.get('payload', {}), job.get('versions', {})
    if FIELD not in payload and FIELD not in versions:
        return False
    if any(type(value.get(FIELD)) is not int or value[FIELD] != VERSION
           for value in (payload, versions)):
        raise ValueError('Storyboard data contract differs from its frozen job versions')
    return True


def frozen_markers(inputs):
    result = {key: deepcopy(inputs[key]) for key in FROZEN_FIELDS if key in inputs}
    from storyboard_episode_plan import marker as episode_marker
    episode_marker(result)
    from storyboard_reference_scope_policy import marker
    marker(result)
    from storyboard_reference_overflow import marker as overflow_marker
    overflow_marker(result)
    from storyboard_scene_continuity_v2 import marker as scene_marker
    scene_marker(result)
    from h3_speech_render_policy import marker as speech_marker
    speech_marker(result)
    from storyboard_cast_image_planning import marker as cast_marker
    from storyboard_source_audio_policy import marker as music_marker
    cast_marker(result);music_marker(result)
    from storyboard_first_response import validate_marker as first_marker
    first_marker(result)
    from production_source_authority import validate_marker as source_view_marker
    if source_view_marker(result) and 'storyboard_first_response_policy' not in result:
        raise ValueError('New source view requires frozen first-response policy')
    from text_pipeline_efficiency import frozen
    frozen(result)
    from text_input_projection import validate_marker
    from storyboard_actor_binding import validate_marker as actor_marker
    validate_marker(result); actor_marker(result)
    from storyboard_prompt_container import validate_marker as container_marker
    from storyboard_single_output import validate_marker as single_marker
    container_marker(result); single_marker(result)
    from storyboard_dialogue_tag_compat import validate_marker as tag_marker
    tag_marker(result)
    from storyboard_source_action_ledger import validate_marker as action_marker
    from storyboard_source_continuity import validate_marker as continuity_marker
    action_marker(result); continuity_marker(result)
    from storyboard_source_speech import validate_marker as source_speech_marker
    from provider_output_normalization import validate_marker as output_marker
    source_speech_marker(result); output_marker(result)
    from storyboard_source_directions import enabled as direction_marker
    direction_marker(result)
    from rule_stage_scope import validate_marker as scope_marker
    scope_marker(result)
    if FIELD in result and (type(result[FIELD]) is not int or result[FIELD] != VERSION):
        raise ValueError('Unsupported storyboard data contract')
    if 'h3_concrete_policy' in result and result['h3_concrete_policy']!='H3_CONCRETE_DIRECTION_V1':
        raise ValueError('Unsupported frozen concrete direction policy')
    if 'storyboard_scene_reference_policy' in result and result['storyboard_scene_reference_policy']!='CONTINUOUS_SCENE_REFERENCES_V1':
        raise ValueError('Unsupported frozen scene reference rule')
    from format_usable_policy import KEY, POLICY, VIDEO_KEY, VIDEO_POLICY
    if KEY in result or VIDEO_KEY in result:
        if result.get(KEY) != POLICY or result.get(VIDEO_KEY) != VIDEO_POLICY:
            raise ValueError('Unsupported frozen storyboard format/integrated policy')
    if ACTION_PERFORMANCE_KEY in result and result[ACTION_PERFORMANCE_KEY] != ACTION_PERFORMANCE_POLICY:
        raise ValueError('Unsupported frozen action/performance generation policy')
    if SHOT_ALIGNMENT_KEY in result and result[SHOT_ALIGNMENT_KEY] != SHOT_ALIGNMENT_POLICY:
        raise ValueError('Unsupported frozen shot-to-prompt alignment policy')
    return result


def verify_frozen(job, inputs):
    """No payload flag can upgrade an old episode or replace its capacity."""
    expected = frozen_markers(inputs)
    for value in (job.get('payload', {}), job.get('versions', {})):
        actual = {key: value[key] for key in FROZEN_FIELDS if key in value}
        if sha(actual) != sha(expected):
            raise ValueError('Storyboard data/capacity contract differs from frozen episode inputs')
    enabled(job)
    return expected


def context_for(job, context):
    if not enabled(job):
        return context
    result = {**context, **frozen_markers(job['payload'])}
    from storyboard_source_type_projection import derive_for_new_job
    if 'production_script' in result:
        result['production_script'] = derive_for_new_job(result['production_script'],job)
    return result


def response_kind(value):
    """Classify without merging, normalizing, guessing a cursor, or granting PASS."""
    if not isinstance(value, dict):
        return 'INVALID'
    status = value.get('status')
    if isinstance(status, str):
        if status in CONTROLS:
            return 'CONTROL'
        return {'PATCHED': 'PATCH', 'REPLANNED': 'UNIT_REPLAN',
                'ENVELOPE_REPAIRED': 'ENVELOPE_REPAIR', 'PASS': 'AUDIT',
                'NEEDS_REPAIR': 'AUDIT'}.get(status, 'INVALID')
    # Strict wire roots keep every declared key. Admit exactly that nullable
    # normal envelope; other null-status replies retain the old rejection.
    if (set(value) == {'segment', 'next_cursor', 'done', 'status', 'reason'}
            and status is None and value['reason'] is None
            and isinstance(value['segment'], dict) and type(value['done']) is bool):
        return 'ENVELOPE'
    if 'status' in value:
        return 'INVALID'
    if isinstance(value.get('segment'), dict):
        return 'ENVELOPE' if any(k in value or k in value['segment'] for k in ('next_cursor', 'done')) else 'SEGMENT_RESPONSE'
    if any(key in value for key in _RESPONSE_FIELDS):
        return 'INVALID'
    return 'SEGMENT' if value else 'INVALID'


def require_response(value, expected):
    kind = response_kind(value)
    if kind == 'CONTROL':
        # A contradictory answer is a protocol defect, never an instruction to
        # throw away a retained candidate or to publish the embedded object.
        strict_null = (set(value) == {'segment', 'next_cursor', 'done', 'status', 'reason'}
                       and value.get('segment') is None)
        if any(key in value for key in ('candidate', 'patches')) or 'segment' in value and not strict_null:
            raise PatchProtocolError('A control answer cannot also contain candidate data')
        raise StoryboardControlResponse(value)
    if kind not in set(expected):
        raise PatchProtocolError('Expected ' + '/'.join(expected) + '; received ' + kind)
    if kind == 'AUDIT' and any(key in value for key in ('segment', 'candidate', 'patches')):
        raise PatchProtocolError('An audit answer cannot also replace candidate data')
    return value


def generation_envelope(response):
    from storyboard_cursor import normalize_envelope
    # Missing transport fields remain diagnosable by the existing envelope
    # repair. A repair result or auditor response can never enter that path.
    require_response(response, ('ENVELOPE', 'SEGMENT_RESPONSE'))
    return normalize_envelope(response)


def validate_context(job, context, end, *, binding=None):
    """Prove one source interval and one frozen version identity at each boundary."""
    new_keys = ('storyboard_first_response_policy', 'storyboard_source_direction_policy', 'storyboard_source_action_ledger_policy', 'storyboard_source_continuity_policy', 'storyboard_source_continuity_snapshot_sha256', 'storyboard_dialogue_tag_compat_policy', 'rule_stage_scope_policy', 'storyboard_source_speech_policy', 'storyboard_output_normalization_policy', 'storyboard_prompt_container_policy', 'storyboard_single_output_policy')
    from storyboard_actor_binding import KEY as actor_key, POLICY as actor_policy
    new_keys=('storyboard_reference_overflow_policy','storyboard_scene_continuity_policy','storyboard_scene_image_snapshot','storyboard_cast_image_plan_policy','storyboard_source_audio_policy','h3_speech_render_policy','storyboard_original_source_projection_policy',*new_keys)
    policy_sources = (job.get('payload', {}), job.get('versions', {}), context)
    if (any(k in value for value in policy_sources for k in new_keys)
            or any(value.get(actor_key) == actor_policy for value in policy_sources)):
        if not enabled(job):
            raise PatchProtocolError('New storyboard policies require their frozen job data contract')
        expected_markers = frozen_markers(job.get('payload', {}))
        for source in (job.get('versions', {}), context):
            if sha(frozen_markers(source)) != sha(expected_markers):
                raise PatchProtocolError('Storyboard stage lost or changed its frozen policies')
    if not enabled(job):
        return
    if type(context.get(FIELD)) is not int or context[FIELD] != VERSION:
        raise PatchProtocolError('Storyboard stage lost its frozen data contract')
    if context.get('episode_id') != job['target_id']:
        raise PatchProtocolError('Storyboard stage belongs to another episode')
    if 'source_interval' in context and sha(context['source_interval']) != sha(
            {'start': context['source_cursor'], 'end': end}):
        raise PatchProtocolError('Storyboard stage changed its exact source interval')
    if binding is not None:
        expected = {'job_id': job['job_id'], 'project_id': job['project_id'],
            'payload_sha256': sha(job['payload']), 'versions_sha256': sha(job['versions']),
            'source_sha256': sha(context['production_script']),
            'asset_registry_sha256': sha(context['global_asset_registry']),
            'source_start': context['source_cursor'], 'source_end': end,
            'previous_end_state_sha256': sha(context['previous_end_state'])}
        for key, value in expected.items():
            if sha(binding.get(key)) != sha(value):
                raise PatchProtocolError('Storyboard candidate binding changed: ' + key)


def segment_binding(job, context, end):
    validate_context(job, context, end)
    # Keep the original receipt shape. The new marker is already included in
    # payload/versions hashes; old native receipts retain their exact identity.
    return {'job_id': job['job_id'], 'project_id': job['project_id'],
        'versions_sha256': sha(job['versions']), 'payload_sha256': sha(job['payload']),
        'source_sha256': sha(context['production_script']),
        'asset_registry_sha256': sha(context['global_asset_registry']),
        'source_start': context['source_cursor'], 'source_end': end,
        'previous_end_state_sha256': sha(context['previous_end_state']),
        'origin_request_number': context.get('_response_request_number'),
        'envelope_repair_request_number': context.get('_envelope_repair_request_number'),
        'accepted_prefix_sha256': context.get('_auto_repair_prefix_sha256'),
        'normalizer_version': 'V2_STORYBOARD_NORMALIZER_1', 'policy_version': 1}


def output_instruction(stage):
    """Append only for new frozen jobs; ordinary evidence is not a second schema."""
    instructions = {
        'GENERATION': 'Return {segment,next_cursor,done}; the cursor belongs to the original source coordinates.',
        'SEGMENT_REPAIR': 'Return {segment}; keep the supplied source interval fixed and do not return a cursor.',
        'AUDIT': 'Return {status:PASS|NEEDS_REPAIR,issues:[...]}; audit the complete candidate, never return a candidate or patch.',
        'PATCH': 'Use the supplied PATCHED/patches protocol and exact binding fields; never return a full candidate instead.',
        'UNIT_REPLAN': 'Use the supplied REPLANNED/candidate protocol. A complete candidate or all explicitly authorized roots is accepted; every other field remains unchanged.',
        'ENVELOPE_REPAIR': 'Use ENVELOPE_REPAIRED/candidate with the complete envelope and exact request bindings; only authorized transport roots may change.',
    }
    if stage not in instructions:
        raise ValueError('Unknown storyboard output stage')
    return ('\nSTORYBOARD DATA CONTRACT v1: ' + instructions[stage]
        + ' REPLAN_REQUIRED, NEEDS_EVIDENCE, UNRESOLVED and SOURCE_METADATA_ONLY are control answers, '
          'never valid segments or semantic PASS; do not combine them with segment/candidate/patches. '
          'The caller alone compiles canonical_video_prompt from accepted shot fields. '
          'Keep source, frozen asset definitions, task identity and request receipts unchanged.\n')
