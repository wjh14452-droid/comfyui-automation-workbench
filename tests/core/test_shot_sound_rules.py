import unittest

from backend.shot_sound_rules import AMBIENCE_SCHEMA, DIRECTOR, EXECUTION, NONVERBAL, EXPANSION
from backend import storyboard_expansion, video_english_staging
from backend.video_six_fields import SILENT_SHOT, compile_fields, render_fields


class ShotSoundRulesTests(unittest.TestCase):
    def test_one_off_sound_stays_with_the_assigned_shot(self):
        wire = {
            'dialogue': [],
            'segment': {'shots': [
                {'start':0, 'end':5, 'director_plan':'A figure approaches.', 'dialogue':[]},
                {'start':5, 'end':10, 'director_plan':'The bowl shatters with one sharp crack.', 'dialogue':[]},
            ], 'video_prompt_fields': {'overall_soundscape':'Low coastal wind.'}},
        }
        fields = compile_fields(wire)
        detail = fields['detailed_description']
        first, second = detail.split('[Shot 2]',1)
        self.assertNotIn('sharp crack', first)
        self.assertEqual(second.count('sharp crack'), 1)
        self.assertIn(SILENT_SHOT, first)
        self.assertIn(SILENT_SHOT, second)
        self.assertIn(NONVERBAL, fields['overall_soundscape'])
        self.assertNotIn(EXECUTION, fields['overall_soundscape'])
        self.assertNotIn('assigned voices', fields['overall_soundscape'])
        self.assertNotIn('sharp crack', fields['overall_soundscape'])
        self.assertNotIn('such as breathing or crying', render_fields(fields))

    def test_visual_evidence_is_not_a_second_sound_instruction(self):
        fields = compile_fields({'dialogue':[], 'english_visual_staging':['A cup falls.'],
                                 'segment':{'shots':[{'director_plan':'The cup lands.'}]}})
        self.assertIn('visual evidence only', fields['detailed_description'])
        self.assertIn('or use them as separate sound cues', fields['detailed_description'])

    def test_reviewed_staging_changes_prompts_without_modifying_source(self):
        action = '▲她跑上前，倒吸一口凉气。'
        original = {'1': [action]}
        reviewed = {action: 'She runs up, visibly startled.'}
        wire = {'source_actions': original,
                'segment': {'video_prompt_fields': {'visual_source_staging': reviewed}}}
        translations = {action: 'She runs up and gasps.'}
        video_english_staging.apply(wire, translations)
        self.assertEqual(wire['english_visual_staging'], list(reviewed.values()))
        self.assertEqual(wire['source_actions'], {'1':[action]})
        self.assertIn('gasps', translations[action])

    def test_stage_instructions_agree_on_ownership(self):
        self.assertIn('only in the shot', DIRECTOR)
        self.assertIn('does not repeat its sound', EXPANSION)
        self.assertEqual(storyboard_expansion.AMBIENCE_SCHEMA, AMBIENCE_SCHEMA)


if __name__ == '__main__':
    unittest.main()
