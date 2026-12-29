import re
import unittest

from backend.video_prompt_language import manual_labels
from backend.video_six_fields import compile_fields, render_fields


class OffCameraSpeakerDirections(unittest.TestCase):
    def setUp(self):
        question = {'turn_ref': 'T1', 'speaker_ref': 'A', 'text': 'Are you there?',
                    'delivery': 'source', 'addressee_ref': 'B'}
        answer = {'turn_ref': 'T2', 'speaker_ref': 'B', 'text': 'Yes.',
                  'delivery': 'source', 'voice_mode': 'off_screen', 'addressee_ref': 'C'}
        self.wire = {
            'segment': {'shots': [
                {'dialogue': [question], 'director_plan': 'Listen for OFFSCREEN(D).'},
                {'cut_at': 4, 'dialogue': [answer]},
            ]},
            'dialogue_language': 'en',
            'dialogue': [question, answer],
            'person_directory': [
                {'person_ref': ref, 'name': name} for ref, name in
                [('A', 'Mila'), ('B', 'Siren'), ('C', 'Selena'), ('D', 'Erik')]
            ],
            'speaker_directory': [{'speaker_ref': 'A', 'name': 'Mila'},
                                  {'speaker_ref': 'B', 'name': 'Siren'}],
        }
        self.fields = compile_fields(self.wire)

    def test_offcamera_listener_can_reply_without_speaking_for_anyone_else(self):
        prompt = render_fields(self.fields)
        source = re.search(r'(<Subject \d+>) is the source character Siren, an off-camera speaker', prompt)
        self.assertIsNotNone(source)
        for line in self.fields['subject_definitions'].splitlines():
            if 'source character Selena,' in line:
                self.assertIn('only as the addressee', line)
            if 'source character Erik,' in line:
                self.assertIn('authorizes no speech', line)
        self.assertIn('source character Selena,', prompt)
        self.assertIn('source character Erik,', prompt)
        speech = [line for line in prompt.splitlines() if '<d>[English]' in line]
        self.assertEqual(len(speech), 2)
        self.assertIn('to ' + source[1], speech[0])
        self.assertTrue(speech[1].startswith(source[1] + ' '))
        self.assertEqual(re.findall(r'<d>\[English\] (.*?)</d>', prompt), ['Are you there?', 'Yes.'])

    def test_saved_generated_subject_migrates_without_changing_manual_direction(self):
        line = next(row for row in self.fields['subject_definitions'].splitlines()
                    if 'source character Siren,' in row)
        manual = line.split(', ')[0] + ', identified only as the addressee; this does not require the character to appear on screen.'
        result = manual_labels(manual + '\nHold on the well.', self.fields, self.wire)
        self.assertEqual(result.splitlines(), [line, 'Hold on the well.'])
