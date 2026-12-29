import json
import tempfile
import unittest
from pathlib import Path

from backend import native, response_schemas
from backend.data_home import initialize_home
from backend.input_budget import fit_request, input_cost
from backend.source_evidence_refs import local_evidence_ids
from backend.store import Store
from group_vehicle_asset_policy import KEY, POLICY, look_allows_person, looks_by_character


class TextHotPaths(unittest.TestCase):
    def test_estimator_matches_character_cost_and_exact_budget(self):
        for sample in ['abc', '中文。a', '\U0001f43a', '\ud800', '坐\n下\r"OK"', '']:
            text = json.dumps(sample, ensure_ascii=False)
            count = sum(ord(c) < 128 for c in text)
            expected = (count + 2) // 3 + sum(2 if ord(c) <= 65535 else 4 for c in text if ord(c) >= 128) + 64
            self.assertEqual(input_cost(sample, {'input_tokens': 5}), expected)
        def make(n):
            return dict(system='s', payload='集'*n, response_format={})
        size = input_cost(make(3), {'input_tokens': 1000})
        self.assertEqual(fit_request(make, 0, 8, {'input_tokens': size}, 'full'), make(3))
        self.assertEqual(fit_request(make, 0, 8, {'input_tokens': size-1}, 'full'), make(2))
        with self.assertRaisesRegex(ValueError, 'full'):
            fit_request(make, 0, 8, {'input_tokens': 1}, 'full')

    def test_draft_rows_do_not_share_mutable_results(self):
        ep = {'id': 'EP001', 'text': '1-1 日 内 客厅\n甲：坐吧。'}
        p = {'episodes':[ep]}
        rows = native.rows_for(p)
        before = rows[0].copy()
        rows[0]['draft'] = ''
        self.assertEqual(native.rows_for(p), [before])
        ep['text'] += '\n乙：好。'
        self.assertNotEqual(before['locked_version'], native.rows_for(p)[0]['locked_version'])

    def test_shared_and_individual_look_order(self):
        group = {'policy':POLICY, 'only_group_reference':True, 'member_count':2,
                 'members':[{'character_ref':'A'}, {'character_ref':'B'}]}
        shared = dict(asset_type='LOOK', parent_asset_id='G', definition={KEY:POLICY,'group_visual_policy':group})
        assets = [dict(asset_type='LOOK', parent_asset_id='A'), shared,
                  dict(asset_type='PROP', parent_asset_id='B'), dict(asset_type='LOOK', parent_asset_id='B')]
        owners = ('A', 'B', 'G', 'C')
        self.assertEqual(looks_by_character(assets, owners),
                         {k:[a for a in assets if look_allows_person(a,k)] for k in owners})
        group['member_count'] = 1
        self.assertEqual(looks_by_character(assets, ['G']), {'G':[shared]})
        with self.assertRaises(ValueError):
            looks_by_character(assets, owners)

    def test_local_evidence_and_legacy_schema_call(self):
        ids = ['P000001','P000002','P000003']
        refs = ['EP002:P000001', 'P000003', 'EP001:P000001-P000003', 'P000001', 'EP001:P000002']
        self.assertEqual(local_evidence_ids(refs, 'EP001', ids), [ids[2], *ids[:2]])
        self.assertEqual(response_schemas.obj(properties={'line':{}})['required'], ['line'])

    def test_text_admission_cannot_overwrite_video_and_full_load_upgrades(self):
        temp = Path('tests/work').resolve()
        temp.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=temp) as folder:
            initialize_home(folder)
            store = Store(folder)
            video = dict(id='V', project_id='P', kind='media_video', status='QUEUED',
                         episode_id='EP001', segment_id='SEG0001', request={'seed':74}, created_at=1)
            with store.project_write('P'):
                store.state['projects']['P'] = dict(id='P', version=1)
                store.state['jobs']['V'] = video
                store.save()
            for missing in (False, True):
                with store.project_write('P'):
                    if missing:
                        store.connection.execute('DELETE FROM job_search_projection WHERE job_id=?', ('V',))
                    store.load_text_jobs('P')
                    row = store.state['jobs']['V']
                    self.assertEqual((row['segment_id'],row['episode_id']), ('SEG0001','EP001'))
                    row['status'] = 'FAILED'
                    store.save()
                    store.load_scoped_jobs(ids=['V'])
                    restored = store.state['jobs']['V']
                    self.assertEqual(restored['request'], video['request'])
                    self.assertEqual(restored['status'], 'QUEUED')
