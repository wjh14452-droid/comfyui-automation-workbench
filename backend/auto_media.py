"""Opt-in automation helpers. These enqueue only; the worker owns execution.

Callers must retain the same request_id until its complete batch is reconciled.
No operation approves an image, retries a failed generation, or polls providers.
"""
from .media import MediaService
from .store import FlowError


class AutoMedia:
    def __init__(self, engine):
        self.engine = engine
        self.store = engine.store
        self.media = MediaService(engine)

    def summarize(self, pid, job_ids):
        with self.store.lock:
            if not job_ids:
                return {'status': 'PAUSED', 'job_ids': [], 'reason': '任务批次为空。'}
            jobs = [self.store.state['jobs'].get(jid) for jid in job_ids]
            if any(not j or j['project_id'] != pid for j in jobs):
                return {'status': 'PAUSED', 'job_ids': list(job_ids), 'reason': '任务记录缺失或不属于当前项目。'}
            failed = [j for j in jobs if j['status'] not in ('QUEUED', 'RUNNING', 'SUCCEEDED') or (j['status'] == 'SUCCEEDED' and not j.get('published'))]
            for j in jobs:
                if j['status'] != 'SUCCEEDED' or j.get('kind') not in ('media_video', 'media_export'):
                    continue
                try:
                    if self.media._profile('video')['mode'] != j['media_mode'] or self.media._current_job_input(self.store.project(pid), j) != j['media_fingerprint']:
                        raise ValueError('stale')
                    if not j.get('media_outputs'):
                        raise ValueError('missing output')
                    for item in j['media_outputs']:
                        self.media._file(item['relative_path'], item['sha256'])
                except (FlowError, ValueError, KeyError, OSError):
                    return {'status': 'PAUSED', 'job_ids': list(job_ids), 'reason': '视频或导出已过期、文件丢失或模式已变化。'}
            status = 'PAUSED' if failed else 'RUNNING' if any(j['status'] in ('QUEUED', 'RUNNING') for j in jobs) else 'SUCCEEDED'
            return {'status': status, 'job_ids': list(job_ids), 'completed': sum(j['status'] == 'SUCCEEDED' and bool(j.get('published')) for j in jobs),
                    'total': len(jobs), 'reason': failed[0].get('error') or '任务未完整发布，请人工处理原任务。' if failed else ''}

    def _replay(self, pid, request_id, action):
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 200:
            raise FlowError('REQUEST_ID_REQUIRED', '自动流程需要稳定且非空的request_id。', 422)
        old = self.media._state()['requests'].get(pid + ':' + request_id)
        if not old:
            return None
        ids = old.get('job_ids')
        if not ids:
            raise FlowError('REQUEST_ID_CONFLICT', '请求标识已用于审核或没有完整任务记录。', 409)
        expected = 'media_' + action
        if any(self.store.state['jobs'].get(jid, {}).get('kind') != expected for jid in ids):
            raise FlowError('REQUEST_ID_CONFLICT', '自动流程请求标识已用于其他操作。', 409)
        return {**self.summarize(pid, ids), 'replayed': True}

    def images(self, pid, request_id, asset_ids=None, batch_size=8, candidate_count=1, retry_job_ids=()):
        """Submit one dependency-ready batch, then stop for human review.

        A new batch needs a new stable request_id after review. Explicitly rejected
        current candidates may be regenerated; failed/unknown requests may not.
        """
        with self.store.lock:
            try:
                replay = self._replay(pid, request_id, 'image')
                if replay is not None:
                    return replay
                if type(batch_size) is not int or not 1 <= batch_size <= 100:
                    raise FlowError('INVALID_BATCH_SIZE', '图片批次需为1至100项。', 422)
                library = self.media.library(pid)
                rows = library['assets']
                if asset_ids is not None:
                    if not isinstance(asset_ids, list) or not asset_ids or len(set(asset_ids)) != len(asset_ids) or any(not isinstance(a, str) for a in asset_ids):
                        raise FlowError('ASSET_IDS_REQUIRED', '资产范围需要不重复的非空ID列表。', 422)
                    if set(asset_ids) - {r['asset_id'] for r in rows}:
                        raise FlowError('ASSET_NOT_FOUND', '自动流程资产不存在。', 422)
                    rows = [r for r in rows if r['asset_id'] in asset_ids]
                rows = [r for r in rows if r.get('available')]
                if not rows:
                    return {'status': 'PAUSED', 'job_ids': [], 'reason': '没有可绘制资产。'}
                remaining = [r for r in rows if r['image_status'] != 'APPROVED']
                if not remaining:
                    return {'status': 'SUCCEEDED', 'job_ids': [], 'reason': '全部资产已有当前已批准图片。'}
                if any(r['image_status'] == 'PENDING_REVIEW' or any(c.get('current') and c.get('status') == 'APPROVED' for c in r['candidates']) for r in remaining):
                    return {'status': 'REVIEW', 'job_ids': [], 'reason': '请先审核并选用本批图片。'}
                p = self.store.project(pid)
                for row in remaining:
                    rejected = any(c.get('current') and c.get('status') == 'REJECTED' for c in row['candidates'])
                    retryable = any(j.get('id') in retry_job_ids and j.get('asset_id') == row['asset_id'] and j.get('status') == 'FAILED' for j in self.store.state['jobs'].values())
                    if (row['image_status'] == 'FAILED' and not retryable) or (row['image_status'] == 'STALE' and not rejected):
                        return {'status': 'PAUSED', 'job_ids': [], 'reason': '存在失败或过期图片，请先人工处理。'}
                    if rejected or retryable:
                        fingerprint, _ = self.media._image_input(p, row['asset_id'], library['mode'])
                        for job in self.store.state['jobs'].values():
                            if job['project_id'] == pid and job.get('asset_id') == row['asset_id'] and self.media._target_kind(job) == 'media_image' and job.get('media_fingerprint') == fingerprint and job['status'] in ('FAILED', 'UNKNOWN', 'NEEDS_USER_ACTION') and not (job['status'] == 'FAILED' and job['id'] in retry_job_ids):
                                return {'status': 'PAUSED', 'job_ids': [job['id']], 'reason': '当前资产存在失败或未决请求，保留原任务，不自动重发。'}
                ready = [r['asset_id'] for r in remaining if not r['missing']]
                if not ready:
                    return {'status': 'PAUSED', 'job_ids': [], 'reason': '缺少当前提示词或已批准的父身份图片。'}
                selected = ready[:batch_size]
                result = self.media.start_image(pid, {'request_id': request_id, 'expected_version': library['version'],
                    'expected_provider_mode': library['mode'], 'asset_ids': selected, 'candidate_count': candidate_count})
                ids = [j['id'] for j in result['jobs']]
                return {**self.summarize(pid, ids), 'asset_ids': selected, 'replayed': False}
            except Exception as exc:
                return {'status': 'PAUSED', 'job_ids': [], 'reason': str(exc), 'error_code': getattr(exc, 'code', 'AUTO_MEDIA_ERROR')}

    def submit_episode(self, pid, episode_id, request_id, stage='video', retry_job_ids=()):
        """Submit all segments for one episode, or its local ordered export."""
        with self.store.lock:
            try:
                if stage not in ('video', 'export'):
                    raise FlowError('INVALID_STAGE', '只支持视频或导出。', 422)
                replay = self._replay(pid, request_id, stage)
                if replay is not None:
                    if any(self.store.state['jobs'][jid].get('episode_id') != episode_id for jid in replay['job_ids']):
                        raise FlowError('REQUEST_ID_CONFLICT', '请求标识已用于其他集数。', 409)
                    return replay
                p = self.store.project(pid)
                mode = self.media._profile('video')['mode']
                if stage == 'video':
                    plan = self.media._export_input(p, episode_id, mode)
                    # _export_input verifies current fingerprints, selected pointers,
                    # ordered coverage, and the physical file hashes.
                    reused = list(plan.get('selected', {}).values())
                    rows, issues = self.media._segments(p, episode_id, mode)
                    missing_ids = [r['segment_id'] for r in rows if r['segment_id'] not in plan.get('selected', {})]
                    if not missing_ids and plan.get('ready'):
                        return {**self.summarize(pid, reused), 'reused': True}
                    if issues or not rows:
                        return {'status': 'PAUSED', 'job_ids': [], 'reason': '本集分镜或引用尚未齐全。'}
                    # Reuse completed segments but never silently retry a failed
                    # or ambiguous generation with the same current input.
                    for j in self.store.state['jobs'].values():
                        if j['project_id'] != pid or j.get('episode_id') != episode_id or self.media._target_kind(j) != 'media_video' or j.get('segment_id') not in missing_ids:
                            continue
                        if j.get('media_mode') == mode and j['status'] in ('FAILED', 'UNKNOWN', 'NEEDS_USER_ACTION') and not (j['status'] == 'FAILED' and j['id'] in retry_job_ids):
                            if self.media._current_job_input(p, j) == j.get('media_fingerprint'):
                                return {'status': 'PAUSED', 'job_ids': [j['id']], 'reason': '当前分镜已有失败或未决视频，请人工处理原任务。'}
                else:
                    plan = self.media._export_input(p, episode_id, mode)
                    for j in reversed(list(self.store.state['jobs'].values())):
                        if j['project_id'] != pid or j.get('episode_id') != episode_id or j.get('kind') != 'media_export' or j.get('media_mode') != mode or j.get('media_fingerprint') != plan.get('input_sha256'):
                            continue
                        if j['status'] == 'SUCCEEDED' and j.get('published'):
                            try:
                                for output in j.get('media_outputs') or []:
                                    self.media._file(output['relative_path'], output['sha256'])
                                if j.get('media_outputs'):
                                    return {**self.summarize(pid, [j['id']]), 'reused': True}
                            except (FlowError, KeyError, OSError):
                                pass
                        if j['status'] in ('FAILED', 'UNKNOWN', 'NEEDS_USER_ACTION') and not (j['status'] == 'FAILED' and j['id'] in retry_job_ids):
                            return {'status': 'PAUSED', 'job_ids': [j['id']], 'reason': '本集已有失败或未决导出，请人工处理。'}
                body = {'request_id': request_id, 'expected_version': p['version'], 'episode_id': episode_id,
                        'expected_provider_mode': mode}
                if stage == 'video':
                    body['segment_ids'] = missing_ids
                result = (self.media.start_video if stage == 'video' else self.media.start_export)(pid, body)
                return {**self.summarize(pid, [j['id'] for j in result['jobs']]), 'replayed': False}
            except Exception as exc:
                return {'status': 'PAUSED', 'job_ids': [], 'reason': str(exc), 'error_code': getattr(exc, 'code', 'AUTO_MEDIA_ERROR')}
