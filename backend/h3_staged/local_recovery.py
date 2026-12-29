"""Bounded local recovery for a process lost between two H3 stages.

Never infer failed delivery from a timeout or an empty history. A restart needs
the exact journal receipt, matching request and checkpoint, a replacement
dedicated listener, no old process and positive evidence for the prior stage.
"""
from pathlib import Path
import copy
import hashlib
import re
import time

from .. import local_runtime
from . import sample_checkpoint as av
from .h3_bundle_verify import verify_prepared_bundle
from .reconciliation import preparation_matches
from .v2_h3_two_stage import _atomic_json


def _stage_key(cp, phase):
    if phase == 'prepare':
        return 'prepare_prompt_id'
    if phase == 'sample':
        return cp.get('av_source_key')
    if phase == 'decode':
        return 'decode_retry_prompt_id' if cp.get('decode_retry_prompt_id') else 'decode_prompt_id'


def _has_movie(root, request, fp):
    eid = request.get('episode_id', '')
    sid = request.get('segment_id', '')
    if not re.fullmatch(r'EP\d+', eid) or not re.fullmatch(r'SEG\d+', sid):
        return True
    folder = root / 'workbench' / 'comfy-owned' / 'output' / 'drama_workbench'
    label = f'{eid}-{int(sid[3:]):03d}-{fp[:8]}'
    return any(folder.glob(label + '_*.mp4'))


def _prepared(path, cp):
    data = path.with_suffix('.pt')
    if data.is_symlink() or not data.is_file() or not cp.get('prepare_prompt_id'):
        return False
    with data.open('rb') as stream:
        if hashlib.file_digest(stream,'sha256').hexdigest() != cp.get('bundle_sha256'):
            return False
    return verify_prepared_bundle(data, cp['fingerprint'])


def reconcile(root, config, request, receipt, cp, path, client, emit):
    """Called only after the normal runner verifies workflow and request signatures."""
    if not receipt or receipt.get('protocol') != 'comfyui_h3_two_stage':
        return False
    pid = receipt.get('provider_request_id')
    phase = receipt.get('stage')
    fp = cp.get('fingerprint','')
    if (not isinstance(pid,str) or not pid or not re.fullmatch(r'[0-9a-f]{64}',fp)
            or phase not in ('prepare','sample','decode')
            or cp.get('schema') != 'v2-h3-checkpoint-v1'
            or path.name != fp + '.json' or path.resolve()!=path
            or not path.is_relative_to(root/'h')
            or cp.get('video_result') or any(k.endswith('_submission_pending') and v for k,v in cp.items())
            or cp.get('sample_submission_state') != 'NOT_STARTED'):
        return False
    if phase!='prepare' and receipt.get('av_checkpoint') is not True:
        return False
    key=_stage_key(cp,phase)
    history=cp.get('local_stage_recoveries',{})
    if phase in history:
        # A crash between persisting the proof and the next intent is safe.
        prior=history[phase]
        if (prior.get('provider_request_id')==pid and prior.get('fingerprint')==fp
                and prior.get('phase')==phase and not cp.get(prior.get('key'))
                and (phase!='sample' or (not cp.get('av_ticket') and _prepared(path,cp)))):
            return True
        return False
    if key not in ('prepare_prompt_id','sample_prompt_id','memory_sample_prompt_id',
                   'decode_prompt_id','decode_retry_prompt_id') or cp.get(key)!=pid:
        return False
    if any(x.get('confirmed_owned_stop') and x.get('prompt_id')==pid for x in cp.get('host_memory_stops',[]) if isinstance(x,dict)):
        return False  # existing memory recovery owns this attempt
    if phase=='prepare' and (path.with_suffix('.pt').exists() or cp.get('bundle_sha256') or not preparation_matches(cp,pid)):
        return False
    if phase=='sample' and (not cp.get('av_ticket') or cp.get('failed_sampling_recovery')
                           or any(k.startswith('decode_') for k in cp)):
        return False
    if _has_movie(root,request,fp):
        return False  # the runner verifies the graph and imports the existing file
    owner=local_runtime.listener(root,config)
    if not local_runtime.previous_listener_gone(root,config,receipt.get('listener'),owner,receipt.get('accepted_at')):
        return False
    if client.prompt_state(pid)[0]!='missing':
        return False
    cached=av.cached_sample(cp,path.parent)
    if phase=='sample' and (cached is not None or not _prepared(path,cp)):
        return False
    if phase=='decode' and (cached is None or not cp.get('av_sha256')):
        return False
    if phase=='prepare' and cached is not None:
        return False
    q=client.queue_snapshot()
    if q.get('queue_pending')!=[] or q.get('queue_running')!=[]:
        raise LocalRuntimeBusy('等待专属显卡队列空闲后核对原任务。')
    if (local_runtime.listener(root,config)!=owner or client.prompt_state(pid)[0]!='missing'
            or _has_movie(root,request,fp)):
        return False
    revised=copy.deepcopy(cp)
    proof=dict(key=key,provider_request_id=pid,fingerprint=fp,phase=phase,
               previous_listener=receipt.get('listener'),current_listener=owner,
               accepted_at=receipt['accepted_at'],checked_at=time.time())
    if phase=='sample':
        if av.cached_sample(cp,path.parent) is not None:
            return False
        proof['av_ticket']=revised.pop('av_ticket')
        revised.pop('av_source_key')
    if phase=='prepare' and path.with_suffix('.pt').exists():
        return False
    revised.pop(key)
    revised.setdefault('local_stage_recoveries',{})[phase]=proof
    _atomic_json(path,revised)
    cp.clear()
    cp.update(revised)
    emit('local_h3_recovered_stage',proof)
    emit('provider_stage',{'stage':'local_stage_recovery','resuming':phase})
    return True


class LocalRuntimeBusy(RuntimeError):
    pass

