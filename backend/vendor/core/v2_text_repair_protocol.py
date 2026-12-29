"""Bounded field patches and replayable derivation evidence for text repair.

This module has no network, database, authorization or semantic decision code.
The adapter supplies verified native provider receipts and source excerpts, then
runs its existing execution/source validators and any required API review.
"""
from copy import deepcopy
import hashlib
import json
import re

PROTOCOL_VERSION = 1
ABSENT_SHA256 = hashlib.sha256(b'V2_TEXT_REPAIR_REQUIRED_FIELD_ABSENT_V1').hexdigest()
_SHA = re.compile(r'^[0-9a-f]{64}$')
_REQUIRED_BINDING = ('job_id', 'project_id', 'versions_sha256', 'source_sha256',
                     'asset_registry_sha256')
_FORBIDDEN_TOKENS = {'job_id', 'project_id', 'task_id', 'batch_id', 'versions',
                     'source_script', 'production_script', 'locked_catalog',
                     'request_ledger', 'provider_receipt', 'repair_id'}


class PatchProtocolError(ValueError):
    code = 'REPAIR_PATCH_INVALID'

    def __init__(self, message, *, path=None):
        super().__init__(message)
        self.path = path


class ReplanRequired(PatchProtocolError):
    code = 'REPLAN_REQUIRED'


class RepairDeferred(PatchProtocolError):
    def __init__(self, status, message, *, details=None):
        super().__init__(message)
        self.code = status
        self.details = deepcopy(details)


def canonical_json(value):
    """Strict JSON for type-sensitive hashes, never stringified Python objects."""
    def check(item):
        if item is None or type(item) in (str, bool, int, float):
            return
        if type(item) is list:
            for child in item:
                check(child)
            return
        if type(item) is dict and all(type(key) is str for key in item):
            for child in item.values():
                check(child)
            return
        raise PatchProtocolError('Only JSON values with string object keys are allowed')
    check(value)
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(',', ':'), allow_nan=False)
    except (ValueError, TypeError, UnicodeError) as exc:
        raise PatchProtocolError('Invalid finite JSON value') from exc


def canonical_hash(value):
    return hashlib.sha256(canonical_json(value).encode('utf-8')).hexdigest()


def _raw_hash(value):
    return (hashlib.sha256(value.encode('utf-8')).hexdigest()
            if type(value) is str else canonical_hash(value))


def _object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PatchProtocolError('Duplicate JSON key: ' + key)
        result[key] = value
    return result


def parse_response(value):
    """Accept exactly one complete object. Wrappers/fences are adapter policy."""
    if type(value) is str:
        try:
            value = json.loads(value, object_pairs_hook=_object_pairs,
                parse_constant=lambda _: (_ for _ in ()).throw(
                    PatchProtocolError('Non-finite JSON number')))
        except (ValueError, TypeError) as exc:
            if isinstance(exc, PatchProtocolError):
                raise
            raise PatchProtocolError('One complete JSON repair object required') from exc
    if type(value) is not dict:
        raise PatchProtocolError('One complete JSON repair object required')
    canonical_json(value)
    return deepcopy(value)


def pointer_tokens(path):
    if type(path) is not str or not path.startswith('/') or path == '/':
        raise PatchProtocolError('A non-root JSON Pointer field path is required', path=path)
    tokens = []
    for part in path[1:].split('/'):
        if not part or re.search(r'~(?![01])', part):
            raise PatchProtocolError('Malformed JSON Pointer', path=path)
        token = part.replace('~1', '/').replace('~0', '~')
        if token == '-' or token.startswith('_') or token in _FORBIDDEN_TOKENS:
            raise PatchProtocolError('Caller metadata or array append cannot be patched', path=path)
        tokens.append(token)
    return tuple(tokens)


def _overlaps(left, right):
    return left[:len(right)] == right or right[:len(left)] == left


def _lookup(candidate, path):
    tokens = pointer_tokens(path)
    parent = candidate
    for token in tokens[:-1]:
        if type(parent) is dict and token in parent:
            parent = parent[token]
        elif type(parent) is list and re.fullmatch(r'0|[1-9][0-9]*', token) and int(token) < len(parent):
            parent = parent[int(token)]
        else:
            raise ReplanRequired('Missing parent or changed array structure requires unit replanning', path=path)
    last = tokens[-1]
    if type(parent) is dict:
        return parent, last, last in parent, parent.get(last)
    if type(parent) is list and re.fullmatch(r'0|[1-9][0-9]*', last) and int(last) < len(parent):
        return parent, int(last), True, parent[int(last)]
    raise ReplanRequired('Missing target container or array row requires unit replanning', path=path)


def _validate_binding(binding):
    if type(binding) is not dict or any(not binding.get(key) for key in _REQUIRED_BINDING):
        raise PatchProtocolError('Frozen job, project, versions, source and catalog binding required')
    for key in _REQUIRED_BINDING[2:]:
        if type(binding[key]) is not str or not _SHA.fullmatch(binding[key]):
            raise PatchProtocolError('Invalid frozen binding hash: ' + key)
    if any(type(binding[key]) is not str for key in _REQUIRED_BINDING[:2]):
        raise PatchProtocolError('Typed job and project IDs required')
    canonical_json(binding)


def _paths(paths):
    if type(paths) not in (list, tuple):
        raise PatchProtocolError('Field paths must be a list')
    return [pointer_tokens(path) for path in paths]


def _reference_ids(source_refs):
    if type(source_refs) is not list or not source_refs:
        raise PatchProtocolError('Supplied source references required')
    ids = []
    for ref in source_refs:
        key = ref.get('id') if type(ref) is dict else ref
        if type(key) is not str or not key.strip() or key in ids:
            raise PatchProtocolError('Unique supplied source reference IDs required')
        if type(ref) is dict and (type(ref.get('excerpt')) is not str or not ref['excerpt'].strip()):
            raise PatchProtocolError('Structured source evidence requires an original excerpt')
        ids.append(key)
    return ids


def build_repair_request(candidate, *, repair_id, unit_id, binding, issues,
                         allowed_fields, source_refs, context=None,
                         immutable_paths=(), derived_paths=(), compiler_version=None):
    """Build an explicit leaf-field contract; every expected hash is local."""
    if type(candidate) is not dict or not candidate:
        raise ReplanRequired('A complete object baseline is required for field repair')
    canonical_json(candidate)
    _validate_binding(binding)
    if any(type(value) is not str or not value.strip() for value in (repair_id, unit_id)):
        raise PatchProtocolError('Repair and unit IDs required')
    if type(issues) is not list or not issues or any(type(issue) is not dict for issue in issues):
        raise PatchProtocolError('All concrete unit issues must be supplied')
    _reference_ids(source_refs)
    if type(allowed_fields) is not list or not allowed_fields:
        raise ReplanRequired('No authorized leaf fields; unit replanning is required')
    frozen = _paths(immutable_paths)
    derived = _paths(derived_paths)
    if derived and (type(compiler_version) is not str or not compiler_version.strip()):
        raise PatchProtocolError('Deterministic derived fields require a compiler version')
    fields = []
    seen = []
    for spec in allowed_fields:
        if type(spec) is not dict:
            raise PatchProtocolError('Authorized field specification must be an object')
        path = spec.get('field_path')
        tokens = pointer_tokens(path)
        if any(_overlaps(tokens, prior) for prior in seen):
            raise PatchProtocolError('Duplicate or overlapping authorized fields', path=path)
        if any(_overlaps(tokens, protected) for protected in frozen + derived):
            raise PatchProtocolError('Protected or compiled field cannot be authorized', path=path)
        parent, key, present, old = _lookup(candidate, path)
        operation = spec.get('operation', 'replace')
        if operation == 'add':
            if spec.get('required_missing') is not True or present or type(parent) is not dict:
                raise PatchProtocolError('Add is restricted to an absent required object key', path=path)
        elif operation == 'replace':
            if not present:
                raise PatchProtocolError('Missing required fields need explicit add authorization', path=path)
            if type(old) is dict or type(old) is list and any(type(item) in (dict, list) for item in old):
                raise ReplanRequired('Existing object/row-array replacement would change correct siblings', path=path)
            if type(old) is list and spec.get('allow_collection_replace', True) is not True:
                raise ReplanRequired('Collection replacement requires explicit field authorization', path=path)
        else:
            raise PatchProtocolError('Only strict replace and required missing add are supported', path=path)
        field = deepcopy(spec)
        if operation == 'replace' and type(old) is list:
            field['allow_collection_replace'] = True
        field.update(operation=operation, expected_old_value_sha256=canonical_hash(old) if present else ABSENT_SHA256,
                     present=present)
        if present:
            field['current_value'] = deepcopy(old)
        fields.append(field)
        seen.append(tokens)
    request = {'protocol_version': PROTOCOL_VERSION, 'repair_id': repair_id,
        'unit_id': unit_id, 'base_sha256': canonical_hash(candidate),
        'binding': deepcopy(binding), 'binding_sha256': canonical_hash(binding),
        'issues': deepcopy(issues), 'allowed_fields': fields,
        'source_refs': deepcopy(source_refs), 'context': deepcopy(context),
        'immutable_paths': list(immutable_paths), 'derived_paths': list(derived_paths),
        'compiler_version': compiler_version}
    canonical_json(request)
    return request


def _validate_request(candidate, request):
    if type(request) is not dict or request.get('protocol_version') != PROTOCOL_VERSION:
        raise PatchProtocolError('Unsupported patch contract')
    if request.get('base_sha256') != canonical_hash(candidate):
        raise PatchProtocolError('Candidate baseline changed')
    expected = build_repair_request(candidate, repair_id=request['repair_id'], unit_id=request['unit_id'],
        binding=request['binding'], issues=request['issues'], allowed_fields=request['allowed_fields'],
        source_refs=request['source_refs'], context=request.get('context'),
        immutable_paths=request['immutable_paths'], derived_paths=request['derived_paths'],
        compiler_version=request.get('compiler_version'))
    if canonical_hash(expected) != canonical_hash(request):
        raise PatchProtocolError('Local field hashes or frozen patch contract changed')


def _validate_provider(request, raw_response, provider_receipt):
    if (type(provider_receipt) is not dict or provider_receipt.get('result') != 'COMPLETE'
            or type(provider_receipt.get('request_number')) is not int
            or provider_receipt['request_number'] < 1
            or provider_receipt.get('job_id') != request['binding']['job_id']
            or provider_receipt.get('unit_id') != request['unit_id']
            or provider_receipt.get('request_payload_sha256') != canonical_hash(request)):
        raise PatchProtocolError('Exact completed native provider request receipt required')
    witnessed = provider_receipt.get('raw_response_sha256')
    if witnessed is not None and witnessed != _raw_hash(raw_response):
        raise PatchProtocolError('Provider response differs from its native receipt')
    canonical_json(provider_receipt)


def _value_constraints(value, spec):
    canonical_json(value)
    kind = spec.get('required_type')
    tests = {'string': lambda v: type(v) is str, 'object': lambda v: type(v) is dict,
             'array': lambda v: type(v) is list, 'boolean': lambda v: type(v) is bool,
             'number': lambda v: type(v) in (int, float), 'integer': lambda v: type(v) is int}
    if kind is not None and (kind not in tests or not tests[kind](value)):
        raise PatchProtocolError('Patched field type violates its contract', path=spec['field_path'])
    if spec.get('non_empty') is True and (value is None or value == '' or value == [] or value == {}):
        raise PatchProtocolError('Required field cannot be empty', path=spec['field_path'])
    if 'enum_values' in spec and canonical_hash(value) not in [canonical_hash(item) for item in spec['enum_values']]:
        raise PatchProtocolError('Patched value is outside the supplied legal set', path=spec['field_path'])


def _diff(before, after, path=''):
    if canonical_hash(before) == canonical_hash(after):
        return []
    if type(before) is dict and type(after) is dict:
        diffs = []
        for key in sorted(set(before) | set(after)):
            field = path + '/' + key.replace('~', '~0').replace('/', '~1')
            if key not in before:
                diffs.append({'field_path': field, 'operation': 'add', 'old_sha256': ABSENT_SHA256,
                              'new_sha256': canonical_hash(after[key])})
            elif key not in after:
                diffs.append({'field_path': field, 'operation': 'remove', 'old_sha256': canonical_hash(before[key]),
                              'new_sha256': ABSENT_SHA256})
            else:
                diffs.extend(_diff(before[key], after[key], field))
        return diffs
    if type(before) is list and type(after) is list and len(before) == len(after):
        diffs = []
        for index, (old, new) in enumerate(zip(before, after)):
            diffs.extend(_diff(old, new, path + '/' + str(index)))
        return diffs
    return [{'field_path': path, 'operation': 'replace',
             'old_sha256': canonical_hash(before), 'new_sha256': canonical_hash(after)}]


def apply_repair_response(candidate, request, response, *, provider_receipt,
                          validator=None, compiler=None):
    """Atomic in-memory patch application; returned candidates still need review.

    COMPLETE is a trusted adapter's witness of the native receipt, never a
    model-supplied claim. All database/CAS/lease checks remain in that adapter.
    """
    _validate_request(candidate, request)
    _validate_provider(request, response, provider_receipt)
    value = parse_response(response)
    keys = {'protocol_version', 'repair_id', 'unit_id', 'base_sha256', 'binding_sha256',
            'binding', 'status', 'patches', 'source_refs', 'reason', 'evidence_requests'}
    if set(value) - keys:
        raise PatchProtocolError('Unexpected repair response fields')
    # Some compatible models echo the complete frozen binding alongside its
    # hash. Ignore that echo after verifying it is byte-for-byte equivalent as
    # canonical JSON; it never becomes candidate data or overrides the caller.
    if ('binding' in value
            and canonical_hash(value['binding']) != request['binding_sha256']):
        raise PatchProtocolError('Repair response binding mismatch: binding')
    for name in ('repair_id', 'unit_id', 'base_sha256', 'binding_sha256'):
        if value.get(name) != request[name]:
            raise PatchProtocolError('Repair response binding mismatch: ' + name)
    if 'protocol_version' in value:
        response_version = value['protocol_version']
        # V2 workbench prompts are occasionally echoed as protocol_version=2
        # even though the frozen field-patch envelope is still protocol 1.
        # Treat 2 only as that response label for a v1 request; all patch,
        # binding, source-reference, and provider-receipt checks still apply.
        allowed_versions = {request['protocol_version']}
        if request['protocol_version'] == PROTOCOL_VERSION:
            allowed_versions.add(PROTOCOL_VERSION + 1)
        if type(response_version) is not int or response_version not in allowed_versions:
            raise PatchProtocolError('Repair response protocol version mismatch')
    status = value.get('status')
    reason = value.get('reason')
    if reason is not None and type(reason) is not str:
        raise PatchProtocolError('Repair reason must be a string when supplied')
    if status != 'PATCHED' and (type(reason) is not str or not reason.strip()):
        raise PatchProtocolError('A concrete repair reason is required')
    if value.get('status') == 'REPLAN_REQUIRED':
        if value.get('patches') not in (None, []):
            raise PatchProtocolError('A replan response cannot apply field patches')
        raise ReplanRequired(value['reason'])
    if value.get('status') in ('NEEDS_EVIDENCE', 'UNRESOLVED'):
        if value.get('patches') not in (None, []):
            raise PatchProtocolError('A deferred response cannot apply field patches')
        raise RepairDeferred(value['status'], value['reason'], details=value.get('evidence_requests'))
    if value.get('status') != 'PATCHED':
        raise PatchProtocolError('PATCHED status is required; this protocol never accepts semantic PASS')
    patches = value.get('patches')
    if type(patches) is not list or not patches:
        raise PatchProtocolError('A nonempty patches array is required')
    # Normalize the field names used by compatible model outputs. The patch
    # values still go through the same exact path/hash/type/identity checks.
    normalized_patches = []
    for patch in patches:
        if (type(patch) is dict and set(patch) ==
                {'operation', 'field_path', 'expected_old_value_sha256', 'value'}):
            patch = {'op': patch['operation'], 'field_path': patch['field_path'],
                     'expected_old_value_sha256': patch['expected_old_value_sha256'],
                     'new_value': patch['value']}
        normalized_patches.append(patch)
    patches = normalized_patches
    value['patches'] = patches
    refs = value.get('source_refs')
    if refs is None:
        # Some models omit the envelope-level source_refs while returning only
        # evidence-field patches. Derive the references from those exact
        # patched values; non-evidence patches still require explicit refs.
        inferred = []
        can_infer = True
        for patch in patches:
            if type(patch) is not dict or not str(patch.get('field_path') or '').endswith('/evidence'):
                can_infer = False
                break
            new_value = patch.get('new_value')
            if (type(new_value) is not list or not new_value
                    or any(type(ref) is not str or not ref.strip() for ref in new_value)):
                can_infer = False
                break
            inferred.extend(new_value)
        if can_infer and inferred:
            refs = sorted(set(inferred))
            value['source_refs'] = refs
    if (type(refs) is not list or not refs or any(type(ref) is not str for ref in refs)
            or len(refs) != len(set(refs)) or set(refs) - set(_reference_ids(request['source_refs']))):
        raise PatchProtocolError('Patch evidence must cite unique supplied source references')
    specs = {spec['field_path']: spec for spec in request['allowed_fields']}
    seen = set()
    changes = []
    for patch in patches:
        if (type(patch) is not dict or set(patch) != {'op', 'field_path', 'expected_old_value_sha256', 'new_value'}):
            raise PatchProtocolError('Patch requires exactly op, field_path, expected_old_value_sha256 and new_value')
        path = patch['field_path']
        if type(path) is not str or path not in specs or path in seen:
            raise PatchProtocolError('Duplicate or unauthorized patch field', path=path)
        spec = specs[path]
        if patch['op'] != spec['operation'] or patch['expected_old_value_sha256'] != spec['expected_old_value_sha256']:
            raise PatchProtocolError('Patch operation or locally supplied old-value hash mismatch', path=path)
        _value_constraints(patch['new_value'], spec)
        if spec['present'] and canonical_hash(patch['new_value']) == spec['expected_old_value_sha256']:
            raise PatchProtocolError('Unchanged field does not establish repair progress', path=path)
        if spec['operation'] == 'replace' and type(patch['new_value']) in (dict, list):
            if type(patch['new_value']) is dict or spec.get('allow_collection_replace') is not True:
                raise ReplanRequired('Structured replacement requires unit replanning', path=path)
            if any(type(item) in (dict, list) for item in patch['new_value']):
                raise ReplanRequired('Object-array replacement requires unit replanning', path=path)
        seen.add(path)
        changes.append(patch)
    required_groups = {spec.get('dependency_group') for spec in specs.values()
                       if spec.get('dependency_group') and spec['field_path'] in seen}
    for group in required_groups:
        members = {spec['field_path'] for spec in specs.values()
                   if spec.get('dependency_group') == group and spec.get('group_required') is True}
        if not members.issubset(seen):
            raise PatchProtocolError('Required related fields must be patched together: ' + str(group))
    merged = deepcopy(candidate)
    for patch in changes:
        parent, key, _, _ = _lookup(merged, patch['field_path'])
        parent[key] = deepcopy(patch['new_value'])
    compiled = deepcopy(merged)
    if request['derived_paths']:
        if compiler is None:
            raise PatchProtocolError('Versioned deterministic compiler required')
        compiled = compiler(deepcopy(merged))
        if type(compiled) is not dict:
            raise PatchProtocolError('Compiler must return a complete object')
        derived_tokens = _paths(request['derived_paths'])
        for diff in _diff(merged, compiled):
            tokens = pointer_tokens(diff['field_path'])
            if not any(tokens[:len(allowed)] == allowed for allowed in derived_tokens):
                raise PatchProtocolError('Compiler changed a non-derived field', path=diff['field_path'])
    elif compiler is not None:
        raise PatchProtocolError('Compiler provided without authorized derived fields')
    errors = None if validator is None else validator(deepcopy(compiled))
    if errors is not None and type(errors) is not list:
        raise PatchProtocolError('Execution validator must return an issue list')
    canonical_json(errors)
    receipt = {'protocol_version': PROTOCOL_VERSION, 'kind': 'DERIVED_PATCH',
        'repair_id': request['repair_id'], 'unit_id': request['unit_id'],
        'binding_sha256': request['binding_sha256'], 'base_sha256': request['base_sha256'],
        'request_sha256': canonical_hash(request), 'raw_response_sha256': _raw_hash(response),
        'provider_receipt': deepcopy(provider_receipt), 'provider_receipt_sha256': canonical_hash(provider_receipt),
        'patched_candidate_sha256': canonical_hash(merged), 'candidate_sha256': canonical_hash(compiled),
        'authorized_paths': sorted(seen), 'derived_paths': deepcopy(request['derived_paths']),
        'compiler_version': request['compiler_version'], 'diff': _diff(candidate, compiled),
        'execution_check': 'NOT_RUN' if errors is None else ('VALID' if not errors else 'INVALID'),
        'validator_errors': deepcopy(errors), 'semantic_verdict': 'NOT_GRANTED'}
    receipt['receipt_id'] = 'TPR_' + canonical_hash(receipt)[:32]
    receipt['sha256'] = canonical_hash(receipt)
    return {'candidate': compiled, 'receipt': receipt, 'validator_errors': errors}


def verify_derived_receipt(candidate, request, response, receipt, *,
                           provider_receipt=None, validator=None, compiler=None):
    """Reproduce the exact candidate and receipt from retained original inputs."""
    if type(receipt) is not dict:
        raise PatchProtocolError('An exact derivation receipt is required')
    content = {key: value for key, value in receipt.items() if key != 'sha256'}
    if canonical_hash(content) != receipt.get('sha256'):
        raise PatchProtocolError('Derivation receipt checksum mismatch')
    replay = apply_repair_response(candidate, request, response,
        provider_receipt=provider_receipt if provider_receipt is not None else receipt.get('provider_receipt'),
        validator=validator, compiler=compiler)
    if canonical_hash(replay['receipt']) != canonical_hash(receipt):
        raise PatchProtocolError('Derivation replay differs from the retained receipt')
    return replay
