"""Exercise the real request serializer, SSE reader, restore and publish path offline."""
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

from backend import storyboard_binding_codec as codec
from backend import storyboard_coverage as coverage
from backend import storyboard_source_bindings as actors
from backend.auto_workflow import AutoWorkflow
from backend.director_brief import MARKER
from backend.engine import Engine
from backend.provider import RealProvider
from backend.storyboard_scene_scope import pack_example
from backend.worker import Worker
from test_catalog_workflow_completion import CatalogFixture
from test_production_draft_transfer import production_draft, DIALOGUE, LOCATIONS


def as_issued(plan, payload):
    """Build a legal provider answer from a known plan, not from its local JSON schema."""
    # The generic fixture samples the first enum of the *whole episode*.
    # Simulate a responding model using only the final scene/page's menu.
    if 'appearance_candidates' in plan and 'appearance_candidate_binding_refs' in payload:
        plan['appearance_candidates']=[dict(binding_ref=ref,text_description='Offline test of the issued appearance.')
                                       for ref in payload['appearance_candidate_binding_refs']]
    choices = {turn['turn_ref']: turn['speech_choices'] for turn in payload['required_dialogue']}
    for item in plan['segments']:
        segment = item['segment']
        if (payload.get('shot_reference_scopes')
                and not any(s['prop_refs'] for s in payload['shot_reference_scopes'])
                and not any(r.get('asset_type')=='PROP' for r in payload['asset_roster'])):
            assert segment['end_state'].pop('prop_states') == []
        shots = segment.pop('shots')
        for i, shot in enumerate(shots):
            start = shot.pop('start')
            shot.pop('end')
            if i:
                shot['cut_at'] = start
            pack_example(shot, payload['shot_reference_scopes'])
            for speech in shot['dialogue']:
                turn = speech.pop('turn_ref')
                speech.pop('part_start')
                speech.pop('part_end')
                choice, = choices[turn]  # Test dialogues fit in one choice.
                speech['speech_ref'] = choice['speech_ref']
        segment['first_shot'] = shots[0]
        segment['following_shots'] = shots[1:]


class OfflineTransport(CatalogFixture):
    def __init__(self):
        super().__init__()
        self.records = []
        self.errors = []

    def dispatch(self, request, event_sink=None):
        frozen = deepcopy(request)
        reply = json.loads(super().dispatch(request)['raw'])
        # Source text can contain a string that happens to look like a short label.
        # Map only the fixture's known asset references, never invent speaker IDs.
        labels = codec.mapping(request)
        raw = json.dumps(reply, ensure_ascii=False)
        for canonical, short in labels.items():
            raw = raw.replace(canonical, short)
        response = json.loads(raw)

        def respond(req, timeout):
            body = json.loads(req.data)
            payload = json.loads(body['messages'][1]['content'])
            system = body['messages'][0]['content']
            wire = body['response_format']['json_schema']
            if wire['name']=='r52_asset_prompts_casting_v2':
                # Simulate the cast selection in the model response on the wire.
                # The shared catalog fixture is also used for legacy replies with no casting field.
                roster={item['asset']['asset_id']:item.get('casting_owner_id') for item in payload['assets']}
                assert any(roster.values())
                assert 'casting_gender' in system
                for item in response['prompts']:
                    owner=roster[item['asset_id']]
                    item['casting_gender']='female' if owner else ''
                    if owner:
                        item['image_prompt']='A female performer in the specified look. '+item['image_prompt']
            if wire['name']=='r52_catalog_wardrobe_scene_slots_v4':
                # The offline fixture creates canonical designs. Emit their actual
                # nested transport values before validating the live schema.
                designs={r['asset_id']:r for r in response.pop('new_assets')}
                for assignment in response['assignments']:
                    for phase in ('EARLY','MIDDLE','LATE'):
                        row=designs.pop(assignment[phase],None)
                        if row:
                            assignment[phase]={'source_ref':row['evidence'][0],'name':row['name'],
                                'wardrobe_base':row['definition']['wardrobe_base'],'color':row['definition']['color'],
                                'description':row['name']}
                assert not designs
                assert all(not r['look_refs'] for r in response['event_scene_reviews'])
                response.pop('event_scene_reviews')
                response['special_by_person']={who:dict.fromkeys(spec['cues'])
                                             for who,spec in payload['special_review'].items()}
            if request.get('sparse_catalog_v1'):
                from backend.catalog_sparse import project_candidate
                project_candidate(response, request['response_format']['json_schema']['schema'])
            if request.get('plan_contract') and not request.get('patch_contract'):
                as_issued(response, payload)
            if hasattr(self,'adapt_wire_response'):
                self.adapt_wire_response(response, payload, wire)
            try:
                Draft202012Validator(wire['schema']).validate(response)
            except Exception as exc:
                self.errors.append((wire['name'], str(exc)[:300]))
                raise
            self.records.append((wire['name'], frozen, system, payload, wire['schema']))
            content = json.dumps(response, ensure_ascii=False)
            split = len(content) // 2
            data = []
            for part in (content[:split], content[split:]):
                data.append({'choices': [{'delta': {'content': part}, 'finish_reason': None}]})
            data.append({'choices': [{'delta': {}, 'finish_reason': 'stop'}]})
            data.append({'choices': [], 'usage': {'completion_tokens': 1}})
            stream = ''.join('data: ' + json.dumps(x, ensure_ascii=False) + '\n\n' for x in data)
            result = io.BytesIO((stream + 'data: [DONE]\n\n').encode())
            result.headers = {'Content-Type': 'text/event-stream'}
            result.status = 200
            return result

        provider = RealProvider(lambda cfg: {**cfg, 'key': 'local-only-do-not-send',
                                              'endpoint': 'https://network-disabled.invalid/v1'})
        with patch('urllib.request.build_opener') as opener:
            opener.return_value.open.side_effect = respond
            reply = provider.dispatch(request)
            opener.return_value.open.assert_called_once()
        if frozen != request:
            raise AssertionError('wire conversion modified the frozen request')
        if event_sink:
            event_sink('content_chunk', {'text': reply['raw']})
            event_sink('terminal', reply)
        return reply


class TextPipelineContractTests(unittest.TestCase):
    def test_wire_schema_and_frozen_turns_survive_all_stages(self):
        work = Path(__file__).resolve().parents[1] / 'work'
        with (tempfile.TemporaryDirectory(dir=work) as tmp,
              patch('socket.socket.connect', side_effect=AssertionError('no network')),
              patch('socket.getaddrinfo', side_effect=AssertionError('no DNS'))):
            provider = OfflineTransport()
            engine = Engine(Path(tmp), provider=provider, seed=False)
            p = engine.create({'name': '传承档案', 'source_kind': 'production_draft',
                               'source_text': production_draft(), 'start_text_analysis': True})
            auto = AutoWorkflow(engine)
            with Worker(engine, provider=provider) as worker:
                for _ in range(65):
                    worker.run_once()
                    flow = auto.for_project(p['id'])
                    if flow['status'] != 'ACTIVE':
                        break
            self.assertFalse(provider.errors)
            self.assertEqual('COMPLETED', flow['status'], flow.get('error'))
            saved = engine._read_project(p['id'])
            cast_requests=[entry for entry in provider.records if entry[0]=='r52_asset_prompts_casting_v2']
            self.assertTrue(cast_requests)
            for _,_,_,payload,_ in cast_requests:
                for row in payload['assets']:
                    if row.get('casting_owner_id'):
                        stored=saved['asset_prompts'][row['asset']['asset_id']]
                        self.assertEqual('female',stored['api_casting_gender'])
                        self.assertTrue(stored['text'].startswith('A female performer in the specified look. '))
            names = {r[0] for r in provider.records}
            self.assertEqual(7, len(names), names)
            self.assertFalse(any('repair' in name for name in names))
            with engine.store.read_context():
                self.assertEqual(0, engine.store.connection.execute(
                    'SELECT count(*) FROM dispatches WHERE physical>0').fetchone()[0])
                self.assertEqual(0, engine.store.connection.execute(
                    "SELECT count(*) FROM jobs WHERE status!='SUCCEEDED'").fetchone()[0])

            boards = [r for r in provider.records if r[1].get('plan_contract')]
            self.assertEqual(len(LOCATIONS), len(boards))
            for _, request, system, payload, schema in boards:
                self.assertEqual(1, system.count(MARKER))
                self.assertTrue(payload['shot_reference_scopes'])
                self.assertIn('speech_ref', system)
                self.assertNotIn('part_start', system)
                self.assertNotIn('part_end', system)
                self.assertIn('first_shot', system)
                self.assertIn('following_shots', system)
                self.assertIn('cut_at', system)
                segment = schema['properties']['segments']['items']['properties']['segment']['properties']
                first = segment['first_shot']['properties']
                rest = segment['following_shots']
                self.assertEqual((1, 3), (rest['minItems'], rest['maxItems']))
                self.assertEqual({'cut_at'}, set(rest['items']['properties']) - set(first))
                self.assertFalse({'start', 'end', 'cut_at'} & set(first))
                self.assertIn('shot_references', first)
                self.assertIn('speech_ref', first['dialogue']['items']['properties'])
                self.assertEqual(request['payload']['source_units'], payload['source_units'])
                # No validation invariant may depend on prose surviving a prompt edit.
                edited = {**request, 'system': '改写过的分镜规则'}
                self.assertTrue(actors.enabled(edited))
                self.assertTrue(coverage.enabled(edited))
                with self.assertRaisesRegex(ValueError, 'P000004'):
                    coverage.check({'segments': []}, edited, check_actions=False)
                eid = payload['episode_id']
                turns = {v['turn_ref']: v for v in request['payload']['required_dialogue']}
                self.assertEqual(list(DIALOGUE[int(eid[2:])-1]),
                                 [(r['speaker'], r['text']) for r in turns.values()])
                tech = saved['storyboards'][eid]['technical']
                self.assertFalse(coverage.missing_actions(tech, edited))
                self.assertNotIn('BIND_Q', json.dumps(tech))
                lines = [line for item in tech['segments'] for shot in item['segment']['shots']
                         for line in shot['dialogue']]
                self.assertEqual(list(turns), [line['turn_ref'] for line in lines])
                self.assertEqual([r['text'] for r in turns.values()],
                                 [turns[v['turn_ref']]['text'][v['part_start']:v['part_end']] for v in lines])

    def test_archived_action_contract_still_works(self):
        old = {'system': coverage.MARKER + ' ' + actors.MARKER,
               'payload': {'source_units': [{'paragraph_id': 'P1', 'kind': 'action'}]}}
        self.assertEqual(['P1'], coverage.missing_actions({}, old))
        self.assertTrue(actors.enabled(old))
