import json
import unittest
from unittest.mock import patch
from backend import storyboard_expansion as expansion
from backend.video_six_fields import compile_fields, compile_manual_prompt, render_fields


class CompactVideoContractTests(unittest.TestCase):
    def test_text_only_background_keeps_scene_and_speaker_voice(self):
        line={'turn_ref':'T','speaker_ref':'H','text':'Wait here.','start':0,'end':4,'voice_mode':'spoken'}
        wire={'segment':{'shots':[{'start':0,'end':5,'director_plan':'B1 speaks while B2 listens; LOC is the room.','visible_characters':[{'binding_ref':'B1'},{'binding_ref':'B2'}],'scene_ref':'LOC','dialogue':[{'turn_ref':'T'}]}, {'start':5,'end':10,'director_plan':'B3 arrives at LOC.','visible_characters':[{'binding_ref':'B3'}],'scene_ref':'LOC','dialogue':[]}]},
              'dialogue':[line],'visual_binding_directory':[{'binding_ref':'B1','person_ref':'H','look_ref':'LH'},{'binding_ref':'B2','person_ref':'L','look_ref':'LL'},{'binding_ref':'B3','person_ref':'BG','look_ref':None}],
              'image_directory':[{'asset_id':'LH','asset_type':'LOOK','tag':'<Picture 1>','matching_binding_refs':['B1']},{'asset_id':'LL','asset_type':'LOOK','tag':'<Picture 2>','matching_binding_refs':['B2']},{'asset_id':'LOC','asset_type':'LOCATION','tag':'<Picture 3>'}],
              'text_only_people':[{'person_ref':'BG','look_ref':None,'text_description':'An unnamed household visitor; do not invent a fixed number.'}],
              'person_directory':[{'person_ref':'H','name':'Speaker'},{'person_ref':'L','name':'Listener'},{'person_ref':'BG','name':'Household visitor'}],
              'speaker_directory':[{'speaker_ref':'H','name':'Speaker'}],
              'dialogue_voice_directory':[{'turn_ref':'T','speaker_ref':'H','stage_id':'adult','gender':'female'}],
              'audio_directory':[{'speaker_ref':'H','stage_id':'adult','tag':'Audio 1'}]}
        shot_speech={}
        fields=compile_fields(wire,shot_speech)
        text=render_fields(fields)
        self.assertIn('a visible person without an image reference',text);self.assertIn('An unnamed household visitor',text);self.assertNotIn('Household visitor',text);self.assertIn('<Picture 3>',text)
        line='<Subject 1> (S1) says, using the accent and voice timbre referenced from <Audio 1>: <d>[English] Wait here.</d>'
        self.assertIn(line,text)
        self.assertIn('<Audio 1> is the accent and voice timbre reference for <Subject 1> (S1).',text)
        self.assertIn('During this line, <Subject 2> react with lips closed; every other visible person also stays silent and never lip-syncs the speaker.',text)
        self.assertIn('Only a specific source-required nonverbal mouth action may open the mouth; never turn it into speech or lip-sync.',text)
        self.assertNotIn('B3',text);self.assertNotIn('BG',text)
        manual=compile_manual_prompt(
            '<Audio 2> is the voice-timbre reference for <Subject 1> (S1).\n'
            '[Shot 1]\nAt 00:00.000–00:04.000, '+line.replace('accent and voice timbre','accent, voice timbre and delivery')+'. The lamp sways.',
            wire, fields, shot_speech)
        self.assertIn('The lamp sways.',manual)
        self.assertEqual(manual.count(line),1)
        self.assertNotIn('<Audio 2>',manual)
    def test_frozen_audio_reference_prose_does_not_modify_the_dialogue(self):
        from backend.prompt_compaction import refresh_reference_voice_prose
        old_rule = ('Speak only the dialogue specified for each shot. '
                    'Do not reproduce the recording’s words or background sound.')
        line = '<d>[English] ' + old_rule + '</d>'
        text = ('<Audio 1> is the accent, voice timbre and delivery reference for <Subject 1> (S1). '
                + old_rule + '\n<Subject 1> (S1) says, using the accent, voice timbre and delivery '
                'referenced from <Audio 1>: ' + line)
        new = refresh_reference_voice_prose(text)
        self.assertIn('<Audio 1> is the accent and voice timbre reference for <Subject 1> (S1).', new)
        self.assertIn('using the accent and voice timbre referenced from <Audio 1>: ' + line, new)
        self.assertEqual(new.count(old_rule), 1)
        self.assertEqual(refresh_reference_voice_prose(new), new)

    def test_q_and_human_audio_ownership_survives_listener_and_empty_cuts(self):
        from backend.video_constraints import SPEECH_OWNERSHIP
        lines=[{'turn_ref':'TQ','speaker_ref':'Q','text':'Wait here.','start':0,'end':3,'voice_mode':'spoken','delivery':'off_screen'},
               {'turn_ref':'TH','speaker_ref':'H','text':'All right.','start':3,'end':6,'voice_mode':'spoken'},
               {'turn_ref':'TQ2','speaker_ref':'Q','text':'I will return.','start':6,'end':9,'voice_mode':'internal'}]
        wire={'segment':{'shots':[{'start':i*3,'end':i*3+3,'director_plan':plan,'dialogue':[{'turn_ref':line['turn_ref']}]} for i,(line,plan) in enumerate(zip(lines,['Human listens silently.','Human answers.','Empty room.']))]},
              'dialogue':lines,'speaker_directory':[{'speaker_ref':'Q','name':'Q版甲'},{'speaker_ref':'H','name':'甲'}],
              'dialogue_voice_directory':[{'turn_ref':line['turn_ref'],'speaker_ref':line['speaker_ref'],'stage_id':'adult','gender':'male'} for line in lines],
              'audio_directory':[{'speaker_ref':'H','stage_id':'adult','tag':'Audio 1'},{'speaker_ref':'Q','stage_id':'adult','tag':'Audio 2'}]}
        text=render_fields(compile_fields(wire))
        self.assertNotIn(SPEECH_OWNERSHIP,text);self.assertIn('as an internal voice',text)
        self.assertIn('referenced from <Audio 2>: <d>[English] Wait here.</d>',text)
        self.assertIn('referenced from <Audio 1>: <d>[English] All right.</d>',text)
        self.assertIn('referenced from <Audio 2>: <d>[English] I will return.</d>',text)
        wire['audio_directory']=wire['audio_directory'][:1]
        text=render_fields(compile_fields(wire))
        self.assertIn('<d>[English] Wait here.</d>. Voice: generate a voice for this speaker (adult, male)',text)
        self.assertNotIn('referenced from <Audio 1>: <d>[English] Wait here.</d>',text)
        self.assertNotIn('<Audio 2>',text)
        wire['dialogue_voice_directory'][0]['speaker_ref']='H'
        with self.assertRaisesRegex(ValueError,'voice identity differs'):compile_fields(wire)

    def setUp(self):
        self.snapshot = {'storyboards': {'EP001': {'technical': {'segments': [
            {'segment_id': 'S1', 'segment': {'shots': [{'director_plan': '中文锁定动作'}]}}]}}}}
        self.row = {'segment_id': 'S1', 'shots': [{'shot_index': 1, 'video_direction': 'At night Alice opens the door, camera tracks left.'}],
                    'summary': '[reference generation] Alice opens the door.', 'overall_soundscape': 'Door creaks.'}

    def test_contracts_are_not_interchangeable_and_interrupted_stream(self):
        obj = {'episode_id': 'EP001', 'segments': [self.row]}
        args = ('EP001', ['S1'], self.snapshot)
        self.assertEqual(expansion.parse(obj, *args)['missing_segment_ids'], ['S1'])
        result = expansion.parse(obj, *args, response_contract=expansion.RESPONSE_CONTRACT)
        self.assertEqual(result['segments']['S1']['response_contract'], expansion.RESPONSE_CONTRACT)
        old = {**self.row, 'retention_analysis': 'Preserved.'}
        self.assertIn('S1', expansion.parse({'episode_id': 'EP001', 'segments': [old]}, *args)['segments'])
        self.assertEqual(expansion.parse({'episode_id': 'EP001', 'segments': [old]}, *args, response_contract=expansion.RESPONSE_CONTRACT)['missing_segment_ids'], ['S1'])
        raw = '{"episode_id":"EP001","segments":[' + json.dumps(self.row) + ','
        self.assertIn('S1', expansion.parse_incomplete_stream(raw, *args, response_contract=expansion.RESPONSE_CONTRACT)['segments'])

    def test_new_and_legacy_rendering(self):
        shot = {'start': 0, 'end': 3, 'shot_scale': 'close', 'director_plan': '夜间，Alice把信放在桌上，镜头左移。',
                'video_direction': 'She looks calm.', 'dialogue': []}
        segment = {'shots': [shot], 'video_prompt_fields': {'response_contract': expansion.RESPONSE_CONTRACT,
                   'summary': self.row['summary'], 'overall_soundscape': 'Door creaks.'}}
        fields = compile_fields({'segment': segment, 'dialogue': []})
        result = render_fields(fields)
        self.assertEqual(result.count('夜间，Alice把信放在桌上，镜头左移。'), 1)
        self.assertIn('retention_analysis:\nN/A', result)
        self.assertIn('[Shot 1]\n', result)
        for value in ('close', '夜间', '把信放在桌上', 'She looks calm.', 'Door creaks.'):
            self.assertIn(value, result)
        shot['video_direction'] = 'N/A'
        no_extra = render_fields(compile_fields({'segment': segment, 'dialogue': []}))
        self.assertEqual(no_extra.count('夜间，Alice把信放在桌上，镜头左移。'), 1)
        self.assertNotIn('Supplementary expression:', no_extra)
        segment['video_prompt_fields'] = {'retention_analysis': 'Preserved.'}
        legacy = render_fields(compile_fields({'segment': segment, 'dialogue': []}))
        self.assertIn('夜间，Alice把信放在桌上，镜头左移。', legacy)
        self.assertIn('retention_analysis:', legacy)

    def test_shared_context_round_trip_and_size(self):
        shared = {field: [{'binding_ref': 'B1', 'text': field + '完整事实' * 80}]
                  for field in expansion.SHARED_FIELDS}
        def context(project, episode, sid, payload):
            return {'segment_id': sid, 'plan': {'shots': []}, 'previous_end_state': None,
                    'assets': [], 'project_style': {'style': 'locked'}, **shared}
        with patch.object(expansion.native, 'storyboard_request', return_value={'payload': {}}), \
             patch.object(expansion, 'segment_context', side_effect=context), \
             patch.object(expansion.visual_style, 'snapshot', return_value={'style': 'locked'}):
            req = expansion.request({}, 'EP001', ['S1', 'S2', 'S3'])
        restored = expansion.request_contexts(req)
        for sid in ('S1', 'S2', 'S3'):
            self.assertEqual(restored[sid], context({}, 'EP001', sid, {}))
            self.assertEqual(expansion.native.digest({'contract': expansion.EXPANSION_CONTRACT, 'context': restored[sid]}),
                             expansion.native.digest({'contract': expansion.EXPANSION_CONTRACT, 'context': context({}, 'EP001', sid, {})}))
        old = {'payload': {'asset_directory': [], 'project_style': {'style': 'locked'},
                           'segments': [{**{k: v for k, v in context({}, 'EP001', sid, {}).items() if k not in ('assets', 'project_style')}, 'asset_ids': []}
                                        for sid in ('S1', 'S2', 'S3')]}}
        self.assertEqual(expansion.request_contexts(old), restored)
        self.assertLess(len(json.dumps(req['payload'], ensure_ascii=False)), len(json.dumps(old['payload'], ensure_ascii=False)))
        self.assertIn('resolve bindings_refs', req['system'])

    def test_shared_image_keeps_speaker_action_and_recipient_distinct(self):
        lines=[{'turn_ref':'T1','speaker_ref':'P1','text':'先走。','start':0,'end':2,'voice_mode':'spoken'},
               {'turn_ref':'T2','speaker_ref':'P1','text':'快点。','start':2,'end':4,'voice_mode':'spoken','delivery':'off_screen'},
               {'turn_ref':'T3','speaker_ref':'P2','text':'好。','start':4,'end':6,'voice_mode':'spoken'},
               {'turn_ref':'T4','speaker_ref':'P1','text':'走吧。','start':6,'end':8,'voice_mode':'spoken','delivery':'off_screen'}]
        shots=[{'start':0,'end':2,'director_plan':'B1 hands the letter to B2','visible_characters':[{'binding_ref':'B1'},{'binding_ref':'B2'}],'dialogue':[{'turn_ref':'T1'}]},
               {'start':2,'end':4,'director_plan':'B2 reacts silently','visible_characters':[{'binding_ref':'B2'}],'dialogue':[{'turn_ref':'T2'}]},
               {'start':4,'end':6,'director_plan':'B2 answers B1','visible_characters':[{'binding_ref':'B2'}],'dialogue':[{'turn_ref':'T3'}]},
               {'start':6,'end':10,'director_plan':'Empty room, no people','visible_characters':[],'dialogue':[{'turn_ref':'T4'}]}]
        wire={'segment':{'shots':shots,'end_state':{'lighting':'night, moonlight'},'video_prompt_fields':{'response_contract':expansion.RESPONSE_CONTRACT}},
              'dialogue':lines,'visual_binding_directory':[{'binding_ref':'B1','person_ref':'P1','look_ref':'G'},{'binding_ref':'B2','person_ref':'P2','look_ref':'G'}],
              'image_directory':[{'asset_type':'LOOK','name':'group','matching_binding_refs':['B1','B2']}],
              'person_directory':[{'person_ref':'P1','name':'Alex'},{'person_ref':'P2','name':'Alex'}],
              'speaker_directory':[{'speaker_ref':'P1','name':'Alex'},{'speaker_ref':'P2','name':'Alex'}]}
        text=compile_fields(wire)['detailed_description']
        self.assertIn('<Subject 2> hands the letter to <Subject 3>',text)
        self.assertIn('<Subject 2> (S1) says: <d>[Chinese] 先走。</d>',text)
        self.assertIn('<Subject 2> (S1) says from off-screen: <d>[Chinese] 快点。</d>',text)
        self.assertIn('<Subject 3> (S2) says: <d>[Chinese] 好。</d>',text)
        self.assertIn('Empty room, no people',text)
        self.assertIn('00:06.000–00:08.000, <Subject 2> (S1) says from off-screen',text)
        self.assertNotIn('<scenetrans>',text)
        self.assertIn('lighting: night, moonlight',text)
        self.assertIn('Preserve screen direction',text)
        self.assertIn('During this line, <Subject 3> react with lips closed',text)
