import unittest
from backend import native
from backend.relationship_look_continuity import wardrobe_cues
from backend.wardrobe_carryover import _event_links
from backend.response_schemas import relationships


class EventOutfitTest(unittest.TestCase):
    def setUp(self):
        self.cast={
            'H':{'asset_id':'H','asset_type':'CHARACTER','name':'江雪','definition':{'source_name':'江雪'}},
            'D':{'asset_id':'D','parent_asset_id':'H','asset_type':'LOOK','name':'日常','definition':{'daily_story_stage':'EARLY','look_slot':'LOOK_A'}},
            'B':{'asset_id':'B','parent_asset_id':'H','asset_type':'LOOK','name':'闪回白裙','definition':{'look_slot':'SPECIAL_BANQUET'}}}

    def test_source_must_identify_wearer(self):
        rows=[('action','▲雨夜。江雪跪在地上，白裙子沾了泥。'),('dialogue','江雪的白裙子沾了泥。'),
              ('action','▲江雪拿起白裙子递给妹妹。'),('action','▲林婷的白裙子沾了泥。')]
        source={'episode_id':'EP001','draft':{'blocks':[dict(id=str(n),kind=k,text=t) for n,(k,t) in enumerate(rows)]}}
        cues=wardrobe_cues([source],list(self.cast.values()))
        self.assertEqual([(c['paragraph_id'],c['person_ref']) for c in cues['EP001']],[('0','H')])

    def test_event_must_be_unbroken(self):
        def row(n,place,looks,note='',action=''):
            return ('EP001',dict(scene_id=str(n),time_layer='PRESENT',place=place,people=[dict(
                person_ref='H',presence_type='visible',look_refs=looks,presence_rule=note)]),
                [dict(kind='scene',text=place+' 夜 内'),dict(kind='action',text=action)])
        for middle,action,count in [('山庄酒店走廊','江雪推门。',2),('山庄酒店走廊','江雪换上日常装。',0),
                                   ('山庄酒店走廊','次日，江雪到了。',0),('另一酒店大厅','',0)]:
            with self.subTest(middle=middle,action=action):
                path=[row(1,'山庄酒店大堂',['B']),row(2,middle,['D'],action=action),
                      row(3,'山庄酒店房间',['D','B'],'沿用刚才的宴会礼服。')]
                changes=_event_links(path,self.cast,{'H':['江雪']})
                self.assertEqual(len(changes),count)
                if count:self.assertTrue(all(p[1]['people'][0]['look_refs']==['B'] for p in path))
                self.assertFalse(_event_links(path,self.cast,{'H':['江雪']}))

    def test_output_enum_matches_issued_ids_and_is_bounded(self):
        def refs(ids):
            props=relationships(['EP001','EP002'],look_ids=ids)['properties']['relationships']['properties']
            scenes=props['episodes']['properties']['EP001']['properties']['scenes']['items']
            return scenes['properties']['people']['items']['properties']['look_refs']['items']
        self.assertEqual(refs(['LOOK_CHR001_A','B','B'])['enum'],['LOOK_CHR001_A','B'])
        self.assertNotIn('enum',refs([str(i) for i in range(600)]))
