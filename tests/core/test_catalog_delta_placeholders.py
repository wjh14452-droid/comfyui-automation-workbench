import unittest

from backend.catalog_contract import decode_catalog, without_catalog_placeholders
from backend.catalog_task_contract import CatalogValidationError, attach, check_envelope


class CatalogDeltaPlaceholders(unittest.TestCase):
    note = {'asset_id': None, 'asset_type': None, 'name': None, 'definition': None,
            'definition_status': 'LOCKED',
            '_extra_fields': [{'key': 'validation_note', 'value_json': '"Use the existing location."'}]}

    @staticmethod
    def request(*, existing):
        return attach({'system': '', 'payload': {
            'existing_assets': existing,
            'confirmed_sources': [{'episode_id': 'EP009'}],
            'location_scope_targets': [{'source_evidence_ids': ['EP009:P000001'],
                                        'reusable_asset_ids': []}],
        }, 'response_format': {'json_schema': {'schema': {'properties': {
            'new_assets': {'type': 'array'}, 'existing_updates': {'type': 'array'},
        }}}}})

    def test_only_initial_request_sets_a_nonempty_minimum(self):
        new, delta = self.request(existing=[]), self.request(existing=[{'asset_id': 'LOC_1'}])
        def new_assets(request):
            return request['response_format']['json_schema']['schema']['properties']['new_assets']

        self.assertEqual(new_assets(new)['minItems'], 1)
        self.assertNotIn('minItems', new_assets(delta))
        self.assertIn('new_assets允许为空', delta['system'])
        wire = {'new_assets': [self.note], 'existing_updates': []}
        with self.assertRaises(CatalogValidationError):
            check_envelope(new, wire)
        check_envelope(delta, wire)

    def test_diagnostic_note_is_ignored_without_changing_original(self):
        raw = {'new_assets': [self.note], 'existing_updates': []}
        decoded, changes = decode_catalog(raw)
        self.assertEqual(decoded, {'new_assets': [], 'existing_updates': []})
        self.assertEqual(changes, ['new_assets[0]:diagnostic_only_placeholder'])
        self.assertEqual(raw['new_assets'], [self.note])
        for asset in ({**self.note, 'asset_id': 'LOC_1'}, {**self.note, 'name': 'Front gate'},
                      {**self.note, 'evidence': ['EP009:P000001']},
                      {**self.note, '_extra_fields': [{'key': 'description', 'value_json': '"A gate"'}]}):
            with self.subTest(asset=asset):
                bad = {'new_assets': [asset], 'existing_updates': []}
                self.assertEqual(without_catalog_placeholders(bad), (bad, []))
                with self.assertRaises(ValueError):
                    decode_catalog(bad)
