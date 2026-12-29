"""Frozen opt-in lossless six-field presentation; native raw remains unchanged.

No semantic repair, request, content verdict or provenance override.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
import re

KEY = 'storyboard_prompt_container_policy'
POLICY = 'LOSSLESS_SIX_FIELD_CONTAINER_V1'
FIELDS = ('subject_definitions', 'summary', 'retention_analysis',
          'detailed_description', 'overall_soundscape', 'non_diegetic_music')


class ProjectionError(ValueError):
    pass


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def strict_loads(value):
    """Must also be used at raw response decode, before duplicate keys are lost."""
    def pairs(items):
        out = {}
        for key, item in items:
            if key in out:
                raise ProjectionError('DUPLICATE_JSON_KEY')
            out[key] = item
        return out
    def nonfinite(_):
        raise ProjectionError('NONFINITE_JSON')
    try:
        return json.loads(value, object_pairs_hook=pairs, parse_constant=nonfinite)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ProjectionError('NOT_JSON_OBJECT') from exc


def _name(value):
    return re.sub(r'[ _-]+', '_', value.strip().casefold())


# Reserved six-field headers must occupy a logical line start. A logical line
# break is either a real LF or a literal backslash+n. We never globally replace
# literal escapes inside values. Inline title-like prose is rejected below.
_TOKEN = re.compile(
    r'(?P<boundary>\A|\r?\n|\\n)[ \t]*'
    r'(?:\[(?P<bracket>[A-Za-z][A-Za-z _-]{0,55})\][ \t]*:?[ \t]*'
    r'|(?P<label>[A-Za-z][A-Za-z _-]{0,55}):[ \t]*)')
_INLINE_RESERVED = re.compile(
    r'(?:subject[ _]definitions|summary|retention[ _]analysis|'
    r'detailed[ _]description|overall[ _]soundscape|'
    r'non[ _-]diegetic[ _]music)[ \t]*:', re.I)


def _field_values(value):
    if not isinstance(value, dict) or set(value) != set(FIELDS):
        raise ProjectionError('EXACT_SIX_FIELDS_REQUIRED')
    if any(type(value[key]) is not str or not value[key].strip() for key in FIELDS):
        raise ProjectionError('NONEMPTY_TEXT_VALUES_REQUIRED')
    # A strict prototype does not silently trim JSON value bytes. If a caller
    # needs that operation it must introduce and test a separate policy.
    if any(value[key] != value[key].strip() for key in FIELDS):
        raise ProjectionError('VALUE_BOUNDARY_WHITESPACE_NOT_LOSSLESS')
    for item in value.values():
        if any(_name(m.group('label') or m.group('bracket')) in FIELDS
               for m in _TOKEN.finditer(item)):
            raise ProjectionError('RESERVED_HEADER_INSIDE_VALUE')
    return {key: value[key] for key in FIELDS}


def _split_titled_text(value):
    tokens = list(_TOKEN.finditer(value))
    if not tokens:
        raise ProjectionError('UNRECOGNIZED_CONTAINER')
    if value[:tokens[0].start()].strip():
        raise ProjectionError('PREFIX_OUTSIDE_CONTAINER')
    names = tuple(_name(m.group('bracket') or m.group('label')) for m in tokens)
    if names != FIELDS:
        raise ProjectionError('MISSING_DUPLICATE_EXTRA_OR_OUT_OF_ORDER_HEADER')
    if len({bool(m.group('bracket')) for m in tokens}) != 1:
        raise ProjectionError('MIXED_CONTAINER_GRAMMAR')
    values = {}
    for i, match in enumerate(tokens):
        stop = tokens[i + 1].start() if i + 1 < len(tokens) else len(value)
        content = value[match.end():stop]
        # Strip only grammar whitespace immediately beside a title boundary.
        # No replacements, interpolation, reordering or inferred content.
        content = content.strip()
        if _INLINE_RESERVED.search(content):
            raise ProjectionError('AMBIGUOUS_INLINE_RESERVED_HEADER')
        values[FIELDS[i]] = content
    return _field_values(values)


def project_value(value):
    """Return canonical text and a metadata-only deterministic certificate.

    A normal dict cannot prove that upstream JSON contained no duplicate keys;
    native integration must strictly decode the retained raw response first.
    """
    original_hash = digest(value)
    if isinstance(value, dict):
        values = _field_values(value)
        grammar = 'JSON_OBJECT'
    elif isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(('{', '"')) or (stripped.startswith('[') and not _TOKEN.match(stripped)):
            decoded = strict_loads(stripped)
            if not isinstance(decoded, dict):
                raise ProjectionError('JSON_ROOT_MUST_BE_SIX_FIELD_OBJECT')
            values = _field_values(decoded)
            grammar = 'JSON_OBJECT_TEXT'
        else:
            values = _split_titled_text(value)
            grammar = 'EXPLICIT_TITLES'
    else:
        raise ProjectionError('UNSUPPORTED_CONTAINER_TYPE')
    canonical = '\n\n'.join(key + ':\n' + values[key] for key in FIELDS)
    recovered = _split_titled_text(canonical)
    if recovered != values:
        raise ProjectionError('ROUNDTRIP_VALUE_MISMATCH')
    evidence = {'policy': POLICY, 'source_container_sha256': original_hash,
                'format': grammar, 'field_value_sha256': digest(values),
                'field_sha256': {key: digest(values[key]) for key in FIELDS},
                'canonical_sha256': digest(canonical)}
    return canonical, evidence



def validate_marker(context):
    if KEY not in context:
        return False
    if context[KEY] != POLICY:
        raise ProjectionError('CONTAINER_POLICY_DIFFERS_FROM_FROZEN_TASK')
    return True


def enabled(job, context=None):
    entries = [job.get('payload', {}), job.get('versions', {})]
    if context is not None:
        entries.append(context)
    present = [KEY in item for item in entries]
    if not any(present):
        return False
    if not all(present) or any(not validate_marker(item) for item in entries):
        raise ProjectionError('CONTAINER_POLICY_DIFFERS_FROM_FROZEN_TASK')
    return True


def project(candidate, context):
    """Pure presentation conversion. Only origin raw replay grants provenance."""
    result = deepcopy(candidate)
    if not validate_marker(context):
        return result
    if not isinstance(result, dict):
        raise ProjectionError('COMPLETE_SEGMENT_REQUIRED')
    value = result.get('canonical_video_prompt')
    # Preserve an already valid native envelope byte for byte. Its strict parser
    # rejects duplicate/extra reserved field headers; ordinary prose is not JSON.
    if isinstance(value, str):
        from v2_h3_prompt_envelope import parse_envelope
        try:
            if parse_envelope(value) is not None:
                return result
        except ValueError:
            pass
    result['canonical_video_prompt'], _evidence = project_value(value)
    return result


