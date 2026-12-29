"""Exercise changed wire assignments, persisted counters and application restart."""
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from jsonschema import Draft202012Validator

from backend import gap_choices,continuous_text,scene_resolution
from backend.auto_workflow import AutoWorkflow
from backend.engine import Engine
from backend.provider import RealProvider
from backend.worker import Worker
from test_scene_resolution import prepared
from test_catalog_gap_recovery_consistency import parse
from test_timed_text_contract import TimedTransport,production_draft

class FailingScene(TimedTransport):
    def __init__(self,failures=3):
        super().__init__()
        self.failures=failures
        self.requests=[]
        self.claim={}
        self.response=None

    def adapt_wire_response(self,reply,payload,wire):
        if 'relationships' in reply and 'EP001' in reply['relationships']['episodes']:
            ep=reply['relationships']['episodes']['EP001']
            if not self.claim:
                src=next(s for s in payload['confirmed_sources'] if s['episode_id']=='EP001')
                pid=next(b['id'] for b in src['draft']['blocks'] if '中庭' in b.get('text',''))
                self.claim=dict(kind='MISSING_LOCATION',target_ref='中庭',source_evidence_ids=[pid],description='缺少可见的中庭')
                ep['unresolved'].append(deepcopy(self.claim))
            elif self.response:
                sc=ep['scenes'][0]
                sc['location_refs'].append(self.response)
                sc['location_evidence']=[dict(location_ref=self.response,source_evidence_ids=self.claim['source_evidence_ids'])]
            return
        return super().adapt_wire_response(reply,payload,wire)

    def answer(self,request,payload,wire):
        if len(self.requests)<=self.failures:
            result={}
        else:
            target=payload['questions']['Q1']
            self.response=request[gap_choices.KEY]['items']['Q1']['create_id']
            result={'Q1':dict(choice='CREATE',source_ref=target['source_evidence_ids'][0],reason='本场从窗内看到中庭。',
                              name='中庭',description='窗口外的中庭。',design='中央留出通行空间。')}
            Draft202012Validator(wire['schema']).validate(result)
        return result

    def dispatch(self,request,event_sink=None):
        if not request.get('catalog_gap_contract'):return super().dispatch(request,event_sink=event_sink)
        def exchange(req,timeout):
            body=json.loads(req.data)
            wire=body['response_format']['json_schema']
            payload=json.loads(body['messages'][1]['content'])
            self.requests.append((wire['name'],payload))
            result=self.answer(request,payload,wire)
            data={'choices':[{'message':{'content':json.dumps(result,ensure_ascii=False)},'finish_reason':'stop'}]}
            reader=io.BytesIO(json.dumps(data,ensure_ascii=False).encode())
            reader.headers={'Content-Type':'application/json'}
            reader.status=200
            return reader
        client=RealProvider(lambda cfg:{**cfg,'key':'offline-test','endpoint':'https://disabled.invalid/v1'})
        with patch('urllib.request.build_opener') as opener:
            opener.return_value.open.side_effect=exchange
            reply=client.dispatch(request)
            opener.return_value.open.assert_called_once()
        if event_sink:
            event_sink('content_chunk',{'text':reply['raw']})
            event_sink('terminal',reply)
        return reply

def drive(wire,text,*,restart=(2,3,4)):
    provider=SimpleNamespace(profile=wire.profile,dispatch=wire.dispatch)
    with tempfile.TemporaryDirectory(dir='tests/work') as tmp:
        def reopen():return Engine(Path(tmp),provider=provider,seed=False)
        engine=reopen()
        pid=engine.create(dict(name='离线恢复',source_kind='production_draft',source_text=text,start_text_analysis=True))['id']
        restarted=set()
        for _ in range(120):
            with Worker(engine,provider=provider) as w:
                w.run_once()
            flow=AutoWorkflow(engine).for_project(pid)
            if flow['status']!='ACTIVE':break
            if len(wire.requests) in restart and len(wire.requests) not in restarted:
                restarted.add(len(wire.requests))
                engine=reopen()
        engine=reopen()
        with engine.store.read_context():
            db=engine.store.connection
            flows=json.loads(db.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()[0])['auto_flows']
            records=[json.loads(r[0]) for r in db.execute('SELECT document FROM jobs ORDER BY rowid')]
            project=json.loads(db.execute('SELECT document FROM projects WHERE id=?',(pid,)).fetchone()[0])
            assert not db.execute('SELECT 1 FROM dispatches WHERE physical>0').fetchone()
            assert not db.execute("SELECT 1 FROM jobs WHERE kind LIKE 'media_%'").fetchone()
        return flows[flow['id']],records,project,restarted

def draft():
    return production_draft().replace('▲方遥从盒子','▲方遥透过侧窗看见中庭，随后从盒子')

class SwitchTests(unittest.TestCase):
    def test_restart_three_failures_one_scene_and_finish(self):
        wire=FailingScene()
        flow,jobs,p,restarts=drive(wire,draft())
        failures=[(j['kind'],j.get('error','') and j['error'][:200]) for j in jobs if j['status']!='SUCCEEDED']
        self.assertEqual(flow['status'],'COMPLETED',(flow.get('error'),failures,wire.errors))
        self.assertEqual([k for k,d in wire.requests],['r52_relationship_catalog_gap']*3+['r52_scene_choices_v1'])
        self.assertEqual(restarts,{2,3,4})
        self.assertEqual([len(pl['gap_targets']) for _,pl in wire.requests[:3]],[1]*3)
        self.assertNotIn('gap_targets',wire.requests[3][1])
        self.assertEqual(len(failures),3)
        self.assertEqual(flow['completed_scope'],'text')
        self.assertEqual(len(flow['strategy_switches']),1)
        self.assertEqual(flow['strategy_switches'][0]['after'],3)
        self.assertEqual(flow['strategy_switches'][0]['strategy'],'scene_choices')
        result=next(j for j in jobs if j['request'].get(gap_choices.KEY))
        self.assertIn('Q1',json.loads(result['artifacts']['scene_choices_raw']))
        self.assertIn('gap_results',json.loads(result['raw']))
        self.assertEqual(sum(a['asset_id']==wire.response for a in p['assets']),1)
        self.assertEqual(len(p['storyboards']),3)
        self.assertFalse(p['relationships']['episodes']['EP001'].get('unresolved'))

    def test_identity_reuse_choices_cannot_escape_owner_or_scope(self):
        j,_,_=prepared('▲Evan抬起手。',layer='PRESENT',location=False)
        req=j['request']
        gap_choices.attach(req,j['input_snapshot']['planning_staging'])
        frozen=deepcopy(req)
        packet=gap_choices.outgoing(req)
        self.assertEqual(req,frozen)
        entry=packet['payload']['questions']['Q1']
        self.assertEqual(entry['choices'],{'USE_1':dict(id='LOOK_001',name='短夹克')})
        valid=dict(choice='USE_1',source_ref='EP001:P3',reason='同一人物。')
        for change in (dict(choice='USE_2'),dict(choice='LOC_001'),dict(source_ref='EP001:P4'),dict(choice='CREATE')):
            with self.assertRaises(ValueError):gap_choices.assemble(req,json.dumps({'Q1':{**valid,**change}}))
        reply=gap_choices.assemble(req,json.dumps({'Q1':valid}))
        result=parse(j,json.loads(reply))
        self.assertEqual(result['catalog_gap_resolution']['results'][0]['asset_ids'],['LOOK_001'])

    def test_unrelated_open_cast_and_reference_keep_frozen_protocol(self):
        from test_catalog_gap_closure import CatalogGapClosureTests
        st,entry,req,j=CatalogGapClosureTests().prepared()
        gap_choices.attach(req,st)
        wire=gap_choices.outgoing(req)
        self.assertTrue(req[gap_choices.KEY]['indexed'])
        self.assertEqual(wire['response_format']['json_schema']['name'],'r52_scene_choices_v1')
        self.assertEqual([r['gap_id'] for r in wire['payload']['gap_targets']],['Q1','Q2','Q3'])
        sample=dict(gap_results={k:dict(outcome='unresolved',asset_ids=[],reason='未知',
            evidence=v['source_evidence_ids'][0]) for k,v in zip(('Q1','Q2','Q3'),req['payload']['gap_targets'])},
            new_assets=[],existing_updates=[])
        Draft202012Validator(wire['response_format']['json_schema']['schema']).validate(sample)
        native=json.loads(gap_choices.assemble(req,json.dumps(sample)))
        self.assertEqual(set(native['gap_results']),{r['gap_id'] for r in req['payload']['gap_targets']})
        with self.assertRaises(ValueError):parse(j,native)

class MemoryPair(TimedTransport):
    """Omit a real memory background and a disguised performer's LOOK together."""
    def __init__(self):
        super().__init__()
        self.requests=[]

    def adapt_wire_response(self,reply,payload,wire):
        if 'relationships' not in reply or 'EP001' not in reply['relationships']['episodes']:
            return super().adapt_wire_response(reply,payload,wire)
        self.requests.append(wire['name'])
        ep=reply['relationships']['episodes']['EP001']
        if len(self.requests)>1:raise AssertionError('已决定的场次不应再交给接口。')
        src=next(s for s in payload['confirmed_sources'] if s['episode_id']=='EP001')
        ids=src['draft']['blocks']
        def pid(marker):
            return next(b['id'] for b in ids if marker in b.get('text',''))
        sc=ep['scenes'][0]
        who=next(a['asset_id'] for a in payload['catalog'] if a['asset_type']=='CHARACTER' and a['name']=='方遥')
        actor=deepcopy(next(p for p in sc['people'] if p['person_ref']==who))
        actor.update(look_refs=[],presence_rule='本人乔装。')
        action=pid('敬礼')
        memory={**deepcopy(sc),'scene_id':'MEM','place':'地点未指明','time_layer':'FLASHBACK','people':[actor],
                'source_end_id':pid('闪回结束'),'source_evidence_ids':[action],'prop_refs':[],'return_to':None}
        after={**deepcopy(sc),'scene_id':'BACK','return_to':sc['scene_id'],'source_evidence_ids':[pid('回到现实')],'prop_refs':[]}
        sc.update(source_end_id=pid('铜钥匙'),return_to='OTHER_EPISODE')
        ep['scenes']=[sc,memory,after]
        ep['unresolved']=[dict(kind='MISSING_LOCATION',target_ref='敬礼',source_evidence_ids=[action],description='回忆里没有指定地点。'),
                          dict(kind='MISSING_LOOK',target_ref=who,source_evidence_ids=[action],description='本人乔装为信使。')]

class PairedWorkflowTests(unittest.TestCase):
    def test_two_missing_assets_rebound_without_a_paid_round_trip(self):
        text=production_draft().replace('▲方遥从盒子取出铜钥匙打开档案柜。','▲方遥从盒子取出铜钥匙打开档案柜。\n'
              '▲闪回开始。\n▲方遥乔装成信使，抬手敬礼。\n▲闪回结束。\n▲回到现实，方遥站定。')
        provider=MemoryPair()
        flow,jobs,p,restarts=drive(provider,text,restart=(1,))
        failures=[(j['kind'],j.get('error','') and j['error'][:260]) for j in jobs if j['status']!='SUCCEEDED']
        self.assertEqual(flow['status'],'COMPLETED',(flow.get('error'),failures,provider.errors))
        self.assertEqual(restarts,{1})
        self.assertEqual(len(provider.requests),1)
        self.assertEqual(failures,[])
        local=[j for j in jobs if (j.get('artifacts') or {}).get('provider','').startswith('local_verified_')]
        self.assertEqual([j['artifacts']['provider'] for j in local],['local_verified_gaps','local_verified_looks'])
        self.assertTrue(all(j['published'] and not j.get('usage') for j in local))
        rows=p['relationships']['episodes']['EP001']['scenes']
        self.assertIsNone(rows[0]['return_to'])
        self.assertEqual(rows[2]['return_to'],rows[0]['scene_id'])
        self.assertEqual(rows[0]['location_refs'],rows[2]['location_refs'])
        self.assertNotEqual(rows[1]['location_refs'],rows[0]['location_refs'])
        self.assertEqual(rows[1]['people'][0]['location_refs'],rows[1]['location_refs'])
        self.assertEqual(len(p['storyboards']),3)

class MixedLookScene(FailingScene):
    """Send only the creative design; retain a proven disguise in the same scene."""
    def __init__(self,failures=0):
        super().__init__(failures)
        self.actors={}
        self.claims=[]

    def adapt_wire_response(self,reply,payload,wire):
        if 'relationships' not in reply or 'EP001' not in reply['relationships']['episodes']:
            return TimedTransport.adapt_wire_response(self,reply,payload,wire)
        ep=reply['relationships']['episodes']['EP001']
        self.actors={a['name']:a['asset_id'] for a in payload['catalog'] if a['asset_type']=='CHARACTER'}
        if self.claims:
            raise AssertionError('已验收的同场两人应直接回填')
        src=next(s for s in payload['confirmed_sources'] if s['episode_id']=='EP001')
        for who,token in [('方遥','婚礼西服'),('罗晴','乔装成信使')]:
            owner=self.actors[who]
            row=next(p for p in ep['scenes'][0]['people'] if p['person_ref']==owner)
            row['look_refs']=[]
            row['presence_rule']=token
            pid=next(b['id'] for b in src['draft']['blocks'] if token in b.get('text',''))
            self.claims.append(dict(kind='MISSING_LOOK',target_ref=owner,source_evidence_ids=[pid],description=token))
        ep['unresolved']=deepcopy(self.claims)

    def answer(self,request,payload,wire):
        from backend.catalog_contract import encode_catalog
        if len(self.requests)<=self.failures:return {}
        if 'questions' in payload:
            key,target=next(iter(payload['questions'].items()))
            assert len(payload['questions'])==1 and target['target_person_ref']==self.actors['方遥']
            result={key:dict(choice='CREATE',source_ref=target['source_evidence_ids'][0],
                        look_slot='SPECIAL_WEDDING',name='深灰婚礼西服',description='礼仪正装',
                        design='深灰西服',reason='原稿婚礼服装')}
        else:
            target,=payload['gap_targets']
            assert target['target_person_ref']==self.actors['方遥']
            aid=payload['new_id_starts']['LOOK']
            refs=target['source_evidence_ids']
            design=scene_resolution.asset(aid,'LOOK','深灰婚礼西服',target,refs,
                        dict(look_slot='SPECIAL_WEDDING',description='礼仪正装',wardrobe_base='深灰西服'))
            design['definition']['usage_rules'].pop('phases')
            result=encode_catalog(dict(new_assets=[design],existing_updates=[]),request['catalog_wire_contract'])
            result['gap_results']={target['gap_id']:scene_resolution.outcome('added',[aid],refs,'原稿婚礼服装')}
        Draft202012Validator(wire['schema']).validate(result)
        return result


class MixedLookWorkflow(unittest.TestCase):
    def test_one_shared_scene_two_owners_both_strategies(self):
        text=production_draft().replace('▲方遥从盒子取出铜钥匙打开档案柜。','▲方遥和同伴一同出现，两人都是婚礼西服。\n'
              '▲罗晴乔装成信使，推开门。\n▲方遥从盒子取出铜钥匙打开档案柜。')
        for n in (0,3):
            with self.subTest(failures=n):
                wire=MixedLookScene(n)
                flow,jobs,p,restarts=drive(wire,text,restart=range(1,n+2))
                failures=[(j['kind'],str(j.get('error') or '')[:135]) for j in jobs if j['status']!='SUCCEEDED']
                self.assertEqual(flow['status'],'COMPLETED',(flow.get('error'),failures[:5],wire.errors[:2]))
                self.assertEqual(len(failures),n)
                self.assertEqual(len(wire.requests),n+1)
                self.assertEqual(restarts,set(range(1,n+2)))
                issued=next((body,schema) for name,_,_,body,schema in wire.records
                             if name=='timed_script_v2' and body['episode_id']=='EP001')
                body,schema=issued
                candidates=schema['properties']['appearance_candidates']
                self.assertEqual(candidates['items']['properties']['binding_ref']['enum'],
                                 body['appearance_candidate_binding_refs'])
                for ref in body['appearance_candidate_binding_refs']:
                    self.assertTrue(Draft202012Validator(candidates['items']).is_valid(
                        dict(binding_ref=ref,text_description='Appearance as issued.')))
                self.assertFalse(Draft202012Validator(candidates['items']).is_valid(
                        dict(binding_ref='BIND_NOT_ISSUED',text_description='Wrong owner.')))
                first=wire.requests[0][1]
                self.assertEqual(len(first['gap_targets']),1)
                self.assertNotIn(wire.actors['罗晴'],first['wardrobe_inventory'])
                if n:self.assertEqual(wire.requests[-1][0],'r52_scene_choices_v1')
                complete,=[j for j in jobs if j.get('catalog_reconcile') and j.get('published')]
                self.assertEqual(len(json.loads(complete['raw'])['gap_results']),2)
                field='scene_choices_raw' if n else 'scene_remaining_raw'
                self.assertIn(field,complete['artifacts'])
                self.assertEqual(len(p['storyboards']),3)
                self.assertEqual(flow['completed_scope'],'text')
                people=p['relationships']['episodes']['EP001']['scenes'][0]['people']
                for who in ('罗晴','方遥'):
                    self.assertTrue(next(row for row in people if row['person_ref']==wire.actors[who])['look_refs'])


class QuotaScene(FailingScene):
    def dispatch(self,request,event_sink=None):
        if request.get(gap_choices.KEY):
            from backend.provider import ProviderFailure
            self.requests.append(('QUOTA',{}))
            if event_sink:event_sink('dispatch_started',{'physical':False,'provider':'fixture'})
            raise ProviderFailure('quota_exhausted',unknown=False,
                artifacts={'diagnostic':{'category':'quota_exhausted','request_sent':True}})
        return super().dispatch(request,event_sink=event_sink)

class RecoveryRoutes(unittest.TestCase):
    def test_quota_after_switch_stays_paused(self):
        wire=QuotaScene()
        flow,jobs,project,_=drive(wire,draft())
        self.assertEqual(flow['status'],'PAUSED')
        self.assertEqual(flow['account_hold']['category'],'quota_exhausted')
        self.assertEqual([k for k,v in wire.requests],['r52_relationship_catalog_gap']*3+['QUOTA'])
        self.assertFalse([j for j in jobs if j['status']=='QUEUED'])
        self.assertFalse(project.get('storyboards'))

    def setup_run(self):
        from test_catalog_gap_closure import CatalogGapClosureTests
        st,entry,req,j=CatalogGapClosureTests().prepared()
        auto=AutoWorkflow.__new__(AutoWorkflow)
        auto.engine=SimpleNamespace(langgraph_automatic=True)
        p={**j['input_snapshot'],'id':'PRJ_Offline','version':1}
        f=dict(id='offline-test',run_policy=continuous_text.POLICY,langgraph_enabled=True,
               project_id=p['id'],status='ACTIVE',plan_phase='catalog',stage='plan')
        auto.store=SimpleNamespace(root=Path('.'),state={'jobs':{}})
        self.calls=[]
        def start(pid,body):
            self.calls.append(body)
            q=deepcopy(req)
            q['payload']['gap_targets']=[t for t in q['payload']['gap_targets'] if t['gap_id'] in body['catalog_gap_target_ids']]
            if body.get('_focus_gap_scene'):gap_choices.attach(q,st)
            job=dict(id='j'+str(len(self.calls)),kind='plan_catalog',project_id=pid,request=q,status='FAILED',
                     stage='response_format',catalog_reconcile=True,base_version=1)
            auto.store.state['jobs'][job['id']]=job
            return {'job':job,'project':{'version':1}}
        auto._start_job=start
        auto._unresolved_reference_batches=Mock(return_value=st['batches'])
        return auto,p,f,st

    def test_failed_receipt_without_progress_restored_once(self):
        auto,p,f,st=self.setup_run()
        auto._submit_catalog_reconcile(f,p,st['batches'])
        j=auto.store.state['jobs'][f['job_id']]
        j['run_attempts']={'transport':1,'correction':1}
        f.pop('catalog_gap_progress')
        for _ in range(2):
            self.assertEqual({x['attempts'] for x in continuous_text._gap_counters(f,j).values()},{3})
        with patch.object(continuous_text,'_current',return_value=True),patch('backend.maintenance.require_writable'):
            continuous_text.advance(auto,f,p,[j['id']])
        self.assertTrue(self.calls[-1].get('_focus_gap_scene'))
        self.assertEqual(f['strategy_switches'][0]['after'],3)

    def test_restart_schedule_uses_same_counter_and_skips_completed(self):
        from backend.text_dispatch import _schedule_plan
        auto,p,f,st=self.setup_run()
        auto._advance_catalog_review=Mock(return_value=False)
        for _ in range(3):auto._submit_catalog_reconcile(f,p,st['batches'])
        f['job_id']=None
        with patch('backend.production_localization.schedule',return_value=False),patch('backend.flow_planning.discard_stale_planning',return_value=False):
            auto.store.checkpoint=Mock()
            _schedule_plan(auto,f,p,{})
            self.assertTrue(self.calls[-1]['_focus_gap_scene'])
            auto._unresolved_reference_batches.return_value=[]
            f['job_id']=None
            _schedule_plan(auto,f,p,{})
        self.assertEqual(len(self.calls),4)
        self.assertEqual(f['plan_phase'],'relationships')
        self.assertFalse(f.get('catalog_reconcile_active'))

    def test_exhausted_scene_cannot_consume_an_independent_scene(self):
        auto,p,f,st=self.setup_run()
        for _ in range(continuous_text.ATTEMPT_LIMIT):auto._submit_catalog_reconcile(f,p,st['batches'])
        j=auto.store.state['jobs'][f['job_id']]
        old_ids=self.calls[-1]['catalog_gap_target_ids']
        self.assertEqual(len(old_ids),2)
        with patch.object(continuous_text,'_current',return_value=True),patch('backend.maintenance.require_writable'):
            continuous_text.advance(auto,f,p,[j['id']])
        self.assertEqual(f['status'],'ACTIVE')
        self.assertEqual(f['catalog_gap_deferred_scenes'][0]['scene_id'],'EP001_S01')
        self.assertEqual(len(self.calls[-1]['catalog_gap_target_ids']),1)
        self.assertFalse(set(old_ids)&set(self.calls[-1]['catalog_gap_target_ids']))
        self.assertEqual(f['automatic_recoveries']['scene_choices'],1)
        self.assertNotIn('batch_stopped_job_id',f)

    def test_reassembly_honours_the_original_memory_boundary(self):
        from backend.catalog_gap_replay import revalidate
        j,src,entry=prepared()
        p=j['input_snapshot']
        before=deepcopy(p)
        answer=scene_resolution.derive(j)
        j.update(raw=json.dumps(answer),published=True)
        replay=revalidate(Engine.__new__(Engine),p,j)
        self.assertIsNotNone(replay)
        self.assertEqual(p,before)
        result,applied=replay
        self.assertTrue(any(x.get('isolated_background') for x in result['catalog_gap_resolution']['decisions'].values()))
        self.assertEqual(applied['gap_results'],answer['gap_results'])
        entry['scenes'][1]['location_refs']=[]
        self.assertIsNone(revalidate(Engine.__new__(Engine),p,j))
