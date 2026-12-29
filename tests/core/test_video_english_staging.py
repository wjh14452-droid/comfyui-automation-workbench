import unittest

from backend.video_english_staging import apply
from backend.video_six_fields import segment_constraints


class EnglishStagingTest(unittest.TestCase):
    def test_source_actions_remain_separate_from_spoken_words(self):
        dialogue = [{'text': '船！又有船来了！', 'delivery': 'source'}]
        actions = {'2': ['女孩搀老人下船。'], '1': ['接上一集。', '渔民指向海面。']}
        wire = {'dialogue': dialogue, 'source_actions': actions}
        apply(wire, {'女孩搀老人下船。':'The girl helps the older man step ashore.',
                     '渔民指向海面。':'The lookout points out to sea.'})
        self.assertEqual(wire['dialogue'], dialogue)
        self.assertEqual(wire['source_actions'], actions)
        rules = '\n'.join(segment_constraints(wire))
        self.assertIn('All text outside those tags is silent.', rules)
        self.assertIn('The lookout points out to sea. The girl helps the older man step ashore.', rules)
        self.assertNotIn('渔民指向海面', rules)
        self.assertNotIn('接上一集', rules)

    def test_missing_or_untranslated_visually_important_text_does_not_disappear(self):
        for result in ({}, {'女孩搀老人下船。':''}, {'女孩搀老人下船。':'女孩帮老人下船。'}):
            with self.assertRaisesRegex(ValueError,'英文画面说明'):
                apply({'source_actions':{'1':['女孩搀老人下船。']}}, {'another':'Visual appearance',**result})


if __name__ == '__main__':
    unittest.main()
