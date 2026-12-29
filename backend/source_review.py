"""Technical scope checks for model-proposed source-span corrections.

These checks compare source positions and model-declared references only; they
do not decide whether a line is dialogue or whether a translation is correct.
"""
import copy
import hashlib
import json
import re
from .source_draft import lines, _line_splits, _episode_index
from .input_budget import input_budget, input_cost, request_cost, fit_request
from .native import digest
from .episode_headers import headings
from .source_scene_metadata import INSTRUCTION as SCENE_METADATA_RULE

SPARSE_REPAIR_CONTRACT='R52_DIALOGUE_SPARSE_REPAIR_V1'
REPAIR_POLICY_VERSION='R52_MIXED_DIALOGUE_FALLBACK_V2'
CLASSIFICATION_RULES=('story包含集标题、场标题、动作、对白和音效，不等于对白；只有实际说话的行需要dialogue_refs。'
    'analysis用于剧名、人物资料和目录；context用于叠字中的时空事实；alternate用于有可靠对应的备用译文。'
    '纯动作、场标题无对白引用正常；空白行不报错。wrong_classification必须违反以上分类定义，不能把story理解为纯台词。')
MIXED_DIALOGUE_RULES=(SCENE_METADATA_RULE+
    '动作与对白同一行（含▲、OS或画外音）时均保留并登记对白；纯说话人标签即使含括号动作也不是对白。说话人独占一行时，登记明确承接的正文行，正文的说话人编号指向标签行，不能反向将标签登记成对白或把正文编号当标签。'
    '无可靠译文先单语保留story，待完整复核，不猜对应、不翻译。标实际语言zh/en、对应行null；说话人或场次不明填null，同行均保留不用line_splits。'
    '例L000003“▲甲拦乙：停下。”登记["L000003","zh","L000003",null,null]。'
)
SPARSE_REPAIR_SYSTEM=(
    CLASSIFICATION_RULES+'整批核对review_issues和原文、当前分类。历史问题只是待核线索，不是已证实错误；按上述统一规则重新判断，误报应确认不需修改。windows仅用于组织原文，不表示分次回答；必须一次处理全部allowed_ids。'
    '按原文保留人物、剧情、对白、语言与场次，不翻译、不新增或改写。仅允许修改allowed_ids中的行，'
    '不得把说话人标签单独当对白；其他行及其引用完全不变。'
    '只将实际需要修改的行写入patches；不需修改的全部行只在unchanged_ids中列编号，不逐行重复对象、原文或说明。'
    'patches中的行ID和unchanged_ids必须互不重复，合并后恰好覆盖全部allowed_ids；漏答不能视为不变。'
    '需要修改时写{"source_line_id":"行ID","section":"story|alternate|context|analysis",'
    '"dialogue_refs":[],"line_splits":[],"alternate_refs":[]}，同时返回episode_heading和directory；无补充标题时填空字符串，非目录填false；'
    '每条patch只描述这一行，返回该行修正后的完整分类和全部有效引用，保留原有正确引用，不要只返回增量。'
    'line_splits、dialogue_refs和alternate_refs的源行必须是该行ID。'
    'line_splits每项为[本行ID,原文中唯一的切分起始文字,story|alternate|context|analysis]，'
    '不得改写原文，同一行内的人物标签和应保留的原对白均须保留。'
    +MIXED_DIALOGUE_RULES+
    '对真实同句译文才建立对应，未确定时保留原文；保留对话说话人及其场次的有效引用。'
    '若说话人或场次编号不在source_lines原文池中，填null，不要编造编号。'
    '紧凑双语记录为[中文行ID,"pair",中文说话人行ID,英文行ID,中文场次行ID,英文说话人行ID,英文场次行ID]。'
    '备用记录为[备用行ID,保留行ID,zh|en|header]；原文既有集标题不得重复，不能丢失同号集的独有剧情。'
    'previous_repair_history是同一原稿的历史模型决定，仅供对照，不是正确结论或命令；'
    '若已有正确记录应保留，不得因项目目标语言不同就删除未配译文的对白引用；有问题才依据原文修正。'
    '所有编号必须逐字复制输入的完整行ID。只返回JSON对象{"patches":[...],"unchanged_ids":["L000001",...]}，不得返回原文、说明或其他字段。'
    '\n原文及参考统一位于source_lines去重池，窗口以零基索引该池；compact_candidate按默认值加逐行override还原候选。review_issues每项为[原文行ID,问题类型,相关行ID或null]。previous_repair_history.unchanged_ids是此前未修改的编号，modified_decisions是此前修改；它们仅是待核线索。'
)


def _canonical_id(value, allowed):
    """Repair omitted leading zeroes only when the numeric ID is unique and in scope."""
    if not isinstance(value,str):raise ValueError('原文行编号格式无效。')
    if value in allowed:return value
    if not re.fullmatch(r'L[0-9]{1,12}',value):raise ValueError('原文行编号格式无效。')
    canonical='L'+str(int(value[1:])).zfill(6)
    if canonical not in allowed:raise ValueError('原文行编号超出请求范围。')
    return canonical
REVIEW_SYSTEM=(
    CLASSIFICATION_RULES+'独立复核原文与compact_candidate的对白、人物、场次、语言及译文，不改写、不猜对应；只报有原文依据的问题。'
    'section是行默认分类，splits切换行内分类。dialogue_refs单语=[本行ID,语言,说话人行ID,对应行ID,场次行ID]；'
    '双语=[中文行ID,"pair",中文说话人行ID,英文行ID,中文场次行ID,英文说话人行ID,英文场次行ID]。'
    'compact_candidate中的pair已登记两行；英文行无独立引用不算遗漏。'
    +MIXED_DIALOGUE_RULES+
    '已有单语引用不因非目标语言或无译文报错。历史决定与待核问题仅供核对，不盲从。'
    'alternate_refs=[备用行ID,保留行ID,语言或header]。重复集标题只报标题并引用保留标题，不删除独有剧情。'
    '返回JSON {"review_end_id":"本批末行ID","issues":[{"source_line_id":"原文行ID",'
    '"type":"missing_dialogue|cross_pair|wrong_pair|wrong_classification","related_line_id":"另一行ID或null"}]}。'
    'cross_pair/wrong_pair须引用同集不同的已知行，不确定不报；其他类型无相关行填null。'
    '仅用输入可定位的完整ID；无问题issues=[]；不输出正文或额外字段。'
    '\ncompact_candidate.default为所有行的默认候选记录，overrides按source_line_id逐字段覆盖；source_lines是去重原文池，review_line_ids是本次待复核行，reference_context_ids仅作只读参考。原文与候选均以此完整还原。请检查参考行中先前未配对的单语对白、已登记pair及集标题，与待复核行核对同集对应，不能因跨范围遗漏已登记的对应关系。复核所有review_line_ids，所有issues一次返回；历史仅待核线索。'
)


def _projection(source_text, spans, contract):
    units=lines(source_text);lookup={row['id']:i for i,row in enumerate(units)}
    output={};cursor=0
    for span in spans:
        if not isinstance(span,dict):raise ValueError('受控修正来源范围无效。')
        end=lookup.get(span.get('source_end_id'))
        if end is None or end<cursor:raise ValueError('受控修正来源范围顺序无效。')
        splits=_line_splits(span,units,cursor,end,lookup,contract)
        dialogue={};alternate={}
        for ref in span.get('dialogue_refs',[]):
            if not isinstance(ref,list) or not ref or not isinstance(ref[0],str):raise ValueError('受控修正对白引用无效。')
            dialogue.setdefault(ref[0],[]).append(ref)
        for ref in span.get('alternate_refs',[]):
            if not isinstance(ref,list) or not ref or not isinstance(ref[0],str):raise ValueError('受控修正对应引用无效。')
            alternate.setdefault(ref[0],[]).append(ref)
        for index in range(cursor,end+1):
            source_id=units[index]['id']
            output[source_id]={
                'section':span.get('section'),
                'directory':span.get('directory',False),
                'heading':span.get('episode_heading','') if index==cursor else '',
                'splits':splits.get(index,[]),
                'dialogue_refs':sorted(dialogue.get(source_id,[]),key=lambda x:json.dumps(x,ensure_ascii=False)),
                'alternate_refs':sorted(alternate.get(source_id,[]),key=lambda x:json.dumps(x,ensure_ascii=False)),
            }
        cursor=end+1
    return output


def check_unchanged(source_text, before, after, allowed_ids, contract):
    """Reject changes outside the exact source IDs identified for correction."""
    if not isinstance(allowed_ids,(list,tuple,set)) or not allowed_ids:
        raise ValueError('受控修正缺少允许修改的原文编号。')
    units=lines(source_text);valid={row['id'] for row in units};allowed=set(allowed_ids)
    if any(not isinstance(item,str) or item not in valid for item in allowed):
        raise ValueError('受控修正原文编号无效。')
    old=_projection(source_text,before,contract);new=_projection(source_text,after,contract)
    for source_id,projection in new.items():
        if source_id not in old:raise ValueError('受控修正超出原回执覆盖范围。')
        if source_id not in allowed and old[source_id]!=projection:
            raise ValueError('受控修正影响了未列出的原文行：'+source_id)
    return True


def slice_spans(source_text, spans, start, stop):
    """Clip contiguous source-span declarations without changing their content."""
    units=lines(source_text);lookup={row['id']:i for i,row in enumerate(units)}
    if type(start) is not int or type(stop) is not int or not 0<=start<=stop<=len(units):
        raise ValueError('原文范围切片无效。')
    result=[];cursor=0
    for span in spans:
        end=lookup.get(span.get('source_end_id'))
        if end is None or end<cursor:raise ValueError('原文范围顺序无效。')
        left=max(cursor,start);right=min(end+1,stop)
        if left<right:
            selected={row['id'] for row in units[left:right]}
            clipped={'source_end_id':units[right-1]['id'],'section':span['section']}
            if span.get('directory'):clipped['directory']=True
            if left==cursor and span.get('episode_heading'):clipped['episode_heading']=span['episode_heading']
            for key in ('line_splits','alternate_refs','dialogue_refs'):
                if key not in span:continue
                entries=[]
                for value in span[key]:
                    source=(value.get('source_line_id') if isinstance(value,dict) else value[0] if isinstance(value,list) and value else None)
                    if source in selected:entries.append(value)
                if entries or key=='dialogue_refs':clipped[key]=entries
            result.append(clipped)
        cursor=end+1
        if cursor>=stop:break
    if start<stop and (not result or result[-1]['source_end_id']!=units[stop-1]['id']):
        raise ValueError('原文范围切片未覆盖目标。')
    return result


def merge_repair_decisions(history, raw, allowed, source_text=None, spans=None, contract=None, source_binding=None):
    """Record accepted model patches as advisory evidence, never as a verdict."""
    from .response_json import decode_response
    result=copy.deepcopy(history) if isinstance(history,dict) else {}
    try:obj,_=decode_response(raw)
    except (ValueError,TypeError):return result
    patches=obj.get('patches') if isinstance(obj,dict) else None
    if not isinstance(patches,list):return result
    wanted=set(allowed)
    projected=_projection(source_text,spans,contract) if source_text is not None and spans is not None else None
    source_sha=(source_binding or hashlib.sha256(source_text.encode('utf-8')).hexdigest()) if projected is not None else None
    if isinstance(obj.get('unchanged_ids'),list):
        patches=patches+[{'source_line_id':sid,'unchanged':True} for sid in obj['unchanged_ids']]
    for patch in patches:
        if not isinstance(patch,dict):continue
        try:sid=_canonical_id(patch.get('source_line_id'),wanted)
        except ValueError:continue
        decision={k:copy.deepcopy(v) for k,v in patch.items()
                  if k in ('section','unchanged','dialogue_refs','line_splits','alternate_refs','episode_heading','directory')}
        if not decision:continue
        if projected is not None:
            if sid not in projected:continue
            projection_sha=digest(projected[sid])
            decision={'source_sha':source_sha,'source_contract':contract,'projection_sha':projection_sha,'decision':decision}
        records=result.setdefault(sid,[])
        if decision in records:records.remove(decision)
        records.append(decision)
        result[sid]=records[-2:]
    return result


def bound_history(history,allowed,source_text,projected,contract=None,source_binding=None):
    """Only advisory decisions bound to this source and current row projection."""
    if not isinstance(history,dict):return None
    source_sha=source_binding or hashlib.sha256(source_text.encode('utf-8')).hexdigest();unchanged=[];modified=[]
    for sid in sorted(allowed):
        if sid not in projected:continue
        row_sha=digest(projected[sid])
        records=history.get(sid,[])
        if not isinstance(records,list):continue
        valid=[r['decision'] for r in records if isinstance(r,dict) and r.get('source_sha')==source_sha and r.get('source_contract')==contract and r.get('projection_sha')==row_sha and isinstance(r.get('decision'),dict)]
        if not valid:continue
        if any(d=={'unchanged':True} for d in valid):unchanged.append(sid)
        changed=[copy.deepcopy(d) for d in valid if d!={'unchanged':True}]
        if changed:modified.append({'source_line_id':sid,'decisions':changed[-2:]})
    return {'unchanged_ids':unchanged,'modified_decisions':modified} if unchanged or modified else None


def affected_episode_ranges(source_text, allowed_ids):
    """Return disjoint physical ranges for every occurrence of affected episodes."""
    units=lines(source_text);episodes=_episode_index(units)
    if not allowed_ids or any(sid not in episodes or episodes[sid] is None for sid in allowed_ids):return None
    affected={episodes[sid] for sid in allowed_ids}
    ranges=[]
    for index,row in enumerate(units):
        if episodes[row['id']] in affected:
            if ranges and ranges[-1][1]==index:ranges[-1][1]=index+1
            else:ranges.append([index,index+1])
    return ranges or None


COMPACT_REVIEW_CONTRACT='R52_DIALOGUE_REVIEW_COMPACT_V1'
_RECORD_DEFAULT={'section':'story','directory':False,'heading':'','splits':[], 'dialogue_refs':[], 'alternate_refs':[]}


def compact_projection(projected, ids):
    """Losslessly encode the per-line projection with one documented default."""
    overrides=[]
    for sid in ids:
        row=projected[sid]
        changed={key:copy.deepcopy(value) for key,value in row.items() if value!=_RECORD_DEFAULT.get(key)}
        if changed:overrides.append({'source_line_id':sid,**changed})
    return {'default':copy.deepcopy(_RECORD_DEFAULT),'overrides':overrides}


def review_request_ranges(source_text,spans,ranges,language,capacity,contract,prior_repairs=None,verification_issues=None,unverified_context_ids=None,source_binding=None):
    """Review an ordered range prefix in one bounded call; no source text is duplicated."""
    units=lines(source_text);projected=_projection(source_text,spans,contract);episodes=_episode_index(units)
    if language not in ('zh','en') or not isinstance(ranges,list) or not ranges:raise ValueError('对白复核原文范围无效。')
    last=0
    for i,pair in enumerate(ranges):
        if not isinstance(pair,(list,tuple)) or len(pair)!=2:raise ValueError('对白复核原文范围无效。')
        a,b=pair
        if type(a) is not int or type(b) is not int or not 0<=a<b<=len(units) or (i and a<last):raise ValueError('对白复核原文范围无效。')
        last=b
    ordered=[i for a,b in ranges for i in range(a,b)]
    if any(units[i]['id'] not in projected for i in ordered):raise ValueError('对白复核范围超出已生成的原文范围。')
    system=REVIEW_SYSTEM
    if unverified_context_ids:system+='unverified_context_ids是未核实线索，请独立核对，不要求必报错。'
    from .text_stage_schema import review_format
    def build(count):
        indexes=ordered[:count];selected={units[i]['id'] for i in indexes};eligible={episodes.get(sid) for sid in selected}-{None}
        context=set()
        for row in units:
            sid=row['id']
            if sid not in projected or episodes.get(sid) not in eligible:continue
            record=projected[sid];refs=(record.get('dialogue_refs') or [])+(record.get('alternate_refs') or [])
            refs_ids={v for ref in refs for v in ref if isinstance(v,str) and v in projected and episodes.get(v)==episodes.get(sid)}
            if sid in selected or refs_ids & selected:context.update(refs_ids|{sid})
            if sid not in selected and row['id']<units[indexes[-1]]['id'] and (headings(row['text']) or any(len(r)==5 and r[1] in ('zh','en') and r[3] is None for r in record.get('dialogue_refs',[]))):context.add(sid)
        pending=list(context|selected)
        while pending:
            sid=pending.pop();record=projected[sid]
            refs=(record.get('dialogue_refs') or [])+(record.get('alternate_refs') or [])
            linked={v for ref in refs for v in ref if isinstance(v,str) and v in projected and episodes.get(v)==episodes.get(sid)}
            new=linked-(context|selected);context.update(new);pending.extend(new)
        all_ids=selected|context;pool=[row for row in units if row['id'] in all_ids]
        data={'task':'dialogue_independent_review','contract':COMPACT_REVIEW_CONTRACT,'dialogue_language':language,
              'source_lines':pool,'review_line_ids':[units[i]['id'] for i in indexes],
              'reference_context_ids':[row['id'] for row in pool if row['id'] not in selected],
              'compact_candidate':compact_projection(projected,[row['id'] for row in pool])}
        pending=[copy.deepcopy(issue) for issue in (verification_issues or []) if isinstance(issue,dict) and issue.get('source_line_id') in selected]
        if pending:data['previously_unresolved_issues']=pending
        hints=[sid for sid in (unverified_context_ids or []) if sid in selected]
        if hints:data['unverified_context_ids']=hints
        history=bound_history(prior_repairs,selected,source_text,projected,contract,source_binding)
        if history:data['previous_repair_history']=history
        return data
    def candidate(count):
        data=build(count)
        return {'system':system,'payload':data,'response_format':review_format(data['review_line_ids'][-1])}

    budget=input_budget(capacity);count=len(ordered)
    # A full request also includes candidate projections and linked context.
    # Skip assembling those if the review rows alone already exceed the budget.
    minimum={'system':system,'payload':{'source_lines':[units[i] for i in ordered]}}
    request=fit_request(candidate,0,count,capacity,'原文行和复核资料超过已配置的输入容量。',
                        try_full=input_cost(minimum,capacity)<=budget)
    consumed=[];remaining=len(request['payload']['review_line_ids'])
    for a,b in ranges:
        if not remaining:break
        amount=min(remaining,b-a);consumed.append([a,a+amount]);remaining-=amount
    return {**request,'review_scope_ranges':consumed,'review_end_index':consumed[-1][1]},consumed


def repair_issues(request):
    continuation=request.get('repair_continuation')
    if continuation:return copy.deepcopy(continuation['issues'])
    payload=request.get('payload') or {}
    rows=payload.get('review_issues') or ([payload['review_issue']] if payload.get('review_issue') else [])
    return [{'source_line_id':row[0],'type':row[1],'related_line_id':row[2]} if isinstance(row,list) and len(row)==3 else copy.deepcopy(row) for row in rows]


def without_blank_dialogue_issues(source_text, issues):
    blank_ids={row['id'] for row in lines(source_text) if not row['text'].strip()}
    return [issue for issue in issues
            if issue.get('type')!='missing_dialogue' or issue.get('source_line_id') not in blank_ids]


def validate_review(result, request, source_text):
    """Check only declared IDs, scope and episode, not semantic judgments."""
    if not isinstance(result,dict) or set(result)!={'review_end_id','issues'}:
        raise ValueError('对白复核返回字段无效。')
    payload=request.get('payload') or {};batch=payload.get('source_lines') or []
    compact=payload.get('contract')==COMPACT_REVIEW_CONTRACT
    review_ids=payload.get('review_line_ids') if compact else [row['id'] for row in batch]
    current=set(review_ids or [])
    if not batch or not review_ids or _canonical_id(result['review_end_id'],current)!=review_ids[-1] or not isinstance(result['issues'],list):
        raise ValueError('对白复核范围不完整。')
    prior={row['source_line_id'] for row in payload.get('prior_unpaired_dialogue',[])}
    prior|={row['source_line_id'] for row in payload.get('prior_paired_dialogue',[])}
    prior|={row['source_line_id'] for row in payload.get('prior_headings',[])}
    prior|={row['source_line_id'] for row in payload.get('reference_context',[])}
    if compact:prior|=set(payload.get('reference_context_ids') or [])
    episodes=_episode_index(lines(source_text));allowed=current|prior;seen=set();clean=[]
    for issue in result['issues']:
        if not isinstance(issue,dict) or set(issue)!={'source_line_id','type','related_line_id'}:
            raise ValueError('对白复核问题字段无效。')
        try:
            source=_canonical_id(issue['source_line_id'],allowed)
            related=_canonical_id(issue['related_line_id'],allowed) if issue['related_line_id'] is not None else None
        except ValueError as exc:raise ValueError('对白复核问题引用无效。') from exc
        kind=issue['type']
        if (kind not in ('missing_dialogue','cross_pair','wrong_pair','wrong_classification')
                or (related is not None and related==source)):
            raise ValueError('对白复核问题引用无效。')
        if kind in ('cross_pair','wrong_pair') and related is None:
            raise ValueError('对白复核对应问题缺少另一原文行。')
        if related is not None and (episodes.get(source) is None or episodes.get(source)!=episodes.get(related)):
            raise ValueError('对白复核对应行不属于同一集。')
        key=(source,kind,related)
        if key in seen:continue
        seen.add(key);clean.append({'source_line_id':source,'type':kind,'related_line_id':related})
    return without_blank_dialogue_issues(source_text,clean)


def merge_review_issues(previous, current):
    """Keep one copy of identical, already-validated issues across batches."""
    combined=[];seen=set()
    for issue in list(previous)+list(current):
        key=(issue['source_line_id'],issue['type'],issue['related_line_id'])
        if key not in seen:
            seen.add(key);combined.append(copy.deepcopy(issue))
    return combined


def repair_request(source_text, spans, issue, language, capacity, contract, prior_repairs=None,source_binding=None, pending_ids=None):
    """Build a narrow correction request from model-issued source references."""
    units=lines(source_text);lookup={row['id']:i for i,row in enumerate(units)}
    issues=issue if isinstance(issue,list) else [issue]
    if not issues or any(not isinstance(item,dict) for item in issues):raise ValueError('对白修正问题无效。')
    allowed_ids=set()
    for item in issues:
        source=item.get('source_line_id');related=item.get('related_line_id')
        if source not in lookup or (related is not None and related not in lookup):
            raise ValueError('对白修正原文编号无效。')
        allowed_ids.add(source)
        if related is not None:allowed_ids.add(related)
    context_ids=allowed_ids
    if pending_ids is not None:
        allowed_ids=set(pending_ids)
        if not allowed_ids or not allowed_ids<=context_ids:raise ValueError('待补对白编号超出修正范围。')
        issues=[item for item in issues if allowed_ids.intersection((item.get('source_line_id'),item.get('related_line_id')))]
        context_ids={sid for item in issues for sid in (item.get('source_line_id'),item.get('related_line_id')) if sid is not None}
    allowed=sorted(allowed_ids,key=lookup.get)
    start=min(lookup[x] for x in allowed);stop=max(lookup[x] for x in allowed)+1
    intervals=[]
    for source_id in sorted(context_ids,key=lookup.get):
        index=lookup[source_id];left=max(0,index-2);right=min(len(units),index+3)
        if intervals and left<=intervals[-1][1]:intervals[-1]=(intervals[-1][0],max(intervals[-1][1],right))
        else:intervals.append((left,right))
    windows=[];pool_ids=set()
    for index,(left,right) in enumerate(intervals,1):
        ids={row['id'] for row in units[left:right]}
        candidate=slice_spans(source_text,spans,left,right);references=set()
        for span in candidate:
            for ref in span.get('dialogue_refs',[]):
                if isinstance(ref,list) and len(ref) in (5,7):references.update(x for x in (ref[2],ref[3],ref[4],*(ref[5:] if len(ref)==7 else [])) if isinstance(x,str) and x in lookup)
            for ref in span.get('alternate_refs',[]):
                if isinstance(ref,list) and len(ref)==3 and isinstance(ref[1],str) and ref[1] in lookup:references.add(ref[1])
        pool_ids.update(ids|references)
        windows.append({'source_line_ids':[row['id'] for row in units[left:right]],
                        'reference_line_ids':sorted(references-ids,key=lookup.get)})
    projected=_projection(source_text,spans,contract)
    pool=[row for row in units if row['id'] in pool_ids]
    pool_index={row['id']:index for index,row in enumerate(pool)}
    windows=[{'source_pool_start':pool_index[w['source_line_ids'][0]],
              'source_pool_stop':pool_index[w['source_line_ids'][-1]]+1,
              'reference_pool_indices':[pool_index[sid] for sid in w['reference_line_ids']]} for w in windows]
    payload={'task':'dialogue_scoped_repair','repair_contract':SPARSE_REPAIR_CONTRACT,'source_contract':contract,
             'dialogue_language':language,'windows':windows,'source_lines':pool,
             'compact_candidate':compact_projection(projected,[row['id'] for row in pool if row['id'] in projected]),'allowed_ids':allowed,
             'scope_instruction':'source_lines为去重原文池；windows以零基source_pool_start（含）至source_pool_stop（不含）及reference_pool_indices索引该池。compact_candidate.default是每行候选默认值，overrides按行逐字段覆盖。仅 allowed_ids 可修改或声明不变；其余原文均为只读参考，即使发现额外问题也不得修改。每个 allowed_id 独立判断，确需修改才放 patches，否则放 unchanged_ids。',
             'review_issues':[[item.get('source_line_id'),item.get('type'),item.get('related_line_id')] for item in issues]}
    history=bound_history(prior_repairs,allowed_ids,source_text,projected,contract,source_binding)
    if history:payload['previous_repair_history']=history
    from .text_stage_schema import repair_format, split_instruction
    system=SPARSE_REPAIR_SYSTEM + split_instruction()
    request={'system':system,'payload':payload,'response_format':repair_format(allowed),
             'repair_contract':SPARSE_REPAIR_CONTRACT,'repair_policy_version':REPAIR_POLICY_VERSION,
             'repair_start':start,'repair_stop':stop,'repair_allowed_ids':allowed}
    if request_cost(request,capacity)>input_budget(capacity):
        raise ValueError('此对白对应范围超过已配置输入容量；原稿和已有结果已保留。')
    return request


def validate_repair(source_text, before, result, request, language, contract):
    """Splice the proposed scope and verify every untouched source reference."""
    from .source_draft import valid_prefix, assemble
    if request.get('repair_contract')==SPARSE_REPAIR_CONTRACT:
        continuation=request.get('repair_continuation')
        if continuation:
            result=merge_repair_continuation(result,request)
            parsed=_validate_sparse_repair(source_text,before,result,full_repair_scope(request),language,contract)
            parsed['completed_repair_response']=result
            return parsed
        return _validate_sparse_repair(source_text,before,result,request,language,contract)
    if not isinstance(result,dict) or set(result)!={'source_spans'} or not isinstance(result['source_spans'],list) or not result['source_spans']:
        raise ValueError('对白修正结果格式无效。')
    units=lines(source_text);start=request['repair_start'];stop=request['repair_stop']
    if result['source_spans'][-1].get('source_end_id')!=units[stop-1]['id']:
        raise ValueError('对白修正范围不完整。')
    merged=(slice_spans(source_text,before,0,start)+result['source_spans']+
            slice_spans(source_text,before,stop,len(units)))
    accepted,cursor=valid_prefix(source_text,merged,contract=contract,language=language)
    if accepted!=merged or cursor!=len(units):raise ValueError('对白修正编号或对应关系不完整。')
    check_unchanged(source_text,before,merged,request['repair_allowed_ids'],contract)
    parsed=assemble(source_text,units,{'source_spans':merged},infer_numbered_scenes=True,contract=contract,language=language,
                    bilingual_policy=request.get('bilingual_assembly_policy'))
    return {**parsed,'draft_text':parsed['production_text'],'source_contract':contract,'source_span_prefix':merged}


def visible_repair_ids(request):
    payload=request.get('payload') or {}
    visible=set(request.get('retained_visible_ids') or [])
    visible.update(row['id'] for row in payload.get('source_lines',[]) if isinstance(row,dict) and 'id' in row)
    for window in payload.get('windows',[]):
        visible.update(row['id'] for key in ('source_lines','reference_lines') for row in window.get(key,[]) if isinstance(row,dict) and 'id' in row)
    return visible


def sparse_scope_diagnostic(result,request):
    if not isinstance(result,dict) or not isinstance(result.get('patches'),list) or not isinstance(result.get('unchanged_ids',[]),list):return None
    allowed=set(request.get('repair_allowed_ids') or []);visible=visible_repair_ids(request)
    raw_ids=[x.get('source_line_id') for x in result['patches'] if isinstance(x,dict)]+result.get('unchanged_ids',[])
    seen=set();duplicates=[];outside=[]
    for raw in raw_ids:
        try:sid=_canonical_id(raw,allowed)
        except ValueError:
            outside.append({'id':raw,'source':'只读参考' if isinstance(raw,str) and raw in visible else '不在可见原文中'});continue
        if sid in seen:duplicates.append(sid)
        seen.add(sid)
    missing=sorted(allowed-seen)
    return {'missing_ids':missing,'outside_ids':outside,'duplicate_ids':duplicates} if missing or outside or duplicates else None


def _repair_patch_span(raw, allowed, visible):
    if not isinstance(raw,dict):raise ValueError('对白修正项目格式无效。')
    source_id=_canonical_id(raw.get('source_line_id'),allowed)
    if raw.get('unchanged') is True:
        if set(raw)!={'source_line_id','unchanged'}:raise ValueError('未修改行包含额外字段。')
        return source_id,None
    if set(raw)-{'source_line_id','section','dialogue_refs','line_splits','alternate_refs','episode_heading','directory'}:
        raise ValueError('对白修正字段无效。')
    if raw.get('section') not in ('story','alternate','context','analysis') or not isinstance(raw.get('dialogue_refs'),list):
        raise ValueError('对白修正行分类或对白引用无效。')
    span={'source_end_id':source_id,'section':raw['section'],'dialogue_refs':[]}
    for ref in raw['dialogue_refs']:
        if not isinstance(ref,list) or len(ref) not in (5,7):raise ValueError('对白修正引用格式无效。')
        ref=copy.deepcopy(ref);ref[0]=_canonical_id(ref[0],allowed)
        if ref[0]!=source_id:raise ValueError('对白修正引用不属于本行。')
        for i in (2,3,4,*((5,6) if len(ref)==7 else ())):
            if ref[i] is not None:ref[i]=_canonical_id(ref[i],visible)
        span['dialogue_refs'].append(ref)
    for item in raw.get('line_splits',[]):
        item=copy.deepcopy(item)
        if isinstance(item,list) and len(item)==3:
            item[0]=_canonical_id(item[0],allowed);line_id=item[0]
        elif isinstance(item,dict):
            item['source_line_id']=_canonical_id(item.get('source_line_id'),allowed);line_id=item['source_line_id']
        else:raise ValueError('对白修正切分格式无效。')
        if line_id!=source_id:raise ValueError('对白修正切分不属于本行。')
        span.setdefault('line_splits',[]).append(item)
    for ref in raw.get('alternate_refs',[]):
        if not isinstance(ref,list) or len(ref)!=3:raise ValueError('对白修正备用引用格式无效。')
        ref=copy.deepcopy(ref);ref[0]=_canonical_id(ref[0],allowed);ref[1]=_canonical_id(ref[1],visible)
        if ref[0]!=source_id:raise ValueError('对白修正备用引用不属于本行。')
        span.setdefault('alternate_refs',[]).append(ref)
    for key in ('episode_heading','directory'):
        if key in raw:span[key]=raw[key]
    return source_id,span


def _sparse_envelope(result):
    return (isinstance(result,dict) and set(result) in ({'patches'},{'patches','unchanged_ids'})
            and isinstance(result.get('patches'),list) and isinstance(result.get('unchanged_ids',[]),list))


def _require_sparse_coverage(result, request):
    if not _sparse_envelope(result):
        raise ValueError('稀疏对白修正结果格式无效。')
    diagnostic=sparse_scope_diagnostic(result,request)
    if diagnostic:
        missing=diagnostic['missing_ids'];total=len(request.get('repair_allowed_ids') or [])
        outside=diagnostic['outside_ids'];duplicates=diagnostic['duplicate_ids']
        raise ValueError(f'对白修正范围不完整、越界或重复：应返回{total}项，已返回{total-len(missing)}项，缺少{len(missing)}项（'+','.join(missing[:12])+('等' if len(missing)>12 else '')+f'）；越界{len(outside)}项（'+','.join(str(x['id']) for x in outside[:8])+f'）；重复{len(duplicates)}项（'+','.join(duplicates[:8])+'）。')


def _combine_sparse(a,b):
    return {key:copy.deepcopy(a.get(key,[])+b.get(key,[])) for key in ('patches','unchanged_ids')}


def full_repair_scope(request):
    saved=request['repair_continuation']
    return {**request,'repair_allowed_ids':saved['scope_ids'],
            'retained_visible_ids':saved['visible_ids']}


def merge_repair_continuation(result, request):
    _require_sparse_coverage(result,request)
    allowed=set(request['repair_allowed_ids']);visible=allowed|visible_repair_ids(request)
    for patch in result['patches']:
        _repair_patch_span(patch,allowed,visible)
    return _combine_sparse(request['repair_continuation']['response'],result)


def _with_linked_ids(ids, links):
    while True:
        expanded=ids.union(*(pair for pair in links if pair&ids))
        if expanded==ids:return ids
        ids=expanded


def recover_sparse_decisions(source_text, before, result, request, language, contract):
    """Stage only unique, validated decisions from an explicitly completed response."""
    if request.get('repair_contract')!=SPARSE_REPAIR_CONTRACT or not _sparse_envelope(result):
        return None
    diagnostic=sparse_scope_diagnostic(result,request)
    if not diagnostic:return None
    full=full_repair_scope(request) if request.get('repair_continuation') else request
    issues=without_blank_dialogue_issues(source_text,repair_issues(request))
    scope={sid for issue in issues for sid in (issue['source_line_id'],issue['related_line_id']) if sid is not None}
    if not scope or not scope<=set(full['repair_allowed_ids']):return None
    blocked=set(diagnostic['duplicate_ids'])
    allowed=set(request['repair_allowed_ids']);visible=allowed|visible_repair_ids(request)
    kept={'patches':[],'unchanged_ids':[]}
    for item in result.get('unchanged_ids',[]):
        try:sid=_canonical_id(item,allowed)
        except ValueError:continue
        if sid in scope and sid not in blocked:kept['unchanged_ids'].append(sid)
    for item in result['patches']:
        try:
            sid,span=_repair_patch_span(item,allowed,visible)
        except (TypeError,ValueError,KeyError):continue
        if sid not in scope or sid in blocked:continue
        if span is None:kept['unchanged_ids'].append(sid)
        else:kept['patches'].append({**item,'source_line_id':sid})
    previous=(request.get('repair_continuation') or {}).get('response',{})
    kept=_combine_sparse(previous,kept)
    visible_full=visible_repair_ids(full)|set(full['repair_allowed_ids'])
    validation={**full,'repair_allowed_ids':sorted(scope),'retained_visible_ids':sorted(visible_full)}
    decided=set(kept['unchanged_ids'])|{patch['source_line_id'] for patch in kept['patches']}
    linked=[{issue['source_line_id'],issue['related_line_id']} for issue in issues if issue.get('related_line_id') is not None]
    # Two lines named in the same issue may require a single decision about
    # their pairing. Ask about both again if either decision is missing.
    pending=_with_linked_ids(scope-decided,linked)
    kept['patches']=[patch for patch in kept['patches'] if patch['source_line_id'] not in pending]
    kept['unchanged_ids']=[sid for sid in kept['unchanged_ids'] if sid not in pending]
    decided-=pending
    # Missing rows remain literally untouched during this dry validation. They
    # are still pending and never entered into the stored decision list.
    preview=_combine_sparse(kept,{'unchanged_ids':sorted(scope-decided)})
    try:_validate_sparse_repair(source_text,before,preview,validation,language,contract)
    except (TypeError,ValueError,KeyError):
        # Interdependent or invalid edits need to be decided again together.
        retry_ids=_with_linked_ids({patch['source_line_id'] for patch in kept['patches']},linked)
        kept['patches']=[]
        kept['unchanged_ids']=[sid for sid in kept['unchanged_ids'] if sid not in retry_ids]
        decided=set(kept['unchanged_ids'])
    pending=sorted(scope-decided)
    if not decided or not pending:return None
    return {'scope_ids':sorted(scope),'pending_ids':pending,'issues':issues,
            'visible_ids':sorted(visible_full),'response':kept}


def stage_repair_continuation(review, source, job):
    from .response_json import decode_response
    review.pop('repair_continuation',None)
    snapshot=job.get('input_snapshot') or {}
    previous=(snapshot.get('draft_staging') or {}).get('independent_review') or {}
    spans=review['candidate']['source_span_prefix']
    if (job.get('status')!='FAILED' or job.get('stage')!='response_format'
            or snapshot.get('source')!=source or (previous.get('candidate') or {}).get('source_span_prefix')!=spans
            or previous.get('issues')!=review.get('issues')):
        return
    try:
        obj,_=decode_response(job.get('raw') or '')
        staged=recover_sparse_decisions(source['text'],spans,obj,job['request'],source['dialogue_language'],source['span_contract'])
    except (KeyError,TypeError,ValueError):return
    if staged:
        staged.update(source_sha=digest(source),candidate_sha=digest(spans),issues_sha=digest(review['issues']))
        review['repair_continuation']=staged


def _validate_sparse_repair(source_text,before,result,request,language,contract):
    from .source_draft import valid_prefix,assemble
    _require_sparse_coverage(result,request)
    units=lines(source_text);lookup={row['id']:i for i,row in enumerate(units)}
    allowed=set(request.get('repair_allowed_ids') or []);visible=set(allowed)|visible_repair_ids(request)
    patches={}
    for raw_id in result.get('unchanged_ids',[]):
        sid=_canonical_id(raw_id,allowed)
        if sid in patches:raise ValueError('对白修正原文编号重复：'+sid)
        patches[sid]=None
    for raw in result['patches']:
        source_id,span=_repair_patch_span(raw,allowed,visible)
        if source_id in patches:raise ValueError('对白修正原文编号重复。')
        if span is not None and not units[lookup[source_id]]['text'].strip():
            raise ValueError('空白原文行不得提交对白修正。')
        patches[source_id]=span
    if set(patches)!=allowed:
        missing=sorted(allowed-set(patches))
        raise ValueError(f'对白修正未逐项覆盖所需原文编号：应返回{len(allowed)}项，已返回{len(patches)}项，缺少{len(missing)}项（'+','.join(missing[:12])+('等' if len(missing)>12 else '')+'）。')
    changed_ids=[sid for sid,value in patches.items() if value is not None]
    merged=[];cursor=0
    for source_id in sorted(changed_ids,key=lookup.get):
        index=lookup[source_id];merged.extend(slice_spans(source_text,before,cursor,index))
        merged.append(patches[source_id]);cursor=index+1
    if changed_ids:merged.extend(slice_spans(source_text,before,cursor,len(units)))
    else:merged=copy.deepcopy(before)
    accepted,covered=valid_prefix(source_text,merged,contract=contract,language=language)
    if accepted!=merged or covered!=len(units):raise ValueError('对白修正编号或对应关系不完整。')
    check_unchanged(source_text,before,merged,allowed,contract)
    parsed=assemble(source_text,units,{'source_spans':merged},infer_numbered_scenes=True,contract=contract,language=language,
                    bilingual_policy=request.get('bilingual_assembly_policy'))
    return {**parsed,'draft_text':parsed['production_text'],'source_contract':contract,'source_span_prefix':merged}


def recover_legacy_receipt(source_text,before,legacy_source,legacy_candidate,legacy_request,raw,issues,language,contract,capacity):
    """Extract only approved source IDs from an existing, fully parsed receipt.

    Recovery remains a technical projection: independent review must still
    decide whether the model's proposed dialogue relationships are correct.
    """
    from .response_json import decode_response
    from .source_draft import valid_prefix, normalize_batch_references
    if legacy_source!=source_text or legacy_candidate!=before:
        raise ValueError('原回执对应的原稿或候选版本已经变化。')
    units=lines(source_text);lookup={row['id']:i for i,row in enumerate(units)}
    start=legacy_request.get('repair_start');stop=legacy_request.get('repair_stop');payload=legacy_request.get('payload') or {}
    if type(start) is not int or type(stop) is not int or not 0<=start<stop<=len(units):
        raise ValueError('原回执修正范围无效。')
    if payload.get('source_lines')!=units[start:stop]:raise ValueError('原回执请求原文与当前冻结原稿不一致。')
    original_issues=repair_issues(legacy_request)
    if original_issues!=issues:raise ValueError('原回执对应的待修正问题已变化。')
    evidence=[]
    for key in ('source_lines','prior_context','following_context'):
        for row in payload.get(key,[]):
            if not isinstance(row,dict) or row.get('id') not in lookup or row!=units[lookup[row['id']]]:
                raise ValueError('原回执上下文与冻结原稿不一致。')
            evidence.append(row)
    obj,_=decode_response(raw)
    if not isinstance(obj,dict) or not isinstance(obj.get('source_spans'),list) or not obj['source_spans']:
        raise ValueError('原回执缺少可装配的完整范围。')
    normalized,reference_repairs=normalize_batch_references(source_text,obj['source_spans'],start,stop)
    merged=(slice_spans(source_text,before,0,start)+normalized+slice_spans(source_text,before,stop,len(units)))
    accepted,cursor=valid_prefix(source_text,merged,contract=contract,language=language)
    if accepted!=merged or cursor!=len(units):raise ValueError('原回执范围或引用不完整。')
    request=repair_request(source_text,before,issues,language,capacity,contract)
    request['bilingual_assembly_policy']=legacy_request.get('bilingual_assembly_policy')
    if set(legacy_request.get('repair_allowed_ids') or [])!=set(request['repair_allowed_ids']):
        raise ValueError('原回执的允许修正编号与当前问题不一致。')
    patches=[]
    for source_id in request['repair_allowed_ids']:
        index=lookup[source_id];piece=slice_spans(source_text,merged,index,index+1)[0]
        piece.pop('source_end_id');patches.append({'source_line_id':source_id,**piece})
    local_request=copy.deepcopy(request)
    local_request['payload']['source_lines'].extend(evidence)
    parsed=validate_repair(source_text,before,{'patches':patches},local_request,language,contract)
    return {'candidate':parsed,'allowed_ids':request['repair_allowed_ids'],
            'source_raw_sha256':hashlib.sha256(raw.encode('utf-8')).hexdigest(),'reference_repairs':reference_repairs,
            'independent_review_required':True}
