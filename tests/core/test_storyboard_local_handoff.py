import copy
import unittest
from types import SimpleNamespace

from backend import storyboard_locked_pacing as pacing
from backend import storyboard_expansion
from backend.auto_workflow import AutoWorkflow, _filtered_board, _RETRY_REMAINDER
from backend.shot_identity import normalize_roster_names
from backend.storyboard_speech_choices import windows


class LocalHandoff(unittest.TestCase):
    def setUp(self):
        self.project = {
            'id': 'p', 'episodes': [{'id':'e'}, {'id':'next'}], 'draft': {'confirmed_version':1},
            'storyboards': {'e': {
                'confirmed_version':1, 'source_job_id':'a', 'contract':storyboard_expansion.PLAN_CONTRACT,
                'technical': {'episode_id':'e', 'segments':[{'shots':[{'director_plan':'Turn.'}]}]}}}}
        self.jobs = {'a': {'id':'a','episode_id':'e','project_id':'p','kind':'storyboard',
                           'status':'UNKNOWN','error':'old error','raw':'preserved'}}
        self.flow = {'status':'PAUSED','stage':'storyboard','project_id':'p','job_id':'a',
                     'job_ids':['a'],'error':_RETRY_REMAINDER}
        self.auto = AutoWorkflow(SimpleNamespace(store=SimpleNamespace(state={'jobs':self.jobs})))

    def project_view(self):
        result = copy.deepcopy(self.flow)
        self.auto._project_paused_boards(result, self.project)
        return result

    def test_saved_board_clears_only_the_view(self):
        v=self.project_view()
        self.assertEqual((v['index'],v['job_id'],v['job_ids'],v['error']),(1,None,[],None))
        self.assertEqual(self.flow['job_id'],'a')
        self.assertEqual(self.jobs['a']['status'],'UNKNOWN')
        self.assertEqual(self.jobs['a']['raw'],'preserved')

    def test_filtered_episode_notice_expires_only_with_its_own_saved_board(self):
        self.jobs['a'].update(status='FAILED',artifacts={'diagnostic':{
            'category':'content_restriction','finish_reason':'content_filter','http_status':200}})
        self.flow['error']='e：上游明确限制本集内容，已保留回执，未重发。'
        self.assertIsNone(self.project_view()['error'])
        self.assertEqual(self.jobs['a']['raw'],'preserved')
        self.assertTrue(self.flow['error'])
        self.flow['error']='next：上游明确限制本集内容，已保留回执，未重发。'
        self.assertEqual(self.project_view()['error'],self.flow['error'])
        self.project['storyboards']['e']['input_stale']=True
        self.flow['error']='e：上游明确限制本集内容，已保留回执，未重发。'
        self.assertEqual(self.project_view()['error'],self.flow['error'])

    def test_other_receipts_and_coordinator_errors_remain(self):
        self.jobs['b']=dict(self.jobs['a'],id='b',episode_id='next')
        self.flow.update(job_ids=['a','b'],error='old error')
        v=self.project_view()
        self.assertEqual(v['job_ids'],['b'])
        self.assertIsNone(v['job_id'])
        self.assertIsNone(v['error'])
        self.flow.update(job_ids=['a'],error='source changed')
        self.assertEqual(self.project_view()['error'],'source changed')

    def test_incomplete_stale_running_and_foreign_are_not_hidden(self):
        board=self.project['storyboards']['e']
        for k,x in [('input_stale',True), ('confirmed_version',2), ('technical',{})]:
            self.project['storyboards']['e']={**board,k:x}
            self.assertEqual(self.project_view()['job_id'],'a')
        self.project['storyboards']['e']=board
        for k,x in [('status','RUNNING'),('status','QUEUED'),('project_id','other'),('kind','video_prompts')]:
            original=self.jobs['a']
            self.jobs['a']={**original,k:x}
            self.assertEqual(self.project_view()['job_id'],'a')
            self.jobs['a']=original

    def test_only_explicit_terminal_refusal_is_isolated(self):
        diagnostic={'category':'content_restriction','http_status':200,'finish_reason':'stop'}
        j=dict(self.jobs['a'],status='FAILED',artifacts={'diagnostic':diagnostic})
        self.assertFalse(_filtered_board(j))
        diagnostic['refusal']='Unavailable'
        self.assertTrue(_filtered_board(j))
        for status in (401,402,403,429,500):
            diagnostic['http_status']=status
            self.assertFalse(_filtered_board(j))
        diagnostic['http_status']=200
        self.assertFalse(_filtered_board(dict(j,status='UNKNOWN')))

    def test_hand_motion_is_not_a_cast_alias(self):
        roster={'person_roster':[{'person_ref':'CHR_00'+i,'name':'手下','names_and_aliases':['手下']} for i in '12']}
        for line in ('他手下发力拉紧布料。','她手下微微一紧。','她左手下垂。','右手下移。'):
            self.assertEqual(normalize_roster_names(line,roster),line)
        for line in ('他的手下发力。','手下走来。','他手下发力，另一名手下走来。'):
            with self.assertRaisesRegex(ValueError,'多个身份'):
                normalize_roster_names(line,roster)


class RepairPlanning(unittest.TestCase):
    def test_initial_and_repair_respect_the_same_scene_boundary(self):
        turns=[{'turn_ref':t,'source_paragraph_id':t,'text':'Hi!'} for t in 'abc']
        scenes=[{'scene_id':'S1','source_paragraph_ids':['a','b']},{'scene_id':'S2','source_paragraph_ids':['c']}]
        payload={'required_dialogue':turns,'formal_scene_relationships':{'episode':{'scenes':scenes}}}
        first=windows({'payload':payload},{t:(t,0,3) for t in 'abc'},{t:[0,3] for t in 'abc'})
        repair=pacing._repair_windows([{'turn_ref':t,'part_start':0,'part_end':3} for t in 'abc'],
                                      {t['turn_ref']:t for t in turns},{'a':'S1','b':'S1','c':'S2'})
        self.assertEqual([(v['first_part'],v['last_part']) for v in repair],[(1,2),(3,3)])
        self.assertEqual([v['rough_spoken_seconds'] for v in first],[v['rough_spoken_seconds'] for v in repair])
        self.assertEqual(sum(v['parts'] for v in repair),3)

    def test_displayed_text_consumes_a_part_without_consuming_speech_time(self):
        source=[dict(turn_ref='a',delivery='visual_only',part_start=0,part_end=3)]
        self.assertEqual(pacing._repair_windows(source,{'a':{'text':'ABC'}},{})[0],
                         dict(first_part=1,last_part=1,parts=1,rough_spoken_seconds=0,
                              available_for_nonoverlapping_action_seconds=10))

    def test_count_correction_survives_instruction_rendering(self):
        req={pacing.KEY:pacing.COUNT_CONTRACT, pacing.CROSS_SEGMENT_COUNTS:True, 'locked_range_group':{'start_index':2},
             'speech_count_feedback':{'previous_total':21,'required_total':19}}
        self.assertIn('合计为21，本范围实际只发行了19项',pacing.rule(req))
        self.assertNotIn('合计为21',pacing.rule({**req,'locked_range_group':None}))

