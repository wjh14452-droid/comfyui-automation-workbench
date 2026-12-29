import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from backend import native
from backend.media import MediaService,_video_fingerprint_variants


class MediaAdvisoryTests(unittest.TestCase):
    def setUp(self):
        self.inputs={'board':'canonical','segment_id':'SEG0001','mode':'real',
            'references':[{'id':'image1','sha256':'a'}],'segment':{'shots':[{'dialogue':[{'text':'原话'}]}]},
            'voice_details':[{'speaker_ref':'A','stage_id':'adult'}],'compiler_version':'same'}
        self.audio=[{'speaker_ref':'A','sha256':'voice1'}]
        self.resolved=['A']

    def variants(self,inputs=None,override=None):
        return _video_fingerprint_variants(inputs or self.inputs,['canonical','v236-signed'],
            self.audio,[],self.resolved,None,override)

    def row(self):
        variants,_=self.variants()
        return {**variants[0],'ready':True,'missing':[],'segment_id':'SEG0001',
                '_pre_reference_missing':[],'_legacy_missing':[],
                '_legacy_audio_references':[],'_advisory_fingerprint_variants':variants}

    def test_signed_aliases_match_only_same_prompt_refs_voice_and_settings(self):
        historical={r['input_sha256'] for r in self.variants()[0]}
        for mutate in (lambda v:v.update(mode='fixture'),
                       lambda v:v.update(video_aspect='9:16'),
                       lambda v:v['references'][0].update(sha256='changed'),
                       lambda v:v['voice_details'][0].update(stage_id='child'),
                       lambda v:v['segment']['shots'][0]['dialogue'][0].update(text='改过的原话')):
            changed=copy.deepcopy(self.inputs);mutate(changed)
            variants,_=self.variants(changed)
            self.assertTrue(historical.isdisjoint({r['input_sha256'] for r in variants}))

    def test_override_base_alias_normalizes_and_changed_text_has_new_fingerprint(self):
        base=self.variants()[0][1]['_base_input_sha256']
        first,valid=self.variants(override={'base_input_sha256':base,'text':'Manual exact prompt'})
        self.assertTrue(valid)
        self.assertEqual(first[1]['input_sha256'],native.digest({'base_input_sha256':base,'manual_prompt':'Manual exact prompt'}))
        changed,valid=self.variants(override={'base_input_sha256':base,'text':'Different prompt'})
        self.assertTrue(valid)
        self.assertTrue({r['input_sha256'] for r in first}.isdisjoint({r['input_sha256'] for r in changed}))
        changed_input=copy.deepcopy(self.inputs);changed_input['references'][0]['sha256']='changed'
        _,valid=self.variants(changed_input,{'base_input_sha256':base,'text':'Manual exact prompt'})
        self.assertFalse(valid)

    def test_policy_guards_still_block_stale_legacy_reference_or_voice_inputs(self):
        row=self.row();alias=row['_advisory_fingerprint_variants'][1]
        job={'media_fingerprint':alias['input_sha256'],'reference_binding_policy':'current','voice_binding_policy':'current'}
        self.assertTrue(MediaService._video_matches(row,job))
        self.assertIn(job['media_fingerprint'],MediaService._video_input_fingerprints(row))
        self.assertFalse(MediaService._video_matches(row,{**job,'media_fingerprint':alias['_pre_reference_input_sha256']}))
        self.assertFalse(MediaService._video_matches(row,{**job,'media_fingerprint':alias['_legacy_input_sha256']}))
        row['ready']=False;row['_pre_reference_missing']=[{'code':'missing'}];row['_legacy_missing']=[{'code':'missing'}]
        self.assertFalse(MediaService._video_matches(row,job))

    def test_current_job_input_preserves_exact_issued_alias(self):
        row=self.row();alias=row['_advisory_fingerprint_variants'][1]['input_sha256']
        service=MediaService.__new__(MediaService)
        service._segments=lambda *args:([row],[])
        job={'kind':'media_video','episode_id':'EP001','segment_id':'SEG0001',
             'media_mode':'real','media_fingerprint':alias}
        self.assertEqual(service._current_job_input({},job),alias)

    def test_export_signature_uses_selected_job_exact_alias_and_omits_compatibility_metadata(self):
        row=self.row();variant=row['_advisory_fingerprint_variants'][1]
        row.update(_prompt_override=None,_dialogue=[],audio_references=[])
        job={'id':'J','project_id':'P','kind':'media_video','episode_id':'EP001','segment_id':'SEG0001',
             'status':'SUCCEEDED','created_at':1,'media_mode':'real','media_fingerprint':variant['input_sha256'],
             'reference_binding_policy':'current','voice_binding_policy':'current',
             'media_outputs':[{'relative_path':'media/video.mp4','sha256':'file','width':1280,'height':720}]}
        service=MediaService.__new__(MediaService)
        service.store=SimpleNamespace(state={'jobs':{'J':job}})
        service._project_media=lambda *args:{'selected_videos':{'EP001':{'SEG0001':'J'}}}
        service._file_exists=lambda path:None
        current=service._export_input({'id':'P'},'EP001','real',verify_files=False,segment_data=([row],[]))
        historical=copy.deepcopy(row);historical.pop('_advisory_fingerprint_variants');historical.update(variant)
        before=service._export_input({'id':'P'},'EP001','real',verify_files=False,segment_data=([historical],[]))
        self.assertTrue(current['ready'])
        self.assertEqual(current['input_sha256'],before['input_sha256'])
        with_lookup={**row,'_scene_enclosures':{('LOC0001','P000001'):'interior'}}
        fixed=service._export_input({'id':'P'},'EP001','real',verify_files=False,segment_data=([with_lookup],[]))
        self.assertTrue(fixed['ready'])
        self.assertEqual(fixed['selected'],current['selected'])
        self.assertEqual(fixed['input_sha256'],current['input_sha256'])
