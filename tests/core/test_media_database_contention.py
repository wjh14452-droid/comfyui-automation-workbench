from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from backend.media import MediaService
from backend.engine import Engine
from backend.store import FlowError


class MediaDatabaseContentionTests(unittest.TestCase):
    def test_provider_stage_waits_for_busy_writer_and_appends_once(self):
        with tempfile.TemporaryDirectory(dir='tests/work') as tmp:
            engine = Engine(tmp, seed=False)
            store = engine.store
            with store._short_write() as db:
                db.execute("INSERT INTO jobs VALUES ('test-job','test-project','media_video','RUNNING','owner',NULL,0,'{}')")
            store.append_event('test-job','owner','dispatch_intent',{})
            store.append_event('test-job','owner','dispatch_started',{'physical':True})
            before = store.journal_snapshot('test-job')['event_count']
            with ThreadPoolExecutor() as pool:
                with closing(sqlite3.connect(store.path)) as blocker:
                    blocker.execute('BEGIN IMMEDIATE')
                    future = pool.submit(store.append_event,'test-job','owner','provider_stage',{'stage':'starting_sample'})
                    try:
                        # Exceed one acquisition attempt and leave the original send intact.
                        time.sleep(.65)
                        self.assertFalse(future.done())
                    finally:
                        blocker.rollback()
                    future.result(timeout=5)
            self.assertEqual(store.journal_snapshot('test-job')['event_count'],before+1)
            with store.read_context():
                rows = store.connection.execute(
                    "SELECT kind,count(*) FROM provider_events GROUP BY kind").fetchall()
            self.assertEqual(dict(rows),{'dispatch_intent':1,'dispatch_started':1,'provider_stage':1})
            with self.assertRaises(FlowError):
                store.append_event('test-job','old-owner','provider_stage',{'stage':'saving'})

    def test_success_receipt_remains_available_after_local_publish_busy(self):
        with tempfile.TemporaryDirectory(dir='tests/work') as tmp:
            engine = Engine(tmp, seed=False)
            media = MediaService(engine)
            output = {'status':'SUCCEEDED','outputs':[{'relative_path':'test.mp4'}]}
            job = {'id':'test-job'}
            with patch.object(engine.store,'append_event',side_effect=[sqlite3.OperationalError('database is locked'),None]) as append:
                with patch.object(media,'_finish',return_value='saved'):
                    with self.assertRaises(sqlite3.OperationalError) as caught:
                        media._publish_media_result(job, 'owner', output)
                    self.assertIs(caught.exception.retained_media_result, output)
                    self.assertEqual(media._publish_media_result(job,'owner',caught.exception.retained_media_result),'saved')
                    self.assertEqual([call.args[2] for call in append.call_args_list],['terminal','terminal'])
