import unittest
from unittest.mock import patch

from backend.character_audio import CharacterAudio, line_voice
from backend.media import _materialize_dialogue_line
from backend.video_six_fields import compile_fields


class MediaStub:
    store = None
    def _project_media(self, pid):
        return {'character_audio_stages': {'CHR_ADULT': {'adult': {
            'id': 'AUD_ADULT', 'speaker_ref': 'CHR_ADULT', 'stage_id': 'adult',
            'relative_path': 'audio.wav', 'sha256': 'test', 'duration': 3}}}}
    def _file(self, path, sha):
        return True


class RecordedVoiceMediaProjection(unittest.TestCase):
    def test_ordinary_null_choice_keeps_existing_age_evidence(self):
        turn={'speaker_ref':'CHR_ADULT','voice_mode':'spoken','text':'Hi',
              'voice_stage':'adult','voice_gender':'female','voice_evidence_ref':'P001'}
        line={'speaker_choice':None,'delivery':'source','part_start':0,'part_end':2}
        result=_materialize_dialogue_line(turn,line,'Hi',0,2)
        self.assertEqual((result['voice_stage'],result['voice_gender'],result['voice_evidence_ref']),
                         ('adult','female','P001'))
        with patch('backend.character_audio.assets.catalog',return_value={
            'CHR_ADULT':{'asset_id':'CHR_ADULT','asset_type':'CHARACTER','name':'Alice',
                         'definition':{'role_tier':'LEAD'}}}):
            detail=line_voice({'id':'P'},result)
            result['_voice_stage']=detail['stage_id']
            refs,issues=CharacterAudio(MediaStub()).references({'id':'P'},[result])
        self.assertEqual(detail['stage_id'],'adult')
        self.assertEqual([x['id'] for x in refs],['AUD_ADULT'])
        self.assertEqual(issues,[])

    def test_resolved_recording_and_unknown_keep_correct_audio_and_visual(self):
        catalog = {'CHR_ADULT': {'asset_id': 'CHR_ADULT', 'asset_type': 'CHARACTER',
                                  'name': 'Alice', 'definition': {'role_tier': 'LEAD',
                                                                   'age_stage': 'adult', 'gender': 'female'}}}
        turn = {'turn_ref': 'turn', 'speaker_ref': 'SPK_DEVICE', 'voice_mode': 'spoken',
                'ambiguous_visual': True, 'ambiguous_visual_mixed': True,
                'text': '【Title】HelloHelp', 'voice_stage': 'child', 'voice_gender': 'male',
                'voice_evidence_ref': 'unrelated-old-owner'}
        pieces = [
            {'turn_ref':'turn', 'part_start':0, 'part_end':7, 'delivery':'visual_only',
             'start':0, 'end':1, 'speaker_ref':'SPK_DEVICE', 'speaker_choice':None},
            {'turn_ref':'turn', 'part_start':7, 'part_end':12, 'delivery':'off_screen',
             'start':1, 'end':2, 'speaker_choice':'CHR_ADULT'},
            {'turn_ref':'turn', 'part_start':12, 'part_end':16, 'delivery':'off_screen',
             'start':2, 'end':3, 'speaker_ref':'SPK_DEVICE', 'speaker_choice':None},
        ]
        lines = [_materialize_dialogue_line(turn, p, turn['text'], p['part_start'], p['part_end']) for p in pieces]
        with patch('backend.character_audio.assets.catalog', return_value=catalog):
            details = [line_voice({'id':'P'}, line) for line in lines]
            for line, detail in zip(lines, details):
                detail['turn_ref'] = line['turn_ref']
                line['_voice_stage'] = detail['stage_id']
            refs, issues = CharacterAudio(MediaStub()).references({'id':'P'},
                [line for line in lines if line['delivery'] != 'visual_only'])
        self.assertEqual(details[1]['stage_id'], 'adult')
        self.assertEqual(details[1]['gender'], 'female')
        self.assertEqual([r['speaker_ref'] for r in refs], ['CHR_ADULT'])
        self.assertEqual(issues, [])
        wire = {'segment': {'shots': [{'start':0, 'end':3, 'dialogue':pieces}]},
                'dialogue':lines, 'dialogue_voice_directory':details,
                'speaker_directory':[{'speaker_ref':'CHR_ADULT','name':'Alice'},
                                     {'speaker_ref':'SPK_DEVICE','name':'recording'}],
                'audio_directory':[{'speaker_ref':'CHR_ADULT','stage_id':'adult','tag':'Audio 1'}]}
        result = compile_fields(wire)['detailed_description']
        self.assertIn('Source-required in-scene device or recorded visual content, not spoken: 【Title】', result)
        self.assertIn('Alice (S1) says from off-screen', result)
        self.assertIn('using the accent and voice timbre referenced from <Audio 1>', result)
        self.assertRegex(result, r'recording \(S2\) says from off-screen: <d>.*?</d>\. Voice: generate a voice')
        self.assertNotIn('<d>[English] 【Title】</d>', result)


if __name__ == '__main__':
    unittest.main()
