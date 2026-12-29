"""Local receipt publication, bounded retries and scoped charge acknowledgement."""
import copy
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from backend.auto_workflow import AutoWorkflow
from backend.catalog_contract import encode_catalog
from backend.catalog_task_contract import replaces_catalog_rerun
from backend.engine import Engine
from backend.provider import FixtureProvider
from backend.store import FlowError


class NoSend(FixtureProvider):
    def dispatch(self, *args, **kwargs):
        raise AssertionError("No provider calls in these tests")


STREAM = dict(category='incomplete_stream',phase='read_response',http_status=200,request_sent=True,dispatch_started=True)


class ResumeCases(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='text_resume_', dir='tests/work')
        self.addCleanup(self.temp.cleanup)
        self.e = Engine(Path(self.temp.name), provider=NoSend(), seed=False)
        self.a = AutoWorkflow(self.e)
        self.store = self.e.store
        self.assertEqual(self.store.root.resolve(), Path(self.temp.name).resolve())
        self.addCleanup(self.assert_offline)
        p = self.e.create({
            'name': '隔离续跑回归',
            'source_kind': 'production_draft',
            'source_text': '第1集\n1-1 客厅 日 内\n方遥：你好。\n第2集\n2-1 楼梯 日 内\n罗晴：我来了。\n',
        })
        self.pid = p['id']
        self.version = p['version']
        self.fid = self.a.start(self.pid, self.version)['id']
        with self.store.lock:
            self.p = copy.deepcopy(self.store.project(self.pid))
        self.assertEqual([ep['id'] for ep in self.p['episodes']], ['EP001','EP002'])
        self.req = self.e.request_for(self.p, 'plan_catalog', batch_episode_ids=['EP001'], catalog_scope_only=True)
        # Build a complete local wire using the fixture's pure data generator.
        assets = self.e.provider._plan(self.req['payload'])['assets']
        for asset in assets:
            asset['definition_status'] = 'LOCKED'
            if asset['asset_type'] == 'LOOK':
                asset['evidence'] = next(a['evidence'] for a in assets if a['asset_id'] == asset['parent_asset_id'])
        self.good = json.dumps(encode_catalog({'new_assets':assets,'existing_updates':[]},
                                             self.req['catalog_wire_contract']),ensure_ascii=False)
        self.bad = '{"new_assets":[],"existing_updates":[]}'
        self.parent = 'JOB_' + 'a'*32
        self.rerun = 'JOB_' + 'b'*32
        self.retry = 'JOB_' + 'c'*32

    def assert_offline(self):
        self.assertEqual(self.e.provider.calls,0)
        with self.store.lock:
            count = self.store.connection.execute("SELECT COUNT(*) FROM dispatches").fetchone()[0]
        self.assertEqual(count,0)

    def record(self,jid,*,kind='plan_catalog',raw=None,stage='response_format',status='FAILED',**changes):
        stamp = time.time() - {self.parent: 30, self.rerun: 20, self.retry: 10}[jid]
        job = dict(id=jid,project_id=self.pid,kind=kind,status=status,stage=stage,
                   created_at=stamp,finished_at=stamp+1,dispatch_count=0,usage={},
                   input_snapshot=copy.deepcopy(self.p),base_version=self.version,
                   request_id=f'auto:{self.fid}:plan:0:catalog:abc',raw=raw or '',
                   raw_available=bool(raw),published=False,error='offline fixture',artifacts={},episode_id=None,
                   request=copy.deepcopy(self.req) if kind=='plan_catalog' else {'payload':{'task':kind}})
        if kind in ('plan_catalog','plan_rel_batch','plan_prop_evidence'):
            job['batch_episode_ids'] = ['EP001']
        if kind == 'plan_catalog':
            job['catalog_scope_only'] = True
        if kind == 'asset_prompts':
            job['asset_ids'] = ['CHR_FIX_1']
        job.update(changes)
        return job

    def install(self, *jobs, status='PAUSED', phase='catalog', stage='plan', **extra):
        with self.store.lock:
            state = self.store.state
            for row in jobs:
                state['jobs'][row['id']] = copy.deepcopy(row)
                if row.get('request_id'):
                    state['requests'][self.pid+':'+row['request_id']] = row['id']
            f = state['workbench']['auto_flows'][self.fid]
            f.update(status=status,stage=stage,plan_phase=phase,job_id=jobs[-1]['id'],job_ids=[],
                     error='offline fixture' if status=='PAUSED' else None,**extra)
            self.store.save()
        return self.a.get(self.fid)

    def test_current_receipt_sanity(self):
        job = self.record(self.parent,raw=self.good)
        self.install(job)
        result = self.a.resume(self.fid,self.version)
        self.assertEqual(result['status'],'ACTIVE')
        self.check_local(result,self.parent)

    def test_manual_parent_reassembly_proves_fallback_is_local(self):
        parent = self.record(self.parent,raw=self.good)
        child = self.replacement(self.bad)
        f = self.install(parent,child)
        self.assertTrue(replaces_catalog_rerun(f,child,parent))
        self.e.reassemble_plan(self.pid,{'source_job_id':self.parent,'expected_version':self.version,'_compact_result':True})
        state = self.a.get(self.fid)
        self.check_local(state,self.parent)
        self.assertEqual(self.a.resume(self.fid,state['version'])['status'],'ACTIVE')

    def check_local(self,result,source_id):
        with self.store.lock:
            receipt = self.store.state['jobs'][result['job_id']]
            self.assertEqual((receipt['status'],receipt['published'],receipt.get('source_job_id')),
                             ('SUCCEEDED',True,source_id))
            self.assertTrue(receipt['artifacts']['assembly_only'])
            self.assertEqual((receipt['dispatch_count'],receipt['artifacts']['api_calls']),(0,0))
            staged = self.store.project(self.pid)['planning_staging']['frozen']
            self.assertEqual(set(staged['source_versions']),{'EP001'})

    def interrupted(self,kind,diagnostic):
        return self.record(self.parent,kind=kind,status='UNKNOWN',raw='',stage='unknown' if diagnostic else 'worker_interrupted',
                           service_retry_exhausted=bool(diagnostic),artifacts={'diagnostic':diagnostic})

    def ordinary_resume(self,kind,phase,diagnostic):
        source = self.interrupted(kind,diagnostic)
        self.install(source,phase=phase)
        with patch.object(self.e,'start_job',side_effect=AssertionError('ordinary resume tried to submit')) as submit:
            try:
                self.a.resume(self.fid,self.version,retry_failed=False)
            except FlowError as exc:
                self.assertIn(exc.code,('AUTO_RETRY_CONFIRM_REQUIRED','AUTO_JOB_UNRESOLVED',
                                        'AUTO_RETRY_UNKNOWN_CONFIRM_REQUIRED'),str(exc))
            # Inspect a fresh SQLite read even if resume returned or rejected.
            state = self.a.get(self.fid)
            self.assertFalse(state.get('retry_authorizations'), 'ordinary resume fabricated a billing acknowledgement')
            self.assertEqual((state['status'],state['job_id']),('PAUSED',source['id']))
            self.a.advance(self.fid)
            submit.assert_not_called()

    def test_unknown_props_and_images_no_implied_consent(self):
        for kind in ('plan_prop_evidence','plan_props','asset_prompts'):
            with self.subTest(kind=kind):
                job=self.interrupted(kind,STREAM)
                self.install(job,phase='props',stage='asset_prompts' if kind=='asset_prompts' else 'plan')
                with self.assertRaises(FlowError):
                    self.a.resume(self.fid,self.version,retry_failed=True)
                self.assertFalse(self.a.get(self.fid).get('retry_authorizations'))

    def test_unknown_catalog_worker_interruption_does_not_grant_consent(self):
        self.ordinary_resume('plan_catalog','catalog',{})

    def test_unknown_catalog_exhausted_stream_does_not_grant_consent(self):
        self.ordinary_resume('plan_catalog','catalog',STREAM)

    def test_unknown_relationship_exhausted_stream_does_not_grant_consent(self):
        self.ordinary_resume('plan_rel_batch','relationships',STREAM)

    def assert_confirmable(self,kind,phase,stage='plan',diagnostic=STREAM):
        source = self.interrupted(kind,diagnostic)
        view = self.install(source,stage=stage,phase=phase)
        targets = {row.get('job_id') for row in view.get('unknown_retry_pending_jobs',[])}
        if view.get('catalog_retry_action') and view.get('job_id'):
            targets.add(view['job_id'])
        self.assertIn(source['id'],targets,'No visible per-job confirmation for '+kind)
        with self.assertRaises(FlowError):
            self.a.resume(self.fid,self.version,retry_unknown_job_id=self.retry)
        self.assertFalse(self.a.get(self.fid).get('retry_authorizations'))
        result = self.a.resume(self.fid,self.version,retry_unknown_job_id=source['id'])
        self.assertEqual(result['status'],'ACTIVE')
        grants = [r for r in result.get('retry_authorizations',[]) if
                  r.get('accepted_duplicate_charge') is True and r.get('source_job_id')==source['id']]
        self.assertEqual(len(grants),1)

    def test_unknown_catalog_after_worker_restart_can_confirm(self):
        self.assert_confirmable('plan_catalog','catalog',diagnostic={})

    def test_unknown_relation_after_worker_restart_can_confirm(self):
        self.assert_confirmable('plan_rel_batch','relationships',diagnostic={})

    def test_unknown_prop_evidence_can_confirm(self):
        self.assert_confirmable('plan_prop_evidence','props')

    def test_unknown_prop_selection_can_confirm(self):
        self.assert_confirmable('plan_props','props')

    def test_unknown_asset_prompts_can_confirm(self):
        self.assert_confirmable('asset_prompts',None,stage='asset_prompts')

    def test_complete_unknown_receipt_is_recovered_before_consent(self):
        source = self.record(self.parent,raw=self.good,status='UNKNOWN',stage='worker_interrupted')
        self.install(source)
        with patch.object(self.e,'start_job',side_effect=AssertionError('unexpected submit')) as submit:
            result = self.a.resume(self.fid,self.version)
            submit.assert_not_called()
        self.assertFalse(result.get('retry_authorizations'))
        self.assertEqual(result['status'],'ACTIVE')
        self.check_local(result,self.parent)

    def replacement(self,raw):
        return self.record(self.rerun,raw=raw,request_id=f'auto:{self.fid}:catalog-batch-rerun:{self.parent}',
                           request={**self.req,'catalog_full_batch_rerun':True})

    def test_full_rerun_transport_child_must_not_start_another_full_batch(self):
        original = self.record(self.parent,raw=self.bad)
        rerun = self.replacement('')
        rerun.update(status='UNKNOWN',stage='unknown',service_retry_job_id=self.retry,artifacts={'diagnostic':STREAM})
        child = self.record(self.retry,raw=self.bad,request=copy.deepcopy(rerun['request']),
                            request_id=f'service-retry:{self.rerun}:1',service_retry_of_job_id=self.rerun,
                            service_retry_attempt=1)
        self.install(original,rerun,child,status='ACTIVE',service_retries={self.rerun:self.retry})
        with patch.object(self.e,'start_job',return_value={'job':{'id':'UNEXPECTED'},'project':{'version':self.version}}) as submit:
            result = self.a.advance(self.fid)
            submit.assert_not_called()
        self.assertEqual((result['status'],result['job_id']),('PAUSED',child['id']))

    def parent_is_usable(self,retry):
        parent = self.record(self.parent,raw=self.good)
        child = self.replacement(self.bad)
        f = self.install(parent,child)
        self.assertTrue(replaces_catalog_rerun(f,child,parent))
        # The saved first response passes the current parser. Its direct retry does not.
        self.assertIn('frozen',self.e._parse_result(copy.deepcopy(parent),self.good,allow_legacy_catalog=True))
        with self.assertRaises(ValueError):
            self.e._parse_result(copy.deepcopy(child),self.bad,allow_legacy_catalog=True)
        with patch.object(self.e,'start_job',return_value={'job':{'id':'UNEXPECTED'},'project':{'version':self.version}}) as submit:
            try:
                result = self.a.resume(self.fid,self.version,retry_failed=retry)
            except FlowError as exc:
                self.fail('A usable direct parent was skipped: '+exc.code)
            submit.assert_not_called()
        self.assertEqual(result['status'],'ACTIVE')
        self.check_local(result,self.parent)
        with self.store.lock:
            self.assertEqual(len(self.store.state['jobs']),3)
            self.assertEqual(self.store.state['jobs'][self.rerun]['status'],'FAILED')
            self.assertEqual(self.store.state['jobs'][self.parent]['status'],'FAILED')

    def test_plain_resume_checks_direct_parent_before_pausing(self):
        self.parent_is_usable(False)

    def test_paid_retry_checks_direct_parent_before_submitting(self):
        self.parent_is_usable(True)

    def test_parent_rejects_changed_inputs(self):
        parent = self.record(self.parent,raw=self.good)
        parent['input_snapshot']['visual_style'] = 'changed-after-source'
        child = self.replacement(self.bad)
        f = self.install(parent,child)
        self.assertFalse(replaces_catalog_rerun(f,child,parent))
        try:
            self.a.resume(self.fid,self.version,retry_failed=False)
        except FlowError:
            pass
        with self.store.lock:
            self.assertFalse(self.store.project(self.pid).get('planning_staging'))
            self.assertEqual(len(self.store.state['jobs']),2)


    def test_active_recovery_of_valid_original(self):
        parent=self.record(self.parent,raw=self.good)
        child=self.replacement(self.bad)
        self.install(parent,child,status='ACTIVE')
        with patch.object(self.e,'start_job',side_effect=AssertionError('unexpected submit')):
            after=self.a.advance(self.fid)
        self.check_local(after,self.parent)

    def test_ancestor_from_excluded_run_refused(self):
        parent=self.record(self.parent,raw=self.good)
        child=self.replacement(self.bad)
        f=self.install(parent,child,retry_job_ids=[parent['id']],fresh_plan_no_failed_reuse=True)
        self.assertFalse(replaces_catalog_rerun(f,child,parent))

    def test_service_retries_stay_in_the_current_flow(self):
        from backend.catalog_continuation import current_planning_receipt
        flow={'project_id':self.pid,'id':self.fid,'job_id':self.retry,'fresh_plan_no_failed_reuse':True,
              'service_retries':{self.parent:self.retry}}
        for kind in ('plan_prop_evidence','plan_props','plan_rel_batch'):
            job=self.record(self.retry,kind=kind,request_id=f'service-retry:{self.parent}:1',
                            service_retry_of_job_id=self.parent)
            self.assertTrue(current_planning_receipt(flow,job))
            for change in ({'service_retries':{}},{'job_id':self.parent},{'project_id':'other'},
                           {'retry_job_ids':[self.parent]},{'retry_job_ids':[self.retry]}):
                self.assertFalse(current_planning_receipt(dict(flow,**change),job))
            self.assertFalse(current_planning_receipt(flow,dict(job,request_id='service-retry:other:1')))
