import copy
import unittest

from backend import native
from backend.catalog_scope_evidence import location_index, prune_conflicting_location_updates
from backend.missing_look import _source_blocks


class CatalogLocationEvidencePriority(unittest.TestCase):
    def setUp(self):
        text = ('第47集\n47-1 宴会厅中央舞台前 夜 内\n▲众人等候。\n'
                '47-2 舞台中央 夜 内\n▲她迈上舞台。')
        self.sources = [{'episode_id': 'EP047', 'draft': native.structure(text)}]
        self.blocks = _source_blocks(self.sources)
        self.headings = [pid for pid, row in self.blocks['EP047'].items() if row['kind'] == 'scene']
        first, stage = self.headings
        self.stage_ref = 'EP047:'+stage
        self.old = {'asset_type': 'LOCATION', 'asset_id': 'LOC_021', 'name': '旧宴会厅',
                    'definition': {'aliases': ['舞台中央'], 'source_space_mode': '内'}}
        self.new = {'asset_type': 'LOCATION', 'asset_id': 'LOC_063', 'name': '顾氏庄园水晶宴会厅',
                    'evidence': ['EP047:'+first, self.stage_ref],
                    'definition': {'aliases': ['宴会厅中央舞台前', '舞台中央'], 'source_space_mode': '内'}}
        self.key = ('EP047', stage, '舞台中央')

    def test_direct_heading_has_priority_over_another_assets_scope_update(self):
        self.old['definition']['usage_rules'] = {
            'episode_ids': ['EP047'], 'evidence_paragraph_ids': [self.stage_ref],
        }
        candidates, owners = location_index([self.old, self.new], self.blocks)
        self.assertEqual(candidates['舞台中央'], {'LOC_021', 'LOC_063'})
        self.assertEqual(owners[self.key], 'LOC_063')

        delta = {
            'new_assets': [self.new],
            'existing_updates': [{
                'asset_id': 'LOC_021', 'episode_ids': ['EP046', 'EP047'],
                'evidence_paragraph_ids': ['EP046:P000003', self.stage_ref],
            }],
        }
        result, changes = prune_conflicting_location_updates(delta, [self.old], self.sources)
        self.assertEqual(result['existing_updates'], [{
            'asset_id': 'LOC_021', 'episode_ids': ['EP046'], 'evidence_paragraph_ids': ['EP046:P000003'],
        }])
        self.assertEqual(changes[0]['source_ref'], self.stage_ref)
        self.assertEqual(result['new_assets'], delta['new_assets'])
        self.assertIn(self.stage_ref, delta['existing_updates'][0]['evidence_paragraph_ids'])

    def test_two_original_proofs_at_same_heading_remain_unresolved(self):
        old = {**self.old, 'evidence': [self.stage_ref]}
        _, owners = location_index([old, self.new], self.blocks)
        self.assertNotIn(self.key, owners)

    def test_inside_heading_cannot_move_to_exterior_location(self):
        exterior = copy.deepcopy(self.new)
        exterior['definition']['source_space_mode'] = '外'
        _, owners = location_index([self.old, exterior], self.blocks)
        self.assertNotIn(self.key, owners)
