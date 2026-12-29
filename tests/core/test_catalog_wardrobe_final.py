import copy
import json
import unittest

from backend import native
from backend.auto_workflow import AutoWorkflow
from backend.catalog_contract import encode_catalog, COMPACT_CONTRACT, matches
from backend.catalog_repair import build as repair_request, merge_result, missing_look_number_collision
from backend.catalog_task_contract import CatalogValidationError
from backend.catalog_wardrobe import (FINAL_MODE, SCRIPT_WARDROBE, STAGED_WARDROBE, accept, check_wardrobe, existing_events,
    pending, project_proven_english_aliases, request, targets)
from backend.catalog_scope_evidence import physical_key
from backend.engine import Engine
from backend.planning_batches import catalog_request, freeze_catalog
from backend.source_content import wardrobe_candidates
from backend.wardrobe_review import (
    accept as accept_review, accept_repair as accept_review_repair,
    repair_request as review_evidence_request, request as review_request,
)


def source(n, name='Erik'):
    return {'episode_id':f'EP{n:03}', 'locked_version':f'v{n}',
            'draft':{'blocks':[{'id':'P000001','kind':'dialogue','speaker':name,'text':name+': Hello.'}]}}


def toon(aid,name,lead=True):
    return {'asset_id':aid,'asset_type':'CHARACTER','name':name,'scope':'GLOBAL','definition_status':'LOCKED',
            'definition':{'source_name':name,'role_tier':'LEAD' if lead else 'ORDINARY','visual_reference_required':True},'evidence':['EP001:P000001']}


def attire(aid,slot,ep=1,parent='CHR_001',design=None):
    return {'asset_id':aid,'asset_type':'LOOK','name':aid,'scope':'GLOBAL','parent_asset_id':parent,'definition_status':'LOCKED',
            'definition':{'look_slot':slot,'character_name':'Erik Dawson','wardrobe_base':design or aid,
                          'usage_rules':{'episode_ids':[f'EP{ep:03}']}},
            'evidence':[f'EP{ep:03}:P000001']}


class CatalogWardrobeTests(unittest.TestCase):
    def setUp(self):
        self.sources=[source(i) for i in (1,2,3)]
        self.person=toon('CHR_001','Erik Dawson')
        self.person['definition']['lead_role']='male_lead'
        self.early=attire('LOOK_001','DAILY_LOCAL')
        self.wedding=attire('LOOK_002','SPECIAL_WEDDING')
        self.catalog=[self.person,self.early,self.wedding]
        self.frozen=freeze_catalog(self.catalog,self.sources)
        self.frozen['daily_wardrobe_policy']=FINAL_MODE

    def test_partial_accepts_source_backed_special_without_requesting_three(self):
        self.person['definition']['aliases']=['Erik']
        _,_,gaps=wardrobe_candidates([self.person,self.wedding],set(),self.sources[:1],finalize_daily=False)
        self.assertFalse(gaps)
        _,_,gaps=wardrobe_candidates([self.person],set(),self.sources[:1],finalize_daily=False)
        self.assertIn('需要 1 套',gaps[0]['message'])

    def test_archived_photo_look_keeps_adult_identity_and_daily_slots(self):
        from backend.outfit_selection_rules import SOURCE_SCENE_LOOK

        self.person['definition']['lead_role']='female_lead'
        daily=[attire('LOOK_'+stage, 'DAILY_'+stage) for stage in ('EARLY','MIDDLE','LATE')]
        before=[self.person,*daily]
        recorded=attire('LOOK_PHOTO','DAILY_YOUNG',design='棉布连衣裙')
        recorded['definition']['usage_rules']['special_trigger']='仅用于旧照片'
        blocks=self.sources[0]['draft']['blocks']
        blocks.append({'id':'P000002','kind':'action','text':'▲照片上，年轻的 Erik Dawson 穿着一条棉布连衣裙。'})
        recorded['evidence'].append('EP001:P000002')
        with self.assertRaises(CatalogValidationError):
            check_wardrobe(before,[*before,recorded],self.sources)
        normalized=check_wardrobe(before,[*before,recorded],self.sources,scene_repair=True)
        self.assertEqual(normalized[0]['source_refs'],['EP001:P000002'])
        self.assertEqual(recorded['definition']['look_slot'],SOURCE_SCENE_LOOK)
        self.assertEqual(recorded['parent_asset_id'],self.person['asset_id'])
        self.assertTrue(all(look['definition']['look_slot'].startswith('DAILY_') for look in daily))
        other=attire('LOOK_UNGROUNDED',SOURCE_SCENE_LOOK)
        with self.assertRaisesRegex(CatalogValidationError,'动作或闪回标题'):
            check_wardrobe([*before,recorded],[*before,recorded,other],self.sources,scene_repair=True)

    def test_no_wardrobe_call_without_main_character_clues_or_clothes(self):
        person=toon('CHR_001','方林',False)
        frozen=freeze_catalog([person,self.early],self.sources)
        frozen.update(daily_wardrobe_policy=FINAL_MODE,script_wardrobe_policy=SCRIPT_WARDROBE,
                      catalog_wardrobe_stages=STAGED_WARDROBE)
        self.assertFalse(pending(frozen,list(frozen['source_versions']),self.sources))
        self.sources[0]['draft']['blocks'].append(dict(id='P2',kind='action',text='方林穿着黑色长风衣。'))
        self.assertTrue(pending(frozen,list(frozen['source_versions']),self.sources))

    def test_final_review_promotes_only_declared_adult_and_preserves_id(self):
        candidate=toon('CHR_001','叶示远',False)
        candidate['definition'].update(role_tier='IMPORTANT',gender='male')
        sources=[source(i,'叶示远') for i in (1,2,3)]
        for s in sources:
            s['draft']['blocks'].append(dict(id='P2',kind='action',text='叶示远站起身。'))
        frozen=freeze_catalog([candidate,self.early],sources)
        frozen.update(daily_wardrobe_policy=FINAL_MODE,script_wardrobe_policy=SCRIPT_WARDROBE,
                      catalog_wardrobe_stages=STAGED_WARDROBE)
        req=request(frozen,sources)
        review={role:dict(person_ref=None,reason='主线无依据') for role in
                req['response_format']['json_schema']['schema']['properties']['lead_review']['properties']}
        self.assertEqual(req['payload']['lead_candidates']['CHR_001']['lines'],3)
        reply=dict(new_assets=[],assignments=[],event_scene_reviews=[],lead_review=review)
        saved=accept(req,frozen,reply)['frozen']['catalog']
        self.assertEqual(saved[0]['definition']['role_tier'],'IMPORTANT')
        review['male_lead']=dict(person_ref='CHR_001',reason='全剧主线男主')
        with self.assertRaisesRegex(ValueError,'未覆盖全部'):
            accept(req,frozen,reply)
        slots={x['stage']:x['asset_id'] for x in req['payload']['new_daily_slots']}
        added=[attire(slots[stage],'DAILY_'+stage,i) for i,stage in enumerate(('MIDDLE','LATE'),2)]
        reply.update(assignments=[dict(person_ref='CHR_001',EARLY='LOOK_001',MIDDLE=slots['MIDDLE'],
            LATE=slots['LATE'],MIDDLE_START='EP002',LATE_START='EP003')],
            new_assets=encode_catalog(dict(new_assets=added,existing_updates=[]),COMPACT_CONTRACT)['new_assets'])
        self.assertTrue(matches(reply,req['response_format']['json_schema']['schema']))
        saved=accept(req,frozen,reply)['frozen']['catalog']
        self.assertEqual(saved[0]['definition']['lead_role'],'male_lead')
        self.assertEqual(candidate['definition']['role_tier'],'IMPORTANT')
        self.assertEqual({look['parent_asset_id'] for look in saved[1:]},{'CHR_001'})
        self.assertEqual({look['definition']['daily_story_stage'] for look in saved[1:]},{'EARLY','MIDDLE','LATE'})

    def test_same_design_shares_one_slot_before_quota_check_but_colour_and_history_do_not(self):
        from backend.source_scene_wardrobe_reuse import combine_designs
        from backend.missing_look import _source_blocks
        sources=[source(1),source(2)]
        for s in sources:
            s['draft']['blocks'][0].update(kind='action',text='周言穿着黑色风衣。')
        additions=[attire('LOOK_COAT_'+str(i),'SOURCE_SCENE',i,design='翻领长款风衣') for i in (1,2)]
        eligible={a['asset_id'] for a in additions}
        def run():return combine_designs(additions,_source_blocks(sources),eligible)
        result,changes=run()
        self.assertEqual(result[0]['evidence'],['EP001:P000001','EP002:P000001'])
        self.assertEqual(changes['LOOK_COAT_2']['canonical'],'LOOK_COAT_1')
        self.assertEqual(additions[0]['evidence'],['EP001:P000001'])
        additions[1]['definition']['color']='blue'
        self.assertEqual(len(run()[0]),2)
        additions[1]['definition'].pop('color')
        additions[1]['parent_asset_id']='CHR_002'
        self.assertEqual(len(run()[0]),2)
        additions[1]['parent_asset_id']='CHR_001'
        sources[1]['draft']['blocks'][0]['text']='闪回中，周言穿着黑色风衣。'
        self.assertEqual(len(run()[0]),2)

    def test_no_extra_images_from_holding_clothes_screen_text_or_hand_flashbacks(self):
        cast=[toon('CHR_001','徐然',False),toon('CHR_002','陶云',False)]
        for row in cast:row['definition']['role_tier']='IMPORTANT'
        docs=[source(i) for i in range(1,7)]
        for doc,text in zip(docs,[
            '徐然死死攥着那件脏睡衣。',
            '屏幕上只有徐然的姓名和一行红字。',
            '陶云那双手在徐然脑海里闪回。',
            '徐然换上一副讨好的笑脸。',
            '徐然看着身穿酒红色睡裙的陶云。',
            '手机屏幕上，徐然身穿白大褂。',
        ]):
            doc['draft']['blocks'].append(dict(id='P000002',kind='action',text=text))
        frozen=freeze_catalog([*cast,self.early,attire('LOOK_B','DAILY_LOCAL',parent='CHR_002')],docs)
        frozen.update(daily_wardrobe_policy=FINAL_MODE,script_wardrobe_policy=SCRIPT_WARDROBE,
                      catalog_wardrobe_stages=STAGED_WARDROBE)
        payload=request(frozen,docs)['payload']
        self.assertEqual([x['scene_ref'][:5] for x in payload['event_scene_candidates']],['EP005','EP006'])
        self.assertEqual({(x['person_ref'],x['look_slot']) for x in payload['new_event_slots']},
                         {('CHR_002','SPECIAL_SLEEPWEAR'),('CHR_001','SOURCE_SCENE')})
        self.assertEqual(payload['confirmed_sources'],docs)

    def test_support_nomination_does_not_open_unlimited_outfit_choices(self):
        person=toon('CHR_001','孟飞',False)
        person['definition'].update(role_tier='IMPORTANT',gender='male')
        docs=[source(i,'孟飞') for i in range(1,5)]
        for doc,cloth in zip(docs,['暗红长大衣','蓝色条纹西装','灰色休闲外套','雪白色衬衫']):
            doc['draft']['blocks'].append(dict(id='P000002',kind='action',text='孟飞穿着'+cloth+'。'))
        frozen=freeze_catalog([person,self.early],docs)
        frozen.update(daily_wardrobe_policy=FINAL_MODE,script_wardrobe_policy=SCRIPT_WARDROBE,
                      catalog_wardrobe_stages=STAGED_WARDROBE)
        req=request(frozen,docs)
        payload=req['payload']
        self.assertEqual(len(payload['new_event_slots']),2)
        self.assertTrue(all(x['only_if_lead'] for x in payload['new_daily_slots']))
        self.assertEqual(payload['wardrobe_inventory']['CHR_001']['designs']['LOOK_001']['wardrobe_base'],'LOOK_001')
        extra=payload['lead_candidates']['CHR_001']['extra_slots_if_lead']
        self.assertEqual(len(extra),2)
        new=attire(extra[0]['asset_id'],'SOURCE_SCENE')
        new['evidence']=['EP001:P000002']
        reviews=[dict(scene_ref=x['scene_ref'],look_refs=[],note='保留原装') for x in payload['event_scene_candidates']]
        reviews[0]['look_refs']=[new['asset_id']]
        rsp=dict(lead_review={'male_lead':dict(person_ref=None,reason='配角')},assignments=[],
                 event_scene_reviews=reviews,new_assets=encode_catalog(dict(new_assets=[new],existing_updates=[]),
                                                                     COMPACT_CONTRACT)['new_assets'])
        with self.assertRaisesRegex(ValueError,'预留'):accept(req,frozen,rsp)

    def test_repeated_distinctive_source_outfit_reuses_one_design_and_both_scene_refs(self):
        person=toon('CHR_001','叶林',False)
        person['definition']['role_tier']='IMPORTANT'
        docs=[source(i) for i in (1,2)]
        for doc,text in zip(docs,['一袭正红色高定西装、短发利落的叶林，走向领奖台。','叶林身穿一袭剪裁利落的正红色高定西装，向台下鼓掌。']):
            doc['draft']['blocks'][0].update(kind='action',text=text)
        frozen=freeze_catalog([person,self.early],docs)
        frozen.update(daily_wardrobe_policy=FINAL_MODE,script_wardrobe_policy=SCRIPT_WARDROBE,
                      catalog_wardrobe_stages=STAGED_WARDROBE)
        req=request(frozen,docs)
        ids=[x['asset_id'] for x in req['payload']['new_event_slots']]
        additions=[attire(aid,'SOURCE_SCENE',i,design=label) for i,(aid,label) in
                   enumerate(zip(ids,['正红色高定西装套裙','剪裁利落的正红色高定西装']),1)]
        def close():
            reply=dict(assignments=[],event_scene_reviews=[
                dict(scene_ref=doc['episode_id']+':P000001',look_refs=[aid],note='原文明确')
                for doc,aid in zip(docs,ids)],new_assets=encode_catalog(
                    dict(new_assets=additions,existing_updates=[]),COMPACT_CONTRACT)['new_assets'])
            self.assertTrue(matches(reply,req['response_format']['json_schema']['schema']))
            return accept(req,frozen,reply)['frozen']
        result=close()
        self.assertEqual(len(result['catalog']),3)
        self.assertEqual([item['look_refs'] for item in result['event_scene_reviews']],[[ids[0]],[ids[0]]])
        self.assertEqual(result['catalog'][-1]['evidence'],['EP001:P000001','EP002:P000001'])
        additions[-1]['definition']['color']='深蓝色'
        self.assertEqual(len(close()['catalog']),4)
        additions[-1]['definition'].pop('color')
        docs[-1]['draft']['blocks'][0]['text']='叶林身穿另一套正红色高定西装，向台下鼓掌。'
        self.assertEqual(len(close()['catalog']),4)

    def test_removing_an_outer_layer_reuses_the_owned_outfit(self):
        from backend.source_scene_wardrobe_reuse import reuse
        ref='EP001:P000001'
        self.sources[0]['draft']['blocks'][0].update(kind='action',text='Erik脱下外套。')
        new=attire('LOOK_LAYER','SOURCE_SCENE')
        request={'payload':{'gap_targets':[dict(gap_id='G1',kind='MISSING_LOOK',target_person_ref='CHR_001',
                    allowed_evidence_ids=[ref],daily_look_default='LOOK_001')]}}
        delta=dict(new_assets=[new],existing_updates=[])
        rows=[dict(gap_id='G1',outcome='added',asset_ids=['LOOK_LAYER'])]
        result,decisions,audit=reuse(request,self.catalog,delta,rows,self.sources,{},lambda ids:[])
        self.assertEqual(result['new_assets'],[])
        self.assertEqual(decisions[0]['asset_ids'],['LOOK_001'])
        self.assertEqual(audit[0]['code'],'reuse_outfit_state')
        self.assertEqual(rows[0]['asset_ids'],['LOOK_LAYER'])
        self.sources[0]['draft']['blocks'][0]['text']='Erik脱下旧羽绒服和围裙。'
        coat=attire('LOOK_WINTER','SOURCE_SCENE',design='旧羽绒服和围裙')
        base=attire('LOOK_ORIGINAL','DAILY_EARLY',design='家居服与围裙')
        prior=[*self.catalog,coat,base]
        _,decisions,_=reuse(request,prior,delta,rows,self.sources,{},lambda ids:[])
        self.assertEqual(decisions[0]['asset_ids'],['LOOK_WINTER'])
        self.sources[0]['draft']['blocks'][0]['text']='Erik脱下围裙。'
        self.assertEqual(reuse(request,prior,delta,rows,self.sources,{},lambda ids:[]),(delta,rows,[]))

    def test_alias_requires_exact_dialogue_and_unambiguous_first_name(self):
        a=copy.deepcopy(self.person)
        self.assertEqual(project_proven_english_aliases([a],self.sources)[0]['alias'],'Erik')
        other=toon('CHR_002','Erik Foster',False)
        self.assertEqual(project_proven_english_aliases([copy.deepcopy(self.person),other],self.sources),[])
        other=toon('CHR_002','Erik',False)
        self.assertEqual(project_proven_english_aliases([copy.deepcopy(self.person),other],self.sources),[])
        a=copy.deepcopy(self.person); a['evidence']=['EP004:P000001']
        self.assertEqual(project_proven_english_aliases([a],self.sources),[])

    def test_same_source_attire_reuses_id_across_events_without_merging_flashbacks(self):
        from backend.source_scene_wardrobe_reuse import reuse

        person=toon('CHR_001','陈晴')
        old=attire('LOOK_RED_PRIOR','SOURCE_SCENE')
        old['definition']['usage_rules']['evidence_paragraph_ids']=['EP001:P000001']
        new=attire('LOOK_RED_THIS_SCENE','SOURCE_SCENE',ep=3)
        ref='EP003:P000001'
        rows=[{'gap_id':'G1','outcome':'added','asset_ids':[new['asset_id']],
               'evidence':[{'source_ref':ref}],'reason':'Different ceremony.'}]
        req={'payload':{'gap_targets':[{'gap_id':'G1','kind':'MISSING_LOOK',
              'target_person_ref':person['asset_id'],'allowed_evidence_ids':[ref]}]}}
        delta={'new_assets':[new],'existing_updates':[]}
        earlier=source(1)
        earlier['draft']['blocks'][0].update(kind='action',text='一袭正红色高定西装、短发利落的陈晴，走上台。')
        current=source(3)
        current['draft']['blocks'][0].update(kind='action',text='陈晴身穿一袭剪裁利落的正红色高定西装，上台发言。')
        def project(sources, version='v1'):
            return reuse(req,[person,old],delta,rows,sources,{'EP001':version},
                         lambda ids: [earlier] if ids=={'EP001'} else [])
        result,decisions,audit=project([current])
        self.assertEqual(result['new_assets'],[])
        self.assertEqual(result['existing_updates'],[{'asset_id':old['asset_id'],'episode_ids':['EP003'],
                                                       'evidence_paragraph_ids':[ref]}])
        self.assertEqual((decisions[0]['asset_ids'],decisions[0]['outcome']),([old['asset_id']],'reuse'))
        self.assertEqual(audit[0]['code'],'reuse_source_scene_look')
        self.assertEqual(rows[0]['outcome'],'added')
        self.assertEqual(project([current],version='stale'),(delta,rows,[]))
        current['draft']['blocks'].insert(0,{'id':'P000000','kind':'scene','text':'内景 · 十年前闪回'})
        self.assertEqual(project([current]),(delta,rows,[]))
        current['draft']['blocks'].pop(0)
        current['draft']['blocks'][0]['text']='陈晴身穿一袭深蓝色高定西装，上台发言。'
        self.assertEqual(project([current]),(delta,rows,[]))

    def test_dash_punctuation_matches_but_distinct_place_not_flattened(self):
        self.assertEqual(physical_key('TEMPLE — WEDDING HALL'),physical_key('TEMPLE - WEDDING HALL'))
        self.assertNotEqual(physical_key('TEMPLE - WEDDING HALL'),physical_key('TEMPLE - COUNCIL HALL'))

    def test_phase_submission_waits_for_complete_sources_and_does_not_repeat(self):
        p={'version':8,'episodes':[{'id':s['episode_id']} for s in self.sources]}
        stage=p['planning_staging']={'frozen':copy.deepcopy(self.frozen),'batches':[]}
        flow={'id':'FLOW','plan_phase':'catalog'}
        called=[]
        auto=AutoWorkflow.__new__(AutoWorkflow)
        auto._submit=lambda f,b:called.append(b)
        del stage['frozen']['source_versions']['EP003']
        self.assertFalse(auto._advance_catalog_review(flow,p))
        stage['frozen']=copy.deepcopy(self.frozen)
        self.assertTrue(auto._advance_catalog_review(flow,p))
        self.assertTrue(called[0]['catalog_wardrobe_finalize'])
        self.assertEqual(len(called[0]['batch_episode_ids']),3)
        stage['frozen']['daily_wardrobe_final']=FINAL_MODE
        self.assertFalse(auto._advance_catalog_review(flow,p))

    def example(self):
        req=request(self.frozen,self.sources)
        slots={item['stage']:item['asset_id'] for item in req['payload']['new_daily_slots']}
        added=[attire(slots['MIDDLE'],'DAILY_MIDDLE',2),attire(slots['LATE'],'DAILY_LATE',3)]
        encoded=encode_catalog({'new_assets':added,'existing_updates':[]}, COMPACT_CONTRACT)['new_assets']
        response={'assignments':[{'person_ref':'CHR_001','EARLY':'LOOK_001','MIDDLE':slots['MIDDLE'],'LATE':slots['LATE'],
                    'MIDDLE_START':'EP002','LATE_START':'EP003'}],'new_assets':encoded,'event_scene_reviews':[]}
        return req,response

    def test_final_receipt_uses_existing_id_keeps_special_and_locks_stages(self):
        req,result=self.example()
        parsed=Engine.__new__(Engine)._parse_result({'kind':'plan_catalog','request':req,'input_snapshot':{'planning_staging':{'frozen':self.frozen}}},json.dumps(result))
        frozen=parsed['frozen']
        self.assertFalse(pending(frozen,['EP001','EP002','EP003']))
        looks={r['asset_id']:r for r in frozen['catalog']}
        self.assertEqual(looks['LOOK_002'],self.wedding)
        self.assertEqual(looks['LOOK_001']['definition']['daily_story_stage'],'EARLY')
        self.assertEqual(looks[result['assignments'][0]['LATE']]['definition']['usage_rules']['phases'],['LATE'])
        self.assertEqual(len(looks),5)

    def test_final_schema_has_closed_component_references_and_accepts_wire_response(self):
        req,response=self.example()
        schema=req['response_format']['json_schema']['schema']
        refs=set()
        def collect(node):
            if isinstance(node,dict):
                if '$ref' in node:refs.add(node['$ref'])
                for v in node.values():collect(v)
            elif isinstance(node,list):
                for v in node:collect(v)
        collect(schema)
        self.assertIn('#/$defs/group',refs)
        for ref in refs:
            target=schema
            for part in ref.removeprefix('#/').split('/'):
                self.assertIn(part,target)
                target=target[part]
            self.assertIsInstance(target,dict)
        self.assertTrue(matches(response,schema))

    def test_final_rejects_special_duplicate_and_wrong_versions(self):
        req,obj=self.example()
        for bad in ('LOOK_002','LOOK_001','LOOK_999'):
            changed=copy.deepcopy(obj); changed['assignments'][0]['LATE']=bad
            changed['new_assets'].pop()
            with self.assertRaisesRegex(ValueError,'本人不同的日常造型'):
                accept(req,self.frozen,changed)
        bad=copy.deepcopy(self.frozen);bad['source_versions']['EP002']='bad'
        with self.assertRaisesRegex(ValueError,'版本'):
            accept(req,bad,obj)

    def test_only_confirmed_leads_get_three_stages_regardless_of_project_age(self):
        male=toon('CHR_002','Erik Dawson')
        female=toon('CHR_003','Mara Diaz')
        male['definition']['lead_role']='male_lead'
        female['definition']['lead_role']='female_lead'
        unconfirmed=toon('CHR_001','Unconfirmed lead')
        catalog=[unconfirmed,male,female]
        self.assertEqual(targets(catalog),[male,female])
        migrated={**self.frozen,'script_wardrobe_policy':SCRIPT_WARDROBE,'catalog_wardrobe_stages':STAGED_WARDROBE}
        self.assertEqual(request(self.frozen,self.sources),request(migrated,self.sources))
        self.assertEqual(catalog_request(self.sources,[])['script_wardrobe_policy'],SCRIPT_WARDROBE)

    def test_event_looks_are_scoped_to_one_category_per_character_with_source(self):
        wedding=source(1)
        wedding['draft']['blocks'].insert(0,{'id':'P000000','kind':'scene','text':'婚礼大厅'})
        other=toon('CHR_002','Mara Diaz',False)
        self.person['definition']['lead_role']='male_lead'
        first=attire('LOOK_WEDDING_FIRST','SPECIAL_WEDDING_GOWN')
        duplicate=attire('LOOK_WEDDING_REPEATED','SPECIAL_WEDDING')
        different_person=attire('LOOK_WEDDING_MARA','SPECIAL_WEDDING',parent='CHR_002')
        locked=[self.person,other,first]
        check_wardrobe(locked,[*locked,different_person],[wedding])
        with self.assertRaisesRegex(CatalogValidationError,'LOOK_WEDDING_FIRST'):
            check_wardrobe(locked,[*locked,duplicate],[wedding])
        with self.assertRaisesRegex(CatalogValidationError,'原稿场次依据'):
            check_wardrobe([self.person],[self.person,first],self.sources)
        self.assertEqual(existing_events(locked),
                         [{'asset_id':'LOOK_WEDDING_FIRST','person_ref':'CHR_001','look_slot':'SPECIAL_WEDDING'}])

    def test_stage_checks_special_clothing_and_reviews_all_candidate_scenes(self):
        person=toon('CHR_001','Erik Dawson',False)
        person['definition']['role_tier']='IMPORTANT'
        sources=[source(1),source(2),source(3)]
        for document, heading, action in zip(sources,('病房','毕业典礼','病房'),
                ('Erik wears a striped hospital gown.','Erik carries his graduation gown.','Erik walks inside.')):
            document['draft']['blocks'][:0]=[{'id':'P000000','kind':'scene','text':heading},
                                             {'id':'P000009','kind':'action','text':action}]
        base=[person,self.early]
        frozen=freeze_catalog(base,sources)
        frozen.update(daily_wardrobe_policy=FINAL_MODE, script_wardrobe_policy=SCRIPT_WARDROBE,
                      catalog_wardrobe_stages=STAGED_WARDROBE)
        self.assertTrue(pending(frozen,['EP001','EP002','EP003']))
        req=request(frozen,sources)
        self.assertIn('SPECIAL_GRADUATION',req['system'])
        self.assertIn('SPECIAL_HOSPITAL',req['system'])
        slots={row['look_slot']:row['asset_id'] for row in req['payload']['new_event_slots']}
        gown=attire(slots['SPECIAL_HOSPITAL'],'SPECIAL_HOSPITAL')
        gown['evidence']=['EP001:P000009']
        with self.assertRaisesRegex(CatalogValidationError,'全剧服装阶段'):
            check_wardrobe(base,[*base,gown],sources,base_only=True)
        graduation=attire(slots['SPECIAL_GRADUATION'],'SPECIAL_GRADUATION',2)
        graduation['evidence']=['EP002:P000009']
        with self.assertRaisesRegex(CatalogValidationError,'原稿场次依据'):
            check_wardrobe(base,[*base,graduation],sources)
        worn_sources=copy.deepcopy(sources)
        worn_sources[1]['draft']['blocks'][1]['text']='Erik wears his graduation gown.'
        check_wardrobe(base,[*base,graduation],worn_sources)
        check_wardrobe(base,[*base,gown,graduation],worn_sources)
        mistaken=attire('LOOK_UNEVIDENCED','SPECIAL_HOSPITAL',3)
        with self.assertRaisesRegex(CatalogValidationError,'原稿场次依据'):
            check_wardrobe(base,[*base,mistaken],sources)
        encoded=encode_catalog({'new_assets':[gown],'existing_updates':[]},COMPACT_CONTRACT)['new_assets']
        reviews=[{'scene_ref':'EP001:P000000','look_refs':[gown['asset_id']],'note':'原稿明确穿病号服'},
                 {'scene_ref':'EP002:P000000','look_refs':[],'note':'手持礼服'}]
        reply={'assignments':[],'new_assets':encoded,'event_scene_reviews':reviews}
        self.assertTrue(matches(reply,req['response_format']['json_schema']['schema']))
        actual=accept(req,frozen,reply)['frozen']
        self.assertEqual(actual['event_scene_reviews'],reviews)
        self.assertFalse(pending(actual,['EP001','EP002','EP003']))
        with self.assertRaisesRegex(ValueError,'所有候选场次'):
            accept(req,frozen,{**reply,'event_scene_reviews':reviews[:1]})
        wrong=[*reviews[:1],{**reviews[1],'look_refs':[gown['asset_id']]}]
        with self.assertRaisesRegex(ValueError,'本场适用'):
            accept(req,frozen,{**reply,'event_scene_reviews':wrong})

    def test_targeted_daily_repair_reserves_number_without_touching_existing_look(self):
        occupied=attire('LOOK_CHR_001_BASE','DAILY_LOCAL',parent='CHR_002')
        other=toon('CHR_002','Mara Diaz',False)
        assets=[self.person,other,occupied]
        self.person['definition']['lead_role']='male_lead'
        initial=catalog_request(self.sources[:1],[])
        issue={'code':'MISSING_LOOK','asset_id':'CHR_001','episode_ids':['EP001'],
               'source_evidence_ids':['EP001:P000001'],'message':'缺少可用的日常装'}
        patched=repair_request(initial,{'new_assets':assets,'existing_updates':[]},issue['message'],
            candidate_is_decoded=True,validation={'category':'coverage_gap','issues':[issue]})
        reserved=patched['payload']['new_look_ids']['CHR_001']
        self.assertNotEqual(reserved,occupied['asset_id'])
        bad={'asset_changes':[attire(occupied['asset_id'],'DAILY_LOCAL')],
             'location_scope_updates':[],'look_scope_updates':[]}
        legacy=copy.deepcopy(patched)
        legacy['catalog_coverage_repair'].pop('new_look_ids')
        self.assertTrue(missing_look_number_collision({'request':legacy,'raw':json.dumps(bad)}))
        valid={**bad,'asset_changes':[attire(reserved,'DAILY_LOCAL')]}
        merged=merge_result(patched,valid,look_scope_repairs=[])
        self.assertEqual(merged['new_assets'][:3],assets)
        self.assertEqual(merged['new_assets'][3]['asset_id'],reserved)
        with self.assertRaisesRegex(ValueError,'预留'):
            merge_result(patched,{**valid,'asset_changes':[attire('LOOK_999','DAILY_LOCAL')]},look_scope_repairs=[])

    def test_review_finds_special_clothing_without_editing_assets_or_daily_outfits(self):
        sources=[source(1),source(2)]
        for document,action in zip(sources,('Erik wears a hospital gown.','Erik carries a graduation robe.')):
            document['draft']['blocks'][:0]=[
                {'id':'P000000','kind':'scene','text':'Interior'},
                {'id':'P000003','kind':'action','text':action}]
        project={'assets':self.catalog}
        original=copy.deepcopy(project)
        req=review_request(project,sources)
        self.assertNotIn('assignments',req['response_format']['json_schema']['schema']['properties'])
        findings=[{'person_ref':'CHR_001','category':'SPECIAL_HOSPITAL','garment':'hospital gown',
                   'scenes':[{'scene_ref':'EP001:P000000','evidence':['EP001:P000003']}]}]
        response={'checked_scenes':['EP001:P000000','EP002:P000000'],'findings':findings,
                  'candidate_notes':[{'scene_ref':'EP001:P000000','note':'Worn in the scene'},
                                     {'scene_ref':'EP002:P000000','note':'Only carried'}]}
        self.assertTrue(matches(response,req['response_format']['json_schema']['schema']))
        result=accept_review(req,response)
        Engine.__new__(Engine)._publish(project,{'kind':'wardrobe_review'},result)
        self.assertEqual(project,original)
        self.assertEqual(result['entries'][0]['label'],'病号服')
        with self.assertRaisesRegex(ValueError,'所有场次'):
            accept_review(req,{**response,'checked_scenes':['EP001:P000000']})
        wrong=copy.deepcopy(response)
        wrong['findings'][0]['scenes'][0]['evidence']=['EP002:P000003']
        with self.assertRaisesRegex(ValueError,'对应场次'):
            accept_review(req,wrong)
        patch=review_evidence_request(req,wrong)
        self.assertEqual(set(patch['payload']['review_targets']),{'0'})
        self.assertEqual(accept_review_repair(patch,{'0':{'garment':'hospital gown','scenes':findings[0]['scenes']}}),
                         result)
        with self.assertRaisesRegex(ValueError,'缺少指定项'):
            accept_review_repair(patch,{})

    def test_wardrobe_patch_can_remove_only_the_unpublished_wrong_look(self):
        wrong=attire('LOOK_WRONG','SPECIAL_WEDDING')
        candidate={'new_assets':[self.person,self.early,wrong],'existing_updates':[]}
        repair=repair_request(catalog_request(self.sources[:1],[]),candidate,'错误阶段',
            candidate_is_decoded=True,validation={'category':'wardrobe_quota','issues':[
                {'code':'WARDROBE_QUOTA','asset_id':wrong['asset_id'],'message':'特殊装待全剧阶段'}]})
        reply={'new_asset_operations':[{'start_index':2,'delete_count':1,'replacement':[]}],
               'existing_update_operations':[]}
        self.assertEqual(merge_result(repair,reply)['new_assets'],[self.person,self.early])
        reply['new_asset_operations'][0]['start_index']=1
        with self.assertRaisesRegex(ValueError,'无关资产'):
            merge_result(repair,reply)

    def test_duplicate_repair_can_only_touch_the_unpublished_duplicate(self):
        extra=attire('LOOK_REPEAT','SOURCE_SCENE',design=self.early['definition']['wardrobe_base'])
        candidate=dict(new_assets=[self.person,self.early,extra],existing_updates=[])
        req=repair_request(catalog_request(self.sources[:1],[]),candidate,'同款复用',
            candidate_is_decoded=True,validation={'category':'wardrobe_quota','issues':[
                {'code':'WARDROBE_REUSE','asset_id':extra['asset_id'],'message':'沿用 LOOK_001'}]})
        self.assertEqual(req['catalog_target_ids'],['LOOK_REPEAT'])
        self.assertEqual(req['catalog_remove_wrong_look_ids'],['LOOK_REPEAT'])
        patch=dict(new_asset_operations=[dict(start_index=2,delete_count=1,replacement=[])],
                   existing_update_operations=[])
        self.assertEqual(merge_result(req,patch)['new_assets'],[self.person,self.early])
        patch['new_asset_operations'][0]['start_index']=1
        with self.assertRaisesRegex(ValueError,'无关资产'):merge_result(req,patch)

    def test_support_limits_count_all_daily_and_special_outfits_together(self):
        self.person['definition'].pop('lead_role')
        self.person['definition'].update(role_tier='IMPORTANT', aliases=['Erik'])
        sources=[source(1),source(2)]
        sources[0]['draft']['blocks'].insert(0,{'id':'P000000','kind':'scene','text':'婚礼大厅'})
        sources[1]['draft']['blocks'].insert(0,{'id':'P000000','kind':'scene','text':'晚宴大厅'})
        second_event=attire('LOOK_BANQUET','SPECIAL_BANQUET',2)
        locked=[self.person,self.early]
        check_wardrobe(locked,[*locked,self.wedding],sources)
        full=[*locked,self.wedding,second_event]
        check_wardrobe(locked,full,sources)
        extra=attire('LOOK_DAILY_2','DAILY_LOCAL')
        check_wardrobe(locked,[*locked,extra],sources)
        with self.assertRaisesRegex(CatalogValidationError,'合计最多 3 套'):
            check_wardrobe(full,[extra,*full],sources)
        ordinary=copy.deepcopy(self.person)
        ordinary['definition']['role_tier']='ORDINARY'
        check_wardrobe([ordinary,self.early],[ordinary,self.early,self.wedding],sources)
        with self.assertRaisesRegex(CatalogValidationError,'合计最多 2 套'):
            check_wardrobe([ordinary,self.early],[ordinary,*full[1:]],sources)
        _,_,gaps=wardrobe_candidates([self.person,self.wedding],set(),sources[:1],
                                     finalize_daily=False)
        self.assertIn('需要 1 套日常装',gaps[0]['message'])


class BaseWardrobeContractTests(unittest.TestCase):
    def setUp(self):
        self.sources=[source(i) for i in (1,2)]
        self.person=toon('CHR_001','Erik')
        self.person['definition'].update(lead_role='male_lead',wardrobe_look_count=2)
        self.base=attire('LOOK_A1','LOOK_A',1,design='单色西装')
        self.extra=attire('LOOK_A2','LOOK_B',2,design='风衣')

    def test_staged_guide_scope_and_wire_are_consistent(self):
        from backend.catalog_contract import COMPACT_SCHEMA
        from backend.catalog_task_contract import _asset_variant
        before=copy.deepcopy(COMPACT_SCHEMA)
        r=catalog_request(self.sources,[],'')
        g=r['payload']['field_guide']
        examples={v['asset_type']:v['definition'] for v in g['definition_examples_are_shapes_only']}
        self.assertEqual(examples['CHARACTER']['wardrobe_look_count'],1)
        self.assertEqual(examples['LOOK']['phase_usage'],['base'])
        self.assertNotIn('必要时仅补LOOK',str(r['payload']['zz_catalog_contract']))
        self.assertNotIn('Spare planned LOOK slots',str(g))
        self.assertNotIn('按真实剧情阶段划分',r['system'])
        variants=r['response_format']['json_schema']['schema']['properties']['new_assets']['items']['anyOf']
        look=next(a for a in variants if _asset_variant(a,'LOOK'))
        self.assertEqual(look['properties']['definition']['anyOf'][0]['properties']['look_slot']['enum'],['LOOK_A'])
        self.assertEqual(before,COMPACT_SCHEMA)
        updated=catalog_request(self.sources,[self.person,self.base],'')
        self.assertNotIn('按真实剧情阶段划分',updated['system'])
        self.assertEqual(updated['catalog_wardrobe_stages'],STAGED_WARDROBE)
        self.assertEqual(updated['payload']['field_guide'],g)

    def test_explicit_base_beats_inferred_variant_and_keeps_owner_ids(self):
        from backend.catalog_wardrobe import staged_bases
        self.extra['definition']['description_origin']='source_fact'
        self.base['definition']['description_origin']='design_suggestion'
        other=toon('CHR_002','Beth')
        own=attire('LOOK_A3','LOOK_A',1,parent='CHR_002',design='风衣')
        rows,audit=staged_bases([self.person,self.base,self.extra,other,own],set(),self.sources)
        self.assertEqual([a['asset_id'] for a in rows],['CHR_001','LOOK_A2','CHR_002','LOOK_A3'])
        self.assertEqual(rows[1]['definition']['look_slot'],'LOOK_A')
        self.assertEqual(audit[0]['source_refs'],['EP001:P000001'])
        self.assertEqual(rows[0]['definition']['wardrobe_look_count'],1)

    def test_ambiguous_bases_remain_a_specific_retry_not_an_arbitrary_choice(self):
        from backend.catalog_wardrobe import staged_bases
        rows,audit=staged_bases([self.person,self.base,self.extra],set(),self.sources)
        self.assertFalse(audit)
        with self.assertRaises(CatalogValidationError) as err:
            check_wardrobe([],rows,self.sources,base_only=True)
        self.assertEqual(err.exception.issues[0]['person_ref'],'CHR_001')
        self.assertEqual(err.exception.issues[0]['code'],'WARDROBE_QUOTA')

    def test_new_candidate_does_not_replace_frozen_base(self):
        from backend.catalog_wardrobe import staged_bases
        before=copy.deepcopy([self.person,self.base])
        rows,audit=staged_bases([self.person,self.base,self.extra],{'CHR_001','LOOK_A1'},self.sources)
        self.assertEqual(rows,before)
        self.assertEqual(audit[0]['asset_id'],'LOOK_A2')

    def test_later_episode_change_separated_with_original_source_refs(self):
        from backend.catalog_wardrobe import staged_bases
        for i,s in enumerate(self.sources):
            s['draft']['blocks'][0].update(kind='action',speaker='',text=['Erik穿着单色西装。','Erik换上风衣。'][i])
        self.base['definition'].update(wardrobe_base='单色西装；EP002场景换穿风衣。',source_name='单色西装')
        self.base['evidence']+=self.extra['evidence']
        self.base['definition']['usage_rules']['episode_ids'].append('EP002')
        rows,audit=staged_bases([self.person,self.base],set(),self.sources)
        self.assertNotIn('风衣',str(rows[-1]))
        self.assertEqual(rows[-1]['evidence'],['EP001:P000001'])
        self.assertEqual(audit[0]['source_refs'],['EP002:P000001'])

    def test_child_only_suggested_sleepwear_remains_one_base(self):
        from backend.catalog_wardrobe import staged_bases
        self.base['name']='棉质睡衣'
        self.base['definition'].update(visual_age='五岁',description_origin='design_suggestion',wardrobe_base='浅色棉质睡衣')
        rows,audit=staged_bases([self.person,self.base],set(),self.sources)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[-1]['definition']['wardrobe_base'],'浅色棉质睡衣')
        self.assertEqual(audit[0]['code'],'wardrobe_single_form_base')
        check_wardrobe([],rows,self.sources,base_only=True)

    def test_feedback_does_not_cross_batches(self):
        from backend.catalog_task_contract import rerun_feedback
        old=dict(project_id='A',kind='plan_catalog',batch_episode_ids=['EP001'],
                 catalog_validation={'issues':[dict(code='WARDROBE_QUOTA',person_ref='CHR_001')]})
        self.assertIn('CHR_001',rerun_feedback(old,'A',['EP001']))
        self.assertFalse(rerun_feedback(old,'B',['EP001']))
        self.assertFalse(rerun_feedback(old,'A',['EP002']))

    def test_pre_dawn_and_flashback_preserve_location_and_scope(self):
        from backend.catalog_scope_evidence import _heading_places
        self.assertEqual(_heading_places({'text':'12-1 HALLWAY 黎明前 内'}),['HALLWAY（内）'])
        self.assertEqual(_heading_places({'text':'2-2 别墅书房（回忆） 内'}),['别墅书房（内）'])
        self.assertFalse(_heading_places({'text':'2-2 演员：昨晚 黎明前 内'}))
        self.assertFalse(_heading_places({'text':'人物：海伦、迈克'}))
