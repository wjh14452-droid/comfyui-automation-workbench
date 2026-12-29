import unittest
from backend.directing_rules import SPEECH_PACE
from backend.video_constraints import SPEECH_OWNERSHIP
from backend.prompt_compaction import compact_prompt, compact_generated_retention


class CompactPromptTests(unittest.TestCase):
    def test_protect_original_speech_and_actions(self):
        spoken = '<d>[English] ' + SPEECH_PACE + '</d>'
        original = SPEECH_PACE + '\n' + SPEECH_OWNERSHIP + '\n<Subject 1> hands a coat to <Subject 2>.\n' + spoken
        result = compact_prompt(original)
        self.assertIn(spoken, result)
        self.assertIn('<Subject 1> hands a coat to <Subject 2>.', result)
        silent_policy=result.replace(spoken,'')
        self.assertIn('Only the currently assigned visible speaker moves their lips for ordinary on-screen dialogue.',silent_policy)
        self.assertIn('During off-screen speech, narration or internal voice, every visible person keeps their mouth closed with no speaking movement.',silent_policy)
        self.assertIn('Only a specific source-required nonverbal mouth action may open the mouth; never turn it into speech or lip-sync.',silent_policy)
        self.assertIn('Use the speaker’s own audio reference or their documented voice; never borrow another person’s voice.',silent_policy)
        self.assertIn('A cut never transfers or restarts speech.',silent_policy)
        self.assertLess(len(result), len(original))
        self.assertEqual(compact_prompt(result), result)

    def test_authored_retention_not_discarded(self):
        fields = {'retention_analysis': 'The letter remains in her right hand.', 'summary': 'A greeting.'}
        compact_generated_retention(fields)
        self.assertEqual(fields['retention_analysis'], 'The letter remains in her right hand.')
        self.assertEqual(fields['summary'], 'A greeting.')

    def test_redundant_silent_line(self):
        row = 'At 00:00.000–00:01.000, <Subject 1> (S1) says: <d>Hi</d>. The visible character keeps lips closed by default; allow only a specific source-required nonverbal mouth action, never lip-sync this voice. Voice: generated.'
        extra = 'During this line, <Subject 1> react with lips closed by default; allow only a specific source-required nonverbal mouth action, never lip-sync the speaker.'
        self.assertEqual(compact_prompt(row + '\n' + extra), row)


if __name__ == '__main__': unittest.main()
