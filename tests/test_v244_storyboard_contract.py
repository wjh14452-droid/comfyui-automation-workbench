"""v244 offline regressions for the plan/repair wire and speech budget."""
import copy
import json
import math
import unittest

from backend import native  # Registers vendored pure helpers.
from backend import storyboard_cut_points as cuts
from backend import storyboard_repair as repair
from backend import storyboard_speech_choices as choices
from backend import dialogue_boundaries
from backend.storyboard_wire_ownership import CHOICE_RULE
from backend.text_rules import normalize_reference_budget_instruction, normalize_storyboard_instruction
from backend.catalog_wire_audit import conforms
from storyboard_v4_wire import _check
from storyboard_schema_guide import build


class CutBoundaryTests(unittest.TestCase):
    def schema(self, inline):
        shot = {'type': 'object', 'properties': {'start': {'type': 'number'}, 'end': {'type': 'number'}},
                'required': ['start', 'end'], 'additionalProperties': False}
        segment = {'type':'object','properties':{'duration':{'type':'number','enum':[10]},
                   'shots':{'type':'array','minItems':2,'maxItems':4,'items':shot}},
                   'required':['duration','shots'],'additionalProperties':False}
        fmt = {'type':'json_schema','json_schema':{'name':'storyboard','strict':True,'schema':segment}}
        return cuts._schema_format(fmt, inline=inline)

    def test_outbound_uses_gateway_decimal_bounds_and_local_open_interval(self):
        for inline in (True, False):
            schema = self.schema(inline)['json_schema']['schema']
            props = schema['properties']
            boundary = (props['following_shots']['items']['properties']['cut_at'] if inline
                        else props['cut_points']['items'])
            # JSON roundtrip represents the exact provider response schema, even
            # when a compatible gateway merely returns JSON without enforcing it.
            schema = json.loads(json.dumps(schema))
            self.assertEqual(boundary['minimum'], 0)
            self.assertEqual(boundary['maximum'], 10)
            self.assertNotIn('exclusiveMinimum', boundary)
            self.assertNotIn('exclusiveMaximum', boundary)
            self.assertEqual(boundary,json.loads(json.dumps(boundary)))
            for x in (0,10,-1,11):
                candidate = ({'first_shot':{},'following_shots':[{'cut_at':x}]} if inline
                             else {'shots':[{},{}],'cut_points':[x]})
                with self.subTest(inline=inline,x=x):
                    if x in (0, 10):
                        # The gateway receives compatible decimal bounds.
                        # The actual save path still rejects endpoint cuts.
                        _check(x, boundary)
                    else:
                        with self.assertRaises(ValueError):
                            _check(x, boundary)
                        self.assertEqual(conforms(x,boundary,boundary),'shape_mismatch')
                    with self.assertRaisesRegex(ValueError,'镜头切换点无效'):
                        cuts.materialize(candidate,{cuts.KEY:True})
            for x in (math.nextafter(0.,10.), .05, 5, 9.99, math.nextafter(10.,0.)):
                with self.subTest(inline=inline,x=x):
                    _check(x,boundary)
                    self.assertEqual(conforms(x,boundary,boundary),'matches')
                    candidate = ({'first_shot':{},'following_shots':[{'cut_at':x}]} if inline
                                 else {'shots':[{},{}],'cut_points':[x]})
                    self.assertTrue(cuts.materialize(candidate,{cuts.KEY:True}))
            guide=build({'type':'json_schema','json_schema':{'schema':schema}},validate=_check)
            self.assertIn('minimum=0',json.dumps(guide))
            self.assertIn('maximum=10',json.dumps(guide))

    def test_layout_keeps_two_to_four_and_rejects_duplicate_cuts(self):
        for values in ([], [1,2,3,4], [2,2], [8,4]):
            with self.assertRaises(ValueError):
                cuts.materialize({'first_shot':{},'following_shots':[{'cut_at':v} for v in values]}, {cuts.KEY:True})
        obj={'first_shot':{},'following_shots':[{'cut_at':2.1},{'cut_at':4.3},{'cut_at':8.9}]}
        self.assertTrue(cuts.materialize(obj,{cuts.KEY:True}))
        self.assertEqual([(s['start'],s['end']) for s in obj['shots']], [(0,2.1),(2.1,4.3),(4.3,8.9),(8.9,10)])


class DialogueContractTests(unittest.TestCase):
    def test_source_reference_field_does_not_exclude_metadata(self):
        for field in ('speech_ref','delivery','voice_stage','voice_gender','voice_evidence_ref','addressee_ref','speaker_choice'):
            self.assertIn(field, CHOICE_RULE)
        self.assertNotIn('对白唯一输出字段',CHOICE_RULE)

    def sample(self, text, seconds=.1, *, delivery='source'):
        turn={'turn_ref':'T','text':text,'char_length':len(text)}
        line={'turn_ref':'T','part_start':0,'part_end':len(text),'delivery':delivery}
        return {'segments':[{'segment':{'shots':[{'start':0,'end':seconds,'dialogue':[line]},
                                                    {'start':seconds,'end':10,'dialogue':[]}]}}]}, [turn]

    def test_short_han_single_word_and_interjection_are_budgeted(self):
        for text in ('别全赖我！','好。','Stop!'):
            candidate, turns = self.sample(text, .01)
            original = copy.deepcopy(candidate)
            request={'payload':{'required_dialogue':turns},'system':'test'}
            dialogue_boundaries.prepare(request['payload'])
            repair.attach_initial_pacing(request)
            table, rows, points = choices.menu(request)
            self.assertTrue(choices.windows(request,table,points))
            self.assertGreater(turns[0]['audible_seconds_floor'],0)
            self.assertGreater(rows['T'][0]['spoken_seconds_floor'],0)
            self.assertEqual(repair.dialogue_timing_issues(candidate,turns,ordered_speech=True)[0]['code'],'COMPRESSED_DIALOGUE')
            self.assertTrue(repair.rebalance_dialogue_cuts(candidate,turns))
            self.assertEqual(repair.dialogue_timing_issues(candidate,turns,ordered_speech=True),[])
            self.assertEqual(candidate['segments'][0]['segment']['shots'][0]['dialogue'],
                             original['segments'][0]['segment']['shots'][0]['dialogue'])

    def test_natural_short_interjections_keep_the_existing_cut(self):
        for text, seconds in (('好。',.2), ('嗯！',.12), ('Go!',.22), ('Stop!',.3), ('别全赖我！',.7)):
            candidate, turns=self.sample(text,seconds)
            unchanged=copy.deepcopy(candidate)
            with self.subTest(text=text,seconds=seconds):
                self.assertEqual(repair.dialogue_timing_issues(candidate,turns,ordered_speech=True),[])
                self.assertEqual(repair.rebalance_dialogue_cuts(candidate,turns),[])
                self.assertEqual(candidate,unchanged)
                parts=candidate['segments'][0]['segment']['shots'][0]['dialogue']
                self.assertEqual(repair._repair_pacing_budget(parts,{t['turn_ref']:t for t in turns})['minimum_replacement_segments'],1)

    def test_short_speech_without_room_stays_local_repair_issue(self):
        candidate, turns=self.sample('别全赖我！',.1)
        turn=turns[0].copy();turn.update(turn_ref='L',text='汉'*57,char_length=57)
        turns.append(turn)
        candidate['segments'][0]['segment']['shots'][1]['dialogue']=[{'turn_ref':'L','part_start':0,'part_end':57}]
        unchanged=copy.deepcopy(candidate)
        self.assertEqual(repair.rebalance_dialogue_cuts(candidate,turns),[])
        self.assertEqual(candidate,unchanged)
        self.assertEqual(repair.dialogue_timing_issues(candidate,turns,ordered_speech=True)[0]['code'],'COMPRESSED_DIALOGUE')

    def test_visual_only_short_cut_has_no_audible_budget(self):
        candidate, turns=self.sample('别全赖我！',.01,delivery='visual_only')
        self.assertEqual(repair.dialogue_timing_issues(candidate,turns,ordered_speech=True),[])
        self.assertEqual(repair.rebalance_dialogue_cuts(candidate,turns),[])


class ReferencePriorityTests(unittest.TestCase):
    def test_normalizes_old_frozen_and_new_native_text_without_removing_binds(self):
        old='When the reference union exceeds six, first plan additional ten-second segments at natural action and speech boundaries. If a real overflow remains, replace secondary people with text, preserving leads, required scenes and props, then currently speaking visible people, then recurring individuals marked continuity_image_required, then original person order.'
        new=normalize_reference_budget_instruction(old)
        self.assertNotIn('first plan additional',new)
        order = ['eligible props','non-fixed background crowds','ordinary supporting roles',
                 'important supporting roles','split only the affected clip']
        positions = [new.index(label) for label in order]
        self.assertEqual(positions,sorted(positions))
        self.assertIn('Preserve leads, required locations, key props, speakers, fixed groups',new)
        self.assertIn('keep all actions, dialogue and character bindings',new)
        self.assertEqual(normalize_reference_budget_instruction(new),new)
        fresh=normalize_storyboard_instruction('Only real overflow replaces secondary people with text, preserving leads, required scenes and props, then currently speaking visible people, then original person order.')
        self.assertIn(new,fresh)


if __name__=='__main__':
    unittest.main()
