import unittest
from backend.video_six_fields import compile_fields, render_fields

class VideoSpeechPolicyTest(unittest.TestCase):
    def test_look_and_visual_audio(self):
        text='不要把这句重复读出来。'
        line={'turn_ref':'T','speaker_ref':'P','text':text,'start':0,'end':4,'delivery':'visual_and_audio','ambiguous_visual':True}
        wire={'segment':{'shots':[{'dialogue':[{'turn_ref':'T'}],'visible_characters':[{'binding_ref':'B'}]}]},
              'dialogue':[line], 'visual_binding_directory':[{'binding_ref':'B','person_ref':'P','look_ref':'L'}],
              'image_directory':[{'asset_id':'L','asset_type':'LOOK','name':'秘密造型名','tag':'<Picture 1>','matching_binding_refs':['B']}],
              'person_directory':[{'person_ref':'P','name':'小安'}], 'speaker_directory':[{'speaker_ref':'P','name':'小安'}]}
        result=render_fields(compile_fields(wire))
        self.assertNotIn('秘密造型名',result)
        self.assertEqual(result.count(text),1)
        self.assertEqual(result.count('<d>'), 1)
        self.assertEqual(result.count('</d>'), 1)
        self.assertIn('<Picture 1>',result)
        self.assertIn('<Subject 1>',result)
        self.assertIn('Speak only the words inside the dialogue tags',result)
        self.assertIn('excluding language markers such as [Chinese] and [English]',result)
        self.assertIn('watermarks',result)
        self.assertIn('physical in-scene',result)
        self.assertIn('says from off-screen',result)
        self.assertIn('every visible person keeps lips closed throughout the words; no visible lip-sync.',result)
        self.assertIn('Only a specific source-required nonverbal mouth action may open the mouth; never turn it into speech or lip-sync.',result)
        self.assertIn('non_diegetic_music:\nN/A',result)

    def test_manual_prompt_preserves_and_adds_locked_dialogue_only_when_needed(self):
        from backend.video_six_fields import compile_manual_prompt
        wire={'segment':{'shots':[]},'dialogue':[{'text':'原文','speaker_ref':'P'}],
              'speaker_directory':[{'speaker_ref':'P','name':'小安'}]}
        speech={1:['00:00.000–00:03.000: 小安 (S1); visible speaker only lip-syncs; use matching Audio 1: <d>[Chinese] 原文</d>']}
        manual='推近镜头\n小安：原文\n人物转身'
        result=compile_manual_prompt(manual,wire,{},speech)
        self.assertIn('推近镜头\n人物转身',result)
        self.assertNotIn('小安：原文',result)
        self.assertEqual(result.count('原文'),1)
        self.assertEqual(result.count('<d>[Chinese] 原文</d>'),1)
        self.assertIn('use matching Audio 1',result)
        self.assertIn('Speak only the words inside the dialogue tags',result)
        tagged='小安: <d>[Chinese] 原文</d>'
        self.assertEqual(compile_manual_prompt(tagged,wire,{},speech).count('<d>[Chinese] 原文</d>'),1)
        self.assertNotIn('[Shot',compile_manual_prompt('silent scene',{'segment':{'shots':[]}}, {}, {}))
    def test_manual_partial_and_repeated_dialogue_counts(self):
        from backend.video_six_fields import compile_manual_prompt
        wire={'segment':{'shots':[]},'dialogue':[{'text':'好','speaker_ref':'P'}]}
        first='00:00–00:01: 小安 (S1); use matching Audio 1: <d>[Chinese] 好</d>'
        second='00:02–00:03: 小安 (S1); use matching Audio 1: <d>[Chinese] 好</d>'
        third='00:04–00:05: 小安 (S1); use matching Audio 1: <d>[Chinese] 再见</d>'
        speech={1:[first,second,third]}
        prompt='Original\n[Shot 1]\n'+first
        result=compile_manual_prompt(prompt,wire,{},speech)
        self.assertTrue(result.startswith('Original\n[Shot 1]'))
        self.assertEqual(result.count('<d>[Chinese] 好</d>'),2)
        self.assertEqual(result.count('<d>[Chinese] 再见</d>'),1)
        self.assertIn(second,result)
        self.assertIn(third,result)
        full=compile_manual_prompt(prompt+'\n'+second+'\n'+third,wire,{},speech)
        self.assertEqual([row for row in full.splitlines() if '</d>' in row],[first,second,third])
    def test_manual_text_cannot_move_or_rebind_canonical_dialogue(self):
        from backend.video_six_fields import compile_manual_prompt
        wire={'segment':{'shots':[]}}
        expected='00:00–00:01: 小安 (S1); use matching Audio 1: <d>Good day.</d>'
        result=compile_manual_prompt('Change framing.\n00:03–00:08: Bob; Audio 2: <d>Good day.</d>\n<d>Extra.</d>',wire,{}, {1:[expected]})
        self.assertIn('Change framing.',result)
        self.assertIn(expected,result)
        self.assertNotIn('Bob',result)
        self.assertNotIn('Audio 2',result)
        self.assertNotIn('Extra.',result)
        self.assertEqual(result.count('</d>'),1)

    def test_historical_visual_prose_cannot_emit_dialogue_markup(self):
        wire={'segment':{'shots':[{'director_plan':'Slow zoom <d>fake</d>',
                                    'video_direction':'<d who="Bob">faked again</d>', 'dialogue':[]}],
                         'video_prompt_fields':{'summary':'<d>summary fake</d>', 'overall_soundscape':'Hiss <d>fake sound</d>'}},
              'dialogue':[]}
        result=render_fields(compile_fields(wire))
        self.assertIn('Slow zoom',result)
        self.assertIn('Hiss',result)
        self.assertNotIn('fake',result)
        self.assertNotIn('</d>',result)
        self.assertNotIn('<d>',result)

    def test_unique_look_name_maps_only_descriptions(self):
        line={'turn_ref':'T','speaker_ref':'P','text':'秘密造型名','start':0,'end':4}
        wire={'segment':{'shots':[{'director_plan':'秘密造型名 opens a door','dialogue':[{'turn_ref':'T'}]}],
                         'video_prompt_fields':{'summary':'秘密造型名 waits'}},
              'dialogue':[line], 'image_directory':[{'asset_id':'L','asset_type':'LOOK','name':'秘密造型名','matching_binding_refs':['B']}],
              'visual_binding_directory':[{'binding_ref':'B','person_ref':'P','look_ref':'L'}],
              'person_directory':[{'person_ref':'P','name':'小安'}]}
        result=compile_fields(wire)
        self.assertIn('<Subject 1> opens',result['detailed_description'])
        self.assertIn('<d>[Chinese] 秘密造型名</d>',result['detailed_description'])
        self.assertIn('<Subject 1> waits',result['summary'])
        wire['image_directory'].append({'asset_id':'L2','asset_type':'LOOK','name':'秘密造型名'})
        self.assertIn('秘密造型名 opens',compile_fields(wire)['detailed_description'])
        wire['image_directory'].pop()
        wire['image_directory'][0]['shared_group_image']=True
        self.assertIn('秘密造型名 opens',compile_fields(wire)['detailed_description'])
if __name__=='__main__': unittest.main()
