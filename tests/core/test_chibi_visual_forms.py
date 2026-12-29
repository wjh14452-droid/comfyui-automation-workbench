import copy
import tempfile
import unittest

from backend import native
from backend.auto_workflow import AutoWorkflow
from backend.character_audio import binding_owner
from backend.engine import Engine
from backend.provider import FixtureProvider
from backend.worker import Worker
from production_source_projection import MARKED_DIALOGUE_POLICY
from source_chibi_form import FIELD, project_forms


def old_projection(lines):
    draft = '第1集\n1-1 客厅 日 内\n' + '\n'.join(lines)
    return native.structure(draft, MARKED_DIALOGUE_POLICY)['blocks']


class ChibiVisualFormsTests(unittest.TestCase):
    def test_source_forms_preserve_literal_text_timing_and_voice_annotations(self):
        before = old_projection(['沈清扬：真人说话。', '沈清扬（Ｑ版，低头）：换我来。',
                                 'q版沈清扬（VO）：现在只有声音。'])
        records = project_forms(copy.deepcopy(before))
        speech = [item for item in records if item['kind'] == 'dialogue']
        self.assertEqual([item['speaker'] for item in speech], ['沈清扬', 'Q版沈清扬', 'Q版沈清扬（VO）'])
        for original, projected in zip(before, records):
            self.assertEqual((projected['id'], projected['start'], projected['end'], projected['text']),
                             (original['id'], original['start'], original['end'], original['text']))
            if 'production' in original:
                for field in ('source_label', 'source_text', 'spoken_text', 'voice_mode'):
                    self.assertEqual(projected['production'][field], original['production'][field])
                for field in ('source_utterances', 'source_performance'):
                    self.assertEqual([{k: v for k, v in span.items() if k != 'speaker'} for span in projected[field]],
                                     [{k: v for k, v in span.items() if k != 'speaker'} for span in original[field]])
        self.assertEqual(speech[1]['production']['source_speaker'], 'Q版沈清扬')

    def test_only_an_explicit_matching_immediate_speech_cue_transfers_the_identity(self):
        records = project_forms(old_projection([
            '▲Q版沈清扬开口。', '沈清扬：明确由他。',
            '▲Q版沈清扬和真人沈清扬同框。', '沈清扬：同框不转。',
            '▲Q版沈清扬开口。', '沈清扬（VO）：画外不转。',
            '▲Q版沈清扬开口。', '罗晴：不同名字不转。',
            '▲Q版沈清扬开口。', '▲门外传来响声。', '沈清扬：中间有动作不转。',
        ]))
        self.assertEqual([b['speaker'] for b in records if b['kind'] == 'dialogue'],
                         ['Q版沈清扬', '沈清扬', '沈清扬（VO）', '罗晴', '沈清扬'])

    def test_hints_require_a_visible_form_and_are_not_created_by_mentions_or_voices(self):
        records = project_forms(old_projection([
            '旁白：听说有一个Q版小人出现。', '▲他提到有一个Q版小人。',
            '▲一个Q版小人出现在画面中，独自挥手。', '▲Q版沈清扬的声音在画外出现。',
            '▲画面中出现一个Ｑ版小人。', '▲墙上贴着Q版沈清扬的海报。',
            '▲Q版沈清扬没有出现。', '▲Q版沈清扬准备开口。',
            '▲Q版沈清扬和真人沈清扬一起开口。',
        ]))
        hints = [(b['text'], b[FIELD]) for b in records if FIELD in b]
        self.assertEqual(hints, [
            ('▲一个Q版小人出现在画面中，独自挥手。\n', {'name': 'Q版小人', 'presence': 'visible'}),
            ('▲画面中出现一个Ｑ版小人。\n', {'name': 'Q版小人', 'presence': 'visible'}),
        ])

    def test_actual_draft_flows_keep_chibi_speaker_and_appearance_separate(self):
        source = ('第1集\n1-1 客厅 日 内\n沈清扬：真人说话。\n沈清扬（Q版）：换我来。\n'
                  '▲Q版沈清扬开口。\n沈清扬：现在还是我。\n'
                  '2-1 门厅 日 内\nQ版罗晴（VO）：这里只听见声音。\n'
                  '▲一个Q版小人出现在画面中，独自挥手。\n')
        with tempfile.TemporaryDirectory(dir='tests/work') as directory:
            provider = FixtureProvider()
            engine = Engine(directory, seed=False, provider=provider)
            project = engine.create({'name': 'Q 版离线样本', 'source_kind': 'production_draft', 'source_text': source})
            pid = project['id']
            auto = AutoWorkflow(engine)
            flow = auto.start(pid, project['version'])
            with Worker(engine, provider=provider) as worker:
                for _ in range(35):
                    worker.run_once()
                    flow = auto.get(flow['id'])
                    if flow['status'] != 'ACTIVE':
                        break
            self.assertEqual(flow['stage'], 'images', flow.get('error'))
            with engine.store.project_write(pid):
                p = engine.store.project(pid)
                catalog = {a['name']: a for a in p['assets']}
                human = catalog['沈清扬']['asset_id']
                chibi = catalog['Q版沈清扬']['asset_id']
                voice = catalog['Q版罗晴']['asset_id']
                self.assertNotEqual(human, chibi)
                self.assertEqual(catalog['Q版沈清扬']['definition']['representation'], 'chibi')
                self.assertEqual(binding_owner(p, chibi), chibi)
                self.assertNotIn('Q版小人', catalog)
                self.assertFalse(any(a.get('parent_asset_id') == voice for a in p['assets']))
                self.assertEqual(len([a for a in p['assets'] if a.get('parent_asset_id') == chibi]), 1)
                people = [row for scene in p['relationships']['episodes']['EP001']['scenes'] for row in scene['people']]
                self.assertTrue(any(row['person_ref'] == voice and row['presence_type'] == 'offscreen'
                                    and not row['look_refs'] for row in people))
                request = engine.request_for(p, 'plan_catalog', batch_episode_ids=['EP001'])
                blocks = request['payload']['confirmed_sources'][0]['draft']['blocks']
                self.assertTrue(any(row.get(FIELD) == {'name': 'Q版小人', 'presence': 'visible'} for row in blocks))
                board = p['storyboards']['EP001']['technical']
                engine.store.load_scoped_jobs(project_id=pid)
                storyboard = next(j for j in engine.store.state['jobs'].values() if j['kind'] == 'storyboard')
                issued = {line['text']: line for line in storyboard['request']['payload']['required_dialogue']}
                saved = {line['turn_ref'] for item in board['segments'] for shot in item.get('segment', item)['shots']
                         for line in shot.get('dialogue', [])}
                expected = {'真人说话。': human, '换我来。': chibi, '现在还是我。': chibi, '这里只听见声音。': voice}
                for text, owner in expected.items():
                    self.assertEqual(issued[text]['speaker_ref'], owner)
                    self.assertIn(issued[text]['turn_ref'], saved)
                self.assertEqual(issued['这里只听见声音。']['voice_mode'], 'voice_over')
