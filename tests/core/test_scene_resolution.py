"""End-to-end scene contract cases. No model, credentials or real drama data."""
import json
import unittest
from copy import deepcopy
from unittest.mock import Mock

from backend import continuous_text,scene_resolution,verified_looks
from backend.catalog_contract import matches
from backend.catalog_task_contract import CatalogValidationError
from backend.engine import Engine
from backend.planning import normalize_relationship_entries
from backend.planning_batches import accept_relationship_batch
from backend.planning_followup import (catalog_followups,followup_context,limit_patch_fields,
                                       scene_patch_request,merge_scene_patch)
from backend.worker import Worker
from test_catalog_gap_recovery_consistency import prepare,scene,hint,block,parse,wire

def prepared(action='▲Evan乔装为守卫，侧身让开。',*,layer='FLASHBACK',location=True,look=True,lead='Evan',
             header=None,extra=(),kind='action'):
    person=dict(asset_id='CHR_X',asset_type='CHARACTER',name=lead,
                definition=dict(source_name=lead,visual_reference_required=True,role_tier='IMPORTANT'))
    base=dict(asset_id='LOOK_001',asset_type='LOOK',parent_asset_id='CHR_X',name='短夹克',
              evidence=['EP001:P1'],definition=dict(look_slot='LOOK_A',wardrobe_base='黑色短夹克'))
    loc=dict(asset_id='LOC_001',asset_type='LOCATION',name='工作室',evidence=['EP001:P1'])
    marker=header or ('闪回开始' if layer=='FLASHBACK' else '梦境' if layer=='DREAM' else '稍后')
    blocks=[dict(id='P1',kind='scene',text='1-1 工作室 日 内'),block('P2',marker),
            dict(id='P3',kind=kind,text=action),block('P4','回到现实。')]
    rows=[]
    for sid,ids in [('S1',['P1']),('S2',['P2','P3']),('S3',['P4'])]:
        s=scene(sid,ids,'CHR_X' if sid=='S2' else None)
        s.update(time_layer=layer if sid=='S2' else 'PRESENT',source_evidence_ids=ids,
                 location_refs=['LOC_001'],location_evidence=[],prop_refs=[],place='工作室',
                 return_to='S1' if sid=='S3' else None)
        for row in s['people']:
            row.update(location_refs=['LOC_001'],presence_rule='本人出镜。')
            if not look:row['look_refs']=['LOOK_001']
        rows.append(s)
    hints=[]
    if look:hints.append(hint('MISSING_LOOK','CHR_X','P3'))
    if location:hints.append(hint('MISSING_LOCATION',action[:5],'P3'))
    p,src,entry=prepare([person,base,loc,*extra],blocks,rows,hints)
    p.update(text_run_policy=continuous_text.POLICY,id='PRJ_SYNTH',version=2)
    p['planning_staging']['frozen']['source_content_contract']=1
    from backend.planning_batches import catalog_request
    from backend.catalog_gap_closure import attach
    req=catalog_request([src],p['assets'])
    attach(req,p['planning_staging'],['EP001'])
    j=dict(kind='plan_catalog',catalog_reconcile=True,batch_episode_ids=['EP001'],request=req,input_snapshot=p)
    j.update(id='unit',project_id=p['id'],request_id='auto:synthetic:repair',run_policy=continuous_text.POLICY)
    return j,src,entry

def follow(j,src,result):
    project=deepcopy(j['input_snapshot'])
    st=project['planning_staging']
    proof=result['catalog_gap_resolution']
    frozen=result['frozen']
    links=catalog_followups(st,frozen,['EP001'],ready_scenes=proof['ready_scenes'],scene_decisions=proof['scene_decisions'])
    st.update(frozen=frozen,catalog_gap_decisions=proof['decisions'],relationship_followups=links,batches=[])
    sources,scope=scene_patch_request([src],links)
    context=followup_context(frozen,[src],links)
    req=dict(relationship_scene_patch=scope,payload=dict(confirmed_sources=sources,catalog_reconciliation_context=context))
    job2=dict(kind='plan_rel_batch',request_id='auto:synthetic:follow',request=req,batch_episode_ids=['EP001'],
              input_snapshot=project,run_policy=continuous_text.POLICY)
    return json.loads(json.dumps(job2))

class ResolutionTests(unittest.TestCase):
    def setUp(self):
        self.engine=Engine.__new__(Engine)

    def test_local_pair_decoded_reopened_and_projected(self):
        for layer in ('FLASHBACK','DREAM'):
            with self.subTest(layer=layer):
                j,src,entry=prepared(layer=layer)
                old=deepcopy(j)
                candidate=scene_resolution.derive(j)
                self.assertIsNotNone(candidate)
                self.assertTrue(matches(candidate,j['request']['response_format']['json_schema']['schema']))
                result=parse(j,candidate)
                local=scene_resolution.validated(self.engine,j)
                self.assertEqual(json.loads(local['raw']),candidate)
                self.assertEqual(local['usage'],{})
                self.assertEqual(old,j)
                accepted=result['catalog_gap_resolution']['decisions']
                self.assertEqual(len(accepted),2)
                self.assertTrue(all(d['outcome']=='added' for d in accepted.values()))
                next_job=follow(j,src,result)
                data=verified_looks.derive(next_job)
                self.assertIsNotNone(data)
                req=next_job['request']
                context=req['payload']['catalog_reconciliation_context']
                patch=limit_patch_fields(req['relationship_scene_patch'],context)
                assembled=merge_scene_patch(json.loads(data['raw']),patch)
                rel=accept_relationship_batch(result['frozen'],[src],assembled,scene_patch=patch,
                    verified_context=context,strict_gap_objects=True,bind_proven_looks=True)
                episode=rel['relationships']['episodes']['EP001']
                self.assertFalse(episode.get('unresolved'))
                a,b,c=episode['scenes']
                self.assertEqual((a['location_refs'],b['location_refs'],c['location_refs']),
                                 (['LOC_001'],['LOC_002'],['LOC_001']))
                self.assertEqual(b['people'][0]['location_refs'],['LOC_002'])
                self.assertEqual(b['people'][0]['look_refs'],['LOOK_002'])
                self.assertIn('背景',b['place'])
                self.assertEqual(c['return_to'],'S1')
                self.assertEqual(entry['scenes'][1]['location_refs'],['LOC_001'])

    def test_gap_does_not_advertise_initial_look_only_policy(self):
        from backend.planning_batches import catalog_request
        j,src,_=prepared()
        base=catalog_request([src],j['input_snapshot']['assets'])
        self.assertEqual(base['system'].count('仅交一套可复用的基础日常装'),1)
        self.assertNotIn('一套基础装',base['payload']['zz_catalog_contract']['instruction'])
        self.assertNotIn('One base LOOK_A per visual owner',str(base['payload']['field_guide']))
        req=j['request']
        for section in ('system','payload','response_format','catalog_business_system'):
            for stale in ('One base LOOK_A per visual owner','本批每人最多一套基础装','本批需新人物','将source_asset_targets分为'):
                self.assertNotIn(stale,str(req[section]))
        self.assertIn('SOURCE_SCENE',req['system'])
        self.assertIn('本人乔装',req['system'])

    def test_worker_uses_decoder_without_dispatch(self):
        j,src,_=prepared()
        worker=Worker.__new__(Worker)
        worker.engine=self.engine
        worker.provider=Mock()
        worker._apply_terminal=Mock()
        worker._execute_job(j)
        worker.provider.dispatch.assert_not_called()
        worker._apply_terminal.assert_called_once()
        self.assertEqual(worker._apply_terminal.call_args.args[1]['artifacts']['provider'],'local_verified_gaps')

    def test_memory_cannot_be_skipped_or_inherit_present(self):
        j,src,_=prepared('小林练习弓步。',look=False)
        gid=j['request']['payload']['gap_targets'][0]['gap_id']
        for choice in [('not_required',[]),('reuse',['LOC_001']),('unresolved',[])]:
            with self.subTest(choice=choice):
                data=wire(j,{gid:choice})
                self.assertFalse(matches(data,j['request']['response_format']['json_schema']['schema']))
                with self.assertRaises(CatalogValidationError):parse(j,data)
        self.assertIsNotNone(scene_resolution.validated(self.engine,j))

    def test_physical_location_or_screen_requires_original_evidence(self):
        for args in [dict(layer='PRESENT'),dict(action='▲她在庭院里转身。'),dict(action='▲电视画面里她回头。'),
                dict(kind='dialogue'),dict(header='之后'),dict(action='He enters the hall.'),
                dict(action='▲他离开工作室。')]:
            with self.subTest(args=args):
                j,_,_=prepared(look=False,**args)
                self.assertNotIn('background',j['request']['payload']['gap_targets'][0])
                self.assertIsNone(scene_resolution.derive(j))

    def test_actor_not_observer_english_and_chinese(self):
        for actor,action in [('Evan','▲Evan impersonates Mira.'),('Mira','Mira poses as a guard.'),
                            ('Evan','Evan disguises himself as a doctor.'),('叶蓝','易容为掌柜的叶蓝抬头。'),
                            ('叶蓝','叶蓝扮做医师，缓缓起身。'),('Evan','▲Evan乔装为医生。')]:
            with self.subTest(action=action):
                j,_,_=prepared(action,lead=actor,layer='PRESENT',location=False)
                result=parse(j,scene_resolution.derive(j))
                design=result['frozen']['catalog'][-1]
                self.assertEqual(design['definition']['look_slot'],'SOURCE_SCENE')
                self.assertEqual(design['parent_asset_id'],'CHR_X')
                self.assertEqual(design['evidence'],['EP001:P3'])
        for action in ('▲Evan假扮Mira？','▲Evan假扮Mira的计划被发现。','▲Mira假扮Evan。','▲Evans假扮Mira。',
                       'Evan might impersonate Mira.','“Evan poses as a doctor.”','▲Evan换了个姿势。','Evan transforms into a wolf.'):
            j,_,_=prepared(action,layer='PRESENT',location=False)
            self.assertIsNone(scene_resolution.derive(j),action)

    def test_legacy_stale_or_full_wardrobe_never_creates_another(self):
        masks=[dict(asset_type='LOOK',asset_id='LOOK_'+str(i),name='礼服',parent_asset_id='CHR_X',
                    definition=dict(look_slot='SPECIAL_BANQUET')) for i in (2,3)]
        self.assertIsNone(scene_resolution.derive(prepared(location=False,extra=masks)[0]))
        j,_,_=prepared()
        j['input_snapshot']['planning_staging']['frozen']['source_versions']['EP001']='v2'
        self.assertIsNone(scene_resolution.derive(j))
        j,_,_=prepared()
        j['request'].pop('scene_resolution_policy')
        self.assertIsNone(scene_resolution.derive(j))

    def test_optional_returns_are_episode_local_and_backwards(self):
        rows=[dict(scene_id='S'+str(i),time_layer=t,return_to=link) for i,(t,link) in
            enumerate([('PRESENT','EP003_S1'),('FLASHBACK',None),('PRESENT','S0'),
                       ('PRESENT','S3'),('PRESENT','S6'),('PRESENT','S1'),('PRESENT',None)])]
        original={'episodes':{'EP004':dict(scenes=rows)}}
        rel,audit=normalize_relationship_entries(original)
        self.assertEqual([x.get('return_to') for x in rel['episodes']['EP004']['scenes']],
                         [None,None,'S0',None,None,None,None])
        self.assertEqual(len(audit),4)
        self.assertEqual(rows[0]['return_to'],'EP003_S1')
