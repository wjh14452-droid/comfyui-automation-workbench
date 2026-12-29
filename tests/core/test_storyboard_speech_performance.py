import unittest
import copy
from backend import storyboard_repair as sr,storyboard_speech_choices as sp,video_six_fields as vf
from backend.dialogue_boundaries import prepare
from backend.shot_identity import _visible_codes

def episode(*cues):
    p={'required_dialogue':[],'source_units':[]}
    for i,cue in enumerate(cues,1):
        ref=f'T{i}'
        p['required_dialogue'].append(dict(turn_ref=ref,source_paragraph_id=ref,text="I was waiting for you. What took you so long?"))
        p['source_units'].append(dict(kind='dialogue',paragraph_id=ref,text=f'某人（{cue}）：I was waiting for you. What took you so long?'))
    prepare(p)
    return p

class StoryboardSpeechPerformance(unittest.TestCase):
    def test_source_scope_and_negations(self):
        p=episode('激动','急切','平静','愤怒但一字一顿','强压愤怒','angrily','发抖','声音极冷')
        self.assertEqual(sr.brisk_turns(p),{'T1','T2','T6'})
        p['source_units'][2]['text']='甲：他非常激动！'
        self.assertNotIn('T3',sr.brisk_turns(p))

    def test_emotional_allowance_only_for_articulation(self):
        p=episode('激动','冷静')
        x,y=sr.paced_payload(p)['required_dialogue']
        self.assertNotIn('source_pace',p['required_dialogue'][0])
        self.assertNotIn('source_pace',y)
        for value in ('谁说我不能原谅你','Please tell me the truth'):
            self.assertAlmostEqual(sr.speech_seconds(value,x)*sr.BRISK_FACTOR,sr.speech_seconds(value,y))
            self.assertAlmostEqual(sr.speech_seconds(value+'... Go',x)-sr.speech_seconds(value+' Go',x),.12)
        self.assertTrue(sr._speech_over_capacity(sr.speech_seconds('word '*24,x),4.7))

    def test_no_extra_pause_at_split(self):
        t=sr.paced_payload(episode('激动'))['required_dialogue'][0]
        def part(a,b):return dict(turn_ref='T1',part_start=a,part_end=b)
        n=len(t['text'])
        table={'T1':t}
        self.assertAlmostEqual(sr._ordered_speech_estimate([part(0,6),part(6,n)],table)[2],sr.speech_seconds(t['text'],t))
        self.assertIn('Never stall mid-phrase',vf.SPEECH_CADENCE)
        self.assertEqual(vf.refresh_sound_rules(vf.PREVIOUS_CADENCE),vf.SPEECH_CADENCE)

    def test_complete_primary_or_pair(self):
        p=sr.paced_payload(episode('激动','普通'))
        q={'payload':p}
        table,menus,pts=sp.menu(q,planning=True)
        windows=sp.windows(q,table,pts)
        issued,menus=sp.phrase_menu(table,menus,windows,{t['turn_ref']:t for t in p['required_dialogue']})
        for turn in p['required_dialogue']:
            choices=menus[turn['turn_ref']]
            self.assertTrue(all(x['speech_ref'] in issued for x in choices))
            self.assertEqual(''.join(x['exact_words'] for x in choices if 'primary' in x),turn['text'])
            for row in choices:
                if 'primary' not in row:continue
                pair=[x['exact_words'] for x in choices if x.get('split_pair')==row['primary']]
                if pair:self.assertEqual(''.join(pair),row['exact_words'])

    def test_issued_ids_only_in_directions(self):
        text='CHR_003看向PERSON(CHR_001)，门上写着“CHR_003”。CHR_007在远处。'
        self.assertEqual(_visible_codes(text,{'CHR_003'}),'PERSON(CHR_003)看向PERSON(CHR_001)，门上写着“CHR_003”。CHR_007在远处。')

    def test_video_cadence_is_local_to_line(self):
        from test_directing_release_contract import DirectingReleaseTests
        wire=DirectingReleaseTests().wire()
        before=vf.render_fields(vf.compile_fields(copy.deepcopy(wire)))
        wire['brisk_turns']=['T']
        after=vf.render_fields(vf.compile_fields(wire))
        cue='For this line only, pick up the pace slightly with clear, complete words. '
        self.assertIn(cue,after)
        self.assertEqual(after.replace(cue,''),before)


# Scheduler acceptance tests. Use only isolated stores and in-memory providers.
from types import SimpleNamespace as NS
from unittest.mock import patch
from backend import text_atomic as ta
from backend.store import FlowError

class FullBatchRecoveryTests(unittest.TestCase):
    def mixed(self,stage='storyboard'):
        failed=dict(id='a',kind=stage,episode_id='EP001',project_id='p',batch_retry_of='old1',base_version=8,
                    status='FAILED',stage='response_format',raw='{}',segment_ids=['SEG0001'])
        unknown=dict(failed,id='b',episode_id='EP002',batch_retry_of='old2',status='UNKNOWN',stage='unknown',
                     raw='',artifacts={'diagnostic':{'category':'connection_error'}})
        jobs={'a':failed,'b':unknown}
        flow=dict(id='f',project_id='p',status='PAUSED',stage=stage,batch_policy=ta.POLICY,job_ids=['a','b'],
                  batch_stopped_job_id='a',unknown_retry_approved_ids=['b'])
        project=dict(id='p',version=8,draft={'confirmed':True},episodes=[{'id':'EP001'},{'id':'EP002'}])
        auto=NS(store=NS(root=None,state={'jobs':jobs}),_episode_job_applied=lambda p,j:False,
                engine=NS(_storyboard_publishable=lambda p,j:True))
        return flow,project,auto,jobs

    def test_previous_confirmation_authorizes_one_replacement(self):
        flow,p,auto,jobs=self.mixed()
        self.assertIn('已确认重发',ta.stop_notice(flow,jobs.values()))
        with patch('backend.maintenance.require_writable'):
            self.assertTrue(ta.restart(auto,flow,p,retry_failed=False))
        self.assertEqual(flow['job_ids'],['a'])
        grant=flow['retry_authorizations'][0]
        self.assertEqual(grant['source_job_id'],'b')
        new=dict(jobs['b'],id='c',request_id='auto:f:storyboard:1:r1',created_at=grant['created_at']+1)
        new.pop('batch_retry_of')
        ta._consume_confirmation(flow,new)
        self.assertEqual(new['batch_retry_of'],'b')
        self.assertEqual(grant['replacement_id'],'c')
        self.assertTrue(ta.independent_stop(flow,new))
        self.assertFalse(ta._eligible(auto,p,new))
        self.assertFalse(ta.restart(auto,flow,p,'b'))

    def test_unconfirmed_changed_scope_and_mixed_state_cannot_be_sent(self):
        flow,p,auto,jobs=self.mixed()
        flow.pop('unknown_retry_approved_ids')
        for target in (None,'a','other'):
            with self.assertRaises(FlowError):
                ta.restart(auto,flow,p,target,retry_failed=False)
        auto.engine._storyboard_publishable=lambda p,j:False
        with self.assertRaises(FlowError):ta.restart(auto,flow,p,'b',retry_failed=False)
        self.assertNotIn('retry_authorizations',flow)
        self.assertNotIn('retry_count',flow)
        self.assertEqual(flow['job_ids'],['a','b'])
        self.assertFalse(ta.independent_stop(flow,dict(jobs['b'],artifacts={'diagnostic':{'category':'connection_error','http_status':403}})))

    def test_independent_prompt_stop_preserves_failed_sibling(self):
        flow,p,auto,jobs=self.mixed('video_prompts')
        flow.update(video_prompt_seen_episodes=['EP001','EP002'],auto_expansion_sources={'EP001':'a','EP002':'b'})
        self.assertTrue(all(ta.independent_stop(flow,j) for j in jobs.values()))
        with patch('backend.maintenance.require_writable'),patch('backend.storyboard_expansion.inputs_current',return_value=True):
            self.assertTrue(ta.restart(auto,flow,p,'b',retry_failed=False))
        self.assertEqual(flow['job_ids'],['a'])
        self.assertEqual(flow['video_prompt_seen_episodes'],['EP001'])
        self.assertEqual(flow['auto_expansion_sources'],{'EP001':'a'})

    def test_wardrobe_conversion_preserves_untrusted_text_but_only_shows_local_diagnostic(self):
        from backend import wardrobe_scene_slots as ws
        req={'response_format':{'json_schema':{'name':ws.WIRE,'schema':{'properties':{}}}}}
        problem={}
        text='{"unrecognized":"never-forward-this-text"}'
        self.assertEqual(ws.restore(req,text,problem=problem),text)
        self.assertEqual(problem['code'],'shape')
        note=ws.problem_text(dict(problem,person='never-forward-this-text'))
        self.assertNotIn('never-forward-this-text',note)
        self.assertIn('special_by_person',note)
        self.assertEqual(ws.problem_text(dict(problem,schema='other')),'')
        self.assertIn('EP004:P000015',ws.problem_text(ws._SlotError('cues','CHR_001','EP004:P000015').problem))
        auto=NS(engine=NS(_input_capacity=lambda:{'input_tokens':1}))
        job=dict(kind='plan_catalog',status='FAILED',stage='response_format',artifacts={'wardrobe_wire_issue':problem})
        self.assertFalse(ta._apply_feedback(auto,job,dict(req,catalog_wardrobe_finalize=True)))

    def test_only_issued_identifiers_in_feedback(self):
        payload={'confirmed_sources':[dict(episode_id='EP003',draft=dict(blocks=[{'id':'P000008'}]))]}
        issues=[dict(code='UNLINKED_SOURCE_SPEAKER',message='model text',
                     source_evidence_ids=['EP003:P000008','EP003:P000009','EP004:P000008'])]
        job=dict(kind='plan_catalog',raw='model text',status='FAILED',stage='response_format',
                 request={'payload':payload},catalog_validation={'issues':issues})
        msg=ta._stage_feedback(job)
        self.assertIn('EP003:P000008',msg)
        for word in ('model text','P000009','EP004'):self.assertNotIn(word,msg)
        self.assertFalse(ta._stage_feedback(dict(job,status='UNKNOWN')))
        payload['look_options_by_person']={'CHR_001':[]}
        msg=ta._stage_feedback(dict(job,kind='plan_rel_batch',error='LOOK_REQUIRED EP003_SC002 CHR_001 CHR_444 model text'))
        self.assertIn('CHR_001',msg)
        self.assertNotIn('CHR_444',msg)
        self.assertNotIn('model text',msg)

    def test_strict_gap_error_remains_structured_without_scene_subset_retry(self):
        from backend import catalog_gap_scenes as gs
        items=[dict(gap_id=f'gap{i}',episode_id='EP001',scene_id=str(i)) for i in range(2)]
        wire=dict(gap_results={'gap0':{},'gap1':{}},new_assets=[],existing_updates=[])
        req={'payload':dict(gap_targets=items)}
        failure=gs.CatalogValidationError('gap_reconcile',[dict(message='missing',gap_id='gap1')])
        with patch.object(gs,'parse_scope',side_effect=failure) as accept:
            with self.assertRaises(gs.CatalogValidationError) as got:
                gs.accept(None,dict(request=req,batch_policy=ta.POLICY),wire)
            self.assertEqual(got.exception.issues[0]['gap_id'],'gap1')
            self.assertEqual(accept.call_count,1)

    def test_reuse_without_creator_produces_a_clear_gap(self):
        import test_catalog_gap_closure as fixture
        st,entry,request=fixture.setup()
        outcomes={'EP001:P1':('reuse',['LOOK_A']),'EP001:P2':('not_required',[]),'EP001:P3':('not_required',[])}
        look=dict(asset_id='LOOK_A',parent_asset_id='CHR_A',asset_type='LOOK',name='造型',evidence=['EP001:P1'])
        with self.assertRaisesRegex(fixture.CatalogValidationError,'added'):
            fixture.apply(request,fixture.response(request,outcomes),dict(new_assets=[look],existing_updates=[]),
                          st['frozen']['catalog']+[look],st)

    def test_legacy_import_both_paths_honor_per_request_confirmation(self):
        import tempfile
        from pathlib import Path
        from backend.auto_workflow import AutoWorkflow
        from backend.worker import Worker
        from backend.engine import Engine
        from test_text_batch_atomic import BrokenReply
        for instant in (True,False):
            with self.subTest(instant=instant), tempfile.TemporaryDirectory(dir='tests/work') as tmp:
                provider=BrokenReply(9,True)
                engine=Engine(Path(tmp),seed=False,provider=provider)
                project=engine.create(dict(name='验收',source_kind='production_draft',start_text_analysis=instant,
                    source_text='【正式剧情】\n第1集\n1-1 月台 日 外\n人物：小杰\n▲小杰回头。\n小杰：快跟上。'))
                auto=AutoWorkflow(engine)
                pid=project['id']
                # Persisted pre-upgrade imports have no unattended policy.
                with engine.store.project_write(pid):
                    engine.store.project(pid).pop('text_run_policy',None)
                    if instant:
                        saved=next(iter(auto._flows().values()))
                        saved.pop('run_policy',None)
                        saved['confirm_unknown_retries']=True
                    engine.store.save()
                if not instant:auto.start(pid,project['version'],production_entry=True)
                with Worker(engine,provider=provider) as worker:
                    for _ in range(6):worker.run_once()
                    flow=auto.for_project(pid)
                    self.assertEqual((flow['batch_policy'],flow['status'],provider.calls),(ta.POLICY,'PAUSED',1))
                    auto.resume(flow['id'],flow['version'],retry_unknown_job_id=flow['batch_stopped_job_id'])
                    for _ in range(8):worker.run_once()
                flow=auto.for_project(pid)
                self.assertEqual((flow['status'],provider.calls),('PAUSED',2))
                self.assertEqual(flow['retry_authorizations'][0]['replacement_id'],flow['batch_stopped_job_id'])

    def test_whole_text_pipeline_retries_each_bad_contract_once(self):
        from pathlib import Path
        import tempfile
        from test_text_pipeline_contract import OfflineTransport,production_draft
        from backend.auto_workflow import AutoWorkflow
        from backend.worker import Worker
        from backend.engine import Engine

        class FirstReplyFault(OfflineTransport):
            def __init__(self):
                super().__init__()
                self.broken=set()
            def dispatch(self,request,event_sink=None):
                answer=super().dispatch(request)
                schema=self.records[-1][0]
                if schema not in self.broken:
                    self.broken.add(schema)
                    answer['raw']='{}'
                if event_sink:
                    event_sink('content_chunk',{'text':answer['raw']})
                    event_sink('terminal',answer)
                return answer
        with (tempfile.TemporaryDirectory(dir='tests/work') as tmp,
              patch('socket.socket.connect',side_effect=AssertionError('no network')),
              patch('socket.getaddrinfo',side_effect=AssertionError('no DNS'))):
            provider=FirstReplyFault()
            engine=Engine(Path(tmp),provider=provider,seed=False)
            auto=AutoWorkflow(engine)
            project=engine.create(dict(name='文本流程',source_kind='production_draft',
                                       source_text=production_draft(),start_text_analysis=True))
            with Worker(engine,provider=provider) as worker:
                for _ in range(80):
                    worker.run_once()
                    flow=auto.for_project(project['id'])
                    if flow['status']!='ACTIVE':break
            self.assertEqual((flow['status'],flow.get('completed_scope')),('COMPLETED','text'),flow.get('error'))
            with engine.store.read_context():
                db=engine.store.connection
                self.assertEqual(db.execute('SELECT count(*) FROM dispatches WHERE physical>0').fetchone()[0],0)
                self.assertEqual(db.execute("SELECT count(*) FROM jobs WHERE status='FAILED' AND json_extract(document,'$.published')=1").fetchone()[0],0)
                counts=db.execute("SELECT json_extract(document,'$.batch_retry_of'), count(*) FROM jobs "
                                  "WHERE json_extract(document,'$.batch_retry_of') IS NOT NULL GROUP BY 1").fetchall()
            self.assertEqual(len(provider.broken),7)
            self.assertEqual(len(counts),7)
            self.assertTrue(all(n==1 for _,n in counts))
