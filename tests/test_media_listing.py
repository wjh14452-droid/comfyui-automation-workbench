"""Regression checks for the read-only media list paths."""
import hashlib
import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
from backend.data_home import initialize_home
from backend.library_file_cache import GalleryStamps, stamp, _entries
from backend.media import MediaService
from backend.media_routes import _card_jpeg
from backend.store import Store, FlowError


class MediaListingTests(unittest.TestCase):
    def setUp(self):
        base = Path('tests/work').resolve()
        base.mkdir(exist_ok=True, parents=True)
        temp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / 'media' / 'test.png'

    def test_stamp_reuse_change_and_strict_actions(self):
        self.path.parent.mkdir()
        self.path.write_bytes(b'one')
        sha = hashlib.sha256(b'one').hexdigest()
        engine = SimpleNamespace(store=SimpleNamespace(root=self.root))
        def listing():
            view = MediaService(engine)
            view._listing_checks = GalleryStamps(self.root, 'P')
            return view
        view = listing()
        view._file('media/test.png', sha)
        view._listing_checks.save()
        _entries.clear()
        with patch.object(MediaService, '_file_strict', side_effect=AssertionError('rehashing')):
            self.assertEqual(listing()._file('media/test.png', sha), (self.path, sha))
        with patch.object(MediaService, '_file_strict', return_value=(self.path,sha)) as strict:
            MediaService(engine)._file('media/test.png', sha)
            strict.assert_called_once()
        self.path.write_bytes(b'changed')
        with self.assertRaises(FlowError) as caught:
            listing()._file('media/test.png', sha)
        self.assertEqual(caught.exception.code, 'MEDIA_FILE_CHANGED')
        self.path.unlink()
        with self.assertRaises(FlowError):
            listing()._file('media/test.png', sha)

    def test_bad_manifest_and_wrong_hash_fail_closed(self):
        self.path.parent.mkdir()
        self.path.write_bytes(b'one')
        view = MediaService(SimpleNamespace(store=SimpleNamespace(root=self.root)))
        path = GalleryStamps(self.root, 'P').path
        path.parent.mkdir(parents=True)
        path.write_bytes(b'[')
        view._listing_checks = GalleryStamps(self.root, 'P')
        with self.assertRaises(FlowError):
            view._file('media/test.png', 'a' * 64)
        self.assertFalse(view._listing_checks.used)

    def test_card_is_bounded_and_never_replaces_original(self):
        self.path.parent.mkdir()
        Image.new('RGBA', (1080, 1920), 'red').save(self.path)
        old = self.path.read_bytes()
        data = _card_jpeg(self.path, stamp(self.path))
        with Image.open(BytesIO(data)) as card:
            self.assertEqual(card.size, (162,288))
        self.assertEqual(old, self.path.read_bytes())
        self.assertEqual([self.path], list(self.path.parent.iterdir()))
        Image.new('RGB', (640, 360), 'blue').save(self.path)
        self.assertNotEqual(data, _card_jpeg(self.path, stamp(self.path)))

    def test_media_index_tracks_output_lease_retry_and_delete(self):
        initialize_home(str(self.root))
        store = Store(str(self.root))
        provider = SimpleNamespace(execution_policy='managed')
        svc = MediaService(SimpleNamespace(store=store,provider=provider,
                         _public_job=lambda j: {'worker_disconnected':j['owner_id']!='worker'}))
        with store.project_write('P'):
            db = store.connection
            db.execute("INSERT INTO projects VALUES('P',1,?)",(json.dumps({'id':'P','episodes':[{'id':'EP001'}]}),))
            db.execute("UPDATE project_video_counts SET episode_totals=? WHERE project_id='P'", ('{"EP001":1}',))
            doc = dict(episode_id='EP001',segment_id='SEG0001',media_mode='real',created_at=1)
            db.execute("INSERT INTO jobs(id,project_id,kind,status,document,owner_id) VALUES('J','P','media_video','RUNNING',?,'worker')",(json.dumps(doc),))
        running=svc.video_status('P','EP001')
        self.assertFalse(running['progress']['J']['worker_disconnected'])
        doc['media_outputs']=[{'url':'/saved.mp4'}]
        with store.project_write('P'):
            store.connection.execute("UPDATE jobs SET document=?,status='SUCCEEDED' WHERE id='J'", (json.dumps(doc),))
        done=svc.video_status('P','EP001')
        self.assertNotEqual(running['episode_token'],done['episode_token'])
        self.assertEqual(done['episodes']['EP001']['finished'],1)
        with store.project_write('P'):
            store.connection.execute("UPDATE jobs SET status='QUEUED' WHERE id='J'")
        self.assertEqual(svc.video_status('P','EP001')['queue_summary']['queued'],1)
        with store.project_write('P'):
            store.connection.execute("DELETE FROM jobs WHERE id='J'")
        self.assertFalse(svc.video_status('P','EP001')['active'])

