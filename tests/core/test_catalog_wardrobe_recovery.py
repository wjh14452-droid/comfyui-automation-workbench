import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from backend import native
from backend.auto_workflow import AutoWorkflow
from backend.catalog_wardrobe import FINAL_MODE, STAGED_WIRE_VERSION, request
from backend.engine import Engine
from backend.planning import compact_sources
from backend.planning_batches import freeze_catalog
from backend.provider import FixtureProvider
from backend.store import FlowError
from formal_scene_relationships import planning_request


class NoDispatch(FixtureProvider):
    def dispatch(self, *args, **kwargs):
        raise AssertionError('Wardrobe recovery must not call a provider')


class WardrobeRecovery(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir='tests/work')
        self.addCleanup(folder.cleanup)
        self.engine = Engine(Path(folder.name), provider=NoDispatch(), seed=False)
        if hasattr(self.engine.store, 'close'):
            self.addCleanup(self.engine.store.close)
        self.auto = AutoWorkflow(self.engine)
        project = self.engine.create({'name':'Wardrobe recovery','source_kind':'production_draft',
            'source_text':'第1集\n1-1 门卫室 日 内\n▲ 门打开。'})
        self.pid = project['id']

    def stage(self, *, first_valid=True, latest_valid=False, foreign_first=False):
        store = self.engine.store
        good = json.dumps({'assignments':[],'new_assets':[],'event_scene_reviews':[]})
        bad = json.dumps({'assignments':[],'new_assets':[],'event_scene_reviews':[],'wrong':True})
        with store.project_write(self.pid):
            p = store.project(self.pid)
            if not p['draft']['confirmed']:
                self.engine.confirm(self.pid, {'expected_version':p['version']})
            sources = compact_sources(planning_request(native.rows_for(p), ())[1]['confirmed_sources'])
            location = {'asset_id':'LOC_001','asset_type':'LOCATION','name':'门卫室',
                        'scope':'GLOBAL','definition_status':'LOCKED',
                        'definition':{'source_name':'门卫室'},'evidence':['EP001:P000002']}
            frozen = freeze_catalog([location], sources)
            frozen['daily_wardrobe_policy'] = FINAL_MODE
            p['planning_staging'] = {'frozen':frozen,'batches':[],'draft_version':p['draft']['confirmed_version']}
            original = request(frozen, sources)
            flow = {'id':'FLOW','project_id':self.pid,'status':'PAUSED','stage':'plan','plan_phase':'catalog',
                    'version':p['version'],'job_id':'LATEST','job_ids':[],'text_mode':'fixture',
                    'index':0,'retry_count':0,'wardrobe_retry':1,'wardrobe_catalog_sha':frozen['catalog_sha256'][:24]}
            store.state['workbench']['auto_flows'] = {flow['id']:flow}
            for job_id, attempt, valid in (('FIRST', 0, first_valid), ('LATEST', 1, latest_valid)):
                flow_id = 'OTHER' if foreign_first and attempt == 0 else flow['id']
                rid = f"auto:{flow_id}:wardrobe:{STAGED_WIRE_VERSION}:{flow['wardrobe_catalog_sha']}:0:{attempt}"
                job = {'id':job_id,'project_id':self.pid,'kind':'plan_catalog','status':'FAILED',
                       'stage':'response_format','base_version':p['version'],'published':False,
                       'batch_episode_ids':list(frozen['source_versions']),'request_id':rid,'request':copy.deepcopy(original),
                       'raw':good if valid else bad,'dispatch_count':1,'input_snapshot':copy.deepcopy(p)}
                store.state['jobs'][job_id] = job
                store.state['requests'][self.pid+':'+rid] = job_id
            store.save()
            return p['version']

    def assert_recovered(self, source, version, *, retry=False):
        with self.engine.store.lock:
            original_jobs = copy.deepcopy(self.engine.store.state['jobs'])
        flow = self.auto.resume('FLOW', version, retry_failed=retry)
        self.assertEqual(flow['status'], 'ACTIVE')
        with self.engine.store.lock:
            jobs = self.engine.store.state['jobs']
            local = jobs[flow['job_id']]
            self.assertEqual(set(jobs), {'FIRST','LATEST',local['id']})
            self.assertEqual((local['source_job_id'], local['status'], local['stage']),
                             (source,'SUCCEEDED','planning_staged'))
            self.assertEqual(local['raw'], jobs[source]['raw'])
            self.assertEqual(local['request']['catalog_wardrobe_finalize'], FINAL_MODE)
            self.assertEqual((local['dispatch_count'], local['artifacts']['api_calls']), (0,0))
            self.assertEqual({jid:jobs[jid] for jid in original_jobs}, original_jobs)
            self.assertEqual(self.engine.store.connection.execute('SELECT count(*) FROM dispatches').fetchone()[0], 0)
        stage = self.auto.advance('FLOW')
        self.assertEqual(stage['plan_phase'], 'relationships')
        self.assertEqual(self.engine.detail(self.pid)['planning_staging']['frozen']['daily_wardrobe_final'], FINAL_MODE)
        with self.assertRaises(FlowError) as error:
            self.engine.reassemble_plan(self.pid, {'source_job_id':source,'expected_version':flow['version']})
        self.assertEqual(error.exception.code, 'INPUT_CHANGED')

    def test_current_receipt_takes_precedence_even_with_retry_authorization(self):
        self.assert_recovered('LATEST', self.stage(latest_valid=True), retry=True)

    def test_same_attempt_falls_back_to_first_receipt(self):
        self.assert_recovered('FIRST', self.stage())

    def assert_unusable(self, version):
        with self.assertRaises(FlowError) as error:
            self.auto.resume('FLOW', version)
        self.assertEqual(error.exception.code, 'AUTO_RETRY_CONFIRM_REQUIRED')
        self.assertEqual(self.auto.get('FLOW')['status'], 'PAUSED')
        with self.engine.store.lock:
            self.assertEqual(set(self.engine.store.state['jobs']), {'FIRST','LATEST'})

    def test_invalid_receipts_do_not_resume(self):
        self.assert_unusable(self.stage(first_valid=False))

    def test_valid_receipt_for_other_flow_is_not_reused(self):
        self.assert_unusable(self.stage(foreign_first=True))

    def test_episode_projection_changes_invalidate_the_receipt(self):
        version = self.stage(latest_valid=True)
        with self.engine.store.project_write(self.pid):
            project = self.engine.store.project(self.pid)
            project['episodes'][0]['text'] += '\n▲ 灯熄灭。'
            self.engine.store.save()
        for apply in (
            lambda: self.auto.resume('FLOW', version, retry_failed=True),
            lambda: self.engine.reassemble_plan(self.pid, {'source_job_id':'LATEST','expected_version':version}),
        ):
            with self.assertRaises(FlowError) as error:
                apply()
            self.assertEqual(error.exception.code, 'INPUT_CHANGED')

    def test_old_active_failure_is_locally_checked_before_any_new_submission(self):
        self.stage(latest_valid=True)
        with self.engine.store.project_write(self.pid):
            self.auto._flows()['FLOW']['status']='ACTIVE'
            self.engine.store.save()
        flow=self.auto.advance('FLOW')
        self.assertEqual(flow['status'],'ACTIVE')
        with self.engine.store.lock:
            jobs=self.engine.store.state['jobs']
            saved=jobs[flow['job_id']]
            self.assertEqual(len(jobs),3)
            self.assertEqual((saved['source_job_id'],saved['dispatch_count'],saved['status']),('LATEST',0,'SUCCEEDED'))

    def test_wardrobe_history_is_only_coalesced_after_a_complete_publication(self):
        from backend.job_recovery import recovered
        prefix='auto:'+'a'*32+':wardrobe:v7:'+'6'*24+':0:'
        first=dict(id='first',project_id=self.pid,kind='plan_catalog',status='FAILED',
                   stage='response_format',created_at=1,batch_episode_ids=['EP001','EP002'],request_id=prefix+'0')
        latest=dict(first,id='latest',created_at=2,request_id=prefix+'1')
        saved=dict(latest,id='saved',status='SUCCEEDED',published=True,stage='planning_staged',
                   created_at=3,source_job_id='latest',request_id='',dispatch_count=0)
        unrelated=[dict(first,id='other',request_id=prefix.replace(':0:',':1:')+'0'),
                   dict(first,id='old-version',request_id=prefix.replace('v7','v6')+'0'),
                   dict(first,id='unknown',status='UNKNOWN'),dict(first,id='short',batch_episode_ids=['EP001']),
                   dict(first,id='no-response',stage='failed')]
        self.assertEqual(recovered([first,latest,*unrelated,saved]),{'first':'saved','latest':'saved'})
        self.assertFalse(recovered([first,latest,dict(saved,stage='planning_partial')]))
        self.assertFalse(recovered([first,latest,dict(saved,catalog_coverage={'complete':False})]))
