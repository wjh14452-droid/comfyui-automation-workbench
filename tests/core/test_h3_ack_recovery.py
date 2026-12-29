"""Simulate one failed POST response, including stage files and worker restart."""
import json
import unittest
import uuid
import time
from unittest.mock import Mock, patch
from types import SimpleNamespace as NS
from io import BytesIO
from pathlib import Path
from backend.h3_staged import submission as sub
from backend.h3_staged.generators import ComfyUIClient
from backend.h3_staged.policy import UpstreamPending


class SubmissionTests(unittest.TestCase):
    def setUp(self):
        self.owner={'pid':17,'port':59188,'born':time.time()-2000}
        self.graph={'9':{'class_type':'ManjuV2SaveH3PreparedBundle'}}
        self.cp={'fingerprint':'a'*64,'prepare_prompt_id_submission_pending':True,
                 'sample_submission_state':'NOT_STARTED','schema':'v2-h3-checkpoint-v1'}
        self.plan=sub.planned(self.cp,'prepare_prompt_id',self.graph,self.owner)
        self.cp['local_submission']=self.plan
        self.ref=self.plan['provider_request_id']
        self.client=ComfyUIClient('http://127.0.0.1:59188')
        self.client.local_submission=self.plan
        self.empty={'queue_running':[],'queue_pending':[]}

    def test_one_post_uses_reserved_id_and_longer_socket_budget(self):
        with patch('urllib.request.urlopen',side_effect=TimeoutError('timed out')) as send:
            with self.assertRaises(TimeoutError):self.client.submit(self.graph)
            self.assertEqual(send.call_count,1)
            body=json.loads(send.call_args.args[0].data)
            self.assertEqual(body['client_id'],self.plan['client_id'])
            self.assertEqual(body['prompt_id'],str(uuid.UUID(self.ref)))
            self.assertEqual(send.call_args.kwargs['timeout'],180)

    def test_unmanaged_clients_keep_original_wire_contract(self):
        with patch('urllib.request.urlopen',return_value=BytesIO(b'{"prompt_id":"server"}')) as send:
            self.assertEqual(ComfyUIClient(self.client.base_url).submit(self.graph),'server')
            self.assertNotIn('prompt_id',json.loads(send.call_args.args[0].data))
            self.assertEqual(send.call_args.kwargs['timeout'],30)

    def test_match_recent_history_by_client_even_when_server_allocates_another_id(self):
        row=[1,'remote',{},dict(client_id=self.plan['client_id'])]
        self.client._read_json=Mock(side_effect=[{},self.empty,{'remote':{'prompt':row}}])
        self.assertEqual(sub.lookup(self.client,self.plan),('remote','recent_history'))

    def test_reject_multiple_matches(self):
        rows=[[1,i,{},dict(client_id=self.plan['client_id'])] for i in ('first','second')]
        self.client._read_json=Mock(side_effect=[{},dict(self.empty,queue_pending=rows)])
        with self.assertRaises(UpstreamPending):sub.lookup(self.client,self.plan)

    def test_mismatched_client_never_reused(self):
        self.client._read_json=Mock(return_value={self.ref:{'prompt':[1,self.ref,{},dict(client_id='foreign')]}})
        with self.assertRaises(UpstreamPending):sub.lookup(self.client,self.plan)

    def test_interrupted_history_read_defers(self):
        self.client._read_json=Mock(side_effect=TimeoutError('busy'))
        with self.assertRaises(sub.ReceiptPending):sub.lookup(self.client,self.plan)

    def test_wrong_input_does_not_consume_pending(self):
        with self.assertRaises(UpstreamPending):sub.resolved_copy(self.cp,dict(self.plan,fingerprint='b'*64),self.ref)
        self.assertTrue(self.cp['prepare_prompt_id_submission_pending'])

    def test_crash_after_received_id_before_checkpoint_needs_no_network(self):
        receipt=sub.ack(self.plan,'real-server-ref','response')
        cp,r=sub.inspect_pending(self.client,self.cp,Path('unused'),receipt,None,{},None)
        self.assertEqual(cp['prepare_prompt_id'],'real-server-ref')
        self.assertNotIn('prepare_prompt_id_submission_pending',cp)
        self.assertNotIn('local_submission',cp)
        self.assertEqual(r,receipt)

    def test_still_busy_never_rotates(self):
        self.plan.update(empty_checks=5,planned_at=time.time()-999)
        self.client.queue_snapshot=Mock(return_value=dict(self.empty,queue_running=[[0,'x']]))
        rotate=Mock()
        with self.assertRaises(sub.ReceiptPending):
            sub.recheck_empty(self.client,self.cp,None,self.owner,Mock(),rotate,Mock())
        rotate.assert_not_called()

    def test_three_empty_observations_and_full_grace_period_before_idle_rotation(self):
        self.client.queue_snapshot=Mock(return_value=self.empty)
        rotate=Mock()
        t=self.plan['planned_at']
        for d in (1,3,9,16,182):
            with patch.object(sub.time,'time',return_value=t+d),self.assertRaises(sub.ReceiptPending):
                sub.recheck_empty(self.client,self.cp,None,self.owner,Mock(),rotate,Mock())
            self.assertEqual(rotate.call_count,int(d==182))
        self.assertEqual(self.plan['empty_checks'],4)
        with self.assertRaises(UpstreamPending):
            sub.recheck_empty(self.client,self.cp,None,self.owner,Mock(),rotate,Mock())
        rotate.assert_called_once()

    def test_changed_listener_never_rotates_new_process(self):
        self.plan.update(empty_checks=9,planned_at=time.time()-999)
        rotate=Mock()
        with self.assertRaises(sub.ReceiptPending):
            sub.recheck_empty(self.client,self.cp,None,dict(self.owner,pid=19),Mock(),rotate,Mock())
        rotate.assert_not_called()


if __name__=='__main__': unittest.main()

