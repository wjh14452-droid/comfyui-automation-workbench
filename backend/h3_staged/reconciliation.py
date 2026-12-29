"""Local evidence for a temporarily unreadable, already submitted H3 step."""
import json
import re
from pathlib import Path


def preparation_matches(checkpoint, prompt_id):
    # NOT_STARTED is an initial intent flag. Once sampled it may still be present.
    return bool(prompt_id and checkpoint.get('schema') == 'v2-h3-checkpoint-v1'
                and checkpoint.get('prepare_prompt_id') == prompt_id
                and checkpoint.get('sample_submission_state') == 'NOT_STARTED'
                and not any(k.endswith('_submission_pending') or
                            (k.endswith('_prompt_id') and k != 'prepare_prompt_id') or
                            k.startswith(('av_', 'decode_', 'failed_sampling_'))
                            for k in checkpoint)
                and 'video_result' not in checkpoint)


def recover_stage(generator, checkpoint, key, path, prompt_id):
    """Only promote a durable output for this exact stage. Never post here."""
    if not prompt_id or checkpoint.get(key) != prompt_id or checkpoint.get(key+'_submission_pending'):
        return False
    if key == 'prepare_prompt_id' and preparation_matches(checkpoint, prompt_id):
        return generator._prepared_bundle(path.with_suffix('.pt'), checkpoint,
                                          checkpoint['fingerprint'], path)
    if key == checkpoint.get('av_source_key') and checkpoint.get('av_ticket'):
        from .sample_checkpoint import cached_sample
        return cached_sample(checkpoint, path.parent) is not None
    return False


def verified_movie(root, checkpoint, prompt_id, request, ffmpeg_path=None):
    """The short name and timestamps are insufficient. Verify the embedded graph, too."""
    from ..media_providers import probe_video
    from ..video_format import SIZES
    fp = checkpoint.get('fingerprint', '')
    if (not isinstance(fp, str) or not re.fullmatch('[0-9a-f]{64}', fp) or
            checkpoint.get('schema') != 'v2-h3-checkpoint-v1' or not prompt_id or
            any(k.endswith('_submission_pending') for k in checkpoint)):
        return None
    split = bool(checkpoint.get('av_ticket'))
    key = ('decode_retry_prompt_id' if 'decode_retry_prompt_id' in checkpoint else
           'decode_prompt_id') if split else 'sample_prompt_id'
    if prompt_id != checkpoint.get(key):
        return None
    episode = str(request.get('episode_id',''))
    match = re.fullmatch(r'SEG(\d+)', str(request.get('segment_id','')))
    if not re.fullmatch(r'EP\d+',episode) or not match:
        return None
    directory = root / 'workbench' / 'comfy-owned' / 'output' / 'drama_workbench'
    if not directory.is_dir() or directory.resolve() != directory:
        return None
    label = f'{episode}-{int(match[1]):03d}-{fp[:8]}'
    matches = []
    for path in directory.glob(label + '_*.mp4'):
        if path.is_symlink() or path.resolve() != path or not path.is_file():
            continue
        try:
            stat = path.stat()
            meta = probe_video(path, ffmpeg_path)
            if (not any(s.get('codec_type') == 'audio' for s in meta['streams']) or
                    abs(meta['duration'] - float(request.get('duration',10))) > .15 or
                    (meta['width'],meta['height']) != tuple(SIZES[request.get('aspect','16:9')])):
                continue
            graph = json.loads(meta['tags']['comment'])['prompt']
            if isinstance(graph, str):
                graph = json.loads(graph)
            def node(kind):
                found = [n['inputs'] for n in graph.values() if n.get('class_type') == kind]
                return found[0] if len(found) == 1 else {}
            if node('VHS_VideoCombine').get('filename_prefix') != 'drama_workbench/' + label:
                continue
            if split:
                source = node('R52LoadH3Sample')
                if (not re.fullmatch(fp + '-[0-9a-f]{16}', checkpoint['av_ticket']) or
                        not re.fullmatch('[0-9a-f]{64}', checkpoint.get('av_sha256','')) or
                        (source.get('ticket'), source.get('sha256')) !=
                        (checkpoint['av_ticket'],checkpoint['av_sha256'])):
                    continue
            else:
                source = node('ManjuV2LoadH3PreparedBundle')
                if (not re.fullmatch('[0-9a-f]{64}',checkpoint.get('bundle_sha256','')) or
                        source.get('expected_fingerprint') != fp or
                        source.get('bundle_sha256') != checkpoint['bundle_sha256'] or
                        request.get('seed') is None or node('SelfLiftH3Sampler').get('seed') != request['seed']):
                    continue
            if (stat.st_size, stat.st_mtime_ns) == (path.stat().st_size, path.stat().st_mtime_ns):
                matches.append(path)
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            continue
    return matches[0] if len(matches) == 1 else None
