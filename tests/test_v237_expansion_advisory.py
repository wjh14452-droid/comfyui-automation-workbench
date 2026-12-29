import copy
import unittest
from unittest.mock import patch

from backend import storyboard_expansion as expansion
from backend import native
from backend.storyboard_repair import attach_initial_pacing


class ExpansionAdvisoryTests(unittest.TestCase):
    def setUp(self):
        self.context={'segment_id':'SEG0001','plan':{'shots':[{'start':0,'end':10,
            'director_plan':'甲说话，乙闭口反应。','dialogue':[{'turn_ref':'T1','part_start':0,
                'part_end':12,'delivery':'source','voice_stage':'adult','addressee_ref':'B'}]}]},
            'dialogue':[{'turn_ref':'T1','text':'请把原话说完，不要删改。','speaker_ref':'A',
                         'voice_mode':'internal','pause_candidate_offsets':[7]}],
            'assets':[], 'bindings':[], 'previous_end_state':None}

    def legacy_digest(self,context):
        return native.digest({'contract':expansion.EXPANSION_CONTRACT+'_DIALOGUE_RECIPIENT_V1','context':context})

    def test_canonical_hash_equals_exact_pre_v236_digest(self):
        clean=copy.deepcopy(self.context)
        clean['dialogue'][0].pop('pause_candidate_offsets')
        expected=self.legacy_digest(clean)
        advisory=copy.deepcopy(self.context)
        attach_initial_pacing({'payload':{'required_dialogue':advisory['dialogue']},'system':''})
        self.assertEqual(expansion.context_fingerprint(advisory),expected)
        advisory['dialogue'][0]['audible_seconds_floor']=999
        self.assertEqual(expansion.context_fingerprint(advisory),expected)
        self.assertEqual(expansion.context_fingerprint(self.context),expected)

    def test_each_exact_v236_and_pause_signature_remains_accepted(self):
        for pause in (False,True):
            old=copy.deepcopy(self.context)
            if not pause:old['dialogue'][0].pop('pause_candidate_offsets')
            attach_initial_pacing({'payload':{'required_dialogue':old['dialogue']},'system':''})
            stamp=self.legacy_digest(old)
            self.assertEqual(expansion.context_fingerprint(self.context,include_pause_hints=pause,
                                                          include_speech_hints=True),stamp)
            self.assertIn(stamp,expansion._context_fingerprints(self.context))

    def test_real_source_voice_recipient_and_cut_changes_invalidate_all_encodings(self):
        historical=expansion._context_fingerprints(self.context)
        mutations=(lambda c:c['dialogue'][0].update(text='原话已变化。'),
                   lambda c:c['dialogue'][0].update(speaker_ref='C'),
                   lambda c:c['dialogue'][0].update(voice_mode='off_screen'),
                   lambda c:c['plan']['shots'][0]['dialogue'][0].update(voice_stage='child'),
                   lambda c:c['plan']['shots'][0]['dialogue'][0].update(addressee_ref='C'),
                   lambda c:c['plan']['shots'][0].update(end=9.5),
                   lambda c:c.update(assets=[{'asset_id':'LOOK_NEW'}]))
        for mutate in mutations:
            changed=copy.deepcopy(self.context);mutate(changed)
            self.assertTrue(historical.isdisjoint(expansion._context_fingerprints(changed)))

    def test_saved_signature_preserved_only_for_exact_content(self):
        project={'storyboards':{'EP001':{'prompt_expansion':{'SEG0001':{}}}}}
        for stamp in expansion._context_fingerprints(self.context):
            project['storyboards']['EP001']['prompt_expansion']['SEG0001']['input_sha256']=stamp
            with patch.object(expansion,'segment_context',return_value=self.context):
                self.assertEqual(expansion.segment_fingerprint(project,'EP001','SEG0001'),stamp)
            changed=copy.deepcopy(self.context);changed['plan']['shots'][0]['director_plan']='真实动作修改。'
            with patch.object(expansion,'segment_context',return_value=changed):
                self.assertNotEqual(expansion.segment_fingerprint(project,'EP001','SEG0001'),stamp)

    def test_inflight_v236_output_applies_exact_issued_hash_but_rejects_content_edits(self):
        stamp=expansion.context_fingerprint(self.context,include_speech_hints=True)
        job={'id':'J','episode_id':'EP001','expansion_input_sha256':{'SEG0001':stamp}}
        parsed={'segments':{'SEG0001':{'shots':[]}}}
        project={'storyboards':{'EP001':{'contract':expansion.PLAN_CONTRACT}}}
        with patch.object(expansion,'plan_current',return_value=True), \
             patch.object(native,'storyboard_request',return_value={'payload':{}}), \
             patch.object(expansion,'segment_context',return_value=self.context):
            self.assertEqual(expansion.apply(project,job,parsed),['SEG0001'])
        saved=project['storyboards']['EP001']['prompt_expansion']['SEG0001']
        self.assertEqual(saved['input_sha256'],stamp)
        changed=copy.deepcopy(self.context)
        changed['dialogue'][0]['text']='实际原话被改动了。'
        with patch.object(expansion,'plan_current',return_value=True), \
             patch.object(native,'storyboard_request',return_value={'payload':{}}), \
             patch.object(expansion,'segment_context',return_value=changed):
            self.assertEqual(expansion.apply(project,job,parsed),[])
        self.assertEqual(project['storyboards']['EP001']['prompt_expansion']['SEG0001'],saved)


if __name__=='__main__':unittest.main()
