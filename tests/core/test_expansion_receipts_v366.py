import copy
import unittest
from types import SimpleNamespace
from backend import storyboard_expansion as sp, text_atomic as ta


class ExpansionReceiptTests(unittest.TestCase):
    def setUp(self):
        self.plan={'shot_authority_contract':sp.shot_text_literals.CONTRACT,
                   'payload':{'segments':[{'segment_id':'S01'},{'segment_id':'S02'}]}}
        self.row={'segment_id':'S01','shots':{'1':'Day, a hand stops short.'}}

    def test_echo_while_held_rows_stay_private(self):
        row=copy.deepcopy(self.row)
        held={'segment_id':'S02','shots':{'1':'Night, the door opens.'}}
        self.plan['_accepted_expansion_rows']={'S02':held}
        data=[self.row,dict(reversed(list(row.items())))]
        audit=[]
        self.assertEqual(sp._with_verified_rows(data,self.plan,audit),[self.row,held])
        self.assertEqual(len(data),2)
        self.assertEqual(audit,[{'code':'IDENTICAL_SEGMENT_ECHO','segment_id':'S01'}])
        with self.assertRaises(ValueError):
            sp._with_verified_rows([held,held], self.plan)

    def test_competing_descriptions_or_metadata_are_not_merged(self):
        for other in (dict(self.row,shots={'1':'Day, a hand makes contact.'}),
                      dict(self.row,summary='Other'),dict(self.row,shots={'2':'Day, a hand stops short.'})):
            data=[self.row,other,self.row]
            self.assertEqual(sp._with_verified_rows(data,self.plan),[self.row,other])
        # Boolean values and integers are different JSON data, even if Python considers them equal.
        data=[dict(self.row,flag=False),dict(self.row,flag=0)]
        self.assertEqual(sp._with_verified_rows(data,self.plan),data)

    def test_invalid_unissued_and_old_responses_are_not_collapsed(self):
        for other in (None,{},dict(self.row,segment_id=[]),dict(self.row,segment_id='OTHER'),dict(self.row,shots=[{'shot_index':1}])):
            self.assertEqual(sp._with_verified_rows([other,other],self.plan),[other,other])
        self.assertEqual(sp._with_verified_rows([self.row,self.row],{}),[self.row,self.row])

    def test_only_established_absences_can_be_marked_offscreen(self):
        shot={'director_plan':'OFFSCREEN(CHR_A)与OFFSCREEN(CHR_B)已离开画面。','visible_characters':[]}
        identities={'BIND_A':'CHR_A','BIND_B':'CHR_B','BIND_C':'CHR_C'}
        line='BIND_A and BIND_B have already left the frame.'
        self.assertEqual(sp._normalize_nonvisual(line,shot,identities)[0],
                         'OFFSCREEN(CHR_A) and OFFSCREEN(CHR_B) have already left the frame.')
        for value in ('BIND_A and BIND_B leave the frame.', 'BIND_A and BIND_C have left the frame.',
                      'BIND_A and BIND_B have left the frame but a hand remains visible.',
                      'BIND_A and BIND_B are leaving the frame.',"BIND_A’s hand reaches into the frame."):
            self.assertEqual(sp._normalize_nonvisual(value,shot,identities),(value,[]))
        shot['visible_characters']=[{'binding_ref':'BIND_A'}]
        self.assertEqual(sp._normalize_nonvisual(line,shot,identities),(line,[]))

    def test_unrelated_or_running_jobs_cannot_activate(self):
        for kind,status,pid in (('storyboard','FAILED','p'),('video_prompts','RUNNING','p'),('video_prompts','FAILED','q')):
            job={'kind':kind,'status':status,'project_id':pid}
            auto=SimpleNamespace(store=SimpleNamespace(state={'jobs':{'id':job}}))
            self.assertFalse(ta._recheck_stopped_prompts(auto,{}, {'id':'p','draft':{'confirmed':True}}, ['id']))

    def test_borrowed_layer_is_not_an_entry(self):
        shot={'director_plan':'BIND_A在左，肩披大衣。','visible_characters':[{'binding_ref':'BIND_A'}]}
        ids={'BIND_A':'CHR_1','BIND_B':'CHR_2'}
        raw='BIND_A stands with BIND_B’s overcoat still draped over her shoulders.'
        self.assertEqual(sp._normalize_nonvisual(raw,shot,ids), (raw.replace('BIND_B’s','the'),['BIND_B']))
        for line in (raw.replace('BIND_B','BIND_C'),raw.replace('overcoat','cloak'),
                     raw.replace('BIND_B','BIND_A'), 'BIND_B drapes the coat over BIND_A’s shoulders.'):
            self.assertEqual(sp._normalize_nonvisual(line,shot,ids),(line,[]))
        shot['director_plan']+='BIND_B站在她身旁。'
        self.assertEqual(sp._normalize_nonvisual(raw,shot,ids),(raw,[]))

    def test_localized_retry_message(self):
        info={'stage':'video_prompts','batch_policy':ta.POLICY}
        j={'kind':'video_prompts','episode_id':'EP003','batch_retry_of':'parent',
           'stage':'response_format','status':'FAILED','raw':'saved','segment_ids':['SEG0002'],
           'expansion_repair_source_id':'parent','expansion_coverage':{'missing_segment_ids':['SEG0002']}}
        text=ta.stop_notice(info,[j])
        self.assertIn('SEG0002',text)
        self.assertNotIn('整批重发',text)
