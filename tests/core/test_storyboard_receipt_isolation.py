import copy
import unittest

from backend.auto_workflow import _filtered_board, _release_confirmed_empty_boards
from backend.shot_identity import normalize_roster_names
from backend.source_content import discard_redundant_markers
from backend.storyboard_reply_shape import normalize
from backend.storyboard_repair import deduplicate_audible_runs, rebalance_dialogue_cuts, same_repair_scope
from backend import storyboard_locked_pacing as pacing


def line(key, size=3, **attr):
    return dict(turn_ref=key, part_start=0, part_end=size, delivery='source', **attr)


class BoardReceiptIsolation(unittest.TestCase):
    def _local_prop(self):
        from backend.storyboard_scene_scope import KEY,CONTRACT
        from backend.director_brief import MARKER
        scene=dict(scene_id='S',prop_refs=[],location_refs=['L'])
        payload=dict(task_mode='PLAN_EPISODE',asset_roster=[],locked_scene_cast_ids=['S'],
                     formal_scene_relationships=dict(episode=dict(scenes=[scene])))
        req={KEY:CONTRACT,'storyboard_inline_cuts':True,'director_instruction':MARKER,'payload':payload}
        shot=dict(description='她关门。',dialogue=[],shot_references=dict(prop_refs=[]))
        state=dict(person_states=[],lighting='日')
        seg=dict(first_shot=copy.deepcopy(shot),following_shots=[shot],end_state=state)
        obj=dict(episode_id='E',done=True,segments=[dict(segment=seg)],appearance_candidates=[])
        return req,obj,state,shot

    def test_no_registered_prop_restores_the_empty_list_only(self):
        req,obj,state,shot=self._local_prop()
        self.assertEqual(normalize(obj,req),['empty_prop_states'])
        self.assertEqual(state['prop_states'],[])
        self.assertEqual(shot['description'],'她关门。')
        self.assertFalse(normalize(obj,req))

    def test_legacy_prop_label_retains_the_full_state_once(self):
        req,obj,state,shot=self._local_prop()
        state['prop_states']=[dict(prop_ref='木门',state='合上，已反锁。'),dict(prop_ref='外套',state='留在门边。')]
        self.assertEqual(normalize(obj,req),['text_only_prop_states'])
        self.assertFalse(normalize(obj,req))
        self.assertEqual(shot['description'],'她关门。收镜时，木门：合上，已反锁。 外套：留在门边。')
        self.assertEqual(shot['shot_references']['prop_refs'],[])
        self.assertEqual(state['prop_states'],[])

    def test_keep_invalid_references_and_partial_records_visible_to_validation(self):
        for case in ('id','partial','shot','catalog','incomplete','legacy','scene','patch'):
            with self.subTest(case=case):
                req,obj,state,shot=self._local_prop()
                state['prop_states']=[dict(prop_ref='木门',state='已锁'),dict(prop_ref='外套',state='门边')]
                if case=='id':state['prop_states'][-1]['prop_ref']='PROP_003'
                if case=='partial':del state['prop_states'][-1]['state']
                if case=='shot':shot['shot_references']['prop_refs']=['PROP_003']
                if case=='catalog':req['payload']['asset_roster']=[dict(asset_type='PROP',asset_id='PROP_003')]
                if case=='incomplete':obj['done']=False
                if case=='legacy':req.pop('director_instruction')
                if case=='scene':req['payload']['formal_scene_relationships']['episode']['scenes'][0]['prop_refs']=['PROP_003']
                if case=='patch':req['patch_contract']='repair'
                expected=copy.deepcopy(obj)
                self.assertFalse(normalize(obj,req))
                self.assertEqual(obj,expected)

    def test_role_and_location(self):
        roster=[dict(person_ref='CHR_00'+str(i+1),name=n,names_and_aliases=[n])
                for i,n in enumerate(('保镖A','保镖B','佣人','王雪'))]
        scope={r['person_ref'] for r in roster}
        def run(s):
            return normalize_roster_names(s,{'person_roster':roster},scene_scope=scope,
                        visible=scope,source_actions=['保镖A与保镖B走进佣人房。'])
        self.assertEqual(run('两名保镖走进佣人房。'),'PERSON(CHR_001)和PERSON(CHR_002)走进佣人房。')
        self.assertEqual(run('王雪（PERSON(CHR_004）接话'),'PERSON(CHR_004)接话')
        with self.assertRaises(ValueError):run('王雪（PERSON(CHR_002）接话')

    def test_no_fake_prop_or_speaker(self):
        shot=dict(shot_scale='中近景',dialogue=[],shot_references={'prop_refs':[]},description='走近')
        seg=dict(duration=10,opening_frame_mode='cut',first_shot=shot,following_shots=[copy.deepcopy(shot)],
                 end_state={'lighting':'夜','people':[],'props':['桌上留着水杯。']})
        obj=dict(episode_id='E',done=True,segments=[seg],appearance_candidates=[])
        req={'storyboard_inline_cuts':True,'payload':{}}
        original=copy.deepcopy(obj)
        self.assertFalse(normalize(obj,{**req,'patch_contract':'patch'}))
        self.assertEqual(obj,original)
        normalize(obj,req)
        self.assertEqual(shot['shot_scale'],'medium_close')
        self.assertEqual(seg['end_state']['prop_states'],[])
        self.assertIn('水杯',seg['following_shots'][0]['description'])
        self.assertFalse(normalize(obj,req))
        seg=original['segments'][0];seg['end_state']['props']=['PROP_001']
        normalize(original,req)
        self.assertEqual(seg['end_state']['props'],['PROP_001'])

    def test_action_marker_needs_same_shot_or_continuation(self):
        def marker(x):
            return dict(director_plan='转身。[ACTION '+x+']',source_paragraph_ids=['P000001','P000002'],scene_ref='a')
        shots=[marker('P000001.1'),marker('P000001.2'),marker('P000001.3'),marker('P000002.1'),marker('P000002.1')]
        shots[2]['scene_ref']='b';shots[4]['dialogue']=[line('T')]
        payload=dict(required_dialogue=[dict(turn_ref='T',source_paragraph_id='P000002')],
                     source_units=[dict(kind='dialogue',paragraph_id='P000002')],
                     required_action_clauses={'P000001':['a']})
        drops=discard_redundant_markers({'segments':[dict(shots=shots)]},payload)
        # A higher number alone no longer proves continuation. The joint
        # action allocator checks the two performances before stripping it.
        self.assertEqual([x['shot'] for x in drops],[5])
        self.assertIn('ACTION',shots[1]['director_plan'])
        self.assertIn('ACTION',shots[2]['director_plan'])
        self.assertEqual(shots[4]['director_plan'],'转身。')

    def test_explicit_recipient_only_when_unopposed(self):
        t=[dict(turn_ref='T',text='Hi!',speaker_ref='A',source_paragraph_id='p')]
        for first,expected in [(None,True),('C',False)]:
            shots=[dict(start=0,end=3,scene_ref='s',source_paragraph_ids=['p'],
                        dialogue=[line('T',addressee_ref=who)]) for who in (first,'B')]
            self.assertEqual(bool(deduplicate_audible_runs({'segments':[dict(shots=shots)]},t)),expected)
            self.assertEqual(shots[1]['dialogue'][0]['addressee_ref'],'B')
            self.assertEqual(len(shots[0]['dialogue']),int(not expected))

    def test_reserve_short_spoken_beat_only(self):
        def cuts(silent=False):
            t=[dict(turn_ref=str(i),text='abc, '+' '.join(['abc']*(n-1))) for i,n in enumerate((14,16,2))]
            shots=[dict(start=a,end=b,dialogue=[line(v['turn_ref'],len(v['text']))])
                   for v,a,b in zip(t,(0,5.5,9),(5.5,9,10))]
            if silent:shots[-1]['dialogue']=[]
            rebalance_dialogue_cuts({'segments':[dict(shots=shots)]},t)
            return [s['end'] for s in shots]
        self.assertEqual(cuts(),[4.3,9.2,10])
        self.assertEqual(cuts(True),[5.5,9,10])

    def test_undercount_only_for_anchored_voice(self):
        turns={r:dict(turn_ref=r,source_paragraph_id=r,speaker_ref=r,text='Hi!',voice_mode='off_screen') for r in 'ab'}
        ledger=[line(r) for r in 'ab']
        for mode,pin,expected in [('spoken','b',0),('off_screen','c',0),('off_screen','b',1)]:
            turns['b']['voice_mode']=mode
            shots=[dict(start=0,end=5,speech_take=c,source_paragraph_ids=[p]) for c,p in ((1,'a'),(0,pin))]
            pacing._restore_undercount(shots,ledger,turns)
            self.assertEqual(shots[-1]['speech_take'],expected)

    def test_count_explanation_does_not_reopen_forever(self):
        prev=dict(patch_contract='R52_STORYBOARD_RANGE_REPAIR_V1',payload={'technical_issues':[{'code':'DIALOGUE_INCOMPLETE'}]})
        new=dict(prev,speech_count_feedback={'required_total':2,'previous_total':3})
        self.assertTrue(same_repair_scope(prev,prev))
        self.assertFalse(same_repair_scope(prev,new))
        self.assertTrue(same_repair_scope(new,new))

    def test_only_terminal_episode_filter_can_be_isolated(self):
        d=dict(category='content_restriction',finish_reason='content_filter',http_status=200)
        j=dict(status='FAILED',kind='storyboard',episode_id='E',artifacts={'diagnostic':d})
        self.assertTrue(_filtered_board(j))
        self.assertFalse(_filtered_board(dict(j,kind='asset_catalog')))
        self.assertFalse(_filtered_board(dict(j,status='UNKNOWN')))
        for status in (401,402,403,429):
            d['http_status']=status
            self.assertFalse(_filtered_board(j))

    def test_acknowledgement_applies_only_to_blank_request(self):
        j=dict(status='UNKNOWN',kind='storyboard',episode_id='E',id='j')
        ids=['j','other'];flow={}
        for approved in ([],[dict(j,raw='half')],[dict(j,auto_repair_of_job_id='source')]):
            self.assertEqual(_release_confirmed_empty_boards(flow,ids,approved),ids)
        self.assertEqual(flow,{})
        self.assertEqual(_release_confirmed_empty_boards(flow,ids,[j]),['other'])
        self.assertEqual(flow['retry_job_ids'],['j'])
