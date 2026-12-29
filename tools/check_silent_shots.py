"""Read-only CPU spot check of finished clips using their saved dialogue timings."""
import argparse
import json
import math
import sqlite3
import subprocess
import time
from pathlib import Path


def silent_windows(wire, duration):
    """Leave a little room for delivery either side of a locked line."""
    shots = wire['segment']['shots']
    lines = wire['dialogue']
    if not isinstance(lines, list) or not shots or any(not isinstance(s.get('dialogue'), list) for s in shots):
        raise ValueError('缺少逐镜对白记录')
    owners = [shot for shot in shots for _ in shot['dialogue']]
    if len(owners) != len(lines):
        raise ValueError('分镜和实发对白记录数量不一致')
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('缺少有效的片段时长')
    spoken = []
    for line, shot in zip(lines, owners):
        if line.get('delivery') == 'visual_only':
            continue
        # Older approved shots can carry ordered dialogue with no per-line clock.
        start, end = line.get('start'), line.get('end')
        if start is None or end is None:
            start, end = shot['start'], shot['end']
        if not 0 <= start < end <= duration + .01:
            raise ValueError('对白时间超出片段范围')
        spoken.append((max(0, start - .5), min(duration, end + .5)))

    cursor = 0
    windows = []
    for start, end in sorted(spoken):
        if start - cursor >= 1:
            windows.append((cursor, start))
        cursor = max(cursor, end)
    if duration - cursor >= 1:
        windows.append((cursor, duration))
    return windows


def spoken_key(text):
    return ''.join(char for char in text.casefold() if char.isalnum())


def check_job(db, root, job_id, model):
    row = db.execute('SELECT status, document FROM jobs WHERE id=?', (job_id,)).fetchone()
    if not row or row[0] != 'SUCCEEDED':
        raise ValueError('找不到已完成的任务')
    job = json.loads(row[1])
    request = job['request'].get('original_request', job['request'])
    if request.get('kind') != 'video':
        raise ValueError('该任务没有已生成的分段视频')
    wire = json.loads(request['prompt_assembly']['raw_prompt'])
    windows = silent_windows(wire, request['duration'])
    lines = {spoken_key(line['text']) for line in wire['dialogue'] if line.get('delivery') != 'visual_only'}
    report = {'job_id': job_id, 'episode': job.get('episode_id'), 'segment': job.get('segment_id'),
              'windows': windows, 'findings': [], 'status': '没有足够长的无对白区间'}
    if not windows:
        return report
    import numpy as np

    media = (root / job['media_outputs'][0]['relative_path']).resolve()
    if not media.is_relative_to((root / 'media').resolve()):
        raise ValueError('任务视频路径无效')
    import os
    ffmpeg = Path(os.getenv('R52_FFMPEG_BIN') or Path(__file__).resolve().parents[1] / 'bin') / 'ffmpeg.exe'
    decoded = subprocess.run([str(ffmpeg), '-nostdin', '-v', 'error', '-i', str(media),
                              '-map', '0:a:0', '-ac', '1', '-ar', '16000', '-f', 'f32le', 'pipe:1'],
                             capture_output=True, timeout=30)
    if decoded.returncode:
        raise ValueError('成片音轨未能解码')
    audio = np.frombuffer(decoded.stdout, dtype='<f4')
    if len(audio) / 16000 + .15 < request['duration']:
        raise ValueError('成片音轨过短，无法核对全段')
    for start, end in windows:
        samples = audio[round(start * 16000):round(end * 16000)]
        segments, _ = model.transcribe(samples, language=wire.get('dialogue_language') or None,
                                       vad_filter=True, beam_size=1, word_timestamps=True,
                                       condition_on_previous_text=False)
        for segment in segments:
            words = [w for w in segment.words or [] if any(c.isalnum() for c in w.word)]
            if words:
                heard = segment.text.strip()
                report['findings'].append({'start': round(start + words[0].start, 2),
                                           'end': round(min(end, start + words[-1].end), 2),
                                           'heard': heard, 'matches_scripted_line': spoken_key(heard) in lines})
    if any(not item['matches_scripted_line'] for item in report['findings']):
        report['status'] = '疑似额外人声，请试听'
    elif report['findings']:
        report['status'] = '原台词出现在预计区间外，请试听是否晚说或重复'
    else:
        report['status'] = '抽查区间未识别出词语'
    return report


def main():
    parser = argparse.ArgumentParser(description='用本地 faster-whisper 在 CPU 抽查成片无对白区间')
    parser.add_argument('--data-dir', required=True, type=Path, help='R52 数据目录')
    parser.add_argument('--model-dir', required=True, type=Path, help='本机已有的 Whisper 模型目录')
    parser.add_argument('job_ids', nargs='+', help='已生成分段视频的任务编号')
    args = parser.parse_args()
    if not args.model_dir.is_dir():
        parser.error('本机模型目录不存在')
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        parser.error(f'请使用装有 faster-whisper 的本地语音识别环境。{exc}')

    root = args.data_dir.resolve()
    loaded = time.perf_counter()
    model = WhisperModel(str(args.model_dir.resolve()), device='cpu', compute_type='int8',
                         cpu_threads=2, local_files_only=True)
    print(json.dumps({'model_load_seconds': round(time.perf_counter() - loaded, 2)}), flush=True)
    with sqlite3.connect((root / 'r52.sqlite3').as_uri() + '?mode=ro', uri=True) as db:
        for job_id in args.job_ids:
            started = time.perf_counter()
            try:
                report = check_job(db, root, job_id, model)
            except (LookupError, ValueError, OSError, RuntimeError, TypeError, AttributeError, subprocess.TimeoutExpired) as exc:
                report = {'job_id': job_id, 'status': '未能核对', 'reason': str(exc)}
            report['seconds'] = round(time.perf_counter() - started, 2)
            print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
