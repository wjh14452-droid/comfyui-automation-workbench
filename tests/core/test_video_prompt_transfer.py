import copy
import json
import re
import sqlite3
import unittest
from contextlib import closing, nullcontext
from types import SimpleNamespace
from unittest.mock import patch

from backend import shot_text_literals, storyboard_binding_codec, storyboard_cut_points
from backend import storyboard_expansion as expansion
from backend import flow_prompts
from backend.video_model_prompt import assemble
from backend.video_prompt_language import validate_prompt


class VideoPromptTransferTests(unittest.TestCase):
    def test_scoped_transport_masks_lettering_owned_by_an_unissued_shot(self):
        lettering = {'id': 'TEXT_1', 'text': '已到账', 'carrier': 'phone'}
        row = {'segment_id': 'SEG0001', 'repair_shot_keys': ['1'],
               'plan': {'shots': [{'director_plan': '手机显示已到账。'}, {'director_plan': '手机显示已到账。'}]},
               'shot_identity_scope': [{}, {}],
               'shot_text_directory': {'1': [lettering], '2': [lettering]},
               'text_shot_candidates': {'TEXT_1': ['1', '2']},
               '_locked_text_shot_choices': {'TEXT_1': '2'},
               'required_visual_actions': {'source_actions': {'1': ['手机显示已到账。'], '2': ['第二镜动作。']}}}
        request = {'shot_authority_contract': shot_text_literals.CONTRACT,
                   'payload': {'task': 'video_prompts', 'segments': [row]}}
        before = copy.deepcopy(request)
        outgoing = storyboard_cut_points.outgoing(storyboard_binding_codec.outgoing(expansion.outgoing(request)))
        sent = outgoing['payload']['segments'][0]
        self.assertEqual({'1'}, set(sent['plan']['shots']))
        self.assertEqual({}, sent['shot_text_directory'])
        self.assertNotIn('TEXT_1', str(sent))
        self.assertNotIn('已到账', str(sent))
        self.assertIn('assigned elsewhere', sent['plan']['shots']['1']['director_plan'])
        self.assertEqual({'1'}, set(sent['required_visual_actions']['source_actions']))
        self.assertEqual(before, request)

    def test_translated_shot_matches_final_non_latin_language_gate(self):
        episode = 'EP001'
        sid = 'SEG0001'
        segment = {'shots': [{'director_plan': '她打开门。', 'visible_characters': []}]}
        project = {'storyboards': {episode: {'technical': {'segments': [{'segment_id': sid, 'segment': segment}]}}}}
        request = {'shot_authority_contract': shot_text_literals.CONTRACT,
                   'payload': {'segments': [{'segment_id': sid, 'plan': segment, 'shot_text_directory': {}}]}}
        for text in ('The visitor opens 門.', 'The visitor opens ドア.', 'The visitor opens дверь.'):
            with self.subTest(text=text):
                response = {'episode_id': episode, 'segments': [{'segment_id': sid, 'shots': {'1': text},
                            'summary': 'The visitor arrives.', 'overall_soundscape': 'Room tone.'}]}
                result = expansion.parse(response, episode, [sid], project, request=request,
                                         response_contract=expansion.TRANSLATED_RESPONSE_CONTRACT)
                self.assertEqual([sid], result['missing_segment_ids'])
                self.assertIn('NON_ENGLISH_VISUAL_ACTION', {issue['code'] for issue in result['issues']})

    def test_late_result_cannot_overwrite_a_current_segment(self):
        episode = 'EP001'
        first, second = 'SEG0001', 'SEG0002'
        plan = {'shots': [{'dialogue': [], 'visible_characters': [], 'director_plan': '她打开门。'}]}
        contexts = {sid: {'segment_id': sid, 'plan': plan, 'dialogue': [], 'bindings': []} for sid in (first, second)}
        stamps = {sid: expansion.context_fingerprint(context) for sid, context in contexts.items()}

        def result(sid, text):
            return {'segment_id': sid, 'shots': [{'shot_index': 1, 'video_direction': text}],
                    'summary': 'The visitor arrives.', 'overall_soundscape': 'Room tone.',
                    'response_contract': expansion.TRANSLATED_RESPONSE_CONTRACT}

        saved = {'input_sha256': stamps[first], 'source_job_id': 'newer-job',
                 'result': result(first, 'The visitor opens the door carefully.')}
        board = {'contract': expansion.PLAN_CONTRACT, 'confirmed_version': 'draft-v1',
                 'technical': {'segments': [{'segment_id': sid, 'segment': plan} for sid in (first, second)]},
                 'prompt_expansion': {first: copy.deepcopy(saved)}}
        project = {'draft': {'confirmed_version': 'draft-v1'}, 'storyboards': {episode: board}}
        job = {'episode_id': episode, 'id': 'late-job', 'expansion_input_sha256': stamps}
        parsed = {'segments': {sid: result(sid, 'The visitor opens the door.') for sid in (first, second)}}
        with patch.object(expansion.native, 'storyboard_request', return_value={'payload': {}}), patch.object(
                expansion, 'segment_context', side_effect=lambda p, eid, sid, payload: contexts[sid]):
            self.assertEqual([second], expansion.apply(project, job, parsed))
        self.assertEqual(saved, board['prompt_expansion'][first])
        self.assertEqual('late-job', board['prompt_expansion'][second]['source_job_id'])

    def run_graph_with_new_saved_rows(self, *, unknown_sid=None, all_ready=False, prior_to_plan=False):
        from backend.langgraph_runtime import activate
        activate()
        try:
            from backend import langgraph_text
        except ModuleNotFoundError as exc:
            if exc.name.startswith('langgraph'):
                self.skipTest('LangGraph is not installed in this runtime.')
            raise
        episode, first, second = 'EP001', 'SEG0001', 'SEG0002'
        plan = {'shots': [{'dialogue': [], 'visible_characters': [], 'director_plan': '她打开门。'}]}
        board = {'contract': expansion.PLAN_CONTRACT, 'confirmed_version': 'draft-v1',
                 'technical': {'segments': [{'segment_id': sid, 'segment': plan} for sid in (first, second)]},
                 'prompt_expansion': {}}
        project = {'id': 'P', 'version': 7, 'draft': {'confirmed_version': 'draft-v1'},
                   'storyboards': {episode: board}}
        saved = board['prompt_expansion']
        requests = []

        def accept(sid):
            saved[sid] = {'input_sha256': sid, 'result': {'segment_id': sid,
                'shots': [{'shot_index': 1, 'video_direction': 'The visitor opens the door.'}],
                'summary': 'The visitor arrives.', 'overall_soundscape': 'Room tone.',
                'response_contract': expansion.TRANSLATED_RESPONSE_CONTRACT}}

        reads = iter(('plan', 'submit', 'verify'))

        def read_project(engine, pid):
            phase = next(reads)
            if phase == 'submit' or (phase == 'plan' and prior_to_plan):
                accept(first)
                if all_ready:
                    accept(second)
                else:
                    saved[second] = {'input_sha256': second, 'result': {}}
            return project

        def start_job(pid, body):
            requests.append(body['segment_ids'])
            for sid in body['segment_ids']:
                accept(sid)
            return {'job': {'id': 'NEW'}}

        with closing(sqlite3.connect(':memory:')) as connection:
            connection.row_factory = sqlite3.Row
            connection.executescript('''
                CREATE TABLE request_receipts(project_id TEXT, request_id TEXT, job_id TEXT);
                CREATE TABLE jobs(id TEXT, project_id TEXT, kind TEXT, status TEXT, document TEXT);
            ''')
            if unknown_sid:
                connection.execute('INSERT INTO jobs VALUES (?, ?, ?, ?, ?)',
                    ('UNKNOWN_JOB', 'P', 'video_prompts', 'UNKNOWN',
                     json.dumps({'episode_id': episode, 'segment_ids': [unknown_sid]})))
            store = SimpleNamespace(connection=connection, read_context=nullcontext,
                                    project_write=lambda pid: nullcontext(), project=lambda pid: project)
            engine = SimpleNamespace(store=store, provider=SimpleNamespace(profile=lambda: {'mode': 'fixture'}),
                                     start_job=start_job)
            with patch.object(langgraph_text, 'read_project', side_effect=read_project), patch.object(
                    langgraph_text, '_checked_payload', return_value={}), patch.object(
                    langgraph_text, '_wait', return_value={'id': 'NEW', 'status': 'SUCCEEDED'}), patch.object(
                    expansion, 'validation_payload', return_value={}), patch.object(
                    expansion, 'segment_fingerprint', side_effect=lambda project, eid, sid, payload: sid):
                graph = langgraph_text._graph(engine, None, 0.1, None)
                state = {'project_id': 'P', 'episode_id': episode, 'run_id': 'auto-flow:test',
                         'segment_ids': [first, second]}
                if unknown_sid == second:
                    with self.assertRaises(langgraph_text.ExpansionReceiptBlocked) as blocked:
                        graph.invoke(state)
                    self.assertEqual('UNKNOWN_JOB', blocked.exception.job_id)
                    self.assertEqual([], requests)
                else:
                    result = graph.invoke(state)
                    self.assertEqual([first, second], result['ready_segments'])
                    self.assertEqual([] if all_ready else [[second]], requests)
            if unknown_sid:
                self.assertEqual('UNKNOWN', connection.execute(
                    'SELECT status FROM jobs WHERE id=?', ('UNKNOWN_JOB',)).fetchone()[0])

    def test_prompt_graph_sends_only_unsaved_rows_and_keeps_unknown_receipts(self):
        self.run_graph_with_new_saved_rows(unknown_sid='SEG0001')
        self.run_graph_with_new_saved_rows(unknown_sid='SEG0002')
        self.run_graph_with_new_saved_rows(all_ready=True)
        self.run_graph_with_new_saved_rows(prior_to_plan=True)

    def test_no_publishable_rows_are_a_format_failure_with_preserved_coverage(self):
        segment = {'shots': [{'director_plan': '她打开门。'}]}
        job = {'kind': 'video_prompts', 'episode_id': 'EP001', 'segment_ids': ['SEG0001'],
               'input_snapshot': {'storyboards': {'EP001': {'technical': {'segments': [segment]}}}}}
        with self.assertRaisesRegex(ValueError, '没有可保存'):
            flow_prompts.parse(job, {'episode_id': 'EP001', 'segments': []}, False)
        coverage = job['expansion_coverage']
        self.assertEqual(['SEG0001'], coverage['missing_segment_ids'])
        self.assertEqual([], coverage['applied_segment_ids'])
        self.assertEqual([{'code': 'EMPTY_EXPANSION'}], coverage['issues'])
        self.assertFalse(coverage['complete'])

    def test_final_validator_rejects_lost_extra_or_reordered_silent_shots(self):
        wire = {'segment': {'shots': [{'dialogue': []}, {'dialogue': []}]}, 'dialogue': []}
        opening = '[Shot 1]\nThe camera holds on the window.\n'
        ending = '[Shot 2]\nA door swings inward.\n'
        validate_prompt(opening + ending, wire)
        for prompt in (opening, ending + opening, opening + ending + ending,
                       opening + ending.replace('[Shot 2]', '[Shot 3]')):
            with self.subTest(prompt=prompt), self.assertRaisesRegex(ValueError, '镜头编号、顺序或数量'):
                validate_prompt(prompt, wire)

    def test_manual_silent_shot_edit_retains_frozen_cut_points(self):
        def shot(start, end, original, direction):
            return {'start': start, 'end': end, 'scene_ref': 'LOC_A', 'dialogue': [],
                    'visible_characters': [], 'director_plan': original, 'video_direction': direction}

        wire = {'segment': {'shots': [shot(0, 4, '白天，镜头停在窗口。', 'Day, the camera holds on the window.'),
                                     shot(4, 10, '白天，门向里打开。', 'Day, the door swings inward.')],
                'video_prompt_fields': {'response_contract': expansion.TRANSLATED_RESPONSE_CONTRACT,
                    'summary': '[reference generation] A door opens.', 'overall_soundscape': 'Room tone.'}},
                'dialogue': [], 'image_directory': [{'asset_id': 'LOC_A', 'asset_type': 'LOCATION'}]}
        _, baseline = assemble(wire, 'Project visual style: photographic realism.', '16:9', 1)
        manual = baseline.replace('the door swings inward.', 'the door swings inward and catches on the rug.')
        _, final = assemble(wire, 'Project visual style: photographic realism.', '16:9', 1, manual_text=manual)
        self.assertIn('the door swings inward and catches on the rug.', final)
        self.assertEqual(['[Shot 1]', '[Shot 2] At 00:04.000,'], re.findall(r'^\[Shot \d+\].*$', final, re.M))

    def test_same_source_lettering_requires_one_shot_but_repeated_source_does_not(self):
        plan = {'shots': [{'source_paragraph_ids': ['P'], 'director_plan': '手机显示已到账。'},
                          {'source_paragraph_ids': ['P'], 'director_plan': '手机特写，显示已到账。'}]}
        payload = {'source_units': [{'paragraph_id': 'P', 'kind': 'action', 'text': '手机显示“已到账”。'}]}
        directory, choices = shot_text_literals.directory({}, 'EP001', plan, payload, with_choices=True)
        self.assertEqual({'TEXT_1': ['1', '2']}, choices)
        chosen = shot_text_literals.select_directory(directory, choices, {'TEXT_1': '2'})
        self.assertEqual(['2'], list(chosen))
        entry = {'segment_id': 'SEG0001', 'plan': plan, 'shot_identity_scope': [{}, {}],
                 'shot_text_directory': directory, 'text_shot_candidates': choices}
        transport = expansion.outgoing({'shot_authority_contract': shot_text_literals.CONTRACT,
              'payload': {'task': 'video_prompts', 'segments': [entry]}})['payload']['segments'][0]
        self.assertNotIn('{{TEXT_1}}', str(transport['plan']))
        self.assertNotIn('已到账', str(transport['plan']))

        repeated = copy.deepcopy(payload)
        repeated['source_units'][0]['text'] += '稍后另一部手机显示“已到账”。'
        directory, choices = shot_text_literals.directory({}, 'EP001', plan, repeated, with_choices=True)
        self.assertEqual({}, choices)
        self.assertEqual(['1', '2'], list(directory))
        self.assertEqual({}, shot_text_literals.cross_index([('S1', plan), ('S2', plan)], repeated, {}))

        separate = copy.deepcopy(payload)
        separate['source_units'].append({'paragraph_id': 'Q', 'kind': 'action', 'text': '手机显示“已到账”。'})
        split_plan = {'shots': [plan['shots'][0], {**plan['shots'][1], 'source_paragraph_ids': ['Q']}]}
        directory, choices = shot_text_literals.directory({}, 'EP001', split_plan, separate, with_choices=True)
        self.assertEqual({}, choices)
        self.assertEqual(['P', 'Q'], [rows[0]['source_paragraph_id'] for rows in directory.values()])

    def test_cross_segment_lettering_cannot_be_chosen_by_an_unissued_response_row(self):
        ids = ['SEG0001', 'SEG0002']
        plan = {'shots': [{'director_plan': 'The display stays in frame.', 'visible_characters': []}]}
        key = 'CROSS_1'
        options = {key: [f'{sid}#1' for sid in ids]}
        local = {key: {'id': 'TEXT_1', 'text': '已到账', 'carrier': 'phone', 'source_paragraph_id': 'P'}}
        entries = [{'segment_id': sid, '_cross_text_dependencies': options, '_cross_text_local': local,
                    'cross_text_candidates': options if sid == ids[0] else {}} for sid in ids]
        request = {'payload': {'segments': entries}, 'shot_authority_contract': shot_text_literals.CONTRACT}
        snapshot = {'storyboards': {'EP001': {'technical': {'segments': [
            {'segment_id': sid, 'segment': plan} for sid in ids]}}}}
        response = {'episode_id': 'EP001', 'segments': [{'segment_id': sid, 'shots': {'1': 'The display stays in frame.'},
                     'summary': 'The phone lights up.', 'overall_soundscape': 'Room tone.'} for sid in ids]}
        response['segments'][1]['cross_text_choices'] = {key: 'SEG0002#1'}
        archived = {'episode_id': 'EP001', 'request': request, 'raw': json.dumps(response)}
        self.assertEqual({}, expansion._prior_cross_choices(archived))
        result = expansion.parse(response, 'EP001', ids, snapshot, request=request,
                                 response_contract=expansion.TRANSLATED_RESPONSE_CONTRACT)
        self.assertEqual(ids, result['missing_segment_ids'])
        response['segments'][0]['cross_text_choices'] = response['segments'][1].pop('cross_text_choices')
        archived['raw'] = json.dumps(response)
        self.assertEqual({key: 'SEG0002#1'}, expansion._prior_cross_choices(archived))
        result = expansion.parse(response, 'EP001', ids, snapshot, request=request,
                                 response_contract=expansion.TRANSLATED_RESPONSE_CONTRACT)
        self.assertEqual([], result['missing_segment_ids'])


if __name__ == '__main__':
    unittest.main()
