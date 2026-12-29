import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.worker import Worker


class VideoPriorityBatchTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            CREATE TABLE jobs(id TEXT PRIMARY KEY, project_id TEXT, kind TEXT, status TEXT, document TEXT);
            CREATE TABLE job_search_projection(job_id TEXT PRIMARY KEY, document TEXT, public_document TEXT);
        ''')
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.worker = Worker(SimpleNamespace(store=SimpleNamespace(root=Path(directory.name)), provider=None))
        self.follow = self.job('follower', project='B')
        self.rule = dict(enabled=True, before_project_id='A', after_project_id='B')

    def job(self, jid, *, project='A', status='QUEUED', ep='EP001', seg='SEG0001',
            published=None, kind='media_video', source=None):
        seq = self.db.execute('SELECT count(*) FROM jobs').fetchone()[0]
        doc = dict(created_at=seq, episode_id=ep, segment_id=seg,
                   published=status == 'SUCCEEDED' if published is None else published)
        if source:
            doc['source_job_id'] = source
        self.db.execute('INSERT INTO jobs VALUES (?,?,?,?,?)', (jid, project, kind, status, json.dumps(doc)))
        self.db.execute('INSERT INTO job_search_projection VALUES (?,?,?)',
                        (jid, json.dumps(doc), json.dumps(doc)))
        return jid

    def eligible(self, *rules):
        blocked = {}
        rows = self.worker._pending_admission(self.db, {}, list(rules), blocked)
        return [row['id'] for row in rows], blocked

    def test_completed_named_batch_releases_follower_even_with_new_video(self):
        batch = [self.job(f'clip-{n}', status='SUCCEEDED') for n in range(45)]
        new = self.job('clip-46')
        self.assertEqual(self.eligible(dict(self.rule, priority_batch_job_ids=batch)),
                         ([self.follow, new], {}))

    def test_promotes_named_videos_only_within_existing_project_slots(self):
        ordinary = self.job('ordinary', ep='EP001')
        other = self.job('bystander', project='C')
        named = self.job('requested', ep='EP034')
        text = self.job('text', project='B', kind='storyboard')
        wanted = dict(self.rule, priority_batch_job_ids=[named, named])
        self.assertEqual(self.eligible(wanted),
                         ([named, other, ordinary, text], {self.follow:'project_priority_wait'}))

    def test_running_named_job_is_left_alone_and_holds_only_its_follower(self):
        named = self.job('inflight', status='RUNNING')
        other = self.job('bystander', project='C')
        wanted = dict(self.rule, priority_batch_job_ids=[named])
        self.assertEqual(self.eligible(wanted), ([other], {self.follow:'project_priority_wait'}))
        self.assertEqual(self.db.execute('SELECT status FROM jobs WHERE id=?', (named,)).fetchone()[0], 'RUNNING')

    def test_cancel_failure_unknown_and_empty_batch_release_ordinary_priority(self):
        batch = [self.job(status, status=status) for status in ('FAILED','CANCELLED','UNKNOWN')]
        extra = self.job('extra')
        for ids in (batch, [], ['deleted'], [self.follow]):
            with self.subTest(ids=ids):
                self.assertEqual(self.eligible(dict(self.rule, priority_batch_job_ids=ids)),
                                 ([self.follow, extra], {}))

    def test_strict_dependencies_accept_only_later_published_equivalent_video(self):
        self.job('early', status='SUCCEEDED')
        named = self.job('failed', status='FAILED')
        other = self.job('outside', ep='EP002', status='UNKNOWN')
        self.job('wrong-segment', status='SUCCEEDED', seg='SEG0002')
        self.job('wrong-project', status='SUCCEEDED', project='C')
        self.job('unpublished', status='SUCCEEDED', published=False)
        wanted = dict(self.rule, require_success=True, priority_batch_job_ids=[named])
        self.assertIn(self.follow, self.eligible(wanted)[1])
        self.job('retry', status='SUCCEEDED')
        self.assertEqual(self.eligible(wanted), ([self.follow], {}))
        for ids in ([named, other], ['missing'], [self.follow]):
            self.assertIn(self.follow, self.eligible(dict(wanted, priority_batch_job_ids=ids))[1])

    def test_published_recovery_of_original_video_counts_for_strict_dependency(self):
        named = self.job('unknown', status='UNKNOWN')
        wanted = dict(self.rule, require_success=True, priority_batch_job_ids=[named])
        self.job('other-poll', kind='media_poll', status='SUCCEEDED', source='some-other-job')
        self.assertIn(self.follow, self.eligible(wanted)[1])
        self.job('own-poll', kind='media_poll', status='SUCCEEDED', source=named)
        self.assertEqual(self.eligible(wanted), ([self.follow], {}))

    def test_whole_project_rule_and_other_dependencies_still_apply(self):
        extra = self.job('extra')
        completed = self.job('done', status='SUCCEEDED')
        third = self.job('other-project', project='C')
        scoped = dict(self.rule, priority_batch_job_ids=[completed])
        waiting = dict(self.rule, before_project_id='C')
        self.assertEqual(self.eligible(scoped, waiting),
                         ([extra, third], {self.follow:'project_priority_wait'}))
        self.assertIn(self.follow, self.eligible(self.rule)[1])
        self.assertEqual(self.eligible(scoped, dict(waiting, enabled=False)), ([self.follow, extra, third], {}))

    def test_legacy_whole_project_success_rule_with_old_success_receipt(self):
        self.job('old-success', status='SUCCEEDED', published=False)
        strict = dict(self.rule, require_success=True)
        self.assertEqual(self.eligible(strict), ([self.follow], {}))
        self.job('cancelled-attempt', status='CANCELLED')
        self.assertIn(self.follow, self.eligible(strict)[1])
        self.job('replacement', status='SUCCEEDED')
        self.assertEqual(self.eligible(strict), ([self.follow], {}))
