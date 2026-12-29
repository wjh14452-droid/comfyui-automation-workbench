import copy
import unittest

from backend import native
from backend.catalog_gap_closure import _outside_scene_namesake
from backend.scene_cast_facts import reconcile


def fixture(note='',action='▲江雪站在台前。', place='L',time='夜',actor_ref='Y'):
    assets=[dict(asset_type='CHARACTER',asset_id='H',name='江雪',definition={'source_name':'江雪'})]
    for aid,name,slot in [('X','银色亮片礼服','SPECIAL_BANQUET'),('Y','日常','LOOK_A'),('Z','黑色三件套西装','LOOK_B')]:
        assets.append(dict(asset_type='LOOK',asset_id=aid,name=name,parent_asset_id='H',definition={'look_slot':slot}))
    eps={};sources=[]
    for eid,ref,loc,act,stamp in [('EP001','X','L','▲江雪登台。','夜'),('EP002',actor_ref,place,action,time)]:
        sources.append(dict(episode_id=eid,draft={'blocks':[dict(id='P1',kind='scene',text='庭院 '+stamp+' 外'),
                                                             dict(id='P2',kind='action',text=act)]}))
        scene=dict(scene_id=eid+'_S1',source_paragraph_ids=['P1','P2'],location_refs=[loc],place='庭院',
                   time_layer='PRESENT',people=[dict(person_ref='H',look_refs=[ref],presence_type='visible',presence_rule=note if eid=='EP002' else '')])
        eps[eid]={'scenes':[scene]}
    return dict(assets=assets,relationships={'episodes':eps}),sources,scene


class SceneFacts(unittest.TestCase):
    def test_continuity_and_barriers(self):
        for kwargs,want in [({},'X'),({'action':'▲次日，江雪站在台前。'},'Y'),
                 ({'action':'▲江雪换上日常装。'},'Y'),({'time':'日'},'Y'),({'place':'L2'},'Y'),
                 ({'action':'▲江雪靠着墙，黑色西装被雨淋湿。','place':'L2'},'Z'),
                 ({'action':'▲江雪望着他，黑色西装被雨淋湿。','place':'L2'},'Y'),
                 ({'action':'▲穿黑西装的江雪转过身。','place':'L2'},'Z'),
                 ({'action':'▲江雪拿着黑西装递给他。','place':'L2'},'Y')]:
            with self.subTest(kwargs=kwargs):
                plan,sources,scene=fixture(**kwargs)
                original=copy.deepcopy(sources)
                reconcile(plan,sources)
                self.assertEqual(scene['people'][0]['look_refs'],[want])
                self.assertEqual(sources,original)
                self.assertEqual(reconcile(plan,sources),[])

    def test_explicit_review_and_return(self):
        p,sources,sc=fixture()
        sc['catalog_review_bindings']=[{'asset_ids':['H','Y']}]
        self.assertEqual(reconcile(p,sources),[])
        sc.pop('catalog_review_bindings')
        sc['time_layer']='FLASHBACK'
        self.assertEqual(reconcile(p,sources),[])
        sc['time_layer']='PRESENT';sc['return_to']='EP001_S1'
        self.assertEqual(len(reconcile(p,sources)),1)
        self.assertEqual(sc['people'][0]['look_refs'],['X'])

    def test_impossible_self_passive(self):
        p,s,sc=fixture(note='跑过去，后被江雪扶起；走到桌旁。',action='▲江雪把小张扶起。')
        reconcile(p,s)
        self.assertEqual(sc['people'][0]['presence_rule'],'江雪把小张扶起；走到桌旁。')

    def test_namesake_needs_same_scene_and_proof(self):
        k='EP002:P000001'
        blocks={'EP002':{'P000001':dict(kind='action',text='▲医生走进客房。')}}
        by_id={'A':dict(asset_id='A',asset_type='CHARACTER',name='医生',definition={
                   'source_name':'医生','usage_rules':{'episode_ids':['EP001']}}),
               'B':dict(asset_id='B',asset_type='CHARACTER',name='医生（客房）',definition={'source_name':'医生'},evidence=[k]),
               'C':dict(asset_id='C',asset_type='LOOK',parent_asset_id='B',evidence=[k])}
        tgt=dict(episode_id='EP002',scene_id='SC01',source_evidence_ids=[k],visible_without_look=['A'],
                 kind='MISSING_LOOK',target_ref='A')
        peer={**tgt,'kind':'MISSING_CHARACTER','target_ref':'医生'}
        row=dict(asset_ids=['B','C'],outcome='added',gap_id='1',evidence=[{'source_ref':k}])
        def check():
            return _outside_scene_namesake(tgt,[row],{'1':peer},by_id,{k:blocks['EP002']['P000001']},blocks,[k])
        self.assertEqual(check(),dict(retired_person_ref='A',visual_person_ref='B',visual_look_ref='C'))
        peer['scene_id']='SC02'
        self.assertIsNone(check())
        peer['scene_id']='SC01'
        by_id['A']['definition']['usage_rules']['episode_ids'].append('EP002')
        self.assertIsNone(check())
        by_id['A']['definition']['usage_rules']['episode_ids'].pop()
        by_id['C']['parent_asset_id']='A'
        self.assertIsNone(check())
