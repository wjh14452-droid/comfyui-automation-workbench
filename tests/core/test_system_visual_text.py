import unittest

from backend import shot_text_literals
from backend.storyboard_expansion import outgoing
from backend.video_prompt_language import validate_prompt


class SystemVisualTextTests(unittest.TestCase):
    def test_glowing_lettering_can_inherit_the_immediately_preceding_visual(self):
        for text in (
            '△小林眼前浮出一行光字，显示“通行等级 2”。小林抬头。',
            '△眼前浮出一行光字：“通行等级 2”。',
            '△眼前浮出一行光字，亮出“通行等级 2”。',
        ):
            with self.subTest(text=text):
                self.assertEqual([('通行等级 2', 'in-world display')], self.literals(text))

    def test_visual_evidence_does_not_transfer_to_speech_or_another_object(self):
        self.assertEqual([], self.literals('△小林眼前浮出一行光字，小林说：“通行等级 2”。'))
        self.assertEqual([], self.literals('△小林眼前浮出一行光字。显示“通行等级 2”。'))
        self.assertEqual([('通行等级 2', 'door sign')], self.literals(
            '△小林眼前浮出一行光字，门牌写着“通行等级 2”。'))
        self.assertEqual([('通行等级 2', 'phone')], self.literals(
            '△手机屏幕显示发光的字样“通行等级 2”。'))

    def test_panel_action_line_keeps_the_exact_source_without_issuing_control_markup(self):
        for source, exact in (('系统面板：通行等级 2', '通行等级 2'),
                              ('系统面板：通行等级 2。', '通行等级 2。'),
                              ('△全息系统面板：“通行等级 2”\n', '通行等级 2')):
            with self.subTest(source=source):
                self.assertEqual([(exact, 'in-world display')], self.literals(source))
        for source in ('系统面板（VO）：通行等级 2', '系统面板：<d>通行等级 2</d>',
                       '系统面板：{{TEXT_7}} 通行等级 2', '系统面板：BIND_OTHER 通行等级 2'):
            with self.subTest(source=source):
                self.assertEqual([], self.literals(source))

    def test_panel_action_is_bound_to_its_shot_and_kept_out_of_the_translator_input(self):
        shot = {'source_paragraph_ids': ['P','VOICE'], 'director_plan': '系统面板展示通行等级 2。'}
        plan = {'shots': [shot, {'source_paragraph_ids': ['VOICE'], 'director_plan': '系统做了播报。'}]}
        payload = {'source_units': [
            {'paragraph_id': 'P', 'kind': 'action', 'text': '系统面板：通行等级 2'},
            {'paragraph_id': 'VOICE', 'kind': 'dialogue', 'text': '系统VO：保留这句真实台词。'},
        ]}
        directory, choices = shot_text_literals.directory({}, 'EP001', plan, payload, with_choices=True)
        self.assertEqual([], list(choices))
        self.assertEqual(['1'], list(directory))
        self.assertEqual('P', directory['1'][0]['source_paragraph_id'])
        entry = {'segment_id': 'SEG0001', 'plan': plan, 'shot_identity_scope': [{},{}],
                 'shot_text_directory': directory}
        request = {'shot_authority_contract': shot_text_literals.CONTRACT,
                   'payload': {'task':'video_prompts', 'segments':[entry]}}
        sent = outgoing(request)['payload']['segments'][0]
        self.assertIn('{{TEXT_1}}', sent['plan']['shots'][0]['director_plan'])
        self.assertNotIn('通行等级 2', str(sent))

        action, lettering = shot_text_literals.render('The floating display stays visible.', directory['1'])
        spoken = {'speaker_ref':'SPK_SYSTEM', 'text':'保留这句真实台词。'}
        wire = {'segment': {'shots':[{}, {'dialogue':[spoken]}],
                            'video_prompt_fields': {'shot_text_directory':directory}},
                'dialogue_language':'zh', 'dialogue':[spoken]}
        prompt = f'[Shot 1]\n{action}\n{lettering}\n[Shot 2]\nThe system voice (S1) says: <d>[Chinese] 保留这句真实台词。</d>.'
        validate_prompt(prompt, wire)
        self.assertIn('“通行等级 2”', lettering)

    @staticmethod
    def literals(text):
        return [(row['text'], row['carrier']) for row in shot_text_literals._literals(text, 'P', 'EP001')]


if __name__ == '__main__':
    unittest.main()
