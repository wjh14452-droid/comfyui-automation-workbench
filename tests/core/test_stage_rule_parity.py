"""What each model sees must round-trip through the workbench, including wire adapters."""
import json
import unittest
from copy import deepcopy
from backend import catalog_wardrobe as wardrobe, wardrobe_scene_slots as wire, wardrobe_review
from backend.catalog_contract import matches
from backend.planning_batches import freeze_catalog
from backend.text_rules import ASSET_WARDROBE_RULE
from backend.uniform_visual_rules import DOMESTIC_ZH, SETTING_ZH
from test_catalog_wardrobe_final import toon,attire
from test_wardrobe_source_agreement import source

class WardrobeProtocol(unittest.TestCase):
    def scenario(self,text,who='Evan',other='Mira',full=False):
        src=[source(1,text)]
        catalog=[toon('CHR_001',who,False),toon('CHR_002',other,False)]
        for i,actor in enumerate(catalog[:]):
            garment=attire('LOOK_00'+str(i+1),'LOOK_A',parent=actor['asset_id'],design='毛衣')
            garment['definition']['character_name']=actor['name']
            catalog.append(garment)
        if full:
            catalog.append(attire('LOOK_003','SPECIAL_WEDDING',design='婚礼装'))
        f=freeze_catalog(catalog,src)
        f['daily_wardrobe_policy']=wardrobe.FINAL_MODE
        return f,src

    def test_roundtrip_direct_actor_only(self):
        for action,who,other,role in [('▲Evan假扮Mira，转身离开。','Evan','Mira','Mira'),
                                       ('▲假扮侍女的云竹快步走出。','云竹','侍女','侍女'),
                                       ('▲云竹乔装成管家走进大厅。','云竹','管家','管家'),
                                       ('Evan, disguised as a guard, opens the door.','Evan','Mira','a guard'),
                                       ('Evan impersonates Mira and walks away.','Evan','Mira','Mira')]:
            with self.subTest(action=action):
                f,src=self.scenario(action,who,other)
                self.assertTrue(wardrobe.pending(f,['EP001'],src))
                req=wardrobe.request(f,src)
                prompt=wire.outgoing(req)
                self.assertEqual(prompt['system'].count(ASSET_WARDROBE_RULE),1)
                self.assertNotIn('SOURCE_SCENE仅限有上身穿着或闪回依据',prompt['system'])
                self.assertNotIn(DOMESTIC_ZH,prompt['system'])
                self.assertEqual(prompt['system'].count(SETTING_ZH),1)
                scoped=wire.outgoing({**req,'system':req['system']+DOMESTIC_ZH})
                self.assertEqual(scoped['system'].count(DOMESTIC_ZH),1)
                review=prompt['payload']['special_review']
                self.assertEqual(set(review),{'CHR_001'})
                ref='EP001:P000002'
                self.assertEqual(review['CHR_001']['cues'][ref],{'slots':['SOURCE_SCENE'],'disguise_as':role})
                # The wire form omits special_trigger. The adapter derives it
                # only from the performer's issued, affirmative action.
                answer={'assignments':[],'special_by_person':{'CHR_001':{ref:
                    dict(name='灰色工作装',description='简洁的灰色工作装',wardrobe_base='灰色工作装',
                         color='灰',look_slot='SOURCE_SCENE')}}}
                self.assertTrue(matches(answer,prompt['response_format']['json_schema']['schema']))
                reply=json.loads(wire.restore(prompt,json.dumps(answer)))
                result=wardrobe.accept(req,f,reply)
                look=result['frozen']['catalog'][-1]
                self.assertEqual(look['parent_asset_id'],'CHR_001')
                self.assertEqual(look['evidence'],[ref])
                self.assertEqual(look['definition']['usage_rules']['special_trigger'],who+'乔装为'+role)
                self.assertEqual(len(f['catalog']),4)

    def test_ambiguous_negative_and_capped(self):
        for action in ('▲Evan没有假扮Mira。','▲Evan假扮Mira？','▲Evan看见假扮医生的Mira。',
                       '▲Evan准备乔装成卫兵。','▲“Evan假扮Mira。”','▲Evan transforms into a wolf.'):
            f,src=self.scenario(action)
            self.assertFalse(wardrobe.pending(f,['EP001'],src),action)
        for f,src in [self.scenario('Evan impersonates Mira.',other='Evan'),
                      self.scenario('Evan impersonates Mira.',full=True)]:
            self.assertFalse(wire.outgoing(wardrobe.request(f,src))['payload']['special_review'])

    def test_review_candidates_and_authorized_designs_are_different(self):
        from test_scene_resolution import prepared
        for action in ('Evan carries a graduation gown.','▲Evan把病号服放在椅背上。','Evan carries his pajamas.'):
            with self.subTest(action=action):
                f,src=self.scenario(action)
                req=wardrobe.request(f,src)
                self.assertTrue(req['payload']['event_scene_candidates'])
                self.assertFalse(wire.outgoing(req)['payload']['special_review'])
                gap=prepared(action,layer='PRESENT',location=False)[0]
                self.assertFalse(gap['request']['payload']['gap_targets'][0]['look_rule']['create_refs'])
        for action,slot in [('▲Evan身着病号服。','SPECIAL_HOSPITAL'),('▲Evan身着毕业礼服。','SPECIAL_GRADUATION')]:
            with self.subTest(action=action):
                f,src=self.scenario(action)
                req=wardrobe.request(f,src)
                packet=wire.outgoing(req)
                cue=packet['payload']['special_review']['CHR_001']['cues']['EP001:P000002']
                self.assertIn(slot,cue['slots'])
                answer=dict(assignments=[],special_by_person={'CHR_001':{'EP001:P000002':
                        dict(look_slot=slot,name='场合正装',description='本人服装',wardrobe_base='场合服饰',color='蓝')}})
                accepted=wardrobe.accept(req,f,wire.decode(packet,answer))
                self.assertEqual(accepted['frozen']['catalog'][-1]['definition']['look_slot'],slot)
                gap=prepared(action,layer='PRESENT',location=False)[0]
                self.assertIn(slot,gap['request']['payload']['gap_targets'][0]['look_rule']['create_refs'])

    def test_same_evidence_in_separate_review(self):
        f,src=self.scenario('Evan impersonates Mira.')
        req=wardrobe_review.request({'assets':f['catalog']},src)
        scene='EP001:P000001'
        answers=dict(checked_scenes=[scene],candidate_notes=[dict(scene_ref=scene,note='本人动作')],
                    findings=[dict(person_ref='CHR_001',category='SOURCE_SCENE',garment='乔装为Mira',
                                   scenes=[dict(scene_ref=scene,evidence=['EP001:P000002'])])])
        self.assertEqual(len(wardrobe_review.accept(req,answers)['entries']),1)
        other=deepcopy(answers)
        other['findings'][0]['person_ref']='CHR_002'
        with self.assertRaises(ValueError):wardrobe_review.accept(req,other)


class ScopeOptions(unittest.TestCase):
    def place(self,carrier=False):
        from test_catalog_gap_recovery_consistency import prepare,scene,hint,block,job
        text='手机屏幕只显示一幅静止图。' if carrier else '她看见中庭。'
        label='手机屏幕' if carrier else '中庭'
        p,src,_=prepare([dict(asset_type='LOCATION',asset_id='LOC_001',name='车库')],
                        [block('P1','车轮转动。'),block('P2',text)],
                        [scene('S1',['P1','P2'])],[hint('MISSING_LOCATION',label,'P2')])
        return job(p,src)

    def issue(self,j):
        from backend import gap_choices
        req=j['request']
        gap_choices.attach(req,j['input_snapshot']['planning_staging'])
        out=gap_choices.outgoing(req)
        return out['response_format']['json_schema']['schema'],out

    def test_no_place_without_carrier_and_no_look_without_exemption(self):
        from test_scene_resolution import prepared
        for j in (self.place(),prepared('▲Evan抬手。',layer='PRESENT',location=False)[0]):
            shape,prompt=self.issue(j)
            target=j['request']['payload']['gap_targets'][0]
            self.assertEqual(target['optional_refs'],[])
            self.assertNotIn('NO_REFERENCE',str(shape))
            rule=j['request']['response_format']['json_schema']['schema']['properties']['gap_results']
            self.assertNotIn('not_required',str(rule))
            if target['kind']=='MISSING_LOCATION':
                self.assertNotIn('wardrobe_inventory',prompt['system'])
                self.assertNotIn('SPECIAL_WEDDING',prompt['system'])
            self.assertNotIn('special_trigger',prompt['system'])

    def test_only_the_carrier_is_skip_evidence_on_both_wires(self):
        from backend import gap_choices
        from test_catalog_gap_recovery_consistency import parse
        from jsonschema import Draft202012Validator
        j=self.place(carrier=True)
        schema,packet=self.issue(j)
        base=j['request']['response_format']['json_schema']['schema']
        for ref in ('EP001:P1','EP001:P2'):
            answer={'Q1':dict(choice='NO_REFERENCE',reason='只在屏内',source_ref=ref)}
            if ref.endswith('P1'):
                self.assertFalse(matches(answer,schema))
                with self.assertRaises(ValueError):gap_choices.assemble(j['request'],json.dumps(answer))
                continue
            Draft202012Validator(schema).validate(answer)
            native=json.loads(gap_choices.assemble(j['request'],json.dumps(answer)))
            Draft202012Validator(base).validate(native)
            decisions=parse(j,native)['catalog_gap_resolution']['decisions']
            self.assertEqual(next(iter(decisions.values()))['outcome'],'not_required')
            next(iter(native['gap_results'].values()))['evidence']=[{'source_ref':'EP001:P1'}]
            self.assertFalse(matches(native,base))
            with self.assertRaises(ValueError):parse(j,native)

    def test_no_foreign_decisions_after_filtering(self):
        from backend.catalog_task_contract import _asset_variant
        from test_scene_resolution import prepared
        for j,kind,terms in [(self.place(),'LOCATION',('MISSING_CHARACTER','MISSING_LOOK','造型','SPECIAL_WEDDING','NO_REFERENCE')),
                            (prepared('▲Evan抬手。',layer='PRESENT',location=False)[0],
                              'LOOK',('MISSING_LOCATION','location_write_evidence','NO_REFERENCE'))]:
            req=j['request']
            schema=req['response_format']['json_schema']['schema']
            variants=schema['properties']['new_assets']['items']['anyOf']
            self.assertEqual(len(variants),1)
            self.assertTrue(_asset_variant(variants[0],kind))
            if 'field_guide' in req['payload']:
                fields=req['payload']['field_guide']
                self.assertEqual(fields['asset_record_fields']['asset_type'],kind)
                self.assertNotIn('_present_fields',str(fields))
                self.assertNotIn('definition_examples_are_shapes_only',fields)
            self.assertNotIn('zz_catalog_contract',req['payload'])
            _,packet=self.issue(j)
            for term in terms:
                self.assertNotIn(term,req['system'])
                self.assertNotIn(term,packet['system'])
            if kind=='LOOK':self.assertNotIn('CREATE',packet['system'])

    def test_new_event_slots_follow_person_and_action(self):
        from test_scene_resolution import prepared
        from test_catalog_gap_recovery_consistency import parse
        from backend import gap_choices
        j=prepared('▲Evan穿着病号服坐在床边。',layer='PRESENT',location=False)[0]
        shape,prompt=self.issue(j)
        fields=prompt['payload']['questions']['Q1']['look_rule']['create_refs']
        self.assertEqual(set(fields),{'SPECIAL_HOSPITAL','SOURCE_SCENE'})
        answer=dict(choice='CREATE',source_ref='EP001:P3',reason='病号服来自本场穿着',
                    name='蓝色病号服',description='本人穿着病号服',design='蓝色病号服')
        for slot in ('SPECIAL_HOSPITAL','SPECIAL_BANQUET','SPECIAL_WEDDING','SPECIAL_SLEEPWEAR'):
            event={'Q1':{**answer,'look_slot':slot}}
            if slot=='SPECIAL_HOSPITAL':
                self.assertTrue(matches(event,shape))
                result=parse(j,json.loads(gap_choices.assemble(j['request'],json.dumps(event))))
                self.assertEqual(result['frozen']['catalog'][-1]['definition']['look_slot'],slot)
            else:self.assertFalse(matches(event,shape))
        self.assertFalse(matches({'Q1':{**answer,'look_slot':'SPECIAL_HOSPITAL','source_ref':'EP001:P2'}},shape))


    def test_history_and_performer_do_not_offer_a_nonperformer_anchor(self):
        from backend import gap_choices
        from test_scene_resolution import prepared
        from test_catalog_gap_recovery_consistency import parse
        # A previous different disguise leaves one free reference. The
        # flashback marker alone cannot establish who is in the new disguise.
        old=dict(asset_type='LOOK',asset_id='LOOK_002',name='Evan乔装为快递员',parent_asset_id='CHR_X',
                 evidence=['EP001:P1'],definition=dict(look_slot='SOURCE_SCENE',wardrobe_base='快递员制服'))
        j=prepared('▲Evan乔装为船长，向众人敬礼。',extra=[old],location=False)[0]
        schema,prompt=self.issue(j)
        question=prompt['payload']['questions']['Q1']
        self.assertEqual(question['look_rule']['create_refs'],{'SOURCE_SCENE':['EP001:P3']})
        answer={'Q1':dict(choice='CREATE',source_ref='EP001:P3',reason='本人的动作',
                name='蓝白航海装',description='双排扣深蓝外套',look_slot='SOURCE_SCENE',design='深蓝外套')}
        self.assertTrue(matches(answer,schema))
        raw=json.loads(gap_choices.assemble(j['request'],json.dumps(answer)))
        result=parse(j,raw)
        added=result['frozen']['catalog'][-1]
        self.assertEqual(added['definition']['usage_rules']['special_trigger'],'Evan乔装为船长')
        self.assertEqual(added['parent_asset_id'],'CHR_X')
        answer['Q1']['source_ref']='EP001:P2'
        self.assertFalse(matches(answer,schema))
        raw['new_assets'][0]['parent_asset_id']='CHR_another'
        with self.assertRaises(ValueError):parse(j,raw)

def shared_event(action='▲Rui和Vera一同走来，二人都是婚礼西服，面向亲友。'):
    from backend import continuous_text
    from test_catalog_gap_recovery_consistency import prepare,scene,hint,block,job
    blocks=[dict(id='P1',kind='scene',text='1-1 宴会厅 日 内'),
            dict(id='P2',kind='context',text='人物：Rui、Vera、Owen（假扮Faye）'),
            block('P3',action),block('P4','▲走廊里忽然响起喧闹声。假扮Faye的Owen衣衫散乱，踉跄进门。'),
            block('P5','▲假扮Faye的Owen回头，攥紧拳头。')]
    ids=[b['id'] for b in blocks]
    a,b='CHR_A','CHR_B'
    catalog=[dict(asset_type='CHARACTER',asset_id=a,name='Rui',definition=dict(lead_role='male_lead')),
             dict(asset_type='CHARACTER',asset_id=b,name='Owen',definition=dict(role_tier='IMPORTANT'))]
    for i,(owner,slot) in enumerate([(a,'LOOK_A'),(a,'DAILY_MIDDLE'),(a,'DAILY_LATE'),
                        (a,'SOURCE_SCENE'),(a,'SPECIAL_BANQUET'),(b,'LOOK_A'),(b,'SOURCE_SCENE')],1):
        catalog.append(dict(asset_type='LOOK',asset_id=f'LOOK_{i:03d}',parent_asset_id=owner,
                      name='旧参考'+str(i),definition=dict(look_slot=slot,wardrobe_base='衣装'+str(i))))
    sc=scene('S1',ids,a)
    sc['people']+=scene('S1',ids,b)['people']
    sc.update(time_layer='PRESENT',place='宴会厅')
    p,src,_=prepare(catalog,blocks,[sc],[hint('MISSING_LOOK',a,'P3'),hint('MISSING_LOOK',b,'P4','P5')])
    p.update(text_run_policy=continuous_text.POLICY,id='PRJ_SYNTH',version=2)
    return dict(job(p,src),request_id='auto:fiction:scene',id='test',project_id='PRJ_SYNTH')


class SimultaneousGaps(unittest.TestCase):
    def test_event_and_disguise_have_separate_owners_and_budget(self):
        from backend import gap_choices
        from test_catalog_gap_recovery_consistency import parse
        from jsonschema import Draft202012Validator
        j=shared_event()
        req=j['request']
        stock=req['payload']['wardrobe_inventory']
        self.assertEqual([stock[who]['remaining'] for who in ('CHR_A','CHR_B')],[None,1])
        roles={t['target_person_ref']:t['look_rule'] for t in req['payload']['gap_targets']}
        self.assertEqual(roles['CHR_A']['create_refs'],{'SPECIAL_WEDDING':['EP001:P3']})
        self.assertEqual(roles['CHR_B']['disguise_as'],'Faye')
        self.assertEqual(set(roles['CHR_B']['create_refs']),{'SOURCE_SCENE'})
        self.assertEqual(roles['CHR_B']['performer_refs'],['EP001:P4','EP001:P5'])
        gap_choices.attach(req,j['input_snapshot']['planning_staging'])
        prompt=gap_choices.outgoing(req)
        self.assertEqual(list(prompt['payload']['questions'].values())[0]['target_person_ref'],'CHR_A')
        key,=prompt['payload']['questions']
        answer={key:dict(choice='CREATE',look_slot='SPECIAL_WEDDING',source_ref='EP001:P3',
                    reason='原文同场婚礼着装',name='深蓝婚礼西服',description='男士婚礼服装',design='深蓝色西服')}
        Draft202012Validator(prompt['response_format']['json_schema']['schema']).validate(answer)
        native=json.loads(gap_choices.assemble(req,json.dumps(answer)))
        Draft202012Validator(req['response_format']['json_schema']['schema']).validate(native)
        parsed=parse(j,native)
        self.assertEqual(parsed['catalog_gap_resolution']['ready_scenes'],{'EP001':['S1']})
        self.assertEqual({a['parent_asset_id']:a['definition']['look_slot'] for a in parsed['frozen']['catalog'][9:]},
                         {'CHR_A':'SPECIAL_WEDDING','CHR_B':'SOURCE_SCENE'})

    def test_not_the_bystanders_or_the_venue(self):
        for line in ('▲Rui拿着婚礼西服。','▲Rui看见Owen穿着婚礼西服。','▲Rui走出宴会厅。'):
            t=next(t for t in shared_event(line)['request']['payload']['gap_targets'] if t['target_person_ref']=='CHR_A')
            self.assertFalse(t['look_rule']['create_refs'],line)

    def test_choreography_only_after_marker(self):
        from backend import scene_resolution
        from test_scene_resolution import prepared
        from test_catalog_gap_recovery_consistency import parse
        j=prepared('▲Evan扶起Mira，Owen握住Evan的手。',header='▲闪回。',look=False)[0]
        plan=scene_resolution.derive(j)
        self.assertEqual(plan['new_assets'][0]['asset_type'],'LOCATION')
        self.assertEqual(next(iter(plan['gap_results'].values()))['evidence'],[dict(source_ref='EP001:P3')])
        self.assertEqual(parse(j,plan)['catalog_gap_resolution']['ready_scenes'],{'EP001':['S2']})

    def test_first_attempt_sends_only_open_design_and_publishes_together(self):
        from backend import gap_choices,scene_resolution
        from test_catalog_gap_recovery_consistency import parse,wire
        from jsonschema import Draft202012Validator
        j=shared_event()
        req=j['request']
        original=deepcopy(req)
        gap_choices.retain(req,j['input_snapshot']['planning_staging'])
        self.assertIn(gap_choices.HELD,req)
        self.assertNotIn(gap_choices.KEY,req)
        self.assertIsNone(scene_resolution.derive(j))
        p=gap_choices.outgoing(req)
        open_item,=p['payload']['gap_targets']
        self.assertEqual(open_item['target_person_ref'],'CHR_A')
        self.assertEqual(set(p['payload']['wardrobe_inventory']),{'CHR_A'})
        self.assertEqual(p['payload']['reserved_asset_ids'],['LOOK_008'])
        self.assertEqual(p['payload']['new_id_starts']['LOOK'],'LOOK_009')
        self.assertEqual(req['payload'],original['payload'])
        self.assertEqual(req['response_format'],original['response_format'])
        gid=open_item['gap_id']
        design=scene_resolution.asset('LOOK_009','LOOK','深蓝婚礼西服',open_item,['EP001:P3'],
                dict(look_slot='SPECIAL_WEDDING',description='男士婚礼西服',wardrobe_base='深蓝西服'))
        design['definition']['usage_rules'].pop('phases')
        full=wire(j,{gid:('added',['LOOK_009'])},[design])
        with self.assertRaises(ValueError):gap_choices.assemble(req,json.dumps(full))
        fragment={**full,'gap_results':{gid:full['gap_results'][gid]}}
        Draft202012Validator(p['response_format']['json_schema']['schema']).validate(fragment)
        combined=json.loads(gap_choices.assemble(req,json.dumps(fragment)))
        self.assertEqual(len(combined['gap_results']),2)
        Draft202012Validator(req['response_format']['json_schema']['schema']).validate(combined)
        result=parse(j,combined)
        self.assertEqual(result['catalog_gap_resolution']['ready_scenes'],{'EP001':['S1']})
        self.assertEqual(len(result['frozen']['catalog']),11)
        self.assertEqual(len(j['input_snapshot']['planning_staging']['frozen']['catalog']),9)
        fragment['new_assets'][0]['asset_id']='LOOK_008'
        with self.assertRaises(ValueError):gap_choices.assemble(req,json.dumps(fragment))

class ApprovedContinuity(unittest.TestCase):
    def issue(self,*,capped=False,reuse=False):
        from backend import catalog_costume_continuity
        from test_scene_resolution import prepared
        from unittest.mock import Mock
        old=dict(asset_id='LOOK_002',asset_type='LOOK',parent_asset_id='CHR_X',name='红色长袍',
                 definition=dict(look_slot='SOURCE_SCENE',wardrobe_base='红色长袍'),evidence=['EP000:P9'])
        extra=[old] if reuse or capped else []
        if capped:
            if not reuse:old['evidence']=['EP000:P5']
            extra.append({**old,'asset_id':'LOOK_003','name':'外套','definition':dict(look_slot='SOURCE_SCENE',wardrobe_base='外套'),
                          'evidence':['EP000:P4']})
        j=prepared('▲Evan侧身让开。',layer='PRESENT',location=False,extra=extra)[0]
        previous=dict(episode_id='EP000',locked_version='v1',draft=dict(blocks=[
            dict(id='P9',kind='action',text='▲Evan身穿红色长袍走来。')]))
        p=j['input_snapshot']
        p={**p,'episodes':[dict(id='EP000'),dict(id='EP001')]}
        p['planning_staging']['frozen']['source_versions']['EP000']='v1'
        engine=Mock()
        engine.catalog_review_sources.return_value=[previous]
        req=j['request']
        target=req['payload']['gap_targets'][0]
        self.assertFalse(target['look_rule']['create_refs'])
        spec=dict(gap_id=target['gap_id'],person_ref='CHR_X',source_ref='EP000:P9')
        catalog_costume_continuity.attach(engine,p,req,spec)
        return j,req,target

    def test_approved_history_requires_both_references_and_only_approved_special(self):
        from test_catalog_gap_recovery_consistency import parse
        from backend import scene_resolution,gap_choices
        from backend.catalog_contract import encode_catalog
        from jsonschema import Draft202012Validator
        for reuse,capped in [(False,False),(True,True),(False,True)]:
            with self.subTest(reuse=reuse,capped=capped):
                j,req,t=self.issue(reuse=reuse,capped=capped)
                gap_choices.attach(req,j['input_snapshot']['planning_staging'])
                self.assertNotIn(gap_choices.KEY,req)
                rule=t['look_rule']
                self.assertEqual(rule['reuse_ids'],['LOOK_002'] if reuse else [])
                self.assertEqual(rule['create_refs'],{} if capped else {'SOURCE_SCENE':['EP000:P9']})
                schema=req['response_format']['json_schema']['schema']
                assets=[] if reuse else [scene_resolution.asset('LOOK_002','LOOK','红色长袍',t,['EP000:P9'],
                             dict(look_slot='SOURCE_SCENE',description='前场红色长袍',wardrobe_base='红色长袍'))]
                delta=encode_catalog(dict(new_assets=assets,existing_updates=[]),req['catalog_wire_contract'])
                row=scene_resolution.outcome('reuse' if reuse else 'added',['LOOK_002'],['EP000:P9','EP001:P3'],'接续前场衣着')
                native={**delta,'gap_results':{t['gap_id']:row}}
                validator=Draft202012Validator(schema)
                if capped and not reuse:
                    self.assertFalse(validator.is_valid(native))
                    continue
                validator.validate(native)
                result=parse(j,native)['catalog_gap_resolution']
                self.assertEqual(result['ready_scenes'],{'EP001':['S2']})
                row['evidence']=row['evidence'][:1]
                self.assertFalse(validator.is_valid(native))
                with self.assertRaises(ValueError):parse(j,native)

class ConditionalWardrobe(unittest.TestCase):
    def wardrobe(self):
        from test_catalog_wardrobe_final import source as dialogue
        owner=toon('CHR_001','孟飞',False)
        owner['definition'].update(gender='male')
        docs=[dialogue(i,'孟飞') for i in range(1,3)]
        for doc,clothes in zip(docs,['病号服','睡袍']):
            doc['draft']['blocks'].append(dict(id='P000002',kind='action',text='孟飞身穿'+clothes+'。'))
        frozen=freeze_catalog([owner,attire('LOOK_001','LOOK_A')],docs)
        frozen.update(daily_wardrobe_policy=wardrobe.FINAL_MODE,script_wardrobe_policy=wardrobe.SCRIPT_WARDROBE,
                      catalog_wardrobe_stages=wardrobe.STAGED_WARDROBE)
        req=wardrobe.request(frozen,docs)
        return frozen,req,wire.outgoing(req)

    def answer(self,packet,promote=False,both=False):
        def design(name,category):
            return dict(name=name,wardrobe_base=name,color='浅蓝',description='朴素'+name,look_slot=category)
        options={'EP001:P000002':design('病号服','SPECIAL_HOSPITAL') if both else None,
                 'EP002:P000002':design('睡袍','SPECIAL_SLEEPWEAR')}
        def daily(name):
            return dict(name=name,wardrobe_base=name,color='深蓝',description=name,source_ref='EP002:P000002')
        assignments=[dict(person_ref='CHR_001',EARLY='LOOK_001',MIDDLE=daily('深蓝衬衣'),LATE=daily('灰色开衫'),
                         MIDDLE_START=None,LATE_START=None)] if promote else []
        return dict(assignments=assignments,lead_review={'male_lead':dict(person_ref='CHR_001' if promote else None,
                     reason='按全剧主要戏份判断')},special_by_person={'CHR_001':options})

    def test_one_permitted_choice_cannot_be_assigned_a_lead_only_id(self):
        frozen,req,packet=self.wardrobe()
        answer=self.answer(packet)
        self.assertTrue(matches(answer,packet['response_format']['json_schema']['schema']))
        ordinary=wire.decode(packet,answer)
        self.assertEqual(ordinary['new_assets'][0]['asset_id'],req['payload']['new_event_slots'][0]['asset_id'])
        result=wardrobe.accept(req,frozen,ordinary)
        self.assertEqual(len(result['frozen']['catalog']),3)

    def test_lead_review_activates_only_that_persons_extra_capacity(self):
        frozen,req,packet=self.wardrobe()
        review=packet['payload']['special_review']['CHR_001']
        self.assertEqual(review['max_new'],1)
        self.assertEqual(review['max_new_if_lead'],2)
        self.assertTrue(packet['payload']['daily_limits'][0]['only_if_lead'])
        self.assertNotIn('extra_slots_if_lead',str(packet['payload']))
        with self.assertRaisesRegex(ValueError,'max_new'):
            wire.decode(packet,self.answer(packet,both=True))
        new=self.answer(packet,promote=True,both=True)
        self.assertTrue(matches(new,packet['response_format']['json_schema']['schema']))
        confirmed=wire.decode(packet,new)
        self.assertEqual(len(confirmed['new_assets']),4)
        result=wardrobe.accept(req,frozen,confirmed)
        self.assertEqual(len(result['frozen']['catalog']),6)

class RecoveryInstructions(unittest.TestCase):
    def test_same_job_kind_with_different_activities(self):
        from backend import text_delivery_pages as pages
        _,req,_=ConditionalWardrobe().wardrobe()
        pages.focus(dict(request=req,kind='plan_catalog',batch_episode_ids=['EP001','EP002']))
        prompt=pages.issue_ledger(wire.outgoing(req))
        ledger=prompt['payload']['unit_ledger']
        self.assertEqual(ledger['sequence'],['CHR_001'])
        self.assertNotIn('道具',str(ledger))
        self.assertNotIn('地点',str(ledger))
        self.assertEqual(set(ledger['output_fields']),{'lead_review','assignments','special_by_person'})
        for key,payload,extra,seq in [
                ('r52_catalog_declared_props',dict(action_refs={'EP01:P2':'衣袖擦过相框。'}),dict(catalog_prop_review='v'),['EP01:P2']),
                ('prop_selection_by_count',dict(candidates=[{'asset_id':'PROP_002'}]),{},['PROP_002']),
                ('r52_relationships_v2',{},dict(relationship_scene_patch={'EP01':dict(scenes=[dict(scene_id='B')])}),['EP01/B'])]:
            req=dict(extra,system='本次任务',payload=payload,response_format=dict(json_schema=dict(name=key,schema=dict(properties={}))))
            pages.focus(dict(kind='plan_rel_batch' if 'relationship' in key else 'plan_catalog',request=req,batch_episode_ids=['EP01']))
            steps=pages.issue_ledger(req)['payload']['unit_ledger']
            self.assertEqual(steps['sequence'],seq)
            self.assertNotIn('建立缺少的资产',str(steps))
