"""Regression checks for scoped wardrobe and synchronized sound at the send boundary."""
import copy
import json
import unittest
from backend import video_model_prompt as vm, uniform_visual_rules as un, shot_sound_rules as sound
from backend.video_six_fields import SILENT_SHOT, refresh_sound_rules


def background(action, source, mode="modern"):
    wire = dict(local_attire_shots={"1": {mode: []}}, source_actions={"1": [source]},
                segment={"shots": [{"video_direction": action}]})
    return "[Shot 1]\nExecution: "+action+"\n"+un.world_shot_instructions({mode: []}, {})[0], wire


class AttireAndSound(unittest.TestCase):
    def test_guard_and_listener_do_not_share_a_uniform(self):
        text, wire = background("Two private bodyguards stand by the door.", "两名私人保镖守在门边。")
        clean = vm._duty_visuals(text, wire)
        self.assertIn("plain black civilian jackets",clean)
        self.assertEqual(vm._duty_visuals(clean,wire),clean)
        for move in ("An off-screen guard waits.", "Two police officers arrive.",
                     "A customer asks for bodyguards.", 'A card reads "Two private bodyguards stand here."'):
            text, wire = background(move,"只听到保镖的声音。")
            self.assertEqual(vm._duty_visuals(text,wire),text)

    def test_respect_story_world_and_disguise(self):
        for mode in ("period","court","fantasy","source","disguise"):
            text, wire = background("The private bodyguards arrive.", "一队护卫进入大殿。", mode)
            self.assertEqual(vm._duty_visuals(text,wire),text)
        text,wire=background("Private bodyguards in black caps stand by the staircase.", "戴帽的保镖站在楼梯旁。")
        self.assertNotIn('bareheaded',vm._duty_visuals(text,wire).lower())

    def test_text_only_follows_the_same_person_and_clothing(self):
        desc='Private bodyguards in charcoal jackets and dark trousers.'
        wire=dict(local_attire_shots={'1':{'modern':['B1','B2']}},
                  image_directory=[dict(matching_binding_refs=[]) for _ in range(6)],
                  text_only_people=[dict(person_ref='A',look_ref='L',text_description=desc)],
                  visual_binding_directory=[dict(binding_ref='B1',person_ref='A',look_ref='L',name='私人保镖'),
                                            dict(binding_ref='B2',person_ref='P',look_ref='K',name='police officer')],
                  segment=dict(shots=[dict(visible_characters=[dict(binding_ref='B1'),dict(binding_ref='B2')])]))
        text='<Subject 7> is a visible person without an image reference. '+desc
        result=un.private_text_wardrobe(text,wire)
        self.assertIn('Private civilian protection staff.',result)
        self.assertIn('charcoal jackets',result)
        self.assertEqual(un.private_text_wardrobe(result,wire),result)
        changed=text.replace(desc,'Man in a light shirt.')
        self.assertEqual(un.private_text_wardrobe(changed,wire),changed)
        wire['image_directory'][1]['matching_binding_refs']=['B1']
        self.assertEqual(un.private_text_wardrobe(text,wire),text)

    def test_one_time_queue_upgrade_respects_cut_and_original_words(self):
        line='<Subject 1> (S1) says: <d>[English] Do you hear music?</d>.'
        details='[Shot 1]\n'+line+'\n[Shot 2] At 00:02.000,\nExecution: The listener waits.\n[Shot 3] At 00:05.000,\n'+SILENT_SHOT
        wire=dict(dialogue=[dict(start=0,end=3,text='Do you hear music?')],
                  segment=dict(shots=[dict(start=0,end=2),dict(start=2,end=5),dict(start=5,end=10)]))
        r=dict(prompt='detailed_description:\n'+details+'\noverall_soundscape:\n'+sound.PREVIOUS_EXECUTION,
               prompt_assembly=dict(model_language_policy='p',raw_prompt=json.dumps(wire),
                   final_fields=dict(detailed_description=details,overall_soundscape=sound.PREVIOUS_EXECUTION)))
        vm.apply_queued_speech_cadence(r)
        self.assertEqual(r['prompt'].count('Location sound:'),3)
        self.assertEqual(r['prompt'].count('assigned voice track'),2)
        self.assertIn(line,r['prompt'])
        self.assertIn(sound.EXECUTION,r['prompt'])
        self.assertIn(r['prompt_assembly']['final_fields']['detailed_description'],r['prompt'])
        first=copy.deepcopy(r)
        vm.apply_queued_speech_cadence(r)
        self.assertEqual(first,r)

    def test_no_voice_and_no_ambient_speech_loop(self):
        wire=dict(source_actions={'1':['有人低声交谈。'],'2':['顾客端起杯子。']},
                  segment=dict(shots=[{},{}],video_prompt_fields=dict(overall_soundscape="Faint chatter and glass clinks.")))
        original,bed,cues=sound.location_mix(wire)
        self.assertIn('chatter',original)
        self.assertEqual(bed,'Glass clinks.')
        self.assertEqual(list(cues),[1])
        self.assertNotIn('voice',refresh_sound_rules(sound.PREVIOUS_EXECUTION,wire))
        self.assertFalse(sound.scoped_cue('Swelling music.',[]))
        txt='Day. The sign reads "Warning. Location sound: a bell."'
        self.assertEqual(sound.split_execution(txt),(txt,''))

    def test_manual_ambience_and_handwritten_foley_are_untouched(self):
        wire=dict(source_actions={'1':['房间里很安静。']},segment=dict(shots=[{}],
                  video_prompt_fields=dict(overall_soundscape='Loud conversation and music.')))
        text='[Shot 1]\nLocation sound: one click.\noverall_soundscape:\nWind and rain.'
        self.assertEqual(vm._pending_location_sound(text,wire,sound.location_mix(wire)),text)
