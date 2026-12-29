"""Preserve explicit screenplay timing as issued source evidence."""
import re
import math

LEGACY_CONTRACT = 'SCREENPLAY_SCENE_TIMING_V1'
CONTRACT = 'SCREENPLAY_SCENE_TIMING_V2'
SCENE = re.compile(r'^\s*(?:#{1,6}\s*)?(?:\d{1,3}\s*[-—－.]\s*\d{1,3}|第\s*[零〇一二三四五六七八九十百\d]+\s*[场幕]|场(?:次|景)?\s*[:：]?\s*[零〇一二三四五六七八九十百\d]+|scene\s*[:：]?\s*[\w一二三四五六七八九十]+)', re.I)
SPAN = re.compile(r'[（(【\[]?\s*(\d{1,3})(?:[:：]|分)(\d{1,2})秒?\s*[-－–—~～至]\s*(\d{1,3})(?:[:：]|分)(\d{1,2})秒?\s*[）)】\]]?')


def prepare(request):
    if request.get('screenplay_timing_contract'):
        return
    ranges, invalid, scene_ids, annotated_ids = [], [], [], set()
    payload = request['payload']
    hinted = {row.get('paragraph_id') for row in payload.get('source_scene_header_hints', []) if row.get('paragraph_id')}
    for unit in payload.get('source_units', []):
        text = unit.get('text', '')
        kind, pid = unit.get('kind'), unit.get('paragraph_id')
        if unit.get('analysis_only') or kind == 'dialogue' or not pid:
            continue
        if not (kind == 'scene' or pid in hinted or (kind in (None, 'unknown') and SCENE.match(text))):
            continue
        scene_ids.append(pid)
        for match in SPAN.finditer(text):
            annotated_ids.add(pid)
            start_m, start_s, end_m, end_s = map(int, match.groups())
            start, end = start_m * 60 + start_s, end_m * 60 + end_s
            row = {'paragraph_id':unit['paragraph_id'], 'start_seconds':start,
                   'end_seconds':end, 'original':match.group().strip()}
            if start_s >= 60 or end_s >= 60 or end <= start:
                invalid.append({**row, 'reason':'invalid_time_range'})
            else:
                ranges.append(row)
    if not ranges and not invalid:
        return
    ordered = sorted(ranges, key=lambda row: row['start_seconds'])
    overlaps = [{'first_paragraph_id':a['paragraph_id'], 'second_paragraph_id':b['paragraph_id']}
                for i,a in enumerate(ordered) for b in ordered[i+1:]
                if a['end_seconds'] > b['start_seconds']]
    out_of_order = [{'first_paragraph_id':a['paragraph_id'], 'second_paragraph_id':b['paragraph_id']}
                    for a,b in zip(ranges, ranges[1:]) if b['start_seconds'] < a['start_seconds']]
    missing = [pid for pid in scene_ids if pid not in annotated_ids]
    reliable = bool(ordered) and not overlaps and not invalid and not out_of_order
    complete = reliable and not missing
    duration = ordered[-1]['end_seconds'] - ordered[0]['start_seconds'] if complete else None
    lower_bound = sum(row['end_seconds'] - row['start_seconds'] for row in ordered) if reliable else None
    request['payload']['screenplay_timing'] = {'ranges':ranges, 'invalid_ranges':invalid,
        'overlaps':overlaps, 'out_of_order':out_of_order,
        'coverage':{'scene_count':len(scene_ids), 'annotated_scene_count':len(annotated_ids),
                    'unannotated_paragraph_ids':missing, 'complete':complete},
        'status':('consistent' if complete else 'partial') if reliable else 'needs_review',
        'duration_seconds':duration, 'minimum_covered_span_seconds':lower_bound}
    # Issued only on new requests. Frozen receipts retain their original contract.
    bound = duration if duration is not None else lower_bound
    if bound is not None:
        request['payload']['screenplay_timing']['minimum_output_seconds'] = math.ceil(bound / 10) * 10
    request['screenplay_timing_contract'] = CONTRACT
    schema = request['response_format']['json_schema']['schema']
    schema['properties']['timing_adjustment_reason'] = {
        'type':'string', 'description':'Explain any source-supported timing uncertainty or needed extension; otherwise empty.'}
    if 'timing_adjustment_reason' not in schema['required']:
        schema['required'].append('timing_adjustment_reason')
    request['system'] += (
        '\nSCREENPLAY_SCENE_TIMING_V2: screenplay_timing records explicit source scene time ranges and any invalid or overlapping evidence. '
        'When status is needs_review, the evidence is ambiguous; do not invent a single authoritative total or discard any source action; provide a concrete explanation in timing_adjustment_reason. '
        'When status is partial, duration_seconds is not the episode total: minimum_covered_span_seconds is only a lower bound from marked scenes; do not compress that lower bound and preserve the unmarked scenes as well. '
        'Plan all dialogue, pauses, reactions, movement and visible actions at natural speed. '
        'When a consistent duration is supplied, do not compress it or omit events to fit fewer ten-second segments; '
        'extend naturally for complete dialogue and actions where necessary. timing_adjustment_reason may explain uncertainty or extension, '
        'but does not authorize compressing the stated span. '
        'If minimum_output_seconds is supplied, allocate at least that many seconds in complete ten-second segments (105 source seconds require at least 110 output seconds); this is a floor, not a target or permission to omit unmarked scenes. '
        'Every source-required visible action and its relevant result must appear in an appropriate shot, not only in end_state or a paragraph reference. '
        'Place source-supported memory context in an appropriate shot, performance or original speech. Review the whole episode before returning it.'
    )


def check(obj, request):
    contract = request.get('screenplay_timing_contract')
    if contract not in (CONTRACT, LEGACY_CONTRACT):
        return
    timing = request['payload']['screenplay_timing']['duration_seconds']
    evidence = request['payload']['screenplay_timing']
    if contract == CONTRACT and evidence.get('status') == 'needs_review':
        reason = obj.get('timing_adjustment_reason', '')
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError('原稿时长标注存在冲突或无效值，请在 timing_adjustment_reason 中说明依据。')
    if timing is None:
        timing = evidence.get('minimum_covered_span_seconds') if contract == CONTRACT else None
        if timing is None:return
    actual = sum(item.get('segment', item).get('duration', 0) for item in obj.get('segments', []))
    reason = obj.get('timing_adjustment_reason', '')
    if contract == LEGACY_CONTRACT:
        if abs(actual - timing) > 10 and not reason.strip():
            raise ValueError(f'原稿标注约{timing}秒，分镜仅{actual}秒；请完整重排整集或说明调整依据。')
    elif (actual + 1e-6 < evidence['minimum_output_seconds']
          if isinstance(evidence.get('minimum_output_seconds'), (int, float)) else timing - actual > 10):
        scope = '的已标场景合计下限' if evidence.get('status') == 'partial' else ''
        raise ValueError(f'原稿标注约{timing}秒{scope}，分镜仅{actual}秒；请保留全部对白与动作并完整重排整集。')
