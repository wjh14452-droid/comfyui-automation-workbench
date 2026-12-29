"""One local video job, private checkpoints for preparation and joint AV sampling."""
from __future__ import annotations

import ctypes
import hashlib
import json
import mmap
import os
from pathlib import Path
import struct
import threading
import time
import uuid

from .generators import (GenerationResult, _node, _nodes, _safe_filename, _workflow,
                        resolve_h3_audio_references, wire_h3_audio_references)
from . import sample_checkpoint as av
from .policy import MAX_IMAGE_REFERENCES
from .policy import UpstreamPending
from .policy import (MemoryUnavailable, memory_target, commit_floor_gib,
                     PAGEFILE_LIMIT_GIB, COMMIT_WARNING_GIB, COMMIT_HARD_GIB, COMMIT_CONFIRM_SECONDS)
from .h3_bundle_verify import verify_prepared_bundle
from .comfy_reads import ComfyReadInterrupted
from .reconciliation import recover_stage


def _digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True), encoding='utf-8')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _closure(graph: dict, output_id: str) -> dict:
    """Keep exactly the nodes reachable from one output node."""
    wanted: set[str] = set()

    def visit(node_id: str) -> None:
        if node_id in wanted:
            return
        if node_id not in graph:
            raise RuntimeError(f'H3 工作流引用了不存在的节点：{node_id}')
        wanted.add(node_id)

        def links(value) -> None:
            if isinstance(value, list) and len(value) == 2 and str(value[0]) in graph and isinstance(value[1], int):
                visit(str(value[0]))
            elif isinstance(value, list):
                for item in value:
                    links(item)
            elif isinstance(value, dict):
                for item in value.values():
                    links(item)

        links(graph[node_id].get('inputs', {}))

    visit(output_id)
    return {key: value for key, value in graph.items() if key in wanted}


def _new_id(graph: dict) -> str:
    return str(max((int(key) for key in graph if str(key).isdigit()), default=900) + 1)


class _MemoryStatus(ctypes.Structure):
    _fields_ = [('length', ctypes.c_ulong), ('memory_load', ctypes.c_ulong),
                ('total_phys', ctypes.c_ulonglong), ('available_phys', ctypes.c_ulonglong),
                ('total_pagefile', ctypes.c_ulonglong), ('available_pagefile', ctypes.c_ulonglong),
                ('total_virtual', ctypes.c_ulonglong), ('available_virtual', ctypes.c_ulonglong),
                ('available_extended_virtual', ctypes.c_ulonglong)]


def _win_memory_status() -> _MemoryStatus:
    status = _MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not ctypes.WinDLL('kernel32').GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError('GlobalMemoryStatusEx failed')
    return status


def _available_commit_gib() -> float:
    return _win_memory_status().available_pagefile / 1024**3


def _system_memory_gib() -> tuple[float, float]:
    """Read physical RAM and actual Windows paging-file use without psutil."""
    status = _win_memory_status()
    query = ctypes.WinDLL('ntdll').NtQuerySystemInformation
    query.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                      ctypes.POINTER(ctypes.c_ulong)]
    query.restype = ctypes.c_long
    size = 65536
    while size <= 1024 * 1024:
        data = ctypes.create_string_buffer(size)
        needed = ctypes.c_ulong()
        result = query(18, data, size, ctypes.byref(needed))  # SystemPageFileInformation
        if result == 0:
            used_pages = 0
            offset = 0
            while True:
                if offset + 16 > size:
                    raise OSError('Invalid Windows pagefile information')
                next_offset, _total, in_use, _peak = struct.unpack_from('<IIII', data, offset)
                used_pages += in_use
                if not next_offset:
                    break
                offset += next_offset
            return status.available_phys / 1024**3, used_pages * mmap.PAGESIZE / 1024**3
        if result != -1073741820:  # STATUS_INFO_LENGTH_MISMATCH
            raise OSError(f'NtQuerySystemInformation failed: 0x{result & 0xffffffff:08x}')
        size = max(size * 2, needed.value)
    raise OSError('Windows pagefile information exceeds 1 MiB')


def _reclaim_idle_cache():
    # This worker owns the read-only storyboard projection. Active readers retain
    # their own references. Never evict GPU models in the middle of a sampler.
    import gc
    from .. import storyboard_series
    storyboard_series.clear()
    gc.collect()


def _runtime_metrics(_gpu_index: int) -> tuple[float, float, float]:
    """Monitor host memory independently of GPU VRAM telemetry."""
    return (*_system_memory_gib(), _available_commit_gib())


class H3RuntimeGuard:
    """Protect host memory while aborting only the leased worker's prompt."""

    def __init__(self, gpu_index: int, abort_prompt, *, metrics=_runtime_metrics,
                 interval: float = .5, min_available_gib: float = 32,
                 reclaim=_reclaim_idle_cache):
        self.reclaim = reclaim
        self._next_reclaim = 0
        self._commit_low_since = None
        self._in_commit_warning = False
        self.gpu_index, self.abort_prompt = gpu_index, abort_prompt
        self.metrics, self.interval = metrics, interval
        self.min_available_gib = memory_target({'host_memory_target_gib': min_available_gib})
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self._prompt_id: str | None = None
        self._aborted_prompt: str | None = None
        self.reason: str | None = None
        self.abort_error: str | None = None
        self.confirmed_prompt: str | None = None

    def __enter__(self):
        self._thread = threading.Thread(target=self._monitor, name='v2-h3-runtime-guard', daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc):
        self.stop()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=30)
            if self._thread.is_alive():
                raise RuntimeError('V2 H3 运行期监控未能停止，不能确认当前任务安全')
        self.check()

    def check(self) -> None:
        with self._lock:
            reason, abort_error = self.reason, self.abort_error
        if reason:
            suffix = f'；中断 V2 当前任务失败：{abort_error}' if abort_error else ''
            if not abort_error and (reason.startswith('主机可用内存') or reason.startswith('页面文件已用') or reason.startswith('系统剩余可提交内存')):
                raise MemoryUnavailable(f'V2 H3 运行期保护停止当前任务：{reason}；等待内存恢复后自动续接')
            raise RuntimeError(f'V2 H3 运行期保护停止当前任务：{reason}{suffix}')

    def begin_prompt(self, prompt_id: str) -> None:
        with self._lock:
            self._prompt_id = prompt_id
        self._abort_if_needed()
        self.check()

    def end_prompt(self, prompt_id: str) -> None:
        with self._lock:
            if self._prompt_id == prompt_id:
                self._prompt_id = None
        self.check()

    def observe(self, ram_available_gib: float, pagefile_used_gib: float, commit_available_gib=None) -> None:
        with self._lock:
            if not self.reason:
                floor = commit_floor_gib(ram_available_gib, pagefile_used_gib, self.min_available_gib)
                if ram_available_gib < self.min_available_gib:
                    self.reason = f'主机可用内存 {ram_available_gib:.2f} GiB 低于 {self.min_available_gib:g} GiB'
                elif pagefile_used_gib > PAGEFILE_LIMIT_GIB:
                    self.reason = f'页面文件已用 {pagefile_used_gib:.2f} GiB 超过 {PAGEFILE_LIMIT_GIB} GiB'
                elif commit_available_gib is None or commit_available_gib >= floor:
                    self._commit_low_since = None
                else:
                    now = time.monotonic()
                    if self._commit_low_since is None:
                        self._commit_low_since = now
                    hard = commit_available_gib < COMMIT_HARD_GIB
                    elapsed = now - self._commit_low_since
                    if hard or elapsed >= COMMIT_CONFIRM_SECONDS:
                        limit = COMMIT_HARD_GIB if hard else floor
                        how = '低于紧急线' if hard else f'连续 {elapsed:.1f} 秒低于'
                        self.reason = (f'系统剩余可提交内存 {commit_available_gib:.2f} GiB {how} {limit:g} GiB'
                                       f'（物理可用 {ram_available_gib:.1f} GiB，分页已用 {pagefile_used_gib:.1f} GiB）')
        self._abort_if_needed()

    def _abort_if_needed(self) -> None:
        with self._lock:
            prompt_id = self._prompt_id if self.reason else None
            if not prompt_id or prompt_id == self._aborted_prompt:
                return
            self._aborted_prompt = prompt_id
        try:
            self.abort_prompt(prompt_id)
            with self._lock:
                self.confirmed_prompt = prompt_id
        except Exception as exc:
            with self._lock:
                self.abort_error = str(exc)

    def probe(self):
        values = self.metrics(self.gpu_index)
        ram, page, commit = values
        warning = commit is not None and commit < COMMIT_WARNING_GIB
        emergency = (ram < self.min_available_gib or page > PAGEFILE_LIMIT_GIB or
                     (commit is not None and commit < COMMIT_HARD_GIB))
        # A crossing gets one prompt cache reclaim and a second measurement.
        # Do not repeatedly clear storyboard caches on a stable low plateau.
        if ram < self.min_available_gib + 2 or page > PAGEFILE_LIMIT_GIB - 1 or (commit is not None and commit < 9):
            if emergency or (warning and not self._in_commit_warning) or time.monotonic() >= self._next_reclaim:
                self._next_reclaim = time.monotonic() + 30
                try:
                    self.reclaim()
                except Exception:
                    pass
                try:
                    values = self.metrics(self.gpu_index)
                except Exception:
                    if not emergency:
                        raise
        self._in_commit_warning = values[2] is not None and values[2] < COMMIT_WARNING_GIB
        self.observe(*values)

    def _monitor(self) -> None:
        errors = 0
        while not self._stop.is_set():
            try:
                self.probe()
                errors = 0
            except Exception as exc:
                errors += 1
                if errors >= 3:
                    with self._lock:
                        if not self.reason:
                            self.reason = f'连续 3 次无法读取主机内存监控：{exc}'
                    self._abort_if_needed()
            with self._lock:
                tripped = self.reason is not None
            if tripped:
                return
            self._stop.wait(self.interval)


class H3TwoStageVideoGenerator:
    """The V2 video adapter calls generate_v2 with the complete versioned request."""

    def __init__(self, client, workflow_path: str, settings: dict, restart_worker=None,
                 gpu_index: int | None = None, abort_prompt=None, guard_factory=H3RuntimeGuard,
                 host_memory_guard: bool = True):
        self.client, self.workflow_path, self.settings = client, workflow_path, settings
        self.restart_worker = restart_worker
        self.gpu_index, self.abort_prompt, self.guard_factory = gpu_index, abort_prompt, guard_factory
        self.host_memory_guard = host_memory_guard
        self._guard: H3RuntimeGuard | None = None
        self._memory_prompt = None

    def _runtime_guard(self):
        if not self.host_memory_guard:
            return None
        if self.gpu_index != 0 or not callable(self.abort_prompt):
            raise RuntimeError('V2 H3 运行期保护仅允许已托管的物理 GPU0 Worker')
        if self.guard_factory is H3RuntimeGuard:
            return self.guard_factory(self.gpu_index, self.abort_prompt,
                                      min_available_gib=memory_target(self.settings))
        return self.guard_factory(self.gpu_index, self.abort_prompt)

    def _cache_root(self) -> Path:
        install = Path(str(self.settings.get('comfy_install_path') or '')).expanduser().resolve()
        if not install.is_dir():
            raise RuntimeError('两阶段模式需要有效的 V2 ComfyUI 安装目录')
        parent = install if (install / 'ComfyUI').is_dir() else install.parent
        if not (parent / 'ComfyUI' / 'custom_nodes' / 'manju_h3_pipeline').is_dir():
            raise RuntimeError('V2 ComfyUI 缺少 H3 预处理节点')
        return parent / 'runtime' / 'prepared'

    def _size(self, aspect: str, duration: float) -> tuple[int, int, int]:
        w, h, q = (max(32, int(self.settings.get(key, default))) // 32 * 32
                   for key, default in (('video_width', 768), ('video_height', 448), ('video_square', 512)))
        width, height = {'16:9': (w, h), '9:16': (h, w), '1:1': (q, q)}.get(aspect, (w, h))
        length = max(5, round(duration * 24))
        length += (5 - length % 17) % 17
        return width, height, length

    def _references(self, project_dir: Path, request: dict) -> list[dict]:
        refs = request.get('references') or []
        if not 1 <= len(refs) <= MAX_IMAGE_REFERENCES:
            raise RuntimeError(f'H3 两阶段模式需要 1–{MAX_IMAGE_REFERENCES} 张参考图')
        root = project_dir.resolve()
        found = []
        for item in refs:
            relative = str(item.get('relative_path') or '')
            candidate = (root / relative).resolve()
            if root not in candidate.parents or not candidate.is_file() or candidate.suffix.lower() not in {'.png', '.jpg', '.jpeg', '.webp'}:
                raise RuntimeError('参考图片不存在或路径不属于当前项目')
            found.append({'relative_path': relative, 'image_id': item.get('image_id'),
                          'image_version': item.get('image_version'), 'sha256': _digest_file(candidate),
                          'absolute_path': candidate})
        return found

    def _continuity_first_frame(self, project_dir: Path, request: dict) -> dict | None:
        if 'continuity_first_frame' not in request:
            return None
        frame = request['continuity_first_frame']
        if not isinstance(frame, dict):
            raise ValueError('H3 连贯首帧记录无效')
        relative, expected, source = (frame.get(key) for key in ('relative_path', 'sha256', 'source_job_id'))
        if not all(isinstance(value, str) and value.strip() for value in (relative, expected, source)):
            raise ValueError('H3 连贯首帧缺少路径、哈希或来源任务')
        path = Path(relative)
        candidate = (project_dir / path).resolve()
        if (path.anchor or project_dir not in candidate.parents or not candidate.is_file()
                or candidate.suffix.lower() not in {'.png', '.jpg', '.jpeg', '.webp'}):
            raise ValueError('H3 连贯首帧不存在或路径不属于当前工作台')
        if _digest_file(candidate) != expected:
            raise ValueError('H3 连贯首帧文件已变化')
        return {'relative_path': relative, 'sha256': expected, 'source_job_id': source,
                'absolute_path': candidate}

    def _checkpoint(self, path: Path, fingerprint: str) -> dict:
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {'schema': 'v2-h3-checkpoint-v1', 'fingerprint': fingerprint,
                    'sample_submission_state': 'NOT_STARTED'}
        if not isinstance(value, dict) or value.get('schema') != 'v2-h3-checkpoint-v1' or value.get('fingerprint') != fingerprint:
            raise ValueError('H3 checkpoint schema/fingerprint mismatch; refusing reset')
        return value

    def _prompt(self, checkpoint: dict, key: str, graph: dict, path: Path, known_state=None,
                *, bounded=False, before_submit=None, after_submit=None):
        guard = self._guard
        if guard:
            guard.check()
        prompt_id = checkpoint.get(key)
        if key in checkpoint and (not isinstance(prompt_id, str) or not prompt_id.strip()):
            raise UpstreamPending('H3 saved provider ID invalid; refusing duplicate submission')
        if prompt_id:
            state, history = known_state if known_state is not None else self.client.prompt_state(prompt_id)
            memory_stopped = any(item.get('key') == key and item.get('prompt_id') == prompt_id
                                 for item in checkpoint.get('host_memory_stops', []) if isinstance(item, dict))
            if state == 'missing' and memory_stopped:
                state = 'error'  # This exact prompt was stopped by our owned-worker guard.
            if state == 'missing' or state not in {'success', 'error', 'running', 'pending'}:
                raise UpstreamPending('H3 saved provider ID unresolved; refusing duplicate submission')
            if state == 'error':
                if (key not in {'prepare_prompt_id', 'memory_sample_prompt_id'} or not memory_stopped
                        or checkpoint.get(key + '_submission_pending')):
                    raise UpstreamPending('H3 该阶段已失败，保留原回执，不自动重新提交。')
                # The owned guard stopped this exact attempt.
                checkpoint.pop(key)
                prompt_id = None
            elif state == 'success':
                if guard:
                    guard.check()
                return prompt_id, history
        if not prompt_id:
            pending_key = key + '_submission_pending'
            if checkpoint.get(pending_key):
                raise UpstreamPending('H3 submission receipt unknown; refusing duplicate submission')
            ready=getattr(self.client,'check_local_stage',None)
            if callable(ready):ready()
            checkpoint[pending_key] = True
            reserve=getattr(self.client,'reserve_local_submission',None)
            if callable(reserve):
                checkpoint['local_submission']=reserve(checkpoint,key,graph)
            _atomic_json(path, checkpoint)
            if key in {'prepare_prompt_id', 'memory_sample_prompt_id'}:
                for node in graph.values():
                    trace = node.get('inputs', {}).get('trace_path')
                    if isinstance(trace, str) and trace:
                        Path(trace + '.stop').unlink(missing_ok=True)
            if callable(before_submit):
                before_submit()
            prompt_id = self.client.submit(graph)
            if not isinstance(prompt_id, str) or not prompt_id.strip():
                raise UpstreamPending('H3 submission returned no provider ID; receipt remains unknown')
            checkpoint[key] = prompt_id
            checkpoint.pop(pending_key)
            checkpoint.pop('local_submission',None)
            _atomic_json(path, checkpoint)
            if callable(after_submit):
                after_submit(prompt_id)
        if guard:
            self._memory_prompt = (checkpoint, path, key, prompt_id)
            guard.begin_prompt(prompt_id)
        try:
            try:
                history = self.client.wait(prompt_id, timeout=3600)
            except ComfyReadInterrupted:
                if guard:
                    guard.check()
                if not recover_stage(self, checkpoint, key, path, prompt_id):
                    raise
                history = None  # preparation and split sampling consume files, not history
        except Exception:
            for node in graph.values():
                trace = node.get('inputs', {}).get('trace_path')
                if isinstance(trace, str) and trace:
                    Path(trace + '.stop').touch()
            raise
        finally:
            if guard:
                guard.end_prompt(prompt_id)
        self._memory_prompt = None
        return prompt_id, history

    def generate_v2(self, project_dir: Path, request: dict) -> GenerationResult:
        guard = self._runtime_guard()
        self._guard = guard
        self._memory_prompt = None
        try:
            if guard:
                with guard:
                    return self._generate_v2(project_dir, request)
            return self._generate_v2(project_dir, request)
        except MemoryUnavailable as exc:
            if (guard and self._memory_prompt and guard.confirmed_prompt == self._memory_prompt[3]
                    and guard.abort_error is None):
                checkpoint, path, key, prompt_id = self._memory_prompt
                stops = checkpoint.setdefault('host_memory_stops', [])
                if not any(item.get('key') == key and item.get('prompt_id') == prompt_id for item in stops):
                    stops.append({'key': key, 'prompt_id': prompt_id, 'reason': str(exc),
                                  'confirmed_owned_stop': True, 'stopped_at': time.time()})
                    _atomic_json(path, checkpoint)
            raise
        finally:
            self._guard = None
            self._memory_prompt = None

    def _generate_v2(self, project_dir: Path, request: dict) -> GenerationResult:
        project_dir = project_dir.resolve()
        template = _workflow(self.workflow_path)
        if not _nodes(template, 'SelfLiftH3Sampler') or not _nodes(template, 'MiniMaxH3ReferenceToVideo'):
            raise RuntimeError('两阶段模式需要 H3 SelfLift 多参考 API 工作流')
        width, height, length = self._size(str(request.get('generation_config', {}).get('aspect') or '16:9'),
                                           float(request['duration']))
        refs = self._references(project_dir, request)
        audio_refs = resolve_h3_audio_references(project_dir, request.get('audio_references'))
        first_frame = self._continuity_first_frame(project_dir, request)
        seed = request.get('generation_config', {}).get('seed')
        if seed is None:
            label = f"{request['episode_id']}-{int(request['segment_order']):03d}"
            seed = int.from_bytes(hashlib.sha256((label + str(request['prompt'])).encode()).digest()[:8], 'big')
        seed = int(seed)
        identity = {'schema': 'v2-h3-two-stage-v1', 'job_id': request.get('job_id'),
                    'prompt': request['prompt'], 'width': width, 'height': height, 'length': length,
                    'seed': seed, 'references': [{key: value for key, value in ref.items() if key != 'absolute_path'} for ref in refs],
                    'workflow_sha256': _digest_file(Path(self.workflow_path).resolve())}
        if audio_refs:
            identity['audio_references'] = [{key: value for key, value in ref.items() if key != 'absolute_path'}
                                            for ref in audio_refs]
        if first_frame:
            identity['continuity_first_frame'] = {
                key: value for key, value in first_frame.items() if key != 'absolute_path'
            }
        fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        project_hash = hashlib.sha256(str(project_dir).encode()).hexdigest()[:16]
        root = self._cache_root() / project_hash
        root.mkdir(parents=True, exist_ok=True)
        bundle = root / f'{fingerprint}.pt'
        checkpoint_path = root / f'{fingerprint}.json'
        checkpoint = self._checkpoint(checkpoint_path, fingerprint)

        legacy_reader = request.get('_h3_legacy_memory_stop')
        if (callable(legacy_reader) and not checkpoint.get('host_memory_stops')
                and not checkpoint.get('failed_sampling_recovery')
                and not any(name.endswith('_submission_pending') and value
                            for name, value in checkpoint.items())):
            legacy = legacy_reader(checkpoint)
            legacy_key = 'sample_prompt_id' if checkpoint.get('sample_prompt_id') else 'prepare_prompt_id'
            legacy_id = checkpoint.get(legacy_key)
            if legacy and isinstance(legacy_id, str) and legacy_id:
                state, _ = self.client.prompt_state(legacy_id)
                if state in {'error', 'missing'}:
                    queue = self.client.queue_snapshot()
                    if not queue['queue_running'] and not queue['queue_pending']:
                        checkpoint['host_memory_stops'] = [{**legacy, 'key': legacy_key,
                            'prompt_id': legacy_id, 'confirmed_owned_stop': True,
                            'stopped_at': time.time(), 'fingerprint': fingerprint}]
                        _atomic_json(checkpoint_path, checkpoint)

        ready = checkpoint.get('video_result')
        if ready and (project_dir / ready.get('relative_path', '')).is_file():
            return GenerationResult(**ready)

        saved_av = av.cached_sample(checkpoint, root)
        sample_state = None
        sampling_recovery = None
        sample_key = 'sample_prompt_id'
        sample_id = checkpoint.get('sample_prompt_id')
        if 'sample_prompt_id' in checkpoint and (not isinstance(sample_id, str) or not sample_id.strip()):
            raise UpstreamPending('H3 sampling provider ID invalid; reconciliation required')
        if ('sample_submission_state' in checkpoint
                and checkpoint['sample_submission_state'] not in {'NOT_STARTED', 'UNKNOWN_ORPHAN'}):
            raise UpstreamPending('H3 sampling submission state unknown; reconciliation required')
        if checkpoint.get('sample_prompt_id_submission_pending'):
            raise UpstreamPending('H3 sampling submission receipt unknown; reconciliation required')
        if saved_av:
            # A confirmed AV file supersedes stale sampling history, including a
            # guard stop between the atomic save and the ComfyUI completion event.
            sample_key = checkpoint['av_source_key']
            sample_state = ('success', None)
        elif checkpoint.get('sample_prompt_id'):
            sample_state = self.client.prompt_state(checkpoint['sample_prompt_id'])
            from .policy import MARKER, KEY
            origin = checkpoint.get('host_memory_sample_origin')
            stops = checkpoint.get('host_memory_stops', [])
            stopped = {item.get('prompt_id') for item in stops if isinstance(item, dict)
                       and item.get('confirmed_owned_stop') is True
                       and item.get('key') in {'sample_prompt_id', KEY, 'memory_sample_prompt_id'}}
            latest_original = checkpoint.get(KEY) if MARKER in checkpoint else checkpoint['sample_prompt_id']
            decode_oom_id = request.get('_memory_decode_oom_id')
            if decode_oom_id == latest_original and sample_state[0] in {'error', 'missing'}:
                stopped.add(decode_oom_id)
            if origin is not None or latest_original in stopped:
                if origin is None:
                    original_state = self.client.prompt_state(latest_original)
                    if original_state[0] in {'running', 'pending', 'success'}:
                        sample_state = original_state
                        sample_key = KEY if MARKER in checkpoint else 'sample_prompt_id'
                    elif original_state[0] in {'missing', 'error'}:
                        origin = {'prompt_id': latest_original, 'fingerprint': fingerprint}
                        checkpoint['host_memory_sample_origin'] = origin
                        _atomic_json(checkpoint_path, checkpoint)
                    else:
                        raise UpstreamPending('H3 memory-stopped provider state unresolved')
                if origin is not None:
                    if (not isinstance(origin, dict) or origin.get('prompt_id') != latest_original
                            or origin.get('fingerprint') != fingerprint or latest_original not in stopped):
                        raise UpstreamPending('H3 memory continuation identity differs; original receipt retained')
                    sample_key = 'memory_sample_prompt_id'
                    retry_id = checkpoint.get(sample_key)
                    if checkpoint.get(sample_key + '_submission_pending'):
                        raise UpstreamPending('H3 memory continuation receipt unknown; no duplicate submission')
                    if retry_id is not None and (not isinstance(retry_id, str) or not retry_id.strip()):
                        raise UpstreamPending('H3 memory continuation provider ID invalid')
                    sample_state = self.client.prompt_state(retry_id) if retry_id else None
                    if sample_state is not None and sample_state[0] in {'missing', 'error'}:
                        resource_failure = checkpoint.get('confirmed_sample_resource_failure')
                        confirmed = (isinstance(resource_failure, dict)
                                     and resource_failure.get('prompt_id') == retry_id
                                     and resource_failure.get('fingerprint') == fingerprint
                                     and resource_failure.get('windows_error') == 1450)
                        if retry_id not in stopped and not confirmed:
                            raise UpstreamPending('H3 memory retry failed for another reason or is unknown')
                        if confirmed:
                            checkpoint.pop(sample_key)
                            checkpoint.pop('confirmed_sample_resource_failure')
                            _atomic_json(checkpoint_path, checkpoint)
                            sample_state = None
                        else:
                            sample_state = ('error', sample_state[1])
            elif MARKER in checkpoint or sample_state[0] == 'missing':
                if self.gpu_index != 0 or (MARKER in checkpoint and sample_state[0] == 'success'):
                    raise UpstreamPending('H3 bounded recovery GPU or original success state conflicts; no resubmission')
                evidence_reader = request.get('_h3_failure_recovery')
                runtime = {'identity': identity, 'fingerprint': fingerprint, 'checkpoint': checkpoint,
                           'checkpoint_path': str(checkpoint_path), 'bundle_path': str(bundle),
                           'combine_node_id': _nodes(template, 'VHS_VideoCombine')[0][0],
                           'gpu_index': self.gpu_index}
                sampling_recovery = (evidence_reader(runtime, phase='inspect')
                                     if callable(evidence_reader) else None)
                if not sampling_recovery:
                    raise UpstreamPending('H3 sampling provider ID unresolved; no exact native failure receipt')
                if MARKER not in checkpoint:
                    evidence_reader(runtime, phase='authorize')
                    checkpoint[MARKER] = sampling_recovery['marker']
                    _atomic_json(checkpoint_path, checkpoint)
                sample_key = KEY
                retry_id = checkpoint.get(KEY)
                if sampling_recovery['send_started'] and not retry_id:
                    raise UpstreamPending('H3 sampling retry result unknown; original one-send allowance retained')
                sample_state = self.client.prompt_state(retry_id) if retry_id else None
                if sample_state is not None:
                    if sample_state[0] not in {'success', 'running', 'pending'}:
                        raise UpstreamPending('H3 bounded sampling retry unresolved or failed; no further submission')
                    # Catch up a durable checkpoint ID after an interrupted DB save.
                    evidence_reader(runtime, phase='submitted', prompt_id=retry_id)
            elif sample_state[0] not in {'success', 'error', 'running', 'pending'}:
                raise UpstreamPending('H3 sampling provider ID unresolved; refusing preparation/restart/resubmission')
        elif checkpoint.get('sample_prompt_id_submission_pending') or checkpoint.get('sample_submission_state') == 'UNKNOWN_ORPHAN':
            raise UpstreamPending('H3 sampling receipt is UNKNOWN_ORPHAN; reconciliation required')
        active_sample = sample_state is not None and sample_state[0] in {'success', 'running', 'pending'}
        # Native recovery proof already verifies the unchanged bundle hash/CRC.
        # It neither uploads references nor prepares or restarts the GPU worker.
        prepared = active_sample or bool(sampling_recovery) or self._prepared_bundle(bundle, checkpoint, fingerprint, checkpoint_path)
        if not checkpoint.get('sample_prompt_id') and checkpoint.get('sample_submission_state') != 'NOT_STARTED':
            raise UpstreamPending('H3 prepared bundle recovered; sampling remains UNKNOWN_ORPHAN')
        if not prepared:
            if checkpoint.get('bundle_sha256') and not bundle.is_file():
                checkpoint.pop('prepare_prompt_id', None)
                checkpoint.pop('bundle_sha256', None)
            condition_id, condition = _nodes(template, 'MiniMaxH3ReferenceToVideo')[0]
            condition['inputs'].update(prompt=str(request['prompt']), width=width, height=height,
                                       length=length, ref_image_size='match')
            for key in list(condition['inputs']):
                if key.startswith('ref_images.'):
                    del condition['inputs'][key]
            trace_path = str(root / f'{fingerprint}-prepare.jsonl')
            for index, ref in enumerate(refs):
                uploaded = self.client.upload_image(ref['absolute_path'])
                load_id = _new_id(template)
                template[load_id] = {'class_type': 'LoadImage', 'inputs': {'image': uploaded}}
                source_id = load_id
                if index == 0:
                    trace_id = _new_id(template)
                    template[trace_id] = {'class_type': 'ManjuV2TraceStartImage',
                                          'inputs': {'image': [load_id, 0], 'trace_path': trace_path}}
                    source_id = trace_id
                condition['inputs'][f'ref_images.ref_image_{index}'] = [source_id, 0]
            wire_h3_audio_references(self.client, template, condition['inputs'], audio_refs)
            zero_id, zero = _nodes(template, 'ConditioningZeroOut')[0]
            positive_id = condition_id
            if first_frame:
                frame_id = _new_id(template)
                uploaded = self.client.upload_image(first_frame['absolute_path'])
                template[frame_id] = {'class_type': 'LoadImage', 'inputs': {'image': uploaded}}
                positive_id = _new_id(template)
                template[positive_id] = {'class_type': 'MiniMaxH3AddGuide', 'inputs': {
                    'positive': [condition_id, 0], 'latent': [condition_id, 1],
                    'vae': condition['inputs']['vae'], 'image': [frame_id, 0], 'frame_idx': 0,
                }}
                zero['inputs']['conditioning'] = [positive_id, 0]
            save_id = _new_id(template)
            template[save_id] = {'class_type': 'ManjuV2SaveH3PreparedBundle', 'inputs': {
                'positive': [positive_id, 0], 'negative': [zero_id, 0], 'latent': [condition_id, 1],
                'bundle_path': str(bundle), 'metadata': json.dumps({'fingerprint': fingerprint}),
                'trace_path': trace_path}}
            self._prompt(checkpoint, 'prepare_prompt_id', _closure(template, save_id), checkpoint_path)
            if not bundle.is_file() or bundle.stat().st_size == 0:
                checkpoint.pop('prepare_prompt_id', None)
                _atomic_json(checkpoint_path, checkpoint)
                raise RuntimeError('H3 预处理完成，但没有生成准备文件')
            checkpoint['bundle_sha256'] = _digest_file(bundle)
            _atomic_json(checkpoint_path, checkpoint)

        before_sample = request.get('_before_sample')
        if callable(before_sample):
            before_sample()
        if [ref['sha256'] for ref in self._references(project_dir, request)] != [ref['sha256'] for ref in refs]:
            raise RuntimeError('参考图内容已变化，停止使用旧预处理结果')
        if [ref['sha256'] for ref in resolve_h3_audio_references(project_dir, request.get('audio_references'))] != [ref['sha256'] for ref in audio_refs]:
            raise RuntimeError('人物参考音频内容已变化，停止使用旧预处理结果')
        if not callable(self.restart_worker):
            raise RuntimeError('两阶段 H3 采样需要 V2 托管 ComfyUI 完整重启；当前未配置进程托管')
        if not active_sample and not sampling_recovery:
            self.restart_worker()
        if callable(before_sample):
            before_sample()

        sample = _workflow(self.workflow_path)
        trace_name = ('recovery1-sample' if sampling_recovery else
                      'memory-sample' if sample_key == 'memory_sample_prompt_id' else 'sample')
        trace_path = str(root / f'{fingerprint}-{trace_name}.jsonl')
        load_id = _new_id(sample)
        sample[load_id] = {'class_type': 'ManjuV2LoadH3PreparedBundle', 'inputs': {
            'bundle_path': str(bundle), 'bundle_sha256': checkpoint.get('bundle_sha256', ''),
            'expected_fingerprint': fingerprint, 'trace_path': trace_path}}
        sampler = _node(sample, 'SelfLiftH3Sampler')
        sampler['inputs'].update(positive=[load_id, 0], negative=[load_id, 1],
                                 latent_image=[load_id, 2], seed=seed)
        combine_id, combine = _nodes(sample, 'VHS_VideoCombine')[0]
        combine['inputs']['filename_prefix'] = 'drama_workbench/' + _safe_filename(
            f"{request['episode_id']}-{int(request['segment_order']):03d}-{fingerprint[:8]}")
        finish_id = _new_id(sample)
        sample[finish_id] = {'class_type': 'ManjuV2TraceFinish', 'inputs': {
            'filenames': [combine_id, 0], 'trace_path': trace_path}}
        # Existing in-flight combined graphs must be polled as submitted. All
        # newly managed jobs persist their joint video/audio sample before VAE.
        split = bool(checkpoint.get('av_ticket') or
                     (self.settings.get('sample_checkpoint') and not active_sample))
        if split:
            ticket = av.ticket_for(checkpoint, sample_key)
            sampling_graph, decode_graph = av.graphs(sample, root.name, ticket, _closure, _new_id)
        else:
            sampling_graph = _closure(sample, finish_id)
        if not saved_av:
            try:
                sample_id, history = self._prompt(checkpoint, sample_key, sampling_graph, checkpoint_path,
                    known_state=sample_state, bounded=bool(sampling_recovery),
                    before_submit=(lambda: evidence_reader(runtime, phase='start')) if sampling_recovery else None,
                    after_submit=(lambda prompt_id: evidence_reader(runtime, phase='submitted', prompt_id=prompt_id))
                                 if sampling_recovery else None)
            finally:
                if split:
                    Path(trace_path + '.stop').touch()
        if split:
            saved_av = av.cached_sample(checkpoint, root)
            if not saved_av:
                raise UpstreamPending('H3 采样回执缺少音视频文件，未重复生成。')
            _atomic_json(checkpoint_path, checkpoint)
            decode_graph[next(k for k,n in decode_graph.items() if n['class_type']=='R52LoadH3Sample')]['inputs']['sha256'] = checkpoint['av_sha256']
            sample_id, history = av.decode(self, decode_graph, checkpoint, checkpoint_path, _atomic_json)
        if self._guard:
            # The Comfy prompt is complete. Stop observing before recording a
            # successful result, so a late trip cannot leave a reusable success.
            self._guard.stop()
        outputs = [item for item in self.client.output_files(history)
                   if Path(item['filename']).suffix.lower() in {'.mp4', '.webm', '.mov', '.mkv'}]
        if not outputs:
            raise RuntimeError('H3 采样已结束，但没有返回视频文件')
        name = f"{request['episode_id']}-{int(request['segment_order']):03d}"
        rel = Path('media') / 'videos' / f'comfy-{sample_id}-{_safe_filename(name)}{Path(outputs[0]["filename"]).suffix.lower()}'
        target = project_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        self.client.download(outputs[0], target)
        result = GenerationResult(str(rel).replace('\\', '/'), None, 'comfyui-minimax-h3', {
            'prompt_id': sample_id, 'prepare_prompt_id': checkpoint.get('prepare_prompt_id'),
            'seed': seed, 'width': width, 'height': height, 'length': length, 'fps': 24,
            'workflow': str(self.workflow_path), 'sampler': 'selflift-two-stage',
            'references': [ref['relative_path'] for ref in refs],
            'audio_references': [{key: value for key, value in ref.items() if key != 'absolute_path'} for ref in audio_refs],
            'source_file': outputs[0]['filename'],
            'trace_prepare': str(root / f'{fingerprint}-prepare.jsonl'), 'trace_sample': trace_path})
        if split:
            result.metadata.update(sample_prompt_id=checkpoint[sample_key], decode_prompt_id=sample_id,
                                   decode_retried=bool(checkpoint.get('decode_retry_prompt_id')))
        if sampling_recovery:
            result.metadata['failed_sampling_recovery'] = checkpoint[MARKER]
            result.metadata['original_sample_prompt_id'] = checkpoint['sample_prompt_id']
        checkpoint['video_result'] = {'relative_path': result.relative_path, 'poster_path': result.poster_path,
                                      'provider': result.provider, 'metadata': result.metadata}
        _atomic_json(checkpoint_path, checkpoint)
        # A completed segment can be regenerated by making a new V2 Job; the
        # successful job no longer needs its large intermediate tensor file.
        for item in (bundle, saved_av):
            if item is not None:
                try:
                    item.unlink(missing_ok=True)
                except OSError:
                    import logging
                    logging.getLogger(__name__).warning('H3 缓存文件仍在使用，已保留成功结果。')
        return result

    def before_decode(self, *, retry):
        if self._guard:
            self._guard.check()
        if retry:
            self.restart_worker()
        else:
            self.client.free_memory()

    def _prepared_bundle(self, bundle, checkpoint, fingerprint, checkpoint_path):
        if (checkpoint.get('schema') != 'v2-h3-checkpoint-v1'
                or checkpoint.get('fingerprint') != fingerprint
                or bundle.name != fingerprint + '.pt'
                or checkpoint_path.name != fingerprint + '.json'
                or bundle.parent.resolve() != checkpoint_path.parent.resolve()
                or bundle.is_symlink() or checkpoint_path.is_symlink()):
            raise ValueError('H3 prepared bundle/checkpoint path or fingerprint mismatch')
        if not bundle.is_file():
            if checkpoint.get('bundle_sha256'):
                raise ValueError('H3 recorded prepared bundle is missing; refusing regeneration')
            return False
        size = bundle.stat().st_size
        if size <= 0:
            raise ValueError('H3 prepared bundle is empty; refusing regeneration')
        if checkpoint.get('bundle_path') not in (None, str(bundle.resolve())):
            raise ValueError('H3 recorded bundle path mismatch')
        if checkpoint.get('bundle_size_bytes') not in (None, size):
            raise ValueError('H3 recorded bundle size mismatch')
        if not isinstance(checkpoint.get('prepare_prompt_id'), str) or not checkpoint['prepare_prompt_id'].strip():
            raise ValueError('H3 orphan bundle has no durable preparation ID')
        actual = _digest_file(bundle)
        if checkpoint.get('bundle_sha256') not in (None, actual):
            raise ValueError('H3 prepared bundle hash mismatch; refusing reuse')
        verify_prepared_bundle(bundle, fingerprint)
        if bundle.stat().st_size != size or _digest_file(bundle) != actual:
            raise ValueError('H3 prepared bundle changed during validation')
        checkpoint['bundle_sha256'] = actual
        checkpoint['bundle_size_bytes'] = size
        checkpoint['bundle_path'] = str(bundle.resolve())
        # Legacy absence of a sampling ID does not prove no submission occurred.
        if not checkpoint.get('sample_prompt_id') and 'sample_submission_state' not in checkpoint:
            checkpoint['sample_submission_state'] = 'UNKNOWN_ORPHAN'
        _atomic_json(checkpoint_path, checkpoint)
        return True
