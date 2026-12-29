import copy
import json
import unittest

from backend.catalog_contract import scope_schema,SCOPE_FIELDS,authorized_location_update_schema
from backend.catalog_update_slots import outgoing,canonical,decode,VERSION,LoopDetector
from backend.catalog_wire_audit import audit


class CatalogSlotTests(unittest.TestCase):
    def setUp(self):
        item=scope_schema(*SCOPE_FIELDS,compact=True)
        item['properties']['asset_id']['enum']=['CHR_001']
        updates={'type':'array','items':{'anyOf':[item,authorized_location_update_schema(
            {'LOC_001':['EP001:P000002'],'LOC_003':['EP003:P000001']})['items']]}}
        fields={'existing_updates':updates,'new_assets':{'type':'array','items':{'type':'object'}}}
        root={'type':'object','properties':fields,'required':['new_assets','existing_updates'],'additionalProperties':False}
        self.q={'catalog_update_slots':VERSION,'payload':{'writable_existing_asset_ids':['CHR_001','LOC_003','LOC_001']},
            'response_format':{'type':'json_schema','json_schema':{'name':'r52_catalog_compact_v2','strict':True,'schema':root}},
            'system':'必须包含new_assets和existing_updates两个数组。没有旧资产更新时existing_updates可以为空。'}
        self.w=outgoing(self.q)
        self.reply={'new_assets':[],'updates_by_id':{'CHR_001':None,'LOC_001':{'source_evidence_ids':['EP001:P000002']},'LOC_003':None}}

    def test_transport_preserves_ownership_and_does_not_mutate_the_frozen_request(self):
        original=copy.deepcopy(self.q)
        wire=outgoing(self.q)
        self.assertNotIn('existing_updates',wire['system'])
        self.assertNotIn('两个数组',wire['system'])
        self.assertEqual(self.q,original)
        content=json.dumps(self.reply)
        self.assertEqual(audit(wire['response_format'],content)['status'],'matches')
        self.assertEqual(json.loads(canonical(wire,content)),{'new_assets':[],'existing_updates':[
            {'asset_id':'LOC_001','source_evidence_ids':['EP001:P000002']}]})
        self.assertEqual(canonical(wire,content[:-3]),content[:-3])
        self.reply['updates_by_id']['LOC_001']['source_evidence_ids']=['EP003:P000001']
        self.assertEqual(audit(wire['response_format'],json.dumps(self.reply))['status'],'shape_mismatch')

    def test_slots_unknown_missing_and_renamed_are_never_remapped(self):
        for change in ({'CHR_001':{'asset_id':'LOC_001'}},{'LOC_001':None},{'CHR_001':None,'A':None}):
            with self.assertRaises(ValueError):decode({'new_assets':[],'updates_by_id':change},['CHR_001'])
        self.q.pop('catalog_update_slots')
        self.assertIs(outgoing(self.q),self.q)

    def test_only_repeat_of_the_same_id_and_evidence_can_trip_the_guard(self):
        def detected(text):
            detector=LoopDetector()
            return any(detector.feed(text[index:index+56]) for index in range(0,len(text),56))
        template='{"asset_id":"LOC_%03d","source_evidence_ids":["EP001:P000002"]}'
        self.assertFalse(detected(','.join(template%i for i in range(52))))
        self.assertTrue(detected(','.join(template%2 for _ in range(52))))
        self.assertTrue(detected('"LOC_001":{"source_evidence_ids":["EP001:P000002"]},'*50))
        self.assertFalse(detected('{"source_evidence_ids":["EP001:P000002"]},'*60))
