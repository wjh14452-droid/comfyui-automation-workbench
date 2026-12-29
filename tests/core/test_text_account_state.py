"""All providers, traffic and source material in these tests are synthetic."""
import io
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from backend import text_provider_state as state
from backend.auto_workflow import AutoWorkflow
from backend.engine import Engine
from backend.provider import ProviderFailure, RealProvider
from backend.worker import Worker
from test_continuous_text import Recovering
from test_text_pipeline_contract import production_draft


class FakeResponse(io.BytesIO):
    status=200
    def __init__(self, value, stream):
        data=json.dumps(value).encode()
        self.headers={'Content-Type':'text/event-stream' if stream else 'application/json'}
        super().__init__(b'data: '+data+b'\n\n' if stream else data)


class ProviderStates(unittest.TestCase):
    def failure(self, value, http=200, stream=True):
        provider=RealProvider(profile_loader=lambda _:dict(endpoint='https://offline.invalid/v1',model='test',key='fake-key'))
        with patch('urllib.request.build_opener') as op:
            if http==200:
                op.return_value.open.return_value=FakeResponse(value, stream)
            else:
                op.return_value.open.side_effect=urllib.error.HTTPError('https://offline.invalid/',http,'error',{},
                                                          io.BytesIO(json.dumps(value).encode()))
            with self.assertRaises(ProviderFailure) as ctx:
                provider.dispatch(dict(system='test',payload={},_transport_options={'stream':stream}))
        return ctx.exception

    def test_quota_is_not_transport_or_content(self):
        for status,stream,err in (
                (403,True,{'message':'额度已耗尽'}), (402,True,'payment'),
                (429,True,{'type':'insufficient_quota'}), (400,True,{'code':'insufficient_balance'}),
                (200,False,{'code':'billing_hard_limit_reached'}), (200,True,{'type':'insufficient_quota'}),
                (503,True,{'message':'账户余额不足'}), (200,True,{'message':'额度不足','code':'content_filter'})):
            with self.subTest(status=status,stream=stream):
                exc=self.failure({'error':err},status,stream)
                self.assertEqual(exc.artifacts['diagnostic']['category'],state.QUOTA)
                self.assertFalse(exc.unknown)
                self.assertIn('额度',str(exc))

    def test_rate_limit_permission_and_refusal_stay_distinct(self):
        for http,error,expected in (
                (429,{'code':'rate_limit_exceeded','message':'quota exceeded per minute'},'http_error'),
                (503,{'message':'try later'},'upstream_unavailable'),
                (401,{'message':'invalid key'},state.AUTH),
                (403,{'code':'content_policy_violation'},state.CONTENT),
                (200,{'type':'content_restricted'},state.CONTENT)):
            self.assertEqual(self.failure({'error':error},http).artifacts['diagnostic']['category'],expected)
        self.assertIsNone(state.block({'raw':'quota exhausted','status':'FAILED'}))

    def test_quota_has_priority_for_both_response_orders(self):
        p={'id':'X','version':10}
        for order in (('a','b','c'),('c','b','a')):
            f={'project_id':'X','status':'ACTIVE','job_ids':['a','b','c','d']}
            for jid in order:
                category={'a':state.CONTENT,'b':state.AUTH,'c':state.QUOTA}[jid]
                state.hold(f,p,dict(id=jid,status='FAILED',project_id='X',artifacts={'diagnostic':{'category':category}}))
            self.assertEqual(f['account_hold'],{'job_id':'c','category':state.QUOTA})
            self.assertEqual(state.held_ids({'flow':f}),set('abcd'))

    def test_pause_is_durable_and_exactly_once_on_explicit_resume(self):
        for leave_queued in (True,False):
            with self.subTest(queued=leave_queued),tempfile.TemporaryDirectory(dir='tests/work') as tmp:
                provider=Recovering([])
                def reopen():
                    return Engine(Path(tmp),provider=provider,seed=False)
                engine=reopen()
                p=engine.create(dict(name='队列边界',source_kind='production_draft',source_text=production_draft(),
                                     start_text_analysis=True))
                pid=p['id']
                with Worker(engine,provider=provider) as w:
                    for _ in range(30):
                        with patch.object(w,'_can_run_with',side_effect=lambda job,peers: not leave_queued or not peers), \
                                patch.object(state,'EPISODE_RULES','legacy' if leave_queued else state.EPISODE_RULES):
                            jobs=w._claim_jobs()
                        if jobs and jobs[0]['kind']=='storyboard':
                            provider.failures=['quota_exhausted']
                            for j in jobs:w._execute_job(j)
                            break
                        for j in jobs:w._execute_job(j)
                    else:self.fail('expected storyboard')
                engine=reopen()
                auto=AutoWorkflow(engine)
                flow=auto.for_project(pid)
                self.assertEqual(flow['status'],'PAUSED')
                with engine.store.read_context():
                    db=engine.store.connection
                    statuses=[r[0] for r in db.execute("SELECT status FROM jobs WHERE kind='storyboard'")]
                    ver=db.execute('SELECT version FROM projects WHERE id=?',(pid,)).fetchone()[0]
                self.assertIn('QUEUED' if leave_queued else 'SUCCEEDED',statuses)
                before=len(provider.sent)
                with Worker(engine,provider=provider) as w:
                    from backend.queue_diagnostics import inspect_queue
                    diag=inspect_queue(engine,pid)
                    self.assertFalse(diag['eligible_next_claim'])
                    if leave_queued:
                        self.assertIn('text_account_paused',[row['reason'] for row in diag['blocked']])
                    for _ in range(3):self.assertFalse(w._claim_jobs())
                self.assertEqual(len(provider.sent),before)
                if leave_queued:
                    # Simulate a pre-upgrade pause on this temporary fixture only.
                    with engine.store.project_write(pid):
                        saved=engine.store.state['workbench']['auto_flows'][flow['id']]
                        saved.pop('account_hold')
                        saved['error']='另一集未完成'
                        engine.store.save()
                    engine=reopen()
                    auto=AutoWorkflow(engine)
                    card=auto.for_project(pid)
                    self.assertIn('额度',card['error'])
                    self.assertEqual(card['account_hold']['category'],state.QUOTA)
                    with Worker(engine,provider=provider) as w:
                        self.assertFalse(w._claim_jobs())
                        self.assertFalse(inspect_queue(engine,pid)['eligible_next_claim'])
                    self.assertEqual(len(provider.sent),before)
                with patch.object(auto,'_start_job',wraps=auto._start_job) as issued:
                    resumed=auto.resume(flow['id'],ver,retry_failed=True)
                    self.assertEqual(issued.call_count,int(leave_queued))
                with engine.store.read_context():
                    db=engine.store.connection
                    row=db.execute("SELECT document FROM jobs WHERE kind='storyboard' ORDER BY rowid DESC LIMIT 1").fetchone()
                    self.assertEqual(json.loads(row[0])['episode_input_rules'],state.EPISODE_RULES)
                self.assertEqual(resumed['status'],'ACTIVE')
                self.assertNotIn('account_hold',resumed)
                with Worker(engine,provider=provider) as w:
                    for _ in range(35):
                        w.run_once()
                        flow=auto.for_project(pid)
                        if flow['status']!='ACTIVE':break
                self.assertEqual(flow['status'],'COMPLETED',flow.get('error'))
                with engine.store.read_context():
                    db=engine.store.connection
                    self.assertEqual(db.execute("SELECT count(*) FROM jobs WHERE kind='storyboard'").fetchone()[0],4)
                    self.assertEqual(db.execute("SELECT count(*) FROM dispatches WHERE physical>0").fetchone()[0],0)

    def test_separate_episode_page_cannot_fork_whole_series_on_stale_click(self):
        from backend.langgraph_routes import create_router, RunBody
        from backend.store import FlowError
        with tempfile.TemporaryDirectory(dir='tests/work') as tmp:
            engine=Engine(Path(tmp),provider=Recovering([]),seed=False)
            pid=engine.create(dict(name='接续',source_kind='production_draft',source_text=production_draft(),
                                   start_text_analysis=True))['id']
            (Path(tmp)/'workbench').mkdir(exist_ok=True)
            router=create_router(engine,None)
            endpoint={r.endpoint.__name__:r.endpoint for r in router.routes}
            with self.assertRaises(FlowError) as blocked:
                endpoint['create_run'](pid,'EP001',RunBody())
            self.assertEqual(blocked.exception.code,'TEXT_FLOW_OWNS_EPISODE')
