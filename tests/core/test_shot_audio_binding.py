import base64
import copy
import re
import io
import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

from backend import native
from backend.data_home import initialize_home
from backend.engine import Engine
from backend.character_audio import CharacterAudio
from backend.media import MediaService
from backend.media_providers import MediaProvider
from backend.shot_audio_binding import manifest, verify
from backend.video_six_fields import compile_fields, render_fields


def wave_sample(value):
    out=io.BytesIO()
    with wave.open(out,'wb') as stream:
        stream.setparams((1,2,8000,0,'NONE','not compressed'))
        stream.writeframes(value.to_bytes(2,'little')*16000)
    return out.getvalue()


class ShotAudioTests(unittest.TestCase):
    def test_overflow_keeps_leads_and_only_one_audible_support(self):
        def character(ref, **definition):
            return {'asset_id': ref, 'asset_type': 'CHARACTER', 'definition': definition}

        p = {'id': 'P', 'assets': [
            character('L1', lead_role='female_lead'), character('L2', lead_role='male_lead'),
            character('S1'), character('S2'), character('S3'), character('SILENT'),
        ]}
        durations = {'L1': 4, 'L2': 5, 'S1': 7, 'S2': 4, 'S3': 2, 'SILENT': 2}
        recordings = {ref: {'speaker_ref': ref, 'duration': secs, 'id': 'audio-' + ref,
                            'relative_path': ref + '.wav', 'sha256': ref}
                      for ref, secs in durations.items()}
        media = Mock()
        media._project_media.return_value = {'character_audio_by_identity': recordings}
        audio = CharacterAudio(media)
        dialogue = [{'speaker_ref': ref, 'text': ref,
                     'delivery': 'visual_only' if ref == 'SILENT' else 'source'}
                    for ref in ('SILENT', 'S1', 'S2', 'L2', 'L1', 'S3', 'S1')]
        refs, issues = audio.references(p, dialogue)
        self.assertEqual(issues, [])
        self.assertEqual([r['speaker_ref'] for r in refs], ['S2', 'L2', 'L1'])
        self.assertEqual(sum(r['duration'] for r in refs), 13)
        self.assertEqual([call.args[0] for call in media._file.call_args_list], ['S2.wav', 'L2.wav', 'L1.wav'])
        refs, issues = audio.references(p, [row for row in dialogue if row['speaker_ref'] in ('S2', 'S3')])
        self.assertEqual(issues, [])
        self.assertEqual([r['speaker_ref'] for r in refs], ['S2', 'S3'])
        self.assertEqual([d['speaker_ref'] for d in dialogue], ['SILENT', 'S1', 'S2', 'L2', 'L1', 'S3', 'S1'])

    def test_actual_recordings_survive_listener_cut_inner_voice_and_form_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);initialize_home(root)
            engine=Engine(root,seed=False)
            project=engine.create({'source_kind':'production_draft','source_text':'第1集\n1-1 房间 日 内\n甲：你好。\n'})
            pid=project['id']
            with engine.store.project_write(pid):
                p=engine.store.project(pid)
                p['assets']=[{'asset_id':key,'name':label,'asset_type':'CHARACTER',
                    'definition':{'role_tier':'ORDINARY',**({'representation':'chibi','source_character_ref':'A'} if key=='Q' else {})}}
                    for key,label in [('A','甲'),('B','乙'),('Q','Q版甲')]]
                engine.store.save()
            media=MediaService(engine);audio=CharacterAudio(media)
            raw={key:wave_sample(v) for key,v in [('A',11),('B',37),('Q',59)]}
            for key,sample in raw.items():
                p=engine.detail(pid)
                audio.save(pid,key,{'expected_version':p['version'],'request_id':'upload-'+key,
                    'filename':key+'.wav','data_base64':base64.b64encode(sample).decode()})
            p=engine.detail(pid)
            shots=[];lines=[]
            parts=[('s',0,'Listen ', 'spoken','A','A'),('s',7,'closely.', 'spoken','A','B'),
                   ('i',0,'I remember.', 'internal','A','A'),('b',0,'Yes.', 'spoken','B','B'),
                   ('q',0,'My turn.', 'spoken','Q','Q')]
            for i,(turn,start,words,mode,speaker,visible) in enumerate(parts):
                part={'turn_ref':turn,'part_start':start,'part_end':start+len(words)}
                shots.append({'start':i*2,'end':i*2+2,'visible_characters':[{'binding_ref':'BIND_'+visible}],
                              'dialogue':[part]})
                lines.append({**part,'speaker_ref':speaker,'text':words,'voice_mode':mode,'delivery':'source'})
            refs,issues=audio.references(p,lines)
            self.assertEqual(issues,[])
            self.assertEqual([r['speaker_ref'] for r in refs],['A','B','Q'])
            wire={'segment':{'shots':shots},'dialogue':lines,'dialogue_language':'en',
                  'visual_binding_directory':[{'binding_ref':'BIND_'+k,'person_ref':k,'look_ref':'LOOK_'+k} for k in raw],
                  'image_directory':[{'asset_id':'LOOK_'+k,'asset_type':'LOOK','matching_binding_refs':['BIND_'+k]} for k in raw],
                  'person_directory':[{'person_ref':k,'name':k} for k in raw],
                  'audio_directory':[{'speaker_ref':r['speaker_ref'],'audio_id':r['id'],'tag':'Audio '+str(i)} for i,r in enumerate(refs,1)]}
            prompt=render_fields(compile_fields(wire))
            proof=manifest(wire,refs,prompt)
            self.assertEqual([r['audio_number'] for r in proof['lines']],[1,1,1,2,3])
            self.assertEqual([r['shot'] for r in proof['lines']],[1,2,3,4,5])
            def section(number):return re.split(r'(?m)^\[Shot \d+\]',prompt)[number]
            self.assertIn('every visible person keeps lips closed throughout the words; no visible lip-sync.',section(2))
            self.assertIn('every visible person keeps lips closed throughout the words; no visible lip-sync.',section(3))
            self.assertIn('Only a specific source-required nonverbal mouth action may open the mouth; never turn it into speech or lip-sync.',prompt)
            self.assertIn('internal voice',section(3))
            request={'kind':'video','request_id':'offline-audio-proof','prompt':prompt,
                     'audio_references':refs,'prompt_assembly':{'raw_prompt':json.dumps(wire),'shot_audio_binding':proof}}
            settings=Mock();settings.load_configuration.return_value={'configured':True,'protocol':'minimax-h3','model':'fixture','base_url':'https://offline.invalid'}
            provider=MediaProvider(settings,data_root=root,opener=Mock(),download_opener=Mock())
            with patch.object(provider,'_json',return_value={'task_id':'simulated'}) as post,patch.object(provider,'poll',return_value={'status':'SUCCEEDED'}):
                result=provider.dispatch(request,root/'media/test')
                self.assertEqual(result['status'],'SUCCEEDED',result)
                files=[r for r in post.call_args.kwargs['payload']['content'] if r.get('role')=='reference_audio']
                self.assertEqual([base64.b64decode(r['audio_url']['url'].split(',')[1]) for r in files],[raw['A'],raw['B'],raw['Q']])
                bad=copy.deepcopy(request);bad['audio_references'].reverse()
                self.assertEqual(provider.dispatch(bad,root/'media/test')['status'],'FAILED')
                bad=copy.deepcopy(request);bad['prompt']=bad['prompt'].replace('referenced from <Audio 1>','referenced from <Audio 2>',1)
                with self.assertRaises(ValueError):verify(bad)
                from backend.h3_staged.generators import resolve_h3_audio_references, wire_h3_audio_references
                frozen=[{**r,'audio_id':r['id']} for r in refs]
                resolved=resolve_h3_audio_references(root,frozen)
                self.assertEqual([a['character_id'] for a in resolved],['A','B','Q'])
                client=Mock();client.upload_audio.side_effect=lambda path:path.name
                graph={};condition={};wire_h3_audio_references(client,graph,condition,resolved)
                self.assertEqual([c.args[0].read_bytes() for c in client.upload_audio.call_args_list],
                                 [raw['A'],raw['B'],raw['Q']])
                self.assertEqual(len([k for k in condition if 'ref_audio_' in k]),3)
                file=root/refs[0]['relative_path'];file.write_bytes(raw['B'])
                with self.assertRaises(RuntimeError):resolve_h3_audio_references(root,frozen)
                self.assertEqual(provider.dispatch(request,root/'media/test')['status'],'FAILED')
                self.assertEqual(post.call_count,1)

    def test_normal_video_submission_freezes_the_uploaded_voice_for_its_shot(self):
        from backend.server import build_engine
        from backend.worker import Worker
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            from backend.data_home import initialize_home
            root=Path(tmp);initialize_home(root);engine,_=build_engine(root,'fixture')
            project=engine.create({'source_kind':'production_draft','source_text':'第1集\n1-1 餐厅 日 内\n▲甲推开门。\n甲（内心）：等等我。\n乙：好。\n'})
            pid=project['id']
            for kind in ('plan','storyboard','video_prompts'):
                p=engine.detail(pid)
                body={'kind':kind,'expected_version':p['version'],'request_id':kind}
                if kind!='plan':body['episode_id']='EP001'
                job=engine.start_job(pid,body)['job']
                with Worker(engine) as worker:worker.run_once()
                saved=engine.get_job(job['id'])['job']
                self.assertEqual(saved['status'],'SUCCEEDED',saved.get('error'))
            media=MediaService(engine);audio=CharacterAudio(media)
            people={a['name']:a['asset_id'] for a in engine.detail(pid)['assets'] if a['asset_type']=='CHARACTER'}
            voice=audio.save(pid,people['甲'],{'expected_version':engine.detail(pid)['version'],'request_id':'audio',
                'filename':'voice.wav','data_base64':base64.b64encode(wave_sample(84)).decode()})['audio']
            img=root/'media'/'selected.png';Image.new('RGB',(32,32),'white').save(img)
            def select(project, aid, mode):
                import hashlib
                return {'asset_id':aid,'id':'image-'+aid,'relative_path':'media/selected.png',
                        'sha256':hashlib.sha256(img.read_bytes()).hexdigest(),'provider_mode':'fixture'},None
            with patch.object(media,'_selected',side_effect=select):
                p=engine.detail(pid);rows,_=media._segments(p,'EP001','fixture')
                assigned=[row for row in rows if row.get('audio_references')]
                self.assertEqual(len(assigned),1)
                row=assigned[0];self.assertTrue(row['ready'],row['missing'])
                req=media._video_inputs(p,'EP001',[row])[0][1];verify(req)
                self.assertEqual(req['prompt_assembly']['shot_audio_binding']['lines'][0]['audio_id'],voice['id'])
                self.assertIn('every visible person keeps lips closed throughout the words; no visible lip-sync.',req['prompt'])
                self.assertIn('Only a specific source-required nonverbal mouth action may open the mouth; never turn it into speech or lip-sync.',req['prompt'])
                start=media.start_video(pid,{'expected_version':p['version'],'request_id':'with-voice',
                    'expected_provider_mode':'fixture','episode_id':'EP001','segment_ids':[row['segment_id']]})
                with engine.store.read_context():
                    stored=engine.store.connection.execute(engine.store.JOB_SELECT+' WHERE j.id=?',(start['jobs'][0]['id'],)).fetchone()
                    frozen=engine.store.decode_job(stored)['request']
                verify(frozen)
                self.assertEqual(frozen['audio_references'][0]['sha256'],voice['sha256'])
