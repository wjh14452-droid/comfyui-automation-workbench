import re
import unittest

from backend.shot_audio_binding import manifest
from backend.video_six_fields import STANDARD_MANDARIN, compile_fields, compile_manual_prompt, render_fields
from backend.video_voice_profiles import SICHUAN_MANDARIN, source_staging


class ScopedVideoDialectTest(unittest.TestCase):
    def setUp(self):
        self.lines = [
            self.line('her', 'CHR_001', '别晃了。'),
            self.line('other', 'CHR_003', '苏小满，你醒醒！'),
            self.line('inner', 'CHR_001', '我得冷静。', voice_mode='internal'),
            self.line('visual', 'CHR_001', '纸上的原字', delivery='visual_only', ambiguous_visual=True),
        ]
        self.refs = [{'id': ref, 'speaker_ref': ref, 'sha256': ref, 'relative_path': ref + '.wav'}
                     for ref in ('CHR_003', 'CHR_001')]
        self.wire = {
            'segment': {'shots': [
                {'dialogue': [self.lines[0], self.lines[1]]},
                {'cut_at': 4, 'dialogue': self.lines[2:]},
            ]},
            'dialogue': self.lines,
            'dialogue_language': 'zh',
            'speaker_accents': {'CHR_001': 'sichuan_mandarin'},
            'speaker_directory': [{'speaker_ref': 'CHR_001', 'name': '苏小满'},
                                  {'speaker_ref': 'CHR_003', 'name': '夏禾'}],
            'audio_directory': [dict(tag=f'Audio {n}', audio_id=ref['id'], speaker_ref=ref['speaker_ref'])
                                for n, ref in enumerate(self.refs, 1)],
            'source_actions': {'1': ['接上一集。', '苏小满虚弱摆手。'],
                               '2': ['（紧接上一集）夏禾扶住她。']},
        }

    @staticmethod
    def line(turn, speaker, text, **kwargs):
        return {'turn_ref': turn, 'part_start': 0, 'part_end': len(text), 'speaker_ref': speaker,
                'text': text, 'delivery': 'source', **kwargs}

    def assert_scoped(self, prompt):
        proof = manifest(self.wire, self.refs, prompt)
        self.assertEqual([row['audio_number'] for row in proof['lines']], [2, 1, 2])
        speech = [line for line in prompt.splitlines() if '<d>[Chinese]' in line]
        self.assertEqual([SICHUAN_MANDARIN in line for line in speech], [True, False, True])
        self.assertIn('using the accent and voice timbre referenced from <Audio 1>', speech[1])
        self.assertNotIn(STANDARD_MANDARIN, prompt)
        self.assertIn('as an internal voice', speech[2])
        self.assertNotIn('接上一集', prompt)
        self.assertIn('苏小满虚弱摆手。', prompt)
        self.assertIn('夏禾扶住她。', prompt)
        self.assertIn('All text outside those tags is silent', prompt)
        self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>', prompt),
                         ['别晃了。', '苏小满，你醒醒！', '我得冷静。'])

    def test_only_the_audible_identity_gets_an_accent(self):
        prompt = render_fields(compile_fields(self.wire))
        self.assert_scoped(prompt)
        self.assertIn('<Audio 2> is the voice timbre reference', prompt)
        self.assertIn('<Audio 1> is the accent and voice timbre reference', prompt)
        unconfigured = {**self.wire, 'speaker_accents': {}}
        self.assertNotIn(SICHUAN_MANDARIN, render_fields(compile_fields(unconfigured)))

    def test_older_manual_prompt_adopts_scoped_voice_without_losing_actions(self):
        old = render_fields(compile_fields({**self.wire, 'speaker_accents': {}}))
        manual = old.replace('[Shot 1]', '[Shot 1]\nCamera tilts upward.')
        shot_speech = {}
        fields = compile_fields(self.wire, shot_speech)
        result = compile_manual_prompt(manual, self.wire, fields, shot_speech)
        self.assert_scoped(result)
        self.assertIn('Camera tilts upward.', result)

    def test_standard_mandarin_only_for_chinese_speech_without_an_accent_or_recording(self):
        wire = {**self.wire, 'audio_directory': [],
                'dialogue_voice_directory': [
                    {'turn_ref': line['turn_ref'], 'speaker_ref': line['speaker_ref'],
                     'stage_id': 'adult', 'gender': 'female'} for line in self.lines]}
        prompt = render_fields(compile_fields(wire))
        speech = [row for row in prompt.splitlines() if '<d>' in row]
        self.assertEqual(len(speech), 3)
        self.assertIn(SICHUAN_MANDARIN, speech[0])
        self.assertIn(SICHUAN_MANDARIN, speech[2])
        self.assertEqual(prompt.count(STANDARD_MANDARIN), 1)
        self.assertIn('standard Mandarin Chinese (adult, female)', speech[1])
        english = render_fields(compile_fields({**wire, 'dialogue_language': 'en', 'speaker_accents': {}}))
        self.assertNotIn(STANDARD_MANDARIN, english)

    def test_manual_legacy_nondialect_line_is_rebuilt_with_standard_mandarin(self):
        wire = {**self.wire, 'audio_directory': [], 'speaker_accents': {}}
        shot_speech = {}
        fields = compile_fields(wire, shot_speech)
        legacy_prompt = render_fields(fields).replace(STANDARD_MANDARIN, '')
        legacy_prompt = legacy_prompt.replace('generate a voice for this speaker.',
                                              'generate a voice for this speaker. The lamp sways.', 1)
        result = compile_manual_prompt(legacy_prompt, wire, fields, shot_speech)
        self.assertEqual(result.count('The lamp sways.'), 1)
        self.assertEqual(result.count(STANDARD_MANDARIN), 3)
        self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>', result),
                         ['别晃了。', '苏小满，你醒醒！', '我得冷静。'])

    def test_source_staging_keeps_embedded_text_and_action(self):
        self.assertEqual(source_staging('接上一集：夏禾推门。'), '夏禾推门。')
        self.assertEqual(source_staging('门上纸条写着“接上一集”。'), '门上纸条写着“接上一集”。')


if __name__ == '__main__':
    unittest.main()
