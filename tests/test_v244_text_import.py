import unittest
from backend.verbatim_draft import prepare, bilingual_dialogue
from backend.native import structure
from backend.assets import render_rules
from production_source_projection import MARKED_DIALOGUE_POLICY

class TextUnificationTests(unittest.TestCase):
    def prepare(self, source, kind='raw'):
        return prepare({'text': source, 'source_kind':kind})[1]['draft_text']
    def test_quoted_turn_and_following_action(self):
        original='第1集\n1-1 客厅 日 内\n张三说：“你好。”他转身离开。\n'
        text=self.prepare(original)
        self.assertIn('张三：你好。\n▲他转身离开。',text)
        blocks=structure(text,MARKED_DIALOGUE_POLICY)['blocks']
        self.assertEqual([(b['kind'],b.get('speaker')) for b in blocks[-2:]], [('dialogue','张三'),('action','')])
        self.assertEqual(self.prepare(original,'production_draft'),original)
    def test_second_speaker_after_quotation_is_dialogue(self):
        text=self.prepare('张三说：“你好。”李四说：“再见。”\n')
        self.assertIn('张三：你好。\n李四：再见。',text)
        self.assertNotIn('▲李四',text)

    def test_uppercase_cue_and_line_preservation(self):
        text=self.prepare('第1集\n1-1 客厅 日 内\nJOHN\nHello.\n')
        self.assertIn('JOHN: Hello.',text)
        blocks=structure(text,MARKED_DIALOGUE_POLICY)['blocks']
        self.assertTrue(any(b['kind']=='dialogue' and b['speaker']=='JOHN' for b in blocks))
        self.assertEqual(text.count('\n'),4)
    def test_transition_is_not_a_speaker(self):
        original='CUT TO\nThe room is empty.\n'
        self.assertEqual(self.prepare(original),original)
    def test_english_narration_after_chinese_not_bilingual(self):
        text='第1集\n1-1 客厅 日 内\n张三：你好。\nThis is a room.\n'
        self.assertFalse(bilingual_dialogue(text,MARKED_DIALOGUE_POLICY))
        self.assertTrue(bilingual_dialogue('张三：你好。\nJohn: Hello.\n',MARKED_DIALOGUE_POLICY))
    def test_crowd_does_not_require_fixed_members(self):
        rules=render_rules({'asset_type':'LOOK','definition':{'crowd_reference':True}},local_person=True)
        self.assertNotIn('exact locked group or crowd membership',rules)
        self.assertIn('do not invent fixed member identities',rules)
        self.assertIn('source-established count',rules)

if __name__=='__main__':unittest.main()
