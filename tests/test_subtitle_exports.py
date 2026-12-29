"""Offline checks for batch and per-episode source selection."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import subtitle_exports as exports

PID = 'PRJ_' + '1' * 32
EID = 'EP007'
PARTS = [
    {'relative_path':'media/JOB_a/video1.mp4', 'sha256':'a'*64, 'duration':1.0},
    {'relative_path':'media/JOB_b/video2.mp4', 'sha256':'b'*64, 'duration':1.0},
]
OUTPUT = {'sha256':'f'*64, 'duration':2.0, 'width':720, 'height':1280}


class TestSubtitleExports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name).resolve()
        self.original = self.data/'episode.mp4'
        self.folder = self.data/'runtime/subtitle-jobs'
        self.folder.mkdir(parents=True)
        self.root = self.data/'out'
        (self.root/PID).mkdir(parents=True)
        root = patch.object(exports, 'output_root', return_value=self.root)
        root.start()
        self.addCleanup(root.stop)
        probe = patch.object(exports, '_probe', return_value=dict(OUTPUT, streams=[{'codec_type':'audio'}]))
        self.probe = probe.start()
        self.addCleanup(probe.stop)

    def receipt(self, n=1, **changes):
        jid = f'{n:08x}' + 'e'*24
        file = self.root/PID/f'{EID}_整集_去字幕_{jid[:8]}.mp4'
        file.write_bytes(b'fake')
        row = dict(id=jid, project_id=PID, episode_id=EID, created=n, status='SUCCEEDED',
                   segment_id=None, source_parts=['1','2'], source_sha256=exports.parts_sha256(PARTS),
                   result=dict(path=str(file), audio_tracks=1, duration=2.0))
        row.update(changes)
        (self.folder/(jid+'.json')).write_text(json.dumps(row), encoding='utf-8')
        return file

    def choose(self, parts=PARTS, variant=exports.DEFAULT_VARIANT):
        return exports.SubtitleIndex(self.data,PID,variant).choose(EID,self.original,OUTPUT,parts)

    def test_existing_receipt_format_and_order(self):
        legacy=[dict(relative_path=f['relative_path'],sha256=f['sha256']) for f in PARTS]
        digest=hashlib.sha256(json.dumps(legacy,sort_keys=True).encode()).hexdigest()
        self.assertEqual(exports.parts_sha256(PARTS),digest)
        file=self.receipt(source_sha256=digest)
        self.assertEqual(self.choose().path,file)
        self.assertEqual(self.choose(PARTS[::-1]).reason,'outdated')
        self.assertEqual(self.choose([PARTS[0],dict(PARTS[1],sha256='c'*64)]).reason,'outdated')
        self.assertEqual(self.choose(variant='original').path,self.original)
        self.assertEqual(self.probe.call_count,1)

    def test_merged_export_matches_by_hash(self):
        self.receipt(source_parts=None,source_sha256='e'*64)
        self.assertEqual(self.choose().reason,'outdated')
        self.receipt(2,source_parts=None,source_sha256=OUTPUT['sha256'])
        self.assertEqual(self.choose([]).reason,'clean')

    def test_only_full_episodes_in_same_project(self):
        self.receipt(1,project_id='PRJ_'+'0'*32)
        self.receipt(2,episode_id='EP008')
        self.receipt(3,segment_id='SEG0001')
        self.assertEqual(self.choose().reason,'unscanned')

    def test_result_scope_and_media_checks(self):
        other=self.data/'EP007_整集_去字幕_00000001.mp4'
        other.write_bytes(b'bad')
        self.receipt(result=dict(path=str(other)))
        self.assertEqual(self.choose().reason,'unavailable')
        self.probe.assert_not_called()
        file=self.receipt(2)
        self.probe.return_value=dict(OUTPUT,duration=20)
        self.assertEqual(self.choose().reason,'unavailable')
        file.unlink()
        self.assertEqual(self.choose().path,self.original)

    def test_no_subtitles_and_incomplete(self):
        for n,(status,reason) in enumerate([('NO_SUBTITLES','no_subtitles'),('FAILED','failed'),
                                          ('QUEUED','pending'),('RUNNING','pending')],1):
            self.receipt(n,status=status,result=None)
            result=self.choose()
            self.assertEqual((result.path,result.digest,result.reason),(self.original,OUTPUT['sha256'],reason))
        self.probe.assert_not_called()

    def test_newest_usable_copy(self):
        old=self.receipt()
        new=self.receipt(2)
        self.assertEqual(self.choose().path,new)
        new.unlink()
        self.assertEqual(self.choose().path,old)


if __name__=='__main__':
    unittest.main()
