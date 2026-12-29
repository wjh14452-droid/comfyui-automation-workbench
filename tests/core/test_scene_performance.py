import copy
import unittest
from backend import scene_performance as perf


class ScenePerformanceTests(unittest.TestCase):
    def setUp(self):
        self.scenes=[{'source_paragraph_ids':['a','b']}]
        self.first=dict(scene_ref='hall',shot_scale='medium',visible_characters=[{'binding_ref':'lead'}],
                        prop_refs=['rose'],source_paragraph_ids=['a'],director_plan='夜内，同轴双人中景')
        self.second=dict(self.first,source_paragraph_ids=['b'],director_plan='夜内，原机位接续。人物仍持花。')
    def pick(self,**changes):
        return perf.select_opening({'shots':[self.first]},{'shots':[dict(self.second,**changes)]},scenes=self.scenes)
    def test_match(self):
        before=copy.deepcopy(self.second)
        self.assertEqual('previous_tail',self.pick())
        self.assertEqual(before,self.second)
    def test_independent(self):
        for args in [dict(source_paragraph_ids=['else']),dict(scene_ref='garden'),dict(shot_scale='close'),
                     dict(visible_characters=[{'binding_ref':'other'}]),dict(prop_refs=[]),
                     dict(director_plan='日内，原机位接续'),dict(director_plan='夜内，独立起镜'),
                     dict(director_plan='夜内，原机位接续。切到对面'),
                     dict(director_plan='夜内，新的机位'),dict(director_plan='原机位接续')]:
            with self.subTest(**args):
                self.assertEqual('independent',self.pick(**args))
    def test_disabled(self):
        self.assertEqual('independent',perf.select_opening({'shots':[self.first]},{'shots':[self.second]},scenes=self.scenes,supported=False))
    def test_page_and_speech_isolation(self):
        p=dict(required_action_clauses={'a':['佯装轻松'],'b':['飞退后跌坐'],'c':['突然加速']},
               required_dialogue=[{'text':'不小心摔倒了'}],
               shooting_schedule={'S001':{'shot_1':dict(paragraph_ids=['a']),'shot_2':dict(paragraph_ids=['c'],reaction_only=True)},
                                  'S002':{'shot_1':dict(paragraph_id='b')}})
        self.assertEqual('S001.shot_1 表里反差',perf.arc(p,['S001']))
        self.assertIn('余势',perf.arc(p,['S002']))
        self.assertNotIn('突然加速',perf.arc(p))
    def test_stages(self):
        for s,key in [('她似笑非笑','private intention'),('他扣住了她的手','impulse'),('她肩背弓起捂腹','strain'),
                      ('他突然转身','Accelerate')]:
            self.assertIn(key,perf.cue(s))
        self.assertEqual('',perf.cue('她站在窗前'))
    def test_lift_scoped_shots(self):
        def row(shot):
            return dict(shot_scale=shot['shot_scale'],director_plan=shot['director_plan'],
                        shot_references=dict(scope_ref='hall',source_paragraph_ids=shot['source_paragraph_ids'],
                                             visible_characters=shot['visible_characters'],prop_refs=shot['prop_refs']))
        self.assertEqual('previous_tail',perf.route_fresh({'first_shot':row(self.first)},{'first_shot':row(self.second)},self.scenes))


    def test_no_false_matches_for_negation_or_motion(self):
        for plan in ('夜内，不要原机位接续。','夜内，原机位接续，切至反打。','夜内，原机位接续，运动中切。','夜内，原机位接续，断电。'):
            self.assertEqual('independent',self.pick(director_plan=plan))
        self.assertEqual('independent',perf.select_opening({'shots':[self.first]},
            {'shots':[self.second],'opening_frame_mode':'independent'},scenes=self.scenes))

    def test_only_marked_crop_is_eyes_only(self):
        from backend.cinematic_direction import checks
        self.assertFalse(any('Eyes only' in h for h in checks({'director_plan':'双人中景，眼部受暖光。'})))
        self.assertTrue(any('Eyes only' in h for h in checks({'director_plan':'切至眉眼大特写。'})))

    def test_actor_intention_is_not_a_listener_cue(self):
        from backend.cinematic_direction import attach
        item={'dialogue_refs':[0]}
        attach(item,[{'director_plan':'后脑背影，保持得意。','dialogue':[{'turn_ref':'T'}]}],['1'],
               [{'turn_ref':'T','voice_mode':'internal'}])
        self.assertIn('Only the owner',item['staging_checks']['1'])
        self.assertNotIn('Time the change',item['staging_checks']['1'])
        self.assertNotIn('private intention',item['staging_checks']['1'])
    def test_scene_rhythm_in_order(self):
        p={'required_action_clauses':{'a':['试探'],'b':['推开'],'c':['假意']},
           'shooting_schedule':{'S001':{'shot_1':{'paragraph_id':'a'},'shot_2':{'paragraph_id':'b'},'shot_3':{'paragraph_id':'c'}}}}
        text=perf.arc(p)
        self.assertLess(text.index('shot_2'),text.index('shot_3'))
