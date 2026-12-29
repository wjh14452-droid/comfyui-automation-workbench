import copy
import unittest

from backend.snapshot_copy import copy_data


class SnapshotCopyTests(unittest.TestCase):
    def test_json_aliases_cycles_and_independent_calls(self):
        source = {'blocks': [{'text': '对白\n', 'flags': [True, 3, 2.5, None]}]}
        snapshot = {'first': source, 'second': source}
        source['parent'] = snapshot
        result = copy_data(snapshot)
        self.assertIs(result['first'], result['second'])
        self.assertIs(result['first']['parent'], result)
        self.assertIsNot(result['first']['blocks'][0], source['blocks'][0])
        result['first']['blocks'][0]['flags'].clear()
        self.assertEqual(copy_data(source)['blocks'][0]['flags'], [True, 3, 2.5, None])

    def test_memo_is_shared_with_custom_types_and_tuple_keys(self):
        class Wrapper:
            def __deepcopy__(self, memo):
                return copy.deepcopy(self.target, memo)

        class Rows(list):
            pass

        wrapper = Wrapper()
        rows = Rows()
        wrapper.target = {'rows': rows}
        rows.append(wrapper.target)
        snapshot = {('episode', 1): wrapper, 'source': wrapper.target, 'rows': rows}
        result = copy_data(snapshot)
        self.assertIs(result[('episode', 1)], result['source'])
        self.assertIs(result['rows'][0], result['source'])
        self.assertIs(result['rows'], result['source']['rows'])
        self.assertIsNot(result['rows'], rows)
        self.assertIs(type(result['rows']), Rows)

    def test_custom_copy_errors_are_not_suppressed(self):
        class Invalid:
            def __deepcopy__(self, memo):
                raise ValueError('snapshot invalid')

        with self.assertRaisesRegex(ValueError, 'snapshot invalid'):
            copy_data({'value': Invalid()})
