from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock

from backend.auto_workflow import AutoWorkflow
from backend.engine import Engine
from backend.planning_batches import accept_relationship_batch, freeze_catalog
from backend.relationship_references import SceneReferences
from backend.store import FlowError
from test_catalog_gap_recovery_consistency import block, hint, job, parse, prepare, scene, wire


def runner():
    workflow=AutoWorkflow.__new__(AutoWorkflow)
    workflow.engine=Mock(langgraph_automatic=True)
    workflow._start_job=Mock(return_value={'job':{'id':'isolated'},'project':{'version':1}})
    return workflow


def dispatch(workflow,flow,project):
    project.update(id='local',version=1)
    workflow._submit_catalog_reconcile(flow,project,project['planning_staging']['batches'])
    return set(workflow._start_job.call_args.args[1]['catalog_gap_target_ids'])


def asset(kind,ref,owner=None,episodes=None,**fields):
    if episodes is not None:
        fields['usage_rules']={'episode_ids':episodes}
    return dict(asset_type=kind,asset_id=ref,parent_asset_id=owner,definition=fields)


class SceneGapDispatchTests(TestCase):
    def test_three_pages_of_twelve_distinct_objects_on_one_source_paragraph(self):
        labels=['小组'+str(i) for i in range(36)]
        claims=[hint('MISSING_GROUP',label,'P1') for label in labels]
        catalog=[asset('LOCATION','LOC_001')]
        project,source,_=prepare(catalog,[block('P1','、'.join(labels)+'依次经过。')],[scene('S1',['P1'])],claims)
        workflow=runner()
        flow={'id':'paging','langgraph_enabled':True}
        sent=set()
        for number in (1,2,3):
            issued=dispatch(workflow,flow,project)
            current=job(project,source)
            self.assertEqual({t['gap_id'] for t in current['request']['payload']['gap_targets']},issued)
            self.assertEqual(len(issued),12)
            self.assertFalse(issued & sent)
            sent.update(issued)
            result=parse(current,wire(current,{}))
            if number<3:
                self.assertEqual(result['catalog_coverage']['staged_count'],12*number)
                self.assertNotIn('catalog_gap_resolution',result)
                Engine.__new__(Engine)._publish(project,current,result)
                self.assertNotIn('relationship_followups',project['planning_staging'])
            else:
                proof=result['catalog_gap_resolution']
                self.assertEqual(proof['ready_scenes'],{'EP001':['S1']})
                self.assertEqual(set(proof['decisions']),sent)
                Engine.__new__(Engine)._publish(project,current,result)
                staging=project['planning_staging']
                self.assertNotIn('catalog_gap_page',staging)
                reopened=staging['relationship_followups']['episodes']['EP001']
                self.assertEqual(reopened['target_scene_ids'],['S1'])
                self.assertEqual({t['gap_id'] for t in reopened['verified_gap_results']},sent)
        self.assertEqual(len(sent),36)
        self.assertEqual(workflow._start_job.call_count,3)

    def test_unchanged_object_stops_after_two_sends_despite_rewording(self):
        project,_,entry=prepare([], [block('P1','行人经过。')],[scene('S1',['P1'])],
                                [hint('MISSING_GROUP','行人','P1')])
        workflow=runner()
        flow={'id':'unchanged','langgraph_enabled':True}
        original=dispatch(workflow,flow,project)
        entry['unresolved'][0]['description']='有几名路过的人'
        self.assertEqual(original,dispatch(workflow,flow,project))
        with self.assertRaises(FlowError) as blocked:
            dispatch(workflow,flow,project)
        self.assertEqual(blocked.exception.code,'CATALOG_RECONCILE_UNRESOLVED')
        self.assertEqual(workflow._start_job.call_count,2)

    def test_newly_confirmed_identity_unlocks_only_affected_staged_item(self):
        catalog=[asset('CHARACTER',who) for who in ('CHR_A','CHR_B')]
        labels=['乘客'+str(i) for i in range(19)]
        claims=[hint('MISSING_CHARACTER',label,'P1') for label in labels]
        project,source,entry=prepare(catalog,[block('P1','、'.join(labels)+'走进大厅。')],
                                     [scene('S1',['P1'])],claims)
        workflow=runner()
        flow={'id':'binding-correction','langgraph_enabled':True}
        first=dispatch(workflow,flow,project)
        self.assertEqual(first,dispatch(workflow,flow,project))
        previous=job(project,source)
        target=previous['request']['payload']['gap_targets'][0]
        gid=target['gap_id']
        original=parse(previous,wire(previous,{gid:('reuse',['CHR_A'])}))
        Engine.__new__(Engine)._publish(project,previous,original)
        entry['scenes'][0]['catalog_review_bindings']=[dict(
            source_name=target['target_ref'],source_paragraph_ids=['P1'],resolution='visual_person',asset_ids=['CHR_B'])]
        reopened=dispatch(workflow,flow,project)
        self.assertEqual(first & reopened,{gid})
        self.assertEqual(len(reopened),8)
        current=job(project,source)
        with self.assertRaisesRegex(ValueError,'归属'):parse(current,wire(current,{gid:('reuse',['CHR_A'])}))
        proof=parse(current,wire(current,{gid:('reuse',['CHR_B'])}))['catalog_gap_resolution']
        self.assertEqual(proof['ready_scenes'],{'EP001':['S1']})
        self.assertEqual(len(proof['decisions']),19)


class SceneReferenceSpellingTests(TestCase):
    def setUp(self):
        self.owner='CHR_001'
        self.other='CHR_002'
        self.look='LOOK_CHR_001_DAILY_02'
        self.catalog=[asset('CHARACTER',self.owner),asset('CHARACTER',self.other),
            asset('LOOK',self.look,self.owner,['EP001']),asset('LOOK','LOOK_CHR_002_DAILY_02',self.other,['EP002']),
            asset('LOCATION','LOC_004'),asset('PROP','PROP_009')]
        self.refs=SceneReferences(self.catalog,['EP001','EP002'])

    def test_one_consistent_mapping_for_scene_person_look_place_prop_and_gap(self):
        s=scene('S1',['P1'],'CHR1')
        s.update(location_refs=['LOC4'],prop_refs=['PROP9'],location_evidence=[dict(location_ref='LOC004')])
        s['people'][0].update(look_refs=['LOOK_CHR1_DAILY_02'],location_refs=['LOC04'])
        claim=hint('MISSING_LOOK','CHR1','P1')
        claim['target_person_ref']='CHR1'
        entry={'scenes':[s],'unresolved':[claim]}
        proof=self.refs.normalize_scene('EP001',s)
        self.assertEqual(s['location_refs'],['LOC_004'])
        self.assertEqual(s['prop_refs'],['PROP_009'])
        self.assertEqual(s['location_evidence'][0]['location_ref'],'LOC_004')
        person=s['people'][0]
        self.assertEqual((person['person_ref'],person['look_refs'],person['location_refs']),
                         (self.owner,[self.look],['LOC_004']))
        self.assertEqual(len(proof),6)
        self.assertEqual(len(self.refs.normalize_look_targets('EP001',entry,{'S1'})),1)
        self.assertEqual((claim['target_ref'],claim['target_person_ref']),(self.owner,self.owner))
        self.assertEqual(self.refs.normalize_scene('EP001',s),[])
        self.assertEqual(self.refs.normalize_look_targets('EP001',entry,{'S1'}),[])

    def test_no_owner_episode_stage_suffix_or_kind_guess(self):
        for original,kind,eid,owner in (
                ('LOOK_CHR1_DAILY_02','LOOK','EP001',self.other),
                ('LOOK_CHR2_DAILY_02','LOOK','EP001',self.other),
                ('LOOK_CHR1_DAILY_2','LOOK','EP001',self.owner),
                ('LOC4','PROP','EP001',None),('chr1','CHARACTER','EP001',None)):
            with self.subTest(original=original,kind=kind,owner=owner):
                self.assertEqual(self.refs.resolve(original,kind,eid,owner),original)
        stages=[asset('LOOK','LOOK_CHR_001_'+phase,self.owner,daily_story_stage=phase,
                      daily_phase_start_episode=eid) for phase,eid in [('EARLY','EP001'),('LATE','EP003')]]
        refs=SceneReferences(self.catalog+stages,['EP001','EP003'])
        self.assertEqual(refs.resolve('LOOK_CHR1_LATE','LOOK','EP001',self.owner),'LOOK_CHR1_LATE')
        self.assertEqual(refs.resolve('LOOK_CHR1_LATE','LOOK','EP003',self.owner),'LOOK_CHR_001_LATE')

    def test_first_known_daily_phase_cannot_be_spelled_into_an_earlier_episode(self):
        late=asset('LOOK','LOOK_CHR_001_LATE',self.owner,daily_story_stage='LATE',
                   daily_phase_start_episode='EP003')
        catalog=[asset('CHARACTER',self.owner),asset('LOCATION','LOC_001'),late]
        sources=[dict(episode_id=eid,locked_version='v1',draft={'blocks':[block('P1','甲在房间内行走。')]})
                 for eid in ('EP001','EP003')]
        refs=SceneReferences(catalog,['EP001','EP003'])
        self.assertEqual(refs.resolve('LOOK_CHR1_LATE','LOOK','EP003',self.owner),late['asset_id'])
        self.assertEqual(refs.resolve('LOOK_CHR1_LATE','LOOK','EP001',self.owner),'LOOK_CHR1_LATE')
        row=scene('S1',['P1'],self.owner)
        row['location_refs']=['LOC_001']
        row['people'][0]['look_refs']=['LOOK_CHR1_LATE']
        response={'relationships':{'episodes':{'EP001':{'scenes':[row],'unresolved':[]}}}}
        frozen=freeze_catalog(catalog,sources)
        frozen['source_content_contract']=1
        with self.assertRaises(ValueError):accept_relationship_batch(frozen,sources[:1],response,strict_gap_objects=True)

    def test_two_issued_same_shape_candidates_never_choose_by_order(self):
        for catalog in (self.catalog+[asset('CHARACTER','CHR01')], [asset('CHARACTER','CHR01')]+self.catalog):
            refs=SceneReferences(catalog,['EP001'])
            self.assertEqual(refs.resolve('CHR0001','CHARACTER','EP001'),'CHR0001')
            self.assertEqual(refs.resolve('CHR01','CHARACTER','EP001'),'CHR01')
            data=scene('S1',['P1'],'CHR0001')
            before=deepcopy(data)
            self.assertEqual(refs.normalize_scene('EP001',data),[])
            self.assertEqual(data,before)

    def test_conflicting_explicit_gap_owner_is_preserved_for_validation(self):
        s=scene('S1',['P1'],self.owner)
        claim=hint('MISSING_LOOK','CHR1','P1')
        claim['target_person_ref']=self.other
        entry=dict(scenes=[s],unresolved=[claim])
        before=deepcopy(claim)
        self.assertEqual(self.refs.normalize_look_targets('EP001',entry,{'S1'}),[])
        self.assertEqual(claim,before)

    def test_cross_scene_gap_requires_visible_owner_in_every_writable_scene(self):
        a,b=scene('S1',['P1'],self.owner),scene('S2',['P2'],self.owner)
        data=dict(scenes=[a,b],unresolved=[hint('MISSING_LOOK','CHR1','P1','P2')])
        self.assertFalse(self.refs.normalize_look_targets('EP001',data,{'S1'}))
        b['people'][0]['presence_type']='mentioned'
        self.assertFalse(self.refs.normalize_look_targets('EP001',data,None))
        self.assertEqual(data['unresolved'][0]['target_ref'],'CHR1')
        b['people'][0]['presence_type']='visible'
        self.assertTrue(self.refs.normalize_look_targets('EP001',data,{'S1','S2'}))
        self.assertEqual(data['unresolved'][0]['target_ref'],self.owner)

    def test_foreign_episode_assets_are_not_introduced_by_spelling_repair(self):
        catalog=[asset('CHARACTER','CHR_090',episodes=['EP002']), asset('LOCATION','LOC_090',episodes=['EP002']),
                 asset('PROP','PROP_090',episodes=['EP002'])]
        sources=[dict(episode_id=eid,locked_version='v1',draft={'blocks':[block('P1',line)]})
                 for eid,line in [('EP001','甲站在客厅。'),('EP002','摄影师在影棚操作机器。')]]
        frozen=freeze_catalog(catalog,sources)
        frozen['source_content_contract']=1
        refs=SceneReferences(catalog,['EP001','EP002'])
        for kind in ('CHARACTER','LOCATION','PROP'):
            issued={'CHARACTER':'CHR','LOCATION':'LOC','PROP':'PROP'}[kind]+'_090'
            raw=issued.replace('_0','')
            with self.subTest(kind=kind):
                self.assertEqual(refs.resolve(raw,kind,'EP001'),raw)
                self.assertEqual(refs.resolve(raw,kind,'EP002'),issued)
        row=scene('S1',['P1'],'CHR90')
        row['location_refs']=['LOC90']
        response={'relationships':{'episodes':{'EP001':{'scenes':[row],'unresolved':[]}}}}
        with self.assertRaises(ValueError):accept_relationship_batch(frozen,sources[:1],response,strict_gap_objects=True)


class ExactDailyPhaseTests(TestCase):
    owner='CHR_001'
    late='LOOK_CHR_001_LATE'
    early='LOOK_CHR_001_EARLY'

    def setUp(self):
        self.catalog=[dict(asset('CHARACTER',self.owner),name='林晓'),asset('LOCATION','LOC_001'),
                      asset('LOOK',self.late,self.owner,daily_story_stage='LATE',daily_phase_start_episode='EP003')]

    def episode(self,eid,action,ref=None):
        source=dict(episode_id=eid,locked_version='v1',draft={'blocks':[block('P000001',action)]})
        row=scene('S1',['P000001'],self.owner)
        row.update(place='客厅',time_layer='PRESENT',location_refs=['LOC_001'])
        row['people'][0]['look_refs']=[ref or self.late]
        return source,dict(scenes=[row],unresolved=[])

    def save(self,sources,entries,*,old=False,partial=False,frozen=None,context=None,previous=None):
        from backend.flow_planning import _relationships
        frozen=deepcopy(frozen or freeze_catalog(self.catalog,sources))
        if not old:
            frozen['source_content_contract']=1
        request={'relationship_gap_object_contract':1,'payload':{
            'confirmed_sources':sources,'catalog_reconciliation_context':context,'previous_continuous_scene':previous}}
        engine=Engine.__new__(Engine)
        project=dict(draft={'confirmed':True,'confirmed_version':'v1'},planning_staging={'frozen':frozen},
                     episodes=[dict(id=s['episode_id'],text='\n'.join(b['text'] for b in s['draft']['blocks']))
                               for s in sources])
        job={'request':request,'input_snapshot':project}
        return _relationships(engine,job,{'relationships':{'episodes':deepcopy(entries)}},{},partial)['relationships']['episodes']

    def test_ordinary_future_choice_uses_owner_phase_or_records_one_local_gap(self):
        src,data=self.episode('EP001','林晓走进客厅。')
        for partial in (True,False):
            out=self.save([src],{'EP001':data},partial=partial)['EP001']
            self.assertEqual(out['scenes'][0]['people'][0]['look_refs'],[])
            self.assertEqual([(h['kind'],h['target_ref'],h['source_evidence_ids']) for h in out['unresolved']],
                             [('MISSING_LOOK',self.owner,['P000001'])])
        self.catalog.append(asset('LOOK',self.early,self.owner,daily_story_stage='EARLY',daily_phase_start_episode='EP001'))
        out=self.save([src],{'EP001':data})['EP001']
        self.assertEqual(out['scenes'][0]['people'][0]['look_refs'],[self.early])
        self.assertFalse(out['unresolved'])
        self.assertEqual(data['scenes'][0]['people'][0]['look_refs'],[self.late])

    def test_existing_qualified_hint_is_retained_once_and_other_actor_is_unchanged(self):
        other='CHR_002'
        other_look='LOOK_CHR_002_COAT'
        self.catalog.extend([dict(asset('CHARACTER',other),name='姚宁'),asset('LOOK',other_look,other)])
        src,data=self.episode('EP001','姚宁穿上外套，林晓坐在沙发上。')
        row=data['scenes'][0]
        row['people'].append(dict(person_ref=other,presence_type='visible',look_refs=[other_look]))
        data['unresolved']=[hint('MISSING_LOOK',self.owner,'EP001:P000001')]
        out=self.save([src],{'EP001':data})['EP001']
        self.assertEqual([p['look_refs'] for p in out['scenes'][0]['people']],[[],[other_look]])
        self.assertEqual(len(out['unresolved']),1)
        self.assertEqual(out['unresolved'][0]['source_evidence_ids'],['EP001:P000001'])

    def test_explicit_wear_legacy_and_nonpresent_remain_valid(self):
        for line,layer,old in [('林晓提早穿上蓝色长外套。','PRESENT',False),('林晓穿上外套。','PRESENT',False),
                               ('林晓走进客厅。','FLASHBACK',False),('林晓走进客厅。','PRESENT',True)]:
            src,data=self.episode('EP001',line)
            data['scenes'][0]['time_layer']=layer
            with self.subTest(line=line,layer=layer,old=old):
                out=self.save([src],{'EP001':data},old=old)['EP001']
                self.assertEqual(out['scenes'][0]['people'][0]['look_refs'],[self.late])
                self.assertFalse(out['unresolved'])

    def test_verified_and_manual_choices_are_scoped_and_cannot_be_claimed_in_reply(self):
        from backend.catalog_review import review_items, _asset_binding
        src,data=self.episode('EP001','林晓站在客厅。')
        src['draft']['blocks'].append(dict(id='P000002',kind='dialogue',speaker='林晓',text='林晓：早。'))
        row=data['scenes'][0]
        row.update(source_paragraph_ids=['P000001','P000002'],source_end_id='P000002')
        row['catalog_review_bindings']=[dict(resolution='visual_person',asset_ids=[self.owner,self.late],
                                             source_paragraph_ids=['P000001','P000002'])]
        forged=self.save([src],{'EP001':data})['EP001']
        self.assertEqual(forged['scenes'][0]['people'][0]['look_refs'],[])
        ids=[self.owner,self.late]
        frozen=freeze_catalog(self.catalog,[src])
        review=next(r for r in review_items([src]) if r['source_name']=='林晓')
        decision=dict(review_id=review['review_id'],asset_ids=ids,resolution='visual_person',
                      asset_bindings={a['asset_id']:_asset_binding(a) for a in frozen['catalog'] if a['asset_id'] in ids})
        frozen['coverage_review']={'decisions':[decision]}
        verified=dict(episode_id='EP001',scene_id='S1',source_version='v1',target_ref=self.owner,kind='MISSING_LOOK',
                      outcome='reuse',asset_ids=[self.late],target_source_evidence_ids=['EP001:P000001'])
        def verified_context(decision):
            return dict(episodes=[dict(episode_id='EP001',verified_gap_results=[decision])])
        for partial in (False,True):
            for args in ({'frozen':frozen},{'context':verified_context(verified)}):
                out=self.save([src],{'EP001':data},partial=partial,**args)['EP001']
                self.assertEqual(out['scenes'][0]['people'][0]['look_refs'],[self.late])
                self.assertFalse(out['unresolved'])
        for overrides in ({'target_ref':'CHR_OTHER'},{'scene_id':'S2'},{'source_version':'v0'},
                          {'target_source_evidence_ids':['EP002:P000001']}):
            out=self.save([src],{'EP001':data},context=verified_context({**verified,**overrides}))['EP001']
            self.assertEqual(out['scenes'][0]['people'][0]['look_refs'],[])

    def test_source_names_the_actual_layer_over_a_continuous_earlier_base(self):
        self.catalog[2]['definition']['wardrobe_base']='蓝色外套'
        self.catalog.append(asset('LOOK',self.early,self.owner,daily_story_stage='EARLY',daily_phase_start_episode='EP001'))
        first,old=self.episode('EP001','林晓站在窗边。',self.early)
        second,new=self.episode('EP002','紧接上一场，林晓穿上蓝色外套。')
        for partial in (False,True):
            out=self.save([first,second],{'EP001':old,'EP002':new},partial=partial)['EP002']
            self.assertEqual(out['scenes'][0]['people'][0]['look_refs'],[self.late])
            self.assertFalse(out['unresolved'])

    def test_verified_continuity_works_in_complete_batch_recovery_and_external_predecessor(self):
        first,old=self.episode('EP001','林晓穿上蓝色长外套。')
        second,new=self.episode('EP002','紧接上一场，林晓继续走进客厅。')
        all_episodes={'EP001':old,'EP002':new}
        for partial in (False,True):
            joined=self.save([first,second],all_episodes,partial=partial)['EP002']
            external=self.save([second],{'EP002':new},partial=partial,
                               previous={'source':first,'scene':old['scenes'][0]})['EP002']
            for entry in (joined,external):
                self.assertEqual(entry['scenes'][0]['people'][0]['look_refs'],[self.late])
                self.assertFalse(entry['unresolved'])
        third,later=self.episode('EP003','紧接上一场，林晓继续走进客厅。')
        self.catalog[2]['definition']['daily_phase_start_episode']='EP004'
        broken=self.save([first,second,third],{'EP001':old,'EP003':later},partial=True)['EP003']
        self.assertEqual(broken['scenes'][0]['people'][0]['look_refs'],[])
        self.assertEqual(len(broken['unresolved']),1)
