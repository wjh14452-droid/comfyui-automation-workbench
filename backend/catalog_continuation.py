"""Extract proven records from an unfinished, normally terminated catalog response."""
from collections import Counter
import json
import re

from .catalog_contract import decode_catalog
from .catalog_evidence import evidence_lists, is_reference, normalize_catalog_evidence
from .planning_batches import (
    apply_catalog_delta, catalog_group_issues, freeze_catalog, normalize_anonymous_crowds,
    normalize_fixed_group_owners,
)
from .response_json import _consistent_pairs


# Initial catalog planning consumes whole episodes, up to eight per request.
MAX_CATALOG_BATCH_EPISODES = 8
TARGET_REPLY_CHARS = 48000
BATCH_POLICY = 'R52_BOUNDED_CATALOG_BATCH_V1'


def batch_limit(sources, capacity, requested=None, *, split=False):
    limits = [MAX_CATALOG_BATCH_EPISODES]
    if type(requested) is int and requested > 0:
        limits.append(requested)
    if split:
        limits.append((len(sources)+1)//2)
    output = capacity.get('output_tokens')
    if type(output) is int and output > 0:
        limits.append(max(1, (output*3//4)//1400))
    return min(limits)


def observed_batch_limit(job, capacity, current=None):
    count = len(job.get('batch_episode_ids') or ())
    if not count:
        return current
    caps = [current] if type(current) is int and current > 0 else [MAX_CATALOG_BATCH_EPISODES]
    chars = len(job.get('raw') or '')
    if chars > TARGET_REPLY_CHARS:
        caps.append(max(1, TARGET_REPLY_CHARS*count//chars))
    usage = job.get('usage') or {}
    used = usage.get('output_tokens') or usage.get('completion_tokens')
    ceiling = capacity.get('output_tokens')
    if type(ceiling) is int and ceiling > 0 and type(used) is int and used > ceiling*3//4:
        caps.append(max(1, (ceiling*3//4)*count//used))
    return min(caps)


def can_reuse(flow, job):
    # Continue the current job chain; an explicitly excluded prior run cannot be
    # made current by a wire-policy flag. Legacy repairs may store it at the root.
    if not flow.get('fresh_plan_no_failed_reuse'):return True
    if job.get('id') in (flow.get('retry_job_ids') or ()):return False
    if flow.get('job_id') and flow['job_id']!=job.get('id'):return False
    req=job.get('request') or {}
    parent=job.get('auto_repair_of_job_id')
    if parent and parent in (flow.get('retry_job_ids') or ()):return False
    if req.get('catalog_batch_policy')==BATCH_POLICY:return True
    return bool(parent and parent not in (flow.get('retry_job_ids') or ())
                and req.get('catalog_patch_contract')
                and (req.get('original_request') or {}).get('catalog_batch_policy')==BATCH_POLICY)


def current_planning_receipt(flow,job):
    """A new full run excludes old receipts, not its own active relationship result."""
    if not flow.get('fresh_plan_no_failed_reuse'):return True
    if job.get('kind')=='plan_catalog':return can_reuse(flow,job)
    if job.get('kind') not in ('plan_rel_batch','plan_prop_evidence','plan_props'):
        return False
    jid=job.get('id')
    excluded=flow.get('retry_job_ids') or ()
    if (not jid or flow.get('job_id')!=jid or jid in excluded
            or flow.get('project_id')!=job.get('project_id')):
        return False
    rid=str(job.get('request_id') or '')
    parent=job.get('service_retry_of_job_id')
    if parent:
        # A transport retry receives a new request ID. Require the current
        # flow's own mapping in addition to the child's link to its parent.
        return (parent!=jid and parent not in excluded
                and (flow.get('service_retries') or {}).get(parent)==jid
                and rid==f'service-retry:{parent}:1')
    return rid.startswith('auto:'+str(flow.get('id'))+':')


def reduced_batch_limit(job, previous=None):
    width=len(job.get('batch_episode_ids') or ())
    if width <= 1:
        return previous
    reduced=(width+1)//2
    return min(previous,reduced) if type(previous) is int and previous>0 else reduced


def eligible(job):
    request = job.get('request') or {}
    if (job.get('kind')!='plan_catalog' or job.get('send_state')!='TERMINAL'
            or not job.get('raw') or not request.get('catalog_wire_contract')
            or job.get('catalog_reconcile') or request.get('catalog_review_only') or request.get('catalog_wardrobe_finalize')
            or request.get('catalog_patch_contract')):
        return False
    status=job.get('status')
    diagnostic=(job.get('artifacts') or {}).get('diagnostic') or {}
    if status=='FAILED':
        invalid_json=job.get('stage')=='response_format' and (
            job.get('catalog_validation') or {}).get('category')=='invalid_json'
        return invalid_json or diagnostic.get('category') in ('output_truncated','upstream_unavailable')
    if status=='UNKNOWN':
        from .transient_retry import interrupted_response
        return interrupted_response(diagnostic)
    return False


def _ends_mid_value(text, error):
    suffix = text[error.pos:]
    return (not suffix or (error.msg == 'Unterminated string starting at'
                           and suffix.count('"') - suffix.count('\\"') == 1)
            or (error.msg == 'Expecting value' and
                any(word.startswith(suffix) for word in ('true', 'false', 'null')))
            or (error.msg == 'Expecting value' and suffix == '-')
            or (error.msg == "Expecting ',' delimiter" and
                bool(re.fullmatch(r'(?:\.|(?:\.\d+)?[eE][+-]?)', suffix))))


def complete_rows(raw, fields=('new_assets', 'existing_updates'), *, object_fields=()):
    """Read closed rows and declared root objects from an unfinished response."""
    text = raw.strip().lstrip('\ufeff').lstrip()
    if text.startswith('```'):
        _, _, text = text.partition('\n')
        text = text.strip()
    result = {field: [] for field in fields}
    result.update({field: {} for field in object_fields})
    decoder = json.JSONDecoder(object_pairs_hook=_consistent_pairs)
    seen = set()
    idx = 0

    def at():
        nonlocal idx
        while idx < len(text) and text[idx].isspace():
            idx += 1
        return text[idx:idx+1]

    def take(value):
        nonlocal idx
        if at() != value:
            return False
        idx += 1
        return True

    if not take('{'):
        return None
    try:
        while at():
            if at() == '}':
                return None
            key, idx = decoder.raw_decode(text, idx)
            if not isinstance(key, str) or key not in result or key in seen:
                return None
            seen.add(key)
            if not take(':'):
                return result if not at() else None
            if key in object_fields:
                if at()!='{':
                    return result if not at() else None
                try:
                    result[key], idx = decoder.raw_decode(text, idx)
                except json.JSONDecodeError as error:
                    if _ends_mid_value(text, error) or error.pos>=len(text):
                        return result
                    raise
                if not take(','):
                    return result if not at() else None
                continue
            if not take('['):
                return result if not at() else None
            if not take(']'):
                while at():
                    if at() != '{':
                        return None
                    row, idx = decoder.raw_decode(text, idx)
                    result[key].append(row)
                    if take(']'):
                        break
                    if not take(','):
                        return result if not at() else None
            if not take(','):
                return result if not at() else None
    except json.JSONDecodeError as error:
        return result if _ends_mid_value(text, error) else None
    except (ValueError, RecursionError):
        return None
    return result


def recover(job, prior, previous_versions):
    if not eligible(job):
        return None
    wire = complete_rows(job.get('raw') or '')
    if not wire:
        return None
    request = job['request']
    sources = request['payload']['confirmed_sources']
    episode_ids = {row['episode_id'] for row in sources}
    existing = {row['asset_id']: row for row in prior}
    location_ids = {aid for aid, row in existing.items() if row.get('asset_type')=='LOCATION'}
    rejected = []
    candidate = {'new_assets': [], 'existing_updates': []}
    for field, rows in wire.items():
        counts = Counter(row.get('asset_id') for row in rows if isinstance(row.get('asset_id'), str))
        for wire_row in rows:
            aid = wire_row.get('asset_id')
            try:
                if not isinstance(aid, str) or not aid or counts[aid] != 1 or (
                        (aid in existing) != (field == 'existing_updates')):
                    raise ValueError('资产编号重复、缺失或与已有目录冲突')
                envelope = {key: [wire_row] if key == field else [] for key in candidate}
                from .catalog_contract import validate_frozen_status
                if field == 'new_assets':validate_frozen_status(request,[wire_row])
                decoded, _ = decode_catalog(envelope, request['catalog_wire_contract'], location_ids=location_ids)
                decoded, _, unresolved = normalize_catalog_evidence(decoded, sources)
                row = decoded[field][0]
                usage = row if field == 'existing_updates' else row.get('definition', {}).get('usage_rules') or {}
                if (unresolved or set(usage.get('episode_ids') or ()) - episode_ids
                        or any(not is_reference(ref) for _, refs in evidence_lists(row) for ref in refs)):
                    raise ValueError('原稿证据未定位或超出本批范围')
                candidate[field].append(row)
            except (ValueError, TypeError, KeyError, AttributeError) as error:
                rejected.append({'asset_id': aid if isinstance(aid, str) else None,
                                 'reason': str(error)[:300]})
    candidate, _ = normalize_fixed_group_owners(prior, candidate)
    candidate, _ = normalize_anonymous_crowds(prior, candidate)
    rows = candidate['new_assets']
    while rows:
        assets = [*prior, *rows]
        people = {row['asset_id'] for row in assets if row['asset_type'] == 'CHARACTER'}
        bad = {row['asset_id']: '归属人物未通过本次恢复校验' for row in rows
               if row['asset_type'] == 'LOOK' and row.get('parent_asset_id') not in people}
        for issue in catalog_group_issues(assets):
            bad[issue['asset_id']] = bad[issue['owner_id']] = issue['message']
        removed = [row for row in rows if row['asset_id'] in bad]
        if not removed:
            break
        rejected.extend({'asset_id': row['asset_id'], 'reason': bad[row['asset_id']]} for row in removed)
        rows = [row for row in rows if row['asset_id'] not in bad]
    candidate['new_assets'] = rows
    if not any(candidate.values()):
        return None
    from .catalog_scope_evidence import (constrain_catalog_updates, preserve_approved_room_aliases,
                                         prune_conflicting_location_updates,restore_grounded_character_aliases,
                                         restore_grounded_location_aliases)
    from .source_content import consolidate_locations, project_location_evidence
    candidate,_=restore_grounded_location_aliases(candidate,sources)
    candidate,_=restore_grounded_character_aliases(candidate,sources)
    if request.get('catalog_update_scope_contract'):
        candidate,_=prune_conflicting_location_updates(candidate,prior,sources)
        candidate,audit=constrain_catalog_updates(request,candidate,prior,sources)
        rejected.extend({'asset_id':item['asset_id'],'reason':'地点或既有资产证据不在本批许可范围'}
                        for item in audit if item['code'] in {
                            'catalog_update_outside_scope','catalog_update_evidence_outside_scope'})
    if not any(candidate.values()):
        return None
    catalog = apply_catalog_delta(prior, candidate, unified_contract=True, coverage_sources=sources)
    candidate_locations={row['asset_id'] for row in candidate['new_assets'] if row['asset_type']=='LOCATION'}
    if request.get('catalog_room_review_contract'):
        preserve_approved_room_aliases(catalog,prior,candidate['existing_updates'],sources)
    project_location_evidence(catalog,sources,new_location_ids=candidate_locations)
    catalog,retired=consolidate_locations(catalog,{row['asset_id'] for row in prior},sources)
    rows=[row for row in rows if row['asset_id'] not in retired]
    if catalog == prior:
        return None
    frozen = freeze_catalog(catalog, sources)
    frozen['source_versions'] = dict(previous_versions)
    return frozen, {'source_job_id': job['id'], 'episode_ids': sorted(episode_ids),
                    'retained_ids': [row['asset_id'] for row in rows],
                    'returned_types': sorted({row['asset_type'] for row in rows}),
                    'scope_update_ids': [row['asset_id'] for row in candidate['existing_updates']],
                    'rejected': rejected}


def guide_request(request, recovery):
    payload = request['payload']
    requested = set(payload['zz_catalog_contract']['target_episode_ids'])
    if not recovery or not requested.intersection(recovery['episode_ids']):
        return
    payload['catalog_continuation'] = {
        'retained_asset_count': len(recovery['retained_ids']),
        'returned_types': recovery['returned_types'],
        'rejected_asset_ids': [row['asset_id'] for row in recovery['rejected'] if row['asset_id']],
    }
    request['system'] += (
        '\n上一条目录响应在结束标记前未完成 JSON。existing_assets 已包含离线核验并保留的记录。'
        '以本批原稿核对覆盖，只补缺失的人物、造型、地点、群体和道具；已有资产按该类型的Schema在existing_updates登记新增范围。'
        'returned_types只记录可保留的资产类型，不证明该类型已齐；先补尚未交付的类型及已有角色缺少的造型。'
        'rejected_asset_ids 仅是待核对线索。适用范围和取证仍限本批。'
        '在发送结束前闭合两组数组和根 JSON 对象。')
