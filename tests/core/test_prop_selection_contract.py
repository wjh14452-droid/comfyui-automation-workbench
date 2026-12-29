import json
import unittest

from backend.engine import Engine
from backend.text_stage_schema import prop_format
from storyboard_v4_wire import _check


class PropSelectionContractTests(unittest.TestCase):
    def setUp(self):
        self.ids = [f'PROP_{i:03}' for i in range(1, 8)]
        self.candidates = [{'asset_id': aid, 'reason': '承担剧情信息'} for aid in self.ids]
        self.engine = Engine.__new__(Engine)

    def parse(self, result, response_format):
        job = {'kind': 'plan_props', 'request': {'response_format': response_format,
                                                'payload': {'candidates': self.candidates}}}
        return self.engine._parse_result(job, json.dumps(result, ensure_ascii=False))

    def test_quantity_and_reason_share_the_same_response_contract(self):
        fmt = prop_format(candidate_ids=self.ids)
        schema = fmt['json_schema']['schema']
        for count, reason in ((0, ''), (5, ''), (6, '第六件是结局的身份凭证。')):
            expected = {'selected': self.candidates[:count], 'exception_reason': reason}
            _check({'selection': expected}, schema)
            self.assertEqual(self.parse({'selection': expected}, fmt), expected)
        for count, reason in ((6, ''), (5, '多余的说明')):
            output = {'selection': {'selected': self.candidates[:count], 'exception_reason': reason}}
            with self.assertRaises(ValueError):
                _check(output, schema)
            with self.assertRaises(ValueError):
                self.parse(output, fmt)
        with self.assertRaisesRegex(ValueError, '超过五个'):
            self.parse({'selection': {'selected': self.candidates[:6], 'exception_reason': ' \t'}}, fmt)

    def test_historical_flat_receipts_preserve_their_compatibility(self):
        fmt = {'json_schema': {'name': 'prop_selection'}}
        selected = {'selected': self.candidates[:6], 'exception_reason': '确有六件关键道具。'}
        self.assertEqual(self.parse(selected, fmt), selected)
        with self.assertRaisesRegex(ValueError, '超过五个'):
            self.parse({**selected, 'exception_reason': ''}, fmt)

    def test_independent_prop_cap_includes_required_screen(self):
        candidates=[{'asset_id':f'PROP_{i:03}','reason':'承担剧情信息'} for i in range(1,14)]
        ids=[row['asset_id'] for row in candidates]
        fmt=prop_format(candidate_ids=ids)
        payload={'selection':{'selected':candidates[:12],'exception_reason':'六件以上有独立剧情用途。'}}
        schema=fmt['json_schema']['schema']
        with self.assertRaises(ValueError):
            _check(payload,schema)
        job={'kind':'plan_props','request':{'response_format':fmt,'payload':{
            'candidates':candidates,'required_system_screen_ids':[ids[-1]]}}}
        result=self.engine._parse_result(job,json.dumps(payload,ensure_ascii=False))
        self.assertEqual([row['asset_id'] for row in result['selected']],[*ids[:9],ids[-1]])
        self.assertEqual(job['artifacts']['prop_reference_cap']['excluded_asset_ids'],ids[9:12])
        _check({'selection':result},schema)
