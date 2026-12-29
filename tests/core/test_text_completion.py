import copy
import unittest
from unittest.mock import patch

from backend import assets, native, storyboard_expansion as expansion
from backend.engine import Engine
from backend.text_completion import progress, storyboard_status


def confirmed_project():
    engine = Engine.__new__(Engine)
    script = '第1集\n1-1 门卫室 日 内\n门开了。\n\n第2集\n2-1 门卫室 日 内\n门关上。'
    project = engine._base('文本完成测试', script, 'fixture.txt')
    project['draft']['text'] = script
    engine._confirm(project)
    project['assets'] = [
        {'asset_id': 'LOC_GATE', 'asset_type': 'LOCATION', 'name': '门卫室', 'definition': {}},
        {'asset_id': 'VOICE_1', 'asset_type': 'VOICE', 'name': '旧声音资产', 'definition': {}},
    ]
    project['relationship_binding'] = engine._binding(project)
    for episode in project['episodes']:
        eid = episode['id']
        paragraph_ids = [block['id'] for block in native.structure(episode['text'])['blocks']]
        project['relationships']['episodes'][eid] = {'scenes': [{
            'scene_id': 'SC001', 'source_paragraph_ids': paragraph_ids,
            'source_evidence_ids': paragraph_ids, 'place': '门卫室',
            'location_refs': ['LOC_GATE'], 'people': [],
        }]}
        add_board(project, eid)
    project['asset_prompts']['LOC_GATE'] = {
        'text': 'Gatehouse with an open gate.', 'input_sha256': assets.fingerprint(project, 'LOC_GATE'),
    }
    return engine, project


def add_board(project, episode_id, *, split=False, count=1):
    rows = [{'segment': {'shots': [{'dialogue': [], 'visible_characters': [], **(
        {'director_plan': '门开了。'} if split else {'video_direction': 'The gate opens.'})}]}}
        for _ in range(count)]
    board = {
        'technical': {'episode_id': episode_id, 'segments': rows, 'done': True},
        'summary': {'segments': count}, 'confirmed_version': project['draft']['confirmed_version'],
    }
    if split:
        board['contract'] = expansion.PLAN_CONTRACT
        board['prompt_expansion'] = {}
    project['storyboards'][episode_id] = board
    return board


def saved_prompt(input_sha256):
    return {'input_sha256': input_sha256, 'result': {'shots': [
        {'shot_index': 1, 'video_direction': 'The gate opens.'},
    ], 'summary': '[reference generation] The gate opens.', 'overall_soundscape': 'Room tone.',
        'response_contract': expansion.TRANSLATED_RESPONSE_CONTRACT}}


class TextCompletionTests(unittest.TestCase):

    def test_legacy_board_and_pending_media_count_as_complete_text(self):
        engine, project = confirmed_project()
        before = copy.deepcopy(project)
        result = progress(project, engine, media_issues=[
            {'code': 'APPROVED_IMAGE_REQUIRED', 'asset_id': 'LOC_GATE'},
            {'code': 'BOUND_AUDIO_UNAVAILABLE', 'speaker_ref': 'CHR_1'},
            {'code': 'VIDEO_PROMPT_EXPANSION_REQUIRED'},
        ])
        self.assertTrue(result['complete'])
        self.assertIsNone(result['next_stage'])
        self.assertEqual((2, 2), (result['storyboards']['current'], result['video_prompts']['current']))
        self.assertEqual(1, result['asset_prompts']['total'])
        self.assertTrue(result['media']['checked'])
        self.assertEqual(['APPROVED_IMAGE_REQUIRED'], [row['code'] for row in result['media']['images']])
        self.assertEqual(['BOUND_AUDIO_UNAVAILABLE'], [row['code'] for row in result['media']['audio']])
        self.assertEqual(before, project)

    def test_single_episode_uses_only_its_scene_and_board_status(self):
        engine, project = confirmed_project()
        del project['storyboards']['EP002']
        project['relationships']['episodes']['EP002']['scenes'][0]['source_paragraph_ids'] = []
        validation = engine.validation(project)
        all_episodes = progress(project, engine, validation=validation)
        self.assertEqual('plan', all_episodes['next_stage'])
        self.assertEqual(['EP002'], all_episodes['relationships']['missing_episode_ids'])
        self.assertEqual(['EP002'], all_episodes['storyboards']['missing_episode_ids'])
        first = progress(project, engine, episode_id='EP001', validation=validation)
        self.assertTrue(first['complete'])
        self.assertEqual(['EP001'], first['episode_ids'])
        self.assertFalse(first['media']['checked'])
        unknown = progress(project, engine, episode_id='EP999')
        self.assertFalse(unknown['complete'])
        self.assertEqual('episode_not_found', unknown['status'])

    def test_existing_but_partial_or_stale_board_does_not_finish_episode(self):
        engine, project = confirmed_project()
        for edit in ('done', 'segments', 'stale', 'empty', 'plan'):
            with self.subTest(edit=edit):
                board = add_board(project, 'EP001', split=True, count=2)
                if edit == 'done':
                    board['technical']['done'] = False
                elif edit == 'segments':
                    board['technical']['segments'].pop()
                elif edit == 'stale':
                    board['input_stale'] = True
                elif edit == 'empty':
                    board['technical']['segments'][1]['segment']['shots'] = []
                else:
                    board['technical']['segments'][1]['segment']['shots'][0]['director_plan'] = ''
                view = progress(project, engine, episode_id='EP001', expansion_missing={})
                self.assertFalse(view['complete'])
                self.assertEqual('storyboard', view['next_stage'])
                self.assertEqual('stale' if edit == 'stale' else 'partial', storyboard_status(project, 'EP001'))

    def test_partial_expansion_uses_scheduler_coverage_and_actual_saved_text(self):
        engine, project = confirmed_project()
        board = add_board(project, 'EP001', split=True, count=3)
        board['prompt_expansion'] = {
            'SEG0001': saved_prompt('first'),
            'SEG0002': saved_prompt('old'),
            'SEG0003': {'input_sha256': 'third', 'result': {}},
        }
        with patch.object(expansion, 'missing_segments', side_effect=AssertionError('recomputed coverage')):
            result = progress(project, engine, episode_id='EP001',
                              expansion_missing={'EP001': ['SEG0002']})
        self.assertEqual('video_prompts', result['next_stage'])
        self.assertEqual({'EP001': ['SEG0002', 'SEG0003']}, result['video_prompts']['missing_segment_ids'])
        self.assertEqual((1, 3), (result['video_prompts']['current'], result['video_prompts']['total']))

    def test_expansion_reuses_existing_fingerprint_and_completed_snapshot(self):
        engine, project = confirmed_project()
        board = add_board(project, 'EP001', split=True)
        payload = {'visual_binding_directory': [], 'required_dialogue': []}
        with patch.object(expansion, 'validation_payload', return_value=payload):
            signature = expansion.segment_fingerprint(project, 'EP001', 'SEG0001', payload)
            board['prompt_expansion']['SEG0001'] = saved_prompt(signature)
            self.assertTrue(progress(project, engine)['complete'])
            board['technical']['segments'][0]['segment']['shots'][0]['director_plan'] = '门关上了。'
            result = progress(project, engine)
        self.assertEqual('video_prompts', result['next_stage'])
        self.assertEqual({'EP001': ['SEG0001']}, result['video_prompts']['missing_segment_ids'])

    def test_missing_visual_content_cannot_be_replaced_by_soundscape_placeholder(self):
        from backend.text_completion import needs_board
        for value in ('N/A', 'n / a', 'NA', 'Not applicable', ' '):
            for split in (False, True):
                with self.subTest(value=value, split=split):
                    engine, project = confirmed_project()
                    board = add_board(project, 'EP001', split=split, count=1)
                    if split:
                        record = saved_prompt('valid')
                        record['result']['shots'][0]['video_direction'] = value
                        board['prompt_expansion'] = {'SEG0001': record}
                    else:
                        board['technical']['segments'][0]['segment']['shots'][0]['video_direction'] = value
                    self.assertEqual(not split, needs_board(project, 'EP001'))
                    view = progress(project, engine, episode_id='EP001', expansion_missing={'EP001': []})
                    self.assertFalse(view['complete'])
                    self.assertEqual({'EP001':['SEG0001']}, view['video_prompts']['missing_segment_ids'])
        self.assertTrue(expansion.has_direction('The display reads N/A.'))

    def test_stale_image_prompt_and_empty_legacy_direction_are_text_gaps(self):
        engine, project = confirmed_project()
        project['asset_prompts']['LOC_GATE']['input_sha256'] = 'stale'
        project['storyboards']['EP001']['technical']['segments'][0]['segment']['shots'][0]['video_direction'] = ' '
        result = progress(project, engine, episode_id='EP001')
        self.assertEqual('asset_prompts', result['next_stage'])
        self.assertEqual(['LOC_GATE'], result['asset_prompts']['stale_asset_ids'])
        self.assertEqual({'EP001': ['SEG0001']}, result['video_prompts']['missing_segment_ids'])
        self.assertEqual([], result['media']['images'])

    def test_existing_scene_failure_does_not_rebuild_projection_for_every_episode(self):
        engine, project = confirmed_project()
        for eid in ('EP001', 'EP002'):
            board = add_board(project, eid, split=True)
            board['prompt_expansion']['SEG0001'] = saved_prompt('saved')
        with patch.object(native, 'storyboard_batch', side_effect=ValueError('invalid table')) as project_batch:
            result = progress(project, engine)
        project_batch.assert_called_once_with(project)
        self.assertFalse(result['complete'])
        self.assertEqual({}, result['video_prompts']['missing_segment_ids'])
        self.assertEqual(['EP001', 'EP002'], result['video_prompts']['unverified_episode_ids'])

    def test_empty_project_does_not_finish_and_starts_at_draft(self):
        engine = Engine.__new__(Engine)
        project = engine._base('空项目', '', 'fixture.txt')
        result = progress(project, engine)
        self.assertFalse(result['complete'])
        self.assertEqual('draft', result['next_stage'])


if __name__ == '__main__':
    unittest.main()
