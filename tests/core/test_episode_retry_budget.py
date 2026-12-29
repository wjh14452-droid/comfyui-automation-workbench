import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.auto_workflow import AutoWorkflow
from backend.store import FlowError


class EpisodeRetryBudgetTests(unittest.TestCase):
    def setUp(self):
        self.project={'id':'P','version':5,'storyboards':{},'episodes':[{'id':'E1'},{'id':'E2'}]}
        self.flow={'id':'F','project_id':'P','version':5,'stage':'video_prompts','status':'ACTIVE',
                   'auto_expansion_repairs':{'E1':2},'video_prompt_seen_episodes':['E1']}
        self.store=SimpleNamespace(state={'projects':{'P':self.project},'jobs':{},'workbench':{'auto_flows':{'F':self.flow}}},
                                   save=Mock(),project=Mock(return_value=self.project),expected=Mock(),project_write=lambda _:nullcontext())
        self.engine=SimpleNamespace(store=self.store,storyboard_parallel_limit=lambda:1)
        self.auto=AutoWorkflow(self.engine)
        self.auto._start_job=Mock(return_value={'project':{'version':5},'job':{'id':'next'}})
        self.auto._reuse_expansion_receipts=Mock(side_effect=lambda f,p,e,ids:ids)

    def tick(self, remaining):
        with patch('backend.storyboard_expansion.scheduled_missing_segments',return_value=remaining):
            self.auto._video_prompts_advance(self.flow,self.project)

    def stream_checkpoint(self, *reasons):
        self.store.state['jobs']['J']={
            'id':'J','project_id':'P','episode_id':'E1','kind':'video_prompts',
            'status':'UNKNOWN','segment_ids':['S1','S2'],
            'artifacts':{'diagnostic':{'category':'incomplete_stream'}},
            'expansion_coverage':{'stream_incomplete':True,'applied_segment_ids':['S1']}}
        self.flow.update(version=5,job_ids=['J'],service_retry_deadlines={'J':123})
        self.project['version']=5+len(reasons)
        self.store.connection=Mock()
        self.store.connection.execute.return_value.fetchall.return_value=[{'reason':r} for r in reasons]
        return self.store.state['jobs']['J']

    def test_saved_stream_prefix_during_retry_wait_is_not_a_user_edit(self):
        self.stream_checkpoint('partial_stream:J','manual_media_jobs','media_result:media_video')
        self.tick([(0,'E1',['S2'])])
        self.assertEqual((self.flow['version'],self.flow['status']),(8,'ACTIVE'))
        self.assertEqual(self.flow['job_ids'],['J'])
        self.assertEqual(self.flow['service_retry_deadlines'],{'J':123})
        self.auto._start_job.assert_not_called()

    def test_partial_stream_does_not_hide_foreign_or_manual_revisions(self):
        for extra in ('partial_stream:OTHER','manual_edit','job_result:video_prompts'):
            with self.subTest(extra=extra):
                self.stream_checkpoint('partial_stream:J',extra)
                self.flow.update(status='ACTIVE',error=None)
                self.tick([(0,'E1',['S2'])])
                self.assertEqual((self.flow['version'],self.flow['status']),(5,'PAUSED'))
        self.auto._start_job.assert_not_called()

    def test_previous_pause_describes_real_remaining_scope_without_writing(self):
        self.stream_checkpoint('partial_stream:J')
        old='项目已被修改，请检查分镜后继续。'
        self.flow.update(status='PAUSED',error=old)
        with patch('backend.storyboard_expansion.missing_segments',return_value=['S2']), \
                patch('backend.dialogue_rounds.progress',return_value={}), \
                patch('backend.auto_workflow.active_capacity',return_value={}):
            view=self.auto._view(self.flow)
            self.assertIn('E1 响应流中断，已保存 1/2 段，待补 1 段',view['error'])
            self.assertEqual(view['status'],'PAUSED')
            self.assertEqual(self.flow['error'],old)
            self.store.connection.execute.return_value.fetchall.return_value=[{'reason':'manual_media_jobs'}]
            self.assertEqual(self.auto._view(self.flow)['error'],old)
        self.store.save.assert_not_called()
        self.auto._start_job.assert_not_called()

    def test_checkpoint_must_match_current_job_and_valid_applied_rows(self):
        for change in ({'project_id':'OTHER'}, {'status':'FAILED'}, {'segment_ids':['S2']},
                       {'expansion_coverage':{}}, {'artifacts':{}}, {'kind':'storyboard'}):
            with self.subTest(change=change):
                job=self.stream_checkpoint('partial_stream:J')
                job.update(change)
                self.flow.update(status='ACTIVE',error=None)
                self.tick([(0,'E1',['S2'])])
                self.assertEqual(self.flow['status'],'PAUSED')
        self.auto._start_job.assert_not_called()

    def test_skip_exhausted_episode_without_consuming_slot(self):
        self.tick([(0,'E1',['S1']),(1,'E2',['S2'])])
        self.assertEqual(self.flow['status'],'ACTIVE')
        self.assertEqual(self.flow['expansion_deferred'],{'E1':['S1']})
        self.assertEqual(self.auto._start_job.call_args.args[1]['episode_id'],'E2')

    def test_manual_allowance_is_scoped_persistent_and_compare_and_set(self):
        self.tick([(0,'E1',['S1'])])
        self.assertEqual(self.flow['status'],'PAUSED')
        self.auto._scoped_flow_project=lambda _: 'P'
        self.auto._load_flow_jobs=Mock()
        self.auto._view=lambda f:f.copy()
        options={'expected_version':5,'episode_id':'E1','expected_limit':2,'additional_attempts':2}
        with patch('backend.storyboard_expansion.missing_segments',return_value=['S1']):
            self.auto.grant_expansion_retries('F',options)
            with self.assertRaises(FlowError):self.auto.grant_expansion_retries('F',options)
        self.assertEqual(self.flow['expansion_retry_limits'],{'E1':4})
        self.assertEqual(self.flow['status'],'ACTIVE')
        self.tick([(0,'E1',['S1'])])
        self.assertEqual(self.flow['auto_expansion_repairs']['E1'],3)
        self.assertEqual(self.auto._start_job.call_args.args[1]['segment_ids'],['S1'])
        self.assertEqual(self.auto._repair_budget(self.flow,'E2'),2)

    def test_only_remaining_exhausted_episodes_pause_and_finished_episode_does_not_repeat(self):
        self.tick([(0,'E1',['S1'])])
        self.auto._start_job.assert_not_called()
        self.assertTrue(self.auto._budget_pause(self.flow))
        self.flow.update(status='ACTIVE',error=None,job_ids=[])
        # Missing work alone is not a completion certificate. Supply a real
        # two-episode board when the scheduler reports an empty backlog.
        from test_text_completion import confirmed_project
        engine, project = confirmed_project()
        self.engine.validation = engine.validation
        self.project.update({k: v for k, v in project.items() if k not in ('id', 'version')})
        self.tick([])
        self.assertEqual(self.flow['stage'],'images')
        self.assertEqual(self.flow['status'],'COMPLETED')
        self.assertEqual(self.flow['text_totals']['video_prompts'], 2)
        self.auto._start_job.assert_not_called()

    def test_unrelated_or_unknown_pause_is_not_released(self):
        self.flow.update(status='PAUSED',error='结果未决',expansion_deferred={'E1':['S1']})
        self.auto._scoped_flow_project=lambda _: 'P'
        self.auto._load_flow_jobs=Mock()
        self.auto._view=lambda f:f.copy()
        self.store.state['jobs']['j']={'kind':'video_prompts','episode_id':'E1','project_id':'P','status':'UNKNOWN'}
        with self.assertRaises(FlowError):
            self.auto.grant_expansion_retries('F',{'expected_version':5,'expected_limit':2,'episode_id':'E1','additional_attempts':1})
        self.assertEqual(self.flow['status'],'PAUSED')
        self.assertNotIn('expansion_retry_limits',self.flow)
