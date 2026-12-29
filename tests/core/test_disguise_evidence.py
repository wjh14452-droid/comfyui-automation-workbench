import unittest
from backend.catalog_wardrobe import check_wardrobe
from backend.catalog_task_contract import CatalogValidationError

class ScopedDisguiseTests(unittest.TestCase):
    def submit(self,text,kind='action',owner='Evan',design='假扮另一人时的乔装礼衣'):
        actor={'asset_id':'CHR_A','asset_type':'CHARACTER','name':owner,
               'definition':dict(source_name=owner,role_tier='LEAD',visual_reference_required=True)}
        first=dict(asset_type='LOOK',asset_id='LOOK_A',name='日常装',parent_asset_id='CHR_A',
                   definition=dict(look_slot='LOOK_A',wardrobe_base='日常短上衣',usage_rules={}),evidence=['EP001:P000001'])
        addition=dict(asset_type='LOOK',asset_id='LOOK_B',name=design,parent_asset_id='CHR_A',
                      definition=dict(look_slot='SOURCE_SCENE',wardrobe_base=design,usage_rules={}),evidence=['EP001:P000002'])
        src={'episode_id':'EP001','draft':{'blocks':[dict(kind='scene',id='P000001',text='1-1 走廊 日 内'),
                                         dict(kind=kind,id='P000002',text=text)]}}
        check_wardrobe([actor,first],[actor,first,addition],[src],scene_repair=True)
        self.assertEqual(addition['parent_asset_id'],'CHR_A')
        self.assertEqual(addition['definition']['look_slot'],'SOURCE_SCENE')

    def test_own_disguise_explicit_in_action(self):
        for text in ['▲假扮Mira的Evan推门进入。','▲走廊一片安静。乔装成医生的Evan抬头。',
                     '▲Evan易容成守卫，走进门内。','▲Evan, disguised as Mira, enters the room.']:
            with self.subTest(text=text):self.submit(text)
        self.submit('▲假扮侍女的阿月推门进来。',owner='阿月')

    def test_witness_imitation_or_discussion_not_sufficient(self):
        for text in ['▲假扮Evan的Mira冲进来。','▲Evan看见假扮医生的Mira。','▲Evan没有假扮医生。',
                     '▲他以为Evan假扮医生。','▲Evan计划假扮Mira。','▲假扮Mira的Evans进门。','▲Evan的衣衫凌乱。']:
            with self.subTest(text=text),self.assertRaises(CatalogValidationError):self.submit(text)
        with self.assertRaises(CatalogValidationError):self.submit('Evan假扮Mira。',kind='dialogue')
        with self.assertRaises(CatalogValidationError):self.submit('▲假扮Mira的Evan推门进入。',design='另一套日常装')
