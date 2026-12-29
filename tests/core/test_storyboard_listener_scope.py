import copy
import unittest

from backend.shot_identity import _unframed_cast, normalize_roster_names
from backend.source_content import bind_listeners, prepare_listeners
from backend.storyboard_locked_pacing import range_locked_parts


class ListenerScopeTests(unittest.TestCase):
    text = '本来不想跟你们这群跳梁小丑一般见识，偏要自己往枪口上撞。'

    def test_crowd_shorthand_keeps_collective_and_independent_identities(self):
        roster = [{'person_ref':'CROWD','name':'围观村民（匿名群体）'},
                  {'person_ref':'NAMED','name':'村民甲'}]
        payload = {'person_roster':roster,'asset_roster':[{'asset_id':'CROWD','asset_type':'CHARACTER',
                                                           'definition':{'crowd_reference':True}}]}
        facts = {'scene_scope':{'CROWD','NAMED'},'visible':{'CROWD','NAMED'},
                 'source_actions':['全村人惊呼，村民甲抱住头。']}
        self.assertEqual(normalize_roster_names('匿名村民群体惊呼，村民甲抱头。',payload,**facts),
                         'PERSON(CROWD)惊呼，PERSON(NAMED)抱头。')
        self.assertEqual(normalize_roster_names('一名村民抬头。',payload,**facts),'一名村民抬头。')

    def test_numbered_role_can_resolve_only_in_its_own_scene(self):
        payload={'person_roster':[{'person_ref':'A','name':'警察'},
                                  {'person_ref':'B','name':'警察甲'},
                                  {'person_ref':'C','name':'警察','names_and_aliases':['警察']} ]}
        facts={'scene_scope':{'B'},'visible':{'B'},'source_actions':['她朝警车站着。']}
        self.assertEqual(normalize_roster_names('她面向警察。',payload,**facts),'她面向PERSON(B)。')
        with self.assertRaisesRegex(ValueError,'另一人没有单独出镜依据'):
            normalize_roster_names('PERSON(B)与另一警察站定。',payload,**facts)

    def test_copied_scene_cast_does_not_populate_an_individual_shot(self):
        cast={'A':'BIND_A','B':'BIND_B','C':'BIND_C'}
        labels={'A':{'顾星辰'},'B':{'警察'},'C':{'林婉'}}
        plan='BIND_A冲过警戒线，滑倒在红毯上。'
        self.assertEqual(_unframed_cast(cast,labels,['顾星辰滑倒。'],set(),set(),plan,plan),
                         {'BIND_B','BIND_C'})
        self.assertEqual(_unframed_cast(cast,labels,['警察随即上前。'],set(),{'C'},plan,plan),set())

    def payload(self, text, voice='spoken'):
        return {'source_units': [{'paragraph_id': 'P', 'kind': 'dialogue', 'text': '林知安：' + text}],
                'required_dialogue': [{'source_paragraph_id': 'P', 'turn_ref': 'T', 'speaker': '林知安',
                                       'speaker_ref': 'A', 'voice_mode': voice, 'text': text}]}

    def test_frozen_group_across_cuts(self):
        payload = self.payload(self.text)
        lines = [{'turn_ref': 'T', 'part_start': a, 'part_end': b, 'addressee_ref': target}
                 for a, b, target in [(0, 18, None), (18, len(self.text), 'A')]]
        rows = [{'segment': {'shots': [{'dialogue': [line]} for line in lines]}}]
        original = copy.deepcopy((rows, payload))
        parts = range_locked_parts(payload, rows, 0, 1, [{'turn_ref': 'T', 'part_start': 0, 'part_end': len(self.text)}])
        self.assertEqual([part['addressee_ref'] for part in parts], [None, None])
        self.assertEqual((rows, payload), original)
        self.assertEqual(len(bind_listeners({'segments': rows}, payload)), 1)
        prepare_listeners(payload)
        self.assertEqual(payload['required_dialogue'][0]['source_listener'], {'group': True})

    def test_quoted_reported_internal_and_third_person(self):
        for text, voice in [('他说：“' + self.text + '”', 'spoken'), (self.text, 'internal'),
                            ('他' + self.text, 'spoken'), ('“' + self.text + '”', 'spoken')]:
            with self.subTest(text=text, voice=voice):
                payload = self.payload(text, voice)
                prepare_listeners(payload)
                self.assertNotIn('source_listener', payload['required_dialogue'][0])

    def test_action_target_without_on_screen_alias(self):
        payload = {'person_roster': [{'person_ref': ref, 'name': '校董夫人'} for ref in ('A', 'B')]}
        source = '兜兜（搂住顾时宪脖子，冲校董夫人做鬼脸）。'
        plan = '兜兜朝校董夫人做鬼脸并说完话。'
        facts = dict(scene_scope={'C'}, visible={'C'}, speaking_people={'C'}, dialogue_people={'C', 'A'},
                     source_actions=[source])
        self.assertEqual(normalize_roster_names(plan, payload, **facts), plan)
        for text, override in [('镜头带到校董夫人做鬼脸。', {}), (plan, {'source_actions': []}),
                               (plan, {'scene_scope': {'A', 'B', 'C'}, 'visible': {'A', 'B', 'C'}})]:
            with self.subTest(text=text, override=override), self.assertRaises(ValueError):
                normalize_roster_names(text, payload, **{**facts, **override})

    def test_explicit_group_addresses_and_single_target(self):
        for text in ('你们几个，听清楚。', '各位老师，请坐。', '各位请听我说。', '我警告你们这帮人。'):
            with self.subTest(text=text):
                payload = self.payload(text)
                prepare_listeners(payload)
                self.assertEqual(payload['required_dialogue'][0]['source_listener'], {'group': True})
        for text in ('你们部门的主任呢？', '我告诉你们几个秘密。', '他说各位老师请坐。'):
            payload = self.payload(text)
            prepare_listeners(payload)
            self.assertNotIn('source_listener', payload['required_dialogue'][0])
        payload = self.payload('各位，过来。')
        payload['person_roster'] = [{'name': '小明', 'person_ref': 'X'}]
        payload['source_units'][0]['text'] = '林知安（对小明）：各位，过来。'
        prepare_listeners(payload)
        self.assertEqual(payload['required_dialogue'][0]['source_listener'], {'person_ref': 'X'})

    def test_supported_gesture_requires_same_target_role_and_action(self):
        payload = {'person_roster': [{'person_ref': ref, 'name': '老师'} for ref in ('A', 'B')]}
        for source_verb, plan_verb in [('挥手', '挥了挥手'), ('招手', '招了招手'),
                                       ('敬礼', '敬了个礼'), ('点头', '点了点头')]:
            plan = '孩子朝老师' + plan_verb + '。'
            facts = dict(scene_scope={'C'}, visible={'C'}, source_actions=['孩子向老师' + source_verb + '。'])
            self.assertEqual(normalize_roster_names(plan, payload, **facts), plan)
            for unsupported in ('老师' + plan_verb + '。', '孩子对老师做鬼脸。', '孩子拉住老师。'):
                with self.assertRaises(ValueError):
                    normalize_roster_names(unsupported, payload, **facts)

    def test_cross_cut_conflict_declines_lock_but_delivery_can_change(self):
        payload = self.payload('我说完了。')
        payload['required_dialogue'][0]['allowed_delivery'] = ['source', 'off_screen']
        parts = [{'turn_ref': 'T', 'part_start': a, 'part_end': b, 'addressee_ref': ref, 'delivery': delivery}
                 for a, b, ref, delivery in [(0, 2, 'X', 'source'), (2, 5, 'Y', 'off_screen')]]
        rows = [{'segment': {'shots': [{'dialogue': [part]}]}} for part in parts]
        expected = [{'turn_ref': 'T', 'part_start': 0, 'part_end': 5}]
        self.assertIsNone(range_locked_parts(payload, rows, 0, 2, expected))
        self.assertIsNone(range_locked_parts(payload, rows, 0, 1, [{**expected[0], 'part_end': 2}]))
        parts[1]['addressee_ref'] = 'X'
        locked = range_locked_parts(payload, rows, 0, 2, expected)
        self.assertEqual([part['delivery'] for part in locked], ['source', 'off_screen'])
