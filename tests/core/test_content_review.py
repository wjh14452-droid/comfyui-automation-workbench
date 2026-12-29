"""Only explicit, scoped filter results may become customer-visible diagnostics."""
import copy
import io
import json
import unittest
import urllib.error
from unittest.mock import Mock, patch

from backend.content_review import filter_hits, job_notice, notice
from backend.provider import ProviderFailure, RealProvider
from backend.auto_workflow import _filtered_board
from backend.transient_retry import interrupted_response, temporary_service_error


def hit(level='high'):
    return dict(filtered=True, severity=level)


def frame(value):
    return 'data: '+json.dumps(value)+'\r\n\r\n'


def receipt():
    return (frame(dict(prompt_filter_results=[dict(content_filter_results={
        'sexual': dict(filtered=False, severity='safe')})], choices=[]))+
        frame(dict(choices=[dict(delta=dict(content='SENSITIVE TEXT'))]))+
        frame(dict(choices=[dict(content_filter_results={
            'sexual': hit(), 'violence': dict(filtered=False, severity='safe')},
            finish_reason='content_filter', delta={})]))+
        frame(dict(choices=[], usage={'completion_tokens':4}))+'data: [DONE]\n\n')


class ReviewEvidence(unittest.TestCase):
    def failure(self, wire, mime='text/event-stream', status=200):
        opener=Mock()
        res=io.BytesIO(wire.encode())
        if status==200:
            res.headers={'Content-Type':mime}
            res.status=status
            opener.open.return_value=res
        else:
            opener.open.side_effect=urllib.error.HTTPError('https://offline.invalid',status,'error',{},res)
        with patch('backend.provider.urllib.request.build_opener',return_value=opener):
            provider=RealProvider(lambda _:dict(key='LOCAL_UNUSED_SECRET',model='offline',endpoint='https://offline.invalid'))
            with self.assertRaises(ProviderFailure) as raised:
                provider.dispatch(dict(system='offline',payload={}))
        opener.open.assert_called_once()
        error=raised.exception
        self.assertFalse(error.unknown)
        self.assertEqual(error.artifacts['transport_raw'],wire)
        self.assertNotIn('SENSITIVE', str(error))
        diag=error.artifacts['diagnostic']
        self.assertEqual(diag['category'],'content_restriction')
        self.assertFalse(interrupted_response(diag))
        self.assertFalse(temporary_service_error(diag))
        return error

    def test_filtered_output_beats_safe_prompt_and_done(self):
        err=self.failure(receipt())
        self.assertEqual(err.usage,{'completion_tokens':4})
        self.assertEqual(err.raw,'SENSITIVE TEXT')
        self.assertEqual(err.artifacts['diagnostic']['filter_hits'],[
            {'stage':'output','category':'sexual','severity':'high'}])
        self.assertTrue(_filtered_board(dict(kind='storyboard',status='FAILED',episode_id='E',artifacts=err.artifacts)))
        self.assertIn('输出审核命中性内容（高风险）',str(err))
        self.assertNotIn('暴力',str(err))

    def test_non_streaming_and_duplicate_categories(self):
        wire=json.dumps(dict(choices=[dict(finish_reason='content_filter',message={},
             content_filter_results={'violence':hit('medium'),'self_harm':hit('low')})]))
        msg=str(self.failure(wire,'application/json'))
        self.assertIn('暴力（中风险）',msg)
        self.assertIn('自伤（低风险）',msg)
        a=frame(json.loads(wire))
        self.assertEqual(filter_hits(a+a), filter_hits(wire))

    def test_http_input_filter_does_not_claim_output(self):
        wire=json.dumps({'error':{'code':'content_filter','param':'prompt','message':'SENSITIVE',
                  'innererror':{'content_filter_result':{'hate':hit()}}}})
        err=self.failure(wire,'application/json',400)
        self.assertIn('输入审核命中仇恨（高风险）',str(err))
        self.assertNotIn('输出',str(err))

    def test_gateway_error_with_no_attribution(self):
        # A terminal error stops stream consumption on its data line.
        wire=frame(dict(error=dict(type='safety_blocked',inner_error={
            'content_filter_results':{'SENSITIVE': hit('SENSITIVE')}}))).removesuffix('\r\n')
        msg=str(self.failure(wire))
        self.assertIn('未列明类别',msg)
        self.assertNotIn('输入',msg)
        self.assertNotIn('输出',msg)

    def test_reported_detection_or_model_prose_is_not_a_filter_hit(self):
        wire=frame(dict(choices=[dict(delta=dict(content=receipt()),content_filter_results={
            'violence':{'detected':True,'severity':'high'},'sexual':{'filtered':'true'},
            'hate':{'severity':'high','filtered':False}},finish_reason='content_filter')]))
        self.assertEqual(filter_hits(wire),[])
        self.assertIn('未提供具体命中类别',str(self.failure(wire)))
        self.assertIsNone(notice(dict(category='connection_error'),receipt()))

    def test_archived_receipt_read_only(self):
        job=dict(id='old',kind='storyboard',status='FAILED',error='模型表示不能按原文处理，已保留回执。',
                 artifacts={'diagnostic':{'category':'content_restriction'},'transport_raw':receipt()})
        before=copy.deepcopy(job)
        fetch=Mock(return_value=job)
        brief={k:v for k,v in job.items() if k!='artifacts'}
        self.assertIn('输出审核命中性内容（高风险）',job_notice(brief,fetch))
        self.assertIsNone(job_notice(dict(brief,status='SUCCEEDED'),fetch))
        self.assertIsNone(job_notice(dict(brief,error='unrelated'),fetch))
        self.assertEqual(job_notice(job,fetch),job_notice(brief,lambda _:job))
        self.assertEqual(job,before)
        fetch.assert_called_once_with('old')

    def test_paused_flow_reports_only_unresolved_episodes(self):
        from types import SimpleNamespace
        from backend.auto_workflow import AutoWorkflow, _filtered_board_notice
        jobs={'a':dict(id='a',episode_id='EP001',project_id='p',status='FAILED',kind='storyboard',
                      artifacts=dict(diagnostic=dict(category='content_restriction',finish_reason='content_filter'),
                                     transport_raw=receipt())),
              'b':dict(id='b',episode_id='EP002',project_id='p',status='UNKNOWN',kind='storyboard')}
        auto=AutoWorkflow(SimpleNamespace(store=SimpleNamespace(state={'jobs':jobs})))
        flow=dict(status='PAUSED',stage='storyboard',project_id='p',job_id='a',job_ids=['a','b'],
                  error=_filtered_board_notice('EP001'))
        view=auto._view(flow)
        self.assertIn('EP001 上游输出审核命中性内容（高风险）',view['error'])
        self.assertIn('EP002 结果待确认',view['error'])
        self.assertEqual(view['job_error'],job_notice(jobs['a']))
        self.assertEqual(flow['error'],_filtered_board_notice('EP001'))
        flow['error']='原稿已经发生变化'
        self.assertEqual(auto._view(flow)['error'],flow['error'])

    def test_damaged_receipt_and_refusal_do_not_leak_or_guess(self):
        self.assertEqual(filter_hits('data: {"filtered":true,\n\ndata: [DONE]'),[])
        wire=frame(dict(choices=[dict(delta=dict(refusal='SENSITIVE'),finish_reason='stop')]))
        self.assertIn('拒绝生成',str(self.failure(wire)))
