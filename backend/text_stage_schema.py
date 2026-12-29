"""Output shapes for text stages; source meaning stays with the model.

These schemas constrain new requests. Historical receipts still use the existing
source/reference validators, including their lossless format compatibility.
"""
import re


def obj(fields):
    return {'type':'object','properties':fields,'required':list(fields),'additionalProperties':False}


def array(items, **limits):
    return {'type':'array','items':items,**limits}


def response(name, schema):
    return {'type':'json_schema','json_schema':{'name':name,'strict':True,'schema':schema}}


STRING={'type':'string'}
NULLABLE_STRING={'anyOf':[STRING,{'type':'null'}]}
SECTION={'type':'string','enum':['story','analysis','context','alternate']}
PROP_SELECTION_SCHEMA='prop_selection_by_count'
PROP_REGULAR_LIMIT=5
PROP_HARD_LIMIT=10


def dialogue_refs():
    # Positional language/ID ownership is checked by source_draft, as before.
    return array({'anyOf':[array(NULLABLE_STRING,minItems=5,maxItems=5),
                           array(NULLABLE_STRING,minItems=7,maxItems=7)]})


def splits(compact=True):
    record=obj({'source_line_id':STRING,'before':STRING,'section':SECTION,
                'episode_heading':STRING,'episode_break':{'type':'boolean'}})
    return array({'anyOf':[array(STRING,minItems=3,maxItems=3),record]} if compact else record)


def span_fields(paired=False, audited=False):
    fields={'source_end_id':STRING,'section':SECTION,'episode_heading':STRING,
            'line_splits':splits(compact=paired),'directory':{'type':'boolean'}}
    if paired:fields['alternate_refs']=array(array(STRING,minItems=3,maxItems=3))
    if audited:fields['dialogue_refs']=dialogue_refs()
    return fields


def arrange_format(paired=False, audited=False, cross_batch=False):
    # A slim span is unambiguous because the full shape has additional required
    # fields.  Audited spans always carry dialogue_refs, even when empty.
    # Alternate rows require explicit correspondence fields.  Do not offer a
    # schema-valid slim alternate which the source validator must reject.
    slim={'source_end_id':STRING,'section':{'type':'string','enum':['story','analysis','context']} if paired else SECTION}
    if audited:slim['dialogue_refs']=dialogue_refs()
    fields={'source_spans':array({'anyOf':[obj(slim),obj(span_fields(paired,audited))]},minItems=1)}
    if cross_batch:fields['prior_pair_candidates']=array(array(STRING,minItems=2,maxItems=2))
    return response('production_source_ranges',obj(fields))


def review_format(end_id):
    paired=obj({'source_line_id':STRING,'type':{'type':'string','enum':['cross_pair','wrong_pair']},'related_line_id':STRING})
    other=obj({'source_line_id':STRING,'type':{'type':'string','enum':['missing_dialogue','wrong_classification']},'related_line_id':NULLABLE_STRING})
    issue={'anyOf':[paired,other]}
    return response('dialogue_reference_review',obj({'review_end_id':{'type':'string','enum':[end_id]},'issues':array(issue)}))


def repair_format(allowed_ids=None):
    fields=span_fields(paired=True,audited=True)
    fields.pop('source_end_id')
    source_id={'$ref':'#/$defs/allowed_source_id'} if allowed_ids else STRING
    fields={'source_line_id':source_id,**fields}
    # No repeated enum of the whole source ID list in the schema. The local
    # validator checks the disjoint union of edits and explicit unchanged IDs.
    limits={'maxItems':len(allowed_ids)} if allowed_ids else {}
    schema=obj({
        'patches':array(obj(fields),**limits),
        'unchanged_ids':array(source_id,**limits)})
    if allowed_ids:schema['$defs']={'allowed_source_id':{'type':'string','pattern':'^(?:'+'|'.join(re.escape(x) for x in allowed_ids)+')$'}}
    return response('dialogue_reference_repair',schema)


def prop_format(evidence=False, *, candidate_ids=None, reviewed_episodes=None):
    ids=list(dict.fromkeys(candidate_ids)) if candidate_ids is not None else None
    asset_id={'type':'string','enum':ids} if ids else STRING
    limits={'maxItems':len(ids)} if ids is not None else {}
    if evidence:
        if reviewed_episodes:
            scope=list(reviewed_episodes)
            fact=obj({'asset_id':asset_id,'facts':{'type':'string','minLength':1}})
            return response('prop_facts_sparse_v1',obj({
                'facts':array(fact,**limits),
                'checked_episode_ids':array({'type':'string','enum':scope},minItems=len(scope),maxItems=len(scope)),
                'no_other_evidence':{'type':'boolean','enum':[True]}}))
        if ids is not None:limits['minItems']=len(ids)
        shape=obj({'facts':array(obj({'asset_id':asset_id,'facts':{'type':'string','minLength':1}}),**limits)})
        return response('prop_facts',shape)
    regular_limit=PROP_REGULAR_LIMIT if ids is None else min(PROP_REGULAR_LIMIT,len(ids))
    item=obj({'asset_id':asset_id,'reason':{'type':'string','minLength':1}})
    regular=obj({'selected':array(item,maxItems=regular_limit),
                 'exception_reason':{'type':'string','enum':['']}})
    selection=regular
    if ids is None or len(ids)>PROP_REGULAR_LIMIT:
        maximum=PROP_HARD_LIMIT if ids is None else min(PROP_HARD_LIMIT,len(ids))
        extended=obj({'selected':array(item,minItems=PROP_REGULAR_LIMIT+1,maxItems=maximum),
                      'exception_reason':{'type':'string','minLength':1,'pattern':r'\S'}})
        selection={'anyOf':[regular,extended]}
    shape=obj({'selection':selection})
    return response(PROP_SELECTION_SCHEMA,shape)


def split_instruction(compact=True):
    return '\n对象形式的line_splits须同时提供episode_heading和episode_break；不补标题时前者为""，不分集时后者为false。'+('数组形式仍保持三项。' if compact else '')


def span_instruction(audited):
    return ('\n精简仅指不复述原文和不返回无用空字段，不能减少实际对白或对应记录。仅在同一集同一场内部，且分类相同、无切分或对应引用时合并相邻范围；不能跨集跨场合并整部正文。普通范围仅返回source_end_id、section'+('和dialogue_refs' if audited else '')+'。'
            'alternate范围或需要标题、切分、目录、对应引用的范围必须使用完整形状，所有schema字段均须填写；无标题填空字符串、无切分或对应填[]、非目录填false。'
            '每个结束编号只代表其前面全部原行和全部必要引用已处理，不得只列开头几条引用却把结束编号推进到整剧末尾。'
            'source_episode_boundaries仅列本批原文可识别的集标题行，可能包含目录、重复集标题及不同语言版本，不表示这些版本已确认对应；请依据原文逐一处理这些边界后的内容。'
            '本次返回须处理全部source_lines直到最后一行，而非只完成第一个场次；不要输出示例或省略中间集数。')
