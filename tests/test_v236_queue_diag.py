import json
import tempfile
import time
import unittest
from pathlib import Path

from backend.engine import Engine
from backend.queue_diagnostics import inspect_queue
from backend.worker import Worker


class QueueDiagnosticsTests(unittest.TestCase):
    def test_production_size_counts_and_priority_without_claiming(self):
        with tempfile.TemporaryDirectory(dir='tests/work') as root:
            eng = Engine(root, seed=False)
            store = eng.store
            jobs = [(str(i), 'past', 'storyboard', 'SUCCEEDED') for i in range(10000)]
            jobs += [('V2', 'first', 'media_video', 'QUEUED'),
                     ('V1', 'first', 'media_video', 'QUEUED'),
                     ('H', 'later', 'media_video', 'QUEUED'),
                     ('P', 'paused', 'plan_catalog', 'QUEUED'),
                     ('T', 'text', 'storyboard', 'QUEUED')]
            with store._short_write() as db:
                for i,(jid,pid,kind,status) in enumerate(jobs):
                    doc = dict(id=jid,project_id=pid,kind=kind,status=status,created_at=i,
                               episode_id='EP002' if jid == 'V2' else 'EP001',segment_id='SEG0001')
                    db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?)',
                               (jid,pid,kind,status,None,None,0,json.dumps(doc)))
                for key, payload in [('controls',{'paused':{'paused':True}}),
                                     ('workbench',{'video_project_priority_rules':[{'enabled':True,
                                        'before_project_id':'first','after_project_id':'later'}]})]:
                    db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',(key,json.dumps(payload)))
            store.set_owner('test_owner', 123, 60)
            start = time.perf_counter()
            result = inspect_queue(eng)
            duration = time.perf_counter() - start
            self.assertLess(duration, 2)
            self.assertEqual(result['counts_by_kind_status']['storyboard'],{'SUCCEEDED':10000,'QUEUED':1})
            self.assertEqual(set(result['eligible_next_claim']),{'V1','T'})
            self.assertEqual({j['job_id']:j['reason'] for j in result['blocked']},
                             {'H':'project_priority_wait','P':'project_paused','V2':'awaiting_execution_slot'})
            just_later = inspect_queue(eng,'later')
            self.assertEqual(just_later['blocked'][0]['reason'],'project_priority_wait')
            self.assertEqual(just_later['counts_by_kind_status'],{'media_video':{'QUEUED':1}})
            with store.read_context():
                self.assertEqual(store.connection.execute("SELECT count(*) FROM jobs WHERE status='QUEUED'").fetchone()[0],5)
                self.assertEqual(store.connection.execute('SELECT count(*) FROM dispatches').fetchone()[0],0)
                sql='EXPLAIN QUERY PLAN SELECT kind,status,count(*) FROM jobs GROUP BY status,kind'
                self.assertIn('COVERING INDEX',str(store.connection.execute(sql).fetchone()[3]))
            print('Offline queue %s jobs %.3fs' % (len(jobs),duration))
