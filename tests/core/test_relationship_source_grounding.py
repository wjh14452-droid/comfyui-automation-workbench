import unittest

from backend import native  # Initialize the workbench's vendored import path.
from backend.relationship_look_continuity import apply as carry_looks
from backend.source_content import bind_source_places, relationship_space_evidence


def source(*rows):
    return {'episode_id':'EP001','draft':{'blocks':[
        {'id':f'P{i:06d}','kind':kind,'text':text} for i,(kind,text) in enumerate(rows,1)]}}


def location(aid, name, mode=None, evidence=()):
    return {'asset_id':aid,'asset_type':'LOCATION','name':name,'evidence':list(evidence),
            'definition':{'source_name':name,'source_space_mode':mode}}


def scene(sid, paragraphs, location_refs, places, *, layer='PRESENT', people=(), evidence=()):
    return {'scene_id':sid,'source_paragraph_ids':paragraphs,'location_refs':location_refs,
            'time_layer':layer,'place':places,'people':list(people),'location_evidence':list(evidence)}


def actor(person, look, locations=()):
    return {'person_ref':person,'look_refs':[look],'location_refs':list(locations),'presence_type':'visible'}


class RelationshipSourceGroundingTests(unittest.TestCase):
    def test_window_is_a_child_space_and_looking_toward_it_is_not(self):
        src=source(('scene','1-1 林家后院 日 外'),('action','△镜头从院子往上摇。'),
                   ('action','△二楼的雕花木窗半开着。'),('action','△林婉站在窗前。她转身拉上窗帘。'))
        anchors=['P000003','P000004']
        yard=location('LOC_YARD','林家后院','外')
        lawn=location('LOC_LAWN','林家前院','外')
        window=location('LOC_WINDOW','二楼雕花木窗内','内',['EP001:P000003'])
        shot_scope=scene('S1',['P000001','P000002',*anchors],['LOC_YARD','LOC_LAWN'],'林家后院',
                         people=[actor('CHR_WAN','LOOK_WAN',['LOC_LAWN'])],
                         evidence=[{'location_ref':'LOC_LAWN','source_evidence_ids':anchors}])
        entry={'scenes':[shot_scope],'unresolved':[]}
        relationships={'episodes':{'EP001':entry}}
        bind_source_places(relationships,[src],[yard,lawn])
        self.assertEqual(shot_scope['location_refs'],['LOC_YARD'])
        self.assertEqual(entry['unresolved'][0]['target_ref'],'二楼的雕花木窗')
        bind_source_places(relationships,[src],[yard,lawn,window])
        self.assertEqual(shot_scope['location_refs'],['LOC_YARD','LOC_WINDOW'])
        self.assertEqual(shot_scope['location_evidence'],[{'location_ref':'LOC_WINDOW',
                          'source_evidence_ids':['P000004'],'source_grounded':True}])
        self.assertEqual(entry['unresolved'],[])
        outside=source(('action','△二楼的雕花木窗半开着。'),('action','△他从院子仰望窗口。'))
        self.assertEqual(relationship_space_evidence({r['id']:r for r in outside['draft']['blocks']}),[])

    def test_flashback_does_not_inherit_the_present_room(self):
        src=source(('scene','1-1 公司休息室 日 内'), ('action','△林婉看向旧围巾。'),
                   ('scene','1-2 林家村·老宅门口 日 外（三十年前）'), ('action','△林婉解下围巾。'),
                   ('scene','1-3 公司休息室 日 内'),('action','△画面切回公司休息室。'))
        modern=location('LOC_LOUNGE','公司休息室','内',['EP001:P000001','EP001:P000005'])
        past=location('LOC_HOME','老宅门口','外',['EP001:P000003'])
        flashback=scene('S2',['P000003','P000004'],['LOC_LOUNGE','LOC_HOME'],'林家村·老宅门口',
                        evidence=[{'location_ref':'LOC_LOUNGE','source_evidence_ids':['P000004']}],
                        people=[actor('CHR_WAN','LOOK_WAN',['LOC_LOUNGE'])])
        back=scene('S3',['P000005','P000006'],['LOC_LOUNGE'],'公司休息室')
        entry={'scenes':[scene('S1',['P000001','P000002'],['LOC_LOUNGE'],'公司休息室'),flashback,back],'unresolved':[]}
        bind_source_places({'episodes':{'EP001':entry}},[src],[modern,past])
        self.assertEqual(flashback['time_layer'],'FLASHBACK')
        self.assertEqual(flashback['location_refs'],['LOC_HOME'])
        self.assertEqual(flashback['people'][0]['location_refs'],['LOC_HOME'])
        self.assertEqual(back['location_refs'],['LOC_LOUNGE'])
        self.assertEqual(entry['unresolved'],[])

    def test_result_keeps_outfit_and_next_day_uses_explicit_new_clothes(self):
        src=source(('scene','1-1 林家客厅 日 内'), ('action','△林婉猛地把茶水泼向陆雪脚边的沙发。'),
                   ('scene','1-2 林家客厅 日 内'), ('action','△陆雪疼得在沙发上打滚，林婉盯着她。'),
                   ('scene','1-3 林家客厅 日 内'), ('action','△次日。陆雪换上紫色高定礼服。'))
        speakers=[{'asset_id':aid,'name':name,'asset_type':'CHARACTER','definition':{}}
                  for aid,name in [('CHR_WAN','林婉'),('CHR_XUE','陆雪')]]
        looks=[{'asset_id':aid,'name':name,'asset_type':'LOOK','parent_asset_id':parent,'definition':{}}
               for aid,name,parent in [('LOOK_ORIGINAL','庄园日常装','CHR_XUE'),('LOOK_DAILY','普通便服','CHR_XUE'),
                                       ('LOOK_PURPLE','紫色高定礼服','CHR_XUE'),('LOOK_WAN','便服','CHR_WAN')]]
        opening=scene('S1',['P000001','P000002'],['LOC_HOME'],'林家客厅',
                      people=[actor('CHR_XUE','LOOK_ORIGINAL'),actor('CHR_WAN','LOOK_WAN')])
        reaction=scene('S2',['P000003','P000004'],['LOC_HOME'],'林家客厅',
                       people=[actor('CHR_XUE','LOOK_DAILY'),actor('CHR_WAN','LOOK_WAN')])
        next_day=scene('S3',['P000005','P000006'],['LOC_HOME'],'林家客厅',people=[actor('CHR_XUE','LOOK_DAILY')])
        entry={'scenes':[opening,reaction,next_day],'unresolved':[]}
        carry_looks({'episodes':{'EP001':entry}},[src],[*speakers,*looks])
        self.assertEqual(reaction['people'][0]['look_refs'],['LOOK_ORIGINAL'])
        self.assertEqual(next_day['people'][0]['look_refs'],['LOOK_PURPLE'])


if __name__=='__main__':
    unittest.main()
