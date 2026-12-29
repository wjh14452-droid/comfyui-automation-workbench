import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend import native
from backend.auto_workflow import AutoWorkflow
from backend.catalog_repair import ID_PROTOCOL, build, merge_independent_repairs, merge_result, recover_prefix
from backend.catalog_response_candidates import supported
from backend.engine import Engine
from backend.planning import compact_sources
from backend.planning_batches import catalog_request
from backend.prop_ranking_input import ranking_key
from backend.provider import FixtureProvider, RealProvider
from backend.source_content import catalog_gaps, wardrobe_candidates
from backend.worker import Worker


def documented_sources(text, episode='EP001'):
    return compact_sources([{'episode_id': episode, 'locked_version': 'v1', 'draft': native.structure(text)}])


def person(asset_id, name, refs=(), visual=True):
    return {'asset_id': asset_id, 'asset_type': 'CHARACTER', 'name': name, 'evidence': list(refs),
            'definition': {'source_name': name, 'role_tier': 'ORDINARY', 'visual_reference_required': visual}}


class CatalogFixture(FixtureProvider):
    def _plan(self, payload):
        result=super()._plan(payload)
        for source in payload['confirmed_sources']:
            if source['episode_id']!='EP001':continue
            row=next(b for b in source['draft']['blocks'] if '铜钥匙' in b.get('text',''))
            result['assets'].append({'asset_id':'PROP_KEY','asset_type':'PROP','name':'铜钥匙',
                'scope':'GLOBAL','parent_asset_id':None,'evidence':['EP001:'+row['id']],
                'definition':{'description':'打开档案柜。','usage_rules':{'episode_ids':['EP001']}}})
        return result


class CatalogWorkflowCompletion(unittest.TestCase):
    def test_new_location_with_no_existing_reuse_cannot_return_an_empty_delta(self):
        from backend.catalog_task_contract import CatalogValidationError, check_envelope
        source=documented_sources('第2集\n2-1 日内瓦国际材料峰会主会场 日 内\n主持人：请落座。','EP002')
        prior=[{'asset_id':'LOC_OLD','asset_type':'LOCATION','name':'已经登记的门卫室',
                'definition':{'usage_rules':{'episode_ids':['EP001']}}}]
        request=catalog_request(source,prior)
        schema=request['response_format']['json_schema']['schema']
        self.assertEqual(schema['properties']['new_assets']['minItems'],1)
        self.assertIn('日内瓦国际材料峰会主会场',request['system'].splitlines()[0])
        self.assertEqual(request['catalog_task_contract']['minimum_new_assets'],1)
        with self.assertRaisesRegex(CatalogValidationError,'本批未交新增资产'):
            check_envelope(request,{'new_assets':[],'existing_updates':[]})
        hall={'asset_id':'LOC_MATCH','asset_type':'LOCATION',
            'name':'日内瓦国际材料峰会主会场','definition':{'usage_rules':{'episode_ids':['EP002']}}}
        missing_host=catalog_request(source,[hall])
        self.assertEqual(missing_host['response_format']['json_schema']['schema']['properties']['new_assets']['minItems'],1)
        reused=catalog_request(source,[hall,person('CHR_001','主持人',['EP002:P000003'])])
        self.assertNotIn('minItems',reused['response_format']['json_schema']['schema']['properties']['new_assets'])

    def test_primary_and_repair_look_contracts_require_source_evidence(self):
        from backend.catalog_task_contract import check_new_look_evidence, CatalogValidationError, SPEAKER_RULE
        source=documented_sources('第1集\n1-1 门卫室 日 内\n保安：请登记。')
        prior=[person('CHR_001','访客')]
        initial=catalog_request(source,prior)
        variants=initial['response_format']['json_schema']['schema']['properties']['new_assets']['items']['anyOf']
        from backend.catalog_task_contract import _asset_variant
        self.assertFalse(any(_asset_variant(v,'VOICE') for v in variants))
        issues=catalog_gaps(prior,source)
        repair=build(initial,{'new_assets':[],'existing_updates':[]},'目录有缺项',
                     candidate_is_decoded=True,existing_catalog=prior,
                     validation={'category':'coverage_gap','issues':issues})
        for request, field in ((initial,'new_assets'),(repair,'asset_changes')):
            items=request['response_format']['json_schema']['schema']['properties'][field]['items']
            variant=next(v for v in items['anyOf'] if any(
                item.get('enum')==['LOOK'] for item in v['properties']['asset_type']['anyOf']))
            self.assertEqual(variant['properties']['evidence']['minItems'],1)
            self.assertIn(SPEAKER_RULE,request['system'])
        look={'asset_id':'LOOK_001','asset_type':'LOOK','definition':{}}
        with self.assertRaisesRegex(CatalogValidationError,'LOOK_001'):
            check_new_look_evidence(initial,{'new_assets':[look]})
        look['definition']['usage_rules']={'evidence_paragraph_ids':['EP001:P000003']}
        check_new_look_evidence(initial,{'new_assets':[look]})

    def _advance_failed_catalog(self, *, retry=False, failure=None, overlap=False):
        from types import SimpleNamespace
        from threading import RLock
        from unittest.mock import Mock
        flow=dict(id='F',project_id='P',status='ACTIVE',stage='plan',plan_phase='catalog',
                  version=7,job_id='J',job_ids=[],text_mode='fixture')
        job=dict(id='J',project_id='P',kind='plan_catalog',status='FAILED',stage='response_format',
                 request_id='auto:F:catalog-batch-rerun:parent' if retry else 'first',
                 request={'payload':{'task':'plan_catalog'}},raw='{}',batch_episode_ids=['EP002'])
        frozen={'source_versions':{'EP002' if overlap else 'EP001':'v1'}}
        project={'id':'P','version':7,'planning_staging':{'frozen':frozen}}
        store=SimpleNamespace(lock=RLock(),save=Mock(),project=lambda _:project,
            state={'workbench':{'auto_flows':{'F':flow}},'jobs':{'J':job}})
        def recover(pid,body):
            self.assertEqual((pid,body['source_job_id'],body['expected_version']),('P','J',7))
            if failure:raise failure
            project['version']=8
            flow['job_id']='ASSEMBLED'
        replay=Mock(side_effect=recover)
        auto=AutoWorkflow(SimpleNamespace(store=store,provider=FixtureProvider(),reassemble_plan=replay))
        with patch.object(auto,'_rerun_whole_catalog_batch') as send:
            state=auto.advance('F')
        return state,replay.call_count,send.call_count

    def test_automatic_and_retry_batch_use_current_receipt_before_network(self):
        for retry in (True,False):
            state,reads,sends=self._advance_failed_catalog(retry=retry)
            self.assertEqual((state['status'],state['job_id'],state['version'],reads,sends),
                             ('ACTIVE','ASSEMBLED',8,1,0))

    def test_only_an_unusable_first_receipt_can_request_one_replacement(self):
        from backend.store import FlowError
        invalid=FlowError('PLAN_STILL_INVALID','invalid',422)
        self.assertEqual(self._advance_failed_catalog(failure=invalid)[1:],(1,1))
        state,reads,sends=self._advance_failed_catalog(retry=True,failure=invalid)
        self.assertEqual((state['status'],reads,sends),('PAUSED',1,0))

    def test_active_batch_never_overwrites_or_resubmits_changed_inputs(self):
        from backend.store import FlowError
        state,reads,sends=self._advance_failed_catalog(overlap=True)
        self.assertEqual((state['status'],reads,sends),('PAUSED',0,0))
        state,reads,sends=self._advance_failed_catalog(failure=FlowError('INPUT_CHANGED','changed',409))
        self.assertEqual((state['status'],reads,sends),('PAUSED',1,0))

    def test_failed_catalog_batch_is_reissued_in_full_against_saved_catalog(self):
        from types import SimpleNamespace
        from backend.engine import FlowError
        old={'id':'JOB_OLD','project_id':'PRJ','kind':'plan_catalog','status':'FAILED',
             'stage':'response_format','batch_episode_ids':['EP003','EP004'],'raw':'{}',
             'request':{'original_request':{'payload':{'task':'plan_catalog'}},'catalog_patch_contract':'older'}}
        flow={'id':'FLOW','project_id':'PRJ','stage':'plan','plan_phase':'catalog','auto_catalog_repairs':2}
        staging={'frozen':{'source_versions':{'EP001':'v1','EP002':'v2'},'catalog':['saved']}}
        project={'id':'PRJ','version':9,'planning_staging':staging}
        auto=AutoWorkflow(SimpleNamespace(store=None,_reassembly_matches=lambda row:row is old))
        self.assertTrue(auto._failed_whole_catalog_batch(flow,old))
        with patch.object(auto,'_start_job',return_value={'job':{'id':'JOB_NEW'},'project':{'version':9}}) as start:
            auto._rerun_whole_catalog_batch(flow,project,old)
            _,request=start.call_args.args
            self.assertEqual(request['batch_episode_ids'],['EP003','EP004'])
            self.assertTrue(request['catalog_scope_only'])
            self.assertNotIn('auto_repair_of_job_id',request)
            self.assertEqual(flow['job_id'],'JOB_NEW')
            self.assertEqual(staging['frozen']['catalog'],['saved'])
            with self.assertRaises(FlowError):
                auto._rerun_whole_catalog_batch(flow,project,{**old,'batch_episode_ids':['EP002','EP003']})
            self.assertEqual(start.call_count,1)

    def test_heartbeat_does_not_interrupt_sse(self):
        def event(data):
            return ('data: '+json.dumps(data)+'\n').encode()

        class Stream:
            headers={'Content-Type':'text/event-stream'}
            status=200

            def __enter__(self):
                return self

            def __exit__(self,*args):
                pass

            def __iter__(self):
                yield event({'id':'a','choices':[{'delta':{'content':'{'}}]})
                yield event({'id':'','choices':None})
                yield event({'id':'a','choices':[{'delta':{'content':'}'}}]})
                yield event({'choices':[{'delta':None,'finish_reason':'stop'}]})
                yield b'data: [DONE]\n'

        provider=RealProvider(profile_loader=lambda identity: {
            'endpoint':'https://offline.invalid/v1','model':'fixture','key':'offline'})
        with patch('urllib.request.build_opener') as opener:
            opener.return_value.open.return_value=Stream()
            result=provider.dispatch({'system':'test','payload':{}})
        self.assertEqual(result['raw'],'{}')

    def test_role_scope_and_model_visual_decision(self):
        first=documented_sources('第1集\n1-1 门卫室 日 内\n保安：请登记。')
        first_ref=next(b['id'] for b in first[0]['draft']['blocks'] if b.get('kind')=='dialogue')
        later=documented_sources('第2集\n2-1 略 日 内\n▲安娜收起钥匙。\n保安：请出示门票。','EP002')
        cast=person('CHR_001','保安',['EP001:'+first_ref])
        all_sources=[*first,*later]
        gaps=[g for g in catalog_gaps([cast],all_sources) if g['code']=='UNLINKED_SOURCE_SPEAKER']
        self.assertEqual([g['episode_ids'] for g in gaps],[['EP002']])
        prop_source=documented_sources('第6集\n6-1 客厅 日 内\n▲安娜只听到财务的声音。\n财务：核完了。','EP006')
        result,_,missing=wardrobe_candidates([person('CHR_002','财务',visual=False)],set(),prop_source)
        self.assertFalse(missing)
        self.assertFalse(result[0]['definition']['visual_reference_required'])

    def test_append_existing_identity_evidence_and_recover_closed_patch_row(self):
        source=documented_sources('第2集\n2-1 门卫室 日 内\n保安：请出示门票。','EP002')
        cast=person('CHR_001','保安',['EP001:P000003'])
        request=catalog_request(source,[cast])
        issues=[g for g in catalog_gaps([cast],source) if g['code']=='UNLINKED_SOURCE_SPEAKER']
        repair=build(request,{'new_assets':[],'existing_updates':[]},'缺少本集绑定',
                     candidate_is_decoded=True,existing_catalog=[cast],
                     validation={'category':'coverage_gap','issues':issues})
        self.assertEqual(repair['catalog_patch_protocol'],ID_PROTOCOL)
        self.assertTrue(supported({'kind':'plan_catalog','request':repair}))
        refs=issues[0]['source_evidence_ids']
        bindings={ref:{'kind':'existing','asset_id':'CHR_001'} for ref in refs}
        reply={'asset_changes':[],'location_scope_updates':[],'look_scope_updates':[],
               'speaker_bindings':bindings}
        expected=merge_result(repair,reply)
        self.assertEqual(expected['existing_updates'][0]['evidence'],refs)
        prefix='{"speaker_bindings":'+json.dumps(bindings)+', "asset_changes":[{'
        recovered,audit=recover_prefix(repair,prefix)
        self.assertEqual(recovered,expected)

    def test_same_name_choices_use_frozen_history_and_one_owner_per_line(self):
        previous=documented_sources('第1集\n1-1 门卫室 日 内\n▲老保安打开铁门。\n保安：从东门进。')
        prior_id=next(row['id'] for row in previous[0]['draft']['blocks'] if row.get('kind')=='dialogue')
        cast=[person('CHR_001','保安',['EP001:'+prior_id]),person('CHR_002','保安')]
        source=documented_sources('第2集\n2-1 门卫室 日 内\n保安：请出示门票。\n保安：我今天刚调过来。','EP002')
        issues=[g for g in catalog_gaps(cast,source) if g['code']=='UNLINKED_SOURCE_SPEAKER']
        refs=sorted({ref for issue in issues for ref in issue['source_evidence_ids']})
        requested=[]
        repair=build(catalog_request(source,cast),{'new_assets':[],'existing_updates':[]},'缺少本集绑定',
                     candidate_is_decoded=True,existing_catalog=cast,
                     validation={'category':'coverage_gap','issues':issues},
                     load_sources=lambda ids: requested.append(ids) or previous)
        self.assertEqual(requested,[{'EP001'}])
        context=repair['payload']['speaker_candidate_context']
        self.assertTrue(any('从东门进。' in row['text'] for row in context['CHR_001']['reference_only_excerpts']))
        self.assertEqual(set(repair['catalog_coverage_repair']['source_ids']),{'EP002'})
        self.assertEqual(repair['response_format']['json_schema']['schema']['properties']['speaker_bindings']['required'],refs)
        self.assertEqual(set(repair['payload']['speaker_binding_targets'][refs[0]]['eligible_existing_ids']),
                         {'CHR_001','CHR_002'})
        reply={'asset_changes':[person('CHR_003','保安',refs)],'location_scope_updates':[],
               'look_scope_updates':[],'speaker_bindings':{
                   refs[0]:{'kind':'existing','asset_id':'CHR_002'},
                   refs[1]:{'kind':'new','asset_id':'CHR_003'}}}
        merged=merge_result(repair,reply)
        self.assertEqual(merged['existing_updates'][0]['evidence'],refs[:1])
        self.assertEqual(merged['new_assets'][0]['evidence'],refs[1:])
        invalid={**reply,'speaker_bindings':{**reply['speaker_bindings'],
                    refs[0]:{'kind':'existing','asset_id':'CHR_999'}}}
        with self.assertRaisesRegex(ValueError,'对白归属无效'):
            merge_result(repair,invalid)
        audit=[]
        partial=merge_independent_repairs(repair,invalid,audit)
        self.assertEqual(partial['new_assets'][0]['evidence'],refs[1:])
        self.assertFalse(partial['existing_updates'])
        self.assertEqual(audit[0]['source_evidence_id'],refs[0])

    def test_legacy_duplicate_claims_preserve_independent_assets(self):
        source=documented_sources('第2集\n2-1 门卫室 日 内\n保安：请出示门票。\n管理员：票都在这。','EP002')
        cast=[person('CHR_001','保安'),person('CHR_002','保安')]
        issues=[g for g in catalog_gaps(cast,source) if g['code']=='UNLINKED_SOURCE_SPEAKER']
        by_name={issue['source_name']:issue['source_evidence_ids'] for issue in issues}
        repair=build(catalog_request(source,cast),{'new_assets':[],'existing_updates':[]},'缺少本集绑定',
                     candidate_is_decoded=True,existing_catalog=cast,
                     validation={'category':'coverage_gap','issues':issues})
        repair['catalog_coverage_repair'].pop('speaker_binding_targets')
        new=person('CHR_003','管理员',by_name['管理员'])
        audit=[]
        candidate=merge_result(repair,{'asset_changes':[new],'look_scope_updates':[],
            'location_scope_updates':[],'character_scope_updates':[
                {'asset_id':aid,'source_evidence_ids':by_name['保安']} for aid in ('CHR_001','CHR_002')]},
            look_scope_repairs=audit)
        self.assertEqual(candidate['new_assets'],[new])
        self.assertFalse(candidate['existing_updates'])
        self.assertEqual(audit[0],{'code':'catalog_speaker_binding_conflict',
                         'source_evidence_id':by_name['保安'][0],'asset_ids':['CHR_001','CHR_002']})

    def test_prop_ranking_tracks_associated_evidence(self):
        prop={'asset_id':'PROP_1','asset_type':'PROP','name':'铜钥匙','definition':{}}
        def episodes(text):
            return [{'id':'EP001','text':'第1集\n1-1 门厅 日 内\n'+text}]
        base=episodes('安娜：你今天来得真早。\n▲方遥用铜钥匙打开门。')
        unrelated=episodes('安娜：你今天来得很早。\n▲方遥用铜钥匙打开门。')
        relevant=episodes('安娜：你今天来得真早。\n▲方遥折断铜钥匙。')
        self.assertEqual(ranking_key([prop],base),ranking_key([prop],unrelated))
        self.assertNotEqual(ranking_key([prop],base),ranking_key([prop],relevant))

    def test_explicit_scope_confirmation_removes_only_the_unpublished_duplicate(self):
        source=documented_sources('第2集\n2-1 门卫室 日 内\n保安：请出示门票。','EP002')
        cast=person('CHR_001','保安',['EP001:P000003'])
        request=catalog_request(source,[cast])
        issue=next(g for g in catalog_gaps([cast],source) if g['code']=='UNLINKED_SOURCE_SPEAKER')
        refs=issue['source_evidence_ids']
        duplicate={'asset_id':'CHR_002','asset_type':'CHARACTER','name':'保安','evidence':refs,
                   'definition':{'source_name':'保安','source_character_ref':'CHR_001',
                                 'representation':'existing_identity_scope'}}
        candidate={'new_assets':[duplicate],
                   'existing_updates':[{'asset_id':'CHR_001','evidence':refs,'episode_ids':['EP002']}]}
        response={'asset_changes':[],'location_scope_updates':[],'look_scope_updates':[],
                  'speaker_bindings':{ref:{'kind':'existing','asset_id':'CHR_001'} for ref in refs}}

        def build_repair(snapshot):
            return build(request,snapshot,'同一场说话范围出现两个编号',candidate_is_decoded=True,
                         existing_catalog=[cast],validation={'category':'coverage_gap','issues':[issue]})

        audit=[]
        result=merge_result(build_repair(candidate),response,look_scope_repairs=audit)
        self.assertEqual(result['new_assets'],[])
        self.assertEqual(result['existing_updates'],candidate['existing_updates'])
        self.assertEqual(audit[0]['code'],'catalog_existing_speaker_scope_consolidated')
        # A distinct character form or an associated new LOOK cannot be retired
        # just because it cites a parent identity.
        for distinct in ({**duplicate,'definition':{**duplicate['definition'],'visual_form':'child'}},
                         duplicate):
            protected=[distinct]
            if distinct is duplicate:
                protected.append({'asset_id':'LOOK_002_A','asset_type':'LOOK','name':'新造型',
                                  'parent_asset_id':'CHR_002','definition':{}})
            with self.assertRaisesRegex(ValueError,'没有修改'):
                merge_result(build_repair({**candidate,'new_assets':protected}),response)

    def test_multi_batch_route_reaches_saved_asset_prompts(self):
        locations=['客厅','仓库','柜台','院子','走廊','办公室','值班室','餐厅','楼梯','书房']
        episodes=[]
        for i,location in enumerate(locations,1):
            action='从盒子取出铜钥匙打开档案柜。' if i==1 else '把档案册放在桌上。'
            episodes.append(f'第{i}集\n{i}-1 {location} 日 内\n人物：方遥、罗晴\n▲方遥{action}\n方遥：现在可以办了。\n罗晴：我来登记。\n')
        with tempfile.TemporaryDirectory(dir='tests/work') as directory, patch(
                'urllib.request.build_opener',side_effect=AssertionError('network forbidden')):
            provider=CatalogFixture()
            engine=Engine(Path(directory),provider=provider,seed=False)
            project=engine.create({'name':'资产闭环离线验收','source_text':''.join(episodes),'source_kind':'production_draft'})
            auto=AutoWorkflow(engine)
            flow=auto.start(project['id'],project['version'])
            with Worker(engine,provider=provider) as worker:
                for _ in range(100):
                    worker.run_once()
                    state=auto.get(flow['id'])
                    self.assertNotEqual(state['status'],'PAUSED',state.get('error'))
                    if state['stage']=='storyboard':break
                else:
                    self.fail('资产流程没有进入分镜入口')
            saved=Engine(Path(directory),provider=provider,seed=False).detail(project['id'])
            self.assertEqual(len(saved['relationships']['episodes']),10)
            self.assertEqual([row['asset_id'] for row in saved['prop_selection']['selected']],['PROP_KEY'])
            self.assertEqual(len(saved['asset_prompts']),len(saved['assets']))
