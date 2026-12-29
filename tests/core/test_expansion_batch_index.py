import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from backend import storyboard_expansion as expansion


class ExpansionBatchIndexTests(unittest.TestCase):
    def setUp(self):
        self.ids=[f'SEG{i:04d}' for i in range(1,13)]
        assets=[]
        bindings=[]
        dialogue=[]
        rows=[]
        for i,sid in enumerate(self.ids):
            person,look,place,binding=(f'CHR_{i}',f'LOOK_{i}',f'LOC_{i}',f'BIND_{i}')
            assets.extend([dict(asset_id=person,asset_type='CHARACTER'),dict(asset_id=look,asset_type='LOOK',parent_asset_id=person),
                           dict(asset_id=place,asset_type='LOCATION')])
            bindings.append(dict(binding_ref=binding,person_ref=person,look_ref=look))
            turn=f'D{i}'
            dialogue.append(dict(turn_ref=turn,text='原话。',pause_candidate_offsets=[2]))
            line=dict(turn_ref=turn)
            if i==len(self.ids)-1:
                line['addressee_ref']='CHR_0'
            shot=dict(director_plan=f'{binding} nods.',source_paragraph_ids=[f'P{i}'],scene_ref=place,
                      visible_characters=[{'binding_ref':binding}],dialogue=[line],prop_refs=[])
            rows.append(dict(segment_id=sid,segment=dict(shots=[shot],end_state={'prop_states':[place]})))
        # All grouped directories preserve source order even with repeated IDs.
        dialogue.append(dict(turn_ref='D0',text='另一条同编号原始记录。'))
        bindings.append(dict(bindings[0],text_description='第二条'))
        self.payload=dict(visual_binding_directory=list(reversed(bindings)),required_dialogue=list(reversed(dialogue)),
                          locked_appearance_descriptions=list(reversed(bindings)))
        self.board=dict(contract=expansion.PLAN_CONTRACT,confirmed_version='v1',technical={
            'segments':rows,'appearance_candidates':bindings})
        self.project=dict(episodes=[{'id':'EP1'}],storyboards={'EP1':self.board},assets=list(reversed(assets)),
                          project_type='overseas',draft={'confirmed_version':'v1'})
        self.native={'payload':self.payload}

    def test_request_matches_serialized_single_segment_scans_and_preserves_context_isolation(self):
        order=self.ids[::2]+self.ids[1::2]
        args=(self.project,'EP1',order)
        with patch.object(expansion,'_batch_payload',side_effect=lambda payload,rows,count:payload):
            reference=expansion.request(*args,native_request=self.native)
        current=expansion.request(*args,native_request=self.native)
        self.assertEqual(json.dumps(current,ensure_ascii=False),json.dumps(reference,ensure_ascii=False))
        contexts=expansion.request_contexts(current,self.project)
        for sid in order:
            expected=expansion.segment_context(self.project,'EP1',sid,self.payload)
            self.assertEqual(contexts[sid],expected)
            self.assertEqual(contexts[sid]['dialogue_recipient_policy'],'V1')
            self.assertEqual(expansion.context_fingerprint(contexts[sid]),expansion.segment_fingerprint(self.project,'EP1',sid,self.payload))
        self.assertEqual([line['text'] for line in contexts[self.ids[0]]['dialogue']],['另一条同编号原始记录。','原话。'])
        contexts[self.ids[0]]['assets'][0]['name']='修改返回结果'
        self.assertFalse(any(a.get('name')=='修改返回结果' for a in self.project['assets']))

    def test_save_retry_and_staleness_recompute_only_the_current_operation(self):
        hashes={sid:expansion.segment_fingerprint(self.project,'EP1',sid,self.payload) for sid in self.ids}
        job=dict(id='first',episode_id='EP1',segment_ids=self.ids,expansion_input_sha256=hashes)
        results={sid:dict(segment_id=sid,shots=[dict(shot_index=1,video_direction='The actor nods.')],
                          summary='A glance.',retention_analysis='Held.',overall_soundscape='Room tone.') for sid in self.ids}
        parsed=dict(segments=results)
        with patch.object(expansion.native,'storyboard_request',return_value=self.native):
            self.assertEqual(expansion.apply(self.project,job,parsed),self.ids)
            self.assertTrue(expansion.inputs_current(self.project,job))
            self.assertEqual(expansion.missing_segments(self.project,'EP1'),[])
            self.assertTrue(expansion.job_applied(self.project,job))
            self.assertEqual(expansion.apply(self.project,dict(job,id='second'),parsed),[])
            self.assertEqual(expansion.apply(self.project,job,parsed),self.ids)
            saved=self.board['prompt_expansion']
            saved[self.ids[1]]['result']['shots'][0]['video_direction']=''
            self.assertEqual(expansion.missing_segments(self.project,'EP1'),[self.ids[1]])
            self.assertEqual(expansion.apply(self.project,dict(job,id='repair'),parsed),[self.ids[1]])
            original=deepcopy(saved)
            self.payload['required_dialogue'][-1]['text']='新台词。'
            self.assertFalse(expansion.inputs_current(self.project,job))
            self.assertEqual(expansion.missing_segments(self.project,'EP1'),[self.ids[0]])
            self.assertFalse(expansion.job_applied(self.project,job))
            self.assertEqual(expansion.apply(self.project,dict(job,id='older'),parsed),[])
            self.assertEqual(saved,original)

    def test_duplicate_segment_id_and_previous_end_state_keep_original_positions(self):
        rows=self.board['technical']['segments']
        rows[-2]['segment_id']=self.ids[0]
        rows[-2]['segment']['end_state']={'prop_states':['last duplicate']}
        lookup=expansion._batch_payload(self.payload,expansion.segment_rows(self.board),len(rows))
        for sid in (self.ids[0],self.ids[-1]):
            indexed=expansion.segment_context(self.project,'EP1',sid,lookup)
            self.assertEqual(indexed,expansion.segment_context(self.project,'EP1',sid,self.payload))
        self.assertEqual(indexed['previous_end_state'],{'prop_states':['last duplicate']})
        with self.assertRaisesRegex(ValueError,'未知分镜段'):
            expansion.segment_context(self.project,'EP1','absent',lookup)
