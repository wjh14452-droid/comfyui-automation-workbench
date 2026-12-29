"""Exercise text recovery history using an isolated SQLite store."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from backend.domains import DomainService
from backend.engine import Engine
from backend.provider import FixtureProvider


class TextRecoveryHistory(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=Path('tests/work'))
        self.addCleanup(directory.cleanup)
        network = patch('socket.socket.connect', side_effect=AssertionError('network forbidden'))
        network.start()
        self.addCleanup(network.stop)
        provider = FixtureProvider()
        no_dispatch = patch.object(provider, 'dispatch', side_effect=AssertionError('dispatch forbidden'))
        no_dispatch.start()
        self.addCleanup(no_dispatch.stop)
        engine = Engine(Path(directory.name), provider=provider, seed=False)
        self.store = engine.store
        self.domains = DomainService(engine)

    def job(self, jid, **overrides):
        return dict({
            'id': jid, 'project_id': 'PROJECT_TEST', 'kind': 'plan_rel_batch',
            'batch_episode_ids': ['EP001', 'EP002'], 'status': 'UNKNOWN', 'stage': 'unknown',
            'created_at': 10, 'published': False, 'raw_available': True, 'raw': 'saved receipt',
        }, **overrides)

    def pair(self, name, *, service=False, status='UNKNOWN', source=None, replacement=None):
        original_id, replacement_id = f'JOB_{name}_old', f'JOB_{name}_new'
        original = self.job(original_id, status=status)
        job = self.job(replacement_id, status='SUCCEEDED', published=True, stage='planning_staged',
                       created_at=20, batch_episode_ids=['EP002', 'EP001'])
        if service:
            original['service_retry_job_id'] = replacement_id
            job['service_retry_of_job_id'] = original_id
        else:
            job['source_job_id'] = original_id
        original.update(source or {})
        job.update(replacement or {})
        return original, job

    def install(self, *rows):
        with self.store.lock:
            self.store.state['jobs'].update((row['id'], row) for row in rows)
            self.store.save()
            self.store.connection.executemany('''INSERT INTO usage_ledger
                (job_id,provider_dispatch_count,physical_dispatch_count,usage,usage_known,cost_known,
                 outcome,updated_at) VALUES (?,1,1,?,1,0,'OUTCOME_UNKNOWN',10)''',
                [(row['id'], json.dumps({'total_tokens': 17})) for row in rows if row['status']=='UNKNOWN'])

    def list_jobs(self, **filters):
        sql = self.domains.list_jobs(page_size=100, **filters)
        with self.store.lock:
            memory = self.domains.list_jobs(page_size=100, **filters)
        for key in ('items', 'total', 'stats'):
            self.assertEqual(sql[key], memory[key])
        return sql

    def test_default_folds_only_recovered_rows_and_preserves_history_and_ledger(self):
        cases = [self.pair(f'{service}_{status}', service=service, status=status)
                 for service in (False, True) for status in ('UNKNOWN', 'FAILED')]
        unrelated = self.job('JOB_unrelated')
        self.install(unrelated, *(row for pair in cases for row in pair))

        default = self.list_jobs(project_id='PROJECT_TEST')
        self.assertEqual({item['id'] for item in default['items']},
                         {unrelated['id'], *(new['id'] for _, new in cases)})
        self.assertEqual((default['stats']['unknown'], default['stats']['failed']), (3, 2))
        for status in ('UNKNOWN', 'FAILED'):
            with self.subTest(status=status):
                expected_ids = {old['id'] for old, _ in cases if old['status'] == status}
                if status == 'UNKNOWN':
                    expected_ids.add(unrelated['id'])
                filtered = self.list_jobs(project_id='PROJECT_TEST', status=status)
                self.assertEqual({item['id'] for item in filtered['items']}, expected_ids)
                for item in filtered['items']:
                    self.assertEqual(item['status'], status)
                    self.assertTrue(item['raw_available'])
                    if status == 'UNKNOWN':
                        self.assertEqual(item['usage'], {'total_tokens': 17})
                        self.assertTrue(item['usage_known'])
                        self.assertFalse(item['cost_known'])
        with self.store.lock:
            for old, _ in cases:
                saved = self.store.state['jobs'][old['id']]
                self.assertEqual((saved['status'], saved['raw']), (old['status'], old['raw']))
            outcomes = self.store.connection.execute('SELECT outcome FROM usage_ledger').fetchall()
            self.assertEqual([row[0] for row in outcomes], ['OUTCOME_UNKNOWN'] * 3)

    def test_incomplete_or_misbound_replacements_keep_the_original_visible(self):
        cases = [
            self.pair('subset', replacement={'batch_episode_ids': ['EP001']}),
            self.pair('partial', status='FAILED', replacement={'stage': 'planning_partial'}),
            self.pair('coverage', replacement={'relationship_coverage': {'complete': False}}),
            self.pair('unpublished', replacement={'published': None}),
            self.pair('different_project', service=True, replacement={'project_id': 'PROJECT_OTHER'}),
            self.pair('different_kind', service=True, replacement={'kind': 'plan_prop_evidence'}),
            self.pair('missing_reverse', service=True, source={'service_retry_job_id': 'JOB_other'}),
            self.pair('missing_forward', service=True, replacement={'service_retry_of_job_id': None}),
            self.pair('older_success', replacement={'created_at': 9}),
        ]
        self.install(*(row for pair in cases for row in pair))
        ids = {item['id'] for item in self.list_jobs()['items']}
        for original, _ in cases:
            with self.subTest(job=original['id']):
                self.assertIn(original['id'], ids)

    def test_legacy_automatic_failed_retry_still_folds(self):
        original = self.job('JOB_legacy_old', status='FAILED', request_id='auto:legacy:r1')
        successor = self.job('JOB_legacy_new', status='SUCCEEDED', published=True,
                             created_at=20, request_id='auto:legacy:r2')
        self.install(original, successor)
        self.assertEqual([item['id'] for item in self.list_jobs()['items']], [successor['id']])

    def test_local_assembly_does_not_resolve_an_earlier_service_attempt(self):
        original, retry = self.pair('retry_chain', service=True)
        retry.update(status='UNKNOWN', published=False)
        assembly = self.job('JOB_retry_chain_assembly', status='SUCCEEDED', published=True,
                            source_job_id=retry['id'], created_at=30, stage='completed')
        self.install(original, retry, assembly)
        self.assertEqual({item['id'] for item in self.list_jobs()['items']},
                         {original['id'], assembly['id']})

    def test_full_catalog_chain_only_with_same_flow_scope_and_known_failure(self):
        from backend.job_recovery import recovered
        prefix='auto:'+'a'*32
        other='auto:'+'b'*32
        suffix=':catalog:'+'7'*16
        parent=self.job('JOB_'+'9'*32,kind='plan_catalog',stage='response_format',status='FAILED',
                        request_id=prefix+':plan:0'+suffix,catalog_scope_only=True)
        rerun=dict(parent,id='JOB_'+'8'*32,created_at=12,
                   request_id=prefix+':catalog-batch-rerun:'+parent['id'])
        saved=self.job('JOB_SAVED',kind='plan_catalog',stage='planning_staged',status='SUCCEEDED',
                       published=True,dispatch_count=0,source_job_id=rerun['id'],created_at=14,
                       catalog_coverage={'complete':True,'pending_count':0})
        saved.pop('batch_episode_ids')
        def hidden(a=parent,b=rerun,c=saved):
            return set(recovered([a,b,c]))
        self.assertEqual(hidden(),{parent['id'],rerun['id']})
        self.assertEqual(hidden(c=dict(saved,source_job_id=parent['id'])),{parent['id'],rerun['id']})
        self.assertEqual(hidden(c=dict(saved,batch_episode_ids=['EP001'])),set())
        self.assertEqual(hidden(c=dict(saved,catalog_coverage={'complete':False})),set())
        self.assertEqual(hidden(c=dict(saved,catalog_coverage={})),set())
        self.assertEqual(hidden(c=dict(saved,dispatch_count=1)),set())
        self.assertEqual(hidden(a=dict(parent,status='UNKNOWN')),set())
        self.assertEqual(hidden(b=dict(rerun,request_id=rerun['request_id'].replace(prefix,other))),set())
        self.assertEqual(hidden(a=dict(parent,catalog_reconcile=True)),set())
        self.assertEqual(hidden(a=dict(parent,project_id='OTHER')),set())
        self.assertEqual(hidden(a=dict(parent,batch_episode_ids=['EP001'])),set())
        self.assertEqual(hidden(a=dict(parent,created_at=16)),set())

    def test_full_catalog_retry_does_not_mask_earlier_unknown_service_result(self):
        from backend.job_recovery import recovered
        prefix='auto:'+'c'*32
        old=self.job('JOB_'+'1'*32,kind='plan_catalog',catalog_scope_only=True,
                     request_id=prefix+':plan:0:catalog:'+'8'*16,service_retry_job_id='JOB_'+'2'*32)
        retried=dict(old,id=old['service_retry_job_id'],status='FAILED',stage='response_format',
                     request_id='service-retry:'+old['id']+':1',service_retry_of_job_id=old['id'],created_at=12)
        retried.pop('service_retry_job_id')
        rerun=dict(retried,id='JOB_'+'3'*32,stage='planning_staged',status='SUCCEEDED',published=True,
                   request_id=prefix+':catalog-batch-rerun:'+retried['id'],created_at=14)
        rerun.pop('service_retry_of_job_id')
        self.assertEqual(recovered([old,retried,rerun]),{retried['id']:rerun['id']})
        self.assertFalse(recovered([old,retried,dict(rerun,catalog_coverage={'pending_count':1})]))
        self.assertFalse(recovered([old,dict(retried,service_retry_of_job_id='JOB_WRONG'),rerun]))
