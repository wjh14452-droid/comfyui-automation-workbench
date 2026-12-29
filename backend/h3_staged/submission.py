"""Durable correlation for the dedicated local H3 /prompt call.

A planned UUID is a lookup key, never permission to replay a POST. A server
which allocates its own UUID still echoes client_id in its queue/history.
"""
import copy
import hashlib
import time
import uuid

from .comfy_reads import transient_read_error
from .h3_bundle_verify import verify_prepared_bundle
from .policy import UpstreamPending
from .reconciliation import preparation_matches, verified_movie
from .sample_checkpoint import cached_sample

PROTOCOL = 'comfyui_h3_two_stage'
PHASES = {'prepare_prompt_id': 'prepare', 'sample_prompt_id': 'sample',
          'memory_sample_prompt_id': 'sample', 'recovery_sample_prompt_id': 'sample',
          'decode_prompt_id': 'decode', 'decode_retry_prompt_id': 'decode'}
POST_TIMEOUT = 180


class ReceiptPending(RuntimeError):
    """Release the worker while preserving the durable tracking record."""


def planned(checkpoint, key, graph, listener):
    nodes = {n.get('class_type') for n in graph.values()}
    phase = ('prepare' if 'ManjuV2SaveH3PreparedBundle' in nodes else
             'decode' if 'R52LoadH3Sample' in nodes else 'sample')
    if PHASES.get(key) != phase or not listener:
        raise ValueError('本地生成阶段与提交记录不一致。')
    return dict(protocol=PROTOCOL, stage=phase, key=key, fingerprint=checkpoint['fingerprint'],
                provider_request_id=str(uuid.uuid4()), client_id=uuid.uuid4().hex,
                listener=listener, planned_at=time.time(), unacknowledged=True,
                av_checkpoint=bool({'R52SaveH3Sample', 'R52LoadH3Sample'} & nodes))


def _matching(row, intent):
    if not isinstance(row, (tuple, list)) or len(row) < 2 or not isinstance(row[1], str):
        return None
    extra = row[3] if len(row) > 3 and isinstance(row[3], dict) else {}
    client = extra.get('client_id')
    if row[1] == intent['provider_request_id']:
        if client and client != intent['client_id']:
            raise UpstreamPending('本地任务编号与客户端记录冲突，未重发。')
        return row[1]
    return row[1] if client == intent['client_id'] else None


def lookup(client, intent):
    """Read by reserved ID, then handle older ComfyUI versions by client ID."""
    ref = intent['provider_request_id']
    try:
        history = client._read_json('/history/' + ref, timeout=8, deadline=time.monotonic()+22)
        if ref in history:
            row = history[ref].get('prompt')
            if row is not None and _matching(row, intent) != ref:
                raise UpstreamPending('生成历史与本次提交记录不符。')
            return ref, 'history'
        queue = client._read_json('/queue', timeout=8, deadline=time.monotonic()+22)
        if not all(isinstance(queue.get(k),list) for k in ('queue_running','queue_pending')):
            raise ReceiptPending('正在重新读取本地生成队列。')
        ids = {_matching(row, intent) for k in ('queue_running','queue_pending') for row in queue[k]}
        ids.discard(None)
        if not ids:
            # This also closes the race where the prompt finished after the first read.
            recent = client._read_json('/history?max_items=16', timeout=8, deadline=time.monotonic()+22)
            for uid, item in recent.items():
                if isinstance(item,dict) and _matching(item.get('prompt'),intent) == uid:
                    ids.add(uid)
            source = 'recent_history'
        else:
            source = 'queue'
        if len(ids)>1:
            raise UpstreamPending('本地生成存在多个匹配回执，未重发。')
        return (next(iter(ids)),source) if ids else (None,None)
    except Exception as exc:
        if isinstance(exc,OSError) or transient_read_error(exc):
            raise ReceiptPending('本机生成服务暂不可读，稍后继续核对提交记录。') from exc
        raise


def ack(intent, ref, source):
    return {**intent, 'provider_request_id':ref, 'unacknowledged':False,
            'tracking_id':intent['provider_request_id'], 'receipt_source':source,
            'accepted_at':time.time()}


def resolved_copy(cp, intent, ref):
    key=intent['key']
    pending=key+'_submission_pending'
    if (not ref or PHASES.get(key)!=intent.get('stage') or cp.get('fingerprint')!=intent.get('fingerprint')
            or cp.get(pending) is not True or key in cp or cp.get('video_result')
            or any(k.endswith('_submission_pending') and v and k!=pending for k,v in cp.items())):
        raise UpstreamPending('本地生成断点与提交记录不符，未重复生成。')
    candidate=copy.deepcopy(cp)
    candidate.pop(pending)
    candidate.pop('local_submission',None)
    candidate[key]=ref
    return candidate


def prove_prepared(candidate, path):
    bundle=path.with_suffix('.pt')
    if (not preparation_matches(candidate,candidate.get('prepare_prompt_id'))
            or path.stem!=candidate['fingerprint'] or path.is_symlink()
            or not bundle.is_file() or bundle.is_symlink() or bundle.resolve()!=bundle):
        return False
    with bundle.open('rb') as stream:
        sha=hashlib.file_digest(stream,'sha256').hexdigest()
    if candidate.get('bundle_sha256',sha)!=sha:
        raise UpstreamPending('已保存的准备文件校验不一致，未继续。')
    verify_prepared_bundle(bundle, candidate['fingerprint'])
    candidate['bundle_sha256']=sha
    return True


def inspect_pending(client, cp, path, receipt, root, request, ffmpeg):
    """Only called after the generator has recomputed the input fingerprint."""
    intent=cp.get('local_submission')
    if not intent:
        return None
    if (not receipt or intent.get('protocol')!=PROTOCOL or not intent.get('client_id')
            or str(uuid.UUID(intent['provider_request_id']))!=intent['provider_request_id']
            or any(intent.get(k)!=receipt.get(k) for k in ('fingerprint','key','stage','client_id','listener'))
            or intent['provider_request_id']!=(receipt.get('tracking_id') or receipt.get('provider_request_id'))):
        raise UpstreamPending('生成记录与当前任务不匹配，未重发。')
    ref=intent['provider_request_id']
    candidate=resolved_copy(cp,intent,ref)
    if not receipt.get('unacknowledged'):
        # A crash may have occurred between append_event and the checkpoint rename.
        return resolved_copy(cp,intent,receipt['provider_request_id']),receipt
    phase=intent['stage']
    if phase=='prepare' and prove_prepared(candidate,path):
        return candidate,ack(intent,ref,'verified_preparation')
    if phase=='sample' and intent.get('av_checkpoint') and cached_sample(candidate,path.parent):
        return candidate,ack(intent,ref,'verified_sample')
    if phase=='decode' and verified_movie(root,candidate,ref,request,ffmpeg) is not None:
        return candidate,ack(intent,ref,'verified_movie')
    actual,source=lookup(client,intent)
    if actual:
        return resolved_copy(cp,intent,actual),ack(intent,actual,source)
    return candidate,None


def recheck_empty(client, checkpoint, path, owner, persist, restart_idle, emit):
    """Separate slow acceptance from a lost request on an otherwise idle owner.

    Only the managed restart routine may rotate a listener. It rechecks local
    ownership, the other GPU services and both queue lists. The next claim
    must still verify the previous process is gone and check all outputs.
    """
    intent=checkpoint['local_submission']
    if not owner or owner!=intent['listener']:
        raise ReceiptPending('正在核对专属服务切换前的原任务。')
    if intent.get('rotated_at'):
        raise UpstreamPending('原服务尚未退出，已保留提交记录，未重发。')
    try:
        q=client.queue_snapshot()
    except (OSError,ValueError) as exc:
        raise ReceiptPending('本机生成队列暂不可读。') from exc
    if q.get('queue_running')!=[] or q.get('queue_pending')!=[]:
        raise ReceiptPending('本机生成服务仍有任务，等待核对原回执。')
    now=time.time()
    if now-intent.get('last_empty_at',0)>=5:
        intent['empty_checks']=intent.get('empty_checks',0)+1
        intent['last_empty_at']=now
        persist(path,checkpoint)
    if intent.get('empty_checks',0)<3 or now-intent['planned_at']<POST_TIMEOUT:
        raise ReceiptPending('正在等待原提交回执或已保存的阶段文件。')
    emit('local_h3_idle_recheck',dict(stage=intent['stage'],checks=intent['empty_checks'],
                                     tracking_id=intent['provider_request_id']))
    try:
        restart_idle()
    except (OSError,RuntimeError) as exc:
        raise ReceiptPending('等待专属服务空闲后核对提交。') from exc
    intent['rotated_at']=time.time()
    persist(path,checkpoint)
    raise ReceiptPending('专属服务已切换，正在核对已保存的阶段文件。')

