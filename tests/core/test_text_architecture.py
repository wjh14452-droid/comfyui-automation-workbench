"""Offline checks at the stage, queue and receipt boundaries."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from backend import native, text_tasks as tasks, storyboard_expansion as expansion
from backend.server import build_engine
from backend.store import FlowError
from backend.worker import Worker
from backend.langgraph_runtime import activate

activate()
from backend import langgraph_text as graph
from backend.langgraph_auto import AutomaticTextGraphs


class TextContracts(unittest.TestCase):
    def test_ownership_and_local_edits(self):
        self.assertEqual(set(tasks.STAGE_TASKS), {'draft','plan','asset_prompts','storyboard','video_prompts'})
        self.assertEqual(tasks.TEXT_TASKS, set().union(*tasks.STAGE_TASKS.values()))
        for kind in tasks.TASKS:
            self.assertIn(kind, tasks.STAGE_TASKS[tasks.handler(kind)])
        self.assertEqual(tasks.handler('dialogue_translate'), 'draft')
        self.assertIn('dialogue_translate', tasks.STAGE_TASKS['storyboard'])
        self.assertEqual(tasks.handler('storyboard_edit'), 'storyboard')
        self.assertNotIn('storyboard_edit', tasks.TEXT_TASKS)
        self.assertIsNone(tasks.handler('media_video'))

    def test_no_truncation_recovery_until_evidence(self):
        job = dict(status='FAILED', kind='plan_rel_batch', stage='failed', send_state='TERMINAL',
                   artifacts={'diagnostic':{'category':'output_truncated','finish_reason':'length'}})
        self.assertTrue(tasks.recoverable_receipt(job))
        self.assertFalse(tasks.recoverable_receipt(dict(job, send_state='INTENT')))
        self.assertFalse(tasks.recoverable_receipt(dict(job, status='CANCELLED')))
        self.assertFalse(tasks.recoverable_receipt(dict(job, status='UNKNOWN')))
        self.assertTrue(tasks.recoverable_receipt(dict(job, status='UNKNOWN', raw='partial')))
        self.assertTrue(tasks.recoverable_receipt(dict(job, kind='arrange')))
        self.assertFalse(tasks.recoverable_receipt(dict(job, kind='media_video')))
        for kind in tasks.TASKS:
            for state in (*tasks.TERMINAL, 'CANCELLED', 'RUNNING', 'QUEUED'):
                for stage in ('failed', 'response_format','retained_historical','failed_before_dispatch'):
                    candidate = dict(job,kind=kind,status=state,stage=stage,raw='old')
                    if tasks.recoverable_receipt(candidate):
                        self.assertTrue(tasks.needs_receipt_detail(kind,state,stage))

    def test_resumed_scope_and_no_retry_cycles(self):
        parent = dict(id='a', status='FAILED', kind='video_prompts', project_id='p',
                      episode_id='EP001',segment_ids=['SEG0001'], service_retry_job_id='b')
        child = dict(parent, id='b', status='SUCCEEDED', service_retry_of_job_id='a',service_retry_job_id=None)
        def resume(row):
            with patch.object(graph, 'read_job', side_effect=[parent, row]):
                return graph._wait_on_connection(None, 'a', 0, lambda _: 'FAILED')
        self.assertEqual(resume(child),child)
        for bad in (dict(episode_id='EP002'),dict(segment_ids=['SEG0002']),dict(project_id='other'),
                    dict(kind='storyboard'),dict(service_retry_of_job_id='other'),dict(service_retry_job_id='a')):
            with self.assertRaises(ValueError):
                resume(dict(child,**bad))


class TextHandoff(unittest.TestCase):
    def setUp(self):
        directory=TemporaryDirectory(dir=Path('tests/work'))
        self.addCleanup(directory.cleanup)
        self.root=Path(directory.name)
        network=patch('urllib.request.build_opener',side_effect=AssertionError('network forbidden'))
        network.start()
        self.addCleanup(network.stop)
        self.engine,_=build_engine(self.root,'fixture')
        self.store=self.engine.store
        self.pid=self.engine.create({'name':'text test','source_text':'第1集\n1-1 客厅 日 内\n▲小安打开门。\n小安：字幕和音乐都在这里。\n'})['id']

    def submit(self, kind):
        p=graph.read_project(self.engine,self.pid)
        body=dict(kind=kind,expected_version=p['version'],request_id=kind)
        if kind in ('storyboard','video_prompts'):
            body['episode_id']='EP001'
        return self.engine.start_job(self.pid,body)['job']['id']

    def board(self):
        for kind in ('arrange','plan','storyboard'):
            jid=self.submit(kind)
            with Worker(self.engine) as worker:
                worker.run_once()
            self.assertEqual(graph.read_job(self.engine,jid)['status'],'SUCCEEDED')
        return graph.read_project(self.engine,self.pid)

    def test_status_check_does_not_hold_snapshot_or_decode_documents(self):
        self.board()
        jid=self.submit('video_prompts')
        with patch.object(self.engine,'get_job',side_effect=AssertionError):
            with self.assertRaises(graph.ReceiptPending):
                graph._wait(self.engine,jid,0)
        with self.store.status_reader() as status:
            self.assertEqual(status(jid),'QUEUED')
            with self.store.project_write(self.pid):
                self.store.connection.execute("UPDATE jobs SET status='CANCELLED' WHERE id=?",(jid,))
            self.assertEqual(status(jid),'CANCELLED')
            with self.assertRaises(FlowError):
                status('missing')
        with patch.object(self.engine,'_read_project',side_effect=AssertionError):
            self.assertEqual(graph._wait(self.engine,jid,0)['status'],'CANCELLED')

    def test_compact_snapshot_has_frozen_revision_and_isolated_bindings(self):
        p=self.board()
        jid=self.submit('video_prompts')
        with self.store.read_context():
            db=self.store.connection
            job=json.loads(db.execute("SELECT document FROM jobs WHERE id=?",(jid,)).fetchone()[0])
            snap=job['input_snapshot']
            revision=db.execute("SELECT snapshot FROM revisions WHERE project_id=? AND version=?",
                                (self.pid,snap['admission_revision'])).fetchone()
            self.assertEqual(json.loads(revision[0]),p)
            self.assertNotIn('assets',snap)
            self.assertEqual(snap['version'],job['base_version'])
            self.assertTrue(expansion.inputs_current(p,job))
        p['storyboards']['EP001']['prompt_expansion']={'old':'data'}
        p['storyboards']['EP002']={'technical':{}}
        copy=expansion.receipt_snapshot(p,'EP001')
        self.assertNotIn('prompt_expansion',copy['storyboards']['EP001'])
        self.assertEqual(list(copy['storyboards']),['EP001'])
        copy['relationships']['episodes']['EP001'].clear()
        self.assertTrue(p['relationships']['episodes']['EP001'])

    def test_offline_resume_after_restart_single_submission(self):
        p=self.board()
        before=native.storyboard_request(p,'EP001')['payload']
        with patch.object(native,'storyboard_request', wraps=native.storyboard_request) as build:
            self.assertEqual(graph._checked_payload(self.engine,p,'EP001','bad dialogue'),before)
            self.assertEqual(build.call_count,1)
        cp=self.root/'graph.sqlite3'
        with self.assertRaises(graph.ReceiptPending):
            graph.run(self.engine,cp,'test-resume',dict(project_id=self.pid,episode_id='EP001'),wait_seconds=0)
        self.engine,_=build_engine(self.root,'fixture')
        with Worker(self.engine) as worker:
            worker.run_once()
        outcome,pending=graph.run(self.engine,cp,'test-resume',wait_seconds=0)
        self.assertFalse(pending)
        self.assertTrue(outcome['ready_segments'])
        with self.engine.store.read_context():
            query="SELECT status,count(*) FROM jobs WHERE kind='video_prompts' GROUP BY status"
            self.assertEqual([tuple(r) for r in self.engine.store.connection.execute(query)],[('SUCCEEDED',1)])

    def test_cache_keys_follow_translation_restrictions_turn_refs_and_settings(self):
        p=self.board()
        old=native.storyboard_projection_key(p)
        episode=native.storyboard_episode_key(p,'EP001')
        for field in ('storyboard_dialogue_translations','restricted_effective_episodes','dialogue_supplements'):
            self.assertNotEqual(episode,native.storyboard_episode_key({**p,field:{'EP001':'change'}},'EP001'))
            self.assertEqual(episode,native.storyboard_episode_key({**p,field:{'EP002':'change'}},'EP001'))
        self.assertNotEqual(old,native.storyboard_projection_key({**p,'agent_stage_receipts':{'id':{
            'episode_id':'EP001','stage':'relationships'}}}))
        self.assertNotEqual(old,native.storyboard_projection_key({**p,'source':{'dialogue_language':'other'}}))
        self.assertEqual(old,native.storyboard_projection_key({**p,'version':9000}))
        turn=next(d for _,seg in expansion.segment_rows(p['storyboards']['EP001']) for shot in seg['shots'] for d in shot['dialogue'])
        turn['turn_ref']='different'
        self.assertNotEqual(episode,native.storyboard_episode_key(p,'EP001'))

    def test_compact_and_full_views_agree_on_whom_the_speaker_addresses(self):
        p=self.board()
        # Keep the scene structure and paragraph IDs intact, change only the utterance.
        episode=p['episodes'][0]
        episode['text']=episode['text'].replace('字幕和音乐都在这里。','各位，欢迎大家。')
        complete=native.storyboard_request(p,'EP001')['payload']
        compact=expansion.validation_payload(p,'EP001')
        self.assertEqual(complete['required_dialogue'][0]['source_listener'],{'group':True})
        for key in ('visual_binding_directory','locked_appearance_descriptions','required_dialogue'):
            self.assertEqual(complete.get(key),compact.get(key))
        for sid,_ in expansion.segment_rows(p['storyboards']['EP001']):
            self.assertEqual(expansion.segment_fingerprint(p,'EP001',sid,complete),
                             expansion.segment_fingerprint(p,'EP001',sid,compact))

    def test_coverage_drops_stale_shot_actions_without_resending(self):
        p=self.board()
        board=p['storyboards']['EP001']
        board['prompt_expansion']={'SEG0001':{'input_sha256':'a','result':{}}}
        with patch.object(expansion,'missing_segments',side_effect=[[],['SEG0001']]) as check:
            self.assertFalse(expansion.scheduled_missing_segments(p,self.engine))
            self.assertFalse(expansion.scheduled_missing_segments(deepcopy(p),self.engine))
            self.assertEqual(check.call_count,1)
            board['source_actions_by_shot']={'1':{'1':'security guard enters'}}
            self.assertEqual(expansion.scheduled_missing_segments(p,self.engine),[(0,'EP001',['SEG0001'])])
            self.assertEqual(check.call_count,2)

    def test_wrong_result_kind_and_malformed_requests_do_not_publish(self):
        p=self.board()
        with self.assertRaises(FlowError):
            self.engine.request_for(p,'storyboard_edit','EP001')
        with self.assertRaises(ValueError):
            self.engine._parse_result({'kind':'asset_prompts','asset_ids':['LOOK_001']},'{"prompts":')
        with self.assertRaises(ValueError):
            self.engine._parse_result({'kind':'asset_prompts','asset_ids':['LOOK_001']},'{"prompts":[{"asset_id":"LOOK_002","image_prompt":"no"}]}')
        self.assertEqual(graph.read_project(self.engine,self.pid),p)

    def test_metadata_ledger_and_versioned_source_order(self):
        scheduler=AutomaticTextGraphs(self.engine)
        with self.store.project_write(self.pid):
            p=self.store.project(self.pid)
            p['episodes']=[dict(id='EP003'),dict(id='EP009')]
            self.store.state['workbench']['auto_flows']={'f':dict(project_id=self.pid,stage='video_prompts',
                langgraph_handoff=True,status='ACTIVE')}
            self.store.save()
        self.assertEqual(scheduler._episode_ids(self.pid),('EP003','EP009'))
        with patch.object(self.engine,'_read_project',side_effect=AssertionError):
            self.assertEqual(scheduler._episode_ids(self.pid),('EP003','EP009'))
        with patch.object(self.store,'project',side_effect=AssertionError):
            scheduler._record(self.pid,'f','EP003',{'status':'done'})
        with self.store.project_write(self.pid):
            self.assertEqual(self.store.state['workbench']['auto_flows']['f']['index'],1)
            p=self.store.project(self.pid)
            self.store.checkpoint(p,'order')
            p['episodes'].reverse()
            self.store.save()
        self.assertEqual(scheduler._episode_ids(self.pid),('EP009','EP003'))

