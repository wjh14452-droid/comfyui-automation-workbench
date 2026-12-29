import copy
import hashlib
import json
import re
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.character_audio import CharacterAudio
from backend.data_home import initialize_home
from backend.media import MediaService
from backend.media_providers import MediaProvider
from backend.server import build_engine
from backend.shot_audio_binding import manifest
from backend.store import FlowError
from backend.video_six_fields import compile_fields, compile_manual_prompt, render_fields
from backend.video_voice_profiles import (
    ACCENT_DIRECTIONS, ACCENT_LABELS, PROJECT_SPEAKER_ACCENTS, project_voice_accents, segment_accents,
)
from backend.worker import Worker

import test_scoped_video_dialect as dialect_fixture


SICHUAN = 'sichuan_mandarin'
MANDARIN = 'standard_mandarin'


class CharacterAccentSettingsTests(unittest.TestCase):
    def test_three_added_accents_apply_only_to_the_designated_speaker(self):
        expected = {'cantonese':'粤语','guangxi_mandarin':'广西口音','northeast_mandarin':'东北口音'}
        self.assertEqual({key:ACCENT_LABELS[key] for key in expected},expected)
        example = dialect_fixture.ScopedVideoDialectTest()
        example.setUp()
        base = render_fields(compile_fields({**example.wire,'speaker_accents':{}}))
        for key in expected:
            with self.subTest(accent=key):
                wire = {**example.wire,'speaker_accents':{'CHR_003':key}}
                prompt = render_fields(compile_fields(wire))
                rows = [row for row in prompt.splitlines() if '<d>' in row]
                self.assertEqual([ACCENT_DIRECTIONS[key] in row for row in rows],[False,True,False])
                self.assertEqual(manifest(wire,example.refs,prompt),manifest(wire,example.refs,base))

    def test_regenerating_from_a_manual_prompt_replaces_the_old_accent(self):
        example = dialect_fixture.ScopedVideoDialectTest()
        example.setUp()
        saved = render_fields(compile_fields({**example.wire,'speaker_accents':{'CHR_003':'cantonese'}}))
        saved = saved.replace('[Shot 1]','[Shot 1]\nHold on the window.')
        updated = {**example.wire,'speaker_accents':{'CHR_003':'northeast_mandarin'}}
        lines = {}
        fields = compile_fields(updated,lines)
        prompt = compile_manual_prompt(saved,updated,fields,lines)
        self.assertNotIn(ACCENT_DIRECTIONS['cantonese'],prompt)
        self.assertEqual(prompt.count(ACCENT_DIRECTIONS['northeast_mandarin']),1)
        self.assertEqual(prompt.count('Hold on the window.'),1)

    @patch.dict(PROJECT_SPEAKER_ACCENTS, {"sample": {"CHR_001": SICHUAN}}, clear=True)
    def test_saved_project_setting_overrides_island_preset_by_identity(self):
        island, = PROJECT_SPEAKER_ACCENTS
        project = {'id':island, 'character_accents':{'CHR_001':'reference','CHR_002':SICHUAN}}
        self.assertEqual(project_voice_accents(project),{'CHR_002':SICHUAN})
        lines = [{'speaker_ref':'CHR_001','text':'她的名字是乙。'},
                 {'speaker_ref':'CHR_002','text':'画面上的字','delivery':'visual_only'},
                 {'speaker_ref':'SPK_9','_resolved_speaker_ref':'CHR_002','text':'说完。'}]
        self.assertEqual(segment_accents(project,lines[:2]),{})
        self.assertEqual(segment_accents(project,lines),{'CHR_002':SICHUAN})
        self.assertEqual(segment_accents({**project,'source':{'dialogue_language':'en'}},lines),{})

    def test_two_recordings_and_manual_visuals_keep_separate_accent(self):
        example = dialect_fixture.ScopedVideoDialectTest()
        example.setUp()
        wire = {**example.wire,'speaker_accents':{'CHR_003':MANDARIN,'CHR_001':SICHUAN}}
        speech = {}
        fields = compile_fields(wire,speech)
        prompt = render_fields(fields)
        old = prompt.replace('[Shot 1]', '[Shot 1]\nThe lamp sways.')
        wire = {**wire,'speaker_accents':{'CHR_003':SICHUAN}}
        speech = {}
        revised = compile_manual_prompt(old,wire,compile_fields(wire,speech),speech)
        rows = [row for row in revised.splitlines() if '<d>' in row]
        self.assertEqual([ACCENT_DIRECTIONS[SICHUAN] in row for row in rows],[False,True,False])
        self.assertEqual(revised.count(ACCENT_DIRECTIONS[SICHUAN]),1)
        self.assertEqual(revised.count('The lamp sways.'),1)
        self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>',revised),['别晃了。','苏小满，你醒醒！','我得冷静。'])
        self.assertIn('character 1 (S1)',rows[0]);self.assertIn('character 2 (S2)',rows[1])
        self.assertIn('character 1 (S1)',rows[2]);self.assertIn('as an internal voice',rows[2])
        self.assertEqual(revised.count('During this voice-only line, every visible person keeps lips closed throughout the words; no visible lip-sync.'),3)
        self.assertEqual([row['audio_number'] for row in manifest(wire,example.refs,revised)['lines']],[2,1,2])
        # Legacy compilers are a staging layer; missing translations must be
        # visible as an error at the actual outbound assembly boundary.
        from backend.video_model_prompt import assemble
        from backend.video_english_staging import apply
        with self.assertRaisesRegex(ValueError,'需要英文描述'):
            assemble(copy.deepcopy(wire),'Project visual style: live action.','16:9',0,manual_text=old)
        translated=copy.deepcopy(wire)
        apply(translated,{'苏小满虚弱摆手。':'Character 1 feebly waves a hand.',
                          '（紧接上一集）夏禾扶住她。':'Character 2 supports her.'})
        self.assertEqual(translated['source_actions'],wire['source_actions'])
        _,final=assemble(translated,'Project visual style: live action.','16:9',0,manual_text=old)
        self.assertEqual([row['audio_number'] for row in manifest(wire,example.refs,final)['lines']],[2,1,2])
        self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>',final),['别晃了。','苏小满，你醒醒！','我得冷静。'])
        self.assertEqual(final.count(ACCENT_DIRECTIONS[SICHUAN]),1)
        self.assertEqual(final.count('The lamp sways.'),1)
        self.assertEqual(final.count('Character 1 feebly waves a hand.'),1)
        self.assertEqual(final.count('Character 2 supports her.'),1)
        self.assertIn('Source-required in-scene device or recorded visual content, not spoken: 纸上的原字',final)
        rest=re.sub(r'<d>.*?</d>','',final,flags=re.S).replace('Source-required in-scene device or recorded visual content, not spoken: 纸上的原字','')
        self.assertNotRegex(rest,r'[\u3400-\u9fff]')

    def test_same_accent_and_audio_across_a_cut(self):
        example = dialect_fixture.ScopedVideoDialectTest()
        example.setUp()
        first = example.line('long','CHR_001','先看看，')
        second = {**first,'text':'然后再走。','part_start':len(first['text']),
                  'part_end':len(first['text'])+len('然后再走。')}
        wire = {**example.wire,'dialogue':[first,second],
                'audio_directory':[{**example.wire['audio_directory'][1],'tag':'Audio 1'}],
                'segment':{'shots':[{'start':0,'end':4,'dialogue':[first]},
                                    {'start':4,'end':10,'dialogue':[second]}]}}
        prompt = render_fields(compile_fields(wire))
        rows=[line for line in prompt.splitlines() if '<d>' in line]
        self.assertEqual(len(rows),2)
        self.assertTrue(all(ACCENT_DIRECTIONS[SICHUAN] in row and '<Audio 1>' in row for row in rows))
        self.assertEqual([x['audio_number'] for x in manifest(wire,example.refs[1:],prompt)['lines']],[1,1])

    def test_saved_accent_updates_only_unsent_request_at_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            initialize_home(root)
            engine,_=build_engine(root,'fixture')
            project=engine.create({'source_kind':'production_draft','dialogue_language':'zh',
                                   'source_text':'第1集\n1-1 餐厅 日 内\n▲甲推开门。\n甲（内心）：等等我。\n乙：好。\n'})
            pid=project['id']
            for kind in ('plan','storyboard','video_prompts'):
                body={'kind':kind,'expected_version':engine.detail(pid)['version'],'request_id':kind}
                if kind!='plan':
                    body['episode_id']='EP001'
                job=engine.start_job(pid,body)['job']
                with Worker(engine) as worker:
                    worker.run_once()
                saved=engine.get_job(job['id'])['job']
                self.assertEqual(saved['status'],'SUCCEEDED',saved.get('error'))
            media=MediaService(engine)
            voice=CharacterAudio(media)
            person=next(item['asset_id'] for item in engine.detail(pid)['assets']
                        if item['asset_type']=='CHARACTER' and item['name']=='甲')
            image=root/'media/selected.png'
            image.parent.mkdir(exist_ok=True)
            image.write_bytes(b'fixture reference bytes')
            digest=hashlib.sha256(image.read_bytes()).hexdigest()
            def selected(self, project, asset, mode):
                return {'asset_id':asset,'id':'image-'+asset,'relative_path':'media/selected.png',
                        'sha256':digest,'provider_mode':'fixture'},None

            def freeze(job_id):
                with engine.store.read_context():
                    row=engine.store.connection.execute(engine.store.JOB_SELECT+' WHERE j.id=?',(job_id,)).fetchone()
                    return engine.store.decode_job(row)
            with patch.object(MediaService,'_selected',selected):
                p=engine.detail(pid)
                rows,_=media._segments(p,'EP001','fixture')
                row=next(item for item in rows if any(line['speaker_ref']==person for line in item['_dialogue']))
                sid=row['segment_id']
                version=p['version']
                enqueued=media.start_video(pid,{'expected_version':version,'request_id':'new-video',
                    'expected_provider_mode':'fixture','episode_id':'EP001','segment_ids':[sid]})
                jid=enqueued['job']['id']
                before=freeze(jid)
                chosen='guangxi_mandarin'
                body={'expected_version':enqueued['version'],'request_id':'change-voice','action':'set_accent','accent':chosen}
                saved=voice.save(pid,person,body)
                self.assertEqual(voice.listing(pid)['version'],saved['version'])
                self.assertEqual(next(item['accent'] for item in voice.listing(pid)['characters']
                                      if item['speaker_ref']==person),chosen)
                self.assertTrue(voice.save(pid,person,body)['replayed'])
                with self.assertRaises(FlowError):
                    voice.save(pid,'LOOK_001',{**body,'request_id':'look-invalid','expected_version':saved['version']})
                self.assertEqual(freeze(jid)['request'],before['request'])
                sent=[]
                def offline_dispatch(self, request, folder, event_sink=None):
                    sent.append(request)
                    event_sink('dispatch_started',{'physical':False,'provider':'fixture'})
                    return {'status':'FAILED','error':'test terminal','outputs':[]}
                with patch.object(MediaProvider,'dispatch',offline_dispatch), Worker(engine) as worker:
                    worker.run_once()
                after=freeze(jid)
                self.assertEqual(len(sent),1)
                self.assertEqual(sent[0]['speaker_accents'],{person:chosen})
                self.assertEqual(sent[0]['prompt'],after['request']['prompt'])
                self.assertEqual(after['request']['references'],before['request']['references'])
                self.assertEqual(after['media_fingerprint'],before['media_fingerprint'])
                self.assertIn(ACCENT_DIRECTIONS[chosen],after['request']['prompt'])
                self.assertIn('as an internal voice',after['request']['prompt'])
                self.assertEqual(after['artifacts']['prompt_assembly'],after['request']['prompt_assembly'])
                receipt=media.video_submission(pid,'EP001',sid,jid)
                self.assertEqual([(a['name'],a['accent']) for a in receipt['speaker_accents']],[('甲',chosen)])
                voice.save(pid,person,{**body,'request_id':'clear-voice','expected_version':saved['version'],'accent':'reference'})
                self.assertEqual(freeze(jid)['request'],after['request'])


if __name__ == '__main__':
    unittest.main()
