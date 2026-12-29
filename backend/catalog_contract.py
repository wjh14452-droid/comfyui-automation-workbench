"""Production catalog encoding shared by initial generation and targeted repairs."""
import json

from .response_json import _consistent_pairs
from .snapshot_copy import copy_data

TYPES = ('CHARACTER', 'LOOK', 'LOCATION', 'PROP', 'GROUP', 'VOICE')
STR = {'type': 'string'}
BOOL = {'type': 'boolean'}
INT = {'type': 'integer'}
STRINGS = {'type': 'array', 'items': STR}
_FROZEN_STATUS_ALIASES = frozenset({'confirmed', 'confirmed_source_supported', 'complete', 'defined', 'new', '新增'})


def normalize_frozen_status(assets, only=None):
    """Interpret legacy catalogue labels after the catalogue is accepted."""
    return [
        {**row, 'definition_status': 'LOCKED'}
        if isinstance(row.get('definition_status'), str)
        and (only is None or row.get('asset_id') in only)
        and row['definition_status'].strip().casefold() in _FROZEN_STATUS_ALIASES
        and row.get('definition')
        else row
        for row in assets
    ]


def require_frozen_status(schema):
    """Only the current wire emits LOCKED; historical receipts stay decodable."""
    if isinstance(schema, dict):
        props = schema.get('properties') or {}
        if {'asset_id', 'definition_status', 'definition'} <= props.keys():
            props['definition_status'] = {'type': 'string', 'enum': ['LOCKED']}
        for child in schema.values():
            require_frozen_status(child)
    elif isinstance(schema, list):
        for child in schema:
            require_frozen_status(child)

FROZEN_STATUS_POLICY = 'R52_CURRENT_LOCKED_DEFINITION_V1'

def validate_frozen_status(request, rows):
    if request.get('catalog_frozen_status_policy') != FROZEN_STATUS_POLICY or not isinstance(rows, list):
        return
    for row in rows:
        if isinstance(row, dict) and row.get('definition_status') != 'LOCKED':
            raise ValueError('本次新增资产须填写 definition_status=LOCKED：'+str(row.get('asset_id') or '?'))


def nullable(schema):
    return {'anyOf': [copy_data(schema), {'type': 'null'}]}

def object_schema(fields):
    props = {k: nullable(v) for k, v in fields.items()}
    props['_present_fields'] = STRINGS
    props['_extra_fields'] = {'type': 'array', 'items': {'type': 'object',
        'properties': {'key': STR, 'value_json': STR}, 'required': ['key', 'value_json'], 'additionalProperties': False}}
    return {'type': 'object', 'properties': props, 'required': list(props), 'additionalProperties': False}

USAGE = object_schema({'episode_ids': STRINGS, 'evidence_paragraph_ids': STRINGS, 'phases': STRINGS,
    'start_event': STR, 'end_event': STR, 'special_trigger': STR})
MEMBER = object_schema({'member_key': STR, 'source_labels': STRINGS, 'source_constraints': STR,
    'character_ref': STR, 'appearance': STR, 'appearance_origin': STR})
GROUP = object_schema({'group_key': STR, 'name': STR, 'member_count': INT, 'members': {'type': 'array', 'items': MEMBER},
    'policy': STR, 'only_group_reference': BOOL, 'source_constraints': STR})
STATE = object_schema({'name': STR, 'description': STR, 'evidence': STRINGS, 'requires_additional_reference': BOOL})

COMMON_DEF = {'description': STR, 'description_origin': STR, 'source_name': STR, 'source_notes': STRINGS,
    'usage_rules': USAGE, 'group_visual_policy': GROUP, 'group_vehicle_asset_policy': STR,
    'crowd_reference': BOOL, 'entity_kind': STR}
TYPE_FIELDS = {
    'CHARACTER': {'face_description': STR, 'lead_role': STR, 'role_tier': STR, 'stable_visual_attributes': STRINGS,
        'wardrobe_look_count': INT},
    'LOOK': {'character_name': STR, 'color': STR, 'condition': STR, 'identity_reference_mode': STR,
        'look_slot': STR, 'own_face_description': STR, 'phase_usage': STRINGS, 'stable_visual_attributes': STRINGS,
        'visual_age': STR, 'visual_stage': STR, 'wardrobe_base': STR},
    'LOCATION': {'design_suggestions': STRINGS, 'lighting_rules': STR,
        'physical_states': {'type': 'array', 'items': STATE}},
    'PROP': {'identity_rules': STR, 'independent_image_required': BOOL,
        'physical_states': {'type': 'array', 'items': STATE}},
    'GROUP': {}, 'VOICE': {},
}
def definition_fields():
    """Wire names only. Stage-dependent design decisions live in text_rules."""
    def fields(schema):
        return [key for key in schema['properties'] if not key.startswith('_')]
    directory={'common':list(COMMON_DEF)}
    for kind,asset in COMPACT_ASSETS_WITH_MARKERS.items():
        definition=_nonnull(asset['properties']['definition'])
        names=[key for key in fields(definition) if key not in COMMON_DEF]
        if names:directory[kind]=names
    directory.update(usage_rules=fields(USAGE),group_visual_policy=fields(GROUP),
                     members=fields(MEMBER),setting_context=fields(_ERA),physical_states=fields(STATE))
    return directory


RECORD = {'asset_id': STR, 'asset_type': STR, 'name': STR, 'parent_asset_id': STR, 'scope': STR,
    'description': STR, 'evidence': STRINGS, 'definition_status': STR}
SCOPE_FIELDS = ('evidence', 'episode_ids', 'evidence_paragraph_ids', 'phases')
UPDATES = object_schema({'asset_id': STR, **{key: STRINGS for key in SCOPE_FIELDS}})


def scope_schema(*fields, compact=False):
    """Share the writable fields with the merge contract; retain the legacy wire wrapper."""
    schema = object_schema({'asset_id': STR, **{key: STRINGS for key in fields}})
    schema['properties']['_extra_fields']['maxItems'] = 0
    return _marker_free_schema(schema) if compact else schema


def normalize_scope_update(row, existing, fields=SCOPE_FIELDS):
    """Normalize optional fields without converting an omitted value into an edit."""
    result = dict(row)
    if 'asset_name' in result and existing and result['asset_name'] == existing.get('name'):
        result.pop('asset_name')
    if set(result) - {'asset_id', *fields}:
        raise ValueError('已有资产 '+str(row.get('asset_id'))+' 只能更新适用范围和证据。')
    return {key: value for key, value in result.items() if value is not None or key == 'asset_id'}


def location_scope_schema(asset_ids, evidence_ids=None):
    from .catalog_scope_evidence import LOCATION_SCOPE_REFS
    properties = {'asset_id': {'type': 'string', **({'enum': list(asset_ids)} if asset_ids else {})},
                  LOCATION_SCOPE_REFS: {'type': 'array',
                      'items': {'type':'string', **({'enum': list(evidence_ids)} if evidence_ids else {})},
                      'minItems': 1}}
    return {'type': 'object', 'properties': properties, 'required': list(properties),
            'additionalProperties': False}


def authorized_location_update_schema(evidence_by_id):
    cohorts = {}
    for aid, refs in evidence_by_id.items():
        cohorts.setdefault(tuple(refs), []).append(aid)
    branches = [location_scope_schema(ids, refs) for refs, ids in cohorts.items()]
    item = {'anyOf': branches} if len(branches) > 1 else branches[0] if branches else location_scope_schema(())
    return {'type': 'array', 'items': item, **({} if branches else {'maxItems': 0})}

def asset_schema(kind):
    fields = dict(RECORD)
    fields['asset_type'] = {'type': 'string', 'enum': [kind]}
    fields['definition'] = object_schema({**COMMON_DEF, **TYPE_FIELDS[kind]})
    return object_schema(fields)

ASSETS = {kind: asset_schema(kind) for kind in TYPES}
SCHEMA = {'type': 'object', 'properties': {
    'new_assets': {'type': 'array', 'items': {'anyOf': list(ASSETS.values())}},
    'existing_updates': {'type': 'array', 'items': UPDATES}},
    'required': ['new_assets', 'existing_updates'], 'additionalProperties': False}

def compact_schema(schema=SCHEMA, *, restrict_presence=False):
    """Compact reusable shapes and optionally limit model-issued presence keys."""
    definitions = {'usage': USAGE, 'member': MEMBER, 'group': GROUP, 'state': STATE}
    patterns = {json.dumps(v, sort_keys=True): k for k, v in definitions.items()}
    def rewrite(value, is_definition=False):
        if isinstance(value, dict):
            key = patterns.get(json.dumps(value, sort_keys=True))
            if key and not is_definition: return {'$ref': '#/$defs/' + key}
            result = {k: rewrite(v) for k, v in value.items()}
            properties = result.get('properties', {})
            if restrict_presence and '_present_fields' in properties:
                properties['_present_fields']['items']['enum'] = [
                    key for key in properties if key not in ('_present_fields', '_extra_fields')]
            return result
        if isinstance(value, list): return [rewrite(v) for v in value]
        return value
    root = rewrite(schema)
    root['$defs'] = {k: rewrite(v, True) for k, v in definitions.items()}
    return root

def matches(value, schema, root=None):
    root = schema if root is None else root
    if '$ref' in schema:
        ref=schema['$ref']
        if not ref.startswith('#/'):return False
        target=root
        for key in ref[2:].split('/'):
            if not isinstance(target,dict) or key not in target:return False
            target=target[key]
        return matches(value,target,root)
    if 'anyOf' in schema: return any(matches(value, x, root) for x in schema['anyOf'])
    typ = schema['type']
    if typ == 'null': return value is None
    if typ == 'string':
        return (isinstance(value,str) and ('enum' not in schema or value in schema['enum'])
                and len(value)>=schema.get('minLength',0) and len(value)<=schema.get('maxLength',float('inf')))
    if typ == 'boolean': return type(value) is bool
    if typ == 'integer': return type(value) is int
    if typ == 'array':
        return (isinstance(value,list) and len(value)>=schema.get('minItems',0)
                and len(value)<=schema.get('maxItems',float('inf'))
                and (not schema.get('uniqueItems') or len({json.dumps(v,sort_keys=True) for v in value})==len(value))
                and all(matches(v,schema['items'],root) for v in value))
    if typ == 'object':
        return isinstance(value, dict) and set(value) == set(schema['properties']) and all(matches(value[k], s, root) for k, s in schema['properties'].items())
    raise ValueError('unsupported type')

def _nonnull(schema):
    return next(x for x in schema['anyOf'] if x.get('type') != 'null') if 'anyOf' in schema else schema

def pack_object(value, schema):
    if not isinstance(value, dict): raise ValueError('expected object')
    props = schema['properties']; known = set(props) - {'_present_fields', '_extra_fields'}
    if set(value) & {'_present_fields', '_extra_fields'}: raise ValueError('reserved field collision')
    out = {k: None for k in known}; present = []; extra = []
    for k, v in value.items():
        if k in known:
            try:
                encoded = pack_value(v, props[k])
                if not matches(encoded, props[k]): raise ValueError('type mismatch')
                out[k] = encoded; present.append(k); continue
            except (TypeError, ValueError):
                pass
        extra.append({'key': k, 'value_json': json.dumps(v, ensure_ascii=False, separators=(',', ':'), allow_nan=False)})
    out['_present_fields'] = present; out['_extra_fields'] = extra
    if not matches(out, schema): raise ValueError('encoded object violates contract')
    return out

def pack_value(value, schema):
    if value is None: return None
    s = _nonnull(schema)
    if s['type'] == 'object': return pack_object(value, s)
    if s['type'] == 'array':
        if not isinstance(value, list): raise ValueError('expected array')
        return [pack_value(v, s['items']) for v in value]
    if not matches(value, s): raise ValueError('invalid value type')
    return copy_data(value)

def unpack_object(value, schema):
    if not matches(value, schema): raise ValueError('wire object violates contract')
    props = schema['properties']; known = set(props) - {'_present_fields', '_extra_fields'}
    present = value['_present_fields']
    if len(present) != len(set(present)) or not set(present) <= known: raise ValueError('invalid presence list')
    result = {k: unpack_value(value[k], props[k]) for k in present}
    for item in value['_extra_fields']:
        key = item['key']
        if not key or key in result or key in {'_present_fields', '_extra_fields'}: raise ValueError('extra collision')
        try: result[key] = json.loads(item['value_json'], parse_constant=lambda _: (_ for _ in ()).throw(ValueError('non-finite')))
        except (ValueError, TypeError) as exc: raise ValueError('invalid extra JSON') from exc
    if any(value[k] is not None for k in known - set(present)):
        raise ValueError('non-null field omitted from presence list')
    return result

def unpack_value(value, schema):
    if value is None: return None
    s = _nonnull(schema)
    if s['type'] == 'object': return unpack_object(value, s)
    if s['type'] == 'array': return [unpack_value(v, s['items']) for v in value]
    return copy_data(value)

def pack_asset(asset):
    kind = asset.get('asset_type')
    if kind not in ASSETS: raise ValueError('unknown asset type')
    return pack_object(asset, ASSETS[kind])

def unpack_asset(asset):
    kind = asset.get('asset_type')
    if kind not in ASSETS: raise ValueError('unknown asset type')
    out = unpack_object(asset, ASSETS[kind])
    if out.get('asset_type') != kind or not isinstance(out.get('asset_id'), str) or not out['asset_id']:
        raise ValueError('missing asset identity')
    return out

def repair_nonnull_presence(value, schema, path='$'):
    """Record and restore omitted presence markers only for explicit non-null values.

    Duplicate presence markers are idempotent and can be removed. Never infer
    explicit nulls or change values. A recognized optional extension marker
    in an asset definition is metadata only; preserve its value from extras
    when supplied, and leave it absent otherwise.
    """
    value = copy_data(value)
    changes = []
    optional_definition_markers = {'aliases'} if schema is ASSETS['CHARACTER'] else set()
    def visit(node, spec, prefix):
        if node is None: return
        spec = _nonnull(spec)
        if spec['type'] == 'array':
            for i, item in enumerate(node): visit(item, spec['items'], f'{prefix}[{i}]')
            return
        if spec['type'] != 'object': return
        if not isinstance(node, dict): raise ValueError('invalid object')
        fields = set(spec['properties']) - {'_present_fields', '_extra_fields'}
        marked = node.get('_present_fields')
        if not isinstance(marked, list) or any(not isinstance(item,str) for item in marked):
            raise ValueError('invalid presence list')
        untyped = set(marked) - fields
        if untyped and (prefix != path + '.definition' or not untyped.issubset(optional_definition_markers)):
            raise ValueError('invalid presence list')
        seen=set();unique=[]
        for item in marked:
            if item in untyped:changes.append(prefix+'._present_fields[optional_extension:'+item+']')
            elif item in seen:changes.append(prefix+'._present_fields[duplicate:'+item+']')
            else:seen.add(item);unique.append(item)
        marked[:]=unique
        extra = node.get('_extra_fields')
        if not isinstance(extra, list): raise ValueError('invalid extra fields')
        extra_keys = [item.get('key') for item in extra if isinstance(item, dict)]
        if len(extra_keys) != len(extra) or len(extra_keys) != len(set(extra_keys)) or set(extra_keys) & set(marked):
            raise ValueError('extra collision')
        for key in sorted(fields):
            item = node.get(key)
            if item is not None and key not in marked:
                if key in extra_keys: raise ValueError('typed and extra collision')
                marked.append(key); changes.append(prefix + '.' + key)
            if item is not None: visit(item, spec['properties'][key], prefix + '.' + key)
    visit(value, schema, path)
    return value, changes

CONTRACT = 'R52_CATALOG_STRICT_V1'
WIRE_OBJECT_INSTRUCTIONS = ('严格遵循指定结构：仅资产、更新及其schema规定包含标记的嵌套对象包含 _present_fields 和 _extra_fields。'
    '_present_fields列出原始数据中存在的类型化字段（包括null）；缺失字段填null且不列入该数组。'
    '未类型化属性放入_extra_fields，每项key为原字段名，value_json为原值的完整有效JSON文本。'
    '_extra_fields数组的条目只含key和value_json，不加标记。不得丢弃、重复或凭空生成属性。')
INSTRUCTIONS = ('\n' + WIRE_OBJECT_INSTRUCTIONS + '根对象只含new_assets和existing_updates，不加标记；数组本身不加标记。')
def _location_alias_slot(wire):
    # Older compact rows did not declare this optional field. Add a null
    # encoding slot only; existing direct/extra values remain lossless.
    if not isinstance(wire, dict) or not isinstance(wire.get('new_assets'), list):
        return wire
    rows = []
    changed = False
    for row in wire['new_assets']:
        d = row.get('definition') if isinstance(row, dict) else None
        if (isinstance(d, dict) and row.get('asset_type') == 'LOCATION'
                and 'setting_context' in d and 'aliases' not in d):
            row = {**row, 'definition': {**d, 'aliases': None}}
            changed = True
        rows.append(row)
    return {**wire, 'new_assets': rows} if changed else wire


_EMPTY_ASSET_FIELDS = {'asset_id', 'asset_type', 'name', 'parent_asset_id',
                       'description', 'evidence', 'scope', 'definition'}


def without_catalog_placeholders(wire):
    """Ignore a wire-only note with no asset identity or content to publish."""
    if not isinstance(wire, dict) or not isinstance(wire.get('new_assets'), list):
        return wire, []
    assets, repairs = [], []
    for index, row in enumerate(wire['new_assets']):
        if isinstance(row, dict):
            extra = row.get('_extra_fields')
            only_note = (
                set(row) <= _EMPTY_ASSET_FIELDS | {'definition_status', '_present_fields', '_extra_fields'}
                and not any(row.get(field) is not None for field in _EMPTY_ASSET_FIELDS)
                and row.get('definition_status') in (None, 'LOCKED')
                and row.get('_present_fields') in (None, [], ['definition_status'])
                and isinstance(extra, list)
                and len(extra) == 1
                and isinstance(extra[0], dict)
                and set(extra[0]) == {'key', 'value_json'}
                and extra[0]['key'] == 'validation_note'
            )
            if only_note:
                value = extra[0]['value_json']
                try:
                    note = json.loads(value) if isinstance(value, str) else None
                except ValueError:
                    note = None
                if isinstance(note, str) and note.strip():
                    repairs.append(f'new_assets[{index}]:diagnostic_only_placeholder')
                    continue
        assets.append(row)
    return ({**wire, 'new_assets': assets}, repairs) if repairs else (wire, [])


def decode_catalog(wire, contract=None, *, location_ids=None):
    wire, placeholders = without_catalog_placeholders(wire)
    if contract not in (None, CONTRACT, COMPACT_CONTRACT):
        raise ValueError('未知资产目录严格格式。')
    if contract != CONTRACT and isinstance(wire, dict) and isinstance(wire.get('existing_updates'), list):
        from .catalog_scope_evidence import LOCATION_SCOPE_REFS, location_scope_update
        rows = wire['existing_updates']
        if any(isinstance(row, dict) and LOCATION_SCOPE_REFS in row for row in rows):
            if location_ids is not None and any(
                    not isinstance(row.get('asset_id'), str) or row['asset_id'] not in location_ids
                    for row in rows if isinstance(row, dict) and LOCATION_SCOPE_REFS in row):
                raise ValueError('地点范围增补只能引用本次目录中已存在的地点编号。')
            wire = {**wire, 'existing_updates': [
                {**dict.fromkeys(SCOPE_FIELDS), **location_scope_update(row), '_extra_fields': []}
                if isinstance(row, dict) and LOCATION_SCOPE_REFS in row else row for row in rows]}
    if matches(wire, SCHEMA):
        asset_schemas, adjustments = ASSETS, []
        wire = _with_presence(wire, adjustments, '$')
    elif contract != CONTRACT and matches(_location_alias_slot(wire), COMPACT_SCHEMA):
        wire = _location_alias_slot(wire)
        from .catalog_visual_marker import normalize
        adjustments = []
        wire, _ = normalize(wire, adjustments)
        wire = _with_presence(wire, adjustments, '$')
        asset_schemas = COMPACT_ASSETS_WITH_MARKERS
    else:
        raise ValueError('资产目录严格格式不匹配。')
    repairs = placeholders + adjustments; assets = []; updates = []
    for i, value in enumerate(wire['new_assets']):
        kind = value.get('asset_type')
        if kind not in ASSETS: raise ValueError('资产类型无效。')
        schema = asset_schemas[kind]
        fixed, changes = repair_nonnull_presence(value, schema, f'assets[{i}]')
        # These identity attributes have an explicitly textual contract. Some
        # providers return an unquoted string in value_json; preserve that
        # exact text and record the wire normalization, without coercing JSON
        # objects, numbers, booleans, or arbitrary extensions.
        for extra in (fixed.get('definition') or {}).get('_extra_fields', []):
            key=extra.get('key'); raw=extra.get('value_json')
            if key not in {'form_identity','visual_form','representation','source_character_ref'} or not isinstance(raw,str):continue
            try: json.loads(raw)
            except ValueError:
                import re
                if re.fullmatch(r'[\w\-\u4e00-\u9fff]+',raw,flags=re.UNICODE) and raw.lower() not in {'nan','infinity'}:
                    extra['value_json']=json.dumps(raw,ensure_ascii=False)
                    changes.append(f'assets[{i}].definition._extra_fields[{key}]:plain_text_json_string')
        asset = unpack_object(fixed, schema)
        if asset.get('asset_type') != kind or not isinstance(asset.get('asset_id'), str) or not asset['asset_id']:
            raise ValueError('missing asset identity')
        assets.append(asset); repairs.extend(changes)
    for i, value in enumerate(wire['existing_updates']):
        fixed, changes = repair_nonnull_presence(value, UPDATES, f'updates[{i}]')
        updates.append(unpack_object(fixed, UPDATES)); repairs.extend(changes)
    return {'new_assets': assets, 'existing_updates': updates}, repairs


COMPACT_CONTRACT = 'R52_CATALOG_COMPACT_V2'
COMPACT_INSTRUCTIONS = (
    '\n严格按Schema返回。省略的信息写null，无需存在标记；可空数组无内容时用null。'
    '根对象只含new_assets和existing_updates。'
    '定义中的原名、别名、身份形态、是否需要独立参考图及时代依据使用Schema已声明的字段。'
    '只有未声明且确有必要的属性才填写_extra_fields；key是属性名，value_json是合法JSON文本。'
    '同名属性只能出现一次，已填类型化值的字段不要再放入_extra_fields。'
    '非空值只写信息本身，不重复键名、原稿或同一条证据。'
)
_ERA = object_schema({'description': STR, 'evidence_paragraph_ids': STRINGS})
_ADDITIONS = {
    'CHARACTER': {'aliases': STRINGS, 'form_identity': STR, 'visual_form': STR,
        'representation': STR, 'source_character_ref': STR, 'visual_reference_required': BOOL,
        'continuity_image_required': BOOL},
    **{kind: {'setting_context': _ERA} for kind in ('LOOK', 'PROP')},
    'LOCATION': {'setting_context': _ERA, 'aliases': STRINGS},
}
COMPACT_ASSETS_WITH_MARKERS = copy_data(ASSETS)
for _kind, _additions in _ADDITIONS.items():
    _definition = _nonnull(COMPACT_ASSETS_WITH_MARKERS[_kind]['properties']['definition'])
    _definition['properties'].update({key: nullable(spec) for key, spec in _additions.items()})
    _definition['required'] = list(_definition['properties'])


def _marker_free_schema(value):
    if isinstance(value, list):
        return [_marker_free_schema(item) for item in value if item != '_present_fields']
    if isinstance(value, dict):
        return {key: _marker_free_schema(spec) for key, spec in value.items() if key != '_present_fields'}
    return value


_COMPACT_ROOT = copy_data(SCHEMA)
_COMPACT_ROOT['properties']['new_assets']['items']['anyOf'] = list(COMPACT_ASSETS_WITH_MARKERS.values())
COMPACT_SCHEMA = _marker_free_schema(compact_schema(_COMPACT_ROOT))


def _without_presence(value):
    if isinstance(value, list):
        return [_without_presence(item) for item in value]
    if not isinstance(value, dict):
        return value
    row = {key: _without_presence(item) for key, item in value.items() if key != '_present_fields'}
    for key in value.get('_present_fields', []):
        if value[key] is None:
            row['_extra_fields'].append({'key': key, 'value_json': 'null'})
    return row


def _native_wire_value(value):
    """Compare documents in their native JSON form after normalizing their children."""
    if isinstance(value, list):
        return [_native_wire_value(item) for item in value]
    if not isinstance(value, dict):
        return value
    if '_extra_fields' not in value:
        return {key: _native_wire_value(item) for key, item in value.items()}
    present = value['_present_fields']
    reserved = {'_extra_fields', '_present_fields'}
    native = {
        key: _native_wire_value(item) for key, item in value.items()
        if key not in reserved and (item is not None or key in present)
    }
    for extra in value['_extra_fields']:
        key = extra['key']
        if not key or key in reserved or key in native:
            raise ValueError('ambiguous nested extra field')
        native[key] = json.loads(extra['value_json'], object_pairs_hook=_consistent_pairs)
    return native


def _with_presence(value, adjustments, path):
    if isinstance(value, list):
        return [_with_presence(item, adjustments, f'{path}[{i}]') for i, item in enumerate(value)]
    if not isinstance(value, dict):
        return value
    row = {key: _with_presence(item, adjustments, f'{path}.{key}') for key, item in value.items()}
    if '_extra_fields' not in row:
        return row
    if '_present_fields' not in row:
        row['_present_fields'] = [key for key in row if key != '_extra_fields' and row[key] is not None]
    extras=[]
    for item in row['_extra_fields']:
        key=item['key']
        if key not in row or key in ('_present_fields', '_extra_fields') or row[key] is None:
            extras.append(item)
            continue
        # A duplicate is recoverable only when both wire copies represent
        # the same native value. Conflicting facts remain a format error.
        try:
            duplicate = json.loads(item['value_json'], object_pairs_hook=_consistent_pairs)
            typed = _native_wire_value(row[key])
            same = (json.dumps(typed, sort_keys=True, allow_nan=False)
                    == json.dumps(duplicate, sort_keys=True, allow_nan=False))
        except ValueError as exc:
            raise ValueError('typed and extra collision: '+key) from exc
        if not same:
            raise ValueError('typed and extra collision: '+key)
        adjustments.append(f'{path}.{key}:identical_extra')
    row['_extra_fields']=extras
    return row


def encode_catalog(candidate, contract):
    """Encode the new caller's declared wire shape for offline replay."""
    specs = ASSETS if contract == CONTRACT else COMPACT_ASSETS_WITH_MARKERS
    wire = {
        'new_assets': [pack_object(asset, specs[asset['asset_type']]) for asset in candidate['new_assets']],
        'existing_updates': [pack_object(update, UPDATES) for update in candidate['existing_updates']],
    }
    return _without_presence(wire) if contract == COMPACT_CONTRACT else wire
