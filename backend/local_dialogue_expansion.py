"""Register locally authored translations through the real expansion validator."""
import copy
import json
import re
import time
import uuid

from . import dialogue_supplement, native, storyboard_expansion
from .maintenance import require_writable
from .store import FlowError


def _scope(project, episode_id):
    if (project.get('deleted_at') or not dialogue_supplement.active(project, episode_id)
            or not storyboard_expansion.plan_current(project, episode_id)):
        raise FlowError('LOCAL_EXPANSION_SCOPE', '本集没有已生效的对白回补分镜。', 422)
    ids = {f'SEG{number:04d}' for number in dialogue_supplement.CHANGED[episode_id]}
    payload = native.storyboard_payload(project, episode_id)
    return {sid: storyboard_expansion.segment_fingerprint(project, episode_id, sid, payload)
            for sid, _ in storyboard_expansion.segment_rows(project['storyboards'][episode_id]) if sid in ids}, payload


def inspect(engine, project_id, episode_id):
    with engine.store.read_context():
        row = engine.store.connection.execute('select document from projects where id=?', (project_id,)).fetchone()
        if not row:
            raise FlowError('NOT_FOUND', '项目不存在。', 404)
        project = json.loads(row[0])
        permitted, payload = _scope(project, episode_id)
        return {'version': project['version'], 'episode_id': episode_id,
                'segments': {sid: {'input_sha256': fingerprint,
                                   'missing': not storyboard_expansion.expansion_matches(project, episode_id, sid, payload)}
                             for sid, fingerprint in permitted.items()}}


def save(engine, project_id, episode_id, body):
    store = engine.store
    with store.project_write(project_id):
        require_writable(store.root)
        project = store.project(project_id)
        permitted, payload = _scope(project, episode_id)
        request_id = body.get('request_id')
        result = body.get('result')
        expected = body.get('expected_input_sha256')
        if (not isinstance(request_id, str) or not re.fullmatch(r'local-dialogue-expansion:[A-Za-z0-9:_-]{1,160}', request_id)
                or not isinstance(result, dict) or not isinstance(expected, dict) or not expected
                or any(sid not in permitted or permitted[sid] != value for sid, value in expected.items())):
            raise FlowError('LOCAL_EXPANSION_INPUT_CHANGED', '本地提示词的目标或锁定输入不匹配。', 409)
        identity = project_id + ':' + request_id
        content_sha = native.digest([episode_id, expected, result])
        previous = store.state['requests'].get(identity)
        if previous:
            store.load_scoped_jobs(project_id=project_id, ids=[previous])
            job = store.state['jobs'][previous]
            if job.get('request', {}).get('local_content_sha256') != content_sha:
                raise FlowError('REQUEST_ID_CONFLICT', '本地保存编号已用于不同内容。', 409)
            return {'version': project['version'], 'job_id': previous, 'segment_ids': job['segment_ids'], 'replayed': True}
        store.expected(project, body)
        ids = list(expected)
        if any(storyboard_expansion.expansion_matches(project, episode_id, sid, payload) for sid in ids):
            raise FlowError('LOCAL_EXPANSION_PRESENT', '已有可用的展开内容，请刷新待展开分镜。', 409)
        existing = list(store.connection.execute(
            """select id,status,json_extract(document,'$.segment_ids') targets from jobs
               where project_id=? and kind='video_prompts' and json_extract(document,'$.episode_id')=?
                 and status in ('QUEUED','RUNNING','UNKNOWN')""", (project_id, episode_id)))
        requested = set(ids)
        overlapping = [row for row in existing if requested.intersection(json.loads(row['targets'] or '[]'))]
        if any(row['status'] in ('QUEUED', 'RUNNING') for row in overlapping):
            raise FlowError('JOB_IN_PROGRESS', '选中的分镜仍有正在执行的提示词任务。', 409)
        parsed = storyboard_expansion.parse(result, episode_id, ids, project,
                                            response_contract=storyboard_expansion.TRANSLATED_RESPONSE_CONTRACT)
        if parsed['issues'] or parsed['missing_segment_ids']:
            raise FlowError('LOCAL_EXPANSION_FORMAT', '本地展开未通过绑定或结构校验。', 422, parsed)
        snapshot = copy.deepcopy(project)
        at = time.time()
        job = {'id': 'JOB_' + uuid.uuid4().hex, 'project_id': project_id, 'request_id': request_id,
               'kind': 'video_prompts', 'episode_id': episode_id, 'segment_ids': ids, 'requested_segment_ids': ids,
               'status': 'SUCCEEDED', 'stage': 'completed', 'published': True, 'created_at': at, 'started_at': at,
               'finished_at': at, 'base_version': project['version'], 'dispatch_count': 0, 'physical_dispatch_count': 0,
               'fixture_dispatch_count': 0, 'usage': {}, 'raw_available': True, 'error': None,
               'request': {'response_contract': storyboard_expansion.TRANSLATED_RESPONSE_CONTRACT,
                           'local_content_sha256': content_sha, 'api_calls': 0},
               'input_snapshot': snapshot, 'raw': json.dumps(result, ensure_ascii=False),
               'technical': parsed, 'expansion_input_sha256': expected,
               'artifacts': {'local_only': True, 'api_calls': 0, 'source': 'manual_director_plan_translation',
                             'preserved_unknown_job_ids': [row['id'] for row in overlapping]}}
        store.checkpoint(project, 'local_dialogue_expansion:' + episode_id)
        if storyboard_expansion.apply(project, job, parsed) != ids:
            raise FlowError('LOCAL_EXPANSION_INPUT_CHANGED', '保存期间锁定分镜上下文已变化。', 409)
        store.state['jobs'][job['id']] = job
        store.state['requests'][identity] = job['id']
        store.save()
        return {'version': project['version'], 'job_id': job['id'], 'segment_ids': ids, 'replayed': False,
                'preserved_unknown_job_ids': job['artifacts']['preserved_unknown_job_ids']}
