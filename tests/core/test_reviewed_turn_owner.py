import copy
import unittest

from backend import native, source_content
source_speaker_bindings=source_content.source_speaker_bindings


class ReviewedTurns(unittest.TestCase):
    def setUp(self):
        self.sources=[{'episode_id':'EP001','locked_version':'v1','draft':{'blocks':[
            {'id':'P000001','kind':'scene','text':'1-1 病房 日 内'},
            {'id':'P000002','kind':'action','text':'医生和另一名医生站在床前。'},
            {'id':'P000003','kind':'dialogue','speaker':'医生','text':'医生：醒了吗？'},
            {'id':'P000004','kind':'dialogue','speaker':'医生','text':'医生：请坐。'},
        ]}}]
        self.catalog=[{'asset_id':aid,'asset_type':'CHARACTER','name':name,
                       'definition':{'source_name':name,'aliases':['医生']},
                       'evidence':['EP001:P000002']} for aid,name in [('CHR_001','医生'),('CHR_002','另一名医生')]]
        self.decision={'episode_id':'EP001','scene_id':'S1','source_version':'v1',
            'kind':'MISSING_CHARACTER','outcome':'reuse','target_ref':'医生','asset_ids':['CHR_002'],
            'target_source_evidence_ids':['EP001:P000004'],'evidence':[{'source_ref':'EP001:P000004'}]}

    def bind(self,*rows):
        scene={'scene_id':'S1','source_paragraph_ids':[b['id'] for b in self.sources[0]['draft']['blocks']],
               'people':[{'person_ref':a['asset_id'],'presence_type':'visible','look_refs':['LOOK_'+a['asset_id']]}
                         for a in self.catalog]}
        entry={'unresolved':[],'scenes':[scene]}
        context={'episodes':[{'episode_id':'EP001','verified_gap_results':list(rows)}]}
        source_speaker_bindings({'episodes':{'EP001':entry}},self.sources,self.catalog,verified_context=context)
        pins={pid:row['asset_ids'] for row in scene.get('catalog_review_bindings',[]) for pid in row['source_paragraph_ids']}
        return pins,[h['source_evidence_ids'][0] for h in entry['unresolved']]

    def test_same_label_needs_previous_spoken_proof(self):
        self.assertEqual(self.bind(),({},['P000003','P000004']))
        self.catalog[0]['evidence'].append('EP001:P000003')
        self.assertEqual(self.bind(),({'P000003':['CHR_001'],'P000004':['CHR_001']},[]))
        self.assertEqual(self.bind(self.decision),({'P000003':['CHR_001'],'P000004':['CHR_002']},[]))
        self.catalog[1]['evidence'].append('EP001:P000003')
        self.assertIn('P000004',self.bind()[1])

    def test_verified_is_scoped_and_does_not_override_exact_identity(self):
        self.assertEqual(self.bind(self.decision),({'P000004':['CHR_002']},['P000003']))
        self.catalog[0]['evidence'].append('EP001:P000004')
        self.assertEqual(self.bind(self.decision)[0]['P000004'],['CHR_001'])

    def test_unrelated_or_stale_review_does_not_pick_a_namesake(self):
        for key,value in [('scene_id','S2'),('episode_id','EP002'),('source_version','v0'),
                          ('target_ref','护士'),('target_source_evidence_ids',['EP001:P000003']),
                          ('asset_ids',['CHR_999']),('outcome','not_required'),('kind','MISSING_LOOK'),
                          ('evidence',[{'source_ref':'EP002:P000004'}])]:
            with self.subTest(field=key):
                self.assertIn('P000004',self.bind({**self.decision,key:value})[1])
        other=copy.deepcopy(self.decision)
        other['asset_ids']=['CHR_001']
        self.assertIn('P000004',self.bind(other,self.decision)[1])
