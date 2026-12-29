import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.media import MediaService
from backend.media_providers import MediaProvider
from backend.server import build_engine
from backend.worker import order_pending_videos


class QueuedImageRefreshTests(unittest.TestCase):
    def setUp(self):
        self.service=MediaService(SimpleNamespace(store=SimpleNamespace()))
        self.old={'asset_id':'LOOK_A','id':'old','candidate_id':'old','sha256':'old_file',
                  'relative_path':'media/old.png','provider_mode':'real'}
        self.new={**self.old,'id':'new','candidate_id':'new','relative_path':'media/new.png','sha256':'new_file'}
        self.actor={'binding_ref':'BIND_A','look_ref':'LOOK_A','person_ref':'CHR_A'}
        self.wire={'image_directory':[{'asset_id':'LOOK_A','candidate_id':'old','tag':'<Picture 1>',
                   'picture_number':1,'matching_binding_refs':['BIND_A']}],'visual_binding_directory':[self.actor],
                   'dialogue':[{'text':'你好','speaker_ref':'CHR_A'}]}
        self.job={'kind':'media_video','episode_id':'EP001','segment_id':'SEG0001','media_mode':'real',
                  'media_fingerprint':'sentinel_old','request':{'references':[self.old],
                    'prompt_assembly':{'raw_prompt':json.dumps(self.wire)}, 'seed':179,
                    'prompt':'<Subject 1> (S1) says: <d>[Chinese] 你好</d>','audio_references':[{'id':'AUDIO_A'}]}}
        self.before={'segment_id':'SEG0001','references':[self.old],'ready':True,'missing':[],
                     'input_sha256':'sentinel_old'}
        self.after={**self.before,'references':[self.new],'input_sha256':'sentinel_new'}

    def test_same_asset_daily_photo_changes_but_existing_dialogue_audio_and_seed_stay(self):
        with patch.object(self.service,'_job_segments',side_effect=[([self.after],[]),([self.before],[])]):
            self.assertEqual(self.service._current_job_input({},self.job,refresh_images=True),'sentinel_new')
        request=self.job['request']
        current_wire=json.loads(request['prompt_assembly']['raw_prompt'])
        self.assertEqual(request['references'],[self.new])
        self.assertEqual(current_wire['image_directory'][0]['candidate_id'],'new')
        self.assertEqual(current_wire['image_directory'][0]['matching_binding_refs'],['BIND_A'])
        self.assertEqual(current_wire['dialogue'],self.wire['dialogue'])
        self.assertEqual(request['seed'],179)
        self.assertEqual(request['audio_references'],[{'id':'AUDIO_A'}])
        self.assertEqual(request['prompt'],'<Subject 1> (S1) says: <d>[Chinese] 你好</d>')

    def test_another_outfit_or_semantic_edit_or_retry_does_not_refresh(self):
        for new_row,job,previous in (
            ({**self.after,'references':[{**self.new,'asset_id':'LOOK_B'}]},self.job,self.before),
            (self.after,self.job,{**self.before,'input_sha256':'edited_dialogue'}),
            (self.after,{**self.job,'retry_source_job_id':'accepted_retry'},self.before),
            ({**self.after,'ready':False,'missing':[{'code':'APPROVED_IMAGE_REQUIRED'}]},self.job,self.before),
        ):
            job=copy.deepcopy(job)
            with patch.object(self.service,'_job_segments',return_value=([previous],[])):
                self.assertIsNone(self.service._refresh_queued_images({},job,new_row))
            self.assertEqual(job['request']['references'],[self.old])

    def test_reuses_manual_prompt_when_old_hash_proves_only_image_change(self):
        saved={'text':'user prompt','base_input_sha256':'prior_base'}
        project={'video_prompt_overrides':{'EP001':{'SEG0001':saved}},'version':4}
        initial={**self.after,'ready':False, 'missing':[{'code':'VIDEO_PROMPT_EDIT_STALE'}],
                 '_base_input_sha256':'new_base'}
        historical={**self.before,'_prompt_override':saved}
        def rows(p, job, **kwargs):
            if kwargs.get('selected_cache'):
                return [historical],[]
            if p['video_prompt_overrides']['EP001']['SEG0001']['base_input_sha256']=='new_base':
                return [self.after],[]
            return [initial],[]
        self.service.store.advance_media_version=lambda project: project.update(version=5)
        with patch.object(self.service,'_job_segments',side_effect=rows):
            self.assertEqual(self.service._current_job_input(project,self.job,refresh_images=True),'sentinel_new')
        self.assertEqual(project['video_prompt_overrides']['EP001']['SEG0001'],
                         {'text':'user prompt','base_input_sha256':'new_base'})
        self.assertEqual(project['version'],5)

    def test_priority_batch_skips_other_segments_without_reordering_other_projects(self):
        def job(jid,project,segment,at,priority=False):
            return {'id':jid,'project_id':project,'kind':'media_video','status':'QUEUED','episode_id':'EP015',
                    'segment_id':segment,'created_at':at,'priority_in_project':priority}
        queue=[job('old','p','SEG0011',1),job('outside','q','SEG0001',2),
               job('requested-12','p','SEG0012',3,True),job('requested-8','p','SEG0008',4,True)]
        self.assertEqual([j['id'] for j in order_pending_videos(queue)],
                         ['requested-8','outside','requested-12','old'])

    def test_dispatch_reads_the_atomically_updated_request_and_fingerprint(self):
        profile={'mode':'fixture','protocol':'fixture','configured':True}
        with tempfile.TemporaryDirectory(dir='tests/work') as root:
            engine,_=build_engine(Path(root),'fixture')
            service=MediaService(engine)
            pid=engine.create({'source_kind':'production_draft','source_text':'第1集\n1-1 房间 日 内\n甲：好。'})['id']
            request={**self.job['request'],'kind':'video','audio_references':[]}
            fields={'episode_id':'EP001','segment_id':'SEG0001'}
            with engine.store.project_write(pid):
                project=engine.store.project(pid)
                result=service._enqueue(project,{'request_id':'earlier','compact_result':True},
                                        pid+':earlier','stub',profile,[(fields,request,'sentinel_old')])
                jid=result['job']['id']
                job=engine.store.state['jobs'][jid]
                job.update(status='RUNNING',owner_id='test-lease')
                engine.store.save()
            submitted=[]
            def dispatch(request, destination, event_sink):
                with engine.store.read_context():
                    record=engine.store.connection.execute("select document from jobs where id=?",(jid,)).fetchone()
                    frozen=json.loads(record[0])
                    self.assertEqual(frozen['media_fingerprint'],'sentinel_new')
                    self.assertEqual(frozen['request'],request)
                    self.assertEqual(request['references'],[self.new])
                    self.assertEqual(request['seed'],179)
                    self.assertEqual(frozen['artifacts']['approved_image_refresh'][0]['candidate_id'],'new')
                submitted.append(request)
                return {'status':'FAILED','outputs':[],'error':'fixture stop after dispatch receipt'}
            def rows(p, job, **kwargs):
                return ([self.before] if kwargs.get('selected_cache') else [self.after]),[]
            with patch.object(service,'_profile',return_value=profile), \
                 patch.object(service,'_job_segments',side_effect=rows), \
                 patch.object(service,'_compose_video_request'), \
                 patch.object(MediaProvider,'dispatch',side_effect=dispatch):
                service.run_job(job,'test-lease')
            self.assertEqual(len(submitted),1)
