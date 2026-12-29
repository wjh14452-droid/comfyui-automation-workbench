"""The location-audio lab keeps actions, sound sources and line owners separate."""
import unittest

from backend import shot_sound_rules as sound, video_constraints as constraints
from backend.video_six_fields import (compile_fields, compile_manual_prompt, render_fields,
                                      refresh_sound_rules, SILENT_SHOT)


def scene():
    directions = (
        'Day, the hand lifts the cup. Location sound: ambience only.',
        'Day, the cup touches the table. Location sound: one ceramic tap.',
        'Day, focus moves to a phone. Location sound: ambience only.',
    )
    shots = [dict(start=i*3, end=i*3+3, director_plan=text.partition(' Location sound:')[0],
                  video_direction=text, visible_characters=[], dialogue=[])
             for i, text in enumerate(directions)]
    return dict(segment=dict(shots=shots,video_prompt_fields={
        'response_contract':'R52_VIDEO_PROMPT_RESPONSE_V3',
        'overall_soundscape':'Quiet air in the room.'}), dialogue=[])


class LocationSound(unittest.TestCase):
    def test_event_occurs_in_one_shot_and_not_as_an_ambient_loop(self):
        f=compile_fields(scene())
        shots=f['detailed_description'].split('[Shot ')[1:]
        self.assertEqual([s.count('one ceramic tap') for s in shots],[0,1,0])
        self.assertNotIn('tap',f['overall_soundscape'])
        self.assertEqual(f['non_diegetic_music'],'N/A')
        self.assertEqual(render_fields(f).count(constraints.MUSIC),1)
        self.assertEqual(render_fields(f).count(sound.NONVERBAL),1)
        for s in shots:
            self.assertIn(SILENT_SHOT,s)
            self.assertNotIn('assigned voice',s)
            self.assertEqual(s.count('Location sound:'),1)
        self.assertIn('Location sound: natural ambience only.',shots[-1])

    def test_older_shot_is_not_required_to_have_an_extra_field(self):
        w=scene()
        w['segment']['shots'][0]['video_direction']='Day, the cup lifts with a soft scrape.'
        d=compile_fields(w)['detailed_description']
        self.assertEqual(d.count('a soft scrape'),1)
        self.assertIn('the physical sounds of the stated actions only.',d)

    def test_dialogue_and_reference_not_reassigned_to_a_quiet_cut(self):
        w=scene()
        w.update(dialogue_language='en',speaker_directory=[dict(speaker_ref='a',name='Sam')],
                 dialogue_voice_directory=[dict(speaker_ref='a',turn_ref='t',stage_id='adult')],
                 audio_directory=[dict(speaker_ref='a',stage_id='adult',tag='Audio 1')])
        text='I said no music.'
        w['dialogue']=[dict(turn_ref='t',speaker_ref='a',text=text,voice_mode='spoken',
                            start=0,end=2,part_start=0,part_end=len(text),delivery='off_screen')]
        w['segment']['shots'][0]['dialogue']=[dict(turn_ref='t',part_start=0,part_end=len(text))]
        f=compile_fields(w)
        shots=f['detailed_description'].split('[Shot ')[1:]
        self.assertEqual([s.count('assigned voice') for s in shots],[1,0,0])
        self.assertIn('<Audio 1>',shots[0])
        self.assertIn(sound.EXECUTION, f['overall_soundscape'])
        self.assertEqual(render_fields(f).count(text),1)
        self.assertNotIn(SILENT_SHOT,shots[0])

    def test_old_manual_text_upgrade_is_exact_and_repeatable(self):
        for original in [constraints.PREVIOUS_MUSIC,sound.PREVIOUS_EXECUTION]:
            row='<d>'+original+'</d>'
            refreshed=refresh_sound_rules(original+'\n'+row)
            self.assertEqual(refresh_sound_rules(refreshed),refreshed)
            self.assertIn(row,refreshed)
            self.assertNotEqual(refreshed.splitlines()[0],original)

    def test_manual_change_of_cut_keeps_one_copy_of_each_sound(self):
        w=scene()
        speech={}
        f=compile_fields(w,speech)
        edit=render_fields(f).replace('00:03.000','00:02.500')
        final=compile_manual_prompt(edit,w,f,speech)
        self.assertIn('00:02.500',final)
        self.assertEqual(final.count('Location sound:'),3)
        self.assertEqual(final.count('one ceramic tap'),1)
        self.assertEqual(final.count(constraints.MUSIC),1)
        self.assertEqual(final.count(sound.NONVERBAL),1)

    def test_literal_text_cannot_become_a_sound_cue(self):
        for s in ['Day, a card reads "Location sound: a bell."',
                  'Location sound: room tone.', 'Day. Location sound: <d>Extra line.</d>']:
            self.assertEqual(sound.split_execution(s),(s,''))
