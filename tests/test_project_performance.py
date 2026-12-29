from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.asgi import create_app
from backend.project_delete import cleanup_step
from backend.server import build_engine


class ProjectPerformanceTests(unittest.TestCase):
    def setUp(self):
        work = Path(__file__).parent / 'work'
        work.mkdir(exist_ok=True)
        home = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.engine, domains = build_engine(self.home, 'fixture')
        self.store = self.engine.store
        self.client = TestClient(create_app(self.engine, domain_service=domains),
                                 base_url='http://127.0.0.1:0')
        self.addCleanup(self.client.close)

    def project(self, name):
        return self.engine.create({
            'name': name, 'source_kind': 'production_draft',
            'source_text': '第1集\n1-1 房间 日 内\n甲：好。',
        })

    def put_jobs(self, pid, *items):
        with self.store.project_write(pid):
            for identifier, kind, status, fields in items:
                self.store.state['jobs'][identifier] = {
                    'id': identifier, 'kind': kind, 'project_id': pid, 'status': status,
                    'created_at': 1, **fields,
                }
            self.store.save()

    def without_reading(self, table, column):
        connect = self.store._connect

        def limited():
            db = connect()
            def authorize(action, table_name, column_name, *_):
                if action == sqlite3.SQLITE_READ and (table_name, column_name) == (table, column):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(authorize)
            return db
        return patch.object(self.store, '_connect', side_effect=limited)

    def test_project_cards_follow_create_rename_and_delete_without_full_document_reads(self):
        p = self.project('原项目')
        pid = p['id']
        with self.store.project_write(pid):
            project = self.store.project(pid)
            project.update(name='新名称', version=p['version']+1)
            self.store.save()
        with self.without_reading('projects', 'document'):
            boot = self.client.get('/api/flow/bootstrap')
        self.assertEqual(boot.status_code, 200, boot.text)
        card, = boot.json()['projects']
        self.assertEqual((card['name'], card['version'], card['episode_count']),
                         ('新名称', p['version']+1, 1))

    def test_workspace_overview_reads_job_summary_without_raw_replay(self):
        p = self.project('分镜回执')
        pid = p['id']
        self.put_jobs(pid, ('SB', 'storyboard', 'FAILED', {
            'stage': 'response_format', 'episode_id': 'EP001',
            'raw': 'saved original receipt', 'raw_available': True,
        }))
        with self.without_reading('jobs', 'document'):
            response = self.client.get(f'/api/flow/projects/{pid}/workspace/current/overview')
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload['workspace_episode'], 'EP001')
        job, = payload['jobs']
        self.assertEqual(job['id'], 'SB')
        self.assertEqual(job['handling']['category'], 'format')
        self.assertTrue(job['raw_available'])

    def test_video_status_uses_small_counts_and_tracks_retakes_and_approvals(self):
        from backend.media import MediaService
        from backend.store import Store

        pid = self.project('制作进度')['id']
        path = f'/api/workbench/media/projects/{pid}/video-status?episode_id=EP001'
        media = MediaService(self.engine)
        with self.store.project_write(pid):
            project = self.store.project(pid)
            project['storyboards'] = {
                'EP001': {'summary': {'segments': 2}},
                'EP002': {'technical': {'segments': [{}]}},
            }
            media._project_media(pid, True).update(
                approved_videos={'SAVED': True},
                selected_videos={'EP001': {'SEG0001': 'SAVED'}},
            )
            self.store.save()
        episode = {'episode_id': 'EP001', 'segment_id': 'SEG0001', 'media_mode': 'fixture'}
        self.put_jobs(pid,
                      ('SAVED', 'media_video', 'SUCCEEDED', {**episode, 'media_outputs': [{'url': '/saved.mp4'}]}),
                      ('RETAKE', 'media_video', 'QUEUED', {**episode, 'created_at': 2}),
                      ('IMAGE_POLL', 'media_poll', 'RUNNING', {**episode, 'media_target_kind': 'media_image'}))
        # Reopen with a missing projection row as on the first launch of an older database.
        with self.store._short_write() as db:
            db.execute('DELETE FROM project_video_counts WHERE project_id=?', (pid,))
        Store(self.home)
        with self.without_reading('projects', 'document'):
            response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data['episodes'], {
            'EP001': {'total': 2, 'finished': 1, 'approved': 1},
            'EP002': {'total': 1, 'finished': 0, 'approved': 0},
        })
        self.assertEqual(data['queue_summary'], {'queued': 1, 'running': 0, 'failed': 0, 'unknown': 0, 'paused': False})
        with self.store.project_write(pid):
            project = self.store.project(pid)
            project['storyboards']['EP001']['summary']['segments'] = 3
            project['storyboards'].pop('EP002')
            self.store.state['controls'][pid] = {'paused': True}
            self.store.save()
        self.put_jobs(pid, ('RETAKE', 'media_video', 'RUNNING', {**episode, 'created_at': 2}))
        with self.without_reading('projects', 'document'):
            response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.text)
        updated = response.json()
        self.assertEqual(updated['episodes'], {'EP001': {'total': 3, 'finished': 1, 'approved': 1}})
        self.assertEqual(updated['queue_summary'], {'queued': 0, 'running': 1, 'failed': 0, 'unknown': 0, 'paused': True})
        self.assertNotEqual(updated['episode_token'], data['episode_token'])
        self.assertIn('RETAKE', updated['progress'])

    def test_compact_video_detail_filters_episode_using_public_jobs(self):
        pid = self.project('本集视频详情')['id']
        self.put_jobs(pid,
                      ('CURRENT', 'media_video', 'QUEUED', {
                          'episode_id': 'EP001', 'segment_id': 'SEG0001', 'media_mode': 'fixture',
                          'request': {'large_input': 'x' * 10000},
                      }),
                      ('OTHER', 'media_video', 'QUEUED', {
                          'episode_id': 'EP002', 'segment_id': 'SEG0001', 'media_mode': 'fixture',
                          'request': {'large_input': 'x' * 10000},
                      }))
        with self.without_reading('jobs', 'document'):
            response = self.client.get(f'/api/workbench/media/projects/{pid}/videos?compact=true&episode_id=EP001')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([row['id'] for row in response.json()['jobs']], ['CURRENT'])

    def test_delete_rejects_a_live_agent_run(self):
        from backend.project_text_route import selected
        project = self.project('Agent 项目')
        pid = project['id']
        with self.store._short_write() as db:
            db.execute('CREATE TABLE runs(project_id TEXT,state TEXT)')
            db.execute('INSERT INTO runs VALUES(?,?)', (pid, 'running'))
            db.execute('CREATE TABLE project_text_routes(project_id TEXT,mode TEXT)')
            db.execute("INSERT INTO project_text_routes VALUES(?,'agent')", (pid,))
        response = self.client.post(f'/api/flow/projects/{pid}/delete',
                                    json={'expected_version': project['version'], 'confirmation': '我同意'})
        self.assertEqual(response.status_code, 409, response.text)
        with self.store.read_context():
            self.assertEqual(selected(self.store.connection, pid), 'auto')
            self.assertEqual(self.store.connection.execute(
                'SELECT mode FROM project_text_routes WHERE project_id=?', (pid,)).fetchone()[0], 'agent')

    def test_confirmed_delete_hides_project_and_keeps_other_jobs_and_shared_files(self):
        p = self.project('待清理项目')
        other = self.project('正在执行')
        pid = p['id']
        queued_id = 'JOB_'+'1'*32
        other_id = 'JOB_'+'2'*32
        own = f'media/{queued_id}/own.mp4'
        shared = 'media/manual_upload/shared.png'
        for relative in (own, shared):
            file = self.home / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b'owned sample')
        self.put_jobs(pid, (queued_id, 'media_video', 'QUEUED', {
            'request': {'references': [{'relative_path': shared}]},
        }))
        self.put_jobs(other['id'], (other_id, 'media_video', 'RUNNING', {
            'request': {'references': [{'relative_path': shared}]},
        }))
        with self.store.project_write(pid):
            removed = self.store.project(pid)
            for i in range(6):
                self.store.checkpoint(removed, 'saved-storyboard-revision')
            version = removed['version']
            self.store.save()
        path = f'/api/flow/projects/{pid}/delete'
        self.assertEqual(self.client.post(path, json={'expected_version': version}).status_code, 422)
        self.assertEqual(self.client.post(path, json={'expected_version': version-1, 'confirmation': '我同意'}).status_code, 409)
        with patch('backend.project_delete._job_path_snapshot', side_effect=AssertionError('synchronous history scan')):
            result = self.client.post(path, json={'expected_version': version, 'confirmation': '我同意'})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json(), {'deleted': True, 'cleanup_pending': True, 'cancelled_queued_jobs': 1})
        self.assertTrue((self.home / own).is_file())
        self.assertEqual(self.client.get(f'/api/flow/projects/{pid}/workspace').status_code, 404)
        self.assertEqual(self.client.post(f'/api/flow/projects/{pid}/restore',
                                          json={'expected_version': version+1}).status_code, 404)
        with self.store.read_context():
            db = self.store.connection
            self.assertEqual(db.execute('SELECT status FROM jobs WHERE id=?', (queued_id,)).fetchone()[0], 'CANCELLED')
            self.assertEqual(db.execute('SELECT status FROM jobs WHERE id=?', (other_id,)).fetchone()[0], 'RUNNING')
        self.assertTrue(cleanup_step(self.store))
        self.assertFalse((self.home / own).exists())
        self.assertTrue((self.home / shared).is_file())
        # Reopen the store to exercise the persisted cleanup phase.
        self.engine, _ = build_engine(self.home, 'fixture')
        self.store = self.engine.store
        with patch('backend.project_delete.PURGE_BATCH_BYTES', 1):
            self.assertTrue(cleanup_step(self.store))  # One batch of jobs.
            self.assertTrue(cleanup_step(self.store))  # One immutable revision.
            with self.store.read_context():
                self.assertEqual(self.store.connection.execute(
                    'SELECT count(*) FROM revisions WHERE project_id=?', (pid,)).fetchone()[0], 5)
            for _ in range(6):
                cleanup_step(self.store)
        self.assertFalse(cleanup_step(self.store))
        with self.store.read_context():
            db = self.store.connection
            self.assertFalse(db.execute('SELECT 1 FROM projects WHERE id=?', (pid,)).fetchone())
            self.assertEqual(db.execute('SELECT status FROM jobs WHERE id=?', (other_id,)).fetchone()[0], 'RUNNING')
        self.assertTrue((self.home / shared).is_file())
