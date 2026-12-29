import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import assets, native, storyboard_expansion
from backend.auto_workflow import AutoWorkflow
from backend.engine import Engine
from backend.store import FlowError
from backend.worker import Worker
from test_catalog_workflow_completion import CatalogFixture


LOCATIONS = ('客厅', '仓库', '柜台')
DIALOGUE = (
    (('方遥', '现在可以办了。'), ('罗晴', '我来登记。')),
    (('罗晴', '这册先放这里。'), ('方遥', '我随后核对。')),
    (('方遥', '登记册已收好。'), ('罗晴', '我再查一遍。')),
)


def production_draft():
    episodes = []
    for index, (location, dialogue) in enumerate(zip(LOCATIONS, DIALOGUE), 1):
        action = '从盒子取出铜钥匙打开档案柜。' if index == 1 else '把档案册放在桌上。'
        episodes.append(f'第{index}集\n{index}-1 {location} 日 内\n人物：方遥、罗晴\n▲方遥{action}\n'
                        + ''.join(f'{name}：{line}\n' for name, line in dialogue))
    return ''.join(episodes)


class ProductionDraftTransferTests(unittest.TestCase):

    def setUp(self):
        workspace = Path(__file__).resolve().parents[1] / 'work'
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory(dir=workspace)))
        for target in ('urllib.request.build_opener', 'socket.socket.connect', 'socket.getaddrinfo'):
            self.enterContext(patch(target, side_effect=AssertionError('network forbidden')))
        self.text = production_draft()

    def open_engine(self):
        provider = CatalogFixture()
        return Engine(self.directory, provider=provider, seed=False), provider

    def read_jobs(self, engine, pid):
        with engine.store.read_context():
            rows = engine.store.connection.execute('''
                SELECT jobs.id, jobs.kind, jobs.status,
                       json_extract(jobs.document, '$.episode_id') AS episode_id,
                       count(dispatches.job_id) AS dispatches,
                       coalesce(sum(dispatches.physical), 0) AS physical
                FROM jobs LEFT JOIN dispatches ON jobs.id = dispatches.job_id
                WHERE jobs.project_id = ? GROUP BY jobs.id ORDER BY jobs.rowid
            ''', (pid,)).fetchall()
        return [dict(row) for row in rows]

    def run_until(self, engine, provider, pid, condition):
        coordinator = AutoWorkflow(engine)
        with Worker(engine, provider=provider) as worker:
            for _ in range(80):
                worker.run_once()
                flow = coordinator.for_project(pid)
                project = engine._read_project(pid)
                if condition(flow, project):
                    return flow, project
                self.assertEqual('ACTIVE', flow['status'], flow)
        self.fail(f'制作稿流程未到验收点：{flow}')

    def assert_saved_episode(self, project, episode, location, dialogue):
        eid = episode['id']
        catalog = assets.catalog(project)
        relationships = project['relationships']['episodes'][eid]['scenes']
        self.assertEqual(1, len(relationships))
        scene = relationships[0]
        expected_place = f'{location}（内）'
        self.assertEqual(expected_place, scene['place'])
        self.assertEqual([('LOCATION', expected_place)],
                         [(catalog[aid]['asset_type'], catalog[aid]['name']) for aid in scene['location_refs']])
        self.assertEqual([block['id'] for block in native.structure(episode['text'])['blocks']],
                         scene['source_paragraph_ids'])
        people = {}
        for person in scene['people']:
            owner = catalog[person['person_ref']]
            self.assertEqual('CHARACTER', owner['asset_type'])
            self.assertTrue(person['look_refs'])
            for aid in person['look_refs']:
                self.assertEqual('LOOK', catalog[aid]['asset_type'])
                self.assertEqual(owner['asset_id'], catalog[aid]['parent_asset_id'])
            people[owner['name']] = owner['asset_id']
        self.assertEqual({name for name, _ in dialogue}, set(people))

        payload = native.storyboard_payload(project, eid)
        turns = {row['turn_ref']: row for row in payload['required_dialogue']}
        self.assertEqual([(people[name], text) for name, text in dialogue],
                         [(turn['speaker_ref'], turn['text']) for turn in turns.values()])
        board = project['storyboards'][eid]
        self.assertEqual(storyboard_expansion.PLAN_CONTRACT, board['contract'])
        self.assertTrue(board['technical']['done'])
        rows = storyboard_expansion.segment_rows(board)
        self.assertTrue(rows)
        fragments = []
        for sid, segment in rows:
            self.assertTrue(storyboard_expansion.expansion_matches(project, eid, sid, payload))
            for shot in segment['shots']:
                for line in shot['dialogue']:
                    turn = turns[line['turn_ref']]
                    speaker = line.get('speaker_choice') or line.get('speaker_ref') or turn['speaker_ref']
                    text = turn['text'][line['part_start']:line['part_end']]
                    if fragments and fragments[-1][0] == line['turn_ref']:
                        self.assertEqual(speaker, fragments[-1][1])
                        fragments[-1][2] += text
                    else:
                        fragments.append([line['turn_ref'], speaker, text])
        self.assertEqual(list(turns), [ref for ref, _, _ in fragments])
        self.assertEqual([(people[name], text) for name, text in dialogue],
                         [(speaker, text) for _, speaker, text in fragments])
        return len(rows)

    def test_production_draft_runs_through_text_completion_across_engine_restart(self):
        engine, provider = self.open_engine()
        project = engine.create({'name': '传承档案', 'source_kind': 'production_draft',
                                 'source_text': self.text, 'start_text_analysis': True})
        pid = project['id']
        coordinator = AutoWorkflow(engine)
        flow = coordinator.for_project(pid)
        self.assertEqual(('ACTIVE', 'plan'), (flow['status'], flow['stage']))
        self.assertTrue(project['draft']['confirmed'])
        self.assertEqual(self.text, project['draft']['text'])
        self.assertEqual(self.text, project['source']['text'])
        self.assertEqual([], self.read_jobs(engine, pid))
        with self.assertRaises(FlowError) as duplicate:
            coordinator.start(pid, project['version'])
        self.assertEqual('AUTO_FLOW_EXISTS', duplicate.exception.code)

        checkpoint, partial = self.run_until(engine, provider, pid, lambda flow, saved:
            flow['stage'] == 'storyboard' and 0 < len(saved['storyboards']) < len(LOCATIONS))
        completed_ids = set(partial['storyboards'])
        finished_jobs = {eid: partial['storyboards'][eid]['summary']['job_id'] for eid in completed_ids}
        before = [job for job in self.read_jobs(engine, pid)
                  if job['kind'] == 'storyboard' and job['episode_id'] in completed_ids]
        published = {row['id']: row['dispatches'] for row in before if row['id'] in finished_jobs.values()}
        self.assertEqual({job_id: 1 for job_id in finished_jobs.values()}, published)

        engine, provider = self.open_engine()
        persisted = AutoWorkflow(engine).for_project(pid)
        self.assertEqual((checkpoint['id'], checkpoint['stage']), (persisted['id'], persisted['stage']))
        self.assertEqual(0, provider.calls)
        final, saved = self.run_until(engine, provider, pid, lambda flow, _: flow['status'] == 'COMPLETED')
        self.assertEqual((checkpoint['id'], 'COMPLETED', 'images', 'text'),
                         (final['id'], final['status'], final['stage'], final['completed_scope']))
        self.assertEqual(saved['draft']['confirmed_version'], final['completed_draft_version'])
        self.assertIsNone(final['error'])
        self.assertEqual(finished_jobs, {eid: saved['storyboards'][eid]['summary']['job_id'] for eid in completed_ids})
        self.assertEqual(self.text, saved['source']['text'])
        self.assertEqual(self.text, saved['draft']['text'])
        self.assertEqual(['EP001', 'EP002', 'EP003'], [ep['id'] for ep in saved['episodes']])
        self.assertEqual(['PROP_KEY'], [item['asset_id'] for item in saved['prop_selection']['selected']])

        prompts = assets.prompt_rows(saved)
        drawable = [row for row in prompts.values() if row['available']]
        self.assertTrue(drawable)
        self.assertTrue(all(row['status'] == 'current' for row in drawable))
        expanded = sum(self.assert_saved_episode(saved, episode, place, dialogue)
                       for episode, place, dialogue in zip(saved['episodes'], LOCATIONS, DIALOGUE))
        self.assertEqual({'episodes': 3, 'assets': len(saved['assets']), 'scenes': 3,
                          'asset_prompts': len(drawable), 'storyboards': 3, 'video_prompts': expanded}, final['text_totals'])

        jobs = self.read_jobs(engine, pid)
        self.assertEqual(before, [job for job in jobs if job['kind'] == 'storyboard' and job['episode_id'] in completed_ids])
        self.assertFalse(any(job['kind'].startswith('media_') or job['physical'] for job in jobs))
        self.assertFalse(any(job['kind'] in ('arrange', 'source_polish', 'dialogue_review', 'dialogue_repair') for job in jobs))
        self.assertTrue({'plan_catalog', 'plan_rel_batch', 'asset_prompts', 'storyboard', 'video_prompts'}
                        <= {job['kind'] for job in jobs if job['status'] == 'SUCCEEDED'})
        with Worker(engine, provider=provider) as worker:
            self.assertFalse(worker.run_once())
        self.assertEqual(jobs, self.read_jobs(engine, pid))

    def test_import_only_preserves_draft_without_starting_flow(self):
        engine, _ = self.open_engine()
        draft = engine.create({'name': '仅导入制作稿', 'source_kind': 'production_draft', 'source_text': self.text})
        self.assertEqual(self.text, draft['draft']['text'])
        self.assertTrue(draft['draft']['confirmed'])
        self.assertIsNone(AutoWorkflow(engine).for_project(draft['id']))
        raw = engine.create({'name': '原稿入口', 'source_kind': 'raw', 'source_text': self.text})
        self.assertFalse(raw['draft']['confirmed'])
        flow = AutoWorkflow(engine).start(raw['id'], raw['version'])
        self.assertEqual(('ACTIVE', 'draft'), (flow['status'], flow['stage']))
        with self.assertRaises(FlowError) as incompatible:
            engine.create({'source_kind': 'raw', 'source_text': self.text, 'start_text_analysis': True})
        self.assertEqual('INVALID_TEXT_START', incompatible.exception.code)

    def test_draft_and_flow_roll_back_together_on_start_failure(self):
        engine, _ = self.open_engine()
        start = AutoWorkflow.start

        def fail_after_register(flow, *args, **kwargs):
            start(flow, *args, **kwargs)
            raise FlowError('FIXTURE_START_FAILURE', 'test rollback')

        with patch.object(AutoWorkflow, 'start', fail_after_register), self.assertRaises(FlowError) as raised:
            engine.create({'name': '事务回滚', 'source_kind': 'production_draft',
                           'source_text': self.text, 'start_text_analysis': True})
        self.assertEqual('FIXTURE_START_FAILURE', raised.exception.code)
        reopened, _ = self.open_engine()
        with reopened.store.read_context():
            db = reopened.store.connection
            self.assertEqual(0, db.execute('SELECT count(*) FROM projects').fetchone()[0])
            self.assertEqual(0, db.execute('SELECT count(*) FROM jobs').fetchone()[0])
            flows = db.execute("SELECT json_extract(value, '$.auto_flows') FROM meta WHERE key='workbench'").fetchone()
            self.assertIn(flows[0] if flows else None, (None, '{}'))


if __name__ == '__main__':
    unittest.main()
