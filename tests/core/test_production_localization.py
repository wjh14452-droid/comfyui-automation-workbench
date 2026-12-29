import json
from pathlib import Path
import tempfile
import unittest

from backend.auto_workflow import AutoWorkflow
from backend import native,production_localization as language
from backend.engine import Engine
from backend.provider import FixtureProvider
from backend.store import FlowError
from backend.worker import Worker
from test_text_pipeline_contract import production_draft


class Translate(FixtureProvider):
    def __init__(self,mode):
        super().__init__()
        self.mode=mode
        self.requests=[]

    def dispatch(self,request,event_sink=None):
        p=request.get('payload') or {}
        if p.get('task')!='translate_dialogue':
            return super().dispatch(request,event_sink=event_sink)
        self.requests.append(request)
        self.calls+=1
        data={r['id']:{'parts':[{'original':r['original'],'kind':'dialogue','translation':(
                'Now proceed.' if p['target_language']=='en' else '现在开始。')}]}
              for r in p['units']}
        if self.mode=='partial' and len(self.requests)==1:
            data.pop(list(data)[0])
        if self.mode=='invalid_three' and len(self.requests)<=3:
            data={}
        if self.mode=='wrong_speaker':
            for row in data.values():row['parts'][0]['translation']='New voice:\nI speak now.'
        return dict(raw=json.dumps({'results':data},ensure_ascii=False),artifacts={},usage={})


class Localization(unittest.TestCase):
    def run_case(self,source,mode='ok',immediate=True,region='overseas',only_language=False):
        provider=Translate(mode)
        with tempfile.TemporaryDirectory(dir='tests/work') as tmp:
            def reopen():return Engine(Path(tmp),provider=provider,seed=False)
            engine=reopen()
            p=engine.create(dict(name='语言测试',source_kind='production_draft',source_text=source,
                                 project_type=region,start_text_analysis=immediate))
            pid=p['id']
            self.assertEqual(provider.calls,0)
            if not immediate:
                self.assertEqual(engine._read_project(pid)['draft']['text'],source)
                with self.assertRaises(FlowError) as cm:
                    engine.start_job(pid,dict(kind='dialogue_translate',expected_version=p['version'],request_id='manual'))
                self.assertEqual(cm.exception.code,'DIALOGUE_EDIT_REMOVED')
                AutoWorkflow(engine).start(pid,p['version'],production_entry=True)
            restart=False
            for _ in range(60):
                with Worker(engine,provider=provider) as worker:
                    jobs=worker._claim_jobs()
                    for job in jobs:
                        worker._execute_job(job)
                if not restart and provider.requests:
                    engine=reopen()
                    restart=True
                flow=AutoWorkflow(engine).for_project(pid)
                if flow['status']!='ACTIVE' or (only_language and (flow.get('dialogue_localization') or {}).get('complete')):
                    break
            with engine.store.read_context():
                db=engine.store.connection
                jobs=[json.loads(r[0]) for r in db.execute('SELECT document FROM jobs ORDER BY rowid')]
                self.assertFalse(db.execute('SELECT 1 FROM dispatches WHERE physical>0').fetchone())
                project=json.loads(db.execute('SELECT document FROM projects WHERE id=?',(pid,)).fetchone()[0])
            self.assertEqual(project['source']['text'],source)
            self.assertFalse(any(j['kind'].startswith('media_') for j in jobs))
            if mode!='wrong_speaker':
                note=[(j['kind'],j['stage'],str(j.get('error') or '')[:180]) for j in jobs[-5:]]
                self.assertTrue((flow.get('dialogue_localization') or {}).get('complete'),(flow.get('error'),note))
                if not only_language:self.assertEqual(flow['status'],'COMPLETED',(flow.get('error'),note))
            return provider,project,flow,jobs

    def test_both_entries_end_to_end_english_preserves_existing_line_and_reuses_partial(self):
        src=production_draft().replace('我随后核对。','I will check it later.')
        for immediate in (True,False):
            with self.subTest(immediate=immediate):
                provider,p,flow,jobs=self.run_case(src,'partial',immediate)
                self.assertEqual(flow['completed_scope'],'text')
                self.assertEqual(flow['dialogue_localization']['total'],5)
                self.assertEqual(len(p['storyboards']),3)
                self.assertEqual([len(req['unit_hashes']) for req in provider.requests],[5,1])
                self.assertIn('I will check it later.',p['draft']['text'])
                self.assertIn('▲方遥从盒子取出铜钥匙打开档案柜。',p['draft']['text'])
                self.assertEqual(p['draft']['text'].count('Now proceed.'),5)
                self.assertEqual(len(p['draft']['dialogue_translation']['records']),5)
                for j in jobs:
                    if j['kind']=='storyboard':
                        self.assertNotIn('我来登记。',str(j['request']['payload']['required_dialogue']))

    def test_language_split_after_three_has_a_distinct_scope_and_request(self):
        provider,p,flow,jobs=self.run_case(production_draft(),'invalid_three')
        self.assertEqual([len(r['unit_hashes']) for r in provider.requests],[6,6,6,3,3])
        self.assertEqual(flow['strategy_switches'][0]['strategy'],'split_batch')
        self.assertEqual(p['draft']['text'].count('Now proceed.'),6)

    def test_no_translation_when_already_matching(self):
        pr,p,flow,jobs=self.run_case(production_draft(),region='domestic')
        self.assertEqual(pr.requests,[])
        self.assertEqual(p['draft']['text'],production_draft())
        self.assertFalse(any(j['kind']=='dialogue_translate' for j in jobs))

    def test_locked_on_screen_text_and_explicit_reading(self):
        src=('第1集\n1-1 小屋 夜 内\n人物：田青、顾禾\n▲田青拿起纸条。\n'
             '屏幕文字：雨夜\n道具文字：“蓝色”\n田青（OS）：明天见。\n顾禾：（回头）All right.\n'
             '▲田青大声读出：“天亮再见。”\n广播（VO）：暂停营业。\n')
        pr,p,flow,jobs=self.run_case(src,only_language=True)
        self.assertEqual([row['original'] for req in pr.requests for row in req['payload']['units']],
                          ['明天见。','天亮再见。','暂停营业。'])
        self.assertEqual(p['draft']['text'],src.replace('明天见。','Now proceed.').replace('天亮再见。','Now proceed.').replace('暂停营业。','Now proceed.'))

    def test_chinese_selection_and_action_language(self):
        src=production_draft().replace('我来登记。','Let me register it.').replace('把档案册','把 A-23 档案册')
        pr,p,flow,jobs=self.run_case(src,region='domestic',only_language=True)
        self.assertEqual(p['draft']['text'],src.replace('Let me register it.','现在开始。'))
        self.assertEqual(len(pr.requests[0]['unit_hashes']),1)

    def test_invalid_translation_cannot_reach_catalog(self):
        src=production_draft()
        pr,p,flow,jobs=self.run_case(src,'wrong_speaker')
        self.assertEqual(flow['status'],'PAUSED')
        self.assertEqual(p['draft']['text'],src)
        self.assertFalse(any(j['kind']=='plan_catalog' for j in jobs))

    def test_blank_blocks_keep_source_ids_and_unicode_offsets_across_episodes(self):
        from storyboard_cursor import blocks_of, position
        source='\n\n'+production_draft().replace('\n','\n \t\n\n')+'　\n'
        project={'episodes':native.split_episodes(source)}
        before=[ep['text'] for ep in project['episodes']]
        self.assertEqual(''.join(before),source)
        turns=list(language.speech(project,project['episodes']))
        self.assertEqual(len(turns),6)
        for eid,pid,_,_,lo,hi,words in turns:
            ep=next(ep for ep in project['episodes'] if ep['id']==eid)
            draft=json.loads(native._draft_row(eid,native._row_spec(project,ep))['draft'])
            original=next(b for b in draft['blocks'] if b['id']==pid)
            self.assertIn(words,original['text'])
            self.assertEqual(source[lo:hi],words)
            active=blocks_of(draft)
            self.assertLess(len(active),len(draft['blocks']))
            with self.assertRaises(ValueError):
                position(len(draft['blocks']),active)
        self.assertEqual([ep['text'] for ep in project['episodes']],before)

    def test_blank_lines_survive_translation_and_complete_through_video_prompts(self):
        src='\n'+production_draft().replace('\n','\n\n')
        pr,p,flow,jobs=self.run_case(src)
        self.assertEqual(flow['completed_scope'],'text')
        self.assertEqual(len(p['storyboards']),3)
        self.assertEqual([len(req['unit_hashes']) for req in pr.requests],[6])
        self.assertEqual(p['draft']['text'].count('\n'),src.count('\n'))

    def test_target_language_with_spaced_script_skips_translation_and_reaches_catalog(self):
        src='\n'+production_draft().replace('\n','\n \t\n')
        pr,p,flow,jobs=self.run_case(src,immediate=False,region='domestic')
        self.assertEqual(pr.requests,[])
        self.assertEqual(p['draft']['text'],src)
        self.assertEqual(flow['completed_scope'],'text')
        self.assertTrue(any(job['kind']=='plan_catalog' for job in jobs))
