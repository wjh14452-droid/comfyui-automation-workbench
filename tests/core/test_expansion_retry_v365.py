import copy
import unittest
from unittest.mock import patch
from backend import storyboard_expansion as sp, text_atomic as ta


class ExpansionRepairTests(unittest.TestCase):
    def norm(self, line, plan='BIND_A looks left.', visible=('BIND_A',)):
        shot={'director_plan':plan,'visible_characters':[{'binding_ref':r} for r in visible]}
        return sp._normalize_nonvisual(line,shot,{'BIND_'+k:'CHR_'+k for k in 'ABC'})

    def test_gaze_is_not_an_entrance(self):
        line='BIND_A looks directly at BIND_B.'
        self.assertEqual(self.norm(line), ('BIND_A looks directly at the off-camera person.', ['BIND_B']))
        self.assertEqual(self.norm(line, 'BIND_A faces OFFSCREEN(CHR_B).')[0],
                         'BIND_A looks directly at OFFSCREEN(CHR_B).')
        self.assertEqual(self.norm(line,visible=('BIND_A','BIND_B')), (line, []))
        self.assertEqual(self.norm(line,visible=('BIND_A','BIND_C')), (line, []))

    def test_protect_active_contact_and_partial_visibility(self):
        for line in ("BIND_A looks at BIND_B, who enters from the right.",
                     "BIND_A looks at BIND_B, whose shoulder is visible.",
                     "BIND_A grips BIND_B's wrist.", "BIND_C rushes toward BIND_A.",
                     "BIND_A looks at BIND_D."):
            self.assertEqual(self.norm(line),(line,[]))
        line="BIND_A's hand stays outside the frame, holding BIND_B's wrist."
        self.assertEqual(self.norm(line,'BIND_A and OFFSCREEN(CHR_B)')[1],['BIND_B'])
        self.assertEqual(self.norm(line)[1],[])

    def test_unchanged_contact_requires_locked_evidence(self):
        line='Contact with BIND_B remains unchanged.'
        self.assertEqual(self.norm(line,'只拍一人，手部接触保持不变。')[1],['BIND_B'])
        self.assertEqual(self.norm(line)[1],[])

    def test_anonymous_group_reaction_requires_the_plan(self):
        line='BIND_B and BIND_C continue arguing in the background.'
        plan='背景两人仍在争吵。'
        self.assertEqual(self.norm(line,plan)[0], 'the two people continue arguing in the background.')
        self.assertEqual(self.norm(line)[0],line)
        self.assertEqual(self.norm(line,plan,('BIND_A','BIND_B'))[0],line)
        self.assertEqual(self.norm(line,plan+' OFFSCREEN(CHR_C)')[0],line)

    def test_issued_keys_cannot_overwrite_verified_rows(self):
        kept={'segment_id':'SEG0001','shots':{'1':'accepted'}}
        req={'_accepted_expansion_rows':{'SEG0001':kept}}
        with self.assertRaises(ValueError):sp._with_verified_rows([kept],req)
        self.assertEqual(sp._with_verified_rows([],req),[kept])
        self.assertEqual(sp._with_verified_rows([],{}),[])

    def test_transport_is_private_and_immutable(self):
        seg={'segment_id':'SEG0001'}
        req={'shot_authority_contract':sp.shot_text_literals.CONTRACT,
             'payload':{'task':'video_prompts','segments':[seg]},
             '_accepted_expansion_rows':{'SEG0001':seg},'_retained_expansion_shots':{'a':1},
             '_retained_expansion_notes':{'a':2}}
        old=copy.deepcopy(req)
        wire=sp.outgoing(req)
        self.assertEqual(req,old)
        self.assertEqual(wire['payload']['segments'],[])
        self.assertEqual(set(wire),{'payload','shot_authority_contract'})

    def test_retry_routes_only_through_original_provider(self):
        source={'id':'first'}
        initial={'request':{'_transport_options':{'stream':True},'_provider_identity':'provider-A'}}
        retry=copy.deepcopy(initial)
        with patch.object(sp,'scoped_expansion_retry',return_value={'payload':{'task':'video_prompts'}}):
            self.assertTrue(ta.narrow_prompt_retry({},source,retry))
        self.assertEqual(retry['expansion_repair_source_id'],'first')
        for k,v in initial['request'].items():self.assertEqual(retry['request'][k],v)
        self.assertFalse(sp.scoped_expansion_retry({},{'kind':'video_prompts','status':'UNKNOWN'}))

    def test_no_implicit_retry_of_unknown_or_unrelated_work(self):
        for status in ('RUNNING','QUEUED','UNKNOWN','SUCCEEDED'):
            self.assertFalse(ta.recover_expansion_pair(None,{}, {'id':'p'}, {
                'project_id':'p','kind':'video_prompts','stage':'response_format','status':status}))
        self.assertFalse(ta.recover_expansion_pair(None,{}, {'id':'q'}, {
            'project_id':'p','kind':'video_prompts','stage':'response_format','status':'FAILED'}))
