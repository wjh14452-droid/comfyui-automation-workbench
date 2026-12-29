"""R52 adapter for the locally managed, two-stage H3 workflow."""
from pathlib import Path
import hashlib, json, re, time

from .generators import ComfyUIClient
from .comfy_reads import ComfyReadInterrupted
from .local_recovery import reconcile, LocalRuntimeBusy
from .reconciliation import preparation_matches, verified_movie
from .memory_queue import is_decode_oom, memory_wait_reason, commit_available
from .policy import h3_headroom_gib
from .policy import MemoryUnavailable, UpstreamPending
from .v2_h3_two_stage import H3TwoStageVideoGenerator, _atomic_json
from . import submission
from .comfy_reads import transient_read_error
from .. import local_runtime
from ..video_format import checked


def run_staged_h3(provider, request, folder, config, emit, *, resumed=False, prepare_id=None, memory_resume=None, local_receipt=None):
    root = provider.root
    runtime_config = local_runtime.read_config(root)
    expected = 'http://127.0.0.1:' + str(runtime_config.get('port', ''))
    if not runtime_config.get('enabled') or config.get('base_url','').rstrip('/') != expected:
        return {'status':'UNKNOWN' if resumed else 'FAILED','outputs':[], 'error':'本地视频需要连接 R52 专属托管 ComfyUI，未提交。'}
    controller = local_runtime.LocalRuntime(root)
    if not local_runtime._owner(root,runtime_config):
        # A reboot may bring the worker back before its dedicated GPU listener.
        ready=local_runtime.status(root)
        if ready['state']=='disconnected' and local_runtime._port_occupied(runtime_config['port']):
            return {'status':'UNKNOWN' if resumed else 'FAILED','outputs':[], 'error':'专属端口被其他进程占用，未接管。'}
        if ready['state']!='waiting':
            controller.ensure_started()
        if not local_runtime._owner(root,runtime_config):
            return {'status':'WAITING_LOCAL_SERVICE','error':'等待本机专属生成服务启动。'}
    reason = memory_wait_reason()
    if reason:
        return {'status':'WAITING_MEMORY','error':reason}
    admitted_commit = commit_available()
    graph = config['workflow']
    encoded = json.dumps(graph, ensure_ascii=False, sort_keys=True).encode('utf-8')
    workflow_dir = root / 'h' / 'w'; workflow_dir.mkdir(parents=True, exist_ok=True)
    workflow = workflow_dir / (hashlib.sha256(encoded).hexdigest() + '.json')
    if not workflow.exists(): workflow.write_bytes(encoded)
    state = {'sent':False, 'id':prepare_id or (memory_resume or {}).get('provider_request_id'),
             'receipt':local_receipt}

    def budget(checkpoint):
        stops = sum(1 for s in checkpoint.get('host_memory_stops', ())
                    if isinstance(s,dict) and s.get('confirmed_owned_stop') is True)
        extra = 0.0
        if admitted_commit is not None:
            try:
                devices = local_runtime._json(expected+'/system_stats')['devices']
                size = int(devices[0]['vram_total']) / 1024**3
                requested = h3_headroom_gib(admitted_commit, stops, size)
                if local_runtime.h3_budget_args(runtime_config['comfy_dir'],requested):
                    extra = requested
            except (OSError, ValueError, KeyError, IndexError, TypeError):
                pass
        return {'h3_headroom_gib':extra, 'confirmed_memory_stops':stops}

    def restart_budgeted():
        extra = state.get('budget',{}).get('h3_headroom_gib',0)
        if extra:
            controller.restart_idle(h3_headroom_gib=extra)
        else:
            controller.restart_idle()

    class Client(ComfyUIClient):
        def on_read_retry(self):
            emit('local_h3_read_retry', {'provider_request_id':state['id'], 'method':'GET'})

        def upload_image(self, source, timeout=120):
            # The owned ComfyUI input directory survives its staged restarts.
            # Reuse only a byte-identical named file; otherwise use its existing uploader.
            source=Path(source)
            cached=root/'workbench'/'comfy-owned'/'input'/source.name
            if cached.is_file() and not cached.is_symlink() and cached.stat().st_size==source.stat().st_size:
                def digest(path):
                    h=hashlib.sha256()
                    with path.open('rb') as stream:
                        for part in iter(lambda:stream.read(1024*1024),b''):h.update(part)
                    return h.digest()
                if digest(cached)==digest(source):return source.name
            return super().upload_image(source,timeout=timeout)

        def check_local_stage(self):
            # Run before the durable POST intent. An offline listener here is
            # proven unsent, unlike a lost response after submitting the graph.
            self.next_listener=local_runtime.listener(root,runtime_config)
            if not self.next_listener:
                raise LocalRuntimeBusy('等待本机专属生成服务恢复。')

        def reserve_local_submission(self,checkpoint,key,graph):
            self.local_submission=submission.planned(checkpoint,key,graph,self.next_listener)
            return self.local_submission

        def submit(self, workflow_graph):
            intent=self.local_submission
            # Both the checkpoint and the journal must precede the only POST.
            emit('local_h3_submission_intent',intent)
            if not state['sent']:
                if not resumed:emit('dispatch_started',{'physical':True,'provider':submission.PROTOCOL})
                state['sent']=True
            state['id']=intent['provider_request_id']
            state['receipt']=intent
            source='response'
            try:
                prompt_id=super().submit(workflow_graph)
            except Exception as exc:
                if not transient_read_error(exc):raise
                emit('local_h3_ack_interrupted',{'stage':intent['stage'],'tracking_id':state['id'],
                                                  'error_type':type(exc).__name__})
                prompt_id,source=submission.lookup(self,intent)
                if not prompt_id:
                    raise submission.ReceiptPending('正在核对原提交，未重复发送。') from exc
            state['id']=prompt_id
            if intent['stage']=='sample':state['sample_id']=prompt_id
            if intent['stage']=='decode' or any(n.get('class_type')=='VHS_VideoCombine' for n in workflow_graph.values()):
                state['final_id']=prompt_id
            receipt=submission.ack(intent,prompt_id,source)
            state['receipt']=receipt
            emit('provider_submitted',receipt)
            return prompt_id

        def wait(self, prompt_id, timeout=1800, interval=1.0):
            result=super().wait(prompt_id,timeout=timeout,interval=interval)
            if prompt_id==state.get('final_id'):
                emit('provider_stage', {'stage':'saving'})
            return result

    class Generator(H3TwoStageVideoGenerator):
        def _cache_root(self): return root / 'h'

        def before_decode(self, *, retry):
            if self._guard:
                self._guard.check()
            # /free is asynchronous. The save node already unloaded its models
            # on the executor thread. Reset cached graph objects only when idle.
            if not local_runtime._owner(root, runtime_config):
                raise LocalRuntimeBusy('采样已保存，等待专属服务恢复后只做解码。')
            queue = self.client.queue_snapshot()
            if queue['queue_running'] or queue['queue_pending']:
                raise MemoryUnavailable('已保存采样，等待专属解码服务空闲。')
            if retry:
                emit('provider_stage', {'stage':'retrying_decode'})
                restart_budgeted()
            else:
                emit('provider_stage', {'stage':'releasing_models'})
                self.client.free_memory(timeout=4)
                for _ in range(8):
                    if not memory_wait_reason():
                        break
                    time.sleep(.25)
                # Only a durable audio/video sample reaches this point. The
                # sampling heap can retain commit even after the model unload.
                after = commit_available()
                if (memory_wait_reason() or (after is not None and after < 14.5)
                        or state.get('budget',{}).get('confirmed_memory_stops',0) >= 2):
                    restart_budgeted()
            reason = memory_wait_reason()
            if reason:
                raise MemoryUnavailable(reason)
            if self._guard:
                self._guard.check()

        def _checkpoint(self, path, fingerprint):
            nonlocal prepare_id, local_receipt, memory_resume
            checkpoint=super()._checkpoint(path,fingerprint)
            state['checkpoint']=checkpoint
            restored=False
            if (resumed and not legacy_resume and local_receipt and state['id']
                    and local_receipt.get('provider_request_id')==state['id']
                    and request.get('provider_request_id')==state['id']):
                if checkpoint.get('local_submission'):
                    candidate,confirmed=submission.inspect_pending(
                        self.client,checkpoint,path,local_receipt,root,request,provider.ffmpeg_path)
                    if confirmed is None:
                        intent=checkpoint['local_submission']
                        # Lost before acceptance: only an extinct owned listener, a second
                        # empty-queue check and no saved result can reopen a stage once.
                        restored=reconcile(root,runtime_config,request,
                            {**intent,'accepted_at':intent['planned_at']},candidate,path,self.client,emit)
                        if not restored:
                            if intent['stage'] in candidate.get('local_stage_recoveries',{}):
                                raise UpstreamPending('本阶段接续后仍未取得回执，请核对原任务。')
                            submission.recheck_empty(self.client,checkpoint,path,local_runtime.listener(root,runtime_config),
                                                     _atomic_json,controller.restart_idle,emit)
                    else:
                        if local_receipt.get('unacknowledged'):
                            emit('provider_submitted',confirmed)
                        _atomic_json(path,candidate)
                        state['receipt']=local_receipt=confirmed
                        state['id']=confirmed['provider_request_id']
                        if prepare_id:
                            prepare_id=state['id']
                        if memory_resume:
                            memory_resume={**memory_resume,'provider_request_id':state['id']}
                    checkpoint.clear()
                    checkpoint.update(candidate)
                elif local_receipt.get('receipt_source')=='verified_preparation' and prepare_id:
                    # Old untracked POST: resolve only the exact signed, unsampled bundle.
                    if checkpoint.get('prepare_prompt_id_submission_pending') is True:
                        proof={'stage':'prepare','key':'prepare_prompt_id','fingerprint':fingerprint}
                        candidate=submission.resolved_copy(checkpoint,proof,prepare_id)
                        if (prepare_id!='h3-bundle:'+fingerprint or local_receipt.get('fingerprint')!=fingerprint
                                or not submission.prove_prepared(candidate,path)
                                or candidate['bundle_sha256']!=local_receipt.get('bundle_sha256')):
                            raise UpstreamPending('准备文件与原任务不一致，未继续。')
                        candidate['preparation_source']='verified_local_bundle'
                        _atomic_json(path,candidate)
                        checkpoint.clear()
                        checkpoint.update(candidate)
                        emit('local_h3_bundle_recovered',{'fingerprint':fingerprint,'sha256':candidate['bundle_sha256']})
                else:
                    restored=reconcile(root,runtime_config,request,local_receipt,checkpoint,path,self.client,emit)
            if (memory_resume or {}).get('from_checkpoint') and not restored:
                recorded = {checkpoint.get(k) for k in (checkpoint.get('av_source_key'),
                                                       'decode_prompt_id','decode_retry_prompt_id')}
                if (not resumed or not checkpoint.get('av_ticket') or not state['id']
                        or state['id'] not in recorded):
                    raise ValueError('恢复任务与原采样回执不符，未重新发送。')
            if prepare_id is not None and not restored:
                # Do not regenerate missing prep or re-run a submitted sample.
                # A crash after POST but before storing an ID leaves the
                # submission-pending marker; the generator refuses that state.
                if not resumed or not preparation_matches(checkpoint, prepare_id):
                    raise ValueError('原准备产物或采样状态无法验证，未重新提交。')
                # The file can outlive its GET and precede persistence of its digest.
                # The normal _prepared_bundle path verifies bytes and embedded identity.
                if not path.with_suffix('.pt').is_file():
                    phase, _ = self.client.prompt_state(prepare_id)
                    if phase in ('running','pending'):
                        self.client.wait(prepare_id, timeout=3600)
                    if not path.with_suffix('.pt').is_file():
                        raise ValueError('原准备文件仍未保存，未重新提交。')
            state['budget'] = budget(checkpoint)
            # An interrupted preparation without a bundle needs a new loader
            # before it can reach the normal switch to sampling.
            stops = checkpoint.get('host_memory_stops') or []
            if (resumed and stops and stops[-1].get('confirmed_owned_stop')
                    and stops[-1].get('key')=='prepare_prompt_id'
                    and stops[-1].get('prompt_id')==checkpoint.get('prepare_prompt_id')
                    and not path.with_suffix('.pt').exists()
                    and not checkpoint.get('sample_prompt_id') and not checkpoint.get('av_ticket')
                    and not checkpoint.get('prepare_prompt_id_submission_pending')
                    and state['budget']['h3_headroom_gib']):
                restart_budgeted()
            return checkpoint

    def abort_owned(prompt_id):
        if not local_runtime._owner(root,runtime_config): raise RuntimeError('专属服务归属已变化，未中断。')
        queue=local_runtime._json(expected+'/queue')
        running=[str(x[1]) for x in queue.get('queue_running',[]) if len(x)>1]
        if running!=[prompt_id] or queue.get('queue_pending')!=[]: raise RuntimeError('专属队列与当前任务不一致，未中断。')
        local_runtime._json(expected+'/interrupt',{})

    refs=[{'relative_path':r['relative_path'],'image_id':r.get('asset_id'),
           'image_version':r.get('version',1)} for r in request.get('references',[])]
    audio=[{**r,'audio_id':r.get('audio_id') or r.get('id'),
            'character_id':r.get('speaker_ref') or r.get('character_id')} for r in request.get('audio_references',[])]
    match=re.search(r'(\d+)$',str(request.get('segment_id','')))
    if not match: return {'status':'FAILED','outputs':[],'error':'分镜段编号无效，未提交。'}
    video_aspect=checked(request.get('aspect','16:9'))
    staged_request={'job_id':request['request_id'],'episode_id':request['episode_id'],
        'segment_order':int(match.group(1)),'prompt':request['prompt'], 'duration':request.get('duration',10),
        'generation_config':{'aspect':video_aspect},'references':refs,'audio_references':audio}
    if 'seed' in request:
        staged_request['generation_config']['seed'] = request['seed']
    if 'continuity_first_frame' in request:
        staged_request['continuity_first_frame'] = request['continuity_first_frame']
    if (memory_resume or {}).get('decode_oom_id'):
        staged_request['_memory_decode_oom_id'] = memory_resume['decode_oom_id']
    marker_dir=root/'h'/'jobs';marker_dir.mkdir(parents=True,exist_ok=True)
    marker=marker_dir/(hashlib.sha256(request['request_id'].encode()).hexdigest()+'.json')
    signature_input={k:v for k,v in staged_request.items() if k!='_memory_decode_oom_id'}
    signature=hashlib.sha256(json.dumps({'request':signature_input,'workflow':hashlib.sha256(encoded).hexdigest(),'resolution_contract':'native-1280x736-original-v1'},ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    legacy_resume=False
    if resumed:
        try: saved=json.loads(marker.read_text('utf-8'))
        except (OSError,ValueError): return {'status':'UNKNOWN','outputs':[],'error':'没有分阶段原任务记录，未重新发送。'}
        old_signature=hashlib.sha256(json.dumps({'request':staged_request,'workflow':hashlib.sha256(encoded).hexdigest()},ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        legacy_resume=('aspect' not in request and 'continuity_first_frame' not in staged_request
                       and saved=={'schema':'r52-h3-staged-v1','signature':old_signature})
        if not legacy_resume and saved!={'schema':'r52-h3-staged-v2-native-736','signature':signature}:
            return {'status':'UNKNOWN','outputs':[],'error':'分阶段任务输入已变化，未重新发送。'}
    else:
        if marker.exists():return {'status':'UNKNOWN','outputs':[],'error':'分阶段任务记录已存在，未重复提交。'}
        marker.write_text(json.dumps({'schema':'r52-h3-staged-v2-native-736','signature':signature}),encoding='utf-8')
    settings={'sample_checkpoint':True,'comfy_install_path':str(Path(runtime_config['comfy_dir']).parent),
              'video_width':'1024' if legacy_resume else '1280','video_height':'576' if legacy_resume else '736',
              'video_square':'512' if legacy_resume else '736'}
    def restart_for_sample():
        emit('provider_stage', {'stage':'switching_service', **state.get('budget',{})})
        restart_budgeted()
        emit('provider_stage', {'stage':'starting_sample'})

    try:
        emit('provider_stage', {'stage':'preparing_inputs'})
        generator=Generator(Client(expected),str(workflow),settings,restart_worker=restart_for_sample,
                            gpu_index=0,abort_prompt=abort_owned)
        result=generator.generate_v2(root,staged_request)
        output=provider._video((root/result.relative_path).read_bytes(),folder,None if legacy_resume else video_aspect)
        stages = {'prepare':result.metadata.get('prepare_prompt_id'),
                  'sample':result.metadata.get('sample_prompt_id',result.metadata['prompt_id'])}
        if result.metadata.get('decode_prompt_id'):
            stages['decode'] = result.metadata['decode_prompt_id']
        return {'status':'SUCCEEDED','outputs':[output],'provider_request_id':result.metadata['prompt_id'],
                'stages':stages}
    except submission.ReceiptPending as exc:
        return {'status':'WAITING_LOCAL_SERVICE','error':str(exc),'provider_request_id':state['id']}
    except LocalRuntimeBusy as exc:
        if (state.get('receipt') or {}).get('unacknowledged'):
            return {'status':'WAITING_LOCAL_SERVICE','error':str(exc),'provider_request_id':state['id']}
        if not resumed and not state['sent']:
            marker.unlink(missing_ok=True)
        # A POST without its receipt cannot be classified as an interrupted stage.
        current=state.get('checkpoint') or {}
        if any(k.endswith('_submission_pending') and v for k,v in current.items()):
            return {'status':'UNKNOWN','outputs':[], 'error':str(exc),'provider_request_id':state['id']}
        return {'status':'WAITING_LOCAL_SERVICE','error':str(exc),'provider_request_id':state['id']}
    except MemoryUnavailable as exc:
        if not resumed and not state['sent']:
            marker.unlink(missing_ok=True)
        return {'status':'WAITING_MEMORY','error':str(exc),'provider_request_id':state['id']}
    except Exception as exc:
        sample_id = state.get('sample_id')
        if isinstance(exc, ComfyReadInterrupted) or (resumed and not state['sent'] and
                isinstance(exc, UpstreamPending) and (memory_resume or {}).get('from_checkpoint')):
            # Some owned workers discard history on restart, even after saving a file.
            cp = state.get('checkpoint') or {}
            movie = verified_movie(root, cp, state['id'], request, provider.ffmpeg_path)
            if movie is not None:
                output = provider._video(movie.read_bytes(), folder, None if legacy_resume else video_aspect)
                emit('local_h3_saved_movie', {'provider_request_id':state['id'], 'sha256':output['sha256']})
                return {'status':'SUCCEEDED', 'outputs':[output], 'provider_request_id':state['id'],
                        'recovered_from_local_file':True}
        receipt=state.get('receipt') or {}
        if (state.get('id') and (isinstance(exc,ComfyReadInterrupted)
                or (isinstance(exc,(RuntimeError,OSError)) and not isinstance(exc,UpstreamPending)
                    and not local_runtime._owner(root,runtime_config)))
                and receipt.get('provider_request_id')==state['id']
                and not any(k.endswith('_submission_pending') and v for k,v in (state.get('checkpoint') or {}).items())):
            # The poll failed. Keep the receipt and let the same job reconcile
            # on the next claim. Never retry the original POST on a read failure.
            return {'status':'WAITING_LOCAL_SERVICE','error':str(exc),'provider_request_id':state['id']}
        if not memory_resume and is_decode_oom(exc, sample_id):
            return {'status':'WAITING_MEMORY','error':str(exc)[:1200],
                    'provider_request_id':sample_id,'decode_oom_id':sample_id}
        return {'status':'UNKNOWN' if state['sent'] or resumed else 'FAILED', 'outputs':[],
                'provider_request_id':state['id'], 'error':str(exc)[:1200]}
