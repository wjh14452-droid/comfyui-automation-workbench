import copy
import unittest

from backend import native
from storyboard_v47_turns import build, digest, source_identity


class SourceTurnIdentityTest(unittest.TestCase):
    def setUp(self):
        from production_source_projection import MARKED_DIALOGUE_POLICY

        self.episode = 'EP001'
        self.draft = native.structure('第1集\n1-1 日/内 客厅\n乔（OS）：（压低声音）那是最后一次。\n', MARKED_DIALOGUE_POLICY)
        block = next(row for row in self.draft['blocks'] if row.get('source_utterances'))
        self.assertIn('voice_source', block)
        self.turns = [{'source_paragraph_id': block['id'], 'speaker_ref': 'CHR_001',
                       'voice_mode': 'internal', 'text': '那是最后一次。'}]

    def refs(self, source_hash):
        return [row['turn_ref'] for row in build(self.turns, source_sha256=source_hash)['turns']]

    def test_new_ids_ignore_additive_classification_fields(self):
        before = source_identity(self.draft, self.episode, self.turns, [])
        after = copy.deepcopy(self.draft)
        after['classification'] = 'additional metadata'
        after['blocks'][-1]['future_classification'] = 'voice'
        after['blocks'][-1]['production']['future_classification'] = 'voice'
        after['production']['preview'][0]['future_classification'] = 'voice'

        self.assertEqual(source_identity(after, self.episode, self.turns, []), before)
        self.assertEqual(source_identity(after, self.episode, self.turns, self.refs(before)), before)

    def test_old_saved_ids_remain_usable_for_both_historical_shapes(self):
        older = copy.deepcopy(self.draft)
        for block in older['blocks']:
            block.pop('voice_source', None)
        updated = copy.deepcopy(self.draft)
        updated['blocks'][-1]['future_classification'] = 'voice'
        updated['blocks'][-1]['source_utterances'][0]['future_classification'] = 'voice'
        updated['blocks'][-1]['source_performance'][0]['future_classification'] = 'voice'
        updated['episodes'][0]['future_classification'] = 'voice'

        for original in (older, self.draft):
            with self.subTest(shape=original['blocks'][-1].get('voice_source')):
                hash_at_issue = digest(original)
                self.assertEqual(source_identity(updated, self.episode, self.turns, self.refs(hash_at_issue)),
                                 hash_at_issue)

    def test_changed_speech_cannot_reuse_an_unrelated_frozen_ref(self):
        saved = self.refs(digest(self.draft))
        changed = [{'source_paragraph_id': self.turns[0]['source_paragraph_id'], 'speaker_ref': 'CHR_002',
                    'voice_mode': 'spoken', 'text': self.turns[0]['text']}]
        actual_hash = source_identity(self.draft, self.episode, changed, saved)
        self.assertEqual(actual_hash, source_identity(self.draft, self.episode, changed, []))
        self.assertNotEqual(build(changed, source_sha256=actual_hash)['turns'][0]['turn_ref'], saved[0])


if __name__ == '__main__':
    unittest.main()


class LetteredSourceIdentityTests(unittest.TestCase):
    def test_numbered_cast_suffixes_keep_mode_and_exclude_headers(self):
        from source_voice_syntax_v4 import parse_label, line
        for label in ('保镖A','保镖 B','宾客Ｃ','首脑D'):
            self.assertEqual(parse_label(label,numbered=True)['name'],label)
        self.assertEqual(line('服务员A（画外音）：Still here?', numbered=True)['voice_channel'],'off_screen')
        self.assertIsNone(parse_label('服务员A',numbered=False))
        for header in ('镜头A','场景B','屏幕A','字幕B','分镜C','地点D','人物A','道具A','位置：A'):
            self.assertIsNone(parse_label(header,numbered=True))

    def test_lettered_insertion_preserves_provable_older_turn_ids(self):
        from storyboard_v47_turns import restore_lettered_turn_ids
        draft={'source_sha256':'f'*64,'blocks':[]}
        turns=[dict(source_paragraph_id='P00000'+str(i),speaker=name,speaker_ref='CHR_'+str(i),
                    voice_mode='spoken',text='Hello.') for i,name in enumerate(['林晓','保镖A','保镖B','肖阳'],1)]
        sha=source_identity(draft,'EP001',turns,[])
        old=build([turns[0],turns[-1]],source_sha256=sha)
        refs=[t['turn_ref'] for t in old['turns']]
        current=build(turns,source_sha256=sha)
        original=[t['turn_ref'] for t in current['turns']]
        restore_lettered_turn_ids(current,draft,'EP001',turns,refs)
        ids=[t['turn_ref'] for t in current['turns']]
        self.assertEqual([ids[0],ids[-1]],refs)
        self.assertEqual(len(set(ids)),4)
        self.assertEqual(ids[1:3],original[1:3])
        turns[-1]['text']='Different.'
        edited=build(turns,source_sha256=sha)
        restore_lettered_turn_ids(edited,draft,'EP001',turns,refs)
        self.assertNotEqual(edited['turns'][-1]['turn_ref'],refs[-1])
