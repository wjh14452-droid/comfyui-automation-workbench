import unittest

from tools.check_silent_shots import silent_windows


class SilentClipSpotCheckTests(unittest.TestCase):
    def test_checks_entire_silent_segment_including_screen_text(self):
        wire = {'dialogue': [{'delivery': 'visual_only', 'text': '禁止入内'}],
                'segment': {'shots': [{'dialogue': [{}]}, {'dialogue': []}]}}
        self.assertEqual(silent_windows(wire, 10), [(0, 10)])

    def test_phone_and_inner_voice_are_expected_even_off_camera(self):
        wire = {'dialogue': [
            {'voice_mode': 'voice_over', 'start': 1.5, 'end': 3.8},
            {'voice_mode': 'inner_voice', 'delivery': 'off_screen', 'start': 3.9, 'end': 6.5}],
            'segment': {'shots': [{'dialogue': [{}, {}]}, {'dialogue': []}]}}
        self.assertEqual(silent_windows(wire, 10), [(0, 1.0), (7.0, 10)])

    def test_untimed_legacy_line_reserves_the_whole_shot(self):
        wire = {'dialogue': [{'text': '等一下'}], 'segment': {'shots': [
            {'start': 0, 'end': 5.5, 'dialogue': [{}]}, {'start': 5.5, 'end': 10, 'dialogue': []}]}}
        self.assertEqual(silent_windows(wire, 10), [(6.0, 10)])

    def test_incomplete_snapshot_is_not_interpreted_as_silence(self):
        wire = {'dialogue': [], 'segment': {'shots': [{'dialogue': [{}]}]}}
        with self.assertRaises(ValueError):
            silent_windows(wire, 10)
