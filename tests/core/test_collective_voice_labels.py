import unittest

from backend import native
from backend import source_content as content


class CollectiveVoiceLabels(unittest.TestCase):
    def test_qualified_legacy_voice_can_supply_exact_offscreen_identity(self):
        draft=native.structure('解说员（VO）：欢迎观看。\n观众：我看到了。')
        source=[{'episode_id':'EP034','draft':draft}]
        first,second=(row['id'] for row in draft['blocks'])
        voice={'asset_id':'VOICE_001','asset_type':'VOICE','name':'解说员',
               'definition':{'source_name':'解说员'},'evidence':['EP034:'+first]}
        wrong={'asset_id':'VOICE_002','asset_type':'VOICE','name':'观众',
               'definition':{'source_name':'观众'},'evidence':['EP034:'+second]}
        audit=content.normalize_catalog_offscreen_voices({'new_assets':[voice,wrong]},[],source)
        self.assertEqual([a['asset_id'] for a in audit],['VOICE_001'])
        self.assertEqual(voice['asset_type'],'CHARACTER')
        self.assertFalse(voice['definition']['visual_reference_required'])
        self.assertEqual(wrong['asset_type'],'VOICE')

    def test_background_crowd_does_not_own_an_individual_line(self):
        draft=native.structure('△围观乘客纷纷拍摄。\n围观乘客：真丢人！\n围观乘客（齐声）：赶紧报警！')
        source=[{'episode_id':'EP027','draft':draft}]
        single=draft['blocks'][1]['id']
        proof='EP027:'+single
        crowd={'asset_id':'CHR_CROWD','asset_type':'CHARACTER','name':'围观乘客',
               'definition':{'crowd_reference':True},'evidence':[proof]}
        issue,=content.catalog_gaps([crowd],source)
        self.assertEqual(issue['source_evidence_ids'],[proof])
        self.assertEqual(issue['speaker_scope'],'individual_on_camera')
        self.assertIn('已有群像只覆盖画面',issue['message'])
        speaker={'asset_id':'CHR_SPEAKER','asset_type':'CHARACTER','name':'本场发言乘客',
                 'definition':{'source_name':'围观乘客'},'evidence':[proof]}
        self.assertEqual(content.catalog_gaps([crowd,speaker],source),[])

    def test_entire_audience_speech_keeps_collective_binding_and_own_words(self):
        draft = native.structure('全场宾客：天哪！手真发光了！\n宾客甲：我没有看到。')
        crowd, single = draft['blocks']
        crowd_id, single_id = crowd['id'], single['id']
        source = [{'episode_id': 'EP015', 'draft': draft}]
        gaps = content.catalog_gaps([], source)
        self.assertEqual([row['source_name'] for row in gaps], ['宾客甲'])

        scene = {'scene_id': 'EP015_S01', 'source_paragraph_ids': [crowd_id, single_id], 'people': []}
        stale_group_gap = {'kind': 'MISSING_CHARACTER', 'source_evidence_ids': ['EP015:'+crowd_id]}
        mixed_gap = {'kind': 'MISSING_CHARACTER', 'source_evidence_ids': [crowd_id, single_id]}
        group_picture_gap = {'kind': 'MISSING_GROUP', 'source_evidence_ids': [crowd_id]}
        entry = {'scenes': [scene], 'unresolved': [stale_group_gap, mixed_gap, group_picture_gap]}
        content.source_speaker_bindings({'episodes': {'EP015': entry}}, source, [])
        self.assertEqual(scene['catalog_review_bindings'], [{
            'source_name': '全场宾客', 'source_paragraph_ids': [crowd_id],
            'asset_ids': [], 'resolution': 'collective_voice',
        }])
        self.assertEqual(scene['people'], [])
        self.assertNotIn(stale_group_gap, entry['unresolved'])
        self.assertIn(mixed_gap, entry['unresolved'])
        self.assertIn(group_picture_gap, entry['unresolved'])
        self.assertIn('天哪！手真发光了！', crowd['text'])

    def test_role_with_whole_room_scope_can_speak_collectively(self):
        labels = {
            '全场贵妇': True,
            '全场的商户': True,
            '满场校友': True,
            '全场唯一的律师': False,
            '全场最年轻的游客': False,
            '全场贵妇甲': False,
            '全场学生代表': False,
            '在场一位家长': False,
        }
        from backend.catalog_repair import _current_coverage_issues
        draft = native.structure('\n'.join(label+'：看这边。' for label in labels))
        source = [{'episode_id': 'EP037', 'draft': draft}]
        actual = [row['source_name'] for row in content.catalog_gaps([], source)]
        self.assertEqual(actual, [label for label, collective in labels.items() if not collective])
        findings = [{'code': 'UNLINKED_SOURCE_SPEAKER', 'source_name': row['speaker'],
                     'source_evidence_ids': ['EP037:'+row['id']]} for row in draft['blocks']]
        current = _current_coverage_issues(findings, {'new_assets': []}, source)
        self.assertEqual([row['source_name'] for row in current], actual)
        mixed = {**findings[0], 'source_evidence_ids': [
            findings[0]['source_evidence_ids'][0], findings[-1]['source_evidence_ids'][0],
        ]}
        self.assertEqual(_current_coverage_issues([mixed], {'new_assets': []}, source), [mixed])
