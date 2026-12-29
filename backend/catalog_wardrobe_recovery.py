"""Scope checks for replaying a completed whole-series wardrobe receipt."""

from . import native
from .catalog_wardrobe import FINAL_MODE


def is_finalization(job):
    return (job.get('kind') == 'plan_catalog'
            and (job.get('request') or {}).get('catalog_wardrobe_finalize') == FINAL_MODE)


def matches_current(project, job):
    request = job['request']
    payload = request.get('payload') or {}
    staging = project.get('planning_staging') or {}
    frozen = staging.get('frozen') or {}
    draft = project.get('draft') or {}
    if (not draft.get('confirmed') or draft.get('source_stale')
            or staging.get('batches') or frozen.get('daily_wardrobe_policy') != FINAL_MODE
            or frozen.get('daily_wardrobe_final') == FINAL_MODE
            or not payload.get('catalog_sha256') or payload['catalog_sha256'] != frozen.get('catalog_sha256')):
        return False
    current = [(row['episode_id'], row['locked_version']) for row in native.rows_for(project)]
    requested = [(row.get('episode_id'), row.get('locked_version'))
                 for row in request.get('catalog_validation_sources', payload.get('confirmed_sources', ()))]
    batch = job.get('batch_episode_ids') or ()
    return (bool(current) and current == requested and dict(current) == frozen.get('source_versions')
            and len(batch) == len(current) and set(batch) == set(dict(current)))


def paused_failure(flow, job):
    return (flow.get('status') == 'PAUSED' and flow.get('stage') == 'plan'
            and flow.get('plan_phase') == 'catalog' and flow.get('project_id') == job.get('project_id')
            and flow.get('job_id') == job.get('id') and not flow.get('job_ids') and failed_response(job))


def failed_response(job):
    return (is_finalization(job) and job.get('status') == 'FAILED'
            and job.get('stage') == 'response_format' and not job.get('published'))


def first_request_id(flow, current):
    value = str(current.get('request_id') or '')
    parts = value.split(':')
    digest = ((current.get('request') or {}).get('payload') or {}).get('catalog_sha256')
    if (len(parts) == 7 and parts[:3] == ['auto', flow['id'], 'wardrobe']
            and parts[3].startswith('v') and parts[3][1:].isdigit()
            and isinstance(digest, str) and parts[4] == digest[:24]
            and parts[5].isdigit() and parts[6] == '1'):
        return value[:-1] + '0'
    return None


def previous_attempt(flow, current, source):
    original_id = first_request_id(flow, current)
    declared_parent = current.get('catalog_wardrobe_retry_of_job_id')
    source_digest = ((source.get('request') or {}).get('payload') or {}).get('catalog_sha256')
    current_digest = ((current.get('request') or {}).get('payload') or {}).get('catalog_sha256')
    return (paused_failure(flow, current) and original_id is not None and failed_response(source)
            and bool(source.get('raw')) and source.get('request_id') == original_id
            and declared_parent in (None, source.get('id'))
            and source.get('project_id') == current.get('project_id')
            and source.get('batch_episode_ids') == current.get('batch_episode_ids')
            and source_digest == current_digest)
