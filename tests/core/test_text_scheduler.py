import tempfile
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.auto_workflow import AutoWorkflow
from backend.data_home import initialize_home
from backend.engine import Engine
from backend.input_budget import input_cost
from backend.store import FlowError


def episode_job(eid, status='RUNNING', **extra):
    return dict(id=eid, kind='storyboard', project_id='P', episode_id=eid,
                status=status, input_snapshot={'version': 1}, **extra)


class TextScheduling(unittest.TestCase):
    def setUp(self):
        self.project = dict(id='P', version=1, episodes=[dict(id=f'EP{i:03}') for i in range(1, 33)])
        self.flow = dict(id='F', project_id='P', stage='storyboard', status='ACTIVE', index=0,
                         version=1, text_mode='fixture', job_id=None, job_ids=[], storyboard_input_sha256='ok')
        self.capacity = {}
        registry = {'active_id':'test', 'items':{'test':{'capacity':self.capacity}}}
        workbench = {'auto_flows':{'F':self.flow}, 'text_interfaces':registry}
        self.engine = Engine.__new__(Engine)
        self.engine.store = SimpleNamespace(state={'jobs':{}, 'workbench':workbench}, lock=nullcontext(),
                                            project=lambda pid:self.project, save=Mock())
        self.engine.provider = SimpleNamespace(profile=lambda:{'mode':'fixture'})
        self.engine.storyboard_input_fingerprint = lambda p:'ok'
        self.engine.validation = Mock(return_value={'ready':True})
        self.auto = AutoWorkflow(self.engine)
        self.auto._start_job = Mock(side_effect=lambda pid,body:{
            'job':{'id':body.get('episode_id','plan'), 'status':'QUEUED'}, 'project':{'version':1}})

    def test_full_slots_never_validate_the_backlog(self):
        self.flow['job_ids'] = ['EP001', 'EP002']
        self.auto.store.state['jobs'] = {eid:episode_job(eid) for eid in self.flow['job_ids']}
        result = self.auto.advance('F')
        self.assertEqual(result['job_ids'], ['EP001','EP002'])
        self.engine.validation.assert_not_called()
        self.auto._start_job.assert_not_called()

    def test_skip_invalid_and_reserved_then_stop_at_capacity(self):
        self.auto.store.state['jobs']['EP002'] = episode_job('EP002')
        self.engine.validation.side_effect = lambda p,eid:{'ready':eid!='EP001'}
        result = self.auto.advance('F')
        self.assertEqual(result['job_ids'], ['EP002','EP003'])
        self.assertEqual([call.args[1] for call in self.engine.validation.call_args_list], ['EP001','EP003'])
        self.assertEqual(self.auto._start_job.call_args.args[1]['request_id'], 'auto:F:storyboard:2')

    def test_invalid_first_episode_only_pauses_when_none_are_ready(self):
        self.engine.validation.side_effect = lambda p,eid:{
            'ready':False, 'issues':[{'severity':'error', 'message':'缺少引用'}]}
        result = self.auto.advance('F')
        self.assertEqual(result['status'], 'PAUSED')
        self.assertTrue(result['error'].startswith('EP001：缺少引用'))
        self.auto._start_job.assert_not_called()

    def test_compacted_asset_requests_keep_the_first_overflow_boundary(self):
        self.capacity.update(input_tokens=100)
        def request(p, kind, asset_ids):
            size = 500 if len(asset_ids) in (2, 4) else 1
            return {'system':'x'*size, 'payload':{}, 'response_format':{}}
        self.engine.request_for = Mock(side_effect=request)
        self.assertEqual(self.auto._prompt_batch(self.project, ['a','b','c','d']), ['a'])
        self.assertEqual(self.engine.request_for.call_count, 3)
        self.capacity.update(input_tokens=1)
        self.engine.request_for.reset_mock()
        with self.assertRaises(FlowError) as caught:
            self.auto._prompt_batch(self.project, ['a'])
        self.assertEqual(caught.exception.code,'PROMPT_INPUT_CAPACITY')
        self.engine.request_for.assert_called_once()

    def test_prop_batch_includes_an_exact_fit_and_uses_complete_request(self):
        self.flow.update(stage='plan',plan_phase='props')
        self.project['assets']=[dict(asset_id='A', asset_type='PROP', definition={})]
        for row in self.project['episodes']:
            row['text']='原文😀'*100
        target=[ep['id'] for ep in self.project['episodes'][:19]]
        request=self.engine.request_for(self.project, 'plan_prop_evidence', batch_episode_ids=target)
        self.capacity.update(input_tokens=input_cost(request,{'input_tokens':1}))
        with patch.object(self.engine,'request_for',wraps=self.engine.request_for) as builder:
            self.auto.advance('F')
        self.assertLessEqual(builder.call_count, 8)
        self.assertEqual(self.auto._start_job.call_args.args[1]['batch_episode_ids'], target)


class ScopedScheduling(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        initialize_home(home.name)
        self.engine = Engine(home.name, seed=False)
        self.auto = AutoWorkflow(self.engine)
        self.store = self.engine.store
        with self.store.project_write('P'):
            state = self.store.state
            state['projects']['P'] = dict(id='P',version=1,episodes=[dict(id='EP001')])
            state['workbench']['auto_flows'] = {'F':dict(
                id='F',project_id='P',stage='storyboard',status='ACTIVE',version=1,
                job_id='child',job_ids=['child'],auto_storyboard_sources={'EP001':'parent','EP002':'older'})}
            state['jobs'] = {
                'child':dict(episode_job('EP001','FAILED',auto_repair_of_job_id='parent'),id='child'),
                'parent':dict(episode_job('EP001','FAILED',raw='receipt'),id='parent'),
                'older':dict(episode_job('EP002','FAILED'),id='older'),
                'video':dict(episode_job('EP002'),id='video',kind='media_video',segment_id='SEG0001'),
            }
            self.store.save()

    def test_recovery_loads_only_referenced_parent_and_keeps_media_intact(self):
        with self.store.project_write('P'):
            self.auto._load_flow_jobs('F','P')
            jobs=self.store.state['jobs']
            self.assertEqual(set(jobs), {'child','video'})
            self.assertNotIn('input_snapshot',jobs['video'])
            self.assertEqual(jobs['video']['segment_id'],'SEG0001')
            with patch.object(self.engine,'_storyboard_publishable',return_value=True), \
                 patch('backend.text_results.TextResults.save',return_value={'job':{}}) as save:
                self.assertTrue(self.auto._recover_storyboard_chain(self.store.project('P'),
                                self.auto._flows()['F'],jobs['child']))
            self.assertEqual(save.call_args.args[2]['source_job_id'], 'parent')
            self.assertNotIn('older',jobs)
            self.store.save()
        with self.store.project_write('P'):
            self.store.load_scoped_jobs(ids=['video'])
            self.assertEqual(self.store.state['jobs']['video']['input_snapshot'],{'version':1})

    def test_live_card_uses_summary_but_terminal_receipt_is_complete(self):
        with self.store.read_context():
            self.auto._load_view_state('P', {'job_ids':['video','parent']})
            jobs=self.store.state['jobs']
            self.assertNotIn('input_snapshot',jobs['video'])
            self.assertEqual(jobs['parent']['raw'],'receipt')
            self.assertIn('input_snapshot',jobs['parent'])

    def test_repair_count_checks_original_contract_and_missing_projection(self):
        with self.store.project_write('P'):
            jobs=self.store.state['jobs']
            for jid, eid, prefix in [('same','EP001','F'), ('old','EP001','F'),
                                     ('other','EP002','F'), ('other_flow','EP001','F1')]:
                jobs[jid]=dict(episode_job(eid, 'FAILED'),id=jid,request_id=f'auto:{prefix}:{jid}',
                               request={'patch_contract':'patch'})
            self.store.save()
            db=self.store.connection
            db.execute("DELETE FROM job_search_projection WHERE job_id='same'")
            db.execute("UPDATE job_search_projection SET document='{}' WHERE job_id='old'")
            self.auto._load_flow_jobs('F','P')
            flow=self.auto._flows()['F']
            flow['storyboard_input_sha256']=self.engine.storyboard_input_fingerprint(self.store.project('P'))
            with patch.object(self.auto,'_recover_storyboard_chain',return_value=False):
                result=self.auto._storyboard_advance(flow,self.store.project('P'))
            self.assertEqual(result['auto_storyboard_repair_totals'],{'EP001':2})

    def test_dialogue_history_is_loaded_only_for_actual_recovery_and_bounded(self):
        with self.store.project_write('P'):
            flow=self.auto._flows()['F']
            flow.update(stage='draft', job_id='d4', job_ids=[])
            for i in range(5):
                rid='auto:F:dialogue_repair:S:r'+str(i)
                jid='d'+str(i)
                self.store.state['jobs'][jid]=dict(id=jid,project_id='P',kind='dialogue_repair',
                    status='FAILED',request_id=rid,request={'repair_allowed_ids':['S']})
                self.store.state['requests']['P:'+rid]=jid
            self.store.save()
        with self.store.project_write('P'):
            self.auto._load_flow_jobs('F','P')
            jobs=self.store.state['jobs']
            self.assertEqual(set(jobs),{'video','d4'})
            p=self.store.project('P')
            p['draft_staging']={'independent_review':{'candidate':{'source_span_prefix':'sample'}}}
            self.auto._recover_dialogue_scope_history(self.auto._flows()['F'],p,jobs['d4'])
            self.assertEqual(set(jobs),{'video','d2','d3','d4'})
