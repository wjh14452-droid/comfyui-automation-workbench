import copy
import unittest

from backend.storyboard_repair import dialogue_timing_issues, rebalance_dialogue_cuts


class OrderedDialogueCapacityTest(unittest.TestCase):
    def check(self, seconds, rows):
        turns = [{'turn_ref': f'T{i}', 'text': text}
                 for i, (text, _) in enumerate(rows)]
        shot = {'start': 10-seconds, 'end': 10,
                'dialogue': [{'turn_ref': turn['turn_ref'], 'part_start': 0, 'part_end': len(turn['text']),
                              'delivery': delivery} for turn, (_, delivery) in zip(turns, rows)]}
        return dialogue_timing_issues({'segments': [{'segment': {'shots': [shot]}}]},
                                      turns, ordered_speech=True)

    def test_crowded_line_is_reported_without_dialogue_timestamps(self):
        issues = self.check(3, [('好一个翻着倍地赚！痛快！成交！这单生意，我周某人认你这个朋友！', 'source')])
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]['code'], 'COMPRESSED_DIALOGUE')
        self.assertEqual(issues[0]['shot_start'], 7)

    def test_spoken_parts_share_available_time(self):
        issues = self.check(4, [('The first sentence is a complete line.', 'source'),
                                ('The second sentence also has to fit.', 'source')])
        self.assertEqual([issue['code'] for issue in issues], ['COMPRESSED_DIALOGUE'])

    def test_visual_text_does_not_consume_speech_time(self):
        self.assertEqual(self.check(3, [('好！', 'source'), ('这段只显示在场景中的纸上。' * 10, 'visual_only')]), [])

    def test_complete_line_with_sufficient_room(self):
        self.assertEqual(self.check(5, [('今日出盐六池，每池二十二斤，入仓记数——共多少？', 'source')]), [])

    def test_rebalances_only_crowded_segment_without_changing_shot_content(self):
        text = '好一个翻着倍地赚！痛快！成交！这单生意，我周某人认你这个朋友！'
        turns = [{'turn_ref': 'T1', 'text': text}]
        part = {'turn_ref': 'T1', 'part_start': 0, 'part_end': len(text), 'delivery': 'source',
                'speaker_choice': 'CHR_001'}
        first = {'start': 0, 'end': 7, 'dialogue': [], 'director_plan': 'Listener reacts'}
        second = {'start': 7, 'end': 10, 'dialogue': [part], 'director_plan': 'Speaker replies'}
        candidate = {'segments': [{'segment': {'shots': [first, second]}},
                                  {'segment': {'shots': [{'start': 0, 'end': 10, 'dialogue': []}]}}]}
        before = copy.deepcopy(candidate)

        changes = rebalance_dialogue_cuts(candidate, turns)

        self.assertEqual([row['segment_index'] for row in changes], [0])
        self.assertLess(first['end'], 7)
        self.assertEqual(first['end'], second['start'])
        self.assertEqual(candidate['segments'][1], before['segments'][1])
        for old, new in zip(before['segments'][0]['segment']['shots'], [first, second]):
            self.assertEqual({k: v for k, v in old.items() if k not in ('start', 'end')},
                             {k: v for k, v in new.items() if k not in ('start', 'end')})
        self.assertEqual(dialogue_timing_issues(candidate, turns, ordered_speech=True), [])
        self.assertEqual(rebalance_dialogue_cuts(candidate, turns), [])

    def test_excess_speech_stays_in_scope_for_model_repair(self):
        clause = 'This complete sentence needs to stay with the original speaker. ' * 2
        text = clause * 2
        turns = [{'turn_ref': 'T1', 'text': text}]
        candidate = {'segments': [{'segment': {'shots': [
            {'start': 0, 'end': 5, 'dialogue': [
                {'turn_ref': 'T1', 'part_start': 0, 'part_end': len(clause), 'delivery': 'source'},
            ]},
            {'start': 5, 'end': 10, 'dialogue': [
                {'turn_ref': 'T1', 'part_start': len(clause), 'part_end': len(text), 'delivery': 'source'},
            ]},
        ]}}]}
        before = copy.deepcopy(candidate)

        self.assertEqual(rebalance_dialogue_cuts(candidate, turns), [])
        self.assertEqual(candidate, before)
        self.assertEqual([row['code'] for row in dialogue_timing_issues(candidate, turns, ordered_speech=True)],
                         ['COMPRESSED_DIALOGUE', 'COMPRESSED_DIALOGUE'])


if __name__ == '__main__':
    unittest.main()
