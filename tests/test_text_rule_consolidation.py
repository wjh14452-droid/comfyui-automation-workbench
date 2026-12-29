"""Contracts shared by the planner, automatic review and on-demand drafts."""
import unittest
from types import SimpleNamespace

from backend import input_budget as budget
from backend.planning_batches import next_batch
from backend.source_draft import lines
from backend.source_review import COMPACT_REVIEW_CONTRACT, validate_review
from backend.text_rules import arrange_instruction


def request(count):
    return {"system": "原稿", "payload": {"lines": ["a" * 54] * count},
            "response_format": {"type": "json_object"}}


class TextConsolidationTests(unittest.TestCase):
    def test_only_wire_fields_consume_budget(self):
        for capacity in ({}, {"context_tokens": 2048}):
            small = request(4)
            large = dict(small, source_span_prefix=["存档"] * 1000)
            self.assertEqual(budget.request_cost(large, capacity), budget.input_cost(small, capacity))

    def test_capacity_follows_active_interface(self):
        registry = {"active_id": "a", "items": {"a": {"capacity": {"input_tokens": 200}}}}
        store = SimpleNamespace(state={"workbench": {"text_interfaces": registry}})
        self.assertEqual(budget.active_capacity(store), {"input_tokens": 200})
        registry["active_id"] = "b"
        self.assertEqual(budget.active_capacity(store), {})
        self.assertEqual(budget.active_capacity(None), {})

    def test_every_prefix_boundary_and_nonzero_cursor(self):
        for start in (0, 4):
            for end in range(start, start + 23):
                for boundary in range(start, end + 1):
                    self.assertEqual(budget.prefix_end(start, end, lambda n: n <= boundary), boundary)

    def test_no_rebuilding_accepted_prefix(self):
        for limit in (0, 1, 12, 23, 24):
            cap = {"input_tokens": 100}
            cap["input_tokens"] = budget.request_cost(request(limit), cap)
            built = {}

            def make(stop):
                self.assertNotIn(stop, built)
                built[stop] = request(stop - 4)
                return built[stop]

            if not limit:
                with self.assertRaisesRegex(ValueError, "超限"):
                    budget.fit_request(make, 4, 28, cap, "超限")
            else:
                chosen = budget.fit_request(make, 4, 28, cap, "超限", try_full=limit == 24)
                self.assertIs(chosen, built[4 + limit])
                if limit != 24:
                    self.assertNotIn(28, built)

    def test_catalog_ceiling_and_single_item_overflow(self):
        rows = list(range(9))
        self.assertEqual(next_batch(rows, 3, {}, lambda _: self.fail("未知容量")), rows[:3])
        with self.assertRaises(ValueError):
            next_batch(rows, 1, {"input_tokens": 1}, lambda batch: request(len(batch)))

    def test_compact_and_historical_receipts_keep_distinct_scope(self):
        text = "第1集\n甲：好。\n乙：走。"
        batch = lines(text)
        issue = {"source_line_id": batch[1]["id"], "type": "missing_dialogue", "related_line_id": None}
        receipt = {"review_end_id": batch[2]["id"], "issues": [issue, issue]}
        old = {"source_lines": batch}
        self.assertEqual(validate_review(receipt, {"payload": old}, text), [issue])
        compact = dict(old, contract=COMPACT_REVIEW_CONTRACT, review_line_ids=[batch[2]["id"]])
        with self.assertRaises(ValueError):
            validate_review(receipt, {"payload": compact}, text)
        compact["review_line_ids"].insert(0, batch[1]["id"])
        self.assertEqual(validate_review(receipt, {"payload": compact}, text), [issue])

    def test_final_instruction_tracks_shape_not_editable_template(self):
        for lang in ("zh", "en"):
            for paired, audited in ((False, False), (True, False), (True, True)):
                final = arrange_instruction(lang, paired, audited, for_request=True)
                self.assertNotIn("范围可选字段", final)
                self.assertEqual("每个范围必须返回dialogue_refs" in final, audited)
                self.assertEqual("数组形式仍保持三项" in final, paired)
                self.assertEqual(final.count("对象形式的line_splits须同时提供"), 1)
                self.assertNotIn("对象形式的line_splits须同时提供", arrange_instruction(lang, paired, audited))
