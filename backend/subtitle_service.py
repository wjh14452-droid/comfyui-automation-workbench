"""Local video post-processing. The production media queue is read-only here."""
from __future__ import annotations

import argparse
import hashlib
from .build_info import BUILD_ID
import ctypes
import json
import logging
import os
from pathlib import Path
import queue
import re
import socket
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit
import uuid


MEDIA = re.compile(r'/api/workbench/media/files/(media/(JOB_[0-9a-f]{32})/([a-zA-Z0-9_.-]+\.mp4))')
PROJECT = re.compile(r'PRJ_[0-9a-f]{32}')
JOB_ID = re.compile(r'[0-9a-f]{32}')
ACTIVE = {'QUEUED', 'RUNNING'}
SERVICE = 'r52-subtitle-v1'


class SubtitleServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if os.name == 'nt':
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def restrict_cpu():
    os.environ.update(OMP_NUM_THREADS='4', MKL_NUM_THREADS='4', OPENBLAS_NUM_THREADS='2')
    if os.name == 'nt':
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        kernel.GetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
        kernel.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        handle = kernel.GetCurrentProcess()
        available, system = ctypes.c_size_t(), ctypes.c_size_t()
        if not kernel.SetPriorityClass(handle, 0x4000):  # BELOW_NORMAL_PRIORITY_CLASS
            raise ctypes.WinError(ctypes.get_last_error())
        if kernel.GetProcessAffinityMask(handle, ctypes.byref(available), ctypes.byref(system)):
            cores = [1 << i for i in range(ctypes.sizeof(available) * 8) if available.value & (1 << i)]
            if len(cores) > 2 and not kernel.SetProcessAffinityMask(handle, sum(cores[len(cores)//2:])):
                raise ctypes.WinError(ctypes.get_last_error())


def gpu_memory_check():
    """Avoid allocating a CUDA context while a video generator holds the card."""
    import shutil, subprocess
    tool=shutil.which('nvidia-smi.exe')
    if not tool:
        return None
    try:
        report=subprocess.run([tool,'--query-gpu=memory.free','--format=csv,noheader,nounits'],
                capture_output=True,text=True,timeout=4,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        values=[int(v.strip()) for v in report.stdout.splitlines() if v.strip().isdigit()]
        if report.returncode or not values:return None
        if len(values)>1 and os.environ.get('CUDA_VISIBLE_DEVICES'):return None
        return values[0]
    except (OSError,ValueError,subprocess.TimeoutExpired):
        return None

def load_temporal(device,cached=None):
    from temporal_sttn import start
    fallback=''
    if device in ('cuda','auto'):
        free=gpu_memory_check()
        if free is not None and free<5120:
            fallback='空闲显存不足 5 GiB，已改用 CPU'
        elif os.environ.get('CUDA_VISIBLE_DEVICES') in ('-1',''):
            fallback='GPU 未启用，已改用 CPU'
        else:
            try:
                return start('cuda'),'cuda',''
            except (RuntimeError,AssertionError,OSError) as exc:
                if not any(s in str(exc).lower() for s in ('cuda','显存','nvidia','driver','gpu','out of memory')):
                    raise
                fallback='GPU 不可用，已改用 CPU'
    if device=='cuda':raise ValueError(fallback.replace('，已改用 CPU','。本次指定 GPU，未切换到 CPU。可改选 CPU 或 GPU 优先后重试。'))
    return cached if cached is not None else start('cpu'),'cpu',fallback

def release_gpu():
    import gc
    gc.collect()
    torch=sys.modules.get('torch')
    if torch is not None and torch.cuda.is_initialized():
        torch.cuda.empty_cache()

from .subtitle_batches import Batches
class SubtitleJobs(Batches):
    def __init__(self, data, output, wb_port):
        self.data = data.resolve(strict=True)
        self.output = output.resolve()
        self.state = self.data / 'runtime' / 'subtitle-jobs'
        self.state.mkdir(parents=True, exist_ok=True)
        # The dynamic port may have changed. Only one process may drain a data directory.
        import msvcrt
        self.owner=(self.state.parent/'subtitle-owner.lock').open('a+b')
        self.owner.seek(0)
        try:msvcrt.locking(self.owner.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            self.owner.close()
            raise RuntimeError('当前工作台已有去字幕服务正在完成已提交的任务。')
        self.lock = threading.Lock()
        self.pending = queue.Queue()
        self.jobs = {}
        for file in self.state.glob('*.json'):
            try:
                job = json.loads(file.read_text('utf-8'))
                if job['id'] != file.stem or not JOB_ID.fullmatch(file.stem):
                    continue
                if job['status'] in ACTIVE:
                    n=int(job.get('interruptions',0))+(job['status']=='RUNNING')
                    if n>=3:
                        job.update(status='FAILED',interruptions=n,message='本集连续中断三次，可单独重试。其他集会继续。')
                    else:
                        for key in ('result','device','fallback','elapsed','regions','scan_seconds'):job.pop(key,None)
                        job.update(status='QUEUED',interruptions=n,progress=0,stage='scan',message='已恢复排队，稍后重新核对原片')
                    self.persist(job)
                self.jobs[job['id']] = job
            except (ValueError, KeyError, OSError):
                logging.warning('无法读取去字幕记录 %s', file.name)
        for row in sorted(self.jobs.values(),key=lambda j:j['created']):
            if row['status']=='QUEUED':self.pending.put(row['id'])
        self.begin_batches(wb_port)
        threading.Thread(target=self.worker, name='r52-subtitle-render', daemon=True).start()

    def persist(self, job):
        target = self.state / (job['id'] + '.json')
        temporary = target.with_suffix('.tmp')
        temporary.write_text(json.dumps(job, ensure_ascii=False), 'utf-8')
        temporary.replace(target)

    def published_source(self, project_id, source_url, *, with_manifest=False):
        if not isinstance(project_id, str) or not PROJECT.fullmatch(project_id):
            raise ValueError('项目编号无效。')
        match = MEDIA.fullmatch(source_url) if isinstance(source_url, str) else None
        if not match:
            raise ValueError('请选择工作台已经保存的分段或整集视频。')
        path, owner, _ = match.groups()
        from contextlib import closing
        with closing(sqlite3.connect((self.data / 'r52.sqlite3').as_uri() + '?mode=ro', uri=True, timeout=6)) as db:
            selected = db.execute('SELECT document FROM jobs WHERE id=? AND project_id=? AND status=?',
                                  (owner, project_id, 'SUCCEEDED')).fetchone()
        if selected is None:
            raise ValueError('本项目没有该成片的成功回执。')
        record = json.loads(selected[0])
        if record.get('published') is False:
            raise ValueError('未发布成片暂不可用。')
        if record['kind'] not in ('media_video', 'media_export', 'media_poll'):
            raise ValueError('只有已完成的视频可去字幕。')
        item = next((item for item in record.get('media_outputs', []) if item.get('relative_path') == path), None)
        if not item or not re.fullmatch(r'[0-9a-f]{64}', item.get('sha256') or ''):
            raise ValueError('该成片的文件回执不完整。')
        target = self.data.joinpath(*path.split('/'))
        directory = self.data / 'media'
        if not target.resolve(strict=True).is_relative_to(directory.resolve(strict=True)) or not target.is_file():
            raise ValueError('已保存的成片文件不存在。')
        if any(p.is_symlink() or p.is_junction() for p in (target, target.parent, directory)):
            raise ValueError('成片必须位于工作台媒体目录。')
        if target.stat().st_size != item['bytes']:
            raise ValueError('成片文件大小与工作台回执不一致。')
        result=(target, item['sha256'], record['episode_id'], record.get('segment_id'))
        if not with_manifest:return result
        from .subtitle_exports import parts_sha256
        ordered=(record.get('request') or {}).get('ordered_files') if record['kind']=='media_export' else None
        return (*result,parts_sha256(ordered) if ordered else None)

    @staticmethod
    def public(job):
        # Keep detailed file and timing proof for the local audit receipt.
        return {**{k:v for k,v in job.items() if k!='source_parts'},'result':dict(job['result']) if job.get('result') else None,
                'assembled':bool(job.get('source_parts'))}

    def list(self, project):
        with self.lock:
            return [self.public(job) for job in sorted(self.jobs.values(), key=lambda j: j['created'], reverse=True)
                    if job['project_id'] == project][:100]

    def update(self, job, durable=False, **patch):
        with self.lock:
            job.update(patch)
            if durable:
                self.persist(job)

    def worker(self):
        self.scanner=None
        self.cpu_session=None
        while True:
            job = self.jobs[self.pending.get()]
            started = time.monotonic()
            try:
                self.update(job, True, status='RUNNING',message='正在核对原片')
                with self.local_input(job) as source:
                    self.render(job,started,source)
            except Exception as exc:
                logging.exception('去字幕任务失败 %s', job['id'])
                try:self.update(job,True,status='FAILED',message=str(exc)[:500],elapsed=round(time.monotonic()-started,2))
                except OSError:logging.exception('本集失败回执暂时无法写入')
            finally:
                self.pending.task_done()
                # Reuse OCR sessions and CPU weights while other episodes are queued.
                if self.pending.empty():
                    if self.scanner is not None:self.scanner.__exit__(None,None,None)
                    self.scanner=None
                    self.cpu_session=None

    def render(self,job,started,source):
        from batch import Source
        from cleanup import inspect, process, scan_subtitles, SubtitleScanner
        from temporal_sttn import start

        path = source.path
        video = inspect(path)
        self.update(job,True,stage='scan',message='正在检测字幕')
        if self.scanner is None:self.scanner=SubtitleScanner()
        regions = scan_subtitles(video, scanner=self.scanner, progress=lambda p, message: self.update(job, progress=p*.30, message=message))
        scan_seconds = round(time.monotonic()-started, 2)
        if not regions and not video.subtitle_count:
            source.check()
            self.update(job, True, status='NO_SUBTITLES', progress=1, message='程序未检出字幕，已保留原片。',
                        elapsed=scan_seconds, scan_seconds=scan_seconds)
            return
        if regions and (video.hdr or video.rotation % 90):
            raise ValueError('本版只支持 SDR、常规旋转视频的画面字幕修复。')
        name = '_'.join(filter(None, (job['episode_id'], job['segment_id'] or '整集', '去字幕', job['id'][:8])))
        if not re.fullmatch(r'EP\d{3,6}_(?:SEG\d{4,8}|整集)_去字幕_[0-9a-f]{8}', name):
            raise ValueError('成片编号无效。')
        output = self.output / job['project_id'] / (name + ('.mp4' if regions else '.mkv'))
        if output.exists() and job.get('interruptions'):
            output=output.with_stem(output.stem+'_恢复'+str(job['interruptions']))
        self.update(job, True, stage='render', progress=.30, scan_seconds=scan_seconds, regions=len(regions),
                    message='正在准备连续帧修复' if regions else '正在复制原音视频')
        model=None
        request=job.get('requested_device','cpu')
        device='copy'
        reason=''
        if regions:
            model,device,reason=load_temporal(request,self.cpu_session)
            if device=='cpu':self.cpu_session=model
        def render_with(temporal):
            return process(video,output,regions,source_guard=source.check,temporal_session=temporal,
                           progress=lambda p,message:self.update(job,progress=.30+p*.69,message=message))
        try:
            self.update(job,True,device=device,fallback=reason)
            retry=False
            try:
                proof=render_with(model)
            except RuntimeError as exc:
                if request!='auto' or device!='cuda' or not any(a in str(exc).lower() for a in ('cuda','cudnn','out of memory','cublas')):
                    raise
                retry=True
            if retry:
                model=None
                release_gpu()
                device='cpu'
                reason='显卡修复未完成，已用 CPU 续做'
                self.update(job,True,device=device,fallback=reason,message=reason)
                if self.cpu_session is None:self.cpu_session=start('cpu')
                model=self.cpu_session
                proof=render_with(model)
        finally:
            model=None
            if device=='cuda':release_gpu()
        source.check()
        self.update(job,True,status='SUCCEEDED',progress=1,result=proof,message='去字幕副本已保存',
                    elapsed=round(time.monotonic()-started,2),device=device,fallback=reason)


def handler(service, origins, port, identity):
    class Request(BaseHTTPRequestHandler):
        def valid_host(self):
            return self.headers.get('Host') == f'127.0.0.1:{port}'

        def origin(self):
            origin = self.headers.get('Origin')
            return origin if origin in origins else None

        def response(self, code, data):
            body = json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def end_headers(self):
            if origin := self.origin():
                self.send_header('Access-Control-Allow-Origin', origin)
                self.send_header('Vary', 'Origin')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            super().end_headers()

        def do_OPTIONS(self):
            if not (self.valid_host() and self.origin()):
                return self.response(403, {'message': '仅允许工作台页面访问。'})
            self.send_response(204)
            self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type')
            if self.headers.get('Access-Control-Request-Private-Network') == 'true':
                self.send_header('Access-Control-Allow-Private-Network', 'true')
            self.end_headers()

        def do_GET(self):
            url = urlsplit(self.path)
            if not self.valid_host():
                return self.response(403, {'message': '无效的服务地址。'})
            if url.path == '/health':
                return self.response(200, {'service':SERVICE, 'scope':str(service.data), 'pid':os.getpid(),
                    'instance_id':identity, 'build_id':BUILD_ID, 'devices':['cpu','cuda','auto'], 'busy':bool(service.pending.unfinished_tasks)})
            if url.path.startswith('/result/'):
                return self.result(url)
            if not self.origin():
                return self.response(403, {'message': '仅允许工作台页面访问。'})
            project, *_ = parse_qs(url.query).get('project', [''])
            if url.path == '/jobs' and PROJECT.fullmatch(project):
                try:
                    batch_id=parse_qs(url.query).get('batch',[''])[0]
                    return self.response(200,service.state_for(project,batch_id))
                except ValueError as exc:
                    return self.response(404,{'message':str(exc)})
            return self.response(404, {'message': '找不到该去字幕任务。'})

        def do_POST(self):
            if not (self.valid_host() and self.origin()):
                return self.response(403, {'message': '仅允许工作台页面提交。'})
            if self.path not in ('/jobs','/batches'):
                return self.response(404, {'message': '接口不存在。'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 16384 or self.headers.get_content_type() != 'application/json':
                    raise ValueError('请求内容无效。')
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError('请从工作台选择一个成片。')
                if self.path=='/batches':
                    return self.response(202,service.submit_batch(body))
                job = service.submit(body.get('project_id'), body.get('source_url'), body.get('device','cpu'))
            except (ValueError, OSError, KeyError, sqlite3.Error) as exc:
                return self.response(422, {'message': str(exc)[:500]})
            self.response(202, job)

        def result(self, url):
            jid = url.path.removeprefix('/result/')
            with service.lock:
                job = service.jobs.get(jid) if JOB_ID.fullmatch(jid) else None
                result = job.get('result') if job and job['status'] == 'SUCCEEDED' else None
            path = Path(result['path']).resolve() if result else None
            if not path or not path.is_relative_to(service.output) or not path.is_file():
                return self.response(404, {'message': '去字幕副本暂不可用。'})
            with path.open('rb') as file:
                size = os.fstat(file.fileno()).st_size
                start, end, code = 0, size-1, 200
                if raw := self.headers.get('Range'):
                    match = re.fullmatch(r'bytes=(\d*)-(\d*)', raw)
                    if match and match[1]:
                        start = int(match[1])
                        end = min(end, int(match[2])) if match[2] else end
                    elif match and match[2] and int(match[2]):
                        start = max(0, size-int(match[2]))
                    else:
                        start = size
                    if start > end:
                        self.send_response(416)
                        self.send_header('Content-Range', f'bytes */{size}')
                        self.end_headers()
                        return
                    code = 206
                remaining = end-start+1
                self.send_response(code)
                self.send_header('Content-Type', 'video/mp4' if path.suffix == '.mp4' else 'video/x-matroska')
                self.send_header('Accept-Ranges', 'bytes')
                self.send_header('Content-Length', str(remaining))
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('Cross-Origin-Resource-Policy', 'same-site')
                if code == 206:
                    self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
                if 'download' in parse_qs(url.query):
                    self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(path.name))
                self.end_headers()
                file.seek(start)
                try:
                    while remaining and (part := file.read(min(remaining, 512*1024))):
                        self.wfile.write(part)
                        remaining -= len(part)
                except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
                    pass

        def log_message(self, *_):
            pass

    return Request


def main(monitor=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--tool', type=Path, required=True)
    parser.add_argument('--data-dir', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--workbench-port', type=int, required=True)
    parser.add_argument('--port',type=int)
    args = parser.parse_args()
    restrict_cpu()
    sys.path.insert(0, str(args.tool.resolve(strict=True)))
    from temporal_sttn import available
    if not available():
        raise RuntimeError('缺少已安装的 STTN 去字幕模型或运行时。')
    port = args.port or args.workbench_port + 10
    identity=hashlib.sha256(f'{os.path.normcase(str(args.data_dir.resolve()))}:{args.workbench_port}'.encode()).hexdigest()
    origins = {f'http://{host}:{args.workbench_port}' for host in ('127.0.0.1', 'localhost')}
    # Bind before recovering persisted tasks. A second launcher cannot touch a running instance.
    with SubtitleServer(('127.0.0.1', port), BaseHTTPRequestHandler) as server:
        jobs=SubtitleJobs(args.data_dir,args.output_dir,args.workbench_port)
        server.RequestHandlerClass=handler(jobs,origins,port,identity)
        def stop():
            # Finish accepted work before closing this one isolated service.
            jobs.plan_queue.join()
            jobs.pending.join()
            server.shutdown()
        if monitor:monitor(stop)
        print(json.dumps({'service': SERVICE, 'port': port, 'devices':['cpu','cuda','auto']}, ensure_ascii=False), flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
