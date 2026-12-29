"""Regression cases for per-subject visual corrections and non-recorded dialogue."""
import copy
import json
import unittest

from backend import video_model_prompt as render
from backend.directing_rules import SPEECH_CADENCE
from backend.speaker_voice_gender import for_submission
from backend.video_six_fields import refresh_sound_rules, speech_cadence


def cast(*looks, gender='unknown', stage='unknown', recording=False, evidence=''):
    assets = {'P': {'asset_type': 'CHARACTER', 'name': '医师'}}
    for i, facts in enumerate(looks):
        asset = dict(facts)
        assets[str(i)] = {'asset_type': 'LOOK', 'parent_asset_id': asset.pop('owner', 'P'), 'definition': asset}
    voice = {'speaker_ref': 'P', 'turn_ref': 'T', 'gender': gender, 'stage_id': stage,
             'evidence_ref': evidence}
    line = {'speaker_ref': 'P', 'turn_ref': 'T', 'voice_mode': 'internal'}
    return for_submission({}, assets, [line], [voice], [{'speaker_ref':'P'}] if recording else [])[0]


class PresentationRules(unittest.TestCase):
    def test_synthetic_only_and_age_does_not_select_a_new_recording(self):
        facts = {'gender':'男', 'visual_age':68}
        filled = cast(facts)
        self.assertEqual((filled['gender'], filled['synthesis_stage'], filled['stage_id']),
                         ('male', 'elder', 'unknown'))
        self.assertEqual(cast(facts, gender='female', stage='child')['gender'], 'female')
        self.assertNotIn('synthesis_stage', cast(facts, stage='child'))
        self.assertEqual(cast(facts, recording=True), cast())

    def test_cannot_borrow_a_listeners_or_crowds_voice(self):
        self.assertEqual(cast({'gender':'女','owner':'Q'}, {'gender':'男','fixed_group':True}), cast())
        self.assertEqual(cast({'description':'破旧工服，旁边是一位成年男性。'}), cast())
        self.assertEqual(cast({'description':'成年女性，短发。'})['gender'], 'female')
        self.assertEqual(cast({'description':'成年女性，短发。'})['synthesis_stage'], 'adult')
        self.assertEqual(cast({'description':'Elderly man, grey hair.'})['synthesis_stage'], 'elder')
        self.assertEqual(cast({'gender':'女'},{'gender':'男'}), cast())
        a,b={'age_stage':'adult'},{'age_stage':'child'}
        self.assertNotIn('synthesis_stage', cast(a,b))
        self.assertEqual(cast(a,b,evidence='1')['synthesis_stage'],'child')

    def test_recording_and_visual_only_ignore_casting(self):
        project={'video_reference_directions':{'voices':{'P':{'gender':'female'}}}}
        voice={'speaker_ref':'P','turn_ref':'T','stage_id':'adult','gender':'unknown'}
        for audio,delivery in (([{'speaker_ref':'P','stage_id':'adult'}],'source'),([], 'visual_only')):
            self.assertIs(for_submission(project,{},[dict(voice,delivery=delivery)],[voice],audio)[0],voice)

    def test_quiet_default_and_explicit_action(self):
        wire={'dialogue':[{'text':'go'}], 'segment':{}}
        self.assertNotIn('breath', ' '.join(speech_cadence(wire)))
        old=SPEECH_CADENCE.replace('short, quiet turn-taking pauses','brief breaths and turn-taking beats')
        action='Execution: The runner gasps once.'
        line='<d>'+old+'</d>'
        text='\n'.join((old,action,line))
        self.assertEqual(refresh_sound_rules(text), '\n'.join((SPEECH_CADENCE,action,line)))
        self.assertEqual(refresh_sound_rules(action), action)

    def test_old_queue_refresh_is_idempotent(self):
        old=SPEECH_CADENCE.replace('short, quiet turn-taking pauses','brief breaths and turn-taking beats')
        sound='Play each scripted breath, cry or action sound once, in the shot where it occurs. Across cuts, carry only sound that is still continuing.'
        prompt='detailed_description:\n'+old+'\n<d>Catch your breath.</d>\noverall_soundscape:\n'+sound
        request={'prompt':prompt,'prompt_assembly':{'raw_prompt':json.dumps({'dialogue':[{'text':'Hi'}]}),
            'final_fields':{'detailed_description':old, 'overall_soundscape':sound},'model_language_policy':True}}
        render.apply_queued_speech_cadence(request)
        once=copy.deepcopy(request)
        render.apply_queued_speech_cadence(request)
        self.assertEqual(request,once)
        self.assertNotIn('brief breaths',request['prompt'])
        self.assertNotIn('Play each scripted',request['prompt'])
        self.assertIn('Catch your breath.',request['prompt'])
        self.assertEqual(request['prompt'].count(SPEECH_CADENCE),1)

    def wardrobe(self, appearance='A', digest='abc', owner='P', visible=True, duty=False):
        wire={'image_directory':[{'asset_id':appearance,'parent_character_id':'P','asset_type':'LOOK',
                  'tag':'<Picture 2>','matching_binding_refs':['v'],'candidate_id':'saved'}],
              'execution_instructions':['base']}
        if duty:
            wire['navy_wardrobe_shots']={'1':['v']}
        project={'video_reference_directions':{'looks':{'A':{'person_ref':'P','sha256':'abc',
                 'direction':'Add a removable apron.'}}}}
        refs=[{'candidate_id':'saved','asset_id':appearance,'sha256':digest}]
        visible_rows=[{'binding_ref':'v','look_ref':appearance,'person_ref':owner}] if visible else []
        render.attach_costume_directions(wire, project, refs, visible_rows)
        return wire

    def test_image_owner_look_and_visibility_all_required(self):
        for params in ({'appearance':'B'}, {'digest':'new'}, {'owner':'Q'}, {'visible':False},{'duty':True}):
            self.assertNotIn('costume_directions',self.wardrobe(**params))

    def test_visual_delta_keeps_ordinal_and_does_not_rewrite_action(self):
        text=('<Subject 1> is the scene in <Picture 1>.\n'
              '<Subject 2> is the character or group in <Picture 2>; preserve its identity and base outfit.\n'
              'summary:\nExecution: The apron stays on the floor.\n<d>Stay.</d>')
        final=render._costume_subjects(text,self.wardrobe())
        self.assertEqual(final.count('Add a removable apron.'),1)
        self.assertIn('in <Picture 2>',final)
        self.assertTrue(final.endswith(text[text.index('summary:'):]))
        self.assertEqual(final,render._costume_subjects(final,self.wardrobe()))

