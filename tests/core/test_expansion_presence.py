import unittest

from backend import dialogue_boundaries as boundaries
from backend import storyboard_expansion as expansion
from backend.video_six_fields import compile_fields, render_fields, segment_constraints


class ExpansionPresenceTests(unittest.TestCase):
    def setUp(self):
        self.shot={'director_plan':'夜晚 BIND_A 面对画外。','visible_characters':[{'binding_ref':'BIND_A'}]}
        self.identities={'BIND_A':'CHR_A','BIND_B':'CHR_B'}

    def check(self, direction):
        direction, _ = expansion._normalize_nonvisual(direction,self.shot,self.identities)
        return direction, expansion.validate_translation(direction,self.shot)

    def test_mention_audio_and_gaze_do_not_select_an_image(self):
        for tail in ("mentions BIND_B.", "looks toward BIND_B.", "listens. BIND_B is no longer in frame.",
                     "listens as BIND_B's voice continues from offscreen."):
            with self.subTest(tail=tail):
                direction, errors=self.check('BIND_A '+tail)
                self.assertNotIn('BIND_B',direction)
                self.assertEqual(errors,[])

    def test_required_marker_is_preserved(self):
        self.shot['director_plan']+=' OFFSCREEN(CHR_B)'
        direction,errors=self.check('BIND_A looks toward BIND_B.')
        self.assertIn('OFFSCREEN(CHR_B)',direction)
        self.assertEqual(errors,[])

    def test_genuine_presence_and_unissued_refs_still_fail(self):
        for direction in ["BIND_A sees BIND_B crouching.", "BIND_A looks at BIND_B, whose hand is visible.",
                          "BIND_A listens. BIND_B is offscreen except for her hand.",
                          "BIND_A mentions BIND_NEW.", "BIND_A mentions BIND_B. BIND_B then walks into frame.",
                          "BIND_A is outside the frame."]:
            with self.subTest(direction=direction):
                self.assertIn('TRANSLATION_BINDING_SCOPE',self.check(direction)[1])

    def test_optional_note_does_not_create_missing_segment(self):
        snapshot={'storyboards':{'E':{'technical':{'segments':[{'segment_id':'S','shots':[self.shot]}]}}}}
        row={'segment_id':'S','shots':{'1':'BIND_A walks.'},'summary':'Add background music.','overall_soundscape':'N/A'}
        for summary in ['Add background music.', '<d>Invented line.</d>', '', 'BIND_NEW waits.']:
            row['summary']=summary
            result=expansion.parse({'episode_id':'E','segments':[row]},'E',['S'],snapshot,response_contract=expansion.TRANSLATED_RESPONSE_CONTRACT)
            self.assertEqual(result['missing_segment_ids'],[])
            cov={'applied_segment_ids':['S'],'requested_segment_ids':['S'],'issues':result['issues']}
            expansion.separate_notes(cov)
            self.assertTrue(cov['complete'])
            self.assertFalse(cov['issues'])
            self.assertTrue(cov['warnings'])
            self.assertNotEqual(result['segments']['S']['summary'],summary)
        row['shots']={}
        result=expansion.parse({'episode_id':'E','segments':[row]},'E',['S'],snapshot,response_contract=expansion.TRANSLATED_RESPONSE_CONTRACT)
        self.assertEqual(result['missing_segment_ids'],['S'])
        for change in [{'stale_segment_ids':['S']},{'stream_incomplete':True},{'applied_segment_ids':[]}]:
            self.assertFalse(expansion.coverage_status({**cov,**change}))

    def test_same_time_camera_movement(self):
        self.assertTrue(expansion._summary_matches_locked_time('Night scene, moving from the photograph to her face.',[self.shot]))
        self.assertFalse(expansion._summary_matches_locked_time('Night scene, changing to daylight.',[self.shot]))

    def test_short_subject_stays_with_its_predicate(self):
        text="He stops. But Giselle doesn't want to leave."
        turn={'turn_ref':'T','text':text}
        payload={'required_dialogue':[turn]}
        boundaries.prepare(payload)
        pos=text.index("doesn't")
        self.assertNotIn(pos,turn['safe_split_offsets'])
        self.assertIn(text.index('But'),turn['safe_split_offsets'])
        candidate={'segments':[{'shots':[{'dialogue':[{'turn_ref':'T','part_start':pos}]}]}]}
        self.assertEqual(boundaries.issues(candidate,payload)[0]['code'],'DIALOGUE_SUBJECT_BOUNDARY')
        self.assertEqual(boundaries.issues(candidate,{**payload,'dialogue_boundary_policy':boundaries.PUNCTUATION_POLICY}),[])

    def test_only_relevant_rules_in_single_shot(self):
        rules='\n'.join(segment_constraints({'segment':{'shots':[{'director_plan':'She gives him a guarded look.'}]},
                                            'dialogue':[{'text':'Tell me.'}]}))
        for irrelevant in ['internal voice', 'off-screen', 'across cuts','direct cuts','uniform','holographic','another room']:
            self.assertNotIn(irrelevant,rules)
        self.assertIn('single shot continuous',rules)
