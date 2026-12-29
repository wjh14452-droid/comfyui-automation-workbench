import unittest

from backend import native  # Registers the workbench's vendored core.
from backend.video_reference_binding import (LEGACY_BUDGET_POLICY, catalog_text_appearance, reference_budget,
                                             require_shot_images, shot_image_requirements)
from storyboard_v42_references import expand


class RequiredVideoReferencesTest(unittest.TestCase):
    def setUp(self):
        self.people = [
            ('lead', {'role_tier': 'LEAD'}),
            ('extra1', {'role_tier': 'IMPORTANT'}),
            ('extra2', {'role_tier': 'IMPORTANT'}),
            ('extra3', {'role_tier': 'IMPORTANT'}),
            ('ordinary', {'role_tier': 'ORDINARY'}),
            ('chibi', {'representation': 'chibi'}),
        ]
        self.assets = {person: {'asset_id': person, 'definition': metadata}
                       for person, metadata in self.people}
        self.assets.update({f'LOOK_{person}': {'asset_id': f'LOOK_{person}', 'asset_type': 'LOOK',
                                               'parent_asset_id': person}
                            for person, _ in self.people})
        self.assets['scene'] = {'asset_type': 'LOCATION'}
        self.bindings = [{'binding_ref': person, 'person_ref': person, 'look_ref': f'LOOK_{person}'}
                         for person, _ in self.people]
        self.snapshot = {
            'wire': {'image_reference_limit': 6},
            'assets': self.assets, 'locked': {}, 'scenes': {'scene': {}}, 'speakers': {},
            'people': {person: {'character_id': person, 'allowed_look_refs': [f'LOOK_{person}']}
                       for person, _ in self.people},
            'text_keys': {person: {'text_ref': person, 'person_ref': person, 'look_ref': f'LOOK_{person}'}
                          for person, _ in self.people},
        }
        self.shot = {'scene_ref': 'scene', 'scene_image_required': True, 'prop_refs': [], 'dialogue': []}
        self.raw = {
            'appearance_candidates': [dict(row, text_description='Locked appearance')
                                      for row in self.snapshot['text_keys'].values()],
            'segments': [{'segment': {'shots': [dict(self.shot, visible_characters=[
                {'person_ref': person, 'look_ref': f'LOOK_{person}'} for person, _ in self.people
            ])]}}],
        }
        self.saved = {'shots': [dict(self.shot, visible_characters=[
            {'binding_ref': person} for person, _ in self.people
        ])]}

    def test_selects_required_looks_before_optional_people(self):
        required, = shot_image_requirements(self.saved, self.bindings, self.assets)
        self.assertEqual(required, {'LOOK_lead', 'LOOK_ordinary', 'LOOK_chibi', 'scene'})
        _, old = expand(self.raw, self.snapshot, {})
        self.assertNotIn('LOOK_chibi', old['segments'][0]['selected_image_union'])
        result, mapping = expand(self.raw, self.snapshot, {}, required_images_by_segment={0: required})
        selected = mapping['segments'][0]['selected_image_union']
        self.assertEqual(len(selected), 6)
        self.assertEqual([row['text_ref'] for row in result['text_only_people']], ['extra3'])
        require_shot_images(self.saved, [{'asset_id': aid} for aid in selected], self.bindings, self.assets)
        self.assertEqual(self.raw['segments'][0]['segment']['shots'][0]['prop_refs'], [])

    def test_reports_when_the_required_union_itself_exceeds_the_limit(self):
        required = {row['look_ref'] for row in self.bindings} | {'scene'}
        with self.assertRaisesRegex(ValueError, '7 张必需参考图，超过 6 张上限') as raised:
            expand(self.raw, self.snapshot, {}, required_images_by_segment={0: required})
        self.assertEqual(raised.exception.code, 'R42_REQUIRED_REFERENCE_CAPACITY')

    def test_silent_unfixed_crowd_can_use_text_at_capacity(self):
        row = {'person_ref': 'ordinary', 'look_ref': 'LOOK_ordinary', 'text_description': 'Fishermen in work clothes.',
               'crowd_reference': True}
        refs = [{'asset_id': aid} for aid in ('LOOK_lead', 'LOOK_chibi', 'scene')]
        owner = self.assets['ordinary']['definition']
        owner['crowd_reference'] = True
        look = self.assets['LOOK_ordinary']
        look['definition'] = {'crowd_reference': True}
        with self.assertRaisesRegex(ValueError, 'LOOK_ordinary'):
            require_shot_images(self.saved, refs, self.bindings, self.assets)
        require_shot_images(self.saved, refs, self.bindings, self.assets, text_people=[row])
        for marker in ('fixed_group', 'continuity_image_required'):
            owner[marker] = True
            with self.assertRaisesRegex(ValueError, 'LOOK_ordinary'):
                require_shot_images(self.saved, refs, self.bindings, self.assets, text_people=[row])
            del owner[marker]
        shot = self.saved['shots'][0]
        shot['dialogue'] = [{'turn_ref': 'speech', 'speaker_ref': 'ordinary', 'delivery': 'source'}]
        with self.assertRaisesRegex(ValueError, 'LOOK_ordinary'):
            require_shot_images(self.saved, refs, self.bindings, self.assets, text_people=[row])

    def test_missing_text_appearance_comes_from_the_bound_look(self):
        self.raw['appearance_candidates'] = [row for row in self.raw['appearance_candidates']
                                              if row['person_ref'] != 'extra3']
        self.assets['extra3']['definition']['face_description'] = '设计建议：须发花白。'
        self.assets['LOOK_extra3']['definition'] = {'wardrobe_base': '洗白的旧儒衫。',
                                                  'condition': '雨中全身湿透。'}
        required, = shot_image_requirements(self.saved, self.bindings, self.assets)
        result, _ = expand(self.raw, self.snapshot, {}, required_images_by_segment={0: required},
                           describe_locked_look=catalog_text_appearance)
        self.assertEqual(result['text_only_people'], [{'text_ref': 'extra3', 'text_description': '须发花白；洗白的旧儒衫'}])

    def test_props_then_ordinary_support_with_legacy_selection_preserved(self):
        for person, _ in self.people:
            self.assets[f'LOOK_{person}']['definition'] = {'wardrobe_base': 'Plain clothes'}
        self.assets['prop'] = {'asset_type': 'PROP', 'definition': {'visual_description': 'Paper cup'}}
        self.saved['shots'][0]['prop_refs'] = ['prop']
        self.raw['segments'][0]['segment']['shots'][0]['prop_refs'] = ['prop']
        budget = reference_budget(self.saved,self.bindings,self.assets)
        self.assertEqual(budget['text_props'],{'prop':'Paper cup'})
        self.assertEqual(budget['support_looks'],['LOOK_ordinary'])
        self.assertEqual(reference_budget(self.saved,self.bindings,self.assets,limit=7)['support_looks'],[])
        legacy=reference_budget(self.saved,self.bindings,self.assets,policy=LEGACY_BUDGET_POLICY)
        self.assertEqual(legacy['support_looks'],['LOOK_extra1'])
        projected, mapping=expand(self.raw,self.snapshot,{},required_images_by_segment={0:budget['required']},
            excluded_images_by_segment={0:set(budget['text_props'])|set(budget['support_looks'])})
        self.assertEqual([row['text_ref'] for row in projected['text_only_people']],['ordinary'])
        selected=[{'asset_id':aid} for aid in mapping['segments'][0]['selected_image_union']]
        require_shot_images(self.saved,selected,self.bindings,self.assets,adaptive=True,
            text_people=[{'look_ref':'LOOK_ordinary','budget_text_support':True}],text_props=budget['text_props'])

    def test_keeps_speaker_and_explicitly_required_support(self):
        for person, _ in self.people:
            self.assets[f'LOOK_{person}']['definition'] = {'wardrobe_base': 'Plain clothes'}
        self.assets['LOOK_extra1']['definition']['require_reference_image'] = True
        self.saved['shots'][0]['dialogue'] = [{'turn_ref':'speech','speaker_choice':'ordinary','delivery':'source'}]
        budget=reference_budget(self.saved,self.bindings,self.assets)
        self.assertEqual(budget['support_looks'],['LOOK_extra2'])
        self.assertTrue({'LOOK_extra1','LOOK_ordinary','LOOK_chibi','scene'} <= budget['required'])


if __name__ == '__main__':
    unittest.main()
