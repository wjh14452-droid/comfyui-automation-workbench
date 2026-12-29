"""Normalize provider errors at the transport boundary. Never scan generated dialogue."""
import re

EPISODE_RULES = 'R52_SOURCE_EPISODE_V1'
QUOTA = 'quota_exhausted'
AUTH = 'authentication_or_permission'
CONTENT = 'content_restriction'
BLOCKING = frozenset((QUOTA, AUTH, CONTENT))
_TERMINAL = ('FAILED', 'UNKNOWN', 'NEEDS_USER_ACTION')
_CONTENT_CODES = frozenset(('content_filter','content_policy_violation','content_restricted','safety_blocked'))
_QUOTA_CODES = frozenset((
    'insufficient_quota','quota_exhausted','billing_hard_limit_reached','insufficient_balance',
    'insufficient_credits','credit_balance_too_low','balance_not_enough','insufficient_funds',
    'account_balance_insufficient','pre_consume_token_quota_failed','payment_required',
))
_QUOTA_MESSAGE = re.compile(
    r'(?:额度|余额|可用积分|配额|点数|余量)(?:已|已经|可用|严重)*[ \t]*(?:不足|耗尽|用尽|用完|为[ ]*0(?:\D|$)|不够)'
    r'|(?:exceeded your current quota|insufficient[ _-]+(?:quota|balance|credits?|funds)|billing hard limit reached)'
    r'|(?:quota|credits?|balance)(?: is| has been| already)?[ _-]+(?:exhausted|depleted|insufficient|too low|used up)'
    r'|(?:out of credits|no (?:credits?|balance) (?:left|remaining))', re.I)
_RATE = re.compile(r'per (?:minute|second)|requests?/min|\b(?:rpm|tpm|rps|rate_limit_exceeded)\b|每分钟|每秒', re.I)


def classify_error(value, status=None):
    """Only call on an error object or the body of a failed HTTP request."""
    error = value.get('error', value) if isinstance(value, dict) else value
    fields = error if isinstance(error, dict) else {'message': error}
    codes = {str(fields.get(k, '')).strip().casefold() for k in ('code','type')}
    message = str(fields.get('message') or '')[:4096]
    if codes & _QUOTA_CODES or status == 402:
        return QUOTA
    if not _RATE.search(' '.join((*codes, message))) and (
            _QUOTA_MESSAGE.search(message) or 'quota_exceeded' in codes
            or (status in (401,403) and 'quota exceeded' in message.lower())):
        return QUOTA
    if codes & _CONTENT_CODES:
        return CONTENT
    if status in (401,403) or codes & {'invalid_api_key','authentication_error','permission_denied'}:
        return AUTH
    return None


def block(job):
    diagnostic = ((job or {}).get('artifacts') or {}).get('diagnostic') or {}
    category = diagnostic.get('category')
    if category in BLOCKING:
        return category
    return classify_error(diagnostic.get('upstream_error'), diagnostic.get('http_status'))


def account_failure(job):
    if job and job.get('status') in _TERMINAL and not job.get('published'):
        category = block(job)
        if category in (QUOTA, AUTH):
            return category
    return None


def hold(flow, project, job):
    """Update in the same transaction as the failed job. Siblings already in flight may save."""
    category = account_failure(job)
    if not category or flow.get('project_id') != project['id'] or job.get('project_id') != project['id']:
        return False
    if flow.get('status') not in ('ACTIVE','REVIEW','PAUSED'):
        return False
    if job['id'] != flow.get('job_id') and job['id'] not in (flow.get('job_ids') or ()):
        return False
    previous = flow.get('account_hold') or {}
    if previous.get('category') == QUOTA and category != QUOTA:
        return True
    message = ('文本接口额度已耗尽，已暂停本流程。补充额度后可从未完成处继续。' if category == QUOTA
               else '文本接口鉴权或权限异常，已暂停本流程。恢复权限后可继续。')
    flow.update(status='PAUSED', version=project['version'], error=message,
                account_hold={'category':category, 'job_id':job['id']})
    return True


def held_ids(flows):
    # A pre-upgrade paused run has no account marker. Its unclaimed siblings
    # are still paused, even before the first page refresh after restart.
    from .continuous_text import enabled
    return {jid for flow in flows.values() if flow.get('status')=='PAUSED' and (flow.get('account_hold') or enabled(flow))
            for jid in [flow.get('job_id'), *(flow.get('job_ids') or ())] if jid}


def _resume_job(auto, project, source, rid):
    """Recompile an unfilled legacy first delivery only. A patch or a page
    retains its frozen basis and all previously accepted units on resume."""
    from .transient_retry import copy_request_job
    from .text_delivery_pages import KEY
    request=source.get('request') or {}
    if (source['kind'] not in ('storyboard','video_prompts') or not source.get('episode_id')
            or source.get('episode_input_rules') == EPISODE_RULES
            or any(source.get(k) for k in ('run_attempts','batch_retry_of','auto_repair_of_job_id',
                       'expansion_repair_source_id','restriction_source_job_id','raw','published'))
            or KEY in request or request.get('patch_contract') or request.get('original_request')):
        return copy_request_job(source,rid)
    body=dict(kind=source['kind'],episode_id=source['episode_id'],expected_version=project['version'],request_id=rid)
    if source['kind']=='video_prompts':
        body['segment_ids']=source.get('requested_segment_ids') or source['segment_ids']
    result=auto._start_job(project['id'],body)
    return auto.store.state['jobs'][result['job']['id']]


def resume_account(auto, flow, project, ids):
    """Only the explicit resume operation can reopen a rejected request."""
    from .continuous_text import _current, enabled
    from .store import FlowError
    from .maintenance import require_writable
    if not enabled(flow):
        return False
    state = auto.store.state
    jobs = state['jobs']
    failed = [jobs[jid] for jid in ids if account_failure(jobs.get(jid))]
    if not failed:
        if flow.get('account_hold'):
            raise FlowError('AUTO_RETRY_TARGET_CHANGED','原任务状态已变化，请刷新。',409)
        return False
    require_writable(auto.store.root)
    for src in failed:
        if src.get('status') != 'FAILED' or not _current(auto, project, src):
            raise FlowError('AUTO_RETRY_TARGET_CHANGED','额度暂停后，原请求状态、输入或接口已变化。',409)
    for src in failed:
        parent = src['id']
        rid = 'auto:'+flow['id']+':account:'+parent
        key = project['id']+':'+rid
        if key in state['requests']:
            raise FlowError('AUTO_RETRY_TARGET_CHANGED','此请求已恢复，请刷新。',409)
        retry = _resume_job(auto, project, src, rid)
        for field in ('run_root_id','run_attempts','run_policy','batch_policy','continuous_base_system',
                      'require_bounded_storyboard_repair','expansion_repair_source_id','gap_attempt_counted'):
            if field in src:
                retry[field] = src[field]
        jid = retry['id']
        retry.update(batch_retry_of=parent, recovery_method='resume_account')
        src['batch_retry_id'] = jid
        jobs[jid] = retry
        state['requests'][key] = jid
        if flow.get('job_id') == parent:
            flow['job_id'] = jid
        if parent in flow.get('job_ids',()):
            flow['job_ids'] = [jid if k == parent else k for k in flow['job_ids']]
        flow.setdefault('whole_batch_retries',{})[parent] = jid
        flow.get('service_retry_deadlines',{}).pop(parent, None)
    flow.pop('account_hold',None)
    flow.update(status='ACTIVE', version=project['version'], error=None)
    return True
