import json
import unittest
from unittest.mock import patch

from backend.catalog_continuation import (
    BATCH_POLICY, batch_limit, can_reuse, eligible, observed_batch_limit,
)
from backend.planning_batches import catalog_request


class CatalogBudgetTests(unittest.TestCase):
    def test_optional_background_cost_uses_the_final_request_and_exact_threshold(self):
        from backend.catalog_scope_evidence import location_scope_targets
        from backend.input_budget import input_cost

        sources = [{'episode_id': 'EP001', 'draft': {'blocks': [
            {'id': 'P1', 'kind': 'scene', 'text': '1-1 走廊 日 内'},
            {'id': 'P2', 'kind': 'dialogue', 'speaker': '甲', 'text': '甲：请进。'}]}}]
        background = [{'episode_id': 'EP002', 'draft': {'blocks': [
            {'id': 'P1', 'kind': 'action', 'speaker': '', 'text': '门外飘起了雪。❄️', 'uncertain': False}]}}]
        retained = [{'asset_id': 'L1', 'asset_type': 'LOCATION', 'name': '别院', 'definition': {}}]
        for catalog in ([], retained, [*retained,{'asset_id':'C1','asset_type':'CHARACTER','name':'母亲','definition':{}}]):
            with self.subTest(existing_count=len(catalog)):
                args = sources, catalog, '人物简表'
                base = catalog_request(*args)
                full = catalog_request(*args, background)
                cost = input_cost(full, {'input_tokens': 1})
                for limit, expected in ((cost - 1, base), (cost, full), (cost + 1, full)):
                    with patch('backend.catalog_scope_evidence.location_scope_targets',
                               wraps=location_scope_targets) as build:
                        actual = catalog_request(*args, background,
                                                 context_capacity={'input_tokens': limit})
                        build.assert_called_once()
                    self.assertEqual(json.dumps(actual, ensure_ascii=False), json.dumps(expected, ensure_ascii=False))

    def test_default_ceiling_and_smaller_configured_limits(self):
        sources=[{'episode_id':f'EP{i:03d}'} for i in range(1,46)]
        self.assertEqual(batch_limit(sources,{},split=True),8)
        self.assertEqual(batch_limit(sources,{},requested=12),8)
        self.assertEqual(batch_limit(sources,{},requested=6),6)
        self.assertEqual(batch_limit(sources,{'output_tokens':8000}),4)
        self.assertEqual(batch_limit(sources[:5],{},split=True),3)

    def test_actual_output_reduces_only_following_batches(self):
        job={'batch_episode_ids':list(range(8)),'raw':'a'*64000,
             'usage':{'output_tokens':14000}}
        self.assertEqual(observed_batch_limit(job,{},8),6)
        self.assertEqual(observed_batch_limit(job,{'output_tokens':10000},8),4)
        self.assertEqual(observed_batch_limit({**job,'raw':'short','usage':{}},{},3),3)

    def test_fresh_catalog_reuses_only_its_new_receipts(self):
        flow={'fresh_plan_no_failed_reuse':True}
        job={'kind':'plan_catalog','status':'UNKNOWN','send_state':'TERMINAL','raw':'{"new_assets":[',
             'request':{'catalog_wire_contract':'wire'},
             'artifacts':{'diagnostic':{'category':'incomplete_stream','request_sent':True,'http_status':200}}}
        self.assertTrue(eligible(job))
        self.assertFalse(can_reuse(flow,job))
        job['request']['catalog_batch_policy']=BATCH_POLICY
        self.assertTrue(can_reuse(flow,job))
        job['request']['catalog_patch_contract']='not an initial catalog'
        self.assertFalse(eligible(job))

    def test_request_compacts_design_but_preserves_scope_and_costume_policy(self):
        entry={'episode_id':'EP001','draft':{'blocks':[]}}
        req=catalog_request([entry],[])
        self.assertEqual(req['catalog_batch_policy'],BATCH_POLICY)
        self.assertIn('说明通常一句即可',req['system'])
        self.assertIn('包括重要配角',req['system'])
        self.assertIn('成年男女主的前中后服装与特殊装由独立的全剧服装阶段处理',req['system'])
        self.assertNotIn('SPECIAL_HOSPITAL',req['system'])
        self.assertIn('简写保留必要资产、归属和完整适用范围',req['system'])
        self.assertEqual(req['payload']['zz_catalog_contract']['target_episode_ids'],['EP001'])


if __name__=='__main__':
    unittest.main()
