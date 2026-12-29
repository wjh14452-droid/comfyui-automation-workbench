import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from backend.auto_workflow import AutoWorkflow
from backend.engine import Engine
from backend.worker import Worker
from backend.provider import FixtureProvider, ProviderFailure
from backend.text_atomic import require_complete, POLICY

class BrokenReply(FixtureProvider):
    def __init__(self, n, disconnect):
        super().__init__()
        self.n, self.disconnect = n, disconnect

    def dispatch(self, request, event_sink=None):
        if event_sink:event_sink('dispatch_started',{'physical':False,'provider':'fixture'})
        out = super().dispatch(request, None)
        if self.calls <= self.n:
            if self.disconnect:
                raise ProviderFailure('Broken stream', unknown=True, raw=out['raw'][:-1],
                    artifacts={'diagnostic':{'category':'incomplete_stream','request_sent':True}})
            out['raw']='{"missing":'
        return out

class AtomicAcceptanceTests(unittest.TestCase):
    def test_incomplete_batches(self):
        for k,coverage in [('catalog_coverage',{'pending_count':1}),
                           ('expansion_coverage',{'missing_segment_ids':['SEG0002']}),
                           ('evidence_coverage',{'missing_asset_ids':['PROP_002']})]:
            with self.subTest(field=k), self.assertRaises(ValueError):
                require_complete({'kind':'plan_catalog',k:coverage},{})
        with self.assertRaises(ValueError):
            require_complete({'kind':'plan_rel_batch','batch_episode_ids':['EP001','EP002']},
                             {'source_versions':{'EP001':'confirmed'}})
        with self.assertRaises(ValueError):
            require_complete({'kind':'asset_prompts'}, {'prompt_coverage':{'complete':False}})
        require_complete({'kind':'plan_catalog','catalog_coverage':{'complete':False,'pending_count':3}},
                         {'catalog_gap_page':{'page':1}})

    def test_retry_once_from_frozen_input(self):
        for network in (False,True):
            with self.subTest(interruption=network), tempfile.TemporaryDirectory(dir='tests/work') as td:
                provider=BrokenReply(2,network)
                engine=Engine(Path(td),seed=False,provider=provider)
                p=engine.create({'name':'一次重发','project_type':'overseas','source_kind':'production_draft',
                    'dialogue_language':'en','filename':'batch.txt',
                    'source_text':'【正式剧情】\n第1集\n1-1 月台 日 外\n人物：小杰\n▲小杰回头。\n小杰：Come with me.',
                    'start_text_analysis':True,'complete_text_batches':True})
                pid=p['id']; auto=AutoWorkflow(engine)
                with Worker(engine,provider=provider) as worker:
                    for _ in range(8):worker.run_once()
                    if network:
                        pending=auto.for_project(pid)
                        self.assertEqual(pending['status'],'ACTIVE')
                        self.assertEqual(provider.calls,1)
                        due=pending['service_retry_deadlines'][pending['job_id']]
                        with patch('backend.text_atomic._retry_clock',return_value=due-0.1):
                            worker.run_once()
                        self.assertEqual(provider.calls,1)
                        with patch('backend.text_atomic._retry_clock',return_value=due):
                            for _ in range(6):worker.run_once()
                        self.assertFalse(auto.for_project(pid).get('service_retry_deadlines'))
                state=auto.for_project(pid)
                self.assertEqual(state['status'],'PAUSED',(provider.calls,state))
                self.assertEqual(state.get('batch_policy'),POLICY)
                self.assertEqual(provider.calls,2)
                saved=engine._read_project(pid)
                self.assertFalse(saved.get('planning_staging'))
                self.assertFalse(saved['assets'])
                with engine.store.read_context():
                    rows=[json.loads(r[0]) for r in engine.store.connection.execute(
                        'SELECT document FROM jobs WHERE project_id=? ORDER BY rowid',(pid,))]
                self.assertEqual(len(rows),2)
                self.assertEqual(rows[0]['request'],rows[1]['request'])
                self.assertEqual(rows[1]['batch_retry_of'],rows[0]['id'])
                self.assertEqual(rows[1]['id'],state['batch_stopped_job_id'])
                self.assertTrue(all(r['raw'] and not r['published'] and not r.get('technical') for r in rows))
