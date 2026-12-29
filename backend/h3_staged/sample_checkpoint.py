"""Durable handoff from H3 SelfLift to the two VAEs. A retry never owns a sampler."""
import hashlib
import re
import secrets

from .policy import UpstreamPending, MemoryUnavailable


DECODE_KEYS = ('decode_prompt_id', 'decode_retry_prompt_id')
DECODERS = {'VAEDecodeTiled', 'VAEDecodeAudio', 'VAELoader'}


def ticket_for(checkpoint, key):
    ticket = checkpoint.get('av_ticket')
    if ticket is None:
        ticket = checkpoint['fingerprint'] + '-' + secrets.token_hex(8)
        checkpoint['av_ticket'] = ticket
    checkpoint['av_source_key'] = key
    return ticket


def cached_sample(checkpoint, root):
    """The producer atomically publishes a file named by fingerprint, nonce and digest."""
    ticket = checkpoint.get('av_ticket')
    if not ticket and not checkpoint.get('av_sha256') and not any(
            k.startswith('decode_') for k in checkpoint):
        return None
    if not isinstance(ticket, str) or not re.fullmatch(checkpoint['fingerprint'] + '-[a-f0-9]{16}', ticket):
        raise UpstreamPending('H3 采样标识不匹配，保留记录。')
    hits = list(root.glob(ticket + '-*.safetensors'))
    if not hits and not checkpoint.get('av_sha256') and not any(k.startswith('decode_') for k in checkpoint):
        return None
    key = checkpoint.get('av_source_key')
    if (len(hits) != 1 or key not in ('sample_prompt_id', 'memory_sample_prompt_id', 'recovery_sample_prompt_id')
            or not checkpoint.get(key) or checkpoint.get(key + '_submission_pending')):
        raise UpstreamPending('H3 采样文件或任务回执不唯一，未重复生成。')
    path = hits[0]
    digest = path.stem[len(ticket) + 1:]
    if (path.is_symlink() or path.resolve() != path or not path.is_file()
            or not re.fullmatch('[0-9a-f]{64}', digest)
            or checkpoint.get('av_sha256', digest) != digest or path.stat().st_size < 32):
        raise UpstreamPending('H3 采样文件标识已变，未重新采样。')
    with path.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != digest:
            raise UpstreamPending('H3 采样文件校验失败，未重新采样。')
    checkpoint['av_sha256'] = digest
    return path


def graphs(template, folder, ticket, closure, new_id):
    """Both decoder inputs must come from the same exact sampled pair."""
    samplers = [k for k, n in template.items() if n['class_type'] == 'SelfLiftH3Sampler']
    if len(samplers) != 1:
        raise ValueError('H3 需要唯一采样节点')
    sid, = samplers
    shared = {'ticket': ticket, 'folder': folder}
    save = new_id(template)
    sample = closure({**template, save: {'class_type': 'R52SaveH3Sample',
                                        'inputs': {**shared, 'samples': [sid, 0]}}}, save)
    end, = [k for k, n in template.items() if n['class_type'] == 'ManjuV2TraceFinish']
    # Replacing the source, then pruning the graph, keeps both original VAE settings,
    # the mux parameters and the output name, but excludes conditioning, UNet and sampling.
    decode = closure({**template, sid: {'class_type': 'R52LoadH3Sample', 'inputs': shared}}, end)
    kinds = {n['class_type'] for n in decode.values()}
    if (not {'R52LoadH3Sample', 'VAEDecodeTiled', 'VAEDecodeAudio', 'VHS_VideoCombine'} <= kinds
            or kinds - DECODERS - {'R52LoadH3Sample', 'VHS_VideoCombine', 'ManjuV2TraceFinish'}):
        raise ValueError('H3 解码节点与采样结果不匹配')
    return sample, decode


def decoder_failed(messages, prompt_id):
    return bool(prompt_id) and any(
        isinstance(item, (tuple, list)) and len(item) == 2 and item[0] == 'execution_error'
        and isinstance(item[1], dict) and item[1].get('prompt_id') == prompt_id
        and item[1].get('node_type') in DECODERS for item in messages or ())


def decode(generator, graph, checkpoint, path, persist):
    """Retry one *confirmed* decoder failure. Unknown delivery cannot imply failure."""
    for index, key in enumerate(DECODE_KEYS):
        if checkpoint.get(key + '_submission_pending'):
            raise UpstreamPending('H3 解码回执待确认，未重复提交。')
        prior = checkpoint.get(key)
        if index and not prior and checkpoint.get('decode_failed_id') != checkpoint.get(DECODE_KEYS[0]):
            raise UpstreamPending('H3 原解码失败记录不匹配。')
        known = generator.client.prompt_state(prior) if prior else None
        if known and known[0] in ('error', 'missing'):
            stopped = any(v.get('key') == key and v.get('prompt_id') == prior and v.get('confirmed_owned_stop')
                          for v in checkpoint.get('host_memory_stops', ()))
            messages = ((known[1] or {}).get('status') or {}).get('messages')
            if not index and (checkpoint.get('decode_failed_id') == prior or stopped or decoder_failed(messages, prior)):
                checkpoint['decode_failed_id'] = prior
                persist(path, checkpoint)
                continue
            raise UpstreamPending('H3 解码未完成，保留采样文件和回执，未重新采样。')
        if not prior:
            generator.before_decode(retry=bool(index))
        try:
            return generator._prompt(checkpoint, key, graph, path, known_state=known)
        except (MemoryUnavailable, UpstreamPending):
            raise
        except Exception as exc:
            ident = checkpoint.get(key)
            if index or not decoder_failed(getattr(exc, 'comfy_messages', ()), ident):
                raise
            checkpoint['decode_failed_id'] = ident
            persist(path, checkpoint)
            if generator._guard:
                generator._guard.check()
    raise UpstreamPending('H3 已保留采样文件，解码未通过。')
