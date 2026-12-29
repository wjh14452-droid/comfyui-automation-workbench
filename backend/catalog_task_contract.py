"""One technical contract for catalog prompts, schema bounds, validation and routing.

Semantic identity decisions remain with the model and source evidence. This
module never invents a role, changes dialogue or determines plot acceptability.
"""
import json
from .snapshot_copy import copy_data

CONTRACT='R52_CATALOG_TASK_CONTRACT_V1'
BATCH_DELIVERY='R52_CATALOG_BATCH_DELIVERY_V1'
LOOK_EVIDENCE_RULE='每个新增LOOK的evidence至少写一个本批冻结原稿的集号:段落号，指向该人物在对应场次的出镜、着装或适用动作。无需抄原文。'
SPEAKER_RULE=(
    '按原稿逐句区分独立发言、画外独立发言和明确共同发声。'
    '群像图片只负责群体外观。原稿只给群体称谓却有独立台词、未写齐声时，登记本场未具名的独立发言者，'
    '用原说话标签作source_name，引用该句编号。此人实际出镜时配本人LOOK，群像可另存。'
    '既有人物转为画外发声时沿用原CHARACTER和音色，保留原有造型与出镜属性。'
    '本批仅画外发声且没有既有身份的单人，包括录音、视频解说和广播中的真人，用CHARACTER登记原说话标签与对白证据，'
    '设visual_reference_required=false，省略LOOK。原稿明确共同发声时保留共同声源和原对白，沿用有依据的群像，勿编人数或随机选成员。')
EVIDENCE_RULE=('所有evidence及evidence_paragraph_ids中的段落引用都写为集号:段落号，逐字引用confirmed_sources，保留前导零；同一原文事实只登记一次。'
    '你负责完成资产重要性、实际出镜、身份同一性、造型需求及场景覆盖的判断，在本次输出前自行核对，只返回最终资产结果。'
    '来源只保留足以定位身份、使用范围及特殊设计的必要编号，不逐条复制原文，也不在多个字段重复同一组证据。'
    '人物身份、是否实际出镜及群体是否固定成员由你按原文判断，不按职业相同合并不同的人。'
    '先核对本次原稿范围内的人物与场景覆盖，再分配造型。需要图的CHARACTER必须有所属LOOK或明确成员绑定的固定群像LOOK；'
    '实际仅画外发声保留声音身份，不借用其他人物图；仅被对白提及不据此认定出镜。'
    '不把对白中被提及的人名改成说话人或新增出镜者；不得改写原剧情或对白。')
MARKER_RULE=('CHARACTER的visual_reference_required通过definition._extra_fields填写，key为visual_reference_required，'
    'value_json为JSON布尔文本true或false。它只登记原文支持的参考图需求，不改变剧情。')
COMPACT_MARKER_RULE='definition.visual_reference_required是布尔类型，用于登记原文支持的参考图需求。'


class CatalogValidationError(ValueError):
    def __init__(self,category,issues,next_action='inspect_request'):
        self.category,self.issues,self.next_action=category,issues,next_action
        super().__init__('；'.join(row['message'] for row in issues))


def look_evidence(row):
    from .missing_look import definition
    usage=definition(row).get('usage_rules') or {}
    fields=(row.get('evidence'),usage.get('evidence_paragraph_ids'))
    return {ref for values in fields if isinstance(values,list) for ref in values
            if isinstance(ref,str) and ref.strip()}


def _require_look_evidence(schema):
    if isinstance(schema,list):
        for node in schema:
            _require_look_evidence(node)
    elif isinstance(schema,dict):
        fields=schema.get('properties') or {}
        if fields and _asset_variant(schema,'LOOK') and 'evidence' in fields:
            fields['evidence']={'type':'array','items':{'type':'string'},'minItems':1,
                                'description':LOOK_EVIDENCE_RULE}
        for node in schema.values():
            _require_look_evidence(node)


def _asset_variant(node, kind):
    field=(node.get('properties') or {}).get('asset_type') or {}
    return any(option.get('enum')==[kind] for option in field.get('anyOf') or [field])


def _base_wardrobe_schema(schema):
    # Only scope the LOOK and CHARACTER variants. The compact contract is
    # also reused by full-series allocation and by scene-specific repairs.
    props=schema.get('properties',{})
    items=(props.get('new_assets') or props.get('asset_changes') or {}).get('items')
    if not items:
        operations=(props.get('new_asset_operations') or {}).get('items',{})
        items=operations.get('properties',{}).get('replacement',{}).get('items',{})
    for variant in items.get('anyOf',[items]):
        fields=variant.get('properties',{})
        node=fields.get('definition',{})
        for obj in node.get('anyOf',[node]):
            attrs=obj.get('properties',{})
            if _asset_variant(variant,'LOOK') and 'look_slot' in attrs:
                attrs['look_slot']={'type':'string','enum':['LOOK_A'],
                    'description':'本批基础造型编号。'}
            if _asset_variant(variant,'CHARACTER') and 'wardrobe_look_count' in attrs:
                attrs['wardrobe_look_count']={'anyOf':[{'type':'integer','enum':[0,1]},{'type':'null'}]}


def catalog_batch_repeated(job):
    # Service retries replace the outer request ID, but carry the same contract.
    request=job.get('request') or {}
    return bool(request.get('catalog_full_batch_rerun')
                or (request.get('original_request') or {}).get('catalog_full_batch_rerun')
                or ':catalog-batch-rerun:' in str(job.get('request_id') or ''))


def replaces_catalog_rerun(flow, current, source):
    # Whole-batch retries encode the original ID in the request ID, unlike
    # patch jobs. Only the direct failed retry may yield to its own source.
    if (not current or not source or flow.get('status') not in ('ACTIVE','PAUSED') or flow.get('stage')!='plan'
            or flow.get('plan_phase')!='catalog' or flow.get('job_ids')
            or flow.get('job_id')!=current.get('id') or source.get('id')==current.get('id')
            or source.get('id') in (flow.get('retry_job_ids') or ())
            or current.get('id') in (flow.get('retry_job_ids') or ())
            or current.get('request_id')!=f"auto:{flow['id']}:catalog-batch-rerun:{source['id']}"
            or not (current.get('request') or {}).get('catalog_full_batch_rerun')):
        return False
    if not source.get('batch_episode_ids') or current.get('batch_episode_ids')!=source['batch_episode_ids']:
        return False
    if not all(job.get('project_id')==flow['project_id'] and job.get('kind')=='plan_catalog'
               and job.get('status')=='FAILED' and job.get('stage')=='response_format'
               and not job.get('catalog_reconcile') and not job.get('published') for job in (current,source)):
        return False
    a=current.get('input_snapshot') or {}
    b=source.get('input_snapshot') or {}
    return bool(a and b) and all(a.get(key)==b.get(key) for key in (
        'source','draft','assets','relationships','planning_staging','visual_style','visual_style_revision'))


def rerun_feedback(previous, project_id, episodes, payload=None):
    import re
    if (not previous or previous.get('project_id')!=project_id or previous.get('kind')!='plan_catalog'
            or previous.get('batch_episode_ids')!=episodes):
        return ''
    issues=(previous.get('catalog_validation') or {}).get('issues') or []
    feedback=''
    missing={ref for issue in issues if isinstance(issue,dict) and issue.get('code')=='UNLINKED_SOURCE_SPEAKER'
             for ref in issue.get('source_evidence_ids') or () if isinstance(ref,str) and ref.partition(':')[0] in episodes}
    if missing and payload is not None:
        from .source_content import speaker_source_index
        # A real unresolved conflict supersedes a proposed continuation.
        if payload.get('continuing_speakers'):
            keep=[row for row in payload['continuing_speakers'] if row['source_ref'] not in missing]
            if keep:payload['continuing_speakers']=keep
            else:payload.pop('continuing_speakers')
        missing.difference_update(row['source_ref'] for row in payload.get('collective_turns',()))
        review=speaker_source_index(payload.get('confirmed_sources') or (),missing)
        if review:
            payload['speaker_scope_review']=review
            feedback='speaker_scope_review是上次未确定发声身份的原对白。逐句按本批原文确认唯一发言人，在该人物的证据中列出对应编号。'
    owners={}
    for issue in issues:
        if not isinstance(issue,dict) or issue.get('code') not in ('WARDROBE_QUOTA','WARDROBE_REUSE','MISSING_LOOK','WARDROBE_MIXED'):continue
        owner=issue.get('person_ref') or issue.get('asset_id')
        if isinstance(owner,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,80}',owner):
            owners.setdefault(owner,[]).append(issue['code'])
    if owners:
        feedback+='上轮需纠正的人物（上轮编号仅作定位）：'+ '、'.join(
            key+(' 缺基础造型' if 'MISSING_LOOK' in codes else ' 检查重复或混合造型') for key,codes in owners.items())+'。'
    if payload is not None:
        # IDs are provisional across full reruns. Point the model at the current
        # source lines rather than assuming that it will number people identically.
        from .missing_look import _source_blocks
        blocks=_source_blocks(payload.get('confirmed_sources') or ())
        review=[]
        for issue in issues:
            if not isinstance(issue,dict) or issue.get('code') not in ('MISSING_LOOK','MISSING_LOCATION_SCOPE'):
                continue
            refs=[]
            for ref in issue.get('source_evidence_ids') or ():
                if not isinstance(ref,str):
                    continue
                episode,_,pid=ref.partition(':')
                if episode in episodes and pid in blocks.get(episode,{}):
                    refs.append(ref)
            if not refs:
                continue
            row={'code':issue['code'],'source_refs':list(dict.fromkeys(refs))}
            if issue['code']=='MISSING_LOCATION_SCOPE':
                places=list(dict.fromkeys(t['place'] for t in payload.get('location_scope_targets',())
                    if set(t['source_evidence_ids']).intersection(refs)))
                if len(places)>1:
                    row['places']=[issue['source_name']] if issue.get('source_name') in places else places
            if issue['code']=='MISSING_LOOK':
                if issue.get('asset_id') not in owners:
                    continue
                row['previous_person_ref']=issue['asset_id']
                if issue.get('deferred_event_slots'):
                    row['deferred_event_slots']=issue['deferred_event_slots']
            review.append(row)
        if review:
            payload['catalog_scope_review']=review
            feedback+='按catalog_scope_review的本批原文编号逐项核对，编号以本轮人物和地点为准。'
            if any(row['code']=='MISSING_LOOK' for row in review):
                feedback+='缺基础装时核对本人归属和适用范围。非固定群像基础造型保留本场规定服装；个人特殊装不能代替个人日常装，儿童唯一设计建议与原文明示的换装分开。'
            if any(row['code']=='MISSING_LOCATION_SCOPE' for row in review):
                feedback+='缺地点时核对场标题、内外景和适用集数。回忆或闪回仍在同一物理空间时沿用原地点，补齐场标题引用，不重复建图。'
    return feedback


def _locations_without_reuse(payload):
    writable=payload.get('location_write_evidence') or {}
    authorized={(item['place'],ref) for item in payload.get('location_scope_targets',())
                for ref in item['source_evidence_ids']
                if any(ref in writable.get(aid,()) for aid in item.get('reusable_asset_ids',()))}
    return [row for row in payload.get('source_asset_targets',())
            if row.get('code')=='MISSING_LOCATION_SCOPE' and row.get('source_evidence_ids')
            and not any((row['source_name'],ref) in authorized for ref in row['source_evidence_ids'])]


def _coverage_assignment(targets, locations, *, mode):
    """Present every obligation together, before the large frozen context."""
    if not targets:
        return ''
    new_places={row.get('source_name') for row in locations}
    buckets={}
    for row in targets:
        if not isinstance(row,dict):
            continue
        name=row.get('source_name') or row.get('name') or row.get('asset_id')
        if not name:
            continue
        code=row.get('code')
        if code=='UNLINKED_SOURCE_SPEAKER':
            key='发声身份'
        elif code=='MISSING_LOCATION_SCOPE':
            key=('地点范围' if mode!='delta' else '无复用编号的地点' if name in new_places else '有候选须核对的地点')
        else:
            key='其他缺项'
        buckets.setdefault(key,{})[str(name)]=None
    labels=('发声身份','其他缺项','无复用编号的地点','有候选须核对的地点','地点范围')
    checks='；'.join(key+'：'+'、'.join(buckets[key]) for key in labels if key in buckets)
    if not checks:
        return ''
    scope={'initial':'空目录。先完整交付本批new_assets，existing_updates为空',
           'delta':'按本批原稿交齐新增和复用两类结果','repair':'只处理technical_issues范围内的缺项'}[mode]
    return (scope+'。'+checks+'。按每项的原稿编号核对，发声身份与出镜所需造型分别落实，'
            '同一物理空间的别称可归并。'+('' if mode=='initial' else '仅用获准的编号和证据更新复用范围。'))


def _delivery_policy(request, mode, schema):
    payload=request['payload']
    targets=payload.get('technical_issues' if mode=='repair' else 'source_asset_targets') or []
    scopes={'new_assets' if mode!='repair' else 'asset_changes',
            'existing_updates' if mode!='repair' else 'location_scope_updates'}
    properties=schema['properties']
    if mode=='repair' and 'asset_changes' not in properties:
        return ''
    request['catalog_batch_delivery']=BATCH_DELIVERY
    for name in scopes & properties.keys():
        _require_look_evidence(properties[name])
    locations=[]
    if mode!='repair':
        variants=properties['new_assets']['items'].get('anyOf') or []
        if variants:
            variants[:]=[variant for variant in variants if not _asset_variant(variant,'VOICE')]
        properties['existing_updates']['uniqueItems']=True
        properties['new_assets']['description']='为本批独立新人物、造型、地点及关键道具建档。'+('将source_asset_targets分为新增和复用，复用项归入existing_updates；清单外按本批原稿核对。' if targets else '')
        if mode=='initial':
            properties['new_assets']['description']='按source_asset_targets及本批原稿建立完整资产目录。' if targets else '按本批原稿建立完整资产目录。'
            properties['existing_updates']['description']='从空目录开始，此数组为空。'
        else:
            properties['existing_updates']['description']='可为空。只交本批确有新增依据的旧编号，每个编号至多一项。可写清单只限选值，勿按清单长度填行。'
            speakers=[t for t in targets if t.get('code')=='UNLINKED_SOURCE_SPEAKER' and t.get('identity_delivery')]
            required=[t['source_name'] for t in speakers if t['identity_delivery']=='create_character']
            if speakers:
                properties['new_assets']['description']='先交本批必须新建的发声人物和对应出镜造型，再交其他新增资产。'+properties['new_assets']['description']
                plan='；'.join(t['source_name']+'（'+t['source_evidence_ids'][0]+'）'+
                    ('新建CHARACTER' if t['identity_delivery']=='create_character' else
                     '按原稿从'+'、'.join(t['candidate_person_ids'])+'确认同一人，否则新建')
                    for t in speakers)
                request['system']+='\n本批发言人交付要求：'+plan+'。逐句按source_asset_targets中的段落编号归属。新建的画内发言者同时交本人LOOK_A。已有身份复用时仅增补本人范围与证据，不重复建档。地点更新不能替代人物记录。'
            if required:
                properties['new_assets']['minItems']=1
                properties['new_assets']['description']='本批需新人物：'+'、'.join(required)+'。'+properties['new_assets']['description']
        locations=_locations_without_reuse(payload) if request.get('catalog_location_authority_contract') else []
        if locations:
            properties['new_assets']['minItems']=1
    if not (request.get('catalog_coverage_repair') or {}).get('declared_looks_only'):
        priority=_coverage_assignment(targets,locations,mode=mode)
        if priority:
            request['catalog_coverage_instruction']=priority+'\n'
            request['system']=request['catalog_coverage_instruction']+request['system']
    if mode=='initial':
        return '所有造型归属本次新建的身份。本批道具记录出现集数，待全剧统一排序。'
    if targets:
        label='technical_issues' if mode=='repair' else 'source_asset_targets'
        return (f'先逐项完成{label}，按原文选新增或复用。新身份和新地点要在本批交付；'
                '复用须通过本批原文证据落到已有编号，同一旧编号只提交一条范围更新。'
                '只有该批确实没有此类变更才留空相应数组。不能用重复旧地点更新代替未交的说话人、造型或新地点。')
    return ''


def check_new_look_evidence(request, obj):
    """Check the same source-evidence rule after normalizing legacy field placement."""
    if request.get('catalog_batch_delivery')!=BATCH_DELIVERY:
        return
    issues=[{'code':'LOOK_SOURCE_EVIDENCE_REQUIRED','asset_id':row.get('asset_id'),
             'message':str(row.get('asset_id') or '新增造型')+'：新增造型缺少本批原稿段落编号'}
            for row in obj.get('new_assets',[]) if isinstance(row,dict) and row.get('asset_type')=='LOOK'
            and not look_evidence(row)]
    if issues:
        raise CatalogValidationError('invalid_evidence',issues,'retry_batch')


def attach(request):
    """Shared final step after schema and optional review fields are assembled."""
    payload=request['payload']
    repair=bool(request.get('catalog_patch_contract'))
    has_existing=bool(payload.get('existing_assets') or payload.get('reserved_asset_ids'))
    mode='repair' if repair else 'delta' if has_existing else 'initial'
    unresolved_locations = (mode=='delta' and any(
        row.get('source_evidence_ids') and not row.get('reusable_asset_ids')
        for row in payload.get('location_scope_targets', ())))
    minimum=1 if mode=='initial' and payload.get('confirmed_sources') else 0
    schema=request['response_format']['json_schema']['schema']
    if not repair:
        if minimum:schema['properties']['new_assets']['minItems']=minimum
        else:schema['properties']['new_assets'].pop('minItems',None)
        if mode=='initial':
            schema['properties']['existing_updates']['maxItems']=0
        elif request.get('catalog_update_scope_contract') and len(payload['writable_existing_asset_ids'])<=1:
            schema['properties']['existing_updates']['maxItems']=len(payload['writable_existing_asset_ids'])
        else:
            schema['properties']['existing_updates'].pop('maxItems',None)
    request['catalog_task_contract']={'id':CONTRACT,'mode':mode,'minimum_new_assets':minimum,
        'transport_retry_limit':1,'transport_retry_delay_seconds':30,
        'content_retry':'targeted_repair' if repair else 'batch_review_after_local_recovery'}
    mode_rule={'initial':'本次从空目录规划confirmed_sources指定的全部范围。new_assets交付该范围的完整资产，existing_updates必须为空；不得返回空目录。',
        'delta':'重建confirmed_sources整个批次的资产增量。已有编号只追加适用范围与证据。',
        'repair':'本次只修复所列技术缺项及有原文依据的身份矛盾；所有目标证据必须包含在本次原文范围，保留无关正确结果。'}[mode]
    if (request.get('catalog_coverage_repair') or {}).get('declared_looks_only'):
        mode_rule='本次只设计已声明需要参考图但缺少归属造型的人物LOOK；保留其余候选。'
    previous=request.pop('catalog_task_instruction',None)
    if previous:request['system']=request['system'].replace('\n'+previous,'')
    for key in ('catalog_new_location_instruction','catalog_coverage_instruction'):
        earlier_priority=request.pop(key,'')
        if earlier_priority:
            request['system']=request['system'].replace(earlier_priority,'',1)
    omitted=request.pop('catalog_initial_omitted_instructions',[])
    if omitted:
        request['system']+='。'+'。'.join(omitted)+'。'
    if mode=='initial':
        # Old delta-only instructions are irrelevant to an empty catalog and
        # conflict with the initial-mode requirement that updates stay empty.
        prefixes=('现有目录中的身份和锁定设计','已有身份和设计保持锁定','按本批原稿先完成new_assets','旧资产列表是复用索引',
            '本次new_assets中的编号','existing_assets为空仅表示','没有旧资产更新时','existing_updates每项可包含','existing_updates的非地点条目',
            '本批每个已出现的既有道具','new_assets 只放新增资产','这里的“已有资产”严格指',
            '本次new_assets中任何新ID','每个已有ID在existing_updates','按已有asset_id汇总更新',
            '输出前检查existing_updates','locked_supporting_slots列出','locked_supporting_slots及其字段',
            'existing_updates的每个对象只能含','核对已有身份的新集数')
        sentences=request['system'].split('。')
        request['catalog_initial_omitted_instructions']=[s for s in sentences if s.strip().startswith(prefixes)]
        request['system']='。'.join(s for s in sentences if not s.strip().startswith(prefixes))
        request['system']=request['system'].replace('根据本批正式确认稿增量建立','根据正式确认稿建立').replace(
            '；同一个旧编号的新增范围合并为一条','').replace('先用已有编号，','').replace('、可增补的既有人物在existing_updates中填写人物的evidence','中填写人物的evidence')
    from .catalog_contract import COMPACT_CONTRACT, FROZEN_STATUS_POLICY, require_frozen_status
    require_frozen_status(schema)
    base_request=request['original_request'] if repair and request.get('original_request') else request
    if not base_request.get('catalog_wardrobe_finalize') and not base_request.get('catalog_gap_contract'):
        _base_wardrobe_schema(schema)
    request['catalog_frozen_status_policy']=FROZEN_STATUS_POLICY
    marker = COMPACT_MARKER_RULE if (request.get('catalog_wire_contract')==COMPACT_CONTRACT
                                    or request.get('catalog_compact_patch')) else MARKER_RULE
    from .catalog_scope_evidence import CHARACTER_ALIAS_RULE
    scoped_delivery=(not repair and request.get('catalog_wire_contract')==COMPACT_CONTRACT
                     or repair and bool(request.get('catalog_coverage_repair')))
    delivery_rule=_delivery_policy(request,mode,schema) if scoped_delivery else ''
    if not repair:
        request['catalog_task_contract']['minimum_new_assets']=schema['properties']['new_assets'].get('minItems',0)
    if unresolved_locations:
        mode_rule+=('逐项处理尚未确认归属的场标题。只有原稿确实需要独立地点资产时才新增；'
                    '同一物理地点的局部或别名按地点范围规则交付。')
    mode_rule+='只交实际资产和范围更新，空数组表示无该类记录；不得添加占位行或在资产字段中输出校验说明。'
    request['catalog_task_instruction']=(mode_rule if (request.get('catalog_coverage_repair') or {}).get('declared_looks_only') else mode_rule+EVIDENCE_RULE+marker+CHARACTER_ALIAS_RULE)
    request['catalog_task_instruction']+=' 已完成的规划条目使用definition_status=LOCKED。它只表示规划定义锁定，图片审核状态由工作台另行管理。'
    if request.get('catalog_batch_delivery')==BATCH_DELIVERY:
        request['catalog_task_instruction']+=delivery_rule+LOOK_EVIDENCE_RULE
        if not (request.get('catalog_coverage_repair') or {}).get('declared_looks_only'):
            request['catalog_task_instruction']+=SPEAKER_RULE
    elif unresolved_locations:
        request['catalog_task_instruction']+='逐项核对确可全部复用时，new_assets允许为空。'
    request['system']+='\n'+request['catalog_task_instruction']
    return request


def check_envelope(request,obj):
    if isinstance(obj,dict):
        from .catalog_contract import validate_frozen_status, without_catalog_placeholders
        obj, _ = without_catalog_placeholders(obj)
        validate_frozen_status(request,obj.get('new_assets'))
        validate_frozen_status(request,obj.get('asset_changes'))
    policy=request.get('catalog_task_contract') or {}
    if policy.get('id')!=CONTRACT or policy['mode']=='repair':return
    if not isinstance(obj,dict):return  # Wire decoder reports structural details.
    assets,updates=obj.get('new_assets'),obj.get('existing_updates')
    # A delta receipt without required additions is diagnosed by the shared
    # source-coverage pass, keeping valid updates and reporting exact omissions.
    if policy['mode']=='initial' and isinstance(assets,list) and len(assets)<policy['minimum_new_assets']:
        raise CatalogValidationError('empty_catalog',[{'code':'EMPTY_CATALOG',
            'message':'模型返回空资产目录，未完成整剧规划；原回执保留，需检查请求和接口响应。'}])
    if policy['mode']=='initial' and isinstance(updates,list) and updates:
        raise CatalogValidationError('invalid_reference',[{'code':'INITIAL_UPDATES_NOT_EMPTY',
            'message':'初次规划没有既有资产，existing_updates必须为空；新资产范围应写在对应资产中。'}])
    if (policy['mode']=='delta' and isinstance(assets,list) and not assets
            and policy['minimum_new_assets'] and request.get('catalog_location_authority_contract')):
        targets=_locations_without_reuse(request['payload'])
        if targets:
            raise CatalogValidationError('coverage_gap',[{**row,'message':row['source_name']
                +'：原稿地点没有可授权复用的旧编号，本批未交新增资产'} for row in targets],'retry_batch')


def check_candidate(candidate,sources,*,require_closed=True,normalize_evidence=True):
    """Normalize exact identifiers, then collect structural issues in one pass."""
    from .catalog_evidence import normalize_catalog_evidence
    fixed,audit,unresolved=(normalize_catalog_evidence(candidate,sources) if normalize_evidence else (copy_data(candidate),[],[]))
    if unresolved:
        from .catalog_evidence import reference_issues
        raise CatalogValidationError('invalid_evidence', reference_issues(unresolved, sources), 'targeted_repair')
    # Asset selection and semantic completeness belong to the generating model.
    # Kept argument for callers of the former closure check; never derive gaps
    # from names, dialogue labels, headings or costume counts here.
    return fixed,audit


def failure_details(exc):
    if isinstance(exc,json.JSONDecodeError):
        return {'category':'invalid_json','issues':[{'code':'INVALID_JSON','message':str(exc)}],
                'next_action':'inspect_request'}
    if isinstance(exc,CatalogValidationError):
        return {'category':exc.category,'issues':copy_data(exc.issues),'next_action':exc.next_action}
    return {'category':'contract_conflict','issues':[{'code':'CATALOG_CONTRACT_CONFLICT','message':str(exc)}],
            'next_action':'inspect_request'}


def failure_message(details):
    label={'invalid_json':'模型返回的 JSON 不完整或无法解析','empty_catalog':'模型未生成资产目录','coverage_gap':'资产目录存在缺项',
        'invalid_evidence':'资产证据引用需修复','evidence_repair_failed':'证据补修未通过',
        'visual_marker_conflict':'人物参考图标记冲突','visual_marker_repair_failed':'人物参考图标记补修未通过','invalid_reference':'资产引用关系不一致',
        'catalog_candidate_conflict':'资产目录候选待确认',
        'contract_conflict':'资产目录规则或输出不一致'}.get(details['category'],'资产目录检查未通过')
    return label+'：'+'；'.join(row['message'] for row in details['issues'])


def repair_allowed(job):
    details=job.get('catalog_validation')
    return details is None or details.get('next_action')=='targeted_repair'
