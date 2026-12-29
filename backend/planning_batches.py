"""Pure helpers for staging version-bound episode relationship batches.

This module does not send requests or publish partial data.
"""
import json
import re
from .native import digest
from .planning import (SCENE_PROP_CONTRACT, assemble_location_refs, available_scene_prop_ids,
                       expand_source_spans, field_guide, normalize_relationship_entries, validate_scene_prop_refs)
from .snapshot_copy import copy_data
from .text_rules import CATALOG_ASSET_RULES, RELATIONSHIP_RULES
from .input_budget import input_budget, input_cost, known_input, prefix_end, request_cost

# Single asset-planning instruction; directing and video instructions belong to
# later tasks and are intentionally not included in this request.


def relationship_reconcile_hints(staging, episode_ids):
    """Project existing scenes for the model without inferring missing assets."""
    wanted=set(episode_ids); hints=[]
    fields=('scene_id','place','source_end_id','source_paragraph_ids','people','location_refs','prop_refs','location_evidence')
    for batch in staging.get('batches',[]):
        for eid,entry in (batch.get('relationships') or {}).get('episodes',{}).items():
            from .planning_followup import unique_hints
            unresolved=unique_hints(entry.get('unresolved')) if isinstance(entry,dict) else None
            if eid not in wanted or not unresolved:continue
            scenes=[scene for scene in entry.get('scenes',[]) if isinstance(scene,dict)]
            ordered=list(dict.fromkeys(ref for scene in scenes for ref in scene.get('source_paragraph_ids',[]) if isinstance(ref,str)))
            from .source_evidence_refs import local_evidence_ids
            ids=set();unmapped=False
            for hint in unresolved:
                if not isinstance(hint,dict):continue
                refs=hint.get('source_evidence_ids') or []
                matched_ids=local_evidence_ids(refs,eid,ordered)
                if not refs or any(not local_evidence_ids([ref],eid,ordered) for ref in refs):unmapped=True
                ids.update(matched_ids)
            matching=[scene for scene in scenes if ids.intersection(scene.get('source_paragraph_ids') or [])]
            covered={ref for scene in matching for ref in (scene.get('source_paragraph_ids') or [])}
            if unmapped or not ids.issubset(covered):matching=[]
            # If evidence is absent or outside the stored scene spans, expose
            # the episode's scene summaries as context; never guess a match.
            selected=matching if matching else scenes
            hints.append({'episode_id':eid,'unresolved':copy_data(unresolved),
                          'source_linked_scenes':[{k:copy_data(scene.get(k)) for k in fields
                                                   if k not in ('prop_refs','location_evidence') or k in scene} for scene in selected],
                          'scene_context_scope':'matched' if matching else 'episode'})
    return hints


RELATIONSHIP_WIRE_CONTRACT = 2

_RELATIONSHIP_IDENTITY_FIELDS = (
    'source_name', 'aliases', 'identity_rules', 'identity_scope', 'form_identity', 'entity_kind',
    'visual_form', 'representation', 'role_tier', 'lead_role', 'visual_reference_required',
    'visual_presence', 'visual_scope', 'group_visual_policy', 'crowd_reference',
    'group_vehicle_asset_policy', 'continuity_image_required',
)
_RELATIONSHIP_MATCH_FIELDS = {
    'LOOK': ('character_name', 'look_slot', 'wardrobe_base', 'color', 'condition', 'phase_usage',
             'visual_age', 'visual_stage', 'daily_story_stage', 'daily_phase_start_episode',
             'identity_reference_mode', 'source_notes'),
    'LOCATION': ('source_space_mode', 'physical_states'),
    'PROP': ('physical_states', 'independent_image_required'),
}


def relationship_catalog(assets, prop_ids=None):
    """Send binding facts from the frozen catalog. Rendering uses the full assets."""
    from .assets import definition
    allowed_props = set(available_scene_prop_ids(assets) if prop_ids is None else prop_ids)
    catalog = []
    for asset in assets:
        typ = asset['asset_type']
        if typ == 'PROP' and asset['asset_id'] not in allowed_props:
            continue
        row = {key: asset[key] for key in ('asset_id', 'asset_type', 'name', 'parent_asset_id', 'scope')
               if key in asset}
        if asset.get('definition_status') not in (None, 'LOCKED'):
            row['definition_status'] = asset['definition_status']
        details = definition(asset) if asset.get('definition') is not None else {}
        fields = (*_RELATIONSHIP_IDENTITY_FIELDS, *_RELATIONSHIP_MATCH_FIELDS.get(typ, ()))
        match = {key: details[key] for key in fields if key in details}
        summary = details.get('description') or asset.get('description')
        if summary and summary != row.get('name'):
            row['description'] = summary
        usage = details.get('usage_rules')
        if isinstance(usage, dict):
            scope = {key: value for key, value in usage.items() if key != 'evidence_paragraph_ids'}
            if scope:
                match['usage_rules'] = scope
        setting = details.get('setting_context')
        if isinstance(setting, dict):
            setting = {key: value for key, value in setting.items() if key != 'evidence_paragraph_ids'}
            if setting and typ in ('LOOK', 'LOCATION', 'PROP'):
                match['setting_context'] = setting
        if match:
            row['definition'] = match
        catalog.append(row)
    return copy_data(catalog)


def prior_catalog_reconciliations(db, project_id, draft_version, episode_ids):
    """Project recent completed attempts for the same frozen draft and episodes."""
    from .response_json import decode_response
    wanted=set(episode_ids);history=[]
    rows=db.execute("SELECT json_extract(document,'$.batch_episode_ids'),json_extract(document,'$.raw') "
        "FROM jobs WHERE project_id=? AND kind='plan_catalog' AND status='SUCCEEDED' "
        "AND json_extract(document,'$.published')=1 AND json_extract(document,'$.catalog_reconcile')=1 "
        "AND json_extract(document,'$.input_snapshot.draft.confirmed_version')=? "
        "ORDER BY json_extract(document,'$.created_at') DESC,id DESC LIMIT 12",(project_id,draft_version)).fetchall()
    for episode_json,raw in rows:
        try:
            episodes=json.loads(episode_json or '[]');obj,_=decode_response(raw)
        except (ValueError,TypeError):continue
        relevant=sorted(wanted.intersection(episodes)) if isinstance(episodes,list) else []
        if not relevant or not isinstance(obj,dict):continue
        new=obj.get('new_assets') or [];updates=obj.get('existing_updates') or []
        history.append({'episode_ids':relevant,
            'new_look_ids':[a.get('asset_id') for a in new if isinstance(a,dict) and a.get('asset_type')=='LOOK' and isinstance(a.get('asset_id'),str)],
            'updated_asset_ids':[a.get('asset_id') for a in updates if isinstance(a,dict) and isinstance(a.get('asset_id'),str)]})
        if len(history)==2:break
    return list(reversed(history))


def prior_relationship_issues(db, project_id, draft_version, episode_ids):
    """Return only technical failures from previously recovered episode batches."""
    wanted=set(episode_ids);result=[];seen=set()
    rows=db.execute("SELECT json_extract(document,'$.technical.relationship_coverage.issues') "
        "FROM jobs WHERE project_id=? AND kind='plan_rel_batch' AND status='SUCCEEDED' "
        "AND json_extract(document,'$.published')=1 "
        "AND json_extract(document,'$.input_snapshot.draft.confirmed_version')=? "
        "AND json_extract(document,'$.technical.relationship_coverage.issues') IS NOT NULL "
        "ORDER BY json_extract(document,'$.created_at') DESC,id DESC LIMIT 20",(project_id,draft_version)).fetchall()
    for row in rows:
        try:issues=json.loads(row[0] or '[]')
        except (ValueError,TypeError):continue
        if not isinstance(issues,list):continue
        for issue in issues:
            if not isinstance(issue,dict) or issue.get('episode_id') not in wanted:continue
            eid=issue['episode_id']
            if eid in seen:continue
            result.append({'episode_id':eid,'code':str(issue.get('code') or ''),
                           'detail':str(issue.get('detail') or '')[:1000]});seen.add(eid)
    return result


_GLOBAL_FIELDS = ('id','kind','speaker','text','uncertain')


def compact_global_context(sources):
    """Encode complete background blocks as rows; never truncate source facts."""
    fields=set(_GLOBAL_FIELDS);result=[]
    for source in sources:
        entry=copy_data(source);draft=entry.get('draft')
        blocks=draft.get('blocks') if isinstance(draft,dict) else None
        if isinstance(blocks,list) and set(draft)=={'blocks'} and all(isinstance(b,dict) and b.keys()==fields for b in blocks):
            entry['projection']='PARAGRAPH_COLUMN_ROWS_V1'
            entry['draft']={'block_fields':list(_GLOBAL_FIELDS),'block_rows':[[b[k] for k in _GLOBAL_FIELDS] for b in blocks]}
        result.append(entry)
    return result


def _attach_collective_turns(request,sources):
    from .source_content import collective_speech,collective_turns,_source_blocks
    blocks=_source_blocks(sources)
    confirmed=collective_speech([],blocks)
    if confirmed:
        request['payload']['collective_turns']=collective_turns(blocks,confirmed)
        request['system']+=('collective_turns按原文编号标明齐声的整句对白，保留一次共同发声，不拆给单人或新建同名单人。'
                            '有member_names时沿用原稿明确的成员，个人另有的独立对白仍分别归属，出镜依据本场动作。')
    return blocks,confirmed


def catalog_request(sources, existing_assets, analysis_materials='', global_context_sources=None, *,
                    context_capacity=None, preceding_source=None):
    from .catalog_wardrobe import BATCH_RULE, SCRIPT_WARDROBE, STAGED_WARDROBE
    guide=field_guide(base_wardrobe=True)
    guide={k:guide[k] for k in ('asset_record_fields','definition_examples_are_shapes_only')}
    from .catalog_contract import definition_fields
    guide['definition_fields']=definition_fields()
    from .catalog_scope_evidence import (LOCATION_ALIAS_RULE,LOCATION_SCOPE_RULE,LOCATION_AUTHORITY_ADDITIVE,catalog_reuse_scope,
                                         initial_location_authority,location_scope_targets)
    targets=location_scope_targets(existing_assets,sources)
    authority=initial_location_authority(existing_assets,sources,targets,new_associations_only=True)
    catalog_index,writable_ids=catalog_reuse_scope(existing_assets,sources,targets)
    proposed=set(writable_ids)
    writable=set(authority)|{row['asset_id'] for row in catalog_index
                             if row['asset_type']!='LOCATION' and row['asset_id'] in proposed}
    writable_ids=sorted(writable)
    existing_index=[row for row in catalog_index if row['asset_id'] in writable]
    reserve=[row for row in catalog_index if row['asset_id'] not in writable]
    request={'system':('根据本批正式确认稿增量建立统一全剧资产身份和唯一设计。现有目录中的身份和锁定设计不可修改。'
        '本阶段交付资产编号、名称、归属关系、必要设计和适用集数，每项只保留必要出处。逐场出镜、画外、位置及换装由后续场次关系填写。'
        + CATALOG_ASSET_RULES + BATCH_RULE +
        '覆盖剧本中需要的人物、造型、地点与关键道具，注明使用范围和来源。所有evidence及evidence_paragraph_ids中的段落引用都写为集号:段落号，例如EP001:P000001；不得仅写段落号，因为各集段落编号可能重复。只返回一个合法的JSON对象。'
        '没有旧资产更新时existing_updates可以为空。'
        'existing_updates的非地点条目填写asset_id及Schema允许的增补字段。'
        '本批每个已出现的既有道具都需逐集核对；只要确认稿有使用或明确展示，就在existing_updates追加该集及证据，即使该道具此前已登记或尚未决定是否独立出图。新道具在new_assets各项的definition.usage_rules.episode_ids中列齐本批所有出现集，不只填首次出现的集数。'
        'new_assets 只放新增资产；existing_updates 只放已有资产新增的适用范围和证据，不要返回或重写旧资产的名称、身份、设计和描述。'
        '本次new_assets中的编号不能出现在existing_updates，也不得复用任何现有或保留编号。新增资产的适用集数和证据写入该条目的definition.usage_rules及evidence；同一个旧编号的新增范围合并为一条。'
        '回忆、受伤或场景变化本身不修改造型目录。已锁定的造型按原稿确立的相同穿着记录范围。'
        '新增前逐项比对已有资产的名称、归属、位置和剧情证据：同一人物的同一年龄身份或同一物理地点沿用已有ID，仅更新范围。名称相同但剧情明确属于不同人物或不同物理地点时保留独立ID，并用所属家庭或位置区分名称。'
        '同一空间的舞台、壁炉前和门边均为局部。独立房间或外观显著变化的场景另立。'
        '先通读所提供原稿，由你判断身份、年龄和剧情阶段，区分童年、成年与回忆画面，落实本批所需的基础外观；每套LOOK只含一套服装。原稿剧情、动作和对白保持不变。'
        '核对已有身份的新集数和场次证据已追加，所有新造型的归属人物已经在已有目录或本批新增资产中；道具保留候选，待全剧统一排序。'
        '资产字段遵循 field_guide，不返回场次关系、图片提示词或原稿正文。'
        '按本批原稿先完成new_assets中尚未登记的实际说话人、评估所需造型和新地点，再核对existing_updates。'
        '旧资产列表是复用索引，只对确有本批新出处的条目增加范围；同一单地点场标题只用于一个匹配的地点编号。'),
        'payload':{'task':'plan_catalog','confirmed_sources':copy_data(sources),'existing_assets':existing_index,
                   'writable_existing_asset_ids':writable_ids,'location_scope_targets':targets,
                   'analysis_materials':analysis_materials,'field_guide':guide},'response_format':{'type':'json_object'}}
    request['script_wardrobe_policy']=SCRIPT_WARDROBE
    request['catalog_wardrobe_stages']=STAGED_WARDROBE
    if reserve:
        request['payload']['reserved_asset_ids']=[row['asset_id'] for row in reserve]
        identities=[]
        for row in reserve:
            if row['asset_type'] not in ('CHARACTER','LOCATION'):
                continue
            definition=row.get('definition') or {}
            aliases=definition.get('aliases')
            aliases=aliases if isinstance(aliases,list) else [aliases]
            names=list(dict.fromkeys(name for name in (row.get('name'),definition.get('source_name'),*aliases)
                                     if isinstance(name,str) and name))
            identities.append([row['asset_id'],row['asset_type'],names])
        if identities:request['payload']['read_only_identity_index']=identities
        request['system']+='reserved_asset_ids是仍占用的目录编号。read_only_identity_index每行是编号、类型、已有名称，仅供防止重复建档；只对writable_existing_asset_ids列出的编号提出范围更新。'
    request['catalog_system_screen_policy']=True
    request['payload']['zz_catalog_contract']={'target_episode_ids':[s['episode_id'] for s in sources],
        'instruction':'只规划target_episode_ids中的资产与范围，其他全剧背景只用于判断身份与设计。'}
    from .source_content import speaker_source_index
    blocks,collective=_attach_collective_turns(request,sources)
    speaker_sources = speaker_source_index(sources,blocks=blocks,collective=collective)
    if speaker_sources:
        request['payload']['speaker_source_index'] = speaker_sources
        request['system'] += 'speaker_source_index列出本批个人发声标签及每集首个对应段落，仅供定位，不代表合并身份或已出镜。逐人核对原稿，分别处理甲乙等有独立台词的成员；动作人物、群像仍从原稿判断。同名身份并存时，按原文将每句对白编号归给实际发言人，画外音也适用。新人物在new_assets、可增补的既有人物在existing_updates中填写人物的evidence。仅在屏幕中出现不代表本人发声。无需复述索引。'
    if global_context_sources:
        background_rule=('全剧背景global_context_sources仅供判断全剧身份、主配角和已经确定的整体剧情；本次new_assets与适用范围只依据confirmed_sources本批实际需要，不要将背景集数当作本批已处理。仅在背景集数出现且本批没有出现的资产，不要提前建立；本批输出的集数与证据只使用confirmed_sources中的实际集数。'
                         '全剧背景中draft.block_rows的列名统一见global_context_schema.block_fields，依次为段落编号、类型、说话人、原文、待定标志；每行保存一个完整段落，仅改变传输格式，不删减原文。若某集另有projection或block_fields，则以该集自身格式为准。')
        request['system']+=background_rule
        context=compact_global_context(global_context_sources)
        fields=list(_GLOBAL_FIELDS)
        for entry in context:
            draft=entry.get('draft') if isinstance(entry,dict) else None
            if entry.get('projection')=='PARAGRAPH_COLUMN_ROWS_V1' and isinstance(draft,dict) and draft.get('block_fields')==fields:
                entry.pop('projection')
                draft.pop('block_fields')
        request['payload']['global_context_schema']={'projection':'PARAGRAPH_COLUMN_ROWS_V1','block_fields':fields}
        request['payload']['global_context_sources']=context
    period_instruction = ('依据确认稿明确的背景与相关剧情，为需要出图的造型、地点和道具保留来源支持的时代和文化环境；人物服饰、护卫制服、建筑和物件须与其相符。'
        '对各新增LOOK、LOCATION、PROP，如剧情足以确定适用的宽泛时代环境，在definition.setting_context保存一个包含description和evidence_paragraph_ids的对象；'
        'description只写原文明示或剧情明确支持的宽泛环境和相关视觉特征，evidence_paragraph_ids列出处，例如EP001:P000001。'
        '只有原文明示具体朝代、年代或地区时才写具体名称；未明示不得推断或编造朝代，不能把影视风格、角色头衔单独当作某朝代证据。'
        '如证据不足则不写setting_context，不凭空补充。闪回、穿越或跨时代要按该资产实际出现的场景分别确定，不把全剧单一时代强加给不同时期。'
        '这只是补充已确定设计的背景，不改已锁定资产、对白、剧情或服装。')
    request['system'] += period_instruction
    request['catalog_visual_presence_required'] = True
    request['catalog_source_review_policy'] = True
    request['source_content_contract'] = 1
    request['catalog_business_system'] = request['system']
    from .catalog_contract import (COMPACT_CONTRACT,COMPACT_INSTRUCTIONS,COMPACT_SCHEMA,SCOPE_FIELDS,
                                    authorized_location_update_schema,scope_schema)
    request['system'] += COMPACT_INSTRUCTIONS
    request['system'] += ('只在需要同一张图保持连续的普通CHARACTER将definition.continuity_image_required设为true，'
                          '其他角色该字段用null。')
    request['system'] += ('同一人物的童年和成年身份使用同一form_identity，分别设visual_form为child和adult；不得仅凭姓名相似推断。'
        'Q版独立人物使用representation=chibi，必要时填写source_character_ref；Q版不表示幼年。')
    from .catalog_continuation import BATCH_POLICY
    request['catalog_batch_policy'] = BATCH_POLICY
    request['system'] += ('\n每项用最短的可辨认设计：CHARACTER保留身份、必要别名与稳定外貌，LOOK保留一套衣装的关键款式与剧情状态，'
        'LOCATION写固定布局与区别特征，PROP写可辨认外观及剧情用途。description简述身份或用途；关键设计写入definition对应字段，说明通常一句即可。'
        '不重述原稿、拍摄指令、人物小传或同一设计；无额外事实的source_notes和_extra_fields保持空。'
        '同一证据只放最对应的字段，每个适用范围仅记录定位所需的代表性出处，保留明确换装和状态变化的必要证据。'
        '简写保留必要资产、归属和完整适用范围。')
    request['catalog_wire_contract'] = COMPACT_CONTRACT
    request['catalog_location_scope_contract'] = 1
    request['catalog_location_authority_contract'] = LOCATION_AUTHORITY_ADDITIVE
    request['catalog_room_review_contract'] = 1
    request['payload']['location_write_evidence']=authority
    request['catalog_speaker_scope_contract'] = 1
    request['catalog_update_scope_contract'] = 1
    if existing_assets:
        request['system']+='existing_assets是已冻结资产的复用索引。仅writable_existing_asset_ids可在existing_updates增补，需有本批原文出处，每个编号汇总一次。'
    from .source_content import catalog_gaps
    if existing_assets:
        from .relationship_identity_scope import attach_speaker_context
        attach_speaker_context(request,existing_assets,sources)
    continuing=[]
    if preceding_source and sources and existing_assets:
        from .relationship_identity_scope import adjacent_turns
        continuing=adjacent_turns(existing_assets,preceding_source,sources[0],writable)
        if continuing:
            request['payload']['continuing_speakers']=continuing
            request['system']+=('continuing_speakers按原文编号标明相邻集同场接话。工作台会保留原身份的接话依据，无需重复提交。'
                                '原稿明确换人时按本句编号另行归属，接任者不回溯替换前任。')
    obligations=catalog_gaps(existing_assets,sources,blocks=blocks,crowd_speech=collective,
                             continuing={r['source_ref'] for r in continuing})
    if obligations:
        request['payload']['source_asset_targets']=[
            {k:row[k] for k in ('code','source_name','source_evidence_ids','speaker_scope') if k in row}
            for row in obligations]
    request['response_format'] = {'type':'json_schema','json_schema':{'name':'r52_catalog_compact_v2','strict':True,
                                                                  'schema':copy_data(COMPACT_SCHEMA)}}
    envelope=request['response_format']['json_schema']['schema']
    envelope['properties']={key:envelope['properties'][key] for key in ('new_assets','existing_updates')}
    envelope['required']=list(envelope['properties'])
    updates=envelope['properties']['existing_updates']
    other_ids=[a['asset_id'] for a in existing_assets if a.get('asset_type')!='LOCATION' and a['asset_id'] in writable]
    regular=scope_schema(*SCOPE_FIELDS,compact=True)
    options=[]
    if other_ids:
        regular['properties']['asset_id']={'type':'string','enum':other_ids}
        options.append(regular)
    if targets and not existing_assets:
        request['system']+='按location_scope_targets核对全部原稿场标题，同一物理空间的不同称谓在该地点记录中列明别名。'
    if targets and existing_assets:
        request['system']+=('逐项核对location_scope_targets中的本批场标题；同一物理地点可合并多个集数。'
            'reusable_asset_ids为空只表示未确认旧编号，不代表需要另一套场景。按原稿区分同地点局部与独立地点；'
            '新出现的同地点称谓用带原文证据的候选别名交付，不得写进无许可的旧编号；'
            '原地点与外观已经改变的独立状态不得用无关旧资产覆盖。'
            'room_review_asset_ids只是同一建筑同类房间或墙边的候选，逐项查看原稿；确认是同一空间才用其旧编号并写本条证据，'
            '若明确是不同空间则新增，不因相近名称直接复用。')
    if len({ref for row in targets for ref in row['source_evidence_ids']}) < sum(len(row['source_evidence_ids']) for row in targets):
        request['system']+='不同地点可共享同一个场标题编号。并列场标题分别沿用各地点资产，同一地点的多条出处合并，不为组合标题另建场景。'
    if authority:
        options.append(authorized_location_update_schema(authority)['items'])
        request['system']+='existing_updates中的地点条目遵循以下规则。'+LOCATION_SCOPE_RULE
    if existing_assets:
        request['system']+='先填完整的new_assets再列existing_updates。'
    updates['items']={'anyOf':options} if len(options)>1 else options[0] if options else regular
    request['system']+=LOCATION_ALIAS_RULE+'合声保留原身份与对白，不为临时共同发言创建组合身份。'
    from .catalog_review import attach_review
    attach_review(request, existing_assets, sources)
    from .catalog_ownership import attach as attach_ownership
    attach_ownership(request,existing_assets)
    from .catalog_prop_review import brief as brief_props
    brief_props(request,existing_assets,sources)
    from .catalog_task_contract import attach
    attach(request)
    if request['catalog_task_contract']['mode']=='delta' and request['payload'].get('writable_existing_asset_ids'):
        from .catalog_update_slots import VERSION as UPDATE_SLOTS
        request['catalog_update_slots']=UPDATE_SLOTS
    if (global_context_sources and context_capacity is not None
            and input_cost(request,context_capacity)>input_budget(context_capacity)):
        # Measure the complete request. Only the optional background and its
        # two instruction copies differ. A source-derived prefix must stay intact.
        for key in ('system','catalog_business_system'):
            before, _, after=request[key].rpartition(background_rule)
            request[key]=before+after
        del request['payload']['global_context_schema'],request['payload']['global_context_sources']
    return request


def _fixed_group_fields(definition):
    from group_vehicle_asset_policy import KEY, POLICY

    return [field for field, marked in (
        ('entity_kind', definition.get('entity_kind') == 'FIXED_GROUP'),
        (KEY, definition.get(KEY) == POLICY),
        ('group_visual_policy', definition.get('group_visual_policy') is not None),
    ) if marked]


def catalog_group_issues(catalog):
    """Describe conflicting or incomplete classifications without inferring members."""
    from .assets import definition
    from group_vehicle_asset_policy import group_look
    from storyboard_group_visual_refs import directory

    by_id = {asset.get('asset_id'):asset for asset in catalog if isinstance(asset, dict)}
    issues = []
    for look in by_id.values():
        if look.get('asset_type') != 'LOOK' or not isinstance(look.get('parent_asset_id'), str):
            continue
        owner = by_id.get(look['parent_asset_id'])
        ids = {'asset_id':look.get('asset_id'), 'owner_id':look['parent_asset_id']}
        try:
            ld = definition(look)
        except ValueError:
            issues.append({**ids, 'code':'INVALID_GROUP_DEFINITION', 'message':'造型的 definition 不是有效 JSON 对象。'})
            continue
        try:
            od = definition(owner) if owner else {}
        except ValueError:
            od = {}
        if not (_fixed_group_fields(ld) or _fixed_group_fields(od)):
            continue
        if ld.get('crowd_reference') is True or od.get('crowd_reference') is True:
            issues.append({**ids, 'code':'CONFLICTING_GROUP_CLASSIFICATION',
                'message':'同一归属人物及造型同时标记固定群组和匿名群像。请依据原稿保留一种分类，保持原编号和设计。'})
            continue
        try:
            pair = [owner, look] if owner else [look]
            valid = group_look(look) and bool(directory(pair))
        except (ValueError, KeyError, TypeError):
            valid = False
        if not valid:
            issues.append({**ids, 'code':'INCOMPLETE_FIXED_GROUP',
                'message':'固定群组缺少完整、逐项明确的冻结成员。请按原稿补全真实成员，或在原稿支持匿名群像时改用 crowd_reference:true；不要猜测人数或成员。'})
    return issues


def _group_classification_message(issues):
    return '资产目录群像分类待修：' + '；'.join(
        f"{row['asset_id']} → {row['owner_id']}（{row['message']}）" for row in issues)


def normalize_anonymous_crowds(existing, response):
    """Normalize explicit anonymous classification on one new owner/LOOK pair."""
    result=copy_data(response); rows=result.get('new_assets') if isinstance(result,dict) else None
    if not isinstance(rows,list):return result,[]
    ids=[a.get('asset_id') for a in rows if isinstance(a,dict)]
    if len(ids)!=len(rows) or any(not isinstance(x,str) or not x for x in ids) or len(set(ids))!=len(ids):return result,[]
    prior={a.get('asset_id') for a in existing if isinstance(a,dict)};audits=[]
    for owner in rows:
        if owner.get('asset_type')!='CHARACTER' or owner.get('asset_id') in prior:continue
        children=[a for a in rows if a.get('asset_type')=='LOOK' and a.get('parent_asset_id')==owner['asset_id']]
        if len(children)!=1 or children[0].get('asset_id') in prior:continue
        look=children[0]; od=owner.get('definition');ld=look.get('definition')
        if not isinstance(od,dict) or not isinstance(ld,dict):continue
        left=od.get('crowd_reference');right=ld.get('crowd_reference')
        if not (left is True or right is True):
            continue
        if ('crowd_reference' in od and left is not True) or ('crowd_reference' in ld and right is not True):
            continue
        definitions = (('owner', od), ('look', ld))
        markers = {side:_fixed_group_fields(value) for side,value in definitions}
        if any(markers.values()):
            # Empty placeholders can be removed only when neither side claims
            # any actual fixed member or a positive headcount.
            groups = [value.get('group_visual_policy') for _,value in definitions]
            if any(group is not None and (
                    not isinstance(group, dict) or group.get('members') not in (None, [])
                    or not (group.get('member_count') is None
                            or type(group['member_count']) is int and group['member_count'] == 0))
                    for group in groups):
                continue
            removed = {side:{field:value.pop(field) for field in markers[side]}
                       for side,value in definitions if markers[side]}
            audits.append({'kind':'anonymous_crowd_fixed_marker_cleanup', 'owner_id':owner['asset_id'],
                           'look_id':look['asset_id'], 'removed_fields':removed})
        for side,value in definitions:
            if 'crowd_reference' not in value:
                value['crowd_reference'] = True
                audits.append({'kind':'anonymous_crowd_flag_projection', 'owner_id':owner['asset_id'],
                               'look_id':look['asset_id'], 'added_to':side})
    return result,audits


def normalize_fixed_group_owners(existing, response):
    """Normalize only self-contained newly returned fixed-group representations.

    The response remains available verbatim in the job receipt. This projection
    keeps every member and both literal constraint texts; it never changes an
    existing locked asset or infers names, members, appearances or dialogue.
    """
    result=copy_data(response);rows=result.get('new_assets') if isinstance(result,dict) else None
    if not isinstance(rows,list):return result,[]
    ids=[a.get('asset_id') for a in rows if isinstance(a,dict)]
    if len(ids)!=len(rows) or any(not isinstance(aid,str) or not aid for aid in ids) or len(ids)!=len(set(ids)):return result,[]
    prior_ids={a.get('asset_id') for a in existing if isinstance(a,dict)}
    audits=[]
    for owner in rows:
        if not isinstance(owner,dict) or owner.get('asset_type')!='GROUP' or owner.get('asset_id') in prior_ids:continue
        owner_id=owner.get('asset_id');children=[a for a in rows if isinstance(a,dict) and a.get('asset_type')=='LOOK' and a.get('parent_asset_id')==owner_id]
        if len(children)!=1:continue
        look=children[0];od=owner.get('definition');ld=look.get('definition')
        if not isinstance(od,dict) or not isinstance(ld,dict):continue
        if od.get('entity_kind') not in (None,'FIXED_GROUP') or od.get('role_tier') not in (None,'ORDINARY'):continue
        og=od.get('group_visual_policy');lg=ld.get('group_visual_policy')
        if not isinstance(og,dict) or not isinstance(lg,dict):continue
        policy='FIXED_GROUP_AND_VEHICLE_LOCATION_V1'
        if (ld.get('group_vehicle_asset_policy')!=policy or lg.get('only_group_reference') is not True
            or any(og.get(k)!=lg.get(k) for k in ('policy','group_key','name','member_count'))
            or og.get('policy')!=policy or not isinstance(og.get('group_key'),str) or not og['group_key']
            or type(og.get('member_count')) is not int or og['member_count']<2):continue
        om=og.get('members');lm=lg.get('members')
        if not isinstance(om,list) or not isinstance(lm,list) or len(om)!=og['member_count'] or len(lm)!=len(om):continue
        if any(not isinstance(m,dict) or not isinstance(m.get('member_key'),str) or not m['member_key'] for m in om+lm):continue
        lmap={m['member_key']:m for m in lm}
        if len(lmap)!=len(lm) or len({m['member_key'] for m in om})!=len(om) or set(lmap)!={m['member_key'] for m in om}:continue
        combined=[];changes=[];valid=True
        for member in om:
            peer=lmap[member['member_key']]
            if {k:v for k,v in member.items() if k!='source_constraints'}!={k:v for k,v in peer.items() if k!='source_constraints'}:
                valid=False;break
            left=member.get('source_constraints','');right=peer.get('source_constraints','')
            if not isinstance(left,str) or not isinstance(right,str):valid=False;break
            merged=copy_data(member)
            if left!=right:
                merged['source_constraints']='\n'.join(dict.fromkeys(x for x in (left,right) if x))
                changes.append({'member_key':member['member_key'],'owner_text':left,'look_text':right})
            combined.append(merged)
        if not valid:continue
        owner['asset_type']='CHARACTER';od['entity_kind']='FIXED_GROUP'
        og['members']=copy_data(combined);lg['members']=copy_data(combined)
        audits.append({'kind':'fixed_group_owner_projection','owner_id':owner_id,'look_id':look.get('asset_id'),
                       'original_owner_type':'GROUP','member_constraint_sources':changes})
    return result,audits




def apply_catalog_delta(existing, response, *, enforce_visual_presence=False, coverage_sources=(), unified_contract=False):
    """Preserve existing definitions; apply only explicit additive scope fields."""
    if unified_contract:
        from .catalog_task_contract import check_candidate
        response,_=check_candidate(response,coverage_sources,require_closed=False)
    additions=response.get('new_assets');updates=response.get('existing_updates')
    if not isinstance(additions,list) or not isinstance(updates,list):
        raise ValueError('目录批次必须包含new_assets和existing_updates数组。')
    from .catalog_contract import SCOPE_FIELDS, normalize_scope_update
    result=copy_data(existing);by_id={a['asset_id']:a for a in result}
    evidence_blocks=None
    for update in updates:
        if not isinstance(update,dict):
            raise ValueError('已有资产更新只能包含编号及新增范围和证据。')
        aid=update.get('asset_id')
        if aid not in by_id:raise ValueError('已有资产更新引用了请求开始时不存在的编号：'+str(aid))
        update=normalize_scope_update(update,by_id[aid])
        # Existing IDs can repeat only as additive list updates; processing each
        # row unions their explicit values without changing identity or design.
        asset=by_id[aid]
        location_evidence=None
        if asset.get('asset_type')=='LOCATION' and (update.get('evidence') or update.get('evidence_paragraph_ids')):
            from .catalog_evidence import resolve_reference
            from .missing_look import _source_blocks, definition
            if evidence_blocks is None:evidence_blocks=_source_blocks(coverage_sources)
            usage=definition(asset).get('usage_rules') or {}
            range_evidence=usage.get('evidence_paragraph_ids') if isinstance(usage,dict) else None
            location_evidence=set()
            for refs in (asset.get('evidence'),range_evidence):
                if isinstance(refs,list):
                    location_evidence.update(resolve_reference(ref,evidence_blocks) or ref
                                             for ref in refs if isinstance(ref,str))
        for field in SCOPE_FIELDS:
            values=update.get(field,[])
            if not isinstance(values,list) or any(not isinstance(v,str) or not v for v in values):raise ValueError('新增范围或证据必须是字符串数组。')
            if location_evidence is not None and field in ('evidence','evidence_paragraph_ids'):
                fresh=[]
                for ref in values:
                    key=resolve_reference(ref,evidence_blocks) or ref
                    if key not in location_evidence:
                        location_evidence.add(key)
                        fresh.append(ref)
                values=fresh
            if not values:continue
            target=asset if field=='evidence' else asset.setdefault('definition',{}).setdefault('usage_rules',{})
            current=target.setdefault(field,[])
            if not isinstance(current,list):raise ValueError('已有范围字段不是数组。')
            current.extend(v for v in values if v not in current)
    for asset in additions:
        if not isinstance(asset,dict) or not isinstance(asset.get('asset_id'),str) or not asset['asset_id']:
            raise ValueError('新增资产编号缺失。')
        if asset['asset_id'] in by_id:
            raise ValueError('新增资产编号重复：'+asset['asset_id'])
        added=copy_data(asset)
        if added.get('asset_type')=='LOOK' and isinstance(added.get('definition'),dict):
            from .outfit_policy import BASE_CONTEXT
            added['definition'].pop(BASE_CONTEXT,None)
        by_id[added['asset_id']]=added
        result.append(added)
    if not result:raise ValueError('全剧资产目录为空。')
    for a in result:
        if a.get('asset_type')=='LOOK' and by_id.get(a.get('parent_asset_id'),{}).get('asset_type')!='CHARACTER':
            parent=a.get('parent_asset_id');actual=by_id.get(parent,{}).get('asset_type') or '不存在'
            raise ValueError('造型归属人物无效：'+str(a.get('asset_id'))+' → '+str(parent)+'（实际类型：'+str(actual)+'，需要CHARACTER）。')
    freeze_catalog(result,[{'episode_id':'validation','locked_version':'validation'}])
    if unified_contract:
        from .catalog_task_contract import check_candidate
        # Only the delta is bounded by this request's sources. Retained assets
        # may legitimately cite earlier batches absent from the current input.
        result,_=check_candidate(result,coverage_sources,require_closed=False,normalize_evidence=False)
    if enforce_visual_presence:
        from .missing_look import catalog_coverage_issues
        from .catalog_task_contract import CatalogValidationError
        # Only enforce obligations declared in the new candidate. Do not
        # retroactively reopen already frozen legacy characters.
        gaps=catalog_coverage_issues(result,coverage_sources,look_only=True,
                                     target_ids={a['asset_id'] for a in additions})
        if gaps:
            for gap in gaps:gap['message']=gap['asset_id']+'：'+gap['message']
            raise CatalogValidationError('coverage_gap',gaps,'targeted_repair')
    return result


def legacy_catalog_delta(existing, response):
    """Extract additions from a retained old-protocol response, never adopt rewrites."""
    rows=response.get('assets')
    if not isinstance(rows,list):raise ValueError('历史回执缺少资产数组。')
    old={a['asset_id']:a for a in existing};new={};updates=[];additions=[]
    for row in rows:
        if not isinstance(row,dict) or not isinstance(row.get('asset_id'),str) or row['asset_id'] in new:
            raise ValueError('历史回执资产编号缺失或重复。')
        aid=row['asset_id'];new[aid]=row
        if aid not in old:additions.append(row);continue
        if any(row.get(k)!=old[aid].get(k) for k in ('asset_type','parent_asset_id','name')):
            raise ValueError('历史回执中的资产身份发生变化，需人工核对。')
        usage=row.get('definition',{}).get('usage_rules',{})
        if not isinstance(usage,dict):raise ValueError('历史回执适用范围格式无效。')
        update={'asset_id':aid,'evidence':row.get('evidence',[])}
        for key in ('episode_ids','evidence_paragraph_ids','phases'):update[key]=usage.get(key,[])
        updates.append(update)
    if not set(old).issubset(new):raise ValueError('历史回执缺少已确定的资产。')
    return {'new_assets':additions,'existing_updates':updates}


def compatible_catalog_delta(existing, response):
    """Recover an incremental receipt without accepting changes to old designs."""
    additions=response.get('new_assets');updates=response.get('existing_updates')
    if not isinstance(additions,list) or not isinstance(updates,list):
        raise ValueError('目录批次缺少增量数组。')
    old={a['asset_id']:a for a in existing};merged={};new_by_id={}
    allowed={'asset_id','asset_type','name','parent_asset_id','scope','description','definition','evidence','episode_ids','evidence_paragraph_ids','phases'}
    def absorb(row):
        if not isinstance(row,dict) or set(row)-allowed:raise ValueError('已有资产更新字段无法确认。')
        aid=row.get('asset_id');original=old.get(aid)
        if not original:raise ValueError('已有资产编号不存在。')
        for key in ('asset_type','name','parent_asset_id'):
            if key in row and row[key]!=original.get(key):raise ValueError('已有资产身份或归属发生变化。')
        definition=row.get('definition') or {}
        if not isinstance(definition,dict):raise ValueError('已有资产说明格式无效。')
        usage=definition.get('usage_rules') or {}
        if not isinstance(usage,dict):raise ValueError('已有资产适用范围格式无效。')
        target=merged.setdefault(aid,{'asset_id':aid})
        for key in ('evidence','episode_ids','evidence_paragraph_ids','phases'):
            sources=[row.get(key,[])] + ([usage.get(key,[])] if key!='evidence' else [])
            for values in sources:
                if not isinstance(values,list) or any(not isinstance(v,str) or not v for v in values):raise ValueError('新增范围或证据格式无效。')
                current=target.setdefault(key,[]);current.extend(v for v in values if v not in current)
    for row in updates:absorb(row)
    for row in additions:
        if not isinstance(row,dict) or not isinstance(row.get('asset_id'),str) or not row['asset_id']:raise ValueError('新增资产编号缺失。')
        aid=row['asset_id']
        if aid in old:absorb(row)
        elif aid in new_by_id:
            if row!=new_by_id[aid]:raise ValueError('新增资产编号重复且内容冲突：'+aid)
        else:new_by_id[aid]=copy_data(row)
    return {'new_assets':list(new_by_id.values()),'existing_updates':list(merged.values())}


def _relationship_review_bindings(frozen, sources):
    """Project confirmations tied to this draft and the still-current assets."""
    decisions=(frozen.get('coverage_review') or {}).get('decisions') or []
    if not decisions:return []
    versions=frozen.get('source_versions') or {}
    sources=[source for source in sources if source['episode_id'] in versions and
             source.get('locked_version')==versions[source['episode_id']]]
    if not sources:return []
    from .catalog_review import review_items, _asset_binding
    by_id={a['asset_id']:a for a in frozen['catalog']}
    accepted={row['review_id']:row for row in decisions if isinstance(row,dict) and row.get('review_id')}
    bindings=[]
    for item in review_items(sources):
        rid=item['review_id']
        if rid not in accepted:continue
        row=accepted[rid];episode=item['episode_ids'][0]
        ids=row.get('asset_ids')
        if not isinstance(ids,list) or any(a not in by_id for a in ids):continue
        if row.get('asset_bindings')!={a:_asset_binding(by_id[a]) for a in ids}:continue
        if row['resolution'] not in ('visual_person','voice_only','collective_voice','location'):continue
        bindings.append({'episode_id':episode,'source_scene_id':item['scene_id'],
                         'source_name':item['source_name'],'resolution':row['resolution'],
                         'asset_ids':row['asset_ids'],
                         'source_paragraph_ids':[ref.split(':',1)[1] for ref in item['source_evidence_ids']]})
    return bindings


def _apply_relationship_review_bindings(relationships, bindings, assets):
    """Keep anchor-matched conflicts in the normal, per-episode missing-reference path."""
    from .presence import presence_type
    from .source_evidence_refs import local_evidence_ids
    by_episode={}
    for row in bindings:by_episode.setdefault(row['episode_id'],[]).append(row)
    for episode,entry in relationships['episodes'].items():
        for scene in entry.get('scenes',[]):
            scene.pop('catalog_review_bindings',None)  # Only local validated bindings are authoritative.
            source_ids=set(scene['source_paragraph_ids'])
            matched=[]
            for row in by_episode.get(episode,[]):
                ids=source_ids.intersection(row['source_paragraph_ids'])
                if ids:
                    matched.append({**row,'source_paragraph_ids':[pid for pid in row['source_paragraph_ids'] if pid in ids]})
            if not matched:continue
            label=f'场次 {scene.get("scene_id")} 与已确认目录绑定不一致'
            people={}
            for person in scene.get('people',[]):people.setdefault(person['person_ref'],[]).append(person)
            visual_looks={}
            for row in matched:
                if row['resolution']!='visual_person':continue
                person=next(a for a in row['asset_ids'] if assets[a]['asset_type']=='CHARACTER')
                visual_looks.setdefault(person,set()).update(a for a in row['asset_ids'] if assets[a]['asset_type']=='LOOK')
            verified=[]
            for row in matched:
                mode=row['resolution']
                kind=None
                description=None
                target_ref=None
                if mode=='location':
                    if not set(row['asset_ids']).issubset(scene.get('location_refs',[])):
                        kind='MISSING_LOCATION'
                        target_ref=row.get('source_name') or label
                        description=f'{label}：原稿场标题 {row["source_scene_id"]} 对应已确认地点 {"、".join(row["asset_ids"])}。'
                elif mode in ('visual_person','voice_only'):
                    ident=next(a for a in row['asset_ids'] if assets[a]['asset_type']=='CHARACTER')
                    entries=people.get(ident,[])
                    person=entries[0] if len(entries)==1 else {}
                    refs=set(person.get('look_refs',[]))
                    visible=ident in visual_looks
                    if not person or presence_type(person)!=('visible' if visible else 'offscreen') or (not visible and refs):
                        kind='MISSING_CHARACTER'
                        target_ref=row.get('source_name') or label
                        description=f'{label}：原稿说话人 {row["source_name"]} 应按已确认方式绑定 {ident}。'
                    elif visible and not refs:
                        # The existing LOOK_REQUIRED validator handles empty selections,
                        # including the model's own unresolved evidence when supplied.
                        continue
                    elif visible and not refs.intersection(visual_looks[ident]):
                        kind='MISSING_LOOK'
                        target_ref=ident
                        description=f'{label}：{ident} 应使用已确认造型 {"、".join(sorted(visual_looks[ident]))}。'
                if kind is None:
                    verified.append({k:v for k,v in row.items() if k!='episode_id'})
                    continue
                unresolved=entry.setdefault('unresolved',[])
                paragraphs=scene['source_paragraph_ids']
                if not any(isinstance(hint,dict) and hint.get('kind')==kind and hint.get('target_ref')==target_ref and
                           source_ids.intersection(local_evidence_ids(hint.get('source_evidence_ids') or [],episode,paragraphs))
                           for hint in unresolved):
                    unresolved.append({'kind':kind,'target_ref':target_ref,'description':description,'source_evidence_ids':row['source_paragraph_ids']})
            if verified:scene['catalog_review_bindings']=verified


def relationships_request(frozen, sources, followups=None, previous_continuity=None):
    from .planning_followup import scene_patch_request,SCENE_PATCH_RULE
    from .daily_wardrobe_stages import defaults as daily_look_defaults
    sources,scene_patch=scene_patch_request(sources,followups)
    from .missing_look import look_options as issued_looks
    look_options=issued_looks(frozen['catalog'])
    from .store import FlowError

    from .catalog_scope_evidence import grounded_location_scopes
    from .missing_look import _source_blocks
    source_rows = _source_blocks(sources)
    catalog,scope_notes=grounded_location_scopes(frozen['catalog'],source_rows)
    if scope_notes:frozen={**frozen,'catalog':catalog}
    issues = catalog_group_issues(frozen['catalog'])
    if issues:
        raise FlowError('CATALOG_GROUP_CLASSIFICATION', _group_classification_message(issues),
                        422, {'issues':issues})
    requested_episodes={row.get('episode_id') for row in sources if isinstance(row,dict)}
    relevant_evidence=[]
    from .source_evidence_refs import source_block_index,expanded_refs
    source_index=source_block_index(sources)
    from .native import scene_header_hints
    heading_hints=[{'episode_id':source.get('episode_id'),**hint} for source in sources if isinstance(source,dict)
                   for hint in scene_header_hints((source.get('draft') or {}).get('blocks',[]))]
    # The importer already knows numbered scene headers. Supply the exact
    # predecessor IDs rather than asking the model to recalculate them.
    boundary_hints={}
    for source in sources:
        if source['episode_id'] in scene_patch:continue
        blocks=(source.get('draft') or {}).get('blocks',[])
        headers=[i for i,b in enumerate(blocks) if b.get('kind')=='scene']
        if len(headers)>1:
            boundary_hints[source['episode_id']]=[
                {'next_scene_header':blocks[i]['id'],'previous_scene_end':blocks[i-1]['id']}
                for i in headers[1:] if i>0]
    prop_ids = available_scene_prop_ids(frozen['catalog'])
    catalog_index = relationship_catalog(frozen['catalog'], prop_ids)
    catalog_ids = {asset['asset_id'] for asset in catalog_index}
    for asset in frozen['catalog']:
        if isinstance(asset,dict) and asset.get('asset_id') in catalog_ids:
            refs=asset.get('evidence') if isinstance(asset.get('evidence'),list) else []
            definition=asset.get('definition') or {}
            usage=definition.get('usage_rules') if isinstance(definition,dict) else {}
            usage_refs=usage.get('evidence_paragraph_ids') if isinstance(usage,dict) else []
            refs=refs+(usage_refs if isinstance(usage_refs,list) else [])
            refs=[ref for ref in expanded_refs(refs,source_index) if isinstance(ref,str) and ':' in ref and ref.split(':',1)[0] in requested_episodes]
            if refs:relevant_evidence.append({'asset_id':asset.get('asset_id'),'source_evidence_ids':refs})
    issued_names={a['asset_id']:a.get('name') for a in frozen['catalog'] if a.get('asset_type')=='LOOK'}
    look_options={person:[{'asset_id':aid,**({'name':issued_names[aid]} if issued_names.get(aid) else {})}
                          for aid in dict.fromkeys(ids)] for person,ids in look_options.items()}
    coverage_rule=(SCENE_PATCH_RULE if scene_patch else
        '每集覆盖全部段落，按原顺序连续分场，最后一场结束于最后输入段落。'
        '集结束标记、空行和排版标题纳入末场，不作为剧情。最后一场之后不追加总结场次。')
    request={'system':('逐场用本批正式确认稿填写关系。'+coverage_rule+
        '引用冻结目录中的人物、造型、地点和道具编号，按本场安排出镜、画外、位置和明确换装；身份、归属和设计沿用目录，不重新评估或复述。'
        'presence_rule仅补充本场尚未由编号或出场类型表达的出入画、遮蔽、画外来源或换装时机等必要信息；无补充事实时可填空字符串。'
        'source_scene_header_hints仅定位原稿中编号场标题，不凭提示增添剧情。source_scene_boundaries给出已识别的后续场标题和前场结束段号；完整场次规划时按这些明确场界拆分，允许在单一场内按真实空间或身份变化细分。定向返修继续沿用已经锁定的场界。'
        '只为本次应输出的场次填写source_end_id，按原文顺序严格递增且不得重复。原文明示真人与Q版身份范围变化时使用不重叠的原文边界，已有返修场界按指定范围保留。'
        '每个场次对象必须完整包含 scene_id、place、time_layer、return_to、source_end_id、source_evidence_ids、location_refs、location_evidence、prop_refs 和 people；source_end_id为必填，不能省略或用source_evidence_ids代替。'
        'prop_refs仅列本场原稿实际出现且需要独立参考图的已发行道具编号；核对归属和用途，不能因都是手机等同类物品而借用不属于该人物的独立道具。目录候选或其它场次沿用的同类道具不自动加入；独立参考图未选用时保留原文物件，不虚构编号。本场无须道具参考图时填空数组。'
        '同样称为宾客等群体不代表不同活动可以借用原来的服装。不要把只适用于宴会等特定场合的群像移到其他活动。'
        '逐场核对全部画内说话人。只有正在使用的一套特殊装时，look_refs只放该套编号，身份用person_ref，不附加日常装。'
        '每个实际拍摄的物理空间都需要LOCATION，即使只出现一次。没有对应编号时，继续输出场次并以MISSING_LOCATION记录本段画面与本集原文证据。独立闪回或梦境中实际拍摄了动作、未交代具体地点且没有本段可用编号时，也要为本段留下背景缺项；不猜地点，不沿用现实场景。'
        '场次place保留本场原稿明确的地点名称和归属，不能仅因目录名称就给原稿没有说明的地点添加建筑或所属方，名称相似本身不构成归属证据。catalog_source_evidence仅列本批资产的来源段落：已有LOCATION若以当前场次或来源段落为证据、且已按本处空间独立建立，就直接引用它；原稿未说明该地点与其他相似空间是否同一处时，不推断两者相同，也不因这一未知关系再次标记MISSING_LOCATION。仅当目录确实没有本处空间可用引用，或既有引用与明确原文冲突时才标记MISSING_LOCATION。'
        'source_end_id和source_evidence_ids必须逐字符复制本集输入的段落编号，保留字母、所有前导零及原有位数；不能缩写、猜测或引用其他集的编号。'
        'people 每项包含 person_ref、look_refs、location_refs、presence_type、presence_rule。presence_type仅用 visible（本场任意时刻出镜，包括由画外走入画内）、offscreen（整场只画外发声）、mentioned（整场只被提及）；presence_rule用中文说明。仅visible绑定本场LOOK；offscreen和mentioned的look_refs必须为空，mentioned也不分配location_refs。保持真实身份、对白、年龄造型和空间关系。'
        '远景、窗口内或仅短暂出镜的可辨认人物也属于visible，须按原文选择相应的现有LOOK，不能因镜头短或人物离镜头远省略。只有确实无合适LOOK时才以MISSING_LOOK标记并列明来源段落；不得为避开造型绑定改写出场类型。'
        'people中的person_ref必须引用catalog中asset_type为CHARACTER的人物身份ID，不能使用VOICE、LOOK、GROUP或LOCATION编号。同一人物跨年龄身份保持关联，不跨年龄借用造型或声音。身份揭示前只表现原稿允许显示的形象，不在画面或对白提前揭晓。电话、画外发声或被提及的已知人物，如果目录中已有相应年龄人物的CHARACTER，即使同时存在其VOICE声音资产，也按本场填写offscreen或mentioned；VOICE是声音资料，不是人物身份编号。确需独立身份或对白归属而目录缺失时，不得借用其他人或把VOICE冒充人物，应保留原始对白并在unresolved记录该人物身份缺项。'
        '若既有冻结目录将明确的童年和成年共用身份而缺少独立童年CHARACTER，保留既有目录和已完成结果，在受影响场次以MISSING_CHARACTER给出原文证据；由后续目录补缺新增身份及对应LOOK，再仅对受影响集数重新关联。不得凭空引用新ID、覆盖已有资产或改写已完成分镜。'
        '仅当临时背景人群或路人没有个人对白、没有可辨认的独立动作反应互动、原稿不能确认其为有明确身份或反复出镜的同一可辨认个人，且不需要稳定群体参考时，按原文在画面中描述，无须逐人建立CHARACTER或LOOK，也不要仅因其不存在目录而标记缺项；不能把有独立戏份的匿名人物套用此豁免，也不能忽略符合连续出镜条件的同一匿名个人。对原稿实际出现且需要稳定群体参考的团队或人群，已有共享群体身份和LOOK时按本场引用，确实没有时以MISSING_GROUP列出群体及原文依据。固定成员群像保留各自身份和对白。仅在对话中被提及、未出镜也未发声的对象，包括只有亲属或职业称谓的对象，若目录没有对应身份，只保留原文事实，不因此标记MISSING_CHARACTER；确有可辨认的说话人仍须保留其身份和对白。'
        '原稿仅概述某身份不明者曾经说话、没有写出具体台词且未明确要求此人出镜或当前发声时，保留原文事件，不补写台词、不猜测其声音或真实身份，也不将其强行绑定为目录中职业相同的人；该概述无需在people中虚构角色，也不因其身份未知标记MISSING_CHARACTER。若原稿实际写出具体对白或要求此人出镜，则按原文保留对白和出场事实；确需身份或画面参考而无可用身份时才请求补齐。'
        '人物、出场类型和说明均以当前场原文为准；说明写明本场未出镜时不得标visible。固定目录中的episode_ids只是已记录的范围，不是禁止在其他集沿用该造型：当本场身份、年龄及剧情阶段适用已有固定造型时，引用其所属LOOK，即使目录尚未列出本集。'
        'look_options_by_person仅用于输入索引，不复制输出。'
        '先对照前后场的动作和时间。当开场承接上一幕的动作结果，或中间切去拍来客接近、随后切回同一地点时，沿用人物最近一次出镜已确定的LOOK及穿着状态。跨集、反打、邻近空间移动和别人换装不重选本人造型。切到明确的新时段或换装从对应原文位置更新。脱下或转披外套只更新该层的穿着状态，保留既有内搭和下装。转披时分别记录交出者已脱下和接收者已披上，连续剧情各自沿用。多人一同离场后仅按实际返回者恢复出镜。'
        'time_layer按实际时间层填写PRESENT、FLASHBACK、DREAM或原稿明确的其他时间层。同一场同一person_ref只输出一条记录。场中换装按实际顺序列出前后两个look_refs，在presence_rule注明换好时的原文段号。拿着或触摸待换衣物不等于已穿上。\n'
        '闪回另按记忆画面中的实际空间选地点。前后现实场景、对白提到或人物望向的地方不代替拍摄地点。返回现实时恢复原场状态。'
        '只返回一个 JSON 对象 {"relationships":{"episodes":{...}}}，不得省略本批集数。'
        'episodes以本批实际episode_id为键，每集的值必须是包含scenes和unresolved的对象，不能直接是场次数组。'
        '第一字符为{，最后字符为}。不要在JSON前写准备说明、思考过程或在后补总结。'
        '逐场同时核对人物身份、对应造型、地点与稳定群体四类引用，一次列全范围内确认的缺项。'
        '同一职业称谓跨集可能属于不同个人。核对本场独立说话人的原文和目录证据，已有身份须有本场文意支持；前序只登记电话声或画外声的同名身份，不自动用于后来到场说话的人。确认是同一人时选其本场适用造型，没有时标MISSING_LOOK。无法对应时在unresolved以MISSING_CHARACTER保留本句原文编号，不借用其他场人物或群体。'
        '以unresolved数组的对象标记真实缺项：kind为MISSING_CHARACTER、MISSING_LOOK、MISSING_LOCATION或MISSING_GROUP，另含target_ref、description和source_evidence_ids原段落编号数组；target_ref对缺LOOK必须是本场该人物的已发行CHARACTER编号，其他缺项从一条所引原文中连续复制对象称谓。地点只填该处原字，方向、外观与跨行关系写入description。同一段同时涉及不同对象时分别返回相同来源和不同target_ref；同一对象保持相同target_ref。无缺项为[]。'
        + RELATIONSHIP_RULES),
        'payload':{'task':'plan_relationship_batch','confirmed_sources':copy_data(sources),
                   'catalog':catalog_index,'catalog_sha256':frozen['catalog_sha256'],'look_options_by_person':look_options,'catalog_source_evidence':relevant_evidence,'source_scene_header_hints':heading_hints,'source_scene_boundaries':boundary_hints},'response_format':{'type':'json_object'}}
    request['system']+=('独立拍摄的闪回或梦境有动作而地点未指明时，先选本段已有的中性背景。'
        '没有时不借用现实空间，保留该段独立场界，用MISSING_LOCATION引用本段动作，'
        'target_ref逐字摘取原文动作，不填写推测地名。仅口述、手机或屏幕插入不属于独立空间。')
    from .catalog_system_screen import SCENE_RULE, is_system_screen
    screen_ids=[asset['asset_id'] for asset in frozen['catalog'] if asset['asset_id'] in catalog_ids and is_system_screen(asset)]
    if screen_ids:
        request['payload']['system_screen_ids']=screen_ids
        request['system']+=SCENE_RULE
    request['system'] += (
        '跨场沿用群体简称时，依据首次全称和本场简称判断归属，本项只引用本场段号。例如原文写“数十名西装革履的股东”，'
        '可逐字摘取“股东”作为称谓，按本场段落引用。不要拼接“记者及观众”等原文没有连续写出的称谓。'
        '被动动作如“被踹出”如果没有写明执行者，其动作仍照原文保留，不能杜撰一个具名执行者当作目录缺项。'
        '逐个核对明示穿戴的材质、款式和饰物，尤其是试装与正式仪式、新旧时间层及童年礼服。'
    )
    if previous_continuity:
        request['payload']['previous_continuous_scene']=copy_data(previous_continuity)
        request['system']+='previous_continuous_scene包含已核验的前集末尾相邻场次及原文，用于核对直接接续和同一事件短暂切回。只输出本批场次。'
    if frozen.get('source_content_contract'):
        from .relationship_identity_scope import group_action_index,attach_speaker_context,offscreen_namesake_facts
        voices=offscreen_namesake_facts(frozen['catalog'],sources)
        if voices:
            request['payload']['offscreen_namesakes']=voices
            request['system']+='offscreen_namesakes标明本场仅画外发声、没有对应出镜动作的身份。使用voice_ref，不因短信或电话把后来同名人物的造型带入本场。'
        _attach_collective_turns(request,sources)
        attach_speaker_context(request,frozen['catalog'],sources)
        groups=group_action_index(frozen['catalog'],sources,previous_continuity)
        if groups:
            request['payload']['source_group_actions']=groups
            request['system']+='source_group_actions列明原稿动作对应的固定群组和人数，整组动作按段落引用该组及其造型。其他场次的同职业个人不能替代群组。独立对白仍归原说话人。'
    review_bindings=_relationship_review_bindings(frozen,sources)
    if review_bindings:
        request['payload']['catalog_review_bindings']=review_bindings
        request['system']+='\n已确认的catalog_review_bindings按集和原文段落生效。location只约束包含其原稿场标题的场次。visual_person保留指定说话身份及造型，voice_only保留原声音身份并仅画外发声、不选造型；同一关系行另有该身份已确认的出镜段落时保留出镜资格，不能改变画外话轮。collective_voice保持匿名原对白，不将其转给其他在场角色。未涉及的原稿段落仍按确认稿处理。不要把这些核对记录复制进响应。'
    from .response_schemas import relationships,response_format,relationship_fields
    request['system']+='固定群像成员仅在群像LOOK冻结成员的character_ref明确指向该CHARACTER时，可在该人物look_refs直接引用共享LOOK；各成员分别填写person_ref并保留各自对白。群体和个人按本场原稿分别选用：两名保镖不能仅因职业相同就登记为保镖队长，围观家长不能借用另一场宴会的宾客。群体缺项的target_ref从本场证据直接摘取称谓，说明写入description。crowd_reference:true的匿名群像只能给其群体身份出镜，不能在look_refs借给个人或绑定个人对白。身份缺失时不要在people中填写虚构ID；例如缺少说话人身份时，people仅保留已有目录人物，unresolved填写 {"kind":"MISSING_CHARACTER","target_ref":"原文实际称谓","description":"缺少该说话人身份","source_evidence_ids":["P000001"]}，证据编号以本集实际输入为准。'
    request['payload']['daily_look_defaults']=daily_look_defaults(frozen['catalog'], sorted(requested_episodes))
    from .outfit_policy import inventory
    stock=inventory(frozen['catalog'])
    request['payload']['locked_wardrobe_remaining']={person:entry['remaining'] for person,entry in stock.items()
        if entry['remaining'] is not None and person in look_options}
    from .relationship_look_continuity import wardrobe_cues
    evidence=wardrobe_cues(sources,frozen['catalog'])
    if evidence:
        request['payload']['explicit_wardrobe_evidence']={
            eid:[{'person_ref':row['person_ref'],'paragraph_id':row['paragraph_id']} for row in rows]
            for eid,rows in evidence.items()}
        request['system']+=(' explicit_wardrobe_evidence标出明确穿着的原文位置，按段落核对人物、款式和颜色。'
                            '确实没有对应款式且可新增时用MISSING_LOOK，例如黑色燕尾服在目录中只有普通黑西装或白色燕尾服。')
    request['system']+='先在look_options_by_person按人物和原文穿着匹配name，原样复制对应asset_id，保留下划线与前导零，按目录使用范围选取；空数组表示该身份没有可用造型。若本场visible人物候选为空，保留person_ref及visible，look_refs填[]，在unresolved用MISSING_LOOK写明人物编号和本场证据；不得按人物编号推算或编造LOOK编号。闪回须匹配当时实际服装，先选本人已有的对应款式，日常默认值不覆盖明示穿着。同一时刻只选实际穿着的造型，不叠加同人的日常脸图。offscreen和mentioned的look_refs为空，不补造型。核对每位穿着者的presence_rule与look_refs。特殊装依本人穿着事实和usage_rules的适用场次选择；探病者不因病房穿病号服，宾客不因婚礼穿婚纱。连续戏未换装时沿用本人既有款，临时披脱外层不改变内搭。无身份的另一人只报一次MISSING_CHARACTER并说明是否出镜，不能替同职业的已有角色再报MISSING_LOOK。'
    from .source_content import relationship_space_evidence
    from .catalog_scope_evidence import shared_heading_targets
    shared=shared_heading_targets(frozen['catalog'],source_rows)
    if shared:
        request['payload']['shared_heading_locations']=shared
        request['system']+='shared_heading_locations按原稿段落给出同一场标题并列的各地点及候选编号。按剧情保留实际呈现的各处空间，按人物实际所在位置引用，不把并列标题当成新地点或把两处当作同一处。'
    spaces={eid:rows for eid,blocks in source_rows.items()
            if (rows:=relationship_space_evidence(blocks))}
    if spaces:
        request['payload']['source_space_evidence']=spaces
    from .source_flashbacks import boundary_hints as flashback_boundary_hints
    if inline_flashbacks := flashback_boundary_hints(sources, indexed=source_rows, frozen_scenes=scene_patch):
        request['payload']['inline_flashback_boundaries'] = inline_flashbacks
        request['system'] += (
            'inline_flashback_boundaries仅用于整集初排，标明原稿明确插入并结束的回忆。'
            '回忆范围为flashback_start至flashback_end。若给出previous_scene_end，前段止于该处；'
            '若给出return_start，从该段恢复原时空。定向返修严格沿用已锁场界。'
            '人物、对白、造型和地点分别按实际时间层绑定，切入前的对白不得归入回忆。')
    request['system']+='\n明确场标题确定主地点和时间层，切入独立画面时按该段实际空间，回到原时空后恢复原地点。source_space_evidence列出已确认的显式场标题和内外空间段落。楼上窗内与窗外院落是不同空间，俯视或隔窗望见的地点不等于人物所在位置。为每个次要LOCATION在location_evidence列出实际呈现该空间的本场原文段落。提到地点或人物画外停留都不能作为借用图片的依据。没有合适地点时仅标记该空间的MISSING_LOCATION，保留同场其他正确引用。没有次要地点且没有本次已确认补缺地点时，location_evidence返回空数组。'
    request['system']+='人物location_refs按其实际出镜位置填写。上一集、未来集或不同事件只提供线索，不能把其他船、房间或设施借为本场参考。'
    if prop_ids and not scene_patch:
        from .scene_prop_facts import hints
        visual=hints(frozen['catalog'],sources,set(prop_ids))
        if visual:
            request['payload']['visible_prop_sources']=visual
            request['system']+='visible_prop_sources列出已选道具的动作段落线索。按物件和用途在对应场引用，勿漏掉跨场接续的同一件物品。catalog_source_evidence只说明目录出处，单纯对白提及或口述回忆不能作为道具出镜依据。'
    request['scene_prop_contract'] = SCENE_PROP_CONTRACT
    request['relationship_scope_contract'] = 1
    request['relationship_wire_contract'] = RELATIONSHIP_WIRE_CONTRACT
    request['relationship_gap_object_contract'] = 1
    request['relationship_location_evidence_contract'] = 1
    from .planning_followup import followup_context,FOLLOWUP_RULE,limit_patch_fields
    context=followup_context(frozen,sources,followups)
    if scene_patch:limit_patch_fields(scene_patch,context)
    request['response_format']=response_format('r52_relationships_v2',relationships([s['episode_id'] for s in sources],
        scene_patch=scene_patch,location_evidence=True,gap_objects=True,
        has_props=bool(prop_ids),has_locations=any(a['asset_type']=='LOCATION' for a in catalog_index),
        has_looks=any(look_options.values()),
        look_ids=[v['asset_id'] for choices in look_options.values() for v in choices],
        numbered_scene_counts={eid:1+len(hints) for eid,hints in boundary_hints.items()}))
    request['payload']['field_guide']=relationship_fields(request['response_format']['json_schema']['schema'])
    if context:
        request['payload']['catalog_reconciliation_context']=context
        request['system']+=FOLLOWUP_RULE
    if scene_patch:
        request['payload']['relationship_scene_patch']={eid:row['scenes'] for eid,row in scene_patch.items()}
        request['relationship_scene_patch']=scene_patch
    return request


def next_batch(sources, ceiling, capacity, make_request):
    """Choose a contiguous prefix using the complete wire input and the current frozen catalog."""
    if not sources:
        raise ValueError('没有待处理的集数。')
    maximum = min(len(sources), ceiling or len(sources))
    if not known_input(capacity):
        return sources[:maximum]
    budget = input_budget(capacity)
    def fits(count):
        return request_cost(make_request(sources[:count]), capacity) <= budget
    if fits(maximum):
        return sources[:maximum]
    if maximum == 1 or not fits(1):
        raise ValueError('单集连同目录和规则已超过已配置的输入容量。已暂存资产保留。')
    return sources[:prefix_end(1, maximum - 1, fits)]


def freeze_catalog(assets, sources):
    ids=[a.get('asset_id') for a in assets if isinstance(a,dict)]
    if len(ids)!=len(assets) or any(not isinstance(x,str) or not x for x in ids) or len(ids)!=len(set(ids)):
        raise ValueError('目录资产 ID 缺失或重复。')
    from .catalog_contract import normalize_frozen_status
    assets = normalize_frozen_status(assets)
    issues = catalog_group_issues(assets)
    if issues:
        raise ValueError(_group_classification_message(issues) + ' ' + json.dumps(issues, ensure_ascii=False))
    source_ids=[s['episode_id'] for s in sources]
    if len(source_ids)!=len(set(source_ids)) or not source_ids:raise ValueError('集数为空或重复。')
    return {'catalog':copy_data(assets),'catalog_sha256':digest(assets),
            'source_versions':{s['episode_id']:s['locked_version'] for s in sources}}


def _ground_group_labels(eid, entry, blocks, writable=None):
    """Use the model's group identity, grounded in one cited on-screen action."""
    import re
    from .source_evidence_refs import local_evidence_ids
    proof = []
    scenes = {pid: row['scene_id'] for row in entry['scenes'] for pid in row['source_paragraph_ids']}
    from .catalog_scope_evidence import _heading_places
    headings = {}
    for pid, sid in scenes.items():
        block = blocks.get(pid,{})
        if block.get('kind') == 'scene' and not block.get('uncertain') and not block.get('analysis_only'):
            headings.setdefault(sid,[]).extend((place,pid) for place in _heading_places(block,blocks))
    count = r'[两一二三四五六七八九十百数几0-9]+(?:几|多|余)?(?:名|个|位|队|组|群)'
    # Accept an intervening visible descriptor only when its grammar is bounded.
    # Never skip a second party, another count, an affiliation, or a negation.
    descriptor = r'(?P<descriptor>(?:身穿|穿着|扛着|戴着|手持|身材)[\u4e00-\u9fff]{1,10}的)?'
    boundary = r'(?=[，。；、：！？\s]|立刻|立即|纷纷|齐刷刷|鱼贯|一起|一拥|远远甩|走|冲|围|闯|排|站|举|跟|逃|$)'
    for hint in entry.get('unresolved') or []:
        if not isinstance(hint,dict) or hint.get('kind') != 'MISSING_GROUP':
            continue
        target = hint.get('target_ref')
        if not isinstance(target,str) or not target.strip():
            continue
        target = target.strip()
        refs = local_evidence_ids(hint.get('source_evidence_ids'),eid,list(blocks))
        scene_ids = {scenes.get(pid) for pid in refs}
        if len(scene_ids) != 1 or None in scene_ids or (writable is not None and not scene_ids <= writable):
            continue
        if any(target in str(blocks[pid].get('text','')) for pid in refs):
            continue
        measured = re.fullmatch('('+count+r')([\u4e00-\u9fff]{2,16})',target)
        collective = re.fullmatch(r'([\u4e00-\u9fff]{2,16})(?:群体|群)',target)
        synonym = re.fullmatch(r'(其余|其他)('+count+r'[\u4e00-\u9fff]{2,16})',target)
        heading_ref = None
        if synonym:
            pattern = ('其他' if synonym[1]=='其余' else '其余') + re.escape(synonym[2])
            noun = synonym[2]
        elif measured or collective:
            noun = measured[2] if measured else collective[1]
            number = re.escape(measured[1]) if measured else count
            pattern = number+descriptor+re.escape(noun)
        else:
            # A localized group label is supported by a single frozen heading
            # plus a literal collective subject in that same scene's action.
            sid = next(iter(scene_ids))
            labels = headings.get(sid, [])
            if len(labels) != 1:
                continue
            place, heading_ref = labels[0]
            place = re.sub(r'[（(](?:内|外)[）)]$', '', place)
            place = re.sub(r'(?:正中央|正中间)$', '', place)
            if len(place) < 2 or not target.startswith(place):
                continue
            noun = target[len(place):]
            if len(noun) < 2 or not re.fullmatch(r'[\u4e00-\u9fff]+', noun):
                continue
            pattern = r'(?:^|(?<=[，,。；▲△]))'+re.escape(noun)+r'(?=纷纷|齐刷刷|一拥|鱼贯)'
        pattern = r'(?<![零两一二三四五六七八九十百千万数几余多0-9])'+pattern+boundary
        hits = []
        occurrences = 0
        for pid in refs:
            block = blocks[pid]
            if block.get('kind') != 'action' or block.get('uncertain') or block.get('analysis_only'):
                continue
            line = str(block.get('text','')).strip()
            occurrences += line.count(noun)
            for match in re.finditer(pattern,line):
                dressing = match.groupdict().get('descriptor') or ''
                if re.search(r'[和与及另或不没数名个位0-9]', dressing):
                    continue
                before = re.split(r'[，。；！？]',line[:match.start()])[-1]
                if any(token in before for token in ('“','”','「','」','"','：',':','没有','并非','假如','想象','提到','提及','缺席','未见')):
                    continue
                hits.append((match[0],pid))
        if len(hits) == 1 and occurrences == 1:
            literal,pid = hits[0]
            hint['target_ref'] = literal
            proof.append({'operation':'ground_group_label_in_source','episode_id':eid,'scene_id':scenes[pid],
                          'original':target,'target_ref':literal,'source_evidence_ids':([heading_ref] if heading_ref else [])+[pid]})
    return proof


def _continued_group_evidence(eid, scene, scenes, hint, blocks, catalog):
    """Resolve an explicitly cited party entering and leaving with the same leader."""
    import re
    from .planning import _unambiguous_source_names
    from .source_evidence_refs import local_evidence_ids
    if hint.get('kind') != 'MISSING_GROUP':
        return None
    target = hint['target_ref'].strip()
    ordered = list(scenes.values())
    here = next(i for i, row in enumerate(ordered) if row is scene)
    cited = local_evidence_ids(hint['source_evidence_ids'], eid, list(blocks))
    names = _unambiguous_source_names(catalog)
    # A shorthand must be an entire role noun. A prefix such as 保镖 in 保镖犬
    # is not evidence for the group. Only explicit shared motion qualifies.
    motion = r'(?:带着|领着|率领)'
    following = r'(?=连滚带爬|大摇大摆|走|跑|逃|退|冲|进|离开|撤|跟|返回|[，。！？,!.\s]|$)'
    head = next((n for n in ('保镖','护卫','侍卫','士兵','警卫','警察','卫兵','随从','随行人员','记者','保安')
                 if target != n and target.endswith(n)), None)
    if not head:
        return None

    def leaders(ref, noun):
        block = blocks.get(ref, {})
        if block.get('kind') != 'action' or block.get('uncertain') or block.get('analysis_only'):
            return set()
        line = str(block.get('text', '')).strip()
        matches = list(re.finditer(motion + re.escape(noun) + following, line))
        if len(matches) != 1 or line.count(head) != 1:
            return set()
        prefix = re.split(r'[。！？!?]', line[:matches[0].start()])[-1]
        if any(mark in prefix for mark in ('“','”','"',':','：')):
            return set()
        if re.search(r'(?:没有|未曾|并未|没有再|不是|并非|并没|不再|假如|如果|打算|准备|想要|试图|声称|声言|命令|未|没|不|另)\s*$', prefix):
            return set()
        return {aid for label, aid in names.items() if label in prefix}

    matches = set()
    for prior in range(here):
        chain = ordered[prior:here + 1]
        if len(scene.get('location_refs', [])) != 1 or not scene.get('time_layer') or any(
                row.get('location_refs') != scene['location_refs'] or row.get('time_layer') != scene['time_layer']
                or row.get('return_to') != scene.get('return_to') for row in chain):
            continue
        visible = set.intersection(*[{p.get('person_ref') for p in row.get('people', [])
                                      if p.get('presence_type') == 'visible'} for row in chain])
        for start in set(cited).intersection(chain[0]['source_paragraph_ids']):
            owners = leaders(start, target)
            if len(owners) != 1 or not owners <= visible:
                continue
            for end in set(cited).intersection(scene['source_paragraph_ids']):
                if leaders(end, head) != owners:
                    continue
                # Another occurrence in the intervening action could identify a different party.
                steps = list(blocks)
                if any(head in str(blocks[p].get('text', '')) and blocks[p].get('kind') == 'action'
                       for p in steps[steps.index(start) + 1:steps.index(end)]):
                    continue
                matches.add((start, end, next(iter(owners))))
    if len(matches) == 1:
        start, end, leader = matches.pop()
        return {'operation':'ground_continued_group_label', 'episode_id':eid, 'scene_id':scene['scene_id'],
                'target_ref':target, 'person_ref':leader, 'source_evidence_ids':[start,end]}


def accept_relationship_batch(frozen, sources, response, *, scene_prop_contract=None, scene_patch=None,
                              previous_continuity=None, verified_context=None, strict_gap_objects=False, accepted_history=None, bind_proven_looks=False):
    if digest(frozen['catalog'])!=frozen['catalog_sha256']: raise ValueError('资产目录已变化。')
    expected={s['episode_id']:s['locked_version'] for s in sources}
    if any(frozen['source_versions'].get(k)!=v for k,v in expected.items()): raise ValueError('确认稿版本已变化。')
    rel=response.get('relationships') if isinstance(response,dict) else None
    eps=rel.get('episodes') if isinstance(rel,dict) else None
    if not isinstance(eps,dict) or set(eps)!=set(expected): raise ValueError('关系批次集数不完整或包含额外集数。')
    scene_scope={eid:{scene['scene_id'] for scene in row['scenes']} for eid,row in (scene_patch or {}).items()}
    from .relationship_references import SceneReferences
    issued_refs=SceneReferences(frozen['catalog'],expected) if strict_gap_objects else None
    rel,shape_proof=normalize_relationship_entries(rel,sources=sources,catalog=frozen['catalog'],
                                             references=issued_refs,scene_scope=scene_scope)
    from .presence import normalize_relationships
    rel=normalize_relationships(rel)
    for eid,entry in rel['episodes'].items():
        scenes=entry.get('scenes') if isinstance(entry,dict) else None
        if not isinstance(scenes,list) or not scenes or any(not isinstance(s,dict) or 'source_end_id' not in s for s in scenes):
            raise ValueError('关系批次 '+eid+' 的scenes为空或场次缺少source_end_id。')
    expanded,proof=expand_source_spans(rel,sources)
    expanded,location_proof=assemble_location_refs(expanded)
    if strict_gap_objects:
        from .planning_followup import scene_scope as locate_gaps, missing_hints
        from .missing_look import _source_blocks
        from .source_evidence_refs import local_evidence_ids
        source_blocks=_source_blocks(sources)
        for eid,entry in expanded['episodes'].items():
            scenes={s['scene_id']:s for s in entry.get('scenes',[])}
            shape_proof.extend(_ground_group_labels(eid,entry,source_blocks[eid],scene_scope.get(eid)))
            from .relationship_wire_grounding import recover_wire_references
            shape_proof.extend(recover_wire_references(eid,entry,source_blocks[eid],frozen['catalog'],scene_scope.get(eid)))
            shape_proof.extend(issued_refs.normalize_look_targets(eid,entry,scene_scope.get(eid)))
            for sid,hints in locate_gaps(eid,entry,missing_hints(entry)).items():
                if eid in scene_scope and sid not in scene_scope[eid]:continue
                visible={p.get('person_ref') for p in scenes[sid].get('people',[])
                         if p.get('presence_type')=='visible'}
                for hint in hints:
                    target=hint.get('target_ref')
                    if not isinstance(target,str) or not target.strip():
                        raise ValueError(f'{eid} {sid} 的目录缺项须给出明确 target_ref。')
                    if hint['kind']=='MISSING_LOOK' and target not in visible:
                        raise ValueError(f'{eid} {sid} 的缺造型 target_ref 必须是本场可见人物编号。')
                    if hint['kind']!='MISSING_LOOK':
                        refs=local_evidence_ids(hint.get('source_evidence_ids') or [],eid,scenes[sid]['source_paragraph_ids'])
                        literal=target.strip().casefold()
                        if not any(literal in str(source_blocks[eid][pid].get('text') or '').casefold()
                                   or literal==str(source_blocks[eid][pid].get('speaker') or '').strip().casefold()
                                   for pid in refs):
                            continuation = _continued_group_evidence(eid,scenes[sid],scenes,hint,source_blocks[eid],frozen['catalog'])
                            if continuation is None:
                                raise ValueError(f'{eid} {sid} 的目录缺项 target_ref 必须来自该项冻结原文证据中的确切对象称谓。'
                                                 f'当前称谓 {target!r}，引用 {refs}。无可辨认对象的动作保留在画面描述中。')
                            shape_proof.append(continuation)
    if frozen.get('source_content_contract'):
        from .relationship_gap_projection import apply as project_verified_gaps, remove_unneeded_background_bindings
        verified=project_verified_gaps(expanded,sources,frozen['catalog'],verified_context)
        shape_proof.extend(verified)
        shape_proof.extend(remove_unneeded_background_bindings(expanded,sources,frozen['catalog'],scene_scope=scene_scope))
        from .source_content import bind_source_places
        trusted={(row['episode_id'],row['scene_id'],row['location_ref']):set(row['source_evidence_ids']) for row in verified
                 if row.get('location_ref')}
        # Presence normalization intentionally removes location_refs from
        # mentioned-only roles. Retain the distinction for extra, unfilmed
        # rooms without accepting an unsupported physical location.
        unfilmed=set()
        for eid,entry in eps.items():
            for row in entry['scenes']:
                assigned={}
                for actor in row.get('people',()):
                    for loc in actor.get('location_refs') or []:
                        assigned.setdefault(loc,set()).add(actor.get('presence_type'))
                unfilmed.update((eid,row['scene_id'],loc) for loc,uses in assigned.items() if uses=={'mentioned'})
        location_proof.extend(bind_source_places(expanded,sources,frozen['catalog'],scene_scope=scene_scope,
                                                verified_locations=trusted,mentioned_only=unfilmed))
    # Repair only a uniquely resolvable leading-zero variation in a source ID.
    # Model-selected evidence, scene boundaries and source text are not inferred.
    evidence_proof=[];source_by_episode={s['episode_id']:s for s in sources}
    for eid,entry in expanded['episodes'].items():
        source_ids=[b['id'] for b in source_by_episode[eid]['draft']['blocks']]
        exact=set(source_ids);canonical={}
        for sid in source_ids:
            match=re.fullmatch(r'([^\d]+)(\d+)',sid) if isinstance(sid,str) else None
            if match:canonical.setdefault((match.group(1),int(match.group(2))),[]).append(sid)
        for scene in entry.get('scenes',[]):
            evidence=scene.get('source_evidence_ids')
            if not isinstance(evidence,list):continue
            for index,value in enumerate(evidence):
                if not isinstance(value,str):continue
                if value in exact:continue
                match=re.fullmatch(r'([^\d]+)(\d+)',value)
                matches=canonical.get((match.group(1),int(match.group(2))),[]) if match else []
                if len(matches)==1:
                    evidence[index]=matches[0]
                    evidence_proof.append({'episode_id':eid,'scene_id':scene.get('scene_id'),'original_id':value,'canonical_id':matches[0]})
    from .relationship_look_continuity import apply as carry_looks
    review_bindings=_relationship_review_bindings(frozen,sources)
    if frozen.get('source_content_contract'):
        from .relationship_identity_scope import restore_group_actions
        shape_proof.extend(restore_group_actions(expanded,frozen['catalog'],sources,previous_continuity,scene_scope))
        shape_proof.extend(carry_looks(expanded,sources,frozen['catalog'],scene_scope=scene_scope,
                                     previous_context=previous_continuity,accepted_history=accepted_history,
                                     review_bindings=review_bindings,verified_context=verified_context))
    from .missing_look import normalize_missing_looks
    expanded,missing_look_proof=normalize_missing_looks(expanded,frozen['catalog'])
    if frozen.get('source_content_contract'):
        from .relationship_look_continuity import project_pending_looks
        shape_proof.extend(project_pending_looks(expanded,sources,frozen['catalog'],scene_scope=scene_scope))
        from .missing_look import _source_blocks
        from .relationship_wire_grounding import record_empty_looks
        blocks = _source_blocks(sources)
        for eid, entry in expanded['episodes'].items():
            if bind_proven_looks:
                from .verified_looks import bind_exact_evidence
                shape_proof.extend(bind_exact_evidence(eid,entry,frozen['catalog'],blocks[eid],scene_scope.get(eid)))
            shape_proof.extend(record_empty_looks(eid,entry,blocks[eid],frozen['catalog'],scene_scope.get(eid)))
    assets={a['asset_id']:a for a in frozen['catalog']}
    strict_props = scene_prop_contract == SCENE_PROP_CONTRACT
    eligible_props = (set(available_scene_prop_ids(frozen['catalog'])) if strict_props
                      else {aid for aid, asset in assets.items() if asset.get('asset_type') == 'PROP'})
    for eid,entry in expanded['episodes'].items():
        for scene in entry.get('scenes',[]):
            for loc in scene.get('location_refs',[]):
                if assets.get(loc,{}).get('asset_type')!='LOCATION':raise ValueError('场次地点未在目录中。')
            validate_scene_prop_refs(scene,eid,eligible_props,required=strict_props)
            for person in scene.get('people',[]):
                pid=person.get('person_ref')
                if assets.get(pid,{}).get('asset_type')!='CHARACTER':raise ValueError(f'关系批次 {eid} 场次 {scene.get("scene_id")} 的 person_ref {pid} 不是目录中的 CHARACTER（实际类型 {assets.get(pid,{}).get("asset_type", "不存在")}）。')
                for look in person.get('look_refs',[]):
                    from group_vehicle_asset_policy import look_allows_person
                    if not look_allows_person(assets.get(look,{}),pid):
                        actual=assets.get(look,{}).get('asset_type','不存在')
                        raise ValueError(f'造型不存在或不归属人物：{eid} 场次 {scene.get("scene_id")} 人物 {pid} 的 look_refs {look}（实际类型 {actual}）。')
                if any(loc not in scene.get('location_refs',[]) for loc in person.get('location_refs',[])):raise ValueError('人物位置不在场次地点范围。')
    if strict_props:
        from .catalog_system_screen import bind_visible_screen
        shape_proof.extend(bind_visible_screen(expanded, frozen['catalog'], sources, eligible_props, scene_scope))
    _apply_relationship_review_bindings(expanded,review_bindings,assets)
    if frozen.get('source_content_contract'):
        from .source_content import source_speaker_bindings
        source_speaker_bindings(expanded,sources,frozen['catalog'],scene_scope=scene_scope,verified_context=verified_context)
        from .relationship_identity_scope import apply_offscreen_namesakes
        shape_proof.extend(apply_offscreen_namesakes(expanded,frozen['catalog'],sources,scene_scope))
    return {'catalog_sha256':frozen['catalog_sha256'],'source_versions':expected,'relationships':expanded,
            'source_span_projection':proof,'source_evidence_projection':evidence_proof,'location_reference_projection':location_proof,'relationship_shape_projection':shape_proof,
            'missing_look_projection':missing_look_proof}


def slice_relationship_batch(batch, episode_ids):
    """Retain complete per-episode relationship records and their provenance."""
    versions=batch.get('source_versions');relations=(batch.get('relationships') or {}).get('episodes')
    if not isinstance(versions,dict) or not isinstance(relations,dict) or set(versions)!=set(relations):
        raise ValueError('关系批次集数与来源版本不一致，不能拆分。')
    wanted=set(episode_ids)
    if not wanted.issubset(versions):raise ValueError('关系批次包含未知集数，不能拆分。')
    result=copy_data(batch)
    result['source_versions']={eid:v for eid,v in versions.items() if eid in wanted}
    result['relationships']['episodes']={eid:copy_data(row) for eid,row in relations.items() if eid in wanted}
    for key in ('source_span_projection','source_evidence_projection','location_reference_projection','relationship_shape_projection','missing_look_projection'):
        if isinstance(result.get(key),list):
            result[key]=[copy_data(row) for row in result[key]
                         if not isinstance(row,dict) or row.get('episode_id') is None or row['episode_id'] in wanted]
    coverage=result.get('relationship_coverage')
    if isinstance(coverage,dict):
        for key in ('requested_episode_ids','recovered_episode_ids','missing_episode_ids'):
            if isinstance(coverage.get(key),list):coverage[key]=[eid for eid in coverage[key] if eid in wanted]
        if isinstance(coverage.get('issues'),list):
            coverage['issues']=[item for item in coverage['issues'] if not isinstance(item,dict) or item.get('episode_id') is None or item['episode_id'] in wanted]
        if 'complete' in coverage:coverage['complete']=not bool(coverage.get('missing_episode_ids'))
    return result


def assemble_batches(frozen, batches):
    episodes={}
    for batch in batches:
        if batch['catalog_sha256']!=frozen['catalog_sha256']:raise ValueError('批次目录不一致。')
        for eid,version in batch['source_versions'].items():
            if eid in episodes or frozen['source_versions'].get(eid)!=version:raise ValueError('集数重复或版本变化。')
            episodes[eid]=copy_data(batch['relationships']['episodes'][eid])
    if set(episodes)!=set(frozen['source_versions']):raise ValueError('尚有集数未完成。')
    from .presence import normalize_relationships
    return {'assets':copy_data(frozen['catalog']),'relationships':normalize_relationships({'episodes':episodes})}
