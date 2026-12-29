"""Offline R5 integration: a frozen queue identity must never silently retarget."""
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from backend import domains, provider
from backend.server import build_engine
from backend.worker import Worker
from test_v236_provider_traceback import Reply


class ProviderIdentityTests(unittest.TestCase):
    def setUp(self):
        work = Path(__file__).resolve().parent / 'work'
        work.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='v236_identity_', dir=work)))
        self.enterContext(patch.object(domains, '_windows_protect', side_effect=lambda value: b'MOCK:' + value))
        self.unprotect = self.enterContext(patch.object(domains, '_windows_unprotect',
            side_effect=lambda value: value.removeprefix(b'MOCK:')))
        self.opener = self.enterContext(patch.object(provider.urllib.request, 'build_opener'))
        self.opener.return_value.open.return_value = Reply()
        self._reopen()
        self.pid = self.create('Mock A','https://test-a.invalid/v1','mock-a')

    def _reopen(self):
        self.engine, self.service = build_engine(self.root, 'managed')
        self.registry = self.service.text_interfaces

    def rev(self):
        return self.service.get_settings()['revision']

    def create(self, name, endpoint, model):
        saved = self.registry.save({'expected_revision':self.rev(),'profile':{
            'name':name,'base_url':endpoint,'model':model,
            'api_key':'MOCK-ONLY-KEY','capacity':{'input_tokens':100000,'output_tokens':713}}})
        return next(p['id'] for p in saved['items'] if p['name']==name)

    def edit(self, **values):
        return self.registry.save({'expected_revision':self.rev(),'profile':values},self.pid)

    def queue(self):
        project = self.engine.create({'name':'Offline R5','project_type':'domestic',
            'source_text':"第1集\n1-1 客厅 日 内\n▲甲进门。\n甲：到了。\n甲：I am here.\n"})
        jid = self.engine.start_job(project['id'],{
            'kind':'arrange','request_id':'test-r5-queue','expected_version':project['version'],
        })['job']['id']
        return project['id'],jid

    def persisted_job(self, jid):
        store=self.engine.store
        with store.read_context():
            row=store.connection.execute(store.JOB_SELECT+' WHERE j.id=?',(jid,)).fetchone()
            return store.decode_job(row)

    def worker_once(self):
        with Worker(self.engine) as worker:
            self.assertTrue(worker.run_once())
            self.assertFalse(worker.run_once())

    def test_name_capacity_and_activation_keep_route_and_original_output_limit(self):
        _,jid=self.queue()
        frozen=self.persisted_job(jid)
        self.assertEqual(frozen['request']['_transport_options']['frozen_output_limit']['tokens'],713)
        self.edit(name='Mock A renamed',max_concurrency=3)
        self.registry.capacity(self.pid,{'expected_revision':self.rev(),
            'capacity':{'input_tokens':9000,'output_tokens':100}})
        new=self.registry.active_profile()
        self.assertEqual(new['transport_output_limit']['tokens'],100)
        self.assertEqual(frozen['provider_identity']['configuration_sha256'],new['configuration_sha256'])
        other=self.create('Mock B','https://test-b.invalid/v1','mock-b')
        self.registry.activate(other,{'expected_revision':self.rev()})
        self.worker_once()
        self.opener.return_value.open.assert_called_once()
        req=self.opener.return_value.open.call_args.args[0]
        self.assertEqual(req.full_url,'https://test-a.invalid/v1/chat/completions')
        self.assertEqual(req.get_method(),'POST')
        self.assertEqual(json.loads(req.data)['model'],'mock-a')
        self.assertEqual(json.loads(req.data)['max_tokens'],713)

    def test_endpoint_model_and_credential_changes_block_before_unprotect(self):
        original=self.registry.active_profile()
        requested={'system':'offline','payload':{},'_provider_identity':original}
        for edit in ({'base_url':'https://other.invalid/v1'},{'model':'mock-new'},{'api_key':'MOCK-ROTATED-KEY'}):
            with self.subTest(edit=sorted(edit)):
                requested['_provider_identity']=self.registry.active_profile()
                self.edit(**edit)
                with self.assertRaises(provider.ProviderFailure) as caught:
                    self.engine.provider.dispatch(requested)
                self.assertTrue(caught.exception.needs_action)
                self.assertFalse(caught.exception.artifacts['diagnostic']['dispatch_started'])
        self.unprotect.assert_not_called()
        self.opener.assert_not_called()

    def test_unbounded_enqueued_request_does_not_adopt_new_output_limit(self):
        self.registry.capacity(self.pid,{'expected_revision':self.rev(),'capacity':{'input_tokens':100000}})
        _,jid=self.queue()
        frozen=self.persisted_job(jid)
        self.assertIsNone(frozen['request']['_transport_options']['frozen_output_limit']['tokens'])
        self.edit(capacity={'input_tokens':100000,'output_tokens':200})
        self.worker_once()
        self.opener.return_value.open.assert_called_once()
        self.assertNotIn('max_tokens',json.loads(self.opener.return_value.open.call_args.args[0].data))

    def emulate_old_job(self, project, jid, *, migrated_settings=False):
        store=self.engine.store
        with store.project_write(None):
            p=store.state['workbench']['text_interfaces']['items'][self.pid]
            p.pop('legacy_queued_identity',None) # pre-upgrade storage format
            p['legacy_identity']=migrated_settings
            fields={k:p.get(k,'') for k in ('name','base_url','model')}
            if not migrated_settings:
                fields.update(config_revision=p['config_revision'],capacity=p['capacity'],
                              credential_ref=p['credential_ref'])
            preupgrade=hashlib.sha256(json.dumps(fields,sort_keys=True).encode()).hexdigest()
            store.save()
        with store.project_write(project):
            store.load_scoped_jobs(ids=(jid,))
            job=store.state['jobs'][jid]
            frozen=job['provider_identity']
            frozen['configuration_sha256']=preupgrade
            if migrated_settings:frozen.pop('config_revision') # very early settings jobs
            job['request']['_provider_identity']=copy.deepcopy(frozen)
            job['request'].pop('_transport_options')
            store.save()
        return copy.deepcopy(frozen)

    def test_preupgrade_hash_and_output_policy_survive_benign_edits_and_restart(self):
        p,jid=self.queue()
        legacy=self.emulate_old_job(p,jid)
        self.edit(name='Legacy renamed',capacity={'output_tokens':101})
        self.registry.capacity(self.pid,{'expected_revision':self.rev(),'capacity':{'output_tokens':200}})
        self._reopen()
        current=self.registry.active_profile()
        self.assertNotEqual(legacy['configuration_sha256'],current['configuration_sha256'])
        self.assertTrue(self.engine.provider.matches_frozen_identity(legacy,current))
        self.worker_once()
        self.opener.return_value.open.assert_called_once()
        self.assertEqual(json.loads(self.opener.return_value.open.call_args.args[0].data)['max_tokens'],713)

    def test_legacy_settings_hash_is_only_accepted_for_proven_credential_generation(self):
        p,jid=self.queue()
        legacy=self.emulate_old_job(p,jid,migrated_settings=True)
        self.edit(name='Renamed')
        self.assertTrue(self.engine.provider.matches_frozen_identity(legacy,self.registry.active_profile()))
        unknown={**legacy,'configuration_sha256':'a'*64}
        self.assertFalse(self.engine.provider.matches_frozen_identity(unknown,self.registry.active_profile()))
        forged_profile={**legacy,'profile_id':'TIF_not_the_frozen_profile'}
        self.assertFalse(self.engine.provider.matches_frozen_identity(forged_profile,self.registry.active_profile()))
        self.edit(api_key='MOCK-REPLACEMENT-KEY')
        self.assertFalse(self.engine.provider.matches_frozen_identity(legacy,self.registry.active_profile()))
        self.worker_once()
        self.unprotect.assert_not_called()
        self.opener.assert_not_called()
        terminal=self.engine.get_job(jid,result=True)
        self.assertEqual(terminal['job']['status'],'NEEDS_USER_ACTION')
        self.assertFalse(terminal['artifacts']['diagnostic']['request_sent'])

    def test_auth_failure_after_benign_edit_keeps_category_and_is_not_retried(self):
        _,jid=self.queue()
        self.edit(name='Still the same route')
        self.opener.return_value.open.side_effect=urllib.error.HTTPError(
            'https://test-a.invalid/v1/chat/completions',401,'Mock unauthorized',{},
            io.BytesIO(b'{"error":{"message":"Bearer MOCK-ONLY-KEY"}}'))
        self.worker_once()
        self.opener.return_value.open.assert_called_once()
        result=self.engine.get_job(jid,result=True)
        self.assertEqual(result['artifacts']['diagnostic']['category'],'authentication_or_permission')
        self.assertNotIn('MOCK-ONLY-KEY',json.dumps(result))
        with self.engine.store.read_context():
            rows=self.engine.store.connection.execute(
                'SELECT kind FROM provider_events WHERE job_id=? ORDER BY event_id',(jid,)).fetchall()
        kinds=[row['kind'] for row in rows]
        self.assertEqual(kinds.count('dispatch_started'),1)
        self.assertEqual(kinds.count('terminal_error'),1)
