import unittest

from backend import storyboard_repair as repair


def segment(*ranges):
    return {'segment': {'shots': [{'dialogue': [
        {'turn_ref': ref, 'part_start': start, 'part_end': end}
        for ref, start, end in ranges
    ]}]}}


class DisjointDialogueWindows(unittest.TestCase):
    def test_independent_windows_restore_original_ranges_around_retained_speech(self):
        turns = [{'turn_ref': ref, 'char_length': 10} for ref in 'ABCDEF']
        plan = {'segments': [
            segment(('A', 0, 5), ('B', 0, 10)),
            segment(('C', 0, 10)),
            segment(('E', 0, 10)),
            segment(('F', 0, 10)),
        ]}
        expected = repair._expected_dialogue_windows(plan, turns, [(0, 1), (2, 3)])
        self.assertEqual(expected, [
            [{'turn_ref': ref, 'part_start': 0, 'part_end': 10} for ref in 'AB'],
            [{'turn_ref': ref, 'part_start': 0, 'part_end': 10} for ref in 'DE'],
        ])
        self.assertIsNone(repair.expected_range_dialogue_parts(plan, turns, 0, 1))

    def test_cannot_assign_missing_words_across_ambiguous_or_out_of_order_retained_runs(self):
        turns = [{'turn_ref': ref, 'char_length': 10} for ref in 'ABCD']
        for middle in (segment(), segment(('C', 0, 10), ('B', 0, 10))):
            with self.subTest(middle=middle):
                plan = {'segments': [segment(('A', 0, 10)), middle, segment(('D', 0, 10))]}
                self.assertIsNone(repair._expected_dialogue_windows(plan, turns, [(0, 1), (2, 3)]))
