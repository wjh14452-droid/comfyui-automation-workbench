"""Explicit wire schemas for the three current reference-policy callbacks.

This is a request format, never a content/source verdict. Native raw replies,
refusal/truncation handling, ownership, budgets and validators retain authority.
No prompt matching, provider probing, fallback, or additional model call.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import json

_SCOPE = ContextVar('storyboard_response_schema', default=None)
STAGES = frozenset(('GENERATION', 'SEGMENT_REPAIR', 'REFERENCE_AUDIT'))


def _object(properties):
    return {'type': 'object', 'properties': properties,
            'required': list(properties), 'additionalProperties': False}


def _array(items):
    return {'type': 'array', 'items': items}


def _ref(name):
    return {'$ref': '#/$defs/' + name}


def _variants(required, optional):
    """Omission branches, without introducing null into existing consumers."""
    choices = [required]
    for name, shape in optional.items():
        choices += [{**props, name: shape} for props in choices]
    result = [_object(props) for props in choices]
    return result[0] if len(result) == 1 else {'anyOf': result}


def _same_shape(value):
    """Preserve caller fields already present in a repair's actual candidate.

    Unknown metadata retains its existing JSON type/keys. This cannot authorize
    changing it: the original reference/repair and source guards still decide.
    """
    if isinstance(value, dict):
        return _object({key: _same_shape(item) for key, item in value.items()})
    if isinstance(value, list):
        shapes = []
        for item in value:
            shape = _same_shape(item)
            if shape not in shapes:
                shapes.append(shape)
        if not shapes:
            return {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 0}
        return _array(shapes[0] if len(shapes) == 1 else {'anyOf': shapes})
    if value is None:
        return {'type': 'null'}
    return {'type': 'boolean' if isinstance(value, bool) else 'integer' if isinstance(value, int)
            else 'number' if isinstance(value, float) else 'string', 'enum': [value]}


def _retain_fields(shape, samples, definitions, sibling_keys=None):
    """Add only existing non-schema keys; no private caller key is requested anew."""
    if '$ref' in shape:
        _retain_fields(definitions[shape['$ref'].rsplit('/', 1)[1]], samples, definitions, sibling_keys)
        return
    if 'anyOf' in shape:
        sibling_keys = set().union(*(set(branch.get('properties', {})) for branch in shape['anyOf']))
        for branch in shape['anyOf']:
            _retain_fields(branch, samples, definitions, sibling_keys)
        return
    dictionaries = [sample for sample in samples if isinstance(sample, dict)]
    if shape.get('type') == 'object' and dictionaries:
        properties = shape['properties']
        keys = dict.fromkeys(key for sample in dictionaries for key in sample)
        for key in keys:
            values = [sample[key] for sample in dictionaries if key in sample]
            if key not in properties:
                if sibling_keys and key in sibling_keys:
                    continue  # An existing omission branch must remain omittable.
                if key == 'canonical_video_prompt':
                    properties[key] = {'type': 'string'}
                    shape['required'].append(key)
                    continue
                alternatives = []
                for value in values:
                    inferred = _same_shape(value)
                    if inferred not in alternatives:
                        alternatives.append(inferred)
                inferred = alternatives[0] if len(alternatives) == 1 else {'anyOf': alternatives}
                if len(json.dumps(inferred, ensure_ascii=True, separators=(',', ':'))) > 96:
                    # The same immutable caller proof occurs in several native
                    # omission branches. Define it once instead of repeating
                    # its source/pin/roster bytes in the outbound schema.
                    name = next((name for name, existing in definitions.items()
                                 if name.startswith('retained_') and existing == inferred), None)
                    if name is None:
                        name = 'retained_' + str(sum(name.startswith('retained_') for name in definitions))
                        definitions[name] = inferred
                    properties[key] = _ref(name)
                else:
                    properties[key] = inferred
                shape['required'].append(key)
            else:
                _retain_fields(properties[key], values, definitions)
    elif shape.get('type') == 'array':
        items = [item for sample in samples if isinstance(sample, list) for item in sample]
        if items:
            _retain_fields(shape['items'], items, definitions)


def _registered_ids(context):
    """Existence only; native ownership/renderability/exception checks remain."""
    return sorted({asset['asset_id'] for asset in context.get('global_asset_registry', [])
                   if isinstance(asset, dict) and isinstance(asset.get('asset_id'), str)
                   and asset['asset_id']})


def _definitions(context):
    text, number = {'type': 'string'}, {'type': 'number'}
    known = _registered_ids(context)
    asset_id = _ref('registered_asset_id')
    nullable_id = {'anyOf': [asset_id, {'type': 'null'}]}
    strings = _array(text)
    person = {'name': text, 'character_id': nullable_id, 'look_id': nullable_id}
    text_person = {**person, 'image_reference_mode': {'type': 'string', 'enum': ['text_only']},
                   'text_description': text}
    definitions = {
        'registered_asset_id': {'type': 'string', **({'enum': known} if known else {})},
        'cursor': {'anyOf': [{'type': 'integer'}, _object({'paragraph': {'type': 'integer'},
                    'offset': {'type': 'integer'}}), _object({'paragraph': {'type': 'integer'},
                    'paragraph_id': text, 'offset': {'type': 'integer'}, 'consumed_prefix': text})]},
        'person': {'anyOf': [_object(person), _object(text_person),
                    _object({**person, 'registration_status': text, 'identity_reason': text,
                             'source_paragraph_ids': strings})]},
        'dialogue': _variants({'speaker': text, 'speaker_asset_id': nullable_id,
                    'voice_mode': {'type': 'string', 'enum': ['spoken', 'off_screen', 'voice_over', 'internal']},
                    'text': text, 'start': number, 'end': number},
                    {'source_paragraph_id': text}),
        'wardrobe': _object({'look_id': asset_id, 'state': text, 'reason': text}),
        'overflow': _object({'candidate_asset_ids': _array(asset_id),
                    'text_only_people': _array(_object({**person, 'text_description': text, 'reason': text}))}),
        'action': _object({'paragraph_id': text, 'source_start': {'type': 'integer'},
                    'source_end': {'type': 'integer'}, 'shot_index': {'type': 'integer'},
                    'start': number, 'end': number, 'entry_kind': {'type': 'string'},
                    'action_direction': text}),
        'prompt_fields': _object({key: text for key in ('subject_definitions', 'summary',
                    'retention_analysis', 'overall_soundscape', 'non_diegetic_music')}),
    }
    shot = {'start': number, 'end': number,
            'shot_scale': {'type': 'string', 'enum': ['medium', 'medium_close', 'close', 'close_up']},
            'description': text, 'video_direction': text, 'scene_instance_key': text,
            'scene_base_description': text, 'visible_asset_ids': _array(asset_id),
            'visible_characters': _array(_ref('person')), 'dialogue': _array(_ref('dialogue'))}
    # Both scene-image alternatives retain the caller's native omission
    # semantics; optional IDs are evidence only and are caller-replayed.
    definitions['shot'] = _variants(shot, {'end_state_hold_start': number,
                'source_paragraph_ids': strings, 'scene_image_required': {'type': 'boolean'}})
    state = {key: text for key in ('scene_context', 'scene_context_key', 'scene_instance_key',
             'scene_base_description', 'character_position', 'pose', 'gaze', 'prop_state',
             'lighting', 'door_state', 'movement_direction', 'spatial_state', 'video_description')}
    state.update(continues_next_episode={'type': 'boolean'}, wardrobe_bindings=_array(_ref('wardrobe')))
    # h3_director metadata is derived from the single video_prompt_fields.
    # Existing repair candidates retain it via _retain_fields below.
    definitions['end_state'] = _variants(state, {'reference_overflow_plan': _ref('overflow')})
    segment = {'schema_version': {'type': 'integer', 'enum': [2]},
               'duration': {'type': 'number', 'exclusiveMinimum': 0, 'maximum': 10},
               'shots': {**_array(_ref('shot')), 'minItems': 1},
               'asset_bindings': {**_array(asset_id), 'minItems': 1, 'maxItems': 6}, 'end_state': _ref('end_state'),
               'video_prompt_fields': _ref('prompt_fields')}
    definitions['segment'] = _variants(segment, {'source_actions': _array(_ref('action'))})
    # The source-action alternative is native: camera/staging plus the action
    # ledger owns the prose, rather than duplicating actions in video_direction.
    action_shot = {key: value for key, value in shot.items() if key != 'video_direction'}
    action_shot.update(camera_direction=text, staging=text)
    definitions['action_shot'] = _variants(action_shot, {'end_state_hold_start': number,
                'source_paragraph_ids': strings, 'scene_image_required': {'type': 'boolean'}})
    definitions['segment']['anyOf'].append(_object({**segment,
                'shots': {**_array(_ref('action_shot')), 'minItems': 1}, 'source_actions': _array(_ref('action'))}))
    return definitions


def current_format():
    return deepcopy(_SCOPE.get())


def wire_fields():
    value = current_format()
    return {'response_format': value} if value is not None else {}


def fingerprint_fields():
    return wire_fields()


def admission_system(system):
    fields = wire_fields()
    if not fields:
        return system
    # Capacity accounting only; this string is never substituted into messages.
    return system + '\n' + json.dumps(fields, ensure_ascii=True, separators=(',', ':'))


def annotate_explicit_rejection(failure, body, *, body_complete=True):
    """Only a definite parameter rejection; never reinterpret UNKNOWN sends."""
    if (current_format() is None or not body_complete
            or getattr(failure, 'status', None) not in (400, 422)):
        return
    # Inspect only bounded diagnostic fields, never a response's arbitrary data.
    remaining, parts = 8192, []
    def add(value):
        nonlocal remaining
        if isinstance(value, str) and remaining:
            parts.append(value[:remaining]); remaining -= len(parts[-1])
    if isinstance(body, dict):
        error = body.get('error')
        if isinstance(error, dict):
            add(error.get('param')); add(error.get('message')); add(error.get('code'))
        else:
            add(error)
        add(body.get('message'))
    elif isinstance(body, bytes):
        add(body[:8192].decode('utf-8', errors='replace'))
    else:
        add(body)
    message = '\n'.join(parts).lower()
    # A rejected schema definition/keyword is not evidence that the endpoint
    # lacks structured output support. Preserve the original error category.
    if any(term in message for term in ('invalid schema', 'invalid json schema',
            'schema validation', 'unsupported keyword', 'unsupported schema keyword')):
        return
    parameter = ''
    named = any(term in parameter or term in message for term in ('response_format', 'json_schema'))
    explicit = any(term in message for term in ('not supported', 'unsupported',
                   'unrecognized request argument', 'unknown parameter', 'does not support', "doesn't support"))
    if named and explicit:
        failure.schema_error_code = 'STORYBOARD_JSON_SCHEMA_UNSUPPORTED'
        failure.retryable, failure.needs_user_action = False, True
        failure.error_category = 'PERMANENT'
        failure.args = ('当前接口明确拒绝严格 JSON Schema；请配置支持 response_format/json_schema 的接口。' + str(failure),)
