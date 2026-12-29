"""Opt-in durable workflow coordinator. A gateway must provide idempotent submit.

Integration contract: snapshot(project) returns revision, episodes, asset_ids,
review_complete and eligibility; submit(project, stage, target, request_id)
returns a job id and MUST deduplicate request_id across process restarts;
job(project, job_id) returns status and published. No network work occurs here
until start() and advance() are explicitly called by the host.
"""
import json
import os
import tempfile
import threading
import uuid
from pathlib import Path


class AutoFlow:
    def __init__(self, directory, gateway):
        self.directory = Path(directory)
        self.gateway = gateway
        self.lock = threading.RLock()

    def _path(self, flow_id):
        if not isinstance(flow_id, str) or len(flow_id) != 32 or any(c not in '0123456789abcdef' for c in flow_id):
            raise ValueError('Invalid flow ID')
        return self.directory / (flow_id + '.json')

    def _save(self, state):
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self._path(state['id'])
        fd, tmp = tempfile.mkstemp(dir=self.directory, prefix='.flow-', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as out:
                json.dump(state, out, ensure_ascii=False)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def get(self, flow_id):
        with self.lock:
            return json.loads(self._path(flow_id).read_text(encoding='utf-8'))

    def start(self, project_id, expected_revision):
        """Create a new opt-in flow; does not submit work."""
        with self.lock:
            snap = self.gateway.snapshot(project_id)
            if snap['revision'] != expected_revision:
                raise ValueError('Project revision changed')
            state = dict(id=uuid.uuid4().hex, project_id=project_id, status='ACTIVE',
                         stage='plan', index=0, job_id=None, pending_key=None,
                         revision=expected_revision, episodes=[], asset_ids=[], error=None)
            if not snap.get('draft_confirmed'):
                raise ValueError('Confirmed production draft required')
            self._save(state)
            return state

    def resume(self, flow_id):
        with self.lock:
            state = self.get(flow_id)
            if state['status'] not in ('PAUSED', 'REVIEW'):
                raise ValueError('Flow is not paused')
            if state['status'] == 'REVIEW' and not self.gateway.snapshot(state['project_id']).get('review_complete'):
                raise ValueError('Review is incomplete')
            # A failed or ambiguous dispatched job is never automatically resent.
            if state.get('job_id') or state.get('pending_key'):
                raise ValueError('Resolve the existing job before resuming')
            if state['status'] == 'REVIEW':
                state['revision'] = self.gateway.snapshot(state['project_id'])['revision']
            state.update(status='ACTIVE', error=None)
            self._save(state)
            return state

    def advance(self, flow_id):
        """Perform at most one durable transition; host schedules subsequent calls."""
        with self.lock:
            s = self.get(flow_id)
            if s['status'] != 'ACTIVE':
                return s
            snap = self.gateway.snapshot(s['project_id'])
            if s['job_id']:
                ids = s['job_id'] if isinstance(s['job_id'], list) else [s['job_id']]
                jobs = [self.gateway.job(s['project_id'], jid) for jid in ids]
                if any(job['status'] in ('QUEUED', 'RUNNING') for job in jobs):
                    return s
                if any(job['status'] != 'SUCCEEDED' or not job.get('published') for job in jobs):
                    s.update(status='PAUSED', error='Task did not publish successfully')
                    self._save(s)
                    return s
                s.update(job_id=None, pending_key=None, revision=snap['revision'])
                if s['stage'] == 'plan':
                    s.update(stage='asset_prompts', asset_ids=list(snap['asset_ids']), episodes=list(snap['episodes']), index=0)
                elif s['stage'] == 'asset_prompts':
                    s.update(stage='storyboard', index=0)
                elif s['stage'] == 'storyboard':
                    s['index'] += 1
                elif s['stage'] == 'images':
                    s.update(stage='review', status='REVIEW', index=0)
                elif s['stage'] == 'video':
                    s['index'] += 1
                self._save(s)
                return s
            if snap['revision'] != s['revision']:
                s.update(status='PAUSED', error='Project changed outside the flow')
                self._save(s)
                return s
            if s['stage'] == 'review':
                if not snap.get('review_complete'):
                    s.update(status='REVIEW', error='Manual approval and selection required')
                    self._save(s)
                    return s
                s.update(stage='video', index=0)
                self._save(s)
                return s
            if s['stage'] in ('storyboard', 'video') and s['index'] >= len(s['episodes']):
                s.update(stage='images' if s['stage'] == 'storyboard' else 'done', index=0)
                if s['stage'] == 'done':
                    s['status'] = 'COMPLETED'
                self._save(s)
                return s
            if not snap.get('eligible', {}).get(s['stage'], False):
                s.update(status='PAUSED', error='Stage preconditions are not satisfied')
                self._save(s)
                return s
            target = (s['episodes'][s['index']] if s['stage'] in ('storyboard', 'video')
                      else s['asset_ids'] if s['stage'] in ('asset_prompts', 'images') else None)
            if s['stage'] in ('asset_prompts', 'images') and not target:
                s.update(status='PAUSED', error='No assets available')
                self._save(s)
                return s
            # The gateway may report already valid output; preserve it on opt-in.
            existing = snap.get('completed', {}).get(s['stage'], False)
            if existing is True or (isinstance(existing, list) and target in existing):
                if s['stage'] == 'plan':
                    s.update(stage='asset_prompts', asset_ids=list(snap['asset_ids']), episodes=list(snap['episodes']), index=0)
                elif s['stage'] == 'asset_prompts':
                    s.update(stage='storyboard', index=0)
                elif s['stage'] in ('storyboard', 'video'):
                    s['index'] += 1
                elif s['stage'] == 'images':
                    s.update(stage='review', status='REVIEW', index=0)
                self._save(s)
                return s
            if not s['pending_key']:
                s['pending_key'] = 'auto:' + s['id'] + ':' + s['stage'] + ':' + str(s['index'])
                self._save(s)
            try:
                s['job_id'] = self.gateway.submit(s['project_id'], s['stage'], target, s['pending_key'])
                if not s['job_id']:
                    raise ValueError('Missing job ID')
            except Exception as exc:
                s.update(status='PAUSED', error='Submission outcome requires reconciliation: ' + str(exc))
            self._save(s)
            return s

