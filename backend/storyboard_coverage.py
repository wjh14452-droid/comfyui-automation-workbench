"""Source-reference coverage, without judging narrative content."""
MARKER = 'SOURCE_ACTION_ANCHOR_COVERAGE_V1'
INSTRUCTION = ('\n'+MARKER+': For every non-analysis-only source unit whose kind is action, '
               'include its paragraph_id in source_paragraph_ids of at least one relevant shot. '
               'A source paragraph may span many shots or segments, and a shot may cite multiple paragraphs. '
               'These are reference anchors, not proof that the action was faithfully depicted. '
               'Preserve the original chronological story and dialogue.\n')

def enabled(request):
    """Only legacy receipts discover this policy in prompt text."""
    return request.get('source_action_coverage') == MARKER or MARKER in request.get('system','')


def missing_actions(obj, request):
    if not enabled(request): return []
    source=request.get('payload',{}).get('source_units',[])
    required={u.get('paragraph_id') for u in source if u.get('kind')=='action' and not u.get('analysis_only') and u.get('paragraph_id')}
    seen={pid for item in obj.get('segments',[]) for shot in item.get('segment',item).get('shots',[]) for pid in shot.get('source_paragraph_ids',[])}
    from .storyboard_transitions import boundaries, link
    payload=request.get('payload',{})
    # Repair diagnostics can run before the parser has attached the edges.
    markers={pid for pid,_,_ in boundaries(payload)}
    if markers:
        required.update(markers)
        seen.update(link(obj,payload))
    return sorted(required-seen)


def check(obj, request, *, check_actions=True):
    from .dialogue_boundaries import check as check_boundaries
    check_boundaries(obj, request)
    missing=missing_actions(obj,request)
    if missing:raise ValueError('分镜缺少动作来源段落引用：'+','.join(missing))
    if not enabled(request): return
    from .source_content import action_issues
    if not check_actions:return
    issues = action_issues(obj, request.get('payload', {}))
    if issues:raise ValueError(issues[0]['detail'])
