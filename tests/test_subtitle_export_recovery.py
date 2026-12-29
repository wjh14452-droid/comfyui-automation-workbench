"""Regression tests for local subtitle processing, re-selection and partial export."""
import json
import queue
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend import media_providers as media
from backend import subtitle_exports as copies
from backend.local_exports import LocalExports
from backend.subtitle_batches import Batches


PID='PRJ_'+'a'*32
PARTS=[{'relative_path':'media/first.mp4','sha256':'a'*64},
       {'relative_path':'media/second.mp4','sha256':'b'*64}]


class MergeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data=Path(tmp.name).resolve()
        self.media=self.data/'media'
        self.media.mkdir()
        self.out=self.media/'output'

    def segment(self,name,extra=(),rate=24):
        ffmpeg,_=media.tools()
        path=self.media/name
        subprocess.run([str(ffmpeg),'-v','error','-nostdin','-f','lavfi','-i',
            f'testsrc2=size=160x96:rate={rate}:duration=1','-f','lavfi','-i',
            'sine=sample_rate=32000:duration=1','-c:v','libx264','-pix_fmt','yuv420p',
            '-profile:v','high','-level','3.2','-c:a','aac','-ac','2',*extra,str(path)],
            capture_output=True,check=True,timeout=30,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        return dict(relative_path='media/'+name,sha256=media.sha256(path))

    def test_compatible_avc_with_different_parameter_sets_and_unchanged_audio(self):
        a=self.segment('a.mp4',['-color_primaries','bt709','-colorspace','bt709','-color_trc','bt709'])
        b=self.segment('b.mp4',['-crf','21','-refs','2'])
        result=media.concatenate([a,b,a],self.out,data_root=self.data)
        self.assertEqual(result['status'],'SUCCEEDED',result)
        self.assertTrue(result['stream_copy'] and result['verified_inband'])
        facts=media.probe_video(self.data/result['outputs'][0]['relative_path'])
        self.assertEqual(facts['streams'][0]['codec_tag_string'],'avc3')
        self.assertEqual(int(facts['streams'][0]['nb_frames']),72)
        self.assertEqual(facts['streams'][1]['codec_name'],'aac')
        self.assertFalse(list(self.out.glob('concat-*')))
        plain=media.concatenate([a,a],self.out,data_root=self.data)
        self.assertEqual(plain['status'],'SUCCEEDED')
        self.assertFalse(plain['verified_inband'])

    def test_reject_incompatible_or_changed_inputs(self):
        a=self.segment('a.mp4')
        b=self.segment('b.mp4',rate=30)
        for pair,reason in [([a,b],'第2段'),([a,dict(a,sha256='0'*64)],'SHA256')]:
            result=media.concatenate(pair,self.out,data_root=self.data)
            self.assertEqual(result['status'],'FAILED')
            self.assertIn(reason,result['error'])
        self.assertFalse(list(self.out.iterdir()))

    def test_different_audio_or_explicit_color_signals_stay_incompatible(self):
        video=dict(codec_type='video',codec_name='h264',is_avc='true',extradata_hash='a',color_space='bt709')
        audio=dict(codec_type='audio',codec_name='aac',sample_rate=32000)
        baseline=dict(streams=[video,audio])
        for other in [[dict(video,extradata_hash='b',color_space='bt2020nc'),audio],
                      [dict(video,extradata_hash='b'),dict(audio,sample_rate=48000)]]:
            with self.assertRaises(ValueError):media._concat_inband([baseline,dict(streams=other)])

    def test_failed_frame_verification_does_not_leave_a_publishable_file(self):
        a=self.segment('a.mp4')
        b=self.segment('b.mp4',['-crf','20','-refs','2'])
        with patch.object(media,'_verify_inband_copy',side_effect=ValueError('校验失败')):
            result=media.concatenate([a,b],self.out,data_root=self.data)
        self.assertEqual(result['status'],'FAILED')
        self.assertEqual(result['error'],'校验失败')
        self.assertFalse(list(self.out.iterdir()))


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data=Path(tmp.name).resolve()
        self.folder=self.data/'runtime/subtitle-jobs'
        self.folder.mkdir(parents=True)
        self.output=self.data/'copies'
        (self.output/PID).mkdir(parents=True)
        self.dest=self.data/'delivered'
        self.db=sqlite3.connect(':memory:')
        self.db.row_factory=sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE jobs(id TEXT, project_id TEXT, kind TEXT, status TEXT, document TEXT)')
        self.service=SimpleNamespace(store=SimpleNamespace(connection=self.db,read_context=nullcontext,root=self.data),
                                     _file_exists=lambda name:self.data/name)
        self.items=[]
        self.service.approved_export_status=lambda pid,rid:dict(items=self.items,pending=False,
            ready=bool(self.items) and all(r['status']=='SUCCEEDED' for r in self.items))
        self.sidecar=Mock()
        self.local=LocalExports(self.service,subtitle_service=self.sidecar)
        self.output_data=dict(duration=1.0,width=160,height=96)
        for obj in [patch.object(copies,'output_root',return_value=self.output),
                    patch.object(copies,'_probe',return_value=dict(self.output_data,streams=[{'codec_type':'audio'}]))]:
            obj.start()
            self.addCleanup(obj.stop)

    def episode(self,n,failed=False):
        eid=f'EP{n:03d}'
        jid='JOB_'+f'{n:032x}'
        path=self.data/'media'/jid/'episode.mp4'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'original-'+eid.encode())
        out=dict(self.output_data,relative_path=path.relative_to(self.data).as_posix(),sha256=media.sha256(path))
        job=dict(episode_id=eid,media_outputs=[] if failed else [out],published=not failed,
                 request=dict(self.output_data,ordered_files=PARTS),error='第2段帧率不一致' if failed else None)
        status='FAILED' if failed else 'SUCCEEDED'
        self.db.execute('INSERT INTO jobs VALUES(?,?,?,?,?)',(jid,PID,'media_export',status,json.dumps(job)))
        self.items.append(dict(episode_id=eid,job_id=jid,status=status))
        return out

    def receipt(self,n,state='SUCCEEDED',key=None,serial=1):
        eid=f'EP{n:03d}'
        jid=f'{n*100+serial:08x}'+'f'*24
        row=dict(project_id=PID,id=jid,episode_id=eid,status=state,created=serial,requested_device='auto',
                 source_parts=['first','second'] if key is None else None,
                 source_sha256=key or copies.parts_sha256(PARTS),segment_id=None)
        if state=='SUCCEEDED':
            result=self.output/PID/f'{eid}_整集_去字幕_{jid[:8]}.mp4'
            result.write_bytes(b'clean-'+eid.encode())
            row['result']=dict(path=str(result),duration=1.0,audio_tracks=1)
        (self.folder/(jid+'.json')).write_text(json.dumps(row),'utf-8')
        return row

    def export(self,variant='prefer_clean'):
        token=f'{len(self.local.memory)+1:032x}'
        self.local.active.add(token)
        self.local._save(dict(id=token,project_id=PID,project_name='Test',variant=variant,
            request_id='approved',directory=str(self.dest),state='QUEUED',files=[],error=None))
        self.local._run(PID,token)
        return self.local._load(PID,token)

    def test_failed_merge_uses_matching_clean_but_never_stale_copy(self):
        self.episode(1,True)
        self.receipt(1)
        self.episode(2,True)
        self.receipt(2,key='0'*64)
        self.episode(3)
        self.receipt(3,'NO_SUBTITLES')
        result=self.export()
        self.assertEqual(result['state'],'PARTIAL',result)
        self.assertIn('第2集',result['error'])
        self.assertEqual((result['files_done'],result['files_total']),(2,3))
        self.assertEqual([f['source'] for f in result['files']],['clean','no_subtitles'])
        self.assertEqual(list(result['issues']),['EP002'])
        self.assertEqual(Path(result['files'][0]['path']).read_bytes(),b'clean-EP001')
        self.assertEqual(Path(result['files'][1]['path']).read_bytes(),b'original-EP003')

    def test_no_approved_episode_is_distinct_from_merge_error(self):
        result=self.export()
        self.assertEqual(result['state'],'FAILED')
        self.assertIn('批准',result['error'])
        self.assertNotIn('合并失败',result['error'])
        self.episode(4,True)
        failed=self.export()
        self.assertIn('第4集',failed['error'])
        self.assertIn('第2段帧率',failed['error'])

    def test_replaced_segments_refresh_only_stale_episode_and_retries_reuse_files(self):
        self.episode(1)
        self.receipt(1)
        current=self.episode(2)
        self.receipt(2,key='1'*64)
        self.sidecar.submit_subtitle.side_effect=lambda *args:self.receipt(2,key=current['sha256'],serial=2)
        first=self.export()
        self.assertEqual(first['state'],'READY',first)
        self.assertEqual([f['source'] for f in first['files']],['clean','clean'])
        before={p:p.stat().st_mtime_ns for p in self.dest.iterdir()}
        second=self.export()
        self.assertEqual(first['files'],second['files'])
        self.assertEqual(before,{p:p.stat().st_mtime_ns for p in self.dest.iterdir()})
        self.sidecar.submit_subtitle.assert_called_once_with(PID,current['relative_path'],'auto')

    def test_original_export_does_not_submit_or_use_clean_sources(self):
        self.episode(1)
        self.receipt(1)
        self.episode(2)
        self.receipt(2,key='2'*64)
        result=self.export('original')
        self.assertEqual(result['state'],'READY')
        self.assertEqual([f['source'] for f in result['files']],['original','original'])
        self.sidecar.submit_subtitle.assert_not_called()

    def test_pending_job_waits_and_failed_one_does_not_leak_raw_video(self):
        self.episode(1)
        self.receipt(1,'RUNNING')
        self.episode(2)
        self.receipt(2,'QUEUED')
        def finish(_):
            self.receipt(1)
            self.receipt(2,'FAILED')
        with patch('backend.local_exports.time.sleep',side_effect=finish) as tick:
            result=self.export()
        tick.assert_called_once()
        self.sidecar.submit_subtitle.assert_not_called()
        self.assertEqual(result['state'],'PARTIAL')
        self.assertEqual([f['source'] for f in result['files']],['clean'])
        self.assertIn('EP002',result['issues'])

    def test_export_during_batch_planning(self):
        out=self.episode(1)
        directory=self.data/'runtime/subtitle-batches'
        directory.mkdir()
        batch=dict(id='1'*32,pid=PID,episodes=['EP001'],device='cpu',created=1,planned=False,rows={})
        (directory/(batch['id']+'.json')).write_text(json.dumps(batch),'utf-8')
        self.sidecar.submit_subtitle.side_effect=lambda *args:self.receipt(1,key=out['sha256'])
        result=self.export()
        self.assertEqual(result['state'],'READY',result)
        self.assertEqual(result['files'][0]['source'],'clean')
        self.sidecar.submit_subtitle.assert_called_once_with(PID,out['relative_path'],'cpu')


class BatchTests(unittest.TestCase):
    def test_no_duplicate_during_transition_from_parts_to_saved_merge(self):
        service=Batches()
        service.lock=threading.Lock()
        service.pending=queue.Queue()
        service.jobs={}
        service.batches={}
        service.persist=Mock()
        service.public=dict
        service.inputs=lambda *args:(PARTS,copies.parts_sha256(PARTS))
        service.published_source=lambda *a,**k:(None,'0'*64,'EP009',None,copies.parts_sha256(PARTS))
        a=service.submit(PID,'','auto','EP009',parts=['a','b'])
        b=service.submit(PID,'saved','auto','EP009')
        self.assertEqual(a['id'],b['id'])
        self.assertEqual(service.pending.qsize(),1)
        self.assertFalse(copies.same_episode_source(a,'0'*64,copies.parts_sha256(PARTS[::-1])))
        service.jobs['other']=dict(a,id='other',episode_id='EP010',status='SUCCEEDED')
        service.jobs['seg']=dict(a,id='seg',segment_id='SEG0001',created=a['created']+1,status='FAILED')
        states=service.state_for(PID)['episode_states']
        self.assertEqual(states,{'EP009':'QUEUED','EP010':'SUCCEEDED'})


if __name__=='__main__':
    unittest.main()
