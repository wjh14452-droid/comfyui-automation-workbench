import json
import unittest

from backend import storyboard_expansion as expansion
from backend.response_json import decode_response


class ExpansionReceiptDecoding(unittest.TestCase):
    def setUp(self):
        self.context = {'segment_id': 'S', 'plan': {'shots': []}, 'dialogue': []}
        self.issued = {'segment_id': 'S'}
        self.record = {'episode_id': 'E', 'segments': [{'segment_id': 'S',
                       'shots': {}, 'summary': 'A room.', 'overall_soundscape': 'N/A'}]}
        self.raw = json.dumps(self.record)
        self.job = {'episode_id': 'E', 'request': {'response_contract': expansion.TRANSLATED_RESPONSE_CONTRACT,
                    'payload': {'segments': [self.issued]}},
                    'expansion_input_sha256': {'S': expansion.context_fingerprint(self.context)}}

    def recover(self, raw):
        return expansion._receipt_rows({**self.job, 'raw': raw}, {'S': self.context},
                                      requested_rows={'S': self.issued})

    def test_identical_complete_objects_and_fenced_objects_are_reusable(self):
        fence = chr(96) * 3
        for raw in (self.raw, fence + 'json\n' + self.raw + '\n' + fence,
                    self.raw + '\n' + self.raw, 'Here is the result:\n' + self.raw):
            with self.subTest(raw=raw[:20]):
                self.assertEqual(decode_response(raw)[0], self.record)
                self.assertEqual(self.recover(raw), {'S': self.record['segments'][0]})

    def test_conflicting_keys_roots_and_incomplete_objects_are_not_reused(self):
        conflicting = self.raw.replace('"episode_id":', '"episode_id": "other", "episode_id":', 1)
        for raw in (conflicting, self.raw + '\n' + self.raw.replace('A room.', 'Another room.'),
                    self.raw[:-2]):
            with self.subTest(raw=raw[:32]):
                with self.assertRaises(ValueError):
                    decode_response(raw)
                self.assertEqual(self.recover(raw), {})
