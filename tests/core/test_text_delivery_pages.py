"""Exercise the production serializer and SQLite with an in-memory HTTP exchange."""
from collections import Counter
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend import text_delivery_pages as pages, continuous_text, scheduled_shots
from backend.auto_workflow import AutoWorkflow
from backend.engine import Engine
from backend.provider import ProviderFailure
from backend.worker import Worker
from test_timed_text_contract import TimedTransport,production_draft


class Repeat(TimedTransport):
    def __init__(self,mode):
        super().__init__()
        self.counts=Counter()
        self.mode=mode

    def dispatch(self,request,event_sink=None):
        p=request['payload']
        if p.get('episode_id')=='EP001' and (request.get('plan_contract') or p.get('task')=='video_prompts'):
            kind='storyboard' if request.get('plan_contract') else 'video_prompts'
            self.counts[kind]+=1
            if self.mode=='second-page' and self.counts[kind]==5:
                return {'raw':'{}','usage':{},'artifacts':{}}
            if self.counts[kind]<=3:
                if self.mode=='format':
                    return {'raw':'{}','usage':{},'artifacts':{}}
                raise ProviderFailure('模拟暂时不可用',artifacts={'diagnostic':{'http_status':503,'category':'upstream_unavailable'}})
        return super().dispatch(request,event_sink=event_sink)

    def adapt_wire_response(self,reply,payload,wire):
        name=wire['name']
        if not name.startswith(('director_single_segment','prompt_single_segment','director_segment_page','prompt_segment_page')):
            return super().adapt_wire_response(reply,payload,wire)
        board=name.startswith('director_')
        super().adapt_wire_response(reply,payload,{'name':'timed_script_v2' if board else 'locked_video_prompts_by_id'})
        ids=list(payload['shooting_schedule']) if board else [r['segment_id'] for r in payload['segments']]
        if not board:
            for sid in list(reply):
                if sid not in ids:reply.pop(sid)
        if len(ids)==1:
            only=reply.pop(ids[0])
            reply.update(only)


class Pages(unittest.TestCase):
    def run_production(self, mode, text):
        wire=Repeat(mode)
        provider=SimpleNamespace(profile=wire.profile,dispatch=wire.dispatch,records=wire.records,errors=wire.errors)
        with tempfile.TemporaryDirectory(dir='tests/work') as tmp,patch('backend.continuous_text.time',SimpleNamespace(time=lambda:time.time()+1000)):
            def reopen():
                return Engine(Path(tmp),provider=provider,seed=False)
            engine=reopen()
            pid=engine.create(dict(name='分次交付',source_kind='production_draft',source_text=text,start_text_analysis=True))['id']
            restarted=False
            for _ in range(65):
                with Worker(engine,provider=provider) as w:
                    tasks=w._claim_jobs()
                    for j in tasks:w._execute_job(j)
                flow=AutoWorkflow(engine).for_project(pid)
                if not restarted and any(pages.KEY in j.get('request',{}) for j in tasks):
                    engine=reopen()
                    restarted=True
                if flow['status']!='ACTIVE':break
            with engine.store.read_context():
                db=engine.store.connection
                jobs=[json.loads(r[0]) for r in db.execute('select document from jobs order by rowid')]
                p=json.loads(db.execute('select document from projects where id=?',(pid,)).fetchone()[0])
                self.assertEqual(db.execute('select count(*) from dispatches where physical>0').fetchone()[0],0)
            self.assertFalse(wire.errors)
            self.assertEqual(flow['status'],'COMPLETED',(flow.get('error'),[(j['kind'],j.get('stage'),str(j.get('error'))[:150]) for j in jobs[-8:]]))
            self.assertTrue(restarted)
            self.assertEqual(flow['completed_scope'],'text')
            self.assertEqual(len(p['storyboards']),3)
            self.assertEqual([(x['after'],x['strategy']) for x in flow['strategy_switches']],[(3,'segment_pages')]*2)
            self.assertEqual(len([j for j in jobs if j['kind'] in continuous_text.EPISODE_KINDS and j.get('published')]),6)
            for kind in continuous_text.EPISODE_KINDS:
                chain=[j for j in jobs if j['kind']==kind and j['episode_id']=='EP001']
                self.assertEqual(len([j for j in chain if j.get('status')=='FAILED']),4 if mode=='second-page' else 3)
                if mode=='second-page':
                    self.assertEqual(chain[4]['request'][pages.KEY],chain[5]['request'][pages.KEY])
                    self.assertEqual(chain[5]['recovery_method'],'retry_segments')
                    chain=chain[:4]+chain[5:]
                self.assertTrue(chain[-1]['delivery_assembled'])
                self.assertTrue(chain[-1]['published'])
                ids=[key for j in chain[3:] for key in j['request'][pages.KEY]['keys']]
                self.assertEqual(ids,pages._ids(chain[0]['request']))
                for j in chain[3:-1]:
                    self.assertEqual(j['stage'],pages.STAGED)
                    self.assertFalse(j['published'])
                for j in chain[3:]:
                    self.assertNotIn('stream',j['request'].get('_transport_options',{}))
            for name,_,system,body,schema in wire.records:
                if not name.startswith(('director_single_segment','director_segment_page',
                                        'prompt_single_segment','prompt_segment_page')):continue
                single='single_segment' in name
                fields=set(schema['properties'])
                self.assertEqual(fields,set(schema['required']))
                if name.startswith('director'):
                    ids=set(body['shooting_schedule'])
                    self.assertEqual(len(ids)==1,single)
                    self.assertNotIn('shooting_schedule 中全部 S 编号',system)
                    self.assertEqual(system.count('本页只交付 '),1)
                    self.assertIn('新排各段 opening_frame_mode 用 independent',system)
                    self.assertNotIn('previous_tail',system)
                    for item in ([schema] if single else [schema['properties'][k] for k in ids]):
                        self.assertEqual(item['properties']['opening_frame_mode']['enum'],['independent'])
                    if single:
                        self.assertIn('省略段号外层',system)
                        self.assertTrue({'appearance_candidates','opening_frame_mode','end_state'}<=fields)
                        self.assertFalse(fields & ids)
                    else:
                        self.assertEqual(fields,ids|{'appearance_candidates'})
                    if 'previous_locked_end_state' in body:
                        self.assertIn('本页接续 previous_locked_end_state',system)
                        self.assertTrue(body.get('previous_closing_scale'))
                        previous={a.get('binding_ref') for a in body.get('previous_appearance_candidates',())}
                        pending=body.get('appearance_candidate_binding_refs',[])
                        self.assertFalse(previous.intersection(pending))
                        candidates=schema['properties']['appearance_candidates']
                        if pending:self.assertEqual(candidates['items']['properties']['binding_ref']['enum'],pending)
                        else:self.assertEqual(candidates['maxItems'],0)
                else:
                    ids={v['segment_id'] for v in body['segments']}
                    self.assertNotIn('with episode_id and segments',system)
                    self.assertNotIn('Output a single object indexed by',system)
                    self.assertNotIn('shot_identity_scope array',system)
                    if single:
                        self.assertIn('without a segment wrapper',system)
                        self.assertIn('shots',fields)
                        self.assertFalse(fields & ids)
                    else:
                        self.assertIn('exactly the segment keys on this page',system)
                        self.assertEqual(fields,ids)
            return jobs

    def test_strategy_changes_for_timed_and_keyed_wire(self):
        for mode in ('format','transport'):
            with self.subTest(mode=mode):
                self.run_production(mode,production_draft())

    def test_persisted_prefix_survives_restart(self):
        more='罗晴：我来登记。\n'+''.join(f'方遥：请把第{n}本交给我。\n罗晴：第{n}份已经签完了。\n' for n in range(1,6))
        jobs=self.run_production('second-page',production_draft().replace('罗晴：我来登记。\n',more))
        self.assertTrue(any(j.get('stage')==pages.STAGED for j in jobs))

    def test_wrong_schedule_key_cannot_pass(self):
        req={scheduled_shots.KEY:{'S001':{},'S002':{},'S003':{}},'response_format':{'json_schema':{'schema':{'properties':{}}}}}
        self.assertTrue(pages.attach(req))
        bad={'request':req,'artifacts':{},'raw':'{"appearance_candidates":[],"S001":{},"S003":{}}'}
        with self.assertRaises(ValueError):pages.receive(bad)
        self.assertNotIn('next_delivery_page',bad)
        self.assertNotIn('delivery_assembled',bad)
