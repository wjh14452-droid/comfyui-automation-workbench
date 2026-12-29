import unittest
from backend import video_english_metadata as metadata
from backend import storyboard_expansion as expansion


class MetadataTests(unittest.TestCase):
    def test_pictured_person_does_not_request_appearance(self):
        context = {'plan': {'shots': [{'visible_characters': [{'binding_ref': 'B'}]}]},
                   'assets': [{'asset_id': 'C', 'definition': {'face_description': '瘦脸'}},
                              {'asset_id': 'L', 'definition': {'wardrobe_base': '红衣'}}],
                   'bindings': [{'binding_ref': 'B', 'person_ref': 'C', 'look_ref': 'L'}],
                   'appearance_candidates': [{'binding_ref': 'B', 'text_description': '瘦脸红衣'}],
                   'project_style': {'text': 'photorealistic'}}
        self.assertEqual(metadata.candidates(context), {})

    def test_projection_supplies_only_actual_unpictured_description(self):
        context = {'assets': [], 'bindings': []}
        projected = {'selected_images': ['L1'], 'text_people': ['乙的外貌'], 'text_props': {}}
        self.assertEqual(list(metadata.candidates(context, projected).values()), ['乙的外貌'])

    def test_exact_metadata_and_rejection(self):
        issued = {'META_1': '旧木盒'}
        self.assertEqual(metadata.validate_candidates(issued, {'META_1': 'old wooden box'}), {'旧木盒': 'old wooden box'})
        for bad in ({}, {'META_1': '木盒'}, {'META_1': '<Subject 1>'}, {'META_1': 'BIND_123'}, {'META_1': 'box', 'META_2': 'extra'}):
            with self.assertRaises(ValueError): metadata.validate_candidates(issued, bad)
        wire = {'text_only_props': {'P': '旧木盒'}, 'text_only_people': [{'text_description': '其他'}]}
        metadata.apply(wire, {'旧木盒': 'old wooden box'})
        self.assertEqual(wire['text_only_props']['P'], 'old wooden box')
        self.assertEqual(wire['text_only_people'][0]['text_description'], '其他')

    def test_schema_and_scoped_repair_include_only_issued_keys(self):
        segment = {'segment_id': 'S', 'plan': {'shots': [{'director_plan': ''}]},
                   'english_metadata_candidates': {'META_1': '描述'}, 'repair_shot_keys': ['1']}
        schema = expansion._expansion_schema('E', [segment])
        item = schema['properties']['segments']['items']
        self.assertEqual(set(item['properties']), {'segment_id', 'shots', 'english_metadata'})
        self.assertEqual(set(item['properties']['english_metadata']['properties']), {'META_1'})

    def test_parse_old_and_new_receipts_and_reject_extra_keys(self):
        snapshot = {'storyboards': {'E': {'technical': {'segments': [
            {'segment_id': 'S', 'segment': {'shots': [{'director_plan': '', 'visible_characters': []}]}}]}}}}
        base = {'episode_id': 'E', 'segments': [{'segment_id': 'S',
                'shots': [{'shot_index': 1, 'video_direction': 'The room remains still.'}],
                'summary': 'A room.', 'retention_analysis': 'Keep the room.', 'overall_soundscape': 'Quiet.'}]}
        old = expansion.parse(base, 'E', ['S'], snapshot)
        self.assertIn('S', old['segments'])
        request = {'payload': {'segments': [{'segment_id': 'S', 'english_metadata_candidates': {'META_1': '旧盒'}}]}}
        import copy
        new = copy.deepcopy(base); new['segments'][0]['english_metadata'] = {'META_1': 'old box'}
        parsed = expansion.parse(new, 'E', ['S'], snapshot, request=request)
        self.assertEqual(parsed['segments']['S']['english_metadata_translations'], {'旧盒': 'old box'})
        new['segments'][0]['english_metadata']['META_2'] = 'extra'
        self.assertNotIn('S', expansion.parse(new, 'E', ['S'], snapshot, request=request)['segments'])

    def test_repair_does_not_reuse_meta_id_for_changed_source(self):
        import json
        context = {'segment_id': 'S', 'plan': {'shots': []}, 'dialogue': []}
        old_entry = {'segment_id': 'S', 'english_metadata_candidates': {'META_1': '旧盒'}}
        previous = {'episode_id': 'E', 'request': {'response_contract': expansion.TRANSLATED_RESPONSE_CONTRACT,
                    'payload': {'segments': [old_entry]}},
                    'raw': json.dumps({'episode_id': 'E', 'segments': [{'segment_id': 'S', 'shots': {},
                              'summary': 'Room', 'overall_soundscape': 'Quiet', 'english_metadata': {'META_1': 'old box'}}]}),
                    'expansion_input_sha256': {'S': expansion.context_fingerprint(context)}}
        changed = {'S': {'segment_id': 'S', 'english_metadata_candidates': {'META_1': '新盒'}}}
        self.assertEqual(expansion._receipt_rows(previous, {'S': context}, requested_rows=changed), {})
        same = {'S': old_entry}
        self.assertIn('S', expansion._receipt_rows(previous, {'S': context}, requested_rows=same))

    def test_framing_exact_only(self):
        self.assertEqual(metadata.framing('近景'), 'close shot')
        self.assertEqual(metadata.framing('近景摇镜'), '近景摇镜')

if __name__ == '__main__': unittest.main()
