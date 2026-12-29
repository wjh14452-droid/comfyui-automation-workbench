"""Wire-only grouping of rarely populated, nullable production-catalog fields.

Retain the canonical typed catalog schema, validators and receipts. Grouping
cost is one null when there are no extensions. A present extension still uses
the original typed properties. No non-null values are synthesized.
"""
import json
from .response_json import strict_wire_object
from .catalog_update_slots import _distinct

KEY='sparse_catalog_v1'
GROUP='optional_detail'
FORMATS=('r52_catalog_compact_v2','r52_catalog_keyed_delta_v1')
RARE={'group_vehicle_asset_policy','group_visual_policy','entity_kind','crowd_reference',
      'source_notes','source_character_ref','form_identity','representation',
      'own_face_description','visual_stage','continuity_image_required','stable_visual_attributes',
      'physical_states','start_event','end_event','phases','special_trigger'}


def _defaults(props):
    return {k:None for k,v in props.items() if k in RARE and
            any(br.get('type')=='null' for br in v.get('anyOf',()))}


def _project(schema):
    props=schema.get('properties',{})
    keys=_defaults(props)
    if len(keys)<3 or GROUP in props or set(props)!=set(schema.get('required',())):
        return schema
    fields={k:v for k,v in props.items() if k not in keys}
    fields[GROUP]={'anyOf':[{'type':'object','additionalProperties':False,'required':list(keys),
                              'properties':{k:props[k] for k in keys}},{'type':'null'}]}
    return {**schema,'properties':fields,'required':list(fields)}


def _definition(branch):
    return next((v for v in branch.get('properties',{}).get('definition',{}).get('anyOf',())
                 if v.get('type')=='object'),None)


def _kinds(schema):
    rows=schema['properties']['new_assets']['items']['anyOf']
    for row in rows:
        kind=next(v['enum'][0] for v in row['properties']['asset_type']['anyOf'] if v.get('enum'))
        yield kind,row


def _wire_guide(payload,schema):
    """Derive the field paths after grouping, without changing the saved request."""
    guide=payload.get('field_guide') or {}
    if not guide.get('definition_fields'):return payload
    def names(props):
        return [k for k in props if not k.startswith('_') and k!=GROUP]
    def grouped(node):
        props=node.get('properties',{})
        optional=next((v['properties'] for v in props.get(GROUP,{}).get('anyOf',()) if 'properties' in v),{})
        return names(props),names(optional)
    directory=guide['definition_fields']
    common=set(directory.get('common',()))
    paths={}
    optional={}
    for kind,variant in _kinds(schema):
        definition=_definition(variant)
        if definition is None:continue
        regular,extra=grouped(definition)
        paths.setdefault('common',[k for k in regular if k in common])
        paths[kind]=[k for k in regular if k not in common]
        optional.setdefault('common',[k for k in extra if k in common])
        selected=[k for k in extra if k not in common]
        if selected:optional[kind]=selected
    usage=schema.get('$defs',{}).get('usage')
    if usage:paths['usage_rules'],optional['usage_rules']=grouped(usage)
    mapped={**directory,**paths,GROUP:{k:v for k,v in optional.items() if v}}
    return {**payload,'field_guide':{'asset_record_fields':guide.get('asset_record_fields',{}),
                                    'definition_fields':mapped}}


def outgoing(request):
    spec=(request.get('response_format') or {}).get('json_schema') or {}
    if not request.get(KEY) or spec.get('name') not in FORMATS:return request
    import copy
    fmt=copy.deepcopy(request['response_format'])
    schema=fmt['json_schema']['schema']
    for kind,branch in _kinds(schema):
        definition=_definition(branch)
        if definition is not None:definition.update(_project(definition))
    defs=schema.get('$defs',{})
    if 'usage' in defs:defs['usage']=_project(defs['usage'])
    return {**request,'response_format':fmt,'payload':_wire_guide(request.get('payload',{}),schema),
            'system':request['system']+
        '\n请用紧凑 JSON 输出，省略缩进和换行。field_guide中optional_detail下列出的字段写在各自对象的optional_detail内，其他字段保持原层级。'
        '整组都不用时只填 null。个别字段有依据时填该组对象，保留相应事实。'}


def _restore(row,schema):
    if not isinstance(row,dict) or GROUP not in row:return
    expected=_defaults(schema['properties'])
    block=row[GROUP]
    if (len(expected)<3 or set(row)&set(expected) or
            (block is not None and (not isinstance(block,dict) or set(block)!=set(expected)))):
        raise ValueError('可选属性重复或缺字段。')
    row.pop(GROUP)
    row.update(expected if block is None else block)


def expand(obj,original):
    definitions={k:_definition(row) for k,row in _kinds(original)}
    usage=original.get('$defs',{}).get('usage')
    for row in obj['new_assets']:
        definition=row.get('definition')
        if not isinstance(definition,dict):continue
        _restore(definition,definitions[row['asset_type']])
        if usage:_restore(definition.get('usage_rules'),usage)
    return obj


def canonical(original,raw):
    spec=(original.get('response_format') or {}).get('json_schema') or {}
    if not original.get(KEY) or spec.get('name') not in FORMATS:return raw
    try:
        obj=strict_wire_object(raw,object_pairs_hook=_distinct)
        expanded=expand(obj,spec['schema'])
        return json.dumps(expanded,ensure_ascii=False,separators=(',',':'))
    except (ValueError,KeyError,IndexError,AttributeError,TypeError,RecursionError):
        return raw


def project_candidate(obj,original):
    # Inverse operator for replay and transport tests. False and [] are explicit.
    def pack(row,schema):
        if not isinstance(row,dict):return
        keys=_defaults(schema['properties'])
        if len(keys)<3:return
        block={k:row.pop(k) for k in keys}
        row[GROUP]=block if any(v is not None for v in block.values()) else None
    defs={k:_definition(row) for k,row in _kinds(original)}
    for r in obj['new_assets']:
        d=r.get('definition')
        if not d:continue
        pack(d.get('usage_rules'),original['$defs']['usage'])
        pack(d,defs[r['asset_type']])
    return obj
