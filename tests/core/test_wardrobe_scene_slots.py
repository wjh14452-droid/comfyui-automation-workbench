import json
import copy
import unittest
from backend import wardrobe_scene_slots as slots
from backend.catalog_wire_audit import audit
from backend.outfit_policy import WEARING
from backend.catalog_wardrobe import _event_scenes

class WardrobeByScene(unittest.TestCase):
    def input(self):
        return {'catalog_wardrobe_finalize':'active',
            'payload':{'new_event_slots':[{'asset_id':'S1','look_slot':'SOURCE_SCENE','person_ref':'C1'}],'existing_event_looks':[],
                'lead_characters':[{'asset_id':'C1','name':'alice'}],'event_characters':[],
                'new_daily_slots':[{'person_ref':'C1','stage':s,'asset_id':'D_'+s} for s in slots.PHASES],
                'existing_lead_looks':[{'parent_asset_id':'C1','asset_id':'D0'}],
                'confirmed_sources':[{'episode_id':'EP001','draft':{'blocks':[
                    {'kind':'scene','id':'P1','text':'1-1 剧院 日 内'},
                    {'kind':'action','id':'P2','text':'她换好礼服，走下楼。'},
                    {'kind':'scene','id':'P3','text':'1-2 办公室 日 内'},
                    {'kind':'dialogue','id':'P4','text':'她：那件礼服很美。'}]}}],
                'event_scene_candidates':[{'scene_ref':k,'candidates':[{'source_ref':r}]}for k,r in [('EP001:P1','EP001:P2'),('EP001:P3','EP001:P3')]]},
            'response_format':{'type':'json_schema','json_schema':{'name':'r52_catalog_wardrobe_final_v7','strict':True,
                'schema':{'properties':{'assignments':{'type':'array','items':{}},'event_scene_reviews':{'type':'array'}}}}}}
    def test_action_cue(self):
        hits,_=_event_scenes(self.input()['payload']['confirmed_sources'])
        self.assertEqual(hits[0]['candidates'][0]['source_ref'],'EP001:P2')
        self.assertFalse(WEARING.search('端着装满水果的托盘走上前'))
    def test_slots_and_retry(self):
        initial=self.input();archived=copy.deepcopy(initial)
        out=slots.outgoing(initial)
        self.assertEqual(initial,archived)
        self.assertEqual(slots.outgoing(out),out)
        self.assertEqual(slots.outgoing(archived),out)
        style=dict(name='礼服',description='清楚',color='红色',wardrobe_base='长裙')
        daily=dict(style,source_ref='EP001:P2',name='长裙')
        entry=dict(style,look_slot='SOURCE_SCENE')
        entries={'C1':{'EP001:P2':entry,'EP001:P3':None}}
        person=dict(person_ref='C1',EARLY=daily,MIDDLE='D0',LATE=dict(daily,color='蓝色'),MIDDLE_START=None,LATE_START=None)
        response={'assignments':[person],'special_by_person':entries}
        raw=json.dumps(response)
        self.assertEqual(audit(out['response_format'],raw)['status'],'matches')
        saved=json.loads(slots.restore(out,raw))
        self.assertEqual(saved['new_assets'][2]['evidence'],['EP001:P2'])
        self.assertEqual(saved['event_scene_reviews'][0]['look_refs'],['S1'])
        self.assertEqual(saved['event_scene_reviews'][1]['look_refs'],[])
        self.assertEqual(saved['assignments'][0]['EARLY'],'D_EARLY')
        self.assertEqual(saved['assignments'][0]['MIDDLE'],'D0')
        invalid=json.dumps(dict(response,assignments=[dict(person,MIDDLE=daily)]))
        self.assertNotEqual(audit(out['response_format'],invalid)['status'],'matches')
        self.assertEqual(slots.restore(out,invalid),invalid)
        for invalid in ({},{'C2':entries['C1']},
                        {'C1':{'EP001:P2':entry}},
                        {'C1':{'EP001:P2':entry,'EP001:P3':entry}},
                        {'C1':{'EP001:P2':'EP001:P3','EP001:P3':entry}},
                        {'C1':{'EP001:P2':None,'EP001:P3':'EP001:P2'}},
                        {'C1':{'EP001:P2':dict(entry,look_slot='SPECIAL_SLEEPWEAR'),'EP001:P3':None}}):
            raw=json.dumps(dict(response,special_by_person=invalid))
            self.assertEqual(slots.restore(out,raw),raw)

        repeat={'C1':{'EP001:P2':entry,'EP001:P3':'EP001:P2'}}
        actual=slots.decode(out,dict(response,special_by_person=repeat))
        self.assertEqual(actual['new_assets'][-1]['evidence'],['EP001:P2','EP001:P3'])
        self.assertEqual(len(actual['new_assets']),3)

    def test_banquet_heading_and_action_use_same_garment_evidence(self):
        from backend.wardrobe_evidence import distinct_variant,variant_features
        words=['她身穿一袭粉色高开衩抹胸丝绸礼服，搭着白色披肩。','她穿着金银色露背礼服走上台。',
               '她穿着金色挂脖礼服，眼里含着泪。','她仍穿着那件金色挂脖礼服。','她手捧白色礼服。']
        b={'E':{'P'+str(i):dict(kind='action',text=t) for i,t in enumerate(words)}}
        def differs(i,j):
            return distinct_variant({'evidence':['E:P'+str(i)]},{'evidence':['E:P'+str(j)]},'SPECIAL_BANQUET',b)
        self.assertTrue(differs(1,0) and differs(2,0) and differs(2,1))
        self.assertFalse(differs(3,2) or differs(4,0))
        self.assertNotIn('白色',variant_features(words[0],'SPECIAL_BANQUET')[1])

    def test_only_the_wearer_can_select_each_garment(self):
        request=self.input()
        p=request['payload']
        p['new_event_slots'].append(dict(person_ref='C2',look_slot='SOURCE_SCENE',asset_id='S2'))
        for row,owner in zip(p['event_scene_candidates'],['C1','C2']):
            row['candidates'][0]['possible_wearers']=[owner]
        out=slots.outgoing(request)
        cues=out['payload']['special_review']
        self.assertEqual(list(cues['C1']['cues']),['EP001:P2'])
        self.assertEqual(list(cues['C2']['cues']),['EP001:P3'])
        self.assertNotIn('new_event_slots',out['payload'])
        self.assertEqual(len(out['payload']['confirmed_sources'][0]['paragraphs']),4)

    def test_distinct_variants_are_grounded_in_original_wear_actions(self):
        from backend.wardrobe_evidence import distinct_variant
        b={'EP001':{'P1':dict(kind='action',text='她穿着开衩丝绸睡裙。'),
                    'P2':dict(kind='action',text='她裹着深V拖地的睡袍。'),
                    'P3':dict(kind='action',text='她拿起另一件睡袍。')}}
        first={'evidence':['EP001:P1']}
        self.assertTrue(distinct_variant({'evidence':['EP001:P2']},first,'SPECIAL_SLEEPWEAR',b))
        self.assertFalse(distinct_variant({'evidence':['EP001:P1']},first,'SPECIAL_SLEEPWEAR',b))
        rows=[{'episode_id':'EP001','draft':{'blocks':[
            {'kind':'scene','id':'P1','text':'1-1 庄园宴会厅 夜 内'},
            {'kind':'scene','id':'P2','text':'1-2 庄园宴会厅·慈善晚宴 夜 内'}]}}]
        self.assertEqual([x['scene_ref'] for x in _event_scenes(rows)[0]],['EP001:P2'])

    def test_only_a_single_complete_response_can_have_a_lead_in(self):
        from backend.response_json import strict_wire_object
        def read(s):return strict_wire_object(s,object_pairs_hook=slots._distinct)
        self.assertEqual(read('我会按库存填写。{"x":1}'),{'x':1})
        self.assertEqual(read('```json\n{"x":1}\n```'),{'x':1})
        for s in ('我会填写。{}{}','我无法完成。{}','其他文本{}','{"x":1,"x":2}','{"x":1','{"x":NaN}'):
            with self.assertRaises(ValueError):read(s)
