"""Offline speech floors agree before cuts, during repair and at validation."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import storyboard_repair as repair


class SpeechEstimateTests(unittest.TestCase):
    def test_existing_validator_golden_floors(self):
        cases = [
            ('汉' * 30, 5.0),
            ('汉' * 29, 29 / 6),
            ('汉' * 10 + '，' + '汉' * 10 + '，' + '汉' * 10 + '。', 5.24),
            ("Don't stop, we can't leave him here!", 7 / 3.4 + .12),
            ('请等一下，please wait here。', 4 / 6 + 3 / 3.4 + .12),
            ('', 0.0),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertAlmostEqual(repair.speech_seconds(text), expected)
                turn = {'turn_ref': 'T1', 'text': text}
                lines = [{'turn_ref': 'T1', 'part_start': 0, 'part_end': len(text)}]
                self.assertAlmostEqual(repair._ordered_speech_estimate(lines, {'T1': turn})[2], expected)

    def test_shot_sum_preserves_existing_pause_rules_and_visual_exclusion(self):
        turns = {'T1': {'text': '请等一下。'}, 'T2': {'text': 'Please wait.'}, 'V': {'text': '字幕' * 50}}
        lines = [{'turn_ref': ref, 'part_start': 0, 'part_end': len(t['text'])}
                 for ref, t in turns.items()]
        lines[-1]['delivery'] = 'visual_only'
        # Existing validator counts the first sentence's punctuation and the
        # handover pause, while trimming the final sentence punctuation.
        self.assertAlmostEqual(repair._ordered_speech_estimate(lines, turns)[2], 4 / 6 + 2 / 3.4 + .24)

    def test_every_turn_has_a_conservative_floor_without_changing_source_or_schema(self):
        request = {'system': 'fixture', 'payload': {'required_dialogue': [
            {'turn_ref': 'T1', 'text': '好。', 'speaker_ref': 'A', 'voice_mode': 'internal'},
            {'turn_ref': 'T2', 'text': 'Please wait, I need to explain.', 'speaker_ref': 'B'},
            {'turn_ref': 'T3', 'text': '也许只是字幕', 'ambiguous_visual': True},
            {'turn_ref': 'T4', 'text': '一段仅显示的文字', 'allowed_delivery': ['visual_only']},
        ]}, 'response_format': {'unchanged': True}}
        before = copy.deepcopy(request)
        repair.attach_initial_pacing(request)
        for original, turn in zip(before['payload']['required_dialogue'], request['payload']['required_dialogue']):
            floor = turn['audible_seconds_floor']
            expected = 0 if turn.get('allowed_delivery') == ['visual_only'] else repair.speech_seconds(turn['text'])
            self.assertGreaterEqual(floor, expected)
            self.assertLess(floor - expected, .010001)
            self.assertEqual({k: v for k, v in turn.items() if k != 'audible_seconds_floor'}, original)
        self.assertEqual(request['response_format'], before['response_format'])
        self.assertNotIn('speech_budget', request['payload'])
        once = copy.deepcopy(request)
        repair.attach_initial_pacing(request)
        self.assertEqual(request, once)

    def test_split_english_menu_preserves_words_and_leaves_cuts_to_model(self):
        from backend.dialogue_boundaries import prepare
        from backend.storyboard_speech_choices import menu, windows
        from backend.storyboard_wire_ownership import boundaries
        text = "Don't leave him behind, we can still make it home together, if we help each other."
        request = {'payload': {'required_dialogue': [{'turn_ref': 'T1', 'text': text}]}}
        prepare(request['payload'])
        table, choices, points = menu(request)
        self.assertTrue(choices['T1'])
        safe = boundaries(request['payload']['required_dialogue'][0])
        for row in choices['T1']:
            _, a, b = table[row['speech_ref']]
            self.assertIn(a, safe)
            self.assertIn(b, safe)
            self.assertEqual(row['exact_words'], text[a:b])
            self.assertGreaterEqual(row['spoken_seconds_floor'], repair.speech_seconds(text[a:b]))
        pacing = windows(request, table, points)
        self.assertTrue(pacing)
        self.assertNotIn('suggested_shot_budget', json.dumps(pacing))
        self.assertNotIn('cut_at', json.dumps(pacing))

    def test_pacing_windows_include_same_sentence_and_handover_pauses_as_validator(self):
        from backend.dialogue_boundaries import prepare
        from backend.storyboard_speech_choices import menu, windows
        turns = [{'turn_ref': 'T1', 'text': '甲' * 12 + '。'},
                 {'turn_ref': 'T2', 'text': '乙' * 12 + '。'}]
        request = {'payload': {'required_dialogue': turns}}
        prepare(request['payload'])
        table, _, points = menu(request)
        pacing = windows(request, table, points)
        self.assertEqual(len(pacing), 1)
        self.assertEqual(pacing[0]['rough_spoken_seconds'], 4.3)
        self.assertEqual(pacing[0]['natural_seconds'], 4.7)
        self.assertEqual(pacing[0]['available_for_nonoverlapping_action_seconds'], 5.3)

    def test_natural_sound_bridge_keeps_all_source_and_locked_voice_metadata(self):
        from backend.dialogue_boundaries import prepare
        from backend.storyboard_locked_pacing import chunks, _decode_group, native_lines
        text = '好一个翻着倍地赚！痛快！成交！这单生意，我周某人认你这个朋友！'
        turn = {'turn_ref': 'T1', 'text': text, 'char_length': len(text), 'speaker_ref': 'A',
                'source_paragraph_id': 'P1', 'voice_mode': 'internal'}
        payload = {'required_dialogue': [turn]}
        prepare(payload)
        metadata = {'delivery': 'source', 'voice_stage': 'adult', 'voice_gender': 'male',
                    'voice_evidence_ref': 'P1', 'speaker_choice': None, 'addressee_ref': 'B'}
        group = {'locked_dialogue_parts': [{'turn_ref': 'T1', 'part_start': 0, 'part_end': len(text), **metadata}]}
        source = chunks(group, {'T1': turn})
        self.assertGreater(len(source), 1)
        # Model chooses a reaction cut after a natural clause. No speech
        # onset/end is introduced; source ranges continue over the cut.
        proposed = [{'segment': {'shots': [
            {'start': 0, 'end': 4, 'speech_take': 1, 'director_plan': '原说话人说出前半句。'},
            {'start': 4, 'end': 10, 'speech_take': len(source)-1, 'director_plan': '听者闭口反应，原声音继续。'},
        ]}}]
        decoded = _decode_group(proposed, group, {'T1': turn}, legacy=False)
        lines = [line for shot in decoded[0]['segment']['shots'] for line in shot['dialogue']]
        self.assertEqual(''.join(text[line['part_start']:line['part_end']] for line in lines), text)
        self.assertEqual(repair.dialogue_issues({'segments': decoded}, [turn]), [])
        self.assertEqual(repair.dialogue_timing_issues({'segments': decoded}, [turn], ordered_speech=True), [])
        for line in lines:
            self.assertEqual({k: line.get(k) for k in metadata}, metadata)
            self.assertFalse({'start', 'end'} & line.keys())
        self.assertEqual(native_lines(lines)[0]['part_end'], len(text))


class NativeRequestSpeechTests(unittest.TestCase):
    def test_native_request_and_current_wire_keep_response_shape(self):
        from backend.server import build_engine
        from backend.worker import Worker
        from backend import native
        from backend.storyboard_cut_points import outgoing
        text = ('第1集\n1-1 客厅 日 内\n▲小安打开门。\n'
                '小安：请先听我把话说完，这件事远没有你想的那么简单，我们还需要一起查清真相。\n'
                '小安：好。\n')
        with tempfile.TemporaryDirectory(dir=Path('tests/work')) as temporary, patch(
                'urllib.request.build_opener', side_effect=AssertionError('network forbidden')):
            engine, _ = build_engine(Path(temporary), 'fixture')
            project = engine.create({'name': 'v236 speech offline', 'source_text': text})
            for kind in ('arrange', 'plan'):
                project = engine.detail(project['id'])
                job = engine.start_job(project['id'], {'kind': kind, 'expected_version': project['version'], 'request_id': kind})['job']
                with Worker(engine) as worker:
                    worker.run_once()
                self.assertEqual(engine.get_job(job['id'])['job']['status'], 'SUCCEEDED')
            project = engine.detail(project['id'])
            with patch('backend.storyboard_repair.attach_initial_pacing'):
                unbudgeted = native.storyboard_request(project, 'EP001')
            budgeted = native.storyboard_request(project, 'EP001')
            self.assertEqual(unbudgeted['response_format'], budgeted['response_format'])
            self.assertTrue(budgeted['payload']['required_dialogue'])
            for turn in budgeted['payload']['required_dialogue']:
                self.assertIn('audible_seconds_floor', turn)
            request = engine.request_for(project, 'storyboard', episode_id='EP001')
            wire = outgoing(request)
            segment_schema = wire['response_format']['json_schema']['schema']['properties']['segments']['items']['properties']['segment']
            self.assertNotIn('audible_seconds_floor', json.dumps(wire['response_format']))
            self.assertEqual(segment_schema['properties']['following_shots']['minItems'], 1)
            self.assertEqual(segment_schema['properties']['following_shots']['maxItems'], 3)
            self.assertNotIn('start', segment_schema['properties']['first_shot']['properties'])
            self.assertNotIn('suggested_shot_budget', json.dumps(wire['payload']))
            self.assertIn('audible_seconds_floor', wire['system'])


if __name__ == '__main__':
    unittest.main()
