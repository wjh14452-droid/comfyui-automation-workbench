"""Verify immutable IDs, contextual scope, and catalog-only prop cues."""
from unittest import TestCase
from backend.catalog_ownership import allocate, attach
from backend.catalog_prop_review import request, accept, focus
from backend.native import digest


def person(name):
    return {'asset_type':'CHARACTER','name':name,'asset_id':'CHR_009','definition':{'source_name':name}}


class OwnershipTests(TestCase):
    def test_owner_and_look_are_allocated_together(self):
        old=person('女佣乙')
        actor=person('现场保镖')
        look={'asset_type':'LOOK','asset_id':'LOOK_CHR009_A','parent_asset_id':'CHR_009',
              'definition':{'character_name':'现场保镖'}}
        obj={'new_assets':[actor,look],'existing_updates':[]}
        updated,notes=allocate([old],obj)
        self.assertEqual([a['asset_id'] for a in updated['new_assets']],['CHR_010','LOOK_CHR010_A'])
        self.assertEqual(updated['new_assets'][1]['parent_asset_id'],'CHR_010')
        self.assertEqual(len(notes),2)
        self.assertEqual((old['asset_id'],actor['asset_id'],look['parent_asset_id']),('CHR_009',)*3)
        req=attach({'payload':{},'system':''},[old])
        self.assertEqual(req['payload']['new_id_starts']['CHARACTER'],'CHR_010')

    def test_ambiguous_keys_are_not_reassigned(self):
        old=person('女佣')
        for assets,updates in (([person('女佣')],[]),([person('保安'),person('小陈')],[]),
                               ([person('保安')],[{'asset_id':'CHR_009'}]),
                               ([person('保安'),{'asset_id':'GRP_X','asset_type':'GROUP','definition':{'members':['CHR_009']}}],[])):
            obj={'new_assets':assets,'existing_updates':updates}
            result,notes=allocate([old],obj)
            self.assertEqual(notes,[])
            self.assertIs(result,obj)

    def test_speaker_targets_disambiguate_new_and_reused_names(self):
        from backend.catalog_ownership import speaker_deliveries
        old=person('助理')
        targets=[dict(code='UNLINKED_SOURCE_SPEAKER',speaker_scope='individual_on_camera',source_name=name,
                      source_evidence_ids=['EP003:P000005']) for name in ('助理','护士','记者')]
        payload=dict(writable_existing_asset_ids=['CHR_009','CHR_010','CHR_011'],source_asset_targets=targets)
        group={**person('记者'),'asset_id':'CHR_010','definition':{'crowd_reference':True}}
        speaker_deliveries(payload,[old,group,{**old,'asset_id':'CHR_011'}])
        self.assertEqual(targets[0]['candidate_person_ids'],['CHR_009','CHR_011'])
        self.assertEqual([x['identity_delivery'] for x in targets],['reuse_or_create','create_character','create_character'])

    def test_increment_does_not_offer_a_target_count_of_old_updates(self):
        from backend.planning_batches import catalog_request
        from backend.provider import _transport_response_format
        prior=[person('大卫'),{**person('李明'),'asset_id':'CHR_010'}]
        rows=[{'episode_id':'EP002','draft':{'blocks':[
               {'id':'P000001','kind':'scene','text':'2-1 病房 内 日'},
               {'id':'P000002','kind':'context','text':'人物：大卫、李明、护士'},
               {'id':'P000003','kind':'dialogue','text':'护士：请稍等。','speaker':'护士'}]}}]
        req=catalog_request(rows,prior)
        schema=_transport_response_format(req['response_format'])['json_schema']['schema']
        self.assertGreater(len(req['payload']['writable_existing_asset_ids']),1)
        self.assertNotIn('maxItems',schema['properties']['existing_updates'])
        self.assertEqual(schema['properties']['new_assets']['minItems'],1)
        self.assertIn('护士（EP002:P000003）新建CHARACTER',req['system'])

    def test_event_recipient_may_be_anchored_on_another_line_in_same_scene(self):
        from backend.catalog_wardrobe import _only_event_reference
        actor=person('主持人')
        actor.update(evidence=['EP001:P2','EP002:P3'])
        actor['definition']['role_tier']='ORDINARY'
        look=dict(asset_type='LOOK',asset_id='LOOK_X',parent_asset_id=actor['asset_id'],
                  name='礼服',definition={'look_slot':'LOOK_A','wardrobe_base':'晚礼服',
                  'usage_rules':{'episode_ids':['EP001','EP002']}},evidence=['EP001:P2','EP002:P2'])
        blocks={'EP001':{'P1':dict(kind='scene',text='1-1 宴会厅 夜 内'),
                         'P2':dict(kind='dialogue',speaker='主持人',text='主持人：欢迎！')},
                'EP002':{'P1':dict(kind='scene',text='2-1 宴会厅 夜 内'),
                         'P2':dict(kind='action',text='▲主持人回头。'),
                         'P3':dict(kind='action',text='▲客人把麦递回给主持人。')}}
        self.assertTrue(_only_event_reference(actor,look,blocks))
        self.assertFalse(_only_event_reference(actor,{**look,'parent_asset_id':'CHR_002'},blocks))
        blocks['EP002']['P2']=dict(kind='dialogue',speaker='客人',text='客人：请主持人上台。')
        self.assertFalse(_only_event_reference(actor,look,blocks))
        blocks['EP002']['P2']=dict(kind='action',text='▲主持人回头。')
        blocks['EP002']['P1']['text']='2-1 家中 夜 内'
        self.assertFalse(_only_event_reference(actor,look,blocks))

    def test_props_need_visible_evidence_in_this_request(self):
        rows=[{'episode_id':'EP001','draft':{'blocks':[
            {'id':'P1','kind':'action','text':'安娜坐下。'},
            {'id':'P2','kind':'dialogue','text':'My bracelet is here.','speaker':'安娜'},
            {'id':'P3','kind':'action','text':'安娜取出手链。'}]}}]
        prior=[person('安娜')]
        notes='安娜的手链'
        self.assertEqual([r for r,_,_ in focus(notes,rows,prior)],['EP001:P3'])
        frozen={'catalog':prior,'catalog_sha256':digest(prior)}
        req=request({'draft':{'analysis_materials':'关键道具：'+notes}},frozen,rows)
        item=dict(name='手链',description='细链',refs=['EP001:P2'])
        reply=dict(candidates=[item],other_actions=[])
        with self.assertRaises(ValueError):accept(req,frozen,reply)
        item['refs']=['EP001:P3']
        passed=accept(req,frozen,reply)['frozen']
        self.assertEqual(len(prior),1)
        self.assertEqual(passed['catalog'][-1]['evidence'],['EP001:P3'])
        with self.assertRaises(ValueError):accept(req,passed,reply)

    def test_declared_prop_clues_are_not_registered_assets(self):
        from backend.catalog_prop_review import ready
        p={'episodes':[{}],'draft':{'analysis_materials':'关键道具：剪断丝带的剪刀，丝带和钢笔。'}}
        rows=[{'episode_id':'EP001','draft':{'blocks':[
            {'id':'P1','kind':'action','text':'他拨开丝带。'},
            {'id':'P2','kind':'action','text':'他捡起剪刀。'},
            {'id':'P3','kind':'action','text':'他拿出钢笔。'}]}}]
        cat=[{'asset_id':'PROP_001','asset_type':'PROP','name':'剪断丝带的剪刀'},
             {'asset_id':'PROP_002','asset_type':'PROP','name':'旧候选'}]
        old={'rule':'declared_props_v1','new_ids':['PROP_002'],'covered':'均已列入'}
        frozen={'catalog':cat,'catalog_sha256':digest(cat),'source_content_contract':'active',
                'source_versions':{'EP001':1},'prop_inventory_review':old}
        self.assertTrue(ready(p,frozen))
        self.assertFalse(ready(dict(p,prop_selection={'selection':[]}),frozen))
        self.assertFalse(ready(dict(p,planning_staging={'batches':[{}]}),frozen))
        req=request(p,frozen,rows)
        self.assertEqual(set(req['payload']['action_refs']),{'EP001:P1','EP001:P2','EP001:P3'})
        self.assertEqual(req['payload']['registered_props'],{'PROP_001':'剪断丝带的剪刀'})
        with self.assertRaises(ValueError):accept(req,frozen,dict(candidates=[],covered='已全部登记'))
        reply=dict(candidates=[dict(name='丝带',description='丝带',refs=['EP001:P1'])],
            other_actions=[dict(use='PROP_001',refs=['EP001:P2'])])
        with self.assertRaisesRegex(ValueError,'EP001:P3'):accept(req,frozen,reply)
        reply['other_actions'].append(dict(use='PROP_002',refs=['EP001:P3']))
        with self.assertRaisesRegex(ValueError,'本轮已登记'):accept(req,frozen,reply)
        self.assertEqual(frozen['catalog'][-1]['name'],'旧候选')
        reply['other_actions'][-1]['use']='SCENE_DETAIL'
        updated=accept(req,frozen,reply)['frozen']
        self.assertEqual([x['name'] for x in updated['catalog']],['剪断丝带的剪刀','丝带'])
        self.assertEqual(updated['prop_inventory_review']['reviewed_count'],3)
        self.assertFalse(ready(p,updated))
        self.assertIsNone(request(p,updated,rows))
