import unittest

from backend import native
from backend.relationship_look_continuity import project_pending_looks
from backend.missing_look import _source_blocks


class PendingOutfitContinuity(unittest.TestCase):
    def setup_event(self, middle='▲顾时宪将林知安护在身后。', second_location='LOC_063'):
        text = ('第45集\n45-1 顾氏庄园水晶宴会厅 夜 内\n▲林知安身穿白色鱼尾礼服。\n'
                '45-2 宴会厅入口处 夜 内\n' + middle +
                '\n45-3 宴会厅中央 夜 内\n▲林知安抬眼望向顾时宪。')
        source = {'episode_id': 'EP045', 'draft': native.structure(text)}
        blocks = list(_source_blocks([source])['EP045'].values())
        headings = [i for i, row in enumerate(blocks) if row['kind'] == 'scene']
        scenes = []
        for n, (start, end) in enumerate(zip(headings, headings[1:]+[len(blocks)]), 1):
            scenes.append({
                'scene_id': f'EP045_SC{n:03d}',
                'time_layer': 'present',
                'location_refs': [second_location if n == 2 else 'LOC_063'],
                'source_paragraph_ids': [row['id'] for row in blocks[start:end]],
                'people': [{'person_ref': aid, 'presence_type': 'visible', 'look_refs': refs}
                           for aid, refs in [('CHR_001', []), ('CHR_003', ['LOOK_003'])]],
            })
        original = next(row['id'] for row in blocks if row['kind'] == 'action')
        hint = {'kind': 'MISSING_LOOK', 'target_ref': 'CHR_001', 'description': '求婚礼服待补',
                'source_evidence_ids': [original]}
        ep = {'scenes': scenes, 'unresolved': [hint]}
        catalog = [{'asset_id': aid, 'asset_type': 'CHARACTER', 'name': name}
                   for aid, name in [('CHR_001', '林知安'), ('CHR_003', '顾时宪')]]
        return {'episodes': {'EP045': ep}}, [source], catalog, hint

    def test_shared_outfit_gap_keeps_source_and_links_adjacent_scenes(self):
        relationships, sources, catalog, hint = self.setup_event()
        original = hint['source_evidence_ids'][0]
        proof = project_pending_looks(relationships, sources, catalog)
        self.assertEqual([row['scene_id'] for row in proof], ['EP045_SC002', 'EP045_SC003'])
        self.assertEqual(hint['source_evidence_ids'], [original, *(row['source_evidence_ids'][0] for row in proof)])
        for scene in relationships['episodes']['EP045']['scenes']:
            self.assertEqual(scene['people'][0]['look_refs'], [])

    def test_fresh_outfit_time_location_or_unanchored_character_stops_carry(self):
        for middle, location in (('▲林知安换上另一套礼服。', 'LOC_063'),
                                 ('▲三日后，顾时宪将林知安护在身后。', 'LOC_063'),
                                 ('▲顾时宪将林知安护在身后。', 'OTHER'),
                                 ('▲宾客互相望了一眼。', 'LOC_063')):
            with self.subTest(middle=middle, location=location):
                relationships, sources, catalog, hint = self.setup_event(middle, location)
                self.assertEqual(project_pending_looks(relationships, sources, catalog), [])
                self.assertEqual(len(hint['source_evidence_ids']), 1)
