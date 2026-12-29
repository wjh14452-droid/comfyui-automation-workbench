"""Offline R1 regression for durable provider diagnostics and the historical prepare crash."""
import copy
import json
import re
import unittest
from unittest.mock import patch

from backend import native, provider, storyboard_wire_ownership
from backend.storyboard_cut_points import use_current


class Reply:
    status = 200
    headers = {'Content-Type': 'application/json'}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return b'{"choices":[{"finish_reason":"stop","message":{"content":"{}"}}]}'


def frozen_storyboard():
    request = {
        'system': 'Storyboard prepare regression',
        'plan_contract': 'R52_LOCKED_STORYBOARD_PLAN_V1',
        'payload': {
            'task': 'storyboard',
            'source_units': [{'paragraph_id': 'P000001', 'kind': 'action', 'text': '甲进门。'}],
            'locked_scene_cast_ids': ['S1'],
            'formal_scene_relationships': {'episode': {'scenes': [{
                'scene_id': 'S1', 'source_paragraph_ids': ['P000001'], 'location_refs': ['LOC_A'],
                'people': [{'person_ref': 'A', 'presence_type': 'visible',
                            'look_refs': ['LOOK_A'], 'binding_refs': ['BIND_ACTOR']}],
                'prop_refs': [],
            }]}},
            'visual_binding_directory': [
                {'binding_ref': 'BIND_ACTOR', 'person_ref': 'A', 'look_ref': 'LOOK_A'},
                {'binding_ref': 'BIND_NOT_ISSUED', 'person_ref': 'B', 'look_ref': 'LOOK_B'},
            ],
        },
        # The historical bug was reached by the appearance_candidates enum;
        # no model output is required to reproduce it.
        'response_format': {'type': 'json_schema', 'json_schema': {'name': 'v236_prepare',
            'schema': {'type': 'object', 'properties': {'appearance_candidates': {
                'type': 'array', 'items': {'type': 'object', 'properties': {
                    'binding_ref': {'type': 'string', 'enum': ['BIND_ACTOR', 'BIND_NOT_ISSUED']},
                }, 'required': ['binding_ref'], 'additionalProperties': False},
            }}, 'required': ['appearance_candidates'], 'additionalProperties': False}}},
    }
    return use_current(storyboard_wire_ownership.mark(request))


class ProviderTracebackTests(unittest.TestCase):
    def setUp(self):
        self.request = {'system': 'minimal offline test', 'payload': {}}
        self.key = 'TEST-CREDENTIAL-OPAQUE'
        self.cfg = {'model': 'mock', 'endpoint': 'https://test.invalid/v1', 'api_key': self.key}

    def capture(self, loader, request=None):
        with self.assertRaises(provider.ProviderFailure) as caught:
            provider.RealProvider(loader).dispatch(self.request if request is None else request)
        return caught.exception, caught.exception.artifacts['diagnostic']

    def test_profile_loader_error_has_frames_and_hides_even_unlabelled_opaque_credentials(self):
        def failing_loader(_identity):
            try:
                raise RuntimeError('opaque unlabelled credential: TEST-CREDENTIAL-OPAQUE')
            except RuntimeError as cause:
                raise ValueError('token=THIRD-PARTY-TOKEN; Bearer EXTRA-TOKEN') from cause

        with patch.object(provider.urllib.request, 'build_opener') as opener:
            failure, diagnostic = self.capture(failing_loader)
        opener.assert_not_called()
        self.assertEqual(str(failure), '本地请求组装异常（ValueError），未发送API；已保留诊断。')
        self.assertEqual(diagnostic['category'], 'unexpected_error')
        self.assertEqual(diagnostic['prepare_stage'], 'encode')
        self.assertFalse(diagnostic['dispatch_started'])
        self.assertFalse(diagnostic['request_sent'])
        self.assertRegex(diagnostic['traceback'], r'File "[^"]+", line \d+, in failing_loader')
        self.assertIn('RuntimeError', diagnostic['traceback'])
        self.assertIn('ValueError', diagnostic['traceback'])
        self.assertNotIn(self.key, json.dumps(failure.artifacts))
        self.assertNotIn('THIRD-PARTY-TOKEN', json.dumps(failure.artifacts))
        self.assertNotIn('EXTRA-TOKEN', json.dumps(failure.artifacts))

    def test_records_each_last_completed_prepare_step(self):
        _, diagnostic = self.capture(lambda _: self.cfg, {'payload': None})
        self.assertIsNone(diagnostic['prepare_stage'])
        _, diagnostic = self.capture(lambda _: {})
        self.assertEqual(diagnostic['prepare_stage'], 'load_config')
        _, diagnostic = self.capture(lambda _: self.cfg, {'payload': {}})
        self.assertEqual(diagnostic['prepare_stage'], 'identity_check')
        with patch.object(provider.urllib.request, 'Request', side_effect=ValueError(self.key + ' Bearer OPAQUE-EXTRA')):
            failure, diagnostic = self.capture(lambda _: self.cfg)
        self.assertEqual(diagnostic['prepare_stage'], 'build_body')
        self.assertNotIn(self.key, json.dumps(failure.artifacts))
        self.assertNotIn('OPAQUE-EXTRA', json.dumps(failure.artifacts))
        with patch.object(provider.urllib.request, 'build_opener', side_effect=ValueError('offline builder fault')):
            _, diagnostic = self.capture(lambda _: self.cfg)
        self.assertEqual(diagnostic['prepare_stage'], 'build_request')

    def test_traceback_is_bounded_from_tail(self):
        namespace = {}
        path = 'synthetic_' + 'x' * 8200 + '.py'
        exec(compile('def loader(_):\n    raise ValueError()\n', path, 'exec'), namespace)
        _, diagnostic = self.capture(namespace['loader'])
        self.assertEqual(len(diagnostic['traceback']), 8192)
        self.assertTrue(diagnostic['traceback'].endswith('ValueError\n'))

    def test_locked_seen_appearance_enum_real_prepare_single_offline_dispatch(self):
        request = frozen_storyboard()
        before = copy.deepcopy(request)
        events = []
        with patch.object(provider.urllib.request, 'build_opener') as factory:
            factory.return_value.open.return_value = Reply()
            result = provider.RealProvider(lambda _: self.cfg).dispatch(request, lambda k, p: events.append(k))
        factory.return_value.open.assert_called_once()
        self.assertEqual(events.count('dispatch_started'), 1)
        body = json.loads(factory.return_value.open.call_args.args[0].data)
        payload = json.loads(body['messages'][1]['content'])
        bind = body['response_format']['json_schema']['schema']['properties']['appearance_candidates']['items']['properties']['binding_ref']
        self.assertEqual(bind['enum'], [payload['visual_binding_directory'][0]['binding_ref']])
        self.assertEqual(len(payload['visual_binding_directory']), 1)
        self.assertEqual(result['raw'], '{}')
        self.assertEqual(request, before)


if __name__ == '__main__':
    unittest.main()
