import copy
import unittest
from backend import native
from backend.catalog_continuation import reduced_batch_limit
from backend.catalog_contract import COMPACT_CONTRACT, decode_catalog, matches
from backend.catalog_repair import build, merge_result, unchanged_location_gaps
from backend.catalog_scope_evidence import check_scope_evidence, location_index, prepare_scope_evidence
from backend.missing_look import _source_blocks
from backend.planning_batches import catalog_request
from backend.source_content import catalog_gaps, project_location_evidence


def source(eid,*places):
    return {'episode_id':eid,'draft':{'blocks':[{'id':f'P{i:06d}','kind':'scene','location':place,'text':place}
                                               for i,place in enumerate(places,1)]}}


def location(aid,source_name,refs,*,episodes=(),description=''):
    return {'asset_id':aid,'name':aid,'asset_type':'LOCATION','evidence':list(refs),
            'definition':{'source_name':source_name,'description':description,'usage_rules':{'episode_ids':list(episodes)}}}


class CatalogLocationScopeTests(unittest.TestCase):
    def test_existing_location_uses_one_reference_array_in_both_live_requests(self):
        sources=[source('EP002','东岛·海岸（外）'), source('EP003','东岛·港口（外）')]
        prior=location('LOC_COAST','东岛·海岸',['EP001:P000001'],episodes=['EP001'])
        request=catalog_request(sources,[prior])
        gap=catalog_gaps([prior],sources)[0]
        repair=build(request,{'new_assets':[],'existing_updates':[]},gap['message'],
                     candidate_is_decoded=True,existing_catalog=[prior],
                     validation={'category':'coverage_gap','issues':[gap]})
        initial_item=request['response_format']['json_schema']['schema']['properties']['existing_updates']['items']
        repair_item=repair['response_format']['json_schema']['schema']['properties']['location_scope_updates']['items']
        self.assertEqual(initial_item,repair_item)
        self.assertNotIn('EP001:P000001',str(repair['payload']))
        row={'asset_id':'LOC_COAST','source_evidence_ids':['EP002:P000001']}
        self.assertTrue(matches(row,initial_item))
        self.assertFalse(matches({**row,'episode_ids':['EP002']},initial_item))
        wire={'new_assets':[],'existing_updates':[row]}
        decoded,_=decode_catalog(wire,COMPACT_CONTRACT,location_ids={'LOC_COAST'})
        with self.assertRaisesRegex(ValueError,'已存在的地点编号'):
            decode_catalog(wire,COMPACT_CONTRACT,location_ids={'LOC_OTHER'})
        self.assertEqual(decoded,merge_result(repair,{'asset_changes':[],'location_scope_updates':[row],'look_scope_updates':[]}))
        self.assertEqual(decoded['existing_updates'][0]['episode_ids'],['EP002'])
        with self.assertRaisesRegex(ValueError,'本批冻结原文证据'):
            merge_result(repair,{'asset_changes':[],'location_scope_updates':[
                {**row,'source_evidence_ids':['EP003:P000001']}],'look_scope_updates':[]})
        self.assertTrue(unchanged_location_gaps({'request':repair,'catalog_validation':{
            'category':'coverage_gap','issues':[gap]}}))

    def test_same_authority_for_first_pass_and_patch(self):
        sources=[source('EP001','东岛·海岸（外）','东岛·营地（外）','东岛·礁石后（外）','东岛·盐场（外）'),
                 source('EP002','东岛·营地（外）','东岛·礁石后（外）')]
        coast=location('LOC_COAST','东岛·海岸、营地',['EP001:P000001','EP001:P000002','EP001:P000003','EP001:P000004'],
                       episodes=['EP001'],description='近岸礁石后是营地的避风处。')
        salt=location('LOC_SALT','东岛·盐场',['EP001:P000004'],episodes=['EP001'])
        self.assertEqual(location_index([coast,salt],_source_blocks(sources))[1]['EP001','P000004','东岛·盐场'],'LOC_SALT')
        gaps=catalog_gaps([coast,salt],sources)
        scope={'evidence_policy':prepare_scope_evidence(sources,gaps,[],[coast,salt])}
        targets=scope['evidence_policy']['model_facts']['location_scope_targets']
        self.assertEqual([(t['place'],t['reusable_asset_ids']) for t in targets],
                         [('东岛·营地（外）',['LOC_COAST']),('东岛·礁石后（外）',[])])
        before={'new_assets':[],'existing_updates':[]}
        addition={'asset_id':'LOC_COAST','episode_ids':['EP002'],'evidence_paragraph_ids':['EP002:P000001']}
        check_scope_evidence(before,{'new_assets':[],'existing_updates':[addition]},scope)
        with self.assertRaisesRegex(ValueError,'缺少同地点证据'):
            check_scope_evidence(before,{'new_assets':[],'existing_updates':[{**addition,'asset_id':'LOC_SALT'}]},scope)
        with self.assertRaisesRegex(ValueError,'缺少同地点证据'):
            check_scope_evidence(before,{'new_assets':[],'existing_updates':[{**addition,'evidence_paragraph_ids':['EP002:P000002']}]},scope)

    def test_unqualified_alias_does_not_merge_different_regions(self):
        sources=[source('EP001','东岛·营地（外）','西岛·营地（外）')]
        eastern=location('LOC_E','营地',['EP001:P000001'])
        self.assertEqual(len(project_location_evidence([eastern],sources)),1)
        self.assertEqual([gap['source_name'] for gap in catalog_gaps([eastern],sources)],['西岛·营地（外）'])

    def test_short_dusk_heading_does_not_inherit_an_unrelated_usage_marker(self):
        from backend.catalog_scope_evidence import constrain_catalog_updates, location_scope_targets
        from backend.source_content import bind_source_places, repair_replayed_location_scope

        sources=[{'episode_id':'EP002','draft':{'blocks':[
            {'id':'P000001','kind':'scene','text':'2-1 陈家院子 日 外'},
            {'id':'P000002','kind':'scene','text':'2-2 村收货点 傍晚 外'},
        ]}}]
        yard=location('LOC_YARD','陈家院子',['EP002:P000001'],episodes=['EP002'])
        yard['definition']['usage_rules']['evidence_paragraph_ids']=['EP002:P000001','EP002:P000002']
        pickup=location('LOC_PICKUP','青禾镇霞石村收货点',['EP001:P000001'],episodes=['EP001'])
        catalog=[yard,pickup]
        target=location_scope_targets(catalog,sources)[1]
        self.assertEqual(target['place'],'村收货点（外）')
        self.assertEqual(target['reusable_asset_ids'],['LOC_PICKUP'])
        _,anchors=location_index(catalog,_source_blocks(sources))
        self.assertNotIn(('EP002','P000002','村收货点'),anchors)
        request={'catalog_update_scope_contract':1,'payload':{'writable_existing_asset_ids':['LOC_YARD','LOC_PICKUP'],
            'location_scope_targets':[{**target,'reusable_asset_ids':['LOC_YARD']}]}}
        updates={'new_assets':[],'existing_updates':[
            {'asset_id':aid,'evidence_paragraph_ids':['EP002:P000002']} for aid in ('LOC_YARD','LOC_PICKUP')]}
        valid,_=constrain_catalog_updates(request,updates,catalog,sources)
        self.assertEqual([row['asset_id'] for row in valid['existing_updates']],['LOC_PICKUP'])

        scene={'scene_id':'EP002_S02','place':'村收货点','source_paragraph_ids':['P000002'],
               'location_refs':['LOC_PICKUP'],'people':[{'person_ref':'CHR_1','location_refs':['LOC_PICKUP']}]}
        entry={'scenes':[{'scene_id':'EP002_S01','source_paragraph_ids':['P000001'],
                          'place':'陈家院子','location_refs':['LOC_YARD']},scene]}
        relations={'episodes':{'EP002':entry}}
        previous=copy.deepcopy(relations)
        previous['episodes']['EP002']['scenes'][1]['location_refs']=['LOC_YARD']
        bind_source_places(relations,sources,catalog)
        self.assertEqual(scene['location_refs'],['LOC_PICKUP'])
        self.assertEqual(scene['people'][0]['location_refs'],['LOC_PICKUP'])
        self.assertFalse(entry.get('unresolved'))
        audit=repair_replayed_location_scope(catalog,sources,previous,relations)
        self.assertEqual(audit[0]['source_ref'],'EP002:P000002')
        self.assertEqual(yard['definition']['usage_rules']['evidence_paragraph_ids'],['EP002:P000001'])
        self.assertEqual(pickup['definition']['usage_rules']['episode_ids'],['EP001','EP002'])

    def test_patch_compares_folded_location_scope_by_id(self):
        sources=[source('EP002','东岛·海岸（外）'),source('EP003','东岛·港口（外）')]
        coast=location('LOC_COAST','东岛·海岸',['EP001:P000001'],episodes=['EP001'])
        gaps=catalog_gaps([coast],sources)
        scope={'evidence_policy':prepare_scope_evidence(sources,gaps,[],[coast])}
        row1={'asset_id':'LOC_COAST','episode_ids':['EP002'],'evidence_paragraph_ids':['EP002:P000001']}
        row2={'asset_id':'LOC_COAST','episode_ids':['EP001'],'evidence_paragraph_ids':['EP001:P000002']}
        before={'new_assets':[],'existing_updates':[row1,row2]}
        check_scope_evidence(before,copy.deepcopy(before),scope)
        wrong={'asset_id':'LOC_COAST','episode_ids':['EP003'],'evidence_paragraph_ids':['EP003:P000001']}
        with self.assertRaisesRegex(ValueError,'缺少同地点证据'):
            check_scope_evidence(before,{**before,'existing_updates':[row1,row2,wrong]},scope)

    def test_damaged_location_is_reported_and_reused_after_an_exact_match(self):
        sources=[source('EP002','东岛·作坊废墟（外）'),source('EP003','东岛·作坊废墟（外）')]
        shop=location('LOC_SHOP','东岛·作坊',['EP002:P000001'],episodes=['EP002'])
        gaps=catalog_gaps([shop],sources)
        self.assertEqual([(g['source_name'],g['episode_ids']) for g in gaps],
                         [('东岛·作坊废墟（外）',['EP002','EP003'])])
        request=catalog_request(sources,[shop])
        self.assertEqual([row['reusable_asset_ids'] for row in request['payload']['location_scope_targets']],[[],[]])
        ruins=location('LOC_RUINS','东岛·作坊废墟',['EP003:P000001'],episodes=['EP003'])
        audit=project_location_evidence([shop,ruins],sources,new_location_ids={'LOC_RUINS'})
        self.assertEqual(audit[0]['source_ref'],'EP002:P000001')
        self.assertEqual(catalog_gaps([shop,ruins],sources),[])

    def test_new_look_number_is_recovered_only_when_the_collision_is_isolated(self):
        from backend.catalog_repair import _recover_new_look_numbers
        request={'catalog_coverage_repair':{'locked_asset_ids':['LOOK_001','LOOK_005']},
                 'original_request':{'payload':{'existing_assets':[{'asset_id':'LOOK_001','asset_type':'LOOK'}]}},
                 'candidate_before_patch':{'new_assets':[{'asset_id':'LOOK_006'}]}}
        person={'asset_id':'CHR_NEW','asset_type':'CHARACTER'}
        look={'asset_id':'LOOK_001','asset_type':'LOOK','parent_asset_id':'CHR_NEW'}
        changes={'CHR_NEW':person,'LOOK_001':look}
        audit=[]
        result=_recover_new_look_numbers(request,changes,{},audit)
        self.assertEqual(result['LOOK_007'],{**look,'asset_id':'LOOK_007'})
        self.assertEqual(audit[0]['previous'],'LOOK_001')
        self.assertEqual(changes['LOOK_001'],look)
        held=_recover_new_look_numbers(request,changes,{'look_scope_updates':[{'asset_id':'LOOK_001'}]},[])
        self.assertEqual(held,changes)

    def test_same_heading_cannot_extend_several_unrelated_existing_locations(self):
        from backend.catalog_scope_evidence import prune_conflicting_location_updates
        sources=[source('EP001','东岛·港湾（外）','东岛·沙滩（外）')]
        port=location('LOC_PORT','东岛·港湾',[])
        beach=location('LOC_BEACH','东岛·沙滩',[])
        other=location('LOC_HOUSE','东岛·屋内',[])
        before={'new_assets':[],'existing_updates':[
            {'asset_id':'LOC_PORT','episode_ids':['EP001'],'evidence_paragraph_ids':['EP001:P000001']},
            {'asset_id':'LOC_BEACH','episode_ids':['EP001'],'evidence_paragraph_ids':['EP001:P000001','EP001:P000002']},
            {'asset_id':'LOC_HOUSE','episode_ids':['EP001'],'evidence_paragraph_ids':['EP001:P000001']}]}
        output,audit=prune_conflicting_location_updates(before,[port,beach,other],sources)
        self.assertEqual(output['existing_updates'],[before['existing_updates'][0],
            {'asset_id':'LOC_BEACH','episode_ids':['EP001'],'evidence_paragraph_ids':['EP001:P000002']}])
        self.assertEqual({row['asset_id'] for row in audit},{'LOC_BEACH','LOC_HOUSE'})
        self.assertEqual(len(before['existing_updates']),3)

    def test_voice_only_identity_does_not_inherit_different_owners_visible_lines(self):
        from backend.source_content import wardrobe_candidates
        def dialogue(eid,line):
            return {'episode_id':eid,'draft':{'blocks':[{'id':'P000001','kind':'dialogue','speaker':'瞭望哨','text':line}]}}
        def person(aid,episode,visual):
            return {'asset_id':aid,'asset_type':'CHARACTER','name':episode+'瞭望哨',
                    'evidence':[episode+':P000001'],'definition':{'source_name':'瞭望哨',
                        'role_tier':'ORDINARY','visual_reference_required':visual}}
        sources=[dialogue('EP001','瞭望哨：有船！'),dialogue('EP002','瞭望哨（画外音）: 三艘船！')]
        visible=person('CHR_001','EP001',True)
        voice=person('CHR_002','EP002',False)
        _,_,gaps=wardrobe_candidates([visible,voice],set(),sources)
        self.assertEqual([(g['asset_id'],g['episode_ids']) for g in gaps],[('CHR_001',['EP001'])])
        self.assertFalse(voice['definition']['visual_reference_required'])

    def test_reconciliation_mode_uses_only_matching_parent_lineage(self):
        from backend.catalog_repair import reconciliation_scope
        snapshot={'source':{},'draft':{'confirmed_version':'v1'},'planning_staging':{'frozen':{'catalog_sha256':'a'}}}
        base={'kind':'plan_catalog','project_id':'PRJ_X','batch_episode_ids':['EP001'],'input_snapshot':snapshot}
        parent={**base,'id':'JOB_ROOT','catalog_reconcile':True,'catalog_review_only':True}
        child={**base,'id':'JOB_CHILD','auto_repair_of_job_id':'JOB_ROOT'}
        newer={**base,'id':'JOB_NEW','auto_repair_of_job_id':'JOB_CHILD'}
        jobs={row['id']:row for row in (parent,child,newer)}
        expected={'catalog_reconcile':True,'catalog_review_only':True}
        self.assertEqual(reconciliation_scope(child,jobs.get),expected)
        self.assertEqual(reconciliation_scope(newer,jobs.get),expected)
        self.assertEqual(reconciliation_scope({**child,'batch_episode_ids':['EP002']},jobs.get),{})
        self.assertEqual(reconciliation_scope({**child,'project_id':'PRJ_Y'},jobs.get),{})
        self.assertEqual(reconciliation_scope({**child,'input_snapshot':{**snapshot,'planning_staging':{}}},jobs.get),{})
        self.assertEqual(reconciliation_scope({**child,'auto_repair_of_job_id':'JOB_NEW'},jobs.get),{})
        self.assertEqual(reconciliation_scope({**parent,'catalog_reconcile':False},jobs.get),{})

    def test_catalog_delta_advertises_and_enforces_the_same_writable_ids(self):
        from backend.catalog_scope_evidence import constrain_catalog_updates
        sources=[source('EP002','东岛·海岸（外）','东岛·港口（外）')]
        coast=location('LOC_COAST','东岛·海岸',['EP001:P000001'],episodes=['EP001'])
        unrelated=location('LOC_VILLA','西岛·别墅',['EP001:P000002'],episodes=['EP001'],
                           description='不发送到模型的长篇设计')
        request=catalog_request(sources,[coast,unrelated])
        self.assertEqual(request['payload']['writable_existing_asset_ids'],['LOC_COAST'])
        self.assertEqual([row['asset_id'] for row in request['payload']['existing_assets']],['LOC_COAST'])
        self.assertEqual(request['payload']['reserved_asset_ids'],['LOC_VILLA'])
        self.assertEqual(request['payload']['read_only_identity_index'],
                         [['LOC_VILLA','LOCATION',['LOC_VILLA','西岛·别墅']]])
        self.assertNotIn('不发送到模型的长篇设计',str(request['payload']))
        reserve_only=catalog_request(sources,[unrelated])
        self.assertEqual(reserve_only['catalog_task_contract']['mode'],'delta')
        self.assertEqual(reserve_only['response_format']['json_schema']['schema']['properties']['existing_updates']['maxItems'],0)
        limits=request['response_format']['json_schema']['schema']['properties']['existing_updates']
        self.assertEqual(limits['maxItems'],1)
        self.assertEqual(limits['items']['properties']['asset_id']['enum'],['LOC_COAST'])
        one={'asset_id':'LOC_COAST','evidence_paragraph_ids':['EP002:P000001'],'episode_ids':['EP009']}
        unrelated_update={**one,'asset_id':'LOC_VILLA'}
        candidate={'new_assets':[],'existing_updates':[one,unrelated_update,one]}
        clean,audit=constrain_catalog_updates(request,candidate,[coast,unrelated],sources)
        self.assertEqual(clean['existing_updates'],[{**one,'episode_ids':['EP002']}])
        self.assertEqual({a['code'] for a in audit},
                         {'catalog_update_outside_scope','catalog_repeated_update_combined'})
        self.assertEqual(len(candidate['existing_updates']),3)

    def test_truncated_batch_continuation_tightens_but_never_expands_range(self):
        job={'batch_episode_ids':[f'EP{i:03d}' for i in range(1,24)]}
        self.assertEqual(reduced_batch_limit(job),12)
        self.assertEqual(reduced_batch_limit(job,8),8)
        self.assertEqual(reduced_batch_limit({'batch_episode_ids':['EP001']},1),1)


if __name__=='__main__':
    unittest.main()
