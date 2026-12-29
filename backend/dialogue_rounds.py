"""Persistent bookkeeping for model review rounds, without story judgments."""
import copy
from . import native

POLICY='R52_DIALOGUE_ROUND_PROGRESS_V1'


def input_binding(source, spans, contract):
    from .source_review import _projection
    return {'source_sha':native.digest(source),
            'candidate_sha':native.digest(_projection(source['text'],spans,contract))}


def consume_ranges(queue, consumed):
    """Atomically consume an exact queue prefix, possibly part of its last range."""
    remaining=copy.deepcopy(queue)
    if not consumed:raise ValueError('对白复核没有返回已处理范围。')
    for index,item in enumerate(consumed):
        if (not isinstance(item,(list,tuple)) or len(item)!=2 or not remaining
                or item[0]!=remaining[0][0] or not item[0]<item[1]<=remaining[0][1]):
            raise ValueError('对白复核范围已变化。')
        if item[1]==remaining[0][1]:remaining.pop(0)
        else:
            if index!=len(consumed)-1:raise ValueError('对白复核部分范围不能跳过剩余行。')
            remaining[0][0]=item[1]
    return remaining


def effective_changes(source, before, after, contract):
    from .source_review import _projection
    old=_projection(source,before,contract);new=_projection(source,after,contract)
    changed={sid for sid in new if old.get(sid)!=new[sid]}
    linked=set(changed)
    for records in (old,new):
        for sid,record in records.items():
            references={value for ref in record.get('dialogue_refs',[])+record.get('alternate_refs',[])
                        for value in ref if isinstance(value,str) and value in records}
            if sid in changed or references & changed:linked.update({sid}|references)
    return sorted(changed),sorted(linked)


def decisions(raw, allowed):
    from .response_json import decode_response
    from .source_review import _canonical_id
    obj,_=decode_response(raw);allowed=set(allowed)
    unchanged={_canonical_id(sid,allowed) for sid in obj.get('unchanged_ids',[])}
    patches=set()
    for item in obj.get('patches',[]):
        sid=_canonical_id(item['source_line_id'],allowed)
        (unchanged if item.get('unchanged') is True else patches).add(sid)
    return sorted(patches),sorted(unchanged)


def control(review, source):
    current=review.get('round_control')
    sha=native.digest(source)
    if not isinstance(current,dict) or current.get('policy')!=POLICY or current.get('source_sha')!=sha:
        current={'policy':POLICY,'source_sha':sha,'seen_reviews':[], 'adjudicated':[]}
        review['round_control']=current
    return current


def issue_signature(source, spans, contract, issues):
    return native.digest({**input_binding(source,spans,contract),
                          'issues':sorted({native.digest(issue) for issue in issues})})


def conflict(review,source,spans,contract,issues,reason):
    state=control(review,source);signature=issue_signature(source,spans,contract,issues)
    state['repeated_issues']=len(issues)
    if signature in state['adjudicated'] or state.get('adjudication_used'):
        state.pop('pending_adjudication',None)
        state['blocked']={'signature':signature,'reason':reason+'；一次集中冲突裁决后仍无有效进展，已停止自动重试。'}
    else:
        state['pending_adjudication']={'signature':signature,'reason':reason,'issues':copy.deepcopy(issues)}
    return state


def observe_review(review,source,spans,contract,issues):
    if not issues:return
    state=control(review,source);signature=issue_signature(source,spans,contract,issues)
    if state.get('adjudication_used') and set(state.get('adjudicated_issue_keys',[])) & {native.digest(issue) for issue in issues}:
        conflict(review,source,spans,contract,issues,'集中裁决后独立复核仍报告相同问题')
    elif signature in state['seen_reviews']:
        conflict(review,source,spans,contract,issues,'相同原稿、候选结果和问题集合再次出现')
    else:state['seen_reviews'].append(signature)


def mark_adjudicated(review,source,request):
    value=request.get('conflict_adjudication')
    if value:
        state=control(review,source)
        from .source_review import repair_issues
        state['adjudicated_issue_keys']=sorted({native.digest(issue) for issue in repair_issues(request)})
        if value not in state['adjudicated']:state['adjudicated'].append(value)
        state['adjudication_used']=True
        state.pop('pending_adjudication',None)


def progress(project,flow=None):
    """Read only an already-loaded project; never fetch history or full jobs."""
    from .source_draft import lines
    source=project.get('source') or {};staging=project.get('draft_staging') or {}
    review=staging.get('independent_review') or {};state=review.get('round_control') or {}
    text=source.get('text') or ''
    counts=review.get('round_progress') or {};total=len(lines(text)) if isinstance(text,str) and text.strip() else 0
    saved=project.get('draft_review_progress') or {}
    if not review and saved.get('source_text_sha')==native.digest(source.get('text') or ''):
        counts=saved.get('counts') or {}
    pending=len(review.get('issues') or [])
    phase=('blocked' if state.get('blocked') else 'adjudication' if state.get('pending_adjudication')
           else 'repair' if review and pending and review.get('cursor')==total
           else 'review' if review else 'translation' if staging.get('translation')
           else 'arrange' if staging else 'complete' if project.get('draft',{}).get('confirmed') else 'pending')
    labels={'blocked':'等待处理','adjudication':'集中冲突裁决','repair':'合并修正','review':'整轮复核',
            'translation':'对白翻译','arrange':'制作稿整理','complete':'制作稿已完成','pending':'等待制作稿'}
    queue=review.get('review_scope_queue') or []
    checked=counts.get('checked_lines',0 if queue else min(review.get('cursor',0),total)) if review else total if phase in ('complete','translation') else 0
    scope_total=counts.get('total_lines',sum(b-a for a,b in queue) if queue else total) if review else total
    return {'title':'制作稿主任务','phase':phase,'label':labels[phase],
            'round':review.get('repair_round',saved.get('round',0)),
            'checked_lines':checked,'total_lines':scope_total, 'pending_issues':pending,
            'changed_lines':len(counts.get('changed_ids',[])), 'unchanged_lines':len(counts.get('unchanged_ids',[])),
            'repeated_issues':state.get('repeated_issues',0),
            'no_progress_reason':(state.get('blocked') or state.get('pending_adjudication') or {}).get('reason'),
            'complete':phase=='complete'}
