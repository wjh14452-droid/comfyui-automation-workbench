"""Lossless transport of sparse catalog deltas, indexed by authorized ID.

The model chooses a value or null once per old ID. The persisted business
contract remains canonical, including for recovery and non-model callers.
"""
import json
import re

VERSION='R52_CATALOG_UPDATE_SLOTS_V1'


def _object(properties):
    return {'type':'object','properties':properties,'required':list(properties),'additionalProperties':False}


def _variants(schema):
    if 'anyOf' in schema:
        for branch in schema['anyOf']:yield from _variants(branch)
    elif schema.get('type')=='object':
        yield schema


def outgoing(request):
    """Build slots from the same ID and source enums the catalog authorized."""
    if request.get('catalog_update_slots')!=VERSION:return request
    spec=(request.get('response_format') or {}).get('json_schema') or {}
    root=spec.get('schema') or {}
    fields=root.get('properties',{})
    if spec.get('name')!='r52_catalog_compact_v2' or set(fields)!={'new_assets','existing_updates'}:
        return request
    old=fields['existing_updates']
    defs={**(root.get('$defs') or {})}
    slots={}
    # Share schemas for non-location IDs so prompt size grows only with keys.
    for i,branch in enumerate(_variants(old['items'])):
        props=branch['properties']
        keys=props['asset_id'].get('enum') or ()
        if not keys:return request
        sub={k:v for k,v in props.items() if k!='asset_id'}
        if set(sub)=={'source_evidence_ids'}:
            choices=sub['source_evidence_ids'].get('items',{}).get('enum')
            if not choices:return request
            sub={'source_evidence_ids':{**sub['source_evidence_ids'],'maxItems':len(choices)}}
        key='range_change_'+str(i)
        if key in defs:return request
        defs[key]=_object(sub)
        for aid in keys:
            if aid in slots or not re.fullmatch(r'[A-Za-z0-9_-]{1,96}',aid):return request
            slots[aid]={'anyOf':[{'type':'null'},{'$ref':'#/$defs/'+key}]}
    allowed=set(request.get('payload',{}).get('writable_existing_asset_ids',()))
    if not slots or allowed!=set(slots) or len(slots)>200:return request
    additions={**fields['new_assets']}
    if 'description' in additions:
        additions['description']=additions['description'].replace('existing_updates','updates_by_id')
    schema={**root,**_object({'new_assets':additions,'updates_by_id':_object(slots)}),'$defs':defs}
    fmt={**request['response_format'],'json_schema':{**spec,'name':'r52_catalog_keyed_delta_v1','schema':schema}}
    system=request['system']
    for src,sub in (
        ('必须包含new_assets和existing_updates两个数组','必须包含new_assets数组和updates_by_id对象'),
        ('没有旧资产更新时existing_updates可以为空','不变的旧资产填null'),
        ('existing_updates的非地点条目填写asset_id及Schema允许的增补字段','非地点旧资产以编号为键，仅填写Schema允许的增补字段'),
        ('已有地点的范围增补只返回asset_id和source_evidence_ids','已有地点以编号为键，值只含source_evidence_ids'),
        ('本次new_assets中的编号不能出现在existing_updates','本次new_assets中的编号不能作为旧资产键'),
        ('只有该批确实没有此类变更才留空相应数组','无新增时new_assets为空数组，旧资产无增补时对应键填null'),
        ('空数组表示无该类记录','无新增时new_assets为空数组'),
        ('existing_updates','updates_by_id')):
        system=system.replace(src,sub)
    system+='\n先交new_assets。updates_by_id每个键是指定的旧编号，值为null或该编号的增补对象。无实际增补一律填null。增补对象不再填写asset_id；同一编号的段落号合并去重。每个键只写一次。'
    return {**request,'system':system,'response_format':fmt}


def _distinct(pairs):
    record={}
    for key,value in pairs:
        if key in record:raise ValueError('重复键：'+key)
        record[key]=value
    return record


def decode(obj,slots):
    if not isinstance(obj,dict) or set(obj)!={'new_assets','updates_by_id'} or not isinstance(obj['new_assets'],list):
        raise ValueError('本批需新增资产列表和按编号填写的旧资产更新表。')
    rows=obj['updates_by_id']
    if not isinstance(rows,dict) or set(rows)!=set(slots):
        raise ValueError('旧资产更新表的编号与本批授权范围不符。')
    updates=[]
    for aid in slots:
        change=rows[aid]
        if change is None:continue
        if not isinstance(change,dict) or 'asset_id' in change:
            raise ValueError('旧资产编号只能由本批授权键确定。')
        updates.append({'asset_id':aid,**change})
    return {'new_assets':obj['new_assets'],'existing_updates':updates}


def canonical(request,text):
    """Keep diagnostic text intact on malformed output, never extract a prefix."""
    if request.get('catalog_update_slots')!=VERSION:return text
    spec=(request.get('response_format') or {}).get('json_schema') or {}
    if spec.get('name')!='r52_catalog_keyed_delta_v1':return text
    slots=spec['schema']['properties']['updates_by_id']['properties']
    try:
        from .response_json import strict_wire_object
        obj=strict_wire_object(text,object_pairs_hook=_distinct)
        return json.dumps(decode(obj,slots),ensure_ascii=False,separators=(',',':'))
    except (ValueError,TypeError,RecursionError):
        return text


class LoopDetector:
    """Only match long verbatim repetitions of a mechanical update, never dialogue."""
    def __init__(self):
        self.tail=''
        self.size=0

    def feed(self,content):
        self.tail=(self.tail+content)[-10000:]
        self.size+=len(content)
        if self.size<384:return False
        self.size=0
        if self.tail.count('source_evidence_ids')<12:return False
        values=re.findall(r'(?:\{\s*"asset_id"\s*:\s*"[A-Za-z0-9_-]+"\s*,\s*|"[A-Za-z0-9_-]+"\s*:\s*\{\s*)"source_evidence_ids"\s*:\s*\[[^\[\]{}]{1,540}\]\s*\}',self.tail)
        if len(values)<12:return False
        return len({re.sub(r'\s+','',row)for row in values[-12:]})==1
