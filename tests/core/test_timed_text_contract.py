"""Production wire contracts exercised offline, including native publication."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend import scheduled_shots, timed_script, keyed_prompts, storyboard_repair
from backend import storyboard_expansion as expansion
from backend.storyboard_speech_choices import issued_menu
from backend.auto_workflow import AutoWorkflow
from backend.engine import Engine
from backend.worker import Worker
from test_text_pipeline_contract import OfflineTransport,production_draft


class TimedTransport(OfflineTransport):
    def profile(self):
        # Select the production serializer. OfflineTransport intercepts the HTTP
        # call and both DNS and network sockets are disabled by the test.
        return {**super().profile(),'mode':'real'}

    def adapt_wire_response(self, reply, payload, wire):
        if wire['name']=='locked_video_prompts_by_id':
            rows=reply['segments']
            reply.clear()
            for row in rows:
                reply[row.pop('segment_id')]=row
        if wire['name']!='timed_script_v2':return
        segments=[r['segment'] for r in reply['segments']]
        source={z['shot_references']['source_paragraph_ids'][0]:z
                for row in segments for z in [row['first_shot']]}
        voices={line['speech_ref']:line for z in source.values() for line in z['dialogue']}
        reply.pop('segments')
        reply.pop('done')
        reply.pop('episode_id')
        for sid, specifications in payload['shooting_schedule'].items():
            block=reply[sid]=dict(opening_frame_mode='independent',end_state=segments[-1]['end_state'])
            for key, spec in specifications.items():
                pids=spec['paragraph_ids']
                shot=block[key]=deepcopy(source[pids[-1]])
                refs=shot['shot_references']
                refs.pop('source_paragraph_ids')
                shot.pop('scene_image_required')
                shot.pop('dialogue')
                for pid in pids:
                    candidate=source[pid]
                    for row in candidate['shot_references']['visible_characters']:
                        if row not in refs['visible_characters']:
                            refs['visible_characters'].append(row)
                            shot['director_plan']+=' '+candidate['director_plan']
                for field,name in [('speech_ref','voice'),('reply_ref','reply_voice')]:
                    if spec.get(field):
                        shot[name]={k:v for k,v in voices[spec[field]].items() if k!='speech_ref'}


class ProductionWireTests(unittest.TestCase):
    def test_director_and_prompts_are_compiled_on_first_dispatch_and_survive_roundtrip(self):
        from types import SimpleNamespace
        wire=TimedTransport()
        provider=SimpleNamespace(profile=wire.profile,dispatch=wire.dispatch,records=wire.records,errors=wire.errors)
        with (tempfile.TemporaryDirectory(dir='tests/work') as tmp,
              patch('socket.socket.connect',side_effect=AssertionError('no network')),
              patch('socket.getaddrinfo',side_effect=AssertionError('no DNS'))):
            engine=Engine(Path(tmp),provider=provider,seed=False)
            pid=engine.create(dict(name='档案',source_kind='production_draft',
                         source_text=production_draft(),start_text_analysis=True))['id']
            auto=AutoWorkflow(engine)
            with Worker(engine,provider=provider) as worker:
                for _ in range(48):
                    worker.run_once()
                    flow=auto.for_project(pid)
                    if flow['status']!='ACTIVE':break
            with engine.store.read_context():
                db=engine.store.connection
                jobs=[json.loads(r[0]) for r in db.execute('select document from jobs order by rowid')]
                p=json.loads(db.execute('select document from projects where id=?',(pid,)).fetchone()[0])
                self.assertEqual(db.execute('select count(*) from dispatches where physical>0').fetchone()[0],0)
            self.assertFalse(provider.errors)
            self.assertEqual(flow['status'],'COMPLETED',[(j['kind'],j.get('error')) for j in jobs if j.get('error')][-3:])
            self.assertEqual(flow['completed_scope'],'text')
            issued=Counter(t[0] for t in provider.records)
            self.assertEqual(issued['timed_script_v2'],3,issued)
            for schema,_,system,body,_ in provider.records:
                if schema!='timed_script_v2':continue
                self.assertIn('切点和段界保持不动',system)
                self.assertIn('同名或同称呼的不同身份',system)
                self.assertIn('只在 paragraph_ids 含有该段号的镜头中演出',system)
                for old in ('移动切点','再定切点','相邻段，保持每段','停顿拆段','特写另起一镜'):
                    self.assertNotIn(old,system)
                self.assertTrue(body.get('shooting_schedule'))
            self.assertEqual(issued['locked_video_prompts_by_id'],3,issued)
            from backend import storyboard_expansion as expansion_wire
            from backend import response_schemas
            from copy import deepcopy
            for name,request,system,body,schema in provider.records:
                if name=='r52_catalog_compact_v2':
                    self.assertNotIn('character_definition_rules',body['field_guide'])
                    self.assertNotIn('LOOK_A',str(body['zz_catalog_contract']))
                    self.assertNotIn('_present_fields',str(body['field_guide']))
                    self.assertIn('setting_context',body['field_guide']['definition_fields']['LOCATION'])
                    directory=body['field_guide']['definition_fields']
                    self.assertNotIn('definition_examples_are_shapes_only',body['field_guide'])
                    self.assertNotIn('form_identity',directory['CHARACTER'])
                    self.assertIn('form_identity',directory['optional_detail']['CHARACTER'])
                    self.assertIn('special_trigger',directory['optional_detail']['usage_rules'])
                    self.assertNotIn('special_trigger',directory['usage_rules'])
                if name=='r52_relationships_v2':
                    self.assertEqual(body['field_guide'],response_schemas.relationship_fields(schema))
                    self.assertIn('location_evidence',body['field_guide']['scenes'][0])
                    self.assertIn('target_ref',body['field_guide']['unresolved'][0])
                if name!='locked_video_prompts_by_id':continue
                self.assertEqual(system.count('Output a single object indexed by'),1)
                self.assertNotIn('with episode_id and segments',system)
                self.assertNotIn('shot_identity_scope array',system)
                self.assertEqual(set(schema['properties']),{row['segment_id'] for row in body['segments']})
                # A stored pre-upgrade brief is also narrowed at dispatch.
                for old in (False,True):
                    fix=deepcopy(request)
                    if old:
                        fix['system']+=expansion_wire._LEGACY_ENVELOPE+expansion_wire._SUMMARY+expansion_wire._LEGACY_SCOPED
                    for row in fix['payload']['segments']:row['repair_shot_keys']=['1']
                    fix['response_format']['json_schema']['schema']=expansion_wire._expansion_schema(
                        fix['payload']['episode_id'],fix['payload']['segments'])
                    packet=keyed_prompts.outgoing(expansion_wire.outgoing(fix))
                    self.assertNotIn('with episode_id and segments',packet['system'])
                    self.assertNotIn('Write summary as',packet['system'])
                    self.assertNotIn('For full segments',packet['system'])
                    self.assertIn('Omit summary and overall_soundscape',packet['system'])
                    self.assertEqual(packet['system'].count('Output a single object indexed by'),1)
                    for row in packet['payload']['segments']:
                        self.assertEqual(set(row['plan']['shots']),{'1'})
                        self.assertEqual(set(row['shot_identity_scope']),{'1'})
                        spec=packet['response_format']['json_schema']['schema']['properties'][row['segment_id']]
                        self.assertNotIn('summary',spec['properties'])
                        self.assertNotIn('overall_soundscape',spec['properties'])
            for j in jobs:
                self.assertEqual(j['status'],'SUCCEEDED',j.get('error'))
                if j['kind'] not in ('storyboard','video_prompts'):continue
                request=j['request']
                eid=j['episode_id']
                board=p['storyboards'][eid]
                if j['kind']=='storyboard':
                    self.assertEqual(request['timed_script_contract'],timed_script.CONTRACT)
                    scheduled=request[scheduled_shots.KEY]
                    self.assertEqual(scheduled,timed_script.compile_episode(request))
                    planned=[s for group in scheduled.values() for s in group.values()]
                    actual=[s for _,seg in expansion.segment_rows(board) for s in seg['shots']]
                    self.assertEqual([(s['start'],s['end']) for s in planned],[(s['start'],s['end']) for s in actual])
                    self.assertEqual([v for s in planned for v in (s['speech_ref'],s['reply_ref']) if v],
                                     list(issued_menu(request)[0]))
                    self.assertFalse(storyboard_repair.dialogue_timing_issues(board['technical'],
                                      request['payload']['required_dialogue'],ordered_speech=True))
                    bad=json.loads(j['artifacts']['scheduled_shots_raw'])
                    bad.pop(next(iter(scheduled)))
                    with self.assertRaises(ValueError):scheduled_shots.assemble(request,json.dumps(bad))
                else:
                    self.assertTrue(request[keyed_prompts.KEY])
                    self.assertFalse(expansion.missing_segments(p,eid))
                    bad=json.loads(j['artifacts']['keyed_prompts_raw'])
                    bad['SEG9999']={}
                    with self.assertRaises(ValueError):keyed_prompts.assemble(request,json.dumps(bad))

    def test_only_complete_distinct_segment_prefixes_can_reach_scoped_validation(self):
        read=keyed_prompts._finished_values
        ids=['SEG0001','SEG0002','SEG0003']
        row='{"SEG0001":{"shots":{"1":"ok"}}'
        self.assertEqual(read(row+', "SEG0002": {"shots":',ids),
                         [{'segment_id':'SEG0001','shots':{'1':'ok'}}])
        self.assertEqual(len(read(row+', "SEG0002":{"shots":{}}}',ids)),2)
        for suffix in ('} after',' "SEG0002":{}',',"SEG0001":{}',',"SEG1234":{}',
                       ',"SEG0002":{"x":"a","x":"b"}',',"SEG0002":{"segment_id":"SEG0002"}',
                       ',"SEG0002":[], "SEG0003": {}',',"SEG0002":{}, "SEG0003":{}}'):
            with self.subTest(suffix=suffix):
                try: result=read(row+suffix,ids)
                except ValueError: result=[]
                self.assertFalse(result)

    def test_incomplete_stream_is_not_an_approval_or_a_published_row(self):
        source=dict(kind='video_prompts',request={keyed_prompts.KEY:True,'payload':{'episode_id':'EP007'}},
            raw='{"SEG0001":{"shots":{"1":"hello"}},"SEG0002":{"shots":',
            status='UNKNOWN',stage='unknown',artifacts={'diagnostic':{'category':'incomplete_stream'}})
        original=deepcopy(source)
        with patch.object(keyed_prompts,'_fields',return_value={'SEG0001':{},'SEG0002':{}}):
            row=keyed_prompts.retry_source(source)
            self.assertEqual(source,original)
            self.assertIsNot(source,row)
            self.assertFalse(row.get('published'))
            self.assertEqual(json.loads(row['raw']),{'episode_id':'EP007','segments':[
                {'segment_id':'SEG0001','shots':{'1':'hello'}}]})
            blocked=dict(source,artifacts={'diagnostic':{'category':'refusal'}})
            self.assertIs(keyed_prompts.retry_source(blocked),blocked)
            blocked=dict(source,status='NEEDS_USER_ACTION')
            self.assertIs(keyed_prompts.retry_source(blocked),blocked)


    def test_crlf_file_and_textarea_share_one_source_ledger(self):
        import base64
        text=production_draft()
        with tempfile.TemporaryDirectory(dir='tests/work') as tmp:
            engine=Engine(Path(tmp),provider=OfflineTransport(),seed=False)
            opts=dict(source_kind='production_draft',name='窗口与文件',start_text_analysis=True)
            typed=engine.create(dict(opts,source_text=text))
            for ending in ('\r\n','\r'):
                file64=base64.b64encode(text.replace('\n',ending).encode('utf-8-sig')).decode('ascii')
                doc=engine.create(dict(opts,file_base64=file64,filename='sample.txt'))
                self.assertEqual(doc['source']['text'],text)
                self.assertEqual(doc['draft']['text'],typed['draft']['text'])
                self.assertEqual([(x['id'],x['text']) for x in doc['episodes']],
                                 [(x['id'],x['text']) for x in typed['episodes']])
                self.assertEqual(AutoWorkflow(engine).for_project(doc['id'])['status'],'ACTIVE')
            original=engine.create(dict(source_kind='raw',source_text='甲\r\n乙'))
            self.assertEqual(original['source']['text'],'甲\r\n乙')

    def test_borrowed_coat_is_signed_on_issue_publish_and_readback(self):
        from test_scene_continuity_v367 import member,section
        person=member('hero',rule='P000002起肩上披着转交的大衣，保持原内搭。')
        scene=section(['P000001','P000002','P000003','P000004'],person)
        source={'source_units':[{'paragraph_id':pid,'kind':'action','text':text}
                for pid,text in zip(scene['source_paragraph_ids'],['看表。','脱下大衣披在小许肩上。','抬眼。','取回大衣。'])],
                'visual_binding_directory':[dict(person_ref='hero',binding_ref='BIND_hero',look_ref='old')]}
        def shot(pid):
            return dict(scene_ref='place',source_paragraph_ids=[pid],visible_characters=[{'binding_ref':'BIND_hero'}],
                        director_plan='小许收回视线。',dialogue=[])
        seg=dict(shots=[shot('P000002'),shot('P000003')])
        board=dict(technical={'segments':[{'segment':deepcopy(seg)} for _ in range(8)]})
        p={'relationships':{'episodes':{'EP001':{'scenes':[scene]}}},'storyboards':{'EP001':board}}
        rows=expansion.segment_rows(board)
        batch=expansion._batch_payload(source,rows,8)
        stamps={}
        for sid,_ in rows:
            compact=expansion.segment_context(p,'EP001',sid,batch)
            self.assertEqual(compact['wardrobe_state_by_shot'],{'2':{'BIND_hero':['on']}})
            stamps[sid]=expansion.context_fingerprint(compact)
            self.assertEqual(expansion.segment_fingerprint(p,'EP001',sid,source),stamps[sid])
        job=dict(episode_id='EP001',segment_ids=list(stamps),expansion_input_sha256=stamps)
        with (patch.object(expansion,'plan_current',return_value=True),
              patch.object(expansion.native,'storyboard_request',return_value={'payload':source}) as payload):
            self.assertTrue(expansion.inputs_current(p,job))
            self.assertTrue(payload.call_args.kwargs['with_source'])
            person['presence_rule']='仍穿原来的衣服。'
            self.assertFalse(expansion.inputs_current(p,job))


    def test_explicit_phone_copy_is_not_a_spoken_line(self):
        from backend import shot_text_literals as labels
        for example in ['手机上跳出他的消息：明天见。','手机屏幕显示消息：明天见。','配文：明天见。',
                        '屏幕文字：明天见。','消息文字：明天见。','他按下发送，添上一行字：明天见。']:
            value=labels._literals(example,'P7','EP003')
            self.assertEqual([v['text'] for v in value],['明天见。'],example)
            entry=dict(value[0],id='TEXT_1')
            body,tail=labels.render('Hold the display in focus.',[entry])
            self.assertEqual((body+tail).count('明天见。'),1)
            self.assertIn('visual only',tail)
        for example in ['蒙太奇：两人先后出门。','母亲发来的视频：院子满是野花。',
                        '语音消息：明天见。','电话那头传来声音：去吧！',
                        '手机播报：到账一百元。','屏幕文字：BIND_hero','屏幕文字：{{TEXT_1}}']:
            self.assertFalse(labels._literals(example,'P7','EP003'),example)

    def test_upgrade_only_assigns_unambiguous_text_and_is_idempotent(self):
        from backend import shot_text_literals as labels
        ep='EP001'
        item=dict(shot_authority_contract=labels.CONTRACT,shot_text_directory={})
        b={'technical':{'segments':[{'segment':{'shots':[dict(source_paragraph_ids=['P1'],director_plan='看手机。')]}}]},
           'prompt_expansion':{'SEG0001':{'result':item}}}
        p=dict(episodes=[dict(id=ep,text='▲屏幕文字：结束。')],storyboards={ep:b})
        source=dict(payload={'source_units':[{'paragraph_id':'P1','kind':'action','text':'▲屏幕文字：结束。'}]})
        with (patch('backend.native.storyboard_batch',return_value={}),patch('backend.native.storyboard_request',return_value=source)):
            owner,sid,no,label=list(labels.pending_explicit_labels(p))[0]
            self.assertEqual((owner,sid,no,label['text']),(ep,'SEG0001','1','结束。'))
            item['shot_text_directory'][no]=[label]
            self.assertEqual(list(labels.pending_explicit_labels(p)),[])
            item['shot_text_directory'].clear()
            b['technical']['segments'][0]['segment']['shots']*=2
            self.assertEqual(list(labels.pending_explicit_labels(p)),[])


    def test_only_prior_expansions_can_keep_the_pre_layer_video_fingerprint(self):
        context=dict(segment_id='SEG0001',plan=dict(shots=[dict(director_plan='A raises the glass.')]))
        old=expansion.context_fingerprint(context)
        row={'input_sha256':old}
        board={'prompt_expansion':{'SEG0001':row}}
        signed=dict(context,wardrobe_state_by_shot={'1':{'BIND_A':['on']}})
        self.assertEqual(expansion.saved_segment_context(board,signed),context)
        self.assertNotIn(old,expansion._context_fingerprints(signed))
        edit=deepcopy(signed)
        edit['plan']['shots'][0]['director_plan']='A sets down the glass.'
        self.assertIs(expansion.saved_segment_context(board,edit),edit)
        row['layer_input_version']=1
        self.assertIs(expansion.saved_segment_context(board,signed),signed)
        row.pop('layer_input_version')
        row['input_sha256']=expansion.context_fingerprint(signed)
        self.assertIs(expansion.saved_segment_context(board,signed),signed)
        changed=dict(signed,wardrobe_state_by_shot={'1':{'BIND_A':['off']}})
        self.assertNotIn(row['input_sha256'],expansion._context_fingerprints(expansion.saved_segment_context(board,changed)))

    def test_upstream_stream_can_retain_only_complete_scoped_values(self):
        diag=dict(category='upstream_unavailable',phase='read_response',http_status=200)
        source=dict(request={keyed_prompts.KEY:True,'payload':{'episode_id':'EP001'}},
            raw='{"SEG0001":{"shots":{"1":"A"}},"SEG0002":{"shots":{',
            status='FAILED',stage='failed',artifacts={'diagnostic':diag})
        original=deepcopy(source)
        with patch.object(keyed_prompts,'_fields',return_value={'SEG0001':{},'SEG0002':{}}):
            for status in ['FAILED','UNKNOWN']:
                fresh=keyed_prompts.retry_source(dict(source,status=status))
                self.assertEqual([r['segment_id'] for r in json.loads(fresh['raw'])['segments']],['SEG0001'])
                self.assertEqual(fresh['stage'],'response_format')
                self.assertEqual(source,original)
            for extra in [dict(phase='connect_or_wait_headers'),dict(http_status=403),
                    dict(category='quota_exhausted'),dict(refusal=True),dict(category='content_restriction')]:
                denied=dict(source,artifacts={'diagnostic':dict(diag,**extra)})
                self.assertIs(keyed_prompts.retry_source(denied),denied)
