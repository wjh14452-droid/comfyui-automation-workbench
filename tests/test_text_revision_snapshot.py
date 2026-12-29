from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from backend.data_home import initialize_home
from backend.store import Store, encode, pending_revisions


class RevisionSnapshots(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        initialize_home(base)
        self.store = Store(base)
        self.pid = 'P'
        with self.store.project_write(self.pid):
            self.store.state['projects'][self.pid] = {
                'id':self.pid,'version':4,'episodes':[],'assets':[{'name':'原造型','ids':['A']}]}
            self.store.save()

    def test_snapshot_before_after_save_nested_updates_and_legacy_row(self):
        s = self.store
        with s.project_write(self.pid):
            p = s.project(self.pid)
            before = encode(p)
            s.checkpoint(p, 'manual_job:video_prompts')
            p['assets'][0]['ids'].append('B')
            second = encode(p)
            s.checkpoint(p, 'job_result:video_prompts')
            p['assets'].clear()
            rows = s.state['revisions'][self.pid]
            expected = [(self.pid,4,'manual_job:video_prompts',before),
                        (self.pid,5,'job_result:video_prompts',second)]
            self.assertEqual(list(pending_revisions(self.pid,rows)),expected)
            result = s.snapshot()['revisions'][self.pid]
            self.assertEqual([encode(r['snapshot']) for r in result],[before, second])
            self.assertTrue(all(set(r)=={'version','reason','snapshot'} for r in result))
            self.assertEqual(list(pending_revisions(self.pid, result)),expected)
            s.save()
            s.save()
        with s.read_context():
            self.assertEqual([tuple(row) for row in s.connection.execute(
                'SELECT project_id,version,reason,snapshot FROM revisions ORDER BY version')], expected)
        self.assertEqual(s.snapshot()['revisions'][self.pid],result)
        self.assertEqual(s.snapshot()['projects'][self.pid]['version'],6)

    def test_exception_discards_revision_and_version(self):
        s = self.store
        with self.assertRaisesRegex(RuntimeError,'abort'):
            with s.project_write(self.pid):
                p = s.project(self.pid)
                s.checkpoint(p,'manual_job:storyboard')
                p['assets'].clear()
                s.save()
                raise RuntimeError('abort')
        snapshot = s.snapshot()
        self.assertFalse(snapshot['revisions'].get(self.pid))
        self.assertEqual(snapshot['projects'][self.pid]['version'],4)
        self.assertEqual(snapshot['projects'][self.pid]['assets'][0]['ids'],['A'])

