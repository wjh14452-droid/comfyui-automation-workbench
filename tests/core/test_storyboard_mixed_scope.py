import copy
import json
import unittest

from backend import storyboard_repair as repair


def line(ref, listener=None):
    return {'turn_ref':ref, 'part_start':0, 'part_end':2, 'delivery':'source',
            'speaker_choice':None, 'voice_stage':'unknown', 'voice_gender':'unknown',
            'voice_evidence_ref':'', 'addressee_ref':listener}


def segment(lines, sources=()):
    return {'segment':{'shots':[{'dialogue':lines,'source_paragraph_ids':list(sources)}]}}


class MixedStoryboardScopeTests(unittest.TestCase):
    def test_single_action_already_covered_outside_the_patch_is_not_repeated(self):
        rows=[segment([],['A','B']), segment([],['A','B','C'])]
        payload={'source_units':[{'paragraph_id':pid,'kind':'action'} for pid in 'ABC'],
                 'required_action_clauses':{'A':['门打开。'],'B':['起身。','走进客厅。'],'C':['灯亮了。']}}
        self.assertEqual(repair._range_action_sources(rows,1,2,payload),{'B','C'})

    def test_conflicting_duplicate_keeps_valid_first_occurrence(self):
        rows=[segment([line('a')]),segment([line('b')]),segment([line('b','listener'),line('c')]),
              segment([line('d')]),segment([line('e')])]
        turns=[{'turn_ref':ref,'char_length':2,'source_paragraph_id':'p'+ref,
                'speaker_ref':'speaker','text':'xx','allowed_delivery':['source']} for ref in 'abcde']
        schema={'properties':{'segments':{'items':{}}},'required':['segments']}
        request={'system':'','payload':{'required_dialogue':turns,'source_units':[]},
                 'response_format':{'json_schema':{'schema':schema}}}
        candidate={'segments':rows}
        issues=[{'code':'COMPRESSED_DIALOGUE','segment_index':0},
                {'code':'DIALOGUE_COVERAGE_OR_ORDER','segment_index':2,
                 'previous_occurrences':[{'segment_index':1}]},
                {'code':'INCONSISTENT_ADDRESSEE','segment_index':2,'turn_ref':'b'},
                {'code':'COMPRESSED_DIALOGUE','segment_index':4}]
        result=repair._disjoint_dialogue_repair(request,candidate,candidate,issues)
        self.assertEqual(result['timing_patch_indices'],[0,2,4])
        groups=result['pending_dialogue_windows']
        self.assertEqual([[p['turn_ref'] for p in g] for g in groups],[['a'],['c'],['e']])
        merged=copy.deepcopy(candidate)
        for index,group in zip([0,2,4],groups):
            merged['segments'][index]=segment(group)
        self.assertFalse(repair.dialogue_issues(merged,turns))
        self.assertFalse(repair.dialogue_identity_issues(merged,request['payload']))
        self.assertEqual(merged['segments'][1],candidate['segments'][1])

    def test_range_cannot_remove_an_existing_action(self):
        def obj(**fields):
            return {'type':'object','properties':fields,'required':list(fields)}
        def array(items):
            return {'type':'array','items':items}
        shot=obj(dialogue=array(obj()),source_paragraph_ids=array({'type':'string'}))
        schema=obj(replacement=array(obj(segment=obj(shots=array(shot)))))
        original={'payload':{'source_units':[{'paragraph_id':'P000032','kind':'action'}]}}
        candidate={'segments':[segment([]),segment([],['P000032']),segment([])]}
        request={'patch_contract':repair.RANGE_CONTRACT,'range_start_index':1,'range_end_index':2,
                 'range_expected_parts':[],'candidate_before_patch':candidate,'original_request':original,
                 'payload':{},'response_format':{'json_schema':{'schema':schema}}}
        lost={'segments':[segment([]),segment([]),segment([])]}
        job={'request':request,'repair_candidate_raw':json.dumps(lost),
             'raw':json.dumps({'replacement':[segment([])]})}
        _,retained=repair.retained_candidate(job)
        self.assertEqual(json.loads(retained),candidate)
        with self.assertRaisesRegex(ValueError,'P000032'):
            repair.merge(request,json.dumps({'replacement':[segment([])]}))
