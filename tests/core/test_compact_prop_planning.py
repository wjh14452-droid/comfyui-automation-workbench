"""Contracts for sparse evidence, including receipt replay and mixed staged batches."""
import copy
import unittest
from jsonschema import Draft202012Validator
from backend.engine import Engine
from backend import flow_planning as planning
from backend.prop_ranking_input import SPARSE_FACTS, ranking_evidence


class CompactProps(unittest.TestCase):
    def setUp(self):
        self.engine = Engine.__new__(Engine)
        self.engine.store = None
        self.p = {
            'assets': [{'asset_id':'PROP_%03d'%n, 'name':'金杯%d'%n,
                        'asset_type':'PROP', 'description':'酒器',
                        'definition':{'source_name':'杯子', 'aliases':['金酒杯'],
                                      'description':'image-only', 'setting_context':{'x':1}}}
                       for n in range(1, 13)],
            'episodes':[{'id':'EP001','text':'第1集\n甲：拿起杯子。\n'},
                        {'id':'EP002','text':'第2集\n甲：酒洒了。\n'}]}
        self.ids = ['EP001','EP002']
        self.r = self.engine.request_for(self.p,'plan_prop_evidence',batch_episode_ids=self.ids)
        self.j = {'kind':'plan_prop_evidence','id':'test','request':self.r,'batch_episode_ids':self.ids}
        self.row = {'asset_id':'PROP_001','facts':'EP001 碰掉金杯'}
        self.good = {'checked_episode_ids':self.ids.copy(),'no_other_evidence':True,'facts':[self.row]}

    def parse(self, obj, partial=False):
        return planning.parse(self.engine,self.j,obj,1,False,partial)

    def test_scope_and_aliases_compact_without_mutating_source(self):
        payload=self.r['payload']
        self.assertEqual(payload['evidence_mode'],SPARSE_FACTS)
        self.assertEqual([x['confirmed_text'] for x in payload['confirmed_sources']],
                         [x['text'] for x in self.p['episodes']])
        self.assertEqual(len(payload['candidates']),12)
        self.assertNotIn('definition',payload['candidates'][0])
        self.assertEqual(payload['candidates'][0]['aliases'],['杯子','金酒杯'])
        self.assertIn('setting_context',self.p['assets'][0]['definition'])

    def test_full_ack_expands_locally_and_ranks_only_evidence(self):
        schema=self.r['response_format']['json_schema']['schema']
        Draft202012Validator(schema).validate(self.good)
        result=self.parse(self.good)
        self.assertEqual(len(result['facts']),12)
        planning.publish(self.engine,self.p,self.j,result)
        self.assertTrue(self.j['evidence_coverage']['complete'])
        self.assertNotIn('pending',self.p['prop_evidence_staging'])
        final=self.engine.request_for(self.p,'plan_props')['payload']
        self.assertEqual(final['source_evidence'],[{'episode_ids':self.ids,'facts':[self.row]}])
        self.assertEqual(len(final['candidates']),12)

    def test_missing_coverage_never_silently_closes_a_batch(self):
        for override in ({'checked_episode_ids':['EP001']},{'checked_episode_ids':['EP001','EP001']},
                         {'no_other_evidence':False},{'facts':[self.row,self.row]},
                         {'facts':[dict(self.row,asset_id='bad')]},{'facts':[{}]},{'facts':None}):
            with self.assertRaises(ValueError):
                self.parse(dict(self.good,**override),True)
        with self.assertRaises(ValueError):
            self.parse({'facts':[]})
        self.assertEqual(len(self.parse(dict(self.good,facts=[]))['facts']),12)

    def test_unlisted_direct_reference_survives_in_confirmed_text(self):
        self.p['assets'][3]['evidence']=['EP001:P000002']
        planning.publish(self.engine,self.p,self.j,self.parse(self.good))
        raw=self.engine.request_for(self.p,'plan_props')['payload']['catalog_source_quotes']
        self.assertEqual(raw,[['EP001:P000002',['PROP_004'],'甲：拿起杯子。']])

    def test_legacy_receipt_and_partial_keep_original_contract(self):
        self.j['request']=copy.deepcopy(self.r)
        self.j['request']['payload'].pop('evidence_mode')
        with self.assertRaises(ValueError):
            self.parse({'facts':[self.row]})
        partial=self.parse({'facts':[self.row]},True)
        self.assertEqual(len(partial['evidence_coverage']['missing_asset_ids']),11)
        self.assertEqual(partial['facts'],[self.row])

    def test_only_bare_placeholders_are_removed(self):
        values=['本批无证据','本批无证据。','本批无证据；仅口述，未出镜。','EP002 开门']
        before=[{'episode_ids':self.ids,'facts':[dict(self.row,facts=x)for x in values]}]
        after=ranking_evidence(before)
        self.assertEqual([x['facts'] for x in after[0]['facts']],values[2:])
        self.assertEqual(len(before[0]['facts']),4)
