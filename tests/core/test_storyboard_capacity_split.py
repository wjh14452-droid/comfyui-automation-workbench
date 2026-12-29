import copy
import unittest

from backend.storyboard_repair import _timing_wire_scope
from backend.video_reference_binding import budget_issues


def fixture(indices, *, eligible=False):
    ids = ['p%d' % i for i in range(7)]
    catalog = {p: {'asset_type': 'PROP', 'definition': {
        'visual_description': 'object', 'require_reference_image': not eligible}}
        for p in ids}
    def row(props):
        return {'segment': {'shots': [{'source_paragraph_ids': [], 'prop_refs': props,
                                       'dialogue': [], 'visible_characters': []}]}}
    rows = [row(ids), row([]), row([])]
    original = {'payload': {'required_dialogue': [], 'source_units': [],
                            'visual_binding_directory': []},
                'reference_budget_catalog': catalog}
    request = {'payload': {'technical_issues': [
        {'code': 'VIDEO_REQUIRED_IMAGE_CAPACITY', 'segment_index': i} for i in indices],
        'source_units': [], 'required_dialogue': []},
        'candidate_before_patch': {'segments': rows}, 'timing_patch_indices': indices,
        'timing_patch_policy': 'contiguous_range_v2',
        'response_format': {'json_schema': {'schema': {'properties': {'operations': {
            'items': {'properties': {'replacement': {'type': 'array', 'minItems': 1}}}}}}}}}
    return request, original


class CapacitySplitTests(unittest.TestCase):
    def scoped(self, indices, **kwargs):
        request, original = fixture(indices, **kwargs)
        _timing_wire_scope(request, original)
        groups = request['payload']['timing_repair_groups']
        replacement = request['response_format']['json_schema']['schema']['properties']['operations']['items']['properties']['replacement']
        return request, original, groups, replacement

    def test_seven_required_images_enforce_two(self):
        from backend.directing_rules import STORYBOARD_FRAMING_RULES
        request, original, groups, schema = self.scoped([0])
        self.assertEqual(request['system'].count(STORYBOARD_FRAMING_RULES), 1)
        self.assertIn('只给timing_repair_groups列出的范围返修', request['system'])
        self.assertEqual(len(budget_issues(request['candidate_before_patch'], original)[0]['asset_ids']), 7)
        self.assertEqual(groups[0]['reference_capacity_split_indices'], [0])
        self.assertEqual(groups[0]['minimum_replacement_segments'], 2)
        self.assertEqual(schema['minItems'], 2)

    def test_each_split_segment_is_checked_against_its_own_union(self):
        request, original = fixture([0])
        row = request['candidate_before_patch']['segments'][0]
        first, second = copy.deepcopy(row), copy.deepcopy(row)
        first['segment']['shots'][0]['prop_refs'] = ['p0', 'p1', 'p2', 'p3', 'p4', 'p5']
        second['segment']['shots'][0]['prop_refs'] = ['p6']
        self.assertEqual(budget_issues({'segments': [first, second]}, original), [])
        second['segment']['shots'][0]['prop_refs'] = ['p0', 'p1', 'p2', 'p3', 'p4', 'p5', 'p6']
        self.assertEqual(budget_issues({'segments': [first, second]}, original)[0]['segment_index'], 1)

    def test_fallback_removes_false_overflow(self):
        request, original, groups, schema = self.scoped([0], eligible=True)
        self.assertEqual(budget_issues(request['candidate_before_patch'], original), [])
        self.assertNotIn('reference_capacity_split_indices', groups[0])
        self.assertEqual(schema['minItems'], 1)

    def test_disjoint_groups_keep_unaffected_group_minimum(self):
        _, _, groups, schema = self.scoped([0, 2])
        self.assertEqual(groups[0]['minimum_replacement_segments'], 2)
        self.assertNotIn('minimum_replacement_segments', groups[1])
        self.assertEqual(schema['minItems'], 1)

    def test_only_actual_overflow_expands_even_when_retry_indices_are_adjacent(self):
        _, _, groups, schema = self.scoped([0, 1])
        self.assertEqual(groups[0]['replace_count'], 1)
        self.assertEqual(groups[0]['minimum_replacement_segments'], 2)
        self.assertEqual(groups[1]['replace_count'], 1)
        self.assertNotIn('minimum_replacement_segments',groups[1])
        self.assertEqual(schema['minItems'], 1)

    def test_adjacent_overflows_require_two_independent_splits(self):
        request, original=fixture([0, 1])
        request['candidate_before_patch']['segments'][1]=copy.deepcopy(
            request['candidate_before_patch']['segments'][0])
        _timing_wire_scope(request,original)
        self.assertEqual(request['timing_group_scope'],[[0,1],[1,2]])
        groups=request['payload']['timing_repair_groups']
        self.assertEqual([g['minimum_replacement_segments'] for g in groups],[2,2])

    def test_dedup_references_across_shots(self):
        request, original = fixture([0])
        shot = request['candidate_before_patch']['segments'][0]['segment']['shots'][0]
        shot['prop_refs'] = shot['prop_refs'][:6]
        request['candidate_before_patch']['segments'][0]['segment']['shots'].append(copy.deepcopy(shot))
        self.assertEqual(budget_issues(request['candidate_before_patch'], original), [])
        _timing_wire_scope(request, original)
        self.assertNotIn('reference_capacity_split_indices', request['payload']['timing_repair_groups'][0])


if __name__ == '__main__':
    unittest.main()
