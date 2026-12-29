import json
import unittest

from backend.catalog_response_candidates import CatalogCandidateReview, resolve
from backend.response_json import CONFLICTING_ROOTS, decode_response


def asset(asset_id, color):
    return {'asset_id': asset_id, 'name': asset_id, 'definition': {'color': color}}


def document(*assets):
    return json.dumps({'new_assets': assets, 'existing_updates': []}, ensure_ascii=False)


def validate(raw):
    doc, _ = decode_response(raw)
    if not doc['new_assets']:
        raise ValueError('没有资产')
    return {'frozen': {'catalog': doc['new_assets']}}


class CatalogResponseCandidatesTest(unittest.TestCase):
    def test_retains_one_passing_candidate_and_original_index(self):
        raw = document() + document(asset('A', '蓝色'))
        result = resolve(raw, validate)
        self.assertEqual(result['catalog_response_resolution']['selected_index'], 2)
        self.assertEqual(result['frozen']['catalog'], [asset('A', '蓝色')])

    def test_punctuation_only_keeps_first_and_other_stages_stay_strict(self):
        raw = document(asset('A', '蓝，白')) + document(asset('A', '蓝,白'))
        with self.assertRaisesRegex(ValueError, CONFLICTING_ROOTS):
            decode_response(raw)
        result = resolve(raw, validate)
        self.assertEqual(result['frozen']['catalog'], [asset('A', '蓝，白')])

    def test_review_lists_only_changed_assets_and_can_select_each(self):
        shared = asset('C', '白色')
        raw = (document(asset('A', '蓝色'), asset('B', '青色'), shared)
               + document(asset('A', '红色'), asset('B', '紫色'), shared))
        with self.assertRaises(CatalogCandidateReview) as context:
            resolve(raw, validate)
        self.assertEqual([row['asset_id'] for row in context.exception.review['conflicts']], ['A', 'B'])
        first = resolve(raw, validate, 1)
        self.assertEqual(first['frozen']['catalog'][0], asset('A', '蓝色'))
        picked = resolve(raw, validate, {'A': 1, 'B': 2})
        self.assertEqual(picked['frozen']['catalog'], [asset('A', '蓝色'), asset('B', '紫色'), shared])
        with self.assertRaises(ValueError):
            resolve(raw, validate, {'A': 2})

    def test_merged_selection_must_honor_relationships(self):
        root_a = document(asset('CHAR_A', '蓝色'), asset('LOOK_A', '蓝色'))
        root_b = document(asset('CHAR_B', '红色'), asset('LOOK_B', '红色'))

        def owned(raw):
            result = validate(raw)
            ids = {a['asset_id'] for a in result['frozen']['catalog']}
            if 'LOOK_B' in ids and 'CHAR_B' not in ids:
                raise ValueError('未保留红色造型的归属人物')
            return result

        with self.assertRaisesRegex(ValueError, '归属人物'):
            resolve(root_a + root_b, owned, {'CHAR_A': 1, 'CHAR_B': 1, 'LOOK_A': 2, 'LOOK_B': 2})

    def test_never_salvages_a_complete_prefix_from_a_truncated_tail(self):
        raw = document(asset('A', '蓝色')) + document(asset('B', '白色'))[:-3]
        with self.assertRaises(json.JSONDecodeError):
            resolve(raw, validate)
