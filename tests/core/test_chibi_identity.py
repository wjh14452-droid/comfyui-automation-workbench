import base64,copy,io,json,tempfile,unittest,wave
from pathlib import Path
from unittest.mock import patch
from backend.engine import Engine
from backend.auto_workflow import AutoWorkflow
from backend.provider import FixtureProvider
from backend.worker import Worker
from backend.catalog_contract import decode_catalog,pack_asset,pack_object,UPDATES
from backend import assets,visual_style
from backend.character_audio import bindable_speakers,binding_owner,line_voice,CharacterAudio
from backend.media import MediaService
from backend.chibi_identity import IMAGE_STYLE


class QFixture(FixtureProvider):
    def dispatch(self,request,event_sink=None):
        result=super().dispatch(request,event_sink);p=request.get('payload',{})
        if p.get('task')=='plan_catalog':
            obj,_=decode_catalog(json.loads(result['raw']));rows=obj['new_assets']
            q=next((a for a in rows if a.get('asset_type')=='CHARACTER' and a.get('name')=='Q版甲'),None)
            # The first plan intentionally omits the Q-version. A full retry
            # now answers the original batch instead of receiving a patch task.
            if not (p.get('catalog_enrichment') or request.get('catalog_full_batch_rerun')):
                qid=q['asset_id'] if q else None
                rows=[a for a in rows if a['asset_id']!=qid and (not qid or a.get('parent_asset_id')!=qid)]
            elif q:
                q['definition'].update(representation='chibi',role_tier='ORDINARY',gender='男',age_group='adult',source_character_ref='CHR_FIX_1')
                rows=[a for a in rows if a.get('parent_asset_id')!=q['asset_id'] or a['asset_id'].endswith('_LOOK1')]
            result['raw']=json.dumps({'new_assets':[pack_asset(a) for a in rows],
                'existing_updates':[pack_object(a,UPDATES) for a in obj['existing_updates']]},ensure_ascii=False)
        return result


class ChibiIdentityTests(unittest.TestCase):
    def test_q_speaker_syntax_preserves_exact_words_and_inline_actions(self):
        from backend import native
        from source_voice_syntax_v4 import line
        for text,spoken in [('Q版沈清扬：三五个时辰？','三五个时辰？'),('Q版甲：Hello!','Hello!'),('Q版甲（低头）：等等我。','等等我。')]:
            parsed=line(text);self.assertTrue(parsed)
            self.assertTrue(parsed['name'].startswith('Q版'))
            production=native.structure(text)['blocks'][0]['production']
            self.assertEqual(production['spoken_text'],spoken)
            self.assertEqual(production['source_text'],text)

    def project(self):
        real={'asset_id':'CHR_A','asset_type':'CHARACTER','name':'甲','definition':{'role_tier':'LEAD','gender':'男','age_group':'adult'}}
        q={'asset_id':'CHR_Q','asset_type':'CHARACTER','name':'Q版甲','definition':{'representation':'chibi','source_character_ref':'CHR_A','role_tier':'ORDINARY','gender':'男','age_group':'adult'}}
        look={'asset_id':'LOOK_Q','asset_type':'LOOK','name':'Q版甲造型','parent_asset_id':'CHR_Q','definition':{'wardrobe_base':'固定蓝衣'}}
        return {'assets':[real,q,look],'visual_style':visual_style.DEFAULT_STYLE}

    def test_separate_audio_owner_no_human_fallback_and_no_inferred_child(self):
        p=self.project();eligible=bindable_speakers(p)
        self.assertEqual(set(eligible),{'CHR_A','CHR_Q'})
        self.assertEqual(binding_owner(p,'CHR_Q'),'CHR_Q')
        self.assertEqual(line_voice(p,{'speaker_ref':'CHR_Q'})['stage_id'],'adult')
        p['assets'][1]['definition'].pop('age_group')
        self.assertEqual(line_voice(p,{'speaker_ref':'CHR_Q'})['stage_id'],'unknown')

    def test_image_style_overrides_only_explicit_q(self):
        p=self.project();q=p['assets'][1];look=p['assets'][2]
        rule=assets.render_rules(look,q,local_person=True)
        final=visual_style.image_prompt(p,'Blue outfit.',rule)
        self.assertIn(IMAGE_STYLE,final);self.assertNotIn(visual_style.prefix(p),final)
        self.assertEqual(final.count(IMAGE_STYLE),1)
        self.assertEqual(visual_style.image_prompt(p,final,rule),final)
        regular={**look,'parent_asset_id':'CHR_A'}
        self.assertTrue(visual_style.image_prompt(p,'Blue outfit.',assets.render_rules(regular,p['assets'][0])).startswith(visual_style.prefix(p)))
        self.assertIn('only for those identities',visual_style.video_style_prefix(p))
        self.assertEqual(visual_style.video_style_prefix({'assets':[]}),visual_style.prefix({}))

    def test_schema_keeps_representation_and_audio_source_is_not_alias(self):
        q=self.project()['assets'][1]
        decoded,_=decode_catalog({'new_assets':[pack_asset(q)],'existing_updates':[]})
        self.assertEqual(decoded['new_assets'][0],q)
        self.assertNotIn('aliases',q['definition'])

    def test_enrichment_then_relationship_prompt_storyboard_and_audio_persistence(self):
        from backend.catalog_enrichment import start
        source='第1集\n1-1 客厅 日 内\n甲：你好。\n第1集结束。\n第2集\n2-1 客厅 日 内\nQ版甲：Hello!\n第2集结束。\n'
        with tempfile.TemporaryDirectory(dir='tests/work') as tmp,patch('urllib.request.build_opener',side_effect=AssertionError('network forbidden')):
            home=Path(tmp);provider=QFixture();engine=Engine(home,provider=provider,seed=False)
            p=engine.create({'name':'Q身份隔离链路','source_text':source});pid=p['id']
            engine.start_job(pid,{'kind':'arrange','expected_version':p['version'],'request_id':'draft'})
            with Worker(engine,provider=provider) as worker:worker.run_once()
            p=engine.detail(pid);auto=AutoWorkflow(engine);fid=auto.start(pid,p['version'])['id']
            with Worker(engine,provider=provider) as worker:
                for _ in range(40):
                    worker.run_once();f=auto.get(fid)
                    self.assertNotEqual(f['status'],'PAUSED',str(f))
                    if f['stage']=='asset_prompts':break
                else:self.fail('base planning incomplete')
            engine.pause_queue(pid);p=engine.detail(pid);old=copy.deepcopy(p)
            with patch.object(engine.store,'_load',side_effect=AssertionError('Full historical hydration forbidden')):
                start(auto,fid,p['version'],['EP002'])
            with Worker(engine,provider=provider) as worker:
                for _ in range(90):
                    worker.run_once();f=auto.get(fid)
                    if f['stage'] in ('images','video','export','done','completed'):break
                    self.assertNotEqual(f['status'],'PAUSED',str(f))
                else:self.fail('enrichment did not finish text workflow: '+str(f)+' queue='+str(engine.queue_state(pid)))
            reopened=Engine(home,provider=provider,seed=False);p=reopened.detail(pid)
            q=next(a for a in p['assets'] if a.get('definition',{}).get('representation')=='chibi')
            self.assertEqual(len([a for a in p['assets'] if a.get('parent_asset_id')==q['asset_id']]),1)
            for a in old['assets']:self.assertEqual(next(b for b in p['assets'] if b['asset_id']==a['asset_id']),a)
            self.assertEqual(p['relationships']['episodes']['EP001'],old['relationships']['episodes']['EP001'])
            self.assertEqual(p['relationships']['episodes']['EP002']['scenes'][0]['people'][0]['person_ref'],q['asset_id'])
            self.assertEqual(p['source']['original_text'],source)
            def walk(x):
                if isinstance(x,dict):
                    yield x
                    for v in x.values():yield from walk(v)
                elif isinstance(x,list):
                    for v in x:yield from walk(v)
            turns=[r for r in walk(p['storyboards']['EP002']) if r.get('speaker_ref')==q['asset_id'] and r.get('text')=='Hello!']
            self.assertTrue(turns,'Q dialogue missing: '+str(p['episodes'])+' board='+str(p['storyboards']['EP002'])[:3500])
            media=MediaService(reopened);audio=CharacterAudio(media);buf=io.BytesIO()
            with wave.open(buf,'wb') as wav:
                wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(8000);wav.writeframes(b'\0\0'*24000)
            with patch('backend.character_audio.inspect_audio',return_value=3):
                audio.save(pid,q['asset_id'],{'action':'upload','filename':'q.wav','data_base64':base64.b64encode(buf.getvalue()).decode(),
                    'stage_id':'adult','expected_version':p['version'],'request_id':'q-audio'})
            fresh=Engine(home,provider=provider,seed=False);p=fresh.detail(pid);audio=CharacterAudio(MediaService(fresh))
            refs,issues=audio.references(p,[{'speaker_ref':q['asset_id'],'_voice_stage':'adult','text':'Hello!'}])
            self.assertFalse(issues);self.assertEqual(len(refs),1);self.assertEqual(refs[0]['speaker_ref'],q['asset_id'])
            human=next(a for a in p['assets'] if a.get('asset_type')=='CHARACTER' and a['name']=='甲')
            refs,_=audio.references(p,[{'speaker_ref':human['asset_id'],'_voice_stage':'adult','text':'你好。'}])
            self.assertEqual(refs,[])


if __name__=='__main__':unittest.main()
