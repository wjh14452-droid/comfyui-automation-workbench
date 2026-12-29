"""Isolated coverage for versioned director notes and immutable legacy requests."""
import copy
import unittest
from unittest.mock import patch
from backend import cinematic_direction as c, director_brief, timed_script as timing
from backend import storyboard_repair as repair, storyboard_expansion as expansion
from backend.engine import Engine


class DirectorTests(unittest.TestCase):
    def test_project_boundary(self):
        p=Engine.__new__(Engine)._base('A','text','a.txt')
        self.assertTrue(c.enabled(p))
        for old in ({},{c.KEY:'older'}, {'direction_policy':'continuous_performance_v1'}):
            self.assertFalse(c.enabled(old))
            self.assertNotIn(c.BRIEF,repair._scoped_directing_rules(old))
        self.assertIn(c.BRIEF, repair._scoped_directing_rules(p))
        self.assertIn('staging_checks',expansion.REQUEST_ONLY_FIELDS)

    def test_no_dialogue_trigger_multiple_motion_types_and_bound(self):
        p={'required_dialogue':[{'text':'追赶、扭打、暴雨。'}]}
        self.assertNotIn('地标',c.planning(p))
        self.assertNotIn('水流',c.planning(p))
        p['required_action_clauses']={'P':['在暴雨中奔跑。','她交给他一封信。','他推开她。']*300}
        new=c.planning(p)
        for key in ('位移以地标','交接同框','抵抗方向','水流'):
            self.assertEqual(1,new.count(key))
        self.assertLess(len(new),1100)

    def test_page_follows_only_issued_actions(self):
        p={'required_action_clauses':{'A':['奔跑'],'B':['推开'],'C':['暴雨']},
           'shooting_schedule':{'S1':{'a':{'paragraph_ids':['A']},'b':{'paragraph_ids':['C'],'reaction_only':True}},
                                'S2':{'a':{'paragraph_id':'B'}}}}
        before=copy.deepcopy(p)
        first=c.planning(p,locked=True,selected=['S1'])
        self.assertIn('地标',first)
        self.assertNotIn('抵抗方向',first)
        self.assertNotIn('水流',first)
        self.assertNotIn('未锁时',first)
        self.assertIn('抵抗方向',c.planning(p,locked=True,selected=['S2']))
        self.assertEqual(p,before)

    def test_visibility(self):
        self.assertIn('Eyes only',c.checks({'director_plan':'眼部大特写，嘴唇紧合。'})[0])
        self.assertIn('Hands only',c.checks({'director_plan':'手部特写，松手。'})[0])
        self.assertIn('posture',c.checks({'director_plan':'从手部特写硬切全景。'})[0])
        self.assertNotIn('Hands only',' '.join(c.checks({'director_plan':'从手部大特写切至中景。'})))
        self.assertIn('Tight timing',c.checks({'director_plan':'先抬手，然后抓住，再松开。','start':1,'end':2})[0])

    def test_scoped_review(self):
        shots=[{'director_plan':'眼部特写'},{'director_plan':'急停，手握包裹。'}]
        before=copy.deepcopy(shots)
        item={}
        c.attach(item,shots,['2'])
        self.assertEqual(['2'],list(item['staging_checks']))
        self.assertIn('landmark',item['staging_checks']['2'])
        self.assertEqual(shots,before)

    def test_movement_weights_are_soft(self):
        p={'required_dialogue':[],'required_action_clauses':{'A':['冲出门','急停','推开他'],'B':['望向门口']}}
        self.assertEqual({'A':2},c.movement_loads(p))
        beats=[(x,'room',None,12,25) for x in 'AB']
        scopes=[dict(scope_ref='room',source_paragraph_ids=list('AB'))]
        with patch.object(timing,'_beats',return_value=beats),patch.object(timing,'scopes',return_value=scopes),\
             patch.object(timing,'issued_menu',return_value=({},)),\
             patch('backend.scene_continuity.boundaries',return_value={}),\
             patch('backend.shot_form_contract.transitions',return_value=[]):
            old={'payload':p}
            new={**old,c.KEY:c.VERSION}
            before=timing.compile_episode(old)
            after=timing.compile_episode(new)
            self.assertEqual(5,before['S001']['shot_1']['end'])
            self.assertGreater(after['S001']['shot_1']['end'],5)
            self.assertEqual(10,after['S001']['shot_2']['end'])
            self.assertEqual(before,timing.compile_episode(old))

    def test_free_planning_keeps_legacy(self):
        p={'required_action_clauses':{'A':['他奔跑。','她松手。']}}
        old=director_brief.render(p)
        self.assertNotIn(c.BRIEF,old)
        self.assertIn(c.BRIEF,director_brief.render(p,cinematic=True))
        self.assertEqual(old,director_brief.render(p))



    def test_internal_voice_and_gap_are_not_spread_to_the_next_shot(self):
        shots=[{'director_plan':'他面部近景','dialogue':[{'turn_ref':'A'}]},
               {'director_plan':'手指停在半寸外','dialogue':[{'turn_ref':'B'}]}]
        shared=[dict(turn_ref='A',voice_mode='internal'), dict(turn_ref='B',voice_mode='source')]
        item={'dialogue_refs':[0,1]}
        c.attach(item,shots,['1','2'],shared)
        self.assertIn('inner voice',item['staging_checks']['1'])
        self.assertNotIn('inner voice',item['staging_checks']['2'])
        self.assertIn('negative space',item['staging_checks']['2'])
        self.assertIn('双唇自然合拢',c.planning({'required_dialogue':shared}))
        self.assertNotIn('双唇自然合拢',c.planning({'required_dialogue':shared[1:]}))

    def test_legacy_timing_remains_when_no_eligible_motion(self):
        p={'required_action_clauses':{'P':['他看向远处。']}}
        self.assertFalse(c.movement_loads(p))
        self.assertFalse(c.movement_loads({'required_dialogue':[{'text':'先奔跑、再推开、最后关门'}]}))

    def test_inner_voice_eyes_crop_wins_over_generic_mouth_instruction(self):
        notes=c.checks(dict(director_plan='固定眼部特写，眉眼不动。'),internal=True)
        self.assertTrue(any('nasal bridge' in s for s in notes))
        self.assertFalse(any('lips are visible' in s for s in notes))

    def test_long_speech_can_cut_without_touching_the_next_line(self):
        base={'payload':{'required_dialogue':[{'turn_ref':'T','text':'One. Two.'}]}}
        req={**base,c.KEY:c.VERSION,'cinematic_clause_cuts':['whole']}
        def choices(r):
            return ({'a':('T',0,5),'b':('T',5,9)} if r.get('cinematic_clause_cuts')
                    else {'whole':('T',0,9)}),{},[]
        first=dict(start=0,end=6,speech_ref='whole',reply_ref=None,paragraph_ids=['P1'],reaction_only=False)
        last=dict(start=6,end=10,speech_ref=None,reply_ref=None,paragraph_ids=['P2'],reaction_only=True)
        plan={'S001':{'shot_1':first,'shot_2':last}}
        with patch.object(timing,'issued_menu',side_effect=choices),patch('backend.storyboard_speech_choices._seconds',return_value=2):
            self.assertEqual(['whole'],timing._cut_options(base,plan))
            result=timing._insert_cuts(req,plan,base)['S001']
        self.assertEqual([('a',0,3),('b',3,6),(None,6,10)],
                         [(x['speech_ref'],x['start'],x['end']) for x in result.values()])
        self.assertEqual(first['end'],6)

    def test_four_shots_and_reply_pairs_are_not_split(self):
        row=dict(start=0,end=5,speech_ref='a',reply_ref='b',paragraph_ids=['p'])
        with patch.object(timing,'issued_menu',return_value=({}, {}, [])):
            self.assertEqual([],timing._cut_options({}, {'S001':{'shot_1':row}}))
            full={str(i):dict(row,reply_ref=None) for i in range(4)}
            self.assertEqual([],timing._cut_options({}, {'S002':full}))

    def test_scene_lighting_and_motivated_cuts_are_present(self):
        text=c.planning({},locked=True)
        self.assertIn('白平衡',text)
        self.assertIn('光源',text)
        self.assertIn('同一人跨镜原声连续',text)
        self.assertIn('剧情换灯',text)

    def test_impact_and_first_result_keep_their_order_without_moving_speech(self):
        def shot(i,keys=(),floor=15):
            return timing.Shot(i,('P'+str(i),),('s',),keys,floor,26,0)
        a,b,c1,d,e=shot(1),shot(2),shot(3),shot(4,('say',)),shot(5)
        both=timing.Shot(4,('P3','P4'),('s',),('say',),35,58,0)
        blocks=[(a,b),(both,e)]
        timing._complete_impulses(blocks,{2:[c1,both],3:[d]}, {2})
        self.assertEqual(blocks,[(a,b,c1),(d,e)])
        full=[(shot(1,floor=64),b),(both,e)]
        before=copy.deepcopy(full)
        timing._complete_impulses(full,{2:[shot(3,floor=30)],3:[d]}, {2})
        self.assertEqual(full,before)

    def test_impulse_never_crosses_dialogue_or_scene(self):
        body={'required_action_clauses':{'a':['她踹向他。'],'b':['他向后飞出，撞在柱子上。']}}
        left=('a','room',None,15,25)
        self.assertEqual(c.kinetic_boundaries(body,[left,('b','room',None,15,30)]),{1})
        for right in [('b','road',None,15,22),('b','room','speech',15,22)]:
            self.assertFalse(c.kinetic_boundaries(body,[left,right]))

    def test_no_light_transfer_on_time_change_and_no_talking_face_request(self):
        shot=dict(director_plan='人物后脑背影，视线向前')
        self.assertIn('facing away',' '.join(c.checks(shot,True)))
        for same,plan,expect in [(True,'夜内，反打。',True),(True,'转场，天亮。',False),(False,'日外，路口。',False)]:
            item=dict(previous_end_state_same_scene=same,previous_end_state={'lighting':'门内暖光'})
            c.attach(item,[dict(director_plan=plan)],['1'])
            self.assertEqual('previous_end_state.lighting' in str(item.get('staging_checks')),expect)
    def test_only_new_plans_allow_matching_frame(self):
        legacy=director_brief.render({})
        current=director_brief.render({},cinematic=True)
        self.assertIn('不依赖尾帧',legacy)
        self.assertNotIn('不依赖尾帧',current)
        self.assertIn('previous_tail',current)
        self.assertNotIn('For new automatic plans use opening_frame_mode independent.',current)
