import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.server import build_engine
from backend.provider import FixtureProvider, ProviderFailure, RealProvider
from backend.worker import Worker
from backend.auto_workflow import AutoWorkflow
from backend.transient_retry import temporary_service_error, retry_flow_jobs, interrupted_response
from stream_test_support import Opener, Response, sse

ERROR = {'category': 'provider_error', 'http_status': 200,
         'upstream_error': {'type': 'new_api_error', 'message': 'The model service is temporarily unavailable. Please try again later.'}}


class UnavailableFixture(FixtureProvider):
    def __init__(self, always=False):
        super().__init__();self.task_calls={};self.requests={};self.always=always

    def dispatch(self, request, event_sink=None):
        task=request['payload'].get('task','storyboard');self.task_calls[task]=self.task_calls.get(task,0)+1
        self.requests.setdefault(task,[]).append(copy.deepcopy(request))
        if self.always or self.task_calls[task]==1:
            if event_sink:event_sink('dispatch_started',{'physical':False})
            raise ProviderFailure('temporary upstream failure',raw='{"partial":',artifacts={'diagnostic':copy.deepcopy(ERROR)})
        return super().dispatch(request,event_sink)


class InterruptedFixture(UnavailableFixture):
    def dispatch(self,request,event_sink=None):
        try:return super().dispatch(request,event_sink)
        except ProviderFailure as exc:
            exc.unknown=True
            exc.artifacts={'diagnostic':{'category':'incomplete_stream','phase':'read_response',
                'http_status':200,'request_sent':True,'dispatch_started':True,'partial_content_chars':len(exc.raw)}}
            raise


class HeaderInterruptedFixture(InterruptedFixture):
    def dispatch(self,request,event_sink=None):
        try:
            return super().dispatch(request,event_sink)
        except ProviderFailure as exc:
            exc.raw = ''
            exc.artifacts = {'diagnostic':{'category':'connection_error','phase':'connect_or_wait_headers',
                'http_status':None,'request_sent':True,'dispatch_started':True,'partial_content_chars':0}}
            raise


class ServiceRetryTests(unittest.TestCase):
    def setUp(self):
        # Exercise the real scheduling path with a deterministic wall clock.
        import types,time,itertools
        clock=itertools.count(int(time.time()),60)
        self.addCleanup(patch.stopall)
        patch('backend.transient_retry.time',types.SimpleNamespace(time=lambda:next(clock))).start()
        self.temp=tempfile.TemporaryDirectory(dir='tests/work')
        self.engine,_=build_engine(Path(self.temp.name),'fixture')
        self.provider=UnavailableFixture();self.engine.provider=self.provider
        self.p=self.engine.create({'name':'离线重试','source_kind':'production_draft','source_text':'第1集\n1-1 客厅 日 内\n甲：你好。\n第1集结束。\n'})
        self.auto=AutoWorkflow(self.engine);self.fid=self.auto.start(self.p['id'],self.p['version'])['id']

    def tearDown(self):self.temp.cleanup()

    def test_interrupted_response_scope(self):
        self.assertTrue(interrupted_response({'category':'incomplete_stream','request_sent':True}))
        self.assertTrue(interrupted_response({'category':'connection_error','request_sent':True,'phase':'read_response','http_status':200}))
        self.assertTrue(interrupted_response({'category':'timeout','request_sent':True,'phase':'read_response','http_status':200}))
        for category in ('content_restriction','output_truncated','invalid_json','unexpected_error'):
            self.assertFalse(interrupted_response({'category':category,'request_sent':True,'phase':'read_response','http_status':200}))
        self.assertFalse(interrupted_response({'category':'incomplete_stream','request_sent':False}))
        self.assertFalse(interrupted_response({'category':'connection_error','request_sent':True,'phase':'connect_or_wait_headers'}))
        self.assertTrue(interrupted_response({'category':'connection_error','request_sent':True,'dispatch_started':True,
                                             'phase':'connect_or_wait_headers'}))
        self.assertFalse(interrupted_response({'category':'incomplete_stream','request_sent':True,'http_status':402}))

    def test_disconnect_before_headers_retries_only_once_and_keeps_empty_receipt(self):
        self.provider = HeaderInterruptedFixture(always=True)
        self.engine.provider = self.provider
        with patch('urllib.request.build_opener',side_effect=AssertionError('No network')),Worker(self.engine,provider=self.provider) as worker:
            for _ in range(8):
                worker.run_once()
        self.assertEqual(sum(self.provider.task_calls.values()),2)
        with self.engine.store.lock:
            jobs = self.engine.store.state['jobs']
            retry, = [j for j in jobs.values() if j.get('service_retry_attempt')]
            original = jobs[retry['service_retry_of_job_id']]
            self.assertEqual((original['status'],original.get('raw')),('UNKNOWN',''))
            self.assertTrue(retry['service_retry_exhausted'])
            self.assertEqual(retry['status'],'UNKNOWN')

    def test_interrupted_full_flow_preserves_receipts_and_saves(self):
        self.provider=InterruptedFixture();self.engine.provider=self.provider
        with patch('urllib.request.build_opener',side_effect=AssertionError('No network')),Worker(self.engine,provider=self.provider) as worker:
            for _ in range(100):
                worker.run_once();f=self.auto.get(self.fid)
                if f['stage'] in ('images','video','export','done','completed'):break
                self.assertNotEqual(f['status'],'PAUSED',str(f))
            else:self.fail('interrupted flow did not finish')
        with self.engine.store.lock:
            retried=[j for j in self.engine.store.state['jobs'].values() if j.get('service_retry_attempt')]
            self.assertGreaterEqual(len(retried),4)
            for job in retried:
                old=self.engine.store.state['jobs'][job['service_retry_of_job_id']]
                self.assertEqual(job['request'],old['request']);self.assertEqual(old['status'],'UNKNOWN')
                self.assertEqual(old['raw'],'{"partial":');self.assertEqual(job['status'],'SUCCEEDED')
                self.assertTrue(job['accepted_duplicate_charge']);self.assertTrue(job['published'])
                handling=self.engine._public_job(old)['handling']
                self.assertTrue(handling['automatic_retry']);self.assertNotIn('不自动重发',handling['message'])
            self.assertEqual(len(self.auto._flows()[self.fid]['retry_authorizations']),len(retried))
        saved=self.engine.detail(self.p['id']);self.assertTrue(saved['storyboards'])
        self.assertEqual(saved['source']['original_text'],self.p['source']['original_text'])

    def test_second_interruption_and_restart_never_create_third_request(self):
        self.provider=InterruptedFixture(always=True);self.engine.provider=self.provider
        with Worker(self.engine,provider=self.provider) as worker:
            for _ in range(6):worker.run_once()
        self.assertEqual(sum(self.provider.task_calls.values()),2)
        other,_=build_engine(Path(self.temp.name),'fixture');other.provider=self.provider
        with Worker(other,provider=self.provider) as worker:
            for _ in range(3):worker.run_once()
        self.assertEqual(sum(self.provider.task_calls.values()),2)
        self.assertEqual(AutoWorkflow(other).get(self.fid)['status'],'PAUSED')

    def test_real_stream_error_classification_and_partial_receipt(self):
        provider=RealProvider(lambda _: {'endpoint':'https://invalid.test/v1','model':'fixture','key':'dummy','capacity':{}})
        opener=Opener(Response([sse({'choices':[{'delta':{'content':'partial'},'finish_reason':None}]}),sse({'error':ERROR['upstream_error']})]))
        with patch('urllib.request.build_opener',return_value=opener),self.assertRaises(ProviderFailure) as caught:
            provider.dispatch({'system':'test','payload':{}})
        self.assertEqual(caught.exception.artifacts['diagnostic']['category'],'upstream_unavailable')
        self.assertEqual(caught.exception.raw,'partial');self.assertFalse(caught.exception.unknown);self.assertEqual(opener.calls,1)

    def test_exclusions(self):
        for category in ('content_restriction','timeout','connection_error','incomplete_stream','output_truncated','invalid_json'):
            self.assertFalse(temporary_service_error({**ERROR,'category':category}))
        for status in (401,402,403):self.assertFalse(temporary_service_error({**ERROR,'http_status':status}))
        self.assertFalse(temporary_service_error({'category':'provider_error','upstream_error':{'message':'bad schema'}}))
        self.assertTrue(temporary_service_error({'category':'http_error','http_status':503}))

    def test_full_automatic_text_flow_retries_each_stage_and_saves(self):
        with patch('urllib.request.build_opener',side_effect=AssertionError('No network')),Worker(self.engine,provider=self.provider) as worker:
            for _ in range(100):
                worker.run_once();f=self.auto.get(self.fid)
                if f['stage'] in ('images','video','export','done','completed'):break
                self.assertNotEqual(f['status'],'PAUSED',str(f))
            else:self.fail('text flow did not finish')
        with self.engine.store.lock:
            jobs=list(self.engine.store.state['jobs'].values());retried=[j for j in jobs if j.get('service_retry_attempt')]
            self.assertGreaterEqual(len(retried),4)
            for job in retried:
                old=self.engine.store.state['jobs'][job['service_retry_of_job_id']]
                self.assertEqual(job['request'],old['request']);self.assertEqual(old['raw'],'{"partial":')
                self.assertEqual(old['status'],'FAILED');self.assertEqual(job['status'],'SUCCEEDED')
                self.assertTrue(job['published']);self.assertNotEqual(job['id'],old['id'])
        saved=self.engine.detail(self.p['id']);self.assertTrue(saved['storyboards']);self.assertEqual(saved['source']['original_text'],self.p['source']['original_text'])

    def test_second_failure_does_not_loop(self):
        self.provider.always=True
        with Worker(self.engine,provider=self.provider) as worker:
            for _ in range(6):worker.run_once()
        self.assertEqual(sum(self.provider.task_calls.values()),2)
        self.assertEqual(self.auto.get(self.fid)['status'],'PAUSED')

    def test_pause_and_input_change_prevent_retry(self):
        with Worker(self.engine,provider=self.provider) as worker:
            for _ in range(8):
                if self.provider.task_calls:break
                worker.run_once()
            self.assertTrue(self.provider.task_calls)
        with self.engine.store.project_write(self.p['id']):
            self.auto._load_flow_jobs(self.fid,self.p['id']);f=self.auto._flows()[self.fid];f['status']='PAUSED';self.engine.store.save()
        self.auto.advance(self.fid);self.assertEqual(sum(self.provider.task_calls.values()),1)
        with self.engine.store.project_write(self.p['id']):
            self.auto._load_flow_jobs(self.fid,self.p['id']);f=self.auto._flows()[self.fid];p=self.engine.store.project(self.p['id']);p['version']+=1
            self.assertFalse(retry_flow_jobs(self.auto,f,p))

    def test_restart_and_repeat_advance_do_not_duplicate_retry(self):
        with Worker(self.engine,provider=self.provider) as worker:
            for _ in range(8):
                if self.provider.task_calls:break
                worker.run_once()
            self.assertTrue(self.provider.task_calls)
        for _ in range(4):
            self.auto.advance(self.fid)
            first=self.auto.get(self.fid)['job_id']
            if first and self.engine.get_job(first)['job'].get('service_retry_of_job_id'):break
        self.assertTrue(self.engine.get_job(first)['job'].get('service_retry_of_job_id'))
        for _ in range(3):self.auto.advance(self.fid)
        self.assertEqual(self.auto.get(self.fid)['job_id'],first)
        other,_=build_engine(Path(self.temp.name),'fixture');other.provider=self.provider;auto=AutoWorkflow(other)
        auto.advance(self.fid);self.assertEqual(auto.get(self.fid)['job_id'],first)
        with Worker(other,provider=self.provider) as worker:worker.run_once()
        self.assertEqual(self.provider.task_calls['plan_catalog'],2)


if __name__=='__main__':unittest.main()
