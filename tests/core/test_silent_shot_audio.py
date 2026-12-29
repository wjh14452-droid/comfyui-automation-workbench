import unittest

from backend.video_six_fields import (
    RETIRED_SILENCE_EXAMPLES, SILENT_SHOT, compile_fields, compile_manual_prompt, render_fields,
)


class SilentShotAudioTest(unittest.TestCase):
    def test_no_default_vocalization_on_silent_shot(self):
        line = {'turn_ref':'T', 'part_start':0, 'part_end':2, 'speaker_ref':'P', 'text':'走吧'}
        wire = {'dialogue_language':'zh', 'dialogue':[line], 'segment':{'shots':[
            {'start':0, 'end':4, 'director_plan':'The leaves rustle.', 'dialogue':[]},
            {'start':4, 'end':10, 'director_plan':'The speaker moves forward.', 'dialogue':[line]},
        ]}}
        prompt = render_fields(compile_fields(wire))
        self.assertEqual(prompt.count(SILENT_SHOT), 1)
        self.assertNotIn('breathing or crying', prompt)
        self.assertIn('The leaves rustle.', prompt)
        self.assertIn('<d>[Chinese] 走吧</d>', prompt)

    def test_manual_copy_replaces_only_generated_examples(self):
        wire = {'dialogue':[], 'segment':{'shots':[
            {'start':0, 'end':10, 'director_plan':'A sharp intake of breath is required here.', 'dialogue':[]},
        ]}}
        speech = {}
        fields = compile_fields(wire, speech)
        old = '[Shot 1]\n' + '\n'.join(RETIRED_SILENCE_EXAMPLES) + '\nA sharp intake of breath is required here.'
        rebuilt = compile_manual_prompt(old, wire, fields, speech)
        self.assertEqual(rebuilt.count(SILENT_SHOT), 1)
        self.assertNotIn('breathing or crying', rebuilt)
        self.assertIn('A sharp intake of breath is required here.', rebuilt)


if __name__=='__main__':
    unittest.main()
