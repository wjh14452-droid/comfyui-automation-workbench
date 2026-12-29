"""Run the regular import, SQLite coordinator, provider and terminal verification."""
from collections import Counter
import copy
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from backend.auto_workflow import AutoWorkflow
from backend import continuous_text, receipt_delta, catalog_sparse
from backend.engine import Engine
from backend.provider import FixtureProvider,ProviderFailure
from backend.worker import Worker
from test_text_pipeline_contract import production_draft,OfflineTransport


class SwitchDirector(OfflineTransport):
    def __init__(self):
        super().__init__()
        self.calls_by_task=Counter()

    def dispatch(self, request, event_sink=None):
        pt=request['payload']
        if pt.get('episode_id')=='EP001' and (request.get('plan_contract') or pt.get('task')=='video_prompts'):
            kind='board' if request.get('plan_contract') else 'prompts'
            self.calls_by_task[kind]+=1
            if self.calls_by_task[kind]<=3:
                return {'raw':'{}','usage':{},'artifacts':{}}
        return super().dispatch(request,event_sink=event_sink)

    def adapt_wire_response(self,reply,payload,wire):
        if wire['name']=='scheduled_shots_v1':
            segments=[r['segment'] for r in reply['segments']]
            source={z['shot_references']['source_paragraph_ids'][0]:z for row in segments for z in [row['first_shot']]}
            looks=reply['appearance_candidates']
            reply.clear()
            reply['appearance_candidates']=looks
            for name, slots in payload['shooting_schedule'].items():
                data=reply[name]=dict(opening_frame_mode='independent',end_state=segments[-1]['end_state'])
                for key,slot in slots.items():
                    z=data[key]=copy.deepcopy(source[slot['paragraph_id']])
                    z['shot_references'].pop('source_paragraph_ids')
                    z.pop('scene_image_required')
                    lines=z.pop('dialogue')
                    if slot['speech_ref']:
                        voice=z['voice']=lines[0]
                        assert voice.pop('speech_ref')==slot['speech_ref']
        if wire['name']=='locked_video_prompts_by_id':
            segments=reply['segments']
            reply.clear()
            for item in segments:
                sid=item.pop('segment_id')
                reply[sid]=item



class Recovering(FixtureProvider):
    def __init__(self,failures):
        super().__init__()
        self.failures=list(failures)
        self.sent=[]

    def dispatch(self,request,event_sink=None):
        self.sent.append(copy.deepcopy(request))
        result=super().dispatch(request)
        if event_sink:event_sink('dispatch_started',{'physical':False,'provider':'fixture'})
        if self.failures:
            fault=self.failures.pop(0)
            if fault=='format':
                result['raw']='{}'
            else:
                raise ProviderFailure(fault,unknown=(fault=='incomplete_stream'),
                    artifacts={'diagnostic':{'category':fault,'request_sent':True}})
        if event_sink:
            event_sink('content_chunk',{'text':result['raw']})
            event_sink('terminal',result)
        return result


class ContinuousTests(unittest.TestCase):
    def run_flow(self,provider,immediate=True,*,interrupt=False,text=None,continuation=False):
        with tempfile.TemporaryDirectory(dir='tests/work') as tmp:
            engine=Engine(Path(tmp),provider=provider,seed=False)
            p=engine.create(dict(name='连续执行',source_kind='production_draft',source_text=text or production_draft(),
                            start_text_analysis=immediate))
            pid=p['id']
            auto=AutoWorkflow(engine)
            if not immediate:auto.start(pid,p['version'],production_entry=True,langgraph_enabled=continuation)
            with patch('backend.continuous_text.time',SimpleNamespace(time=lambda:time.time()+1000)):
                if interrupt:
                    with Worker(engine,provider=provider) as worker:
                        worker.run_once()
                    engine=Engine(Path(tmp),provider=provider,seed=False)
                    auto=AutoWorkflow(engine)
                with Worker(engine,provider=provider) as worker:
                    for _ in range(120):
                        worker.run_once()
                        flow=auto.for_project(pid)
                        if flow['status']!='ACTIVE':break
            with engine.store.read_context():
                db=engine.store.connection
                saved=json.loads(db.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()[0])
                raw=saved['auto_flows'][flow['id']]
                jobs=[json.loads(r[0]) for r in db.execute('SELECT document FROM jobs ORDER BY rowid')]
                self.assertEqual(db.execute('select count(*) from dispatches where physical>0').fetchone()[0],0)
            self.assertEqual(raw['run_policy'],continuous_text.POLICY)
            self.assertEqual(len({j['id'] for j in jobs}),len(jobs))
            self.assertFalse(any(j['kind'].startswith('media') for j in jobs))
            self.assertFalse(any(j['status']!='SUCCEEDED' and j.get('published') for j in jobs))
            return raw,jobs

    def test_three_different_failures_same_task_change_strategy_on_both_entries(self):
        for immediate,continuation in ((True,False),(False,False),(False,True)):
            with self.subTest(immediate=immediate,continuation=continuation):
                provider=Recovering(['incomplete_stream','format','incomplete_stream'])
                flow,jobs=self.run_flow(provider,immediate,interrupt=True,continuation=continuation)
                self.assertEqual(flow['status'],'COMPLETED',flow.get('error'))
                self.assertEqual(flow['completed_scope'],'text')
                self.assertFalse(flow.get("langgraph_enabled"))
                self.assertEqual(len(flow['strategy_switches']),1)
                event=flow['strategy_switches'][0]
                self.assertEqual(event['after'],3)
                self.assertEqual(event['source_job_id'],jobs[2]['id'])
                if len(jobs[0].get('batch_episode_ids') or [])>=2:
                    self.assertEqual(event['strategy'],'split_batch')
                    self.assertLess(len(jobs[3]['batch_episode_ids']),len(jobs[0]['batch_episode_ids']))
                else:
                    self.assertFalse(jobs[3]['request']['_transport_options']['stream'])
                self.assertFalse(flow.get('retry_authorizations'))
                self.assertFalse(flow.get('service_retry_deadlines'))

    def test_no_charge_loop_when_provider_unavailable_or_forbidden(self):
        flow,jobs=self.run_flow(Recovering(['quota_exhausted']))
        self.assertEqual((len(jobs),flow['status']),(1,'PAUSED'))
        short='【正式剧情】\n第1集\n1-1 月台 日 外\n人物：小杰\n▲小杰回头。\n小杰：快跟上。'
        flow,jobs=self.run_flow(Recovering(['incomplete_stream']*12),text=short)
        self.assertEqual((len(jobs),flow['status']),(6,'PAUSED'))
        self.assertEqual([e['after'] for e in flow['strategy_switches']],[3])
        self.assertEqual(jobs[3]['recovery_method'],'single_response')
        self.assertTrue(all(j['status']=='UNKNOWN' for j in jobs))

    def test_field_repair_is_local_and_rechecked(self):
        base={'assets':[{'name':'甲','items':[1,2]}],'a/b':1}
        req={receipt_delta.KEY:{'candidate':copy.deepcopy(base)}}
        changes=[{'op':'replace','path':'/assets/0/items/1','value_json':'8'},
                 {'op':'add','path':'/assets/0/items/-','value_json':'3'},
                 {'op':'remove','path':'/a~1b','value_json':'null'}]
        answer=json.loads(receipt_delta.assemble(req,json.dumps({'changes':changes})))
        self.assertEqual(answer,{'assets':[{'name':'甲','items':[1,8,3]}]})
        self.assertEqual(req[receipt_delta.KEY]['candidate'],base)
        for path in ('','/','/assets/-1','/assets/1','/assets/0/missing','/a~3b'):
            with self.subTest(path=path),self.assertRaises((KeyError,ValueError)):
                receipt_delta.assemble(req,json.dumps({'changes':[dict(changes[0],path=path)]}))

    def test_worker_respects_lowest_limit_and_distinct_episode(self):
        worker=object.__new__(Worker)
        worker.engine=SimpleNamespace(storyboard_parallel_limit=lambda p: 1 if p=='slow' else 5)
        jobs=[dict(kind='storyboard',project_id='p',episode_id=f'EP{i:03}',profile_id='fast') for i in range(7)]
        self.assertTrue(worker._can_run_with(jobs[4],jobs[:4]))
        self.assertFalse(worker._can_run_with(jobs[5],jobs[:5]))
        self.assertFalse(worker._can_run_with(jobs[0],jobs[:2]))
        self.assertFalse(worker._can_run_with(dict(jobs[2],profile_id='slow'),jobs[:2]))
        self.assertTrue(worker._can_run_with(dict(jobs[2],kind='video_prompts'),jobs[:2]))
        self.assertFalse(worker._can_run_with(dict(jobs[1],kind='video_prompts'),jobs[:2]))
        self.assertFalse(worker._can_run_with(dict(jobs[2],kind='video_prompts',episode_id=None),jobs[:2]))
        self.assertFalse(worker._can_run_with(dict(jobs[2],kind='video_prompts',project_id='other'),jobs[:2]))
        self.assertFalse(worker._can_run_with(dict(jobs[2],kind='video_prompts',profile_id='slow'),jobs[:2]))
        self.assertTrue(worker._can_run_with(dict(kind='media_video',project_id='other'),jobs[:5]))

    def test_director_and_expansion_switch_on_third_failure(self):
        provider=SwitchDirector()
        flow,jobs=self.run_flow(provider)
        self.assertEqual(provider.errors,[])
        self.assertEqual(flow['status'],'COMPLETED',[(j['kind'],j.get('error')) for j in jobs if j.get('error')][-5:])
        self.assertEqual(provider.calls_by_task,dict(board=4,prompts=4))
        self.assertEqual([t['strategy'] for t in flow['strategy_switches']],['scheduled_shots','keyed_prompts'])
        self.assertEqual([t['after'] for t in flow['strategy_switches']],[3,3])
        self.assertEqual({j['recovery_method'] for j in jobs if j.get('recovery_method') and j.get('published')},
                         {'scheduled_shots','keyed_prompts'})
        names={r[0] for r in provider.records}
        self.assertIn('scheduled_shots_v1',names)
        self.assertIn('locked_video_prompts_by_id',names)

    def test_staged_gap_has_to_own_the_entire_scene(self):
        from backend import text_atomic
        from test_catalog_gap_closure import CatalogGapClosureTests
        helper=CatalogGapClosureTests()
        st,entry,r,job=helper.prepared()
        look={'asset_type':'LOOK','asset_id':'LOOK_A','name':'战甲','parent_asset_id':'CHR_A','evidence':['EP001:P1']}
        wire=helper.wire(r,{'EP001:P1':('added',['LOOK_A']),'EP001:P3':('not_required',[])},[look])
        job.update(run_policy=continuous_text.POLICY,batch_policy=text_atomic.POLICY)
        parsed=helper.parse(job,wire)
        self.assertEqual(parsed['catalog_gap_resolution']['ready_scenes'],{'EP001':['EP001_S02']})
        self.assertNotIn('LOOK_A',{a['asset_id'] for a in parsed['frozen']['catalog']})
        job['catalog_coverage']=dict(resolved_count=1,pending_count=2,complete=False,error_count=0)
        text_atomic.require_complete(job,parsed)
        with self.assertRaises(ValueError):
            text_atomic.require_complete({**job,'run_policy':None},parsed)
        parsed['catalog_gap_resolution']['ready_scenes']={}
        with self.assertRaises(ValueError):
            text_atomic.require_complete(job,parsed)

    def test_gap_regroups_by_original_scene_even_if_hypothesis_changes(self):
        from unittest.mock import Mock
        from test_catalog_gap_closure import CatalogGapClosureTests
        st,entry,r,job=CatalogGapClosureTests().prepared()
        auto=AutoWorkflow.__new__(AutoWorkflow)
        auto._start_job=Mock(return_value={'job':{'id':'test-gap'},'project':{'version':1}})
        p={**job['input_snapshot'],'id':'PRJ_demo','version':1}
        flow=dict(id='auto-test',run_policy=continuous_text.POLICY)
        for index in range(4):
            entry['unresolved'][0]['description']='改写说明'+str(index)
            auto._submit_catalog_reconcile(flow,p,st['batches'])
        attempts=[c.args[1] for c in auto._start_job.call_args_list]
        self.assertEqual([len(a['catalog_gap_target_ids']) for a in attempts],[3,3,3,2])
        self.assertEqual([a.get('_focus_gap_scene') for a in attempts],[None,None,None,True])
        self.assertEqual(flow['strategy_switches'][0]['after'],3)

    def test_reviewed_wardrobe_cannot_replace_another_look_or_person(self):
        from backend.verified_looks import _bind
        base=dict(scene_id='1-1',source_end_id='P4',people=[
            dict(person_ref='A',presence_type='visible',look_refs=[]),
            dict(person_ref='B',presence_type='visible',look_refs=['L2'])])
        assets={'L1':dict(asset_type='LOOK',parent_asset_id='A'),
                'L2':dict(asset_type='LOOK',parent_asset_id='B'),
                'L3':dict(asset_type='LOOK',parent_asset_id='B')}
        ref=dict(target_ref='A',kind='MISSING_LOOK',outcome='added',asset_ids=['L1'],source_end_id='P4',
                 evidence=[dict(source_ref='EP001:P3')])
        bound=_bind(copy.deepcopy(base),[ref],assets)
        self.assertEqual([p['look_refs'] for p in bound['people']],[['L1'],['L2']])
        for update in ({'asset_ids':['L2']},{'asset_ids':['L1','L2']},{'kind':'MISSING_CHARACTER'},
                       {'source_end_id':'P2'},{'target_ref':'B','asset_ids':['L3']},{'evidence':[]}):
            self.assertIsNone(_bind(copy.deepcopy(base),[{**ref,**update}],assets))

    def test_scene_look_is_grounded_in_a_common_source_paragraph(self):
        from backend.verified_looks import bind_exact_evidence
        blocks={'P1':{'kind':'action'},'P2':{'kind':'action'}}
        fields=dict(asset_type='LOOK',parent_asset_id='A',evidence=['EP001:P1'])
        assets=[dict(asset_id='A',asset_type='CHARACTER',evidence=['EP001:P1']),
                dict(fields,asset_id='A1'),dict(fields,asset_id='A2',evidence=['EP001:P2'])]
        r=dict(person_ref='A',presence_type='visible',look_refs=[])
        def attempt(*,catalog=assets,person=r,paragraph='P1',issues=(),writable=None):
            subject=copy.deepcopy(person)
            entry=dict(scenes=[dict(scene_id='1-1',source_paragraph_ids=[paragraph],people=[subject])],
                       unresolved=list(issues))
            proof=bind_exact_evidence('EP001',entry,catalog,blocks,writable)
            self.assertEqual(bool(proof),person['look_refs']!=subject['look_refs'])
            return subject['look_refs']
        self.assertEqual(attempt(),['A1'])
        self.assertEqual(attempt(paragraph='P2'),[])
        self.assertEqual(attempt(catalog=assets+[dict(fields,asset_id='A3')]),[])
        self.assertEqual(attempt(person=dict(r,presence_type='mentioned')),[])
        self.assertEqual(attempt(person=dict(r,look_refs=['A2'])),['A2'])
        self.assertEqual(attempt(writable={'1-2'}),[])
        hint=dict(kind='MISSING_LOOK',target_ref='A',source_evidence_ids=['P1'])
        self.assertEqual(attempt(issues=[hint]),[])

    def test_partial_and_whole_gap_failures_share_one_counter(self):
        from unittest.mock import Mock
        from test_catalog_gap_closure import CatalogGapClosureTests
        st,entry,r,job=CatalogGapClosureTests().prepared()
        auto=AutoWorkflow.__new__(AutoWorkflow)
        auto._start_job=Mock(return_value={'job':{'id':'new'},'project':{'version':1}})
        auto._unresolved_reference_batches=Mock(return_value=st['batches'])
        p={**job['input_snapshot'],'id':'PRJ_demo','version':1}
        flow=dict(id='mixed',run_policy=continuous_text.POLICY)
        for _ in range(3):auto._submit_catalog_reconcile(flow,p,st['batches'])
        from backend.catalog_gap_closure import targets
        gaps=list(targets(st,list(st['batches'][0]['source_versions']),remaining=True).values())
        job=dict(id='new',kind='plan_catalog',catalog_reconcile=True,status='FAILED',
            project_id=p['id'],stage='response_format',request=dict(payload=dict(gap_targets=gaps)))
        auto.store=Mock()
        auto.store.state={'jobs':{'new':job}}
        auto._start_job.return_value={'job':{'id':'focused'},'project':{'version':2}}
        with patch.object(continuous_text,'_current',return_value=True),patch('backend.maintenance.require_writable'):
            self.assertTrue(continuous_text.advance(auto,flow,p,['new']))
        self.assertTrue(auto._start_job.call_args.args[1]['_focus_gap_scene'])
        self.assertEqual(flow['strategy_switches'][0]['after'],3)
        self.assertEqual(flow['job_id'],'focused')
        self.assertEqual(job['batch_retry_id'],'focused')

    def test_same_person_replay_retrieves_only_prior_confirmed_locations(self):
        from backend.gap_continuity import history
        def scene(ref,place,actor='A'):
            return dict(scene_id=ref,place=place,source_paragraph_ids=['P1'],people=[
                dict(person_ref=actor,location_refs=[place],presence_type='visible',look_refs=['X'])])
        episodes={'EP001':{'scenes':[scene('1-1','L'),scene('1-2','K'),scene('1-3','L','B')]},
                  'EP002':{'scenes':[scene('2-1','L')]},'EP003':{'scenes':[scene('3-1','L')]}}
        versions={k:'valid' for k in episodes}
        versions2={**versions,'EP002':'removed'}
        p={'planning_staging':dict(frozen=dict(source_versions=versions),batches=[
            dict(source_versions=versions2,relationships={'episodes':episodes})])}
        t=dict(gap_id='gap',kind='MISSING_LOOK',target_person_ref='A',
               episode_id='EP003',scene_id='3-1',current_location_refs=['L'])
        def sources(project,ids):
            self.assertEqual(ids,{'EP001'})
            return [dict(episode_id='EP001',locked_version='valid',draft={'blocks':[
                dict(id='P1',kind='action',text='举手'),dict(id='P2',kind='action',text='旁白')]})]
        rows=history(p,[t],sources)['gap']
        self.assertEqual([(x['scene'],x['actions']) for x in rows],[('1-1',['举手'])])

    def test_no_progress_heartbeat_timeout_keeps_partial_receipt(self):
        from backend.provider import RealProvider,ProviderFailure
        clock=[1.]
        class Stream:
            headers={'Content-Type':'text/event-stream'}
            status=200
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def __iter__(self):
                yield b'data: {"choices":[{"delta":{"content":"abc"}}]}'
                clock[0]+=240
                yield b'data: {"choices":null}'
                clock[0]+=61
                yield b': heartbeat'
                raise AssertionError('still receiving stale heartbeats')
        provider=RealProvider(profile_loader=lambda _:dict(endpoint='https://offline.invalid/v1',model='test',key='offline'))
        with patch('urllib.request.build_opener') as op,patch('backend.provider.time.monotonic',side_effect=lambda:clock[0]):
            op.return_value.open.return_value=Stream()
            with self.assertRaises(ProviderFailure) as ctx:
                provider.dispatch(dict(system='test',payload={}))
        issue=ctx.exception.artifacts['diagnostic']
        self.assertEqual(issue['category'],'timeout')
        self.assertTrue(ctx.exception.unknown)
        self.assertEqual(issue['partial_content_chars'],3)

    def test_progress_refreshes_idle_budget_and_done_exits_immediately(self):
        from backend.provider import RealProvider
        clock=[0.]
        class Stream:
            headers={'Content-Type':'text/event-stream'}
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def __iter__(self):
                for part in '{}':
                    clock[0]+=280
                    yield b': normal heartbeat'
                    yield ('data: '+json.dumps({'choices':[{'delta':{'content':part}}]})).encode()
                yield b'data: {"choices":[],"usage":{"total_tokens":99}}'
                yield b'data: [DONE]\n'
                yield b'\n'
                raise AssertionError('waiting for a socket close after DONE')
        provider=RealProvider(profile_loader=lambda _:dict(endpoint='https://offline.invalid/v1',model='test',key='offline'))
        with patch('urllib.request.build_opener') as op,patch('backend.provider.time.monotonic',side_effect=lambda:clock[0]):
            op.return_value.open.return_value=Stream()
            result=provider.dispatch(dict(system='test',payload={}))
        self.assertEqual(result['raw'],'{}')
        self.assertEqual(result['usage']['total_tokens'],99)

    def test_retry_counts_committed_siblings_without_advancing_input_version(self):
        from unittest.mock import Mock
        manager=Mock()
        p={'episodes':[{'id':'E1'},{'id':'E2'},{'id':'E3'}],'version':4}
        f={'stage':'storyboard','index':1,'version':3}
        with patch('backend.text_completion.needs_board',side_effect=lambda p,e:e=='E2'):
            continuous_text.refresh_count(manager,f,p)
        self.assertEqual((f['index'],f['version']),(2,3))
        f.update(stage='video_prompts',index=0)
        with patch('backend.storyboard_expansion.scheduled_missing_segments',return_value=['E2','E3']):
            continuous_text.refresh_count(manager,f,p)
        self.assertEqual((f['index'],f['version']),(1,3))

    def test_interleaved_episode_pipeline_restarts_from_persisted_coverage(self):
        from backend.episode_pipeline import CONTRACT,choose
        provider=Recovering([])
        with tempfile.TemporaryDirectory(dir='tests/work') as tmp:
            def open_engine():
                return Engine(Path(tmp),provider=provider,seed=False)
            engine=open_engine()
            p=engine.create(dict(name='逐集交付',source_kind='production_draft',source_text=production_draft(),
                                 start_text_analysis=True))
            pid=p['id']
            batches=[]
            restarted=False
            for step in range(35):
                with Worker(engine,provider=provider) as worker:
                    tasks=worker._claim_jobs()
                    lane=[(j['kind'],j.get('episode_id')) for j in tasks if j['kind'] in continuous_text.EPISODE_KINDS]
                    if lane:
                        self.assertEqual(len(lane),len({eid for _,eid in lane}))
                        self.assertLessEqual(len(lane),2)
                        batches.append(lane)
                    for j in tasks:worker._execute_job(j)
                active=AutoWorkflow(engine).for_project(pid)
                if not restarted and batches:
                    engine=open_engine()
                    restarted=True
                if active['status']!='ACTIVE':break
            self.assertEqual(active['status'],'COMPLETED',(batches,active.get('error')))
            self.assertEqual(active.get('episode_pipeline'),CONTRACT)
            self.assertTrue(restarted)
            self.assertTrue(any(len({kind for kind,_ in batch})==2 for batch in batches),batches)
            self.assertEqual(Counter(row for b in batches for row in b),
                 Counter((kind,'EP00'+str(i)) for kind in continuous_text.EPISODE_KINDS for i in range(1,4)))
            self.assertEqual(active['episode_progress']['prompt_episodes'],3)
            self.assertEqual(active['episode_progress']['segments'],active['episode_progress']['prompt_segments'])
            self.assertEqual(active['completed_scope'],'text')
            self.assertEqual(list(choose(['E2','E3'],{'E1':['S1']},{'E2'},['storyboard'],1)),[('video_prompts','E1')])
            self.assertEqual(list(choose(['E2'],{'E1':['S1']},{'E1'},['video_prompts'],1)),[('storyboard','E2')])
