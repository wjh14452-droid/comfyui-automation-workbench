import copy
import unittest

from backend.speaker_voice_gender import for_submission


def character(ref, name='', **facts):
    return {'asset_id': ref, 'asset_type': 'CHARACTER', 'name': name, 'definition': facts}


def project_voice(asset, *, hint='unknown', resolved=None, refs=(), mode='spoken', delivery='source'):
    line = {'turn_ref':'T', 'speaker_ref':'A', 'voice_mode':mode, 'delivery':delivery, 'addressee_ref':'B'}
    if resolved:
        line['_resolved_speaker_ref'] = resolved
    voice = {'turn_ref':'T', 'speaker_ref':'A', 'stage_id':'adult', 'gender':hint}
    listener = character('B', gender='female')
    catalog = {'B':listener, asset['asset_id']:asset}
    result = for_submission({'assets':list(catalog.values())},catalog,[line],[voice],refs)
    return result[0]


class OwnerVoiceGender(unittest.TestCase):
    def test_explicit_chinese_and_english_subjects(self):
        for description,name,want in [
                ('成年男性；具体面貌未指定。','张董','male'),
                ('成年男性番邦军官；向众人发言。','番邦军官','male'),
                ('设计建议：年轻成年女性，黑发。','夏禾','female'),
                ('An elderly man, wearing glasses.','John','male'),
                ('A young woman. She turns around.','Flora','female')]:
            for mode in ('spoken','off_screen','internal','voice_over'):
                with self.subTest(description=description,mode=mode):
                    self.assertEqual(project_voice(character('A',name,face_description=description),
                                                  mode=mode)['gender'],want)

    def test_ambiguous_statements_and_other_owners_are_not_voice_evidence(self):
        for desc in ('陪同成年女性的助理。','成年男性的妻子','男士礼服，服装参考图。',
                     'A man’s daughter, in her twenties.', '成年男性、成年女性。','成年男性，实为女扮男装。'):
            self.assertEqual(project_voice(character('A','保安',description=desc))['gender'],'unknown',desc)
        self.assertEqual(project_voice(character('A',description='成年女性。',crowd_reference=True))['gender'],'unknown')
        self.assertEqual(project_voice(character('A',face_description='成年男性。',description='成年女性。'))['gender'],'unknown')
        self.assertEqual(project_voice(character('A',source_character_ref='B',representation='chibi'))['gender'],'unknown')

    def test_owner_evidence_and_recording_precedence(self):
        self.assertEqual(project_voice(character('A',lead_role='male_lead'),hint='female')['gender'],'male')
        self.assertEqual(project_voice(character('A',gender='女',face_description='成年男性。'))['gender'],'female')
        refs=[{'speaker_ref':'A','id':'actor-a'}]
        asset=character('A',face_description='成年男性。')
        self.assertEqual(project_voice(asset,refs=refs)['gender'],'unknown')
        self.assertEqual(project_voice(asset,delivery='visual_only')['gender'],'unknown')
        self.assertEqual(project_voice(asset,refs=[{'speaker_ref':'B','id':'actor-b'}])['gender'],'male')
        self.assertEqual(project_voice(character('A'),hint='male')['gender'],'male')

    def test_resolved_owner_never_inherits_former_voice_gender(self):
        self.assertEqual(project_voice(character('C'),hint='female',resolved='C')['gender'],'unknown')
        self.assertEqual(project_voice(character('C',gender='male'),hint='female',resolved='C')['gender'],'male')

    def test_frozen_inputs_unmodified_and_turn_order_checked(self):
        asset=character('A',gender='male')
        line={'speaker_ref':'A','turn_ref':'T'}
        voice={'speaker_ref':'A','turn_ref':'T','stage_id':'unknown','gender':'unknown'}
        p={'assets':[asset]}; catalog={'A':asset}; original=copy.deepcopy((p,catalog,line,voice))
        rendered=for_submission(p,catalog,[line],[voice],[])[0]
        self.assertEqual(rendered,{**voice,'gender':'male'})
        self.assertEqual((p,catalog,line,voice),original)
        with self.assertRaises(ValueError):
            for_submission(p,catalog,[line],[{**voice,'turn_ref':'T2'}],[])

    def test_voice_evidence_continues_across_listener_cut_only_for_its_owner(self):
        from backend.video_six_fields import dialogue_continuity
        lines = [{'speaker_ref':'A','turn_ref':'T','part_start':0,'part_end':3},
                 {'speaker_ref':'A','turn_ref':'T','part_start':3,'part_end':6}]
        shots = [{'dialogue':[line]} for line in lines]
        voices = [{'stage_id':'unknown','gender':'male'},
                  {'stage_id':'adult','evidence_ref':'P002','gender':'unknown'}]
        _, continued = dialogue_continuity(shots, lines, voices)
        for i in range(2):
            self.assertEqual((continued[i]['stage_id'], continued[i]['gender']), ('adult','male'))
        self.assertEqual(voices[1]['gender'],'unknown')
        lines[1]['_resolved_speaker_ref'] = 'B'
        _, separated = dialogue_continuity(shots, lines, voices)
        self.assertEqual(separated[1]['gender'], 'unknown')
        self.assertEqual(separated[0]['stage_id'], 'unknown')
