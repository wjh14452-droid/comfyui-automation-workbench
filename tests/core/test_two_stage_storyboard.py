import copy,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from backend.server import build_engine
from backend.worker import Worker
from backend import storyboard_expansion as x
from backend.media import MediaService

TEXT='第1集\n1-1 客厅 日 内\n▲小安打开门。\n小安：字幕和音乐都在这里。\n'
class TwoStageTests(unittest.TestCase):
 def test_video_prompt_edit_fingerprint_and_reference_change(self):
  from backend.store import FlowError
  job=self.start()
  with Worker(self.engine) as worker:worker.run_once()
  self.assertEqual(self.engine.get_job(job['id'])['job']['status'],'SUCCEEDED')
  media=MediaService(self.engine);version=['first']
  def selected(project,aid,mode):return ({'asset_id':aid,'id':'image-'+aid+'-'+version[0],'relative_path':'fixture.png','sha256':'0'*64,'provider_mode':'fixture'},None)
  with patch.object(media,'_selected',side_effect=selected):
   p=self.engine.detail(self.pid);sid=x.segment_rows(p['storyboards']['EP001'])[0][0]
   initial=media.video_prompt(self.pid,'EP001',sid)
   before=media._segments(p,'EP001','fixture')[0][0]['input_sha256']
   saved=media.video_prompt(self.pid,'EP001',sid,{'expected_version':initial['project_version'],'base_input_sha256':initial['base_input_sha256'],'text':'A saved manual prompt'})
   self.assertIn('A saved manual prompt',saved['effective_prompt']);self.assertIn('No overlaid subtitles',saved['effective_prompt'])
   p=self.engine.detail(self.pid);rows=media._segments(p,'EP001','fixture')[0];row=rows[0]
   self.assertNotEqual(before,row['input_sha256'])
   request=media._video_inputs(p,'EP001',[row],episode_rows=rows,profile=media._profile('video'))[0][1]
   self.assertEqual(request['prompt'],saved['effective_prompt'])
   first=media.start_video(self.pid,{'expected_version':p['version'],'request_id':'generate-first','expected_provider_mode':'fixture','episode_id':'EP001','segment_ids':[sid]})
   first_id=first['jobs'][0]['id']
   repeated=media.start_video(self.pid,{'expected_version':p['version'],'request_id':'generate-first','expected_provider_mode':'fixture','episode_id':'EP001','segment_ids':[sid]})
   self.assertTrue(repeated['replayed']);self.assertEqual(repeated['jobs'][0]['id'],first_id)
   with self.engine.store.lock:
    first_job=self.engine.store.state['jobs'][first_id];self.assertEqual(first_job['request']['prompt'],saved['effective_prompt'])
    first_job.update(status='SUCCEEDED',published=True);self.engine.store.save()
   p=self.engine.detail(self.pid)
   second=media.start_video(self.pid,{'expected_version':p['version'],'request_id':'generate-again','expected_provider_mode':'fixture','episode_id':'EP001','segment_ids':[sid]})
   self.assertNotEqual(first_id,second['jobs'][0]['id'])
   with self.engine.store.lock:self.assertIn(first_id,self.engine.store.state['jobs'])
   version[0]='replacement';p=self.engine.detail(self.pid);row=media._segments(p,'EP001','fixture')[0][0]
   self.assertIn('VIDEO_PROMPT_EDIT_STALE',[issue['code'] for issue in row['missing']]);self.assertFalse(row['ready'])
   stale=media.video_prompt(self.pid,'EP001',sid);self.assertTrue(stale['stale']);self.assertEqual(stale['saved_prompt'],'A saved manual prompt')
   with self.assertRaises(FlowError):media.video_prompt(self.pid,'EP001',sid,{'expected_version':stale['project_version'],'base_input_sha256':initial['base_input_sha256'],'text':'old'})
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(dir=Path('tests/work'));self.engine,self.domains=build_engine(Path(self.tmp.name),'fixture');self.net=patch('urllib.request.build_opener',side_effect=AssertionError('network forbidden'));self.net.start()
  p=self.engine.create({'name':'offline two-stage','source_text':TEXT});self.pid=p['id']
  for kind in ('arrange','plan','storyboard'):
   p=self.engine.detail(self.pid);body={'kind':kind,'expected_version':p['version'],'request_id':kind}
   if kind=='storyboard':body['episode_id']='EP001'
   job=self.engine.start_job(self.pid,body)['job']
   with Worker(self.engine) as worker:worker.run_once()
   job=self.engine.get_job(job['id'],True);self.assertEqual(job['job']['status'],'SUCCEEDED',job)
  self.story_job=job
 def tearDown(self):self.net.stop();self.tmp.cleanup()
 def start(self,rid='expand',ids=None):
  p=self.engine.detail(self.pid);body={'kind':'video_prompts','episode_id':'EP001','expected_version':p['version'],'request_id':rid}
  if ids is not None:body['segment_ids']=ids
  return self.engine.start_job(self.pid,body)['job']
 def test_framing_goes_to_automatic_storyboard_and_pending_dispatch_only(self):
  from backend import native, storyboard_cut_points
  from backend.directing_rules import STORYBOARD_FRAMING_RULES
  request=self.engine.store.state['jobs'][self.story_job['job']['id']]['request']
  self.assertEqual(request['system'].count(STORYBOARD_FRAMING_RULES),1)
  self.assertEqual(native.baseline_skill_text('storyboard').count(STORYBOARD_FRAMING_RULES),1)
  pending={**request,'system':request['system'].replace(STORYBOARD_FRAMING_RULES,'')}
  old=copy.deepcopy(pending)
  wire=storyboard_cut_points.outgoing(pending)
  self.assertEqual(wire['system'].count(STORYBOARD_FRAMING_RULES),1)
  self.assertEqual(pending,old)
  self.assertEqual(wire['response_format'],storyboard_cut_points.outgoing(request)['response_format'])
  from backend import storyboard_locked_pacing as pacing
  repair={**pending,pacing.KEY:pacing.CONTRACT,
          'original_request':request,'candidate_before_patch':self.story_job['technical'],
          'locked_range_group':{'start_index':0,'replace_count':1,'locked_dialogue_parts':[]}}
  repair_wire=storyboard_cut_points.outgoing(repair)
  self.assertEqual(repair_wire['system'].count(STORYBOARD_FRAMING_RULES),1)
  self.assertIn('范围返修仅返回 replacement',repair_wire['system'])
  self.assertIn('locked_range',repair_wire['payload'])
  project=self.engine.detail(self.pid)
  expansion=x.request(project,'EP001',x.missing_segments(project,'EP001'))
  self.assertNotIn(STORYBOARD_FRAMING_RULES,expansion['system'])
 def test_locked_plan_then_fixture_expansion(self):
  p=self.engine.detail(self.pid);board=p['storyboards']['EP001'];self.assertEqual(board['contract'],x.PLAN_CONTRACT)
  for _,seg in x.segment_rows(board):
   self.assertNotIn('video_prompt_fields',seg)
   for shot in seg['shots']:self.assertIn('director_plan',shot);self.assertNotIn('video_direction',shot)
  before=copy.deepcopy(board['technical']);missing=x.missing_segments(p,'EP001');self.assertTrue(missing)
  plan=MediaService(self.engine).preflight(self.pid,'EP001');self.assertIn('VIDEO_PROMPT_EXPANSION_REQUIRED',{m['code'] for m in plan['missing']})
  job=self.start();self.assertEqual(job['segment_ids'],missing)
  with Worker(self.engine) as worker:worker.run_once()
  result=self.engine.get_job(job['id'],True);self.assertEqual(result['job']['status'],'SUCCEEDED',result)
  p=self.engine.detail(self.pid);self.assertEqual(before,p['storyboards']['EP001']['technical']);self.assertEqual(x.missing_segments(p,'EP001'),[])
  self.assertTrue(x.job_applied(p,self.engine.store.state['jobs'][job['id']]))
  for sid,seg in x.segment_rows(p['storyboards']['EP001']):
   material=x.materialize(p,'EP001',sid,seg);self.assertIn('video_direction',material['shots'][0]);self.assertNotIn('video_direction',seg['shots'][0])
  self.assertEqual(self.engine.provider.calls,3)  # Arrange is local and verbatim.
 def test_empty_expansion_fields_are_missing_without_discarding_other_segments(self):
  p=self.engine.detail(self.pid);ids=x.missing_segments(p,'EP001');self.assertGreaterEqual(len(ids),2)
  contexts=x.request(p,'EP001',ids)['payload']['segments']
  def row(c):return {'segment_id':c['segment_id'],'shots':[{'shot_index':i+1,'video_direction':'action'} for i in range(len(c['plan']['shots']))],'summary':'summary','retention_analysis':'retained','overall_soundscape':'N/A'}
  good=row(contexts[0]);blank=row(contexts[1]);blank['overall_soundscape']='  '
  parsed=x.parse({'episode_id':'EP001','segments':[good,blank]},'EP001',ids,p)
  self.assertIn(ids[0],parsed['segments']);self.assertNotIn(ids[1],parsed['segments']);self.assertIn(ids[1],parsed['missing_segment_ids'])
  self.assertEqual(parsed['issues'][0]['code'],'INVALID_SEGMENT_FIELDS')
  for field in ('summary','retention_analysis'):
   invalid=row(contexts[1]);invalid[field]='';result=x.parse({'episode_id':'EP001','segments':[invalid]},'EP001',ids,p);self.assertNotIn(ids[1],result['segments'])

 def test_shared_wire_deduplicates_without_changing_segment_hash(self):
  p=self.engine.detail(self.pid);ids=x.missing_segments(p,'EP001');self.assertGreaterEqual(len(ids),2)
  req=x.request(p,'EP001',ids);payload=req['payload'];restored=x.request_contexts(req)
  directory=payload['asset_directory'];self.assertEqual(len(directory),len({a['asset_id'] for a in directory}))
  self.assertEqual(payload['project_style'],x.visual_style.snapshot(p))
  for item in payload['segments']:
   self.assertNotIn('assets',item);self.assertNotIn('project_style',item)
   sid=item['segment_id'];self.assertEqual(restored[sid],x.segment_context(p,'EP001',sid))
   self.assertEqual(x.context_fingerprint(restored[sid]),x.segment_fingerprint(p,'EP001',sid))
  self.assertIn('shared asset_directory and project_style',req['system'])
  self.assertIn('Each shot entry represents one continuous shot',req['system'])
  self.assertIn('An edit is expressed by the boundary between issued shots',req['system'])
  self.assertIn('keep the group reaction in that shot within its existing composition',req['system'])
  self.assertIn('Preserve distinct planned shots and their order',req['system'])

 def test_day_night_continuity_uses_saved_previous_state_without_forcing_later_transition(self):
  from backend.video_six_fields import compile_fields
  p=self.engine.detail(self.pid);rows=p['storyboards']['EP001']['technical']['segments'];self.assertGreaterEqual(len(rows),2)
  rows[0]['segment']['end_state']['lighting']='白天，自然光'
  rows[1]['segment']['end_state']['lighting']='夜晚，剧情明确入夜'
  ids=[sid for sid,_ in x.segment_rows(p['storyboards']['EP001'])]
  req=x.request(p,'EP001',ids[:2]);contexts=req['payload']['segments']
  self.assertEqual(contexts[1]['previous_end_state']['lighting'],'白天，自然光')
  self.assertEqual(contexts[1]['plan']['end_state']['lighting'],'夜晚，剧情明确入夜')
  self.assertIn('same day or night across consecutive segments',req['system'])
  self.assertIn('explicitly planned transition',req['system'])
  fields=compile_fields({'segment':{'shots':[],'end_state':{'lighting':'夜晚，剧情明确入夜'}},'dialogue':[]})
  self.assertNotIn('new scene',fields['detailed_description'])
  self.assertIn('夜晚，剧情明确入夜',fields['detailed_description'])

 def test_interrupted_stream_recovers_only_complete_matching_rows(self):
  from backend.provider import ProviderFailure
  p=self.engine.detail(self.pid);ids=x.missing_segments(p,'EP001');self.assertGreaterEqual(len(ids),2)
  job=self.start();j=self.engine.store.state['jobs'][job['id']];contexts=j['request']['payload']['segments']
  def row(c):return {'segment_id':c['segment_id'],'shots':[{'shot_index':i+1,'video_direction':'action'} for i in range(len(c['plan']['shots']))],'summary':'s','overall_soundscape':'door'}
  good=json.dumps(row(contexts[0]),ensure_ascii=False);raw='{"episode_id":"EP001","segments":['+good+',{"segment_id":'
  with self.engine.store.lock:
   self.engine.store.state['jobs'][job['id']].update(status='RUNNING',owner_id='stream-owner');self.engine.store.save()
  failure=ProviderFailure('interrupted',unknown=True,raw=raw,artifacts={'diagnostic':{'category':'incomplete_stream'}})
  self.engine.finish_job(job['id'],'stream-owner',error=failure)
  result=self.engine.get_job(job['id'],True);self.assertEqual(result['job']['status'],'UNKNOWN');self.assertEqual(result['raw'],raw)
  self.assertEqual(result['job']['expansion_coverage']['applied_segment_ids'],[ids[0]])
  self.assertFalse(result['job']['expansion_coverage']['complete'])
  self.assertNotIn(ids[0],x.missing_segments(self.engine.detail(self.pid),'EP001'))
  self.assertIn(ids[1],x.missing_segments(self.engine.detail(self.pid),'EP001'))
  with self.assertRaises(ValueError):x.parse_incomplete_stream(raw.replace('EP001','EP999',1),'EP001',ids,p)
  with self.assertRaises(ValueError):x.parse_incomplete_stream('{"episode_id":"EP001","segments":[{"segment_id":"x","segment_id":"y"}', 'EP001',ids,p)

 def test_partial_duplicate_and_late_results(self):
  p=self.engine.detail(self.pid);ids=x.missing_segments(p,'EP001');job=self.start();internal=self.engine.store.state['jobs'][job['id']]
  ctx=internal['request']['payload']['segments'];r={'episode_id':'EP001','segments':[{'segment_id':ctx[0]['segment_id'],'shots':[{'shot_index':i+1,'video_direction':'action'} for i in range(len(ctx[0]['plan']['shots']))],'summary':'s','retention_analysis':'r','overall_soundscape':'door'}]}
  parsed=x.parse(r,'EP001',ids,internal['input_snapshot']);self.assertEqual(len(parsed['segments']),1)
  r['segments'].append(copy.deepcopy(r['segments'][0]))
  duplicate=x.parse(r,'EP001',ids,internal['input_snapshot']);self.assertNotIn(ids[0],duplicate['segments']);self.assertEqual(duplicate['issues'][0]['code'],'DUPLICATE_SEGMENT_ID')
  with self.engine.store.lock:
   project=self.engine.store.project(self.pid);project['storyboards']['EP001']['technical']['segments'][0]['segment']['shots'][0]['director_plan']+=' edited';internal['raw']='raw';x.apply(project,internal,parsed)
   self.assertFalse(x.expansion_matches(project,'EP001',ids[0]))
 def test_partial_coverage_preserves_unambiguous_rows_and_job_receipt(self):
  p=self.engine.detail(self.pid);ids=x.missing_segments(p,'EP001');self.assertGreaterEqual(len(ids),2)
  job=self.start();j=self.engine.store.state['jobs'][job['id']];ctx=j['request']['payload']['segments']
  def row(c):return {'segment_id':c['segment_id'],'shots':[{'shot_index':i+1,'video_direction':'locked action'} for i in range(len(c['plan']['shots']))],'summary':'summary','overall_soundscape':'door'}
  first=row(ctx[0]);second=row(ctx[1]);raw=json.dumps({'episode_id':'EP001','segments':[first,second,copy.deepcopy(second),{'segment_id':'NOT_ISSUED'}]},ensure_ascii=False)
  with self.engine.store.lock:
   self.engine.store.state['jobs'][job['id']].update(status='RUNNING',owner_id='fixture-owner');self.engine.store.save()
  self.engine.finish_job(job['id'],'fixture-owner',result={'raw':raw,'usage':{},'artifacts':{}})
  result=self.engine.get_job(job['id'],True);self.assertEqual(result['raw'],raw);self.assertEqual(result['job']['stage'],'expansion_partial')
  cov=result['job']['expansion_coverage'];self.assertFalse(cov['complete']);self.assertEqual(cov['applied_segment_ids'],[ids[0]])
  self.assertIn(ids[1],cov['missing_segment_ids']);self.assertEqual({i['code'] for i in cov['issues']},{'DUPLICATE_SEGMENT_ID','UNREQUESTED_SEGMENT_ID'})
  p=self.engine.detail(self.pid);saved=p['storyboards']['EP001']['prompt_expansion'][ids[0]];self.assertNotIn('raw',saved);self.assertEqual(saved['source_job_id'],job['id'])
  self.assertNotIn(ids[0],x.missing_segments(p,'EP001'))

 def _finish_after_plan_change(self, all_stale):
  p=self.engine.detail(self.pid);ids=x.missing_segments(p,'EP001');self.assertGreaterEqual(len(ids),2)
  job=self.start();j=self.engine.store.state['jobs'][job['id']]
  from backend.provider import FixtureProvider
  raw=FixtureProvider().dispatch(j['request'])['raw']
  with self.engine.store.lock:
   p=self.engine.store.project(self.pid);rows=p['storyboards']['EP001']['technical']['segments']
   for row in (rows if all_stale else rows[:1]):row['segment']['shots'][0]['director_plan']+=' edited'
   changed=copy.deepcopy(p['storyboards']['EP001']['technical'])
   self.engine.store.state['jobs'][job['id']].update(status='RUNNING',owner_id='late-owner');self.engine.store.save()
  self.engine.finish_job(job['id'],'late-owner',result={'raw':raw,'usage':{},'artifacts':{}})
  result=self.engine.get_job(job['id'],True);p=self.engine.detail(self.pid)
  self.assertEqual(result['raw'],raw);self.assertEqual(p['storyboards']['EP001']['technical'],changed)
  cov=result['job']['expansion_coverage'];self.assertIn(ids[0],cov['stale_segment_ids'])
  self.assertNotIn(ids[0],p['storyboards']['EP001'].get('prompt_expansion',{}))
  return result,cov
 def test_finish_job_all_stale_retains_unpublished_receipt(self):
  result,cov=self._finish_after_plan_change(True)
  self.assertEqual(result['job']['status'],'SUCCEEDED');self.assertFalse(result['job']['published'])
  self.assertEqual(result['job']['stage'],'retained_historical');self.assertIn('因分镜内容变化未应用',result['job']['error'])
  self.assertEqual(cov['applied_segment_ids'],[])
 def test_finish_job_partly_stale_publishes_matching_segments(self):
  result,cov=self._finish_after_plan_change(False)
  self.assertTrue(result['job']['published']);self.assertEqual(result['job']['stage'],'expansion_partial')
  self.assertIn('部分结果已应用',result['job']['error']);self.assertTrue(cov['applied_segment_ids'])

 def test_other_job_can_satisfy_applied_and_contexts_are_per_segment(self):
  p=self.engine.detail(self.pid);ids=x.missing_segments(p,'EP001');job=self.start();j=self.engine.store.state['jobs'][job['id']]
  contexts=j['request']['payload']['segments'];rows=[{'segment_id':c['segment_id'],'shots':[{'shot_index':i+1,'video_direction':'action'} for i in range(len(c['plan']['shots']))],'summary':'s','retention_analysis':'r','overall_soundscape':'door'} for c in contexts]
  parsed=x.parse({'episode_id':'EP001','segments':rows},'EP001',ids,j['input_snapshot'])
  with self.engine.store.lock:
   p=self.engine.store.project(self.pid);j['id']='replacement-job';x.apply(p,j,parsed)
   self.assertTrue(x.job_applied(p,{'id':'old-job','episode_id':'EP001','segment_ids':ids}))
   p['storyboards']['EP001']['technical']['segments'][0]['segment']['shots'][0]['director_plan']+=' changed'
   self.assertFalse(x.expansion_matches(p,'EP001',ids[0]))
   self.assertTrue(x.expansion_matches(p,'EP001',ids[-1]))
class OverflowProjectionTests(unittest.TestCase):
 def test_locked_expansions_surface_required_capacity_without_publishing_candidates(self):
  from backend import native
  script='第1集\n1-1 客厅 日 内\n'+''.join('人物'+str(i)+'：你好。\n' for i in range(1,8))
  with tempfile.TemporaryDirectory(dir=Path('tests/work')) as tmp, patch('urllib.request.build_opener',side_effect=AssertionError('network forbidden')):
   engine,_=build_engine(Path(tmp),'fixture');p=engine.create({'name':'overflow offline','source_text':script});pid=p['id']
   for kind in ('arrange','plan','storyboard'):
    p=engine.detail(pid);body={'kind':kind,'expected_version':p['version'],'request_id':kind}
    if kind=='storyboard':body['episode_id']='EP001'
    job=engine.start_job(pid,body)['job']
    with Worker(engine) as w:w.run_once()
    self.assertEqual(engine.get_job(job['id'])['job']['status'],'SUCCEEDED')
   with engine.store.lock:
    p=engine.store.project(pid);board=p['storyboards']['EP001'];payload=native.storyboard_request(p,'EP001')['payload'];bindings=payload['visual_binding_directory']
    bindings=list({b['person_ref']:b for b in bindings}.values());self.assertGreaterEqual(len(bindings),7)
    # Exercise a genuine overflow after priority-based fallback. These seven
    # people have locked recurring looks, even when silent in this clip.
    protected={b['person_ref'] for b in bindings[:7]}
    for asset in p['assets']:
     if asset['asset_id'] in protected:
      asset['definition']['continuity_image_required']=True
    seg=board['technical']['segments'][0]['segment'];seg['shots'][0]['visible_characters']=[{'binding_ref':b['binding_ref']} for b in bindings[:7]]
    board['technical']['appearance_candidates']=[{'binding_ref':b['binding_ref'],'text_description':'locked reference appearance'} for b in bindings[:7]]
    ids=x.missing_segments(p,'EP001')[:1];request=x.request(p,'EP001',ids);from backend.provider import FixtureProvider
    raw=FixtureProvider().dispatch(request)['raw'];parsed=x.parse(json.loads(raw),'EP001',ids,p,response_contract=request['response_contract'])
    fake={'id':'expand','episode_id':'EP001','expansion_input_sha256':{sid:x.segment_fingerprint(p,'EP001',sid) for sid in ids}}
    x.apply(p,fake,parsed);before=copy.deepcopy(board['technical'])
    media=MediaService(engine)
    def selected(project,aid,mode):return ({'asset_id':aid,'id':'image-'+aid,'relative_path':'fixture.png','sha256':'0'*64,'provider_mode':'fixture'},None)
    with patch.object(media,'_selected',side_effect=selected):
     rows,issues=media._segments(p,'EP001','fixture')
    self.assertFalse(issues);self.assertNotIn('VIDEO_REFERENCE_PROJECTION_FAILED',{m['code'] for m in rows[0]['missing']},rows[0]['missing'])
    self.assertEqual(rows[0]['references'],[])
    self.assertEqual(rows[0]['reference_audit']['candidate_count'],8)
    self.assertEqual(rows[0]['reference_audit']['selected_count'],0)
    self.assertFalse(rows[0]['ready'])
    codes={m['code'] for m in rows[0]['missing']}
    self.assertIn('VIDEO_REQUIRED_IMAGE_CAPACITY',codes)
    self.assertTrue(codes.isdisjoint({'IMAGE_REFERENCE_LIMIT','VIDEO_REFERENCE_REQUIRED','REQUIRED_SHOT_IMAGE_MISSING'}))
    self.assertIn('video_direction',rows[0]['_segment']['shots'][0]);self.assertIn('director_plan',rows[0]['_segment']['shots'][0])
    self.assertEqual(board['technical'],before)
if __name__=='__main__':unittest.main()

