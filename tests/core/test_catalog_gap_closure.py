import copy
import json
import unittest
from backend import native
from backend.engine import Engine
from backend.planning_batches import freeze_catalog
from backend.catalog_gap_closure import select_gap_batch
from backend.catalog_wire_audit import audit
from backend.catalog_contract import COMPACT_CONTRACT, COMPACT_SCHEMA, encode_catalog, matches
from backend.catalog_gap_closure import CONTRACT, attach, apply, targets, unpack
from backend.catalog_task_contract import CatalogValidationError
from backend.planning_followup import catalog_followups, merge_scene_patch


def setup():
    scenes=[
        {'scene_id':'EP001_S01','source_end_id':'P2','source_paragraph_ids':['P1','P2'],
         'people':[{'person_ref':'CHR_A','presence_type':'visible','look_refs':[]}],'location_refs':['LOC_A']},
        {'scene_id':'EP001_S02','source_end_id':'P3','source_paragraph_ids':['P3'],'people':[],'location_refs':['LOC_A']}]
    hints=[
        {'kind':'MISSING_LOOK','source_evidence_ids':['P1'],'description':'换上不同战甲'},
        {'kind':'MISSING_GROUP','source_evidence_ids':['P2'],'description':'同场另外一组人'},
        {'kind':'MISSING_GROUP','source_evidence_ids':['P3'],'description':'远处路人'}]
    blocks=[{'id':'P1','kind':'action','text':'她换上深海战甲。'}, {'id':'P2','kind':'action','text':'后方有人短暂经过。'},
            {'id':'P3','kind':'action','text':'远处行人经过。'}]
    source={'episode_id':'EP001','locked_version':'draft-1','draft':{'blocks':blocks}}
    catalog=[{'asset_type':'CHARACTER','asset_id':'CHR_A','name':'甲'},
             {'asset_type':'LOCATION','asset_id':'LOC_A','name':'旧地点'}]
    entry={'scenes':scenes,'unresolved':hints}
    staging={'frozen':{'catalog':catalog},'batches':[{'source_versions':{'EP001':'draft-1'},
             'relationships':{'episodes':{'EP001':entry}}}]}
    req={'catalog_wire_contract':COMPACT_CONTRACT,'system':'base','payload':{'confirmed_sources':[source]},
         'response_format':{'json_schema':{'schema':copy.deepcopy(COMPACT_SCHEMA)}}}
    attach(req,staging,['EP001'])
    return staging,entry,req


def response(req, outcomes):
    by={'EP001:P1':'她换上深海战甲。','EP001:P2':'后方有人短暂经过。','EP001:P3':'远处行人经过。'}
    result=[]
    for t in req['payload']['gap_targets']:
        ref=t['source_evidence_ids'][0]
        status,ids=outcomes.get(ref,('unresolved',[]))
        result.append({'gap_id':t['gap_id'],'outcome':status,'asset_ids':ids,'reason':'核对原文',
                       'evidence':[{'source_ref':ref,'quote':by[ref]}]})
    return result


class CatalogGapClosureTests(unittest.TestCase):
    def prepared(self):
        st,entry,r=setup()
        st['frozen']=freeze_catalog(st['frozen']['catalog'],r['payload']['confirmed_sources'])
        project={'assets':st['frozen']['catalog'],'draft':{'confirmed_version':'draft-1'},'planning_staging':st}
        job={'kind':'plan_catalog','catalog_reconcile':True,'batch_episode_ids':['EP001'],
             'request':r,'input_snapshot':project}
        return st,entry,r,job

    def wire(self,r,outcomes,assets=()):
        delta=encode_catalog({'new_assets':list(assets),'existing_updates':[]}, COMPACT_CONTRACT)
        result={}
        for row in response(r,outcomes):
            gid=row.pop('gap_id')
            row['evidence']=[{'source_ref':a['source_ref']} for a in row['evidence']]
            result[gid]=row
        return {**delta,'gap_results':result}

    def parse(self,job,wire):
        return Engine.__new__(Engine)._parse_result(job,json.dumps(wire,ensure_ascii=False))

    def test_full_support_inventory_only_offers_owned_reuse(self):
        st,entry,r=setup()
        st['frozen']['catalog'][0]['definition']={'role_tier':'ORDINARY'}
        for slot in ('DAILY_LOCAL','SOURCE_SCENE'):
            st['frozen']['catalog'].append(dict(asset_id='LOOK_'+slot,parent_asset_id='CHR_A',asset_type='LOOK',
                name=slot,definition={'look_slot':slot}))
        req={'catalog_wire_contract':COMPACT_CONTRACT,'system':'base',
             'payload':{'confirmed_sources':r['payload']['confirmed_sources']},
             'response_format':{'json_schema':{'schema':copy.deepcopy(COMPACT_SCHEMA)}}}
        attach(req,st,['EP001'])
        item=next(t for t in req['payload']['gap_targets'] if t['kind']=='MISSING_LOOK')
        bound,unbound=req['response_format']['json_schema']['schema']['properties']['gap_results']['properties'][item['gap_id']]['anyOf']
        fields=bound['properties']
        self.assertEqual(fields['asset_ids']['minItems'],1)
        self.assertEqual(fields['outcome']['enum'],['reuse'])
        self.assertEqual(unbound['properties']['outcome']['enum'],['not_required','unresolved'])
        self.assertEqual(unbound['properties']['asset_ids']['maxItems'],0)
        self.assertNotIn('added',fields['outcome']['enum'])
        self.assertEqual(fields['asset_ids']['items']['enum'],['LOOK_DAILY_LOCAL','LOOK_SOURCE_SCENE'])
        self.assertEqual(req['payload']['wardrobe_inventory']['CHR_A']['remaining'],0)

    def test_partial_saves_only_whole_scenes(self):
        st,entry,r,job=self.prepared()
        look={'asset_type':'LOOK','asset_id':'LOOK_A','name':'战甲','parent_asset_id':'CHR_A','evidence':['EP001:P1']}
        wire=self.wire(r,{'EP001:P1':('added',['LOOK_A']),'EP001:P3':('not_required',[])},[look])
        self.assertTrue(matches(wire,r['response_format']['json_schema']['schema']))
        result=self.parse(job,wire)
        proof=result['catalog_gap_resolution']
        self.assertEqual(proof['ready_scenes'],{'EP001':['EP001_S02']})
        self.assertEqual(len(proof['decisions']),1)
        self.assertEqual(proof['quarantined_new_ids'],['LOOK_A'])
        self.assertNotIn('LOOK_A',{a['asset_id'] for a in result['frozen']['catalog']})
        st['catalog_gap_decisions']=proof['decisions']
        self.assertEqual(len(targets(st,['EP001'],remaining=True)),2)
        follow=catalog_followups(st,result['frozen'],['EP001'],ready_scenes=proof['ready_scenes'],
                                 scene_decisions=proof['scene_decisions'])
        self.assertEqual(follow['episodes']['EP001']['target_scene_ids'],['EP001_S02'])
        patched=merge_scene_patch({'relationships':{'episodes':{'EP001':{'scenes':[
              {'scene_id':'EP001_S02','source_end_id':'P3','source_evidence_ids':['P3']}],'unresolved':[]}}}},
              {'EP001':{'retained_entry':entry,'scenes':[entry['scenes'][1]]}})
        self.assertEqual(patched['relationships']['episodes']['EP001']['unresolved'],entry['unresolved'][:2])

    def test_schema_errors_locate_field_and_keep_other_scene(self):
        st,entry,r,job=self.prepared()
        wire=self.wire(r,{'EP001:P3':('not_required',[])})
        gid=r['payload']['gap_targets'][0]['gap_id']
        del wire['gap_results'][gid]['outcome']
        with self.assertRaises(CatalogValidationError) as error:unpack(r,wire)
        self.assertEqual(error.exception.issues[0]['missing'],['outcome'])
        self.assertEqual(error.exception.issues[0]['gap_id'],gid)
        proof=self.parse(job,wire)['catalog_gap_resolution']
        self.assertEqual(len(proof['decisions']),1)
        self.assertIn('outcome',proof['feedback'][gid])
        rows=response(r,{})
        del rows[0]['asset_ids']
        with self.assertRaisesRegex(CatalogValidationError,'asset_ids'):
            apply(r,rows,{'new_assets':[],'existing_updates':[]},st['frozen']['catalog'],st)
        with self.assertRaisesRegex(CatalogValidationError,'逐项'):
            unpack(r,{'new_assets':[],'existing_updates':[]})

    def test_missing_results_quarantine_scene_unknown_id_is_global_error(self):
        st,entry,r,job=self.prepared()
        wire=self.wire(r,{'EP001:P3':('not_required',[])})
        gid=next(iter(wire['gap_results']))
        del wire['gap_results'][gid]
        result=self.parse(job,wire)['catalog_gap_resolution']
        self.assertEqual(len(result['decisions']),1)
        self.assertIn(gid,result['feedback'])
        wire['gap_results']['GAP_foreign']={}
        with self.assertRaisesRegex(CatalogValidationError,'编号'):self.parse(job,wire)

    def test_no_scene_passes(self):
        st,entry,r,job=self.prepared()
        wire=self.wire(r,{'EP001:P1':('not_required',[])})
        with self.assertRaises(CatalogValidationError) as error:self.parse(job,wire)
        self.assertIn('本场仍需要',str(error.exception))
        self.assertEqual(len(error.exception.issues),3)
        self.assertNotIn('catalog_gap_decisions',st)

    def test_legacy_decision_and_reworded_anchor(self):
        st,entry,r,job=self.prepared()
        t=next(iter(targets(st,['EP001']).values()))
        legacy=t['legacy_gap_id']
        st['catalog_gap_decisions']={legacy:{'gap_id':legacy,'outcome':'reuse',
            **{k:t[k] for k in ('episode_id','scene_id','source_version','kind')},
            'target_source_evidence_ids':t['source_evidence_ids']}}
        entry['unresolved'][0]['description']='换了表达，原文相同'
        self.assertIn(t['gap_id'],targets(st,['EP001']))
        self.assertNotIn(t['gap_id'],targets(st,['EP001'],remaining=True))
        entry['unresolved'].append({**entry['unresolved'][0],'description':'同一依据另一个未指明的人'})
        with self.assertRaisesRegex(CatalogValidationError,'区分'):targets(st,['EP001'])

    def test_wrong_owner_quarantined(self):
        st,entry,r,job=self.prepared()
        look={'asset_type':'LOOK','asset_id':'LOOK_B','parent_asset_id':'CHR_B','name':'其他人的衣裳'}
        wire=self.wire(r,{'EP001:P1':('added',['LOOK_B']),'EP001:P3':('not_required',[])},[look])
        proof=self.parse(job,wire)['catalog_gap_resolution']
        self.assertEqual(proof['quarantined_new_ids'],['LOOK_B'])
        self.assertEqual(proof['ready_scenes'],{'EP001':['EP001_S02']})

    def test_historical_receipt_keeps_issued_atomic_policy(self):
        st,entry,r,job=self.prepared()
        r.pop('catalog_gap_scene_policy')
        with self.assertRaises(CatalogValidationError):
            self.parse(job,self.wire(r,{'EP001:P3':('not_required',[])}))

    def test_wire_diagnostics_are_separate_from_semantics(self):
        st,entry,r,job=self.prepared()
        fmt=r['response_format']
        fmt.update(type='json_schema');fmt['json_schema']['strict']=True
        wire=self.wire(r,{})
        self.assertEqual(audit(fmt,json.dumps(wire))['status'],'matches')
        del wire['gap_results'][next(iter(wire['gap_results']))]['reason']
        self.assertEqual(audit(fmt,json.dumps(wire))['status'],'shape_mismatch')
        self.assertEqual(audit(fmt,'{"a":1,"a":2}')['status'],'invalid_json')
        self.assertIsNone(audit({},'{}'))


    def test_large_scene_resumes_without_publishing_half_scene(self):
        st,entry,r,job=self.prepared()
        source=r['payload']['confirmed_sources'][0]
        blocks=[{'id':f'P{i:02}','kind':'action','text':'远处有行人。'} for i in range(1,21)]
        source['draft']['blocks']=blocks
        scene=entry['scenes'][0]
        scene.update(people=[],source_end_id='P20',source_paragraph_ids=[b['id'] for b in blocks])
        entry['scenes']=[scene]
        entry['unresolved']=[{'kind':'MISSING_GROUP','source_evidence_ids':[b['id']],'description':'远处的行人'} for b in blocks]
        def prepare():
            pending=targets(st,['EP001'],remaining=True)
            # Rebuild the request from a fresh catalog request, as the scheduler does.
            req={'catalog_wire_contract':COMPACT_CONTRACT,'system':'','payload':{'confirmed_sources':[source]},
                 'response_format':{'json_schema':{'schema':copy.deepcopy(COMPACT_SCHEMA)}}}
            attach(req,st,['EP001'],select_gap_batch(pending))
            return req
        def page_wire(req):
            return {'new_assets':[],'existing_updates':[],'gap_results':{t['gap_id']:{
                'asset_ids':[],'outcome':'not_required','reason':'远处临时背景',
                'evidence':[{'source_ref':t['source_evidence_ids'][0]}]} for t in req['payload']['gap_targets']}}
        job['request']=prepare()
        first=page_wire(job['request'])
        self.assertEqual(len(first['gap_results']),12)
        result=self.parse(job,first)
        self.assertNotIn('frozen',result)
        engine=Engine.__new__(Engine)
        engine._publish(job['input_snapshot'],job,result)
        self.assertNotIn('catalog_gap_decisions',st)
        self.assertNotIn('relationship_followups',st)
        saved=json.loads(json.dumps(st))
        job['input_snapshot']['planning_staging']=st=saved
        job['request']=prepare()
        second=page_wire(job['request'])
        self.assertEqual(len(second['gap_results']),8)
        self.assertFalse(first['gap_results'].keys() & second['gap_results'].keys())
        bad=copy.deepcopy(second);next(iter(bad['gap_results'].values()))['evidence']=[]
        with self.assertRaises(CatalogValidationError):self.parse(job,bad)
        self.assertEqual(len(st['catalog_gap_page']['wire']['gap_results']),12)
        final=self.parse(job,second)
        self.assertEqual(len(final['catalog_gap_resolution']['decisions']),20)
        self.assertEqual(final['catalog_gap_resolution']['ready_scenes'],{'EP001':['EP001_S01']})
        self.assertNotIn('catalog_gap_decisions',st)
        st['frozen']['catalog_sha256']='changed'
        with self.assertRaisesRegex(CatalogValidationError,'已变化'):self.parse(job,second)
        self.assertEqual(len(targets(st,['EP001'],remaining=True)),20)

    def test_reuse_of_new_look_depends_on_successful_owner_scene(self):
        st,entry,r,job=self.prepared()
        entry['unresolved'][2]['kind']='MISSING_LOOK'
        entry['unresolved'][2]['target_ref']='CHR_A'
        entry['scenes'][1]['people']=[{'person_ref':'CHR_A','presence_type':'visible','look_refs':[]}]
        r['response_format']['json_schema']['schema']=copy.deepcopy(COMPACT_SCHEMA)
        attach(r,st,['EP001'])
        look={'asset_type':'LOOK','asset_id':'LOOK_A','name':'战甲','parent_asset_id':'CHR_A','evidence':['EP001:P1']}
        outcomes={'EP001:P1':('added',['LOOK_A']),'EP001:P3':('reuse',['LOOK_A'])}
        wire=self.wire(r,outcomes,[look])
        with self.assertRaises(CatalogValidationError):self.parse(job,wire)
        outcomes['EP001:P2']=('not_required',[])
        result=self.parse(job,self.wire(r,outcomes,[look]))
        self.assertEqual(result['catalog_gap_resolution']['accepted_new_ids'],['LOOK_A'])
        self.assertEqual(len(result['catalog_gap_resolution']['decisions']),3)


    def test_scheduler_reworded_gap_stops_after_second_dispatch(self):
        from unittest.mock import Mock
        from backend.auto_workflow import AutoWorkflow, FlowError
        st,entry,r,job=self.prepared()
        runner=AutoWorkflow.__new__(AutoWorkflow)
        runner._start_job=Mock(return_value={'job':{'id':'local-test'},'project':{'version':1}})
        p={**job['input_snapshot'],'id':'PRJ_local','version':1}
        flow={'id':'flow1'}
        runner._submit_catalog_reconcile(flow,p,st['batches'])
        before=list(runner._start_job.call_args.args[1]['catalog_gap_target_ids'])
        entry['unresolved'][0]['description']='更换表述，证据不变'
        runner._submit_catalog_reconcile(flow,p,st['batches'])
        self.assertEqual(runner._start_job.call_args.args[1]['catalog_gap_target_ids'],before)
        with self.assertRaisesRegex(FlowError,'两次'):runner._submit_catalog_reconcile(flow,p,st['batches'])
        self.assertEqual(runner._start_job.call_count,2)

    def test_real_provider_records_shape_without_converting_success_to_unknown(self):
        from unittest.mock import MagicMock,patch
        from backend.provider import RealProvider
        spec={'type':'json_schema','json_schema':{'name':'r52_catalog_observation','strict':True,
            'schema':{'type':'object','properties':{'k':{'type':'string'}},'required':['k'],'additionalProperties':False}}}
        reply=MagicMock()
        reply.__enter__.return_value=reply
        reply.headers={'Content-Type':'application/json'}
        reply.status=200
        reply.read.return_value=b'{"choices":[{"finish_reason":"stop","message":{"content":"{}"}}]}'
        cfg={'model':'local-fixture','endpoint':'https://test.invalid/v1','api_key':'offline-fixture'}
        with patch('backend.provider.urllib.request.build_opener') as opener:
            opener.return_value.open.return_value=reply
            result=RealProvider(lambda _:cfg).dispatch({'system':'fixture','payload':{},'response_format':spec})
        self.assertEqual(result['raw'],'{}')
        self.assertEqual(result['artifacts']['wire_schema_audit']['status'],'shape_mismatch')
        self.assertEqual(opener.return_value.open.call_count,1)
