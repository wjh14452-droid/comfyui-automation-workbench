import copy
import unittest

from backend import native
from backend.catalog_evidence import normalize_catalog_evidence
from backend.catalog_repair import _refresh_location_obligations
from backend.planning import normalize_relationship_entries
from backend.planning_batches import _continued_group_evidence
from backend.source_content import catalog_gaps


def source(blocks):
    return {'episode_id':'EP001', 'locked_version':1, 'draft':{'blocks':blocks}}


def person(aid, name):
    return {'asset_id':aid,'asset_type':'CHARACTER','definition':{'source_name':name}}


class AssetReceiptAcceptanceTests(unittest.TestCase):
    def test_scope_evidence_is_canonical_idempotent_and_preserves_original(self):
        draft=source([{'id':'P000001','kind':'scene','location':'主卧（内）','text':'主卧（内）'}])
        row={'asset_id':'LOC_1', 'asset_type':'LOCATION','name':'主卧','definition':{'source_name':'主卧'},
             'usage_rules':{'episode_ids':['EP001'],'evidence_paragraph_ids':['EP001:P1'],'custom':'retained'}}
        receipt={'new_assets':[row],'existing_updates':[]}
        before=copy.deepcopy(receipt)
        fixed,audit,invalid=normalize_catalog_evidence(receipt,[draft])
        self.assertEqual(receipt,before)
        self.assertEqual(fixed['new_assets'][0]['usage_rules'],{'custom':'retained'})
        self.assertEqual(fixed['new_assets'][0]['definition']['usage_rules']['evidence_paragraph_ids'],['EP001:P000001'])
        self.assertEqual(invalid,[])
        self.assertTrue(audit)
        self.assertEqual(normalize_catalog_evidence(fixed,[draft]),(fixed,[],[]))
        gaps=[{'code':'MISSING_LOCATION_SCOPE','source_name':'主卧（内）','source_evidence_ids':['EP001:P000001','EP099:P2'],'episode_ids':['EP001','EP099']}]
        outstanding=_refresh_location_obligations(gaps,fixed,[],[draft])
        self.assertEqual(outstanding[0]['source_evidence_ids'],['EP099:P2'])
        self.assertFalse(catalog_gaps(fixed['new_assets'],[draft]))

    def test_explicit_conflicts_and_foreign_evidence_still_reported(self):
        draft=source([{'id':'P01','kind':'action','text':'起身'}])
        asset={'asset_id':'LOC1','definition':{'usage_rules':{'episode_ids':['EP001']}},
               'usage_rules':{'episode_ids':['EP002']}}
        for inner,outer in (({'episode_ids':['EP001']},{'episode_ids':['EP002']}),
                            ({},{'episode_ids':['EP002']}),({},{'episode_ids':'EP001'})):
            with self.subTest(inner=inner,outer=outer),self.assertRaises(ValueError):
                normalize_catalog_evidence({'new_assets':[{**asset,'definition':{'usage_rules':inner},'usage_rules':outer}]},[draft])
        asset['usage_rules']={'evidence_paragraph_ids':['EP999:P1']}
        _,_,errors=normalize_catalog_evidence({'new_assets':[asset]},[draft])
        self.assertEqual(errors[0]['original'],'EP999:P1')

    def test_redundant_mention_retains_one_source_confirmed_visible_identity(self):
        catalog=[person('CHR1','甲乙')]
        draft=source([{'id':'P01','kind':'context','text':'人物：甲乙、丙丁'}])
        visible={'person_ref':'CHR1','presence_type':'visible','presence_rule':'站起。','look_refs':['LOOK1'],'location_refs':['LOC1']}
        mention={**visible,'presence_type':'mentioned','presence_rule':'','look_refs':[]}
        def reconcile(rows, owners=catalog):
            sc={'scene_id':'S1','source_end_id':'P01','people':rows}
            data={'episodes':{'EP001':{'scenes':[sc],'unresolved':[]}}}
            return normalize_relationship_entries(data,sources=[draft],catalog=owners)
        for rows in ([mention,visible],[visible,mention]):
            result,proof=reconcile(rows)
            self.assertEqual(result['episodes']['EP001']['scenes'][0]['people'],[visible])
            self.assertEqual(proof[-1]['source_evidence_ids'],['P01'])
        for other in ({**mention,'presence_rule':'整场没有出现。'},{**mention,'presence_type':'offscreen'},
                      {**mention,'location_refs':['LOC2']},{**mention,'look_refs':['OTHER']}):
            with self.subTest(other=other),self.assertRaises(ValueError):
                reconcile([other,visible])
        with self.assertRaises(ValueError):
            reconcile([mention,visible],catalog+[person('CHR2','甲乙')])
        draft['draft']['blocks'][0].update(kind='dialogue',text='丙丁：我想起甲乙了。')
        with self.assertRaises(ValueError):reconcile([mention,visible])

    def test_group_shorthand_requires_same_leader_space_and_anchored_action(self):
        full='八名身材魁梧的金发保镖'
        cat=[person('C1','艾登'),person('C2','亚瑟')]
        def scene(pid):
            return {'scene_id':'S'+pid,'source_paragraph_ids':[pid],'location_refs':['L'],'time_layer':'PRESENT',
                    'people':[{'person_ref':'C1','presence_type':'visible'}]}
        s1,mid,s2=[scene(p) for p in ('P1','P2','P3')]
        sc={s['scene_id']:s for s in (s1,mid,s2)}
        blocks={'P1':{'kind':'action','text':'艾登带着'+full+'闯进了房间。'},
                'P2':{'kind':'action','text':'窗帘摆动。'},
                'P3':{'kind':'action','text':'艾登带着保镖逃出办公室。'}}
        hint={'kind':'MISSING_GROUP','target_ref':full,'source_evidence_ids':['P1','P3']}
        def match():return _continued_group_evidence('EP001',s2,sc,hint,blocks,cat)
        blocks['P1']['text']='艾登带着'+full+'走进房间。'
        self.assertEqual(match()['source_evidence_ids'],['P1','P3'])
        for text in ('亚瑟带着保镖逃出办公室。','艾登带着保镖犬走出办公室。','艾登没有带着保镖走。','艾登带着另一队保镖离开。'):
            blocks['P3']['text']=text
            self.assertIsNone(match(),text)
        blocks['P3']['text']='艾登领着保镖走。'
        blocks['P2']['text']='另一队保镖进门。'
        self.assertIsNone(match())
        blocks['P2']['text']='窗帘摆动。'
        mid['location_refs']=['OTHER']
        self.assertIsNone(match())
        mid['location_refs']=['L']
        hint['source_evidence_ids']=['P3']
        self.assertIsNone(match())
