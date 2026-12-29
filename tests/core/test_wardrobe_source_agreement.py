"""Contract checks using only frozen source text and independent model rows."""
import unittest
from copy import deepcopy

from backend.catalog_wardrobe import (check_wardrobe, _event_scenes, _event_options,
    _accept_event_reviews)
from backend.catalog_task_contract import CatalogValidationError
from backend.missing_look import _source_blocks
from backend.outfit_policy import special
from backend.wardrobe_evidence import bridge_event_evidence, wearing


def person(key,name):
    return dict(asset_id=key,asset_type='CHARACTER',name=name,
                definition=dict(source_name=name,role_tier='LEAD',visual_reference_required=True))


def look(key,owner,slot,design,refs):
    return dict(asset_type='LOOK',asset_id=key,parent_asset_id=owner,name=design,
                definition=dict(look_slot=slot,wardrobe_base=design,usage_rules={}),evidence=refs)


def ep(n,*rows):
    blocks=[]
    for i,(kind,text) in enumerate(rows,1):
        blocks.append(dict(id='P%06d'%i,kind=kind,text=text,
                           speaker=text.split('：')[0] if kind=='dialogue' else ''))
    return dict(episode_id='EP%03d'%n,locked_version='v'+str(n),draft=dict(blocks=blocks))


def source(n,text):
    return ep(n,('scene',f'{n}-1 卧室 夜 内'),('action',text))


class ScriptWardrobeContractTests(unittest.TestCase):
    def setUp(self):
        self.hero=person('CHR_101','林浩')
        self.lead=person('CHR_102','陈宁')
        self.base=look('LOOK_A','CHR_102','LOOK_A','浅蓝短裙',['EP001:P000002'])
        self.people=[self.hero,self.lead]

    def test_explicit_daily_design_is_independent_of_a_later_trigger(self):
        for note in ('下一场换婚纱','婚礼已结束','没有穿婚纱','另一个人穿病号服','after the banquet'):
            a=look('LOOK_NEW','CHR_102','DAILY_MIDDLE','暗红长裙',['EP001:P000002'])
            a['definition']['usage_rules']['special_trigger']=note
            self.assertFalse(special(a),note)
            a['definition']['wardrobe_base']='白色婚纱'
            self.assertTrue(special(a))
        self.base['definition']['usage_rules']['special_trigger']='婚礼'
        self.assertTrue(special(self.base))

    def test_wearer_not_actor_and_same_cue_for_reserved_and_scoped_slots(self):
        for action in ('陈宁上前，紧紧揪住他胸前的病号服。','陈宁攥住林浩胸前的病号服。'):
            docs=[ep(1,('scene','1-1 病房 夜 内'),('context','人物：陈宁、林浩'),
                     ('action','林浩坐起。'),('dialogue','林浩：怎么了？'),('action',action))]
            cues,_=_event_scenes(docs)
            options=_event_options(cues,_source_blocks(docs),self.people)
            self.assertIn('SPECIAL_HOSPITAL',options['CHR_101'])
            self.assertNotIn('SPECIAL_HOSPITAL',options.get('CHR_102',{}))
            prior=[*self.people,look('LOOK_B','CHR_101','LOOK_A','黑色毛衣',['EP001:P000003'])]
            for slot in ('SPECIAL_HOSPITAL','SOURCE_SCENE'):
                gown=look('LOOK_GOWN','CHR_101',slot,'住院病号服',['EP001:P000005'])
                check_wardrobe(prior,[*prior,gown],docs,scene_repair=True)

    def test_holding_or_mention_does_not_establish_wear(self):
        for action in ('林浩拿着脱下的病号服。','陈宁揪住他的衣领。','她扯住林浩的手。',
                       '她把病号服放在凳子上。','She carries a hospital gown.'):
            self.assertFalse(wearing(action),action)
        self.assertTrue(wearing('She clutches the collar of his hospital gown.'))
        self.assertFalse(_event_scenes([source(1,'陈宁揪住林浩的衣领。')])[0])

    def test_two_cuts_same_category_in_either_order(self):
        docs=[source(1,'陈宁穿着一袭真丝睡衣，睡衣后背开叉。'),
              source(2,'陈宁穿着一身宽松的香槟色真丝睡衣。')]
        a=look('LOOK_1','CHR_102','SPECIAL_SLEEPWEAR','开背睡衣',['EP001:P000002'])
        b=look('LOOK_2','CHR_102','SOURCE_SCENE','宽松睡衣',['EP002:P000002'])
        prior=[self.lead,self.base]
        opts=_event_options(_event_scenes(docs)[0],_source_blocks(docs),self.people)
        self.assertEqual(set(opts['CHR_102']),{'SPECIAL_SLEEPWEAR','SOURCE_SCENE'})
        for items in ([a,b],[b,a]):
            check_wardrobe(prior,[*prior,*deepcopy(items)],docs,scene_repair=True)
        for action in ('陈宁仍穿着那件开背睡衣。','陈宁穿着真丝睡衣。','陈宁穿着一件开背睡衣。'):
            with self.assertRaisesRegex(CatalogValidationError,'同类服装'):
                check_wardrobe(prior,[*prior,a,b],[docs[0],source(2,action)],scene_repair=True)

    def test_intervening_scene_must_have_two_direct_anchors_same_time_and_visible_owner(self):
        previous=ep(1,('scene','1-1 宴会厅 夜 内'),('action','陈宁穿着黑色礼服走到人群前。'))
        for heading,action,ok in [
            ('2-1 宴会厅 夜 内','陈宁垂手站在林浩身后。',True),
            ('2-1 宴会厅 夜 内','陈宁换上白色西装。',False),
            ('2-1 宴会厅 日 内','陈宁仍站在大门边。',False),
            ('2-1 宴会厅 夜 内','林浩走进大厅。',False),
            ('2-1 另一栋别墅 夜 内','陈宁走到大厅门口。',False),
            ('2-1 宴会厅 夜 内','次日，陈宁站在门口。',False)]:
            docs=[previous,ep(2,('scene',heading),('action',action),('dialogue','林浩：陈宁呢？'),
                              ('scene','2-2 走廊 夜 内'),('action','陈宁的裙摆被扯住。'))]
            blocks=_source_blocks(docs);_,mapping=_event_scenes(docs)
            item=look('LOOK_1','CHR_102','SOURCE_SCENE','礼服',['EP001:P000002','EP002:P000005'])
            reviews=[dict(scene_ref=key,look_refs=['LOOK_1'],note='同一晚') for key in dict.fromkeys(mapping.values())]
            req={'payload':{'event_scene_candidates':reviews,'existing_event_looks':[]}}
            self.assertFalse(bridge_event_evidence([item],reviews[:2],self.people,blocks,mapping))
            changes=bridge_event_evidence([item],reviews,self.people,blocks,mapping)
            self.assertEqual(bool(changes),ok,(heading,action))
            args=(req,reviews,docs,{'LOOK_1':item},{'LOOK_1'})
            if ok:
                self.assertEqual(changes[0]['source_ref'],'EP002:P000002')
                self.assertEqual(_accept_event_reviews(*args),reviews)
                self.assertFalse(bridge_event_evidence([item],reviews,self.people,blocks,mapping))
            else:
                with self.assertRaises(CatalogValidationError) as caught:_accept_event_reviews(*args)
                issue=caught.exception.issues[0]
                self.assertEqual((issue['scene_ref'],issue['asset_id']),('EP002:P000001','LOOK_1'))

