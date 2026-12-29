import copy
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.media import MediaService
from backend.video_tail_continuity import LEGACY_LOCATION_GUIDANCE, apply_opening_guidance


class VideoSubmissionGuidanceTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.service = MediaService(SimpleNamespace(store=SimpleNamespace(root=Path(self.home.name))))
        self.location = {'asset_id': 'HALL', 'asset_type': 'LOCATION'}
        self.scenes = [{'source_paragraph_ids': ['P1', 'P2']}]
        self.project = {'id': 'PRJ_test', 'version': 2, 'episodes': [{'id': 'EP001'}], 'assets': [self.location],
                        'relationships': {'episodes': {'EP001': {'scenes': self.scenes}}}}
        shot = {'scene_ref': 'HALL', 'shot_scale': 'medium', 'visible_characters': [],
                'director_plan': 'Daylight. Stay inside the hall.', 'prop_refs': [], 'source_paragraph_ids': ['P1']}
        self.rows = [{'segment_id': sid, '_segment': {'shots': [{**shot, 'source_paragraph_ids': [pid]}]},
                      '_base_input_sha256': 'plan', 'input_sha256': 'input', 'ready': True, 'missing': []}
                     for sid, pid in (('SEG0001', 'P1'), ('SEG0002', 'P2'))]
        self.base = {'prompt': 'detailed_description:\n[Shot 1]\nExecution: Stay inside the hall. The venue exterior image is architectural context only.',
                     'prompt_assembly': {'final_fields': {'detailed_description': '[Shot 1]'}},
                     'references': [{'asset_id': 'HALL', 'sha256': 'image'}], 'audio_references': []}
        self.profile = {'mode': 'real', 'protocol': 'comfyui'}

    def compose(self, request, **kwargs):
        apply_opening_guidance(request, self.rows[0]['_segment'], self.rows[1]['_segment'], self.scenes,
                               [self.location], **kwargs)

    def test_preview_and_dispatch_share_the_prompt_and_preserve_editable_text(self):
        queued = copy.deepcopy(self.base)
        with patch.object(self.service, '_segments', return_value=(self.rows, [])), \
             patch.object(self.service, '_video_inputs', return_value=[({}, copy.deepcopy(queued), 'input')]):
            preview, _ = self.service._prepare_video_prompt(self.project, 'EP001', 'SEG0002', None, self.profile)
        self.service._compose_video_request(self.project, 'EP001', self.rows, self.rows[-1], queued, self.profile)
        self.assertTrue(preview['tail_frame_pending'])
        self.assertEqual(preview['editable_prompt'], self.base['prompt'])
        self.assertEqual(queued['prompt'], preview['effective_prompt'])
        job = {'kind': 'media_video', 'episode_id': 'EP001', 'segment_id': 'SEG0002',
               'media_mode': 'real', 'media_fingerprint': 'input', 'request': queued}
        with patch.object(self.service, '_job_segments', return_value=(self.rows, [])):
            self.assertEqual(self.service._current_job_input(self.project, job, refresh_accents=True), 'input')
        self.assertFalse(queued['prompt_assembly']['tail_frame_pending'])
        self.assertEqual(queued['prompt'], preview['effective_prompt'])
        self.assertEqual(queued['references'], self.base['references'])

    def test_pending_tail_replaces_only_the_opening_once(self):
        request = copy.deepcopy(self.base)
        request['prompt'] = 'detailed_description:\n[Shot 1]\nExecution: Walk down the hallway.'
        def cues(text):
            return {'locations': {'HALL': {'sha256': 'image', 'text': text, 'space': 'interior'}}}
        self.compose(request, cues=cues('a blue wall'))
        self.assertIn('a blue wall', request['prompt'])
        request['continuity_first_frame'] = {'source_job_id': 'old', 'source_segment_id': 'SEG0001'}
        self.compose(request, cues=cues('a green door'))
        after = copy.deepcopy(request)
        self.compose(request)
        self.assertEqual(request, after)
        self.assertEqual(request['prompt'].count('Opening continuity:'), 1)
        self.assertEqual(request['prompt'].count('Scene geometry for shot(s)'), 1)
        self.assertIn('Start from the supplied previous final image', request['prompt'])
        self.assertIn('a blue wall', request['prompt'])
        self.assertNotIn('a green door', request['prompt'])
        self.assertEqual(request['prompt_assembly']['final_prompt_sha256'], hashlib.sha256(request['prompt'].encode()).hexdigest())

    def test_context_only_is_scoped_to_shot_and_verified_image(self):
        request = copy.deepcopy(self.base)
        self.compose(request)
        self.assertIn('Use <Picture 1> for venue identity only', request['prompt'])
        request = copy.deepcopy(self.base)
        said = 'The venue exterior image is architectural context only.'
        request['prompt'] = 'detailed_description:\n[Shot 1]\nExecution: Stay in the hall.\n<d>[English] ' + said + '</d>'
        evidence = {('HALL', 'P2'): 'interior'}
        self.compose(request, enclosures=evidence, cues={'locations': {'HALL': {'sha256': 'other', 'space': 'exterior'}}})
        self.assertNotIn('for venue identity only', request['prompt'])
        self.assertIn('stay inside', request['prompt'])
        self.assertIn('<d>[English] ' + said + '</d>', request['prompt'])
        request = copy.deepcopy(self.base)
        request['prompt'] = 'detailed_description:\n[Shot 1]\nExecution: Walk to the reception desk.'
        self.compose(request, enclosures=evidence, cues={'locations': {'HALL': {'sha256': 'image', 'space': 'exterior'}}})
        self.assertIn('for venue identity only', request['prompt'])
        self.assertNotIn('established outdoor space', request['prompt'])

    def test_undispatched_legacy_request_drops_stale_geometry_without_duplication(self):
        request = copy.deepcopy(self.base)
        old_opening = "Opening continuity: Use the planned new framing from the established side of the axis."
        old_geometry = 'Scene geometry for shot(s) 1: Use the physical space in <Picture 1> from the planned camera angle.'
        request['prompt'] = request['prompt'].replace('[Shot 1]', old_opening + '\n\n' + old_geometry + '\n\n[Shot 1]') + '\n' + LEGACY_LOCATION_GUIDANCE
        request['prompt_assembly'].update(scene_geometry_version=2, opening_continuity={'mode': 'same_scene_cut'})
        self.compose(request)
        self.assertNotIn(LEGACY_LOCATION_GUIDANCE, request['prompt'])
        self.assertNotIn('Use the physical space in', request['prompt'])
        self.assertEqual(request['prompt'].count('Opening continuity:'), 1)
        self.assertIn('for venue identity only', request['prompt'])
