"""Observe conformance of completed catalog/scene wire replies, before local normalization."""
import json
import math


class UnsupportedSchema(ValueError):
    pass


def _match(value, schema, root, depth=0):
    if depth>96:
        raise UnsupportedSchema()
    vocabulary={'type','properties','required','additionalProperties','items','minItems','maxItems',
                'uniqueItems','enum','const','anyOf','minLength','maxLength','minimum','maximum',
                '$ref','$defs','definitions','title','description','$comment'}
    if not isinstance(schema,dict) or schema.keys()-vocabulary:
        raise UnsupportedSchema()
    if '$ref' in schema:
        ref=schema['$ref']
        if not ref.startswith('#/') or set(schema)-{'$ref','description','title','$defs','definitions'}:
            raise UnsupportedSchema()
        target=root
        for key in ref[2:].split('/'):
            target=target[key.replace('~1','/').replace('~0','~')]
        return _match(value,target,root,depth+1)
    types=schema.get('type')
    if types:
        numeric=type(value) in (int,float)
        good={'object':isinstance(value,dict),'array':isinstance(value,list),'string':isinstance(value,str),
              'null':value is None,'integer':numeric and (type(value) is int or value.is_integer()),
              'boolean':type(value) is bool,'number':numeric}
        if not any(good[t] for t in ([types] if isinstance(types,str) else types)):return False
    for key in ('enum','const'):
        if key in schema:
            choices=schema[key] if key=='enum' else [schema[key]]
            if not any(value==v and isinstance(value,bool)==isinstance(v,bool) for v in choices):return False
    if 'anyOf' in schema and not any(_match(value,s,root,depth+1) for s in schema['anyOf']):return False
    if isinstance(value,dict):
        props=schema.get('properties',{})
        if not set(schema.get('required',()))<=value.keys():return False
        for key,v in value.items():
            sub=props.get(key,schema.get('additionalProperties',True))
            if sub is False or (sub is not True and not _match(v,sub,root,depth+1)):return False
    elif isinstance(value,list):
        if not schema.get('minItems',0)<=len(value)<=schema.get('maxItems',math.inf):return False
        if schema.get('uniqueItems') and len(set(json.dumps(i,sort_keys=True) for i in value))!=len(value):return False
        if 'items' in schema and not all(_match(i,schema['items'],root,depth+1) for i in value):return False
    elif isinstance(value,str):
        if not schema.get('minLength',0)<=len(value)<=schema.get('maxLength',math.inf):return False
    elif type(value) in (int,float):
        if not schema.get('minimum',-math.inf)<=value<=schema.get('maximum',math.inf):return False
    return True


def audit(response_format, raw):
    """Diagnostic only. Never expose response content or turn a valid dispatch into a retry."""
    if not isinstance(response_format,dict) or response_format.get('type')!='json_schema':return None
    spec=response_format.get('json_schema') or {}
    if not isinstance(spec,dict):return None
    name=spec.get('name','')
    if not isinstance(name,str) or not name.startswith(('r52_catalog','r52_relationship')) or spec.get('strict') is not True:
        return None
    def unique(pairs):
        obj=dict(pairs)
        if len(obj)!=len(pairs):raise ValueError('duplicate key')
        return obj
    try:
        obj=json.loads(raw,object_pairs_hook=unique,parse_constant=reject_constant)
    except (ValueError,TypeError,RecursionError):
        return {'schema':name,'status':'invalid_json'}
    schema=spec.get('schema')
    return {'schema':name,'status':conforms(obj,schema,schema)}


def conforms(obj, schema, root):
    try:
        return 'matches' if _match(obj,schema,root) else 'shape_mismatch'
    except (ValueError,KeyError,TypeError,AttributeError,RecursionError,OverflowError):
        return 'not_evaluated'


def reject_constant(token):
    raise ValueError('invalid JSON number')
