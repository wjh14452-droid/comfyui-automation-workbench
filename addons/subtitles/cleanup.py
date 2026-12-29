from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import threading
from bisect import bisect_left, bisect_right
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable

import av
import cv2
import numpy as np


cv2.setNumThreads(2)
ROOT = Path(__file__).resolve().parent
ENCODE_TIME_BASE = Fraction(1, 90000)
SUFFIXES = {'.mp4', '.mov', '.mkv', '.webm', '.avi', '.m4v', '.ts'}
LAMA_FILE = ROOT / 'models' / 'inpainting_lama_2025jan.onnx'
LAMA_SHA256 = '7df918ac3921d3daf0aae1d219776cf0dc4e4935f035af81841b40adcf74fdf2'
LAMA_GPU_FILE = ROOT / 'models' / 'inpainting_lama_2025jan_gpu_fp32.onnx'
LAMA_GPU_SHA256 = 'c6fca42e5093b0e8f117d9c8114e3d5f7e1d79023a411d2ac9d75a2f161a147c'


class Cancelled(Exception):
    pass


def program(name):
    local = ROOT / 'bin' / (name + '.exe')
    if local.is_file():
        return str(local)
    shared = Path(os.getenv('R52_FFMPEG_BIN') or ROOT.parent.parent / 'bin') / (name + '.exe')
    if shared.is_file():
        return str(shared)
    located = shutil.which(name)
    if located:
        return located
    raise RuntimeError(f'缺少 {name}。请使用包含 bin 的完整独立工具文件夹。')


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def command(name, args, cancel=None):
    check_cancel(cancel)
    argv = [program(name), *map(str, args)]
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
        try:
            while True:
                check_cancel(cancel)
                try:
                    stdout, stderr = process.communicate(timeout=.20)
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            process.kill()
            process.communicate()
            raise
    if process.returncode:
        raise ValueError(f'{name} 处理失败。\n{stderr.decode("utf-8", "replace")[-1800:]}')
    return stdout


def seconds(value, default=0.0):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class Video:
    path: Path
    stream: int
    width: int
    height: int
    duration: float
    fps: Fraction
    rotation: int
    start: float
    video_start: float
    hdr: bool
    audio_count: int
    subtitle_count: int


def inspect(path):
    path = Path(path).resolve(strict=True)
    if not path.is_file():
        raise ValueError('请选择视频文件。')
    data = json.loads(command('ffprobe', ['-v', 'error', '-show_format', '-show_streams', '-of', 'json', '-i', path]))
    streams = data.get('streams', [])
    src = next((s for s in streams if s['codec_type'] == 'video' and not s.get('disposition', {}).get('attached_pic')), None)
    if not src:
        raise ValueError('所选文件没有可处理的视频画面。')
    fmt = data.get('format', {})
    fps = Fraction(src.get('avg_frame_rate') or '0') if src.get('avg_frame_rate') != '0/0' else Fraction(0)
    fps = fps if 0 < fps <= 240 else Fraction(30)
    rotation = next((round(item['rotation']) % 360 for item in src.get('side_data_list', []) if 'rotation' in item), 0)
    width, height = src['width'], src['height']
    if rotation in (90, 270):
        width, height = height, width
    duration = seconds(fmt.get('duration'), seconds(src.get('duration')))
    if duration <= 0:
        raise ValueError('无法读取视频时长，请先封装为 MP4 或 MKV。')
    start = seconds(fmt.get('start_time'))
    return Video(path, src['index'], width, height, duration, fps, rotation, start,
                 seconds(src.get('start_time'), start), src.get('color_transfer') in {'smpte2084', 'arib-std-b67'},
                 sum(s['codec_type'] == 'audio' for s in streams), sum(s['codec_type'] == 'subtitle' for s in streams))


@dataclass(frozen=True)
class Region:
    x0: float
    y0: float
    x1: float
    y1: float
    start: float
    end: float
    mode: str = 'text'
    halo: int = 5
    clean_time: float | None = None
    alternate_time: float | None = None

    def validate(self, video):
        scalars = (self.x0, self.y0, self.x1, self.y1, self.start, self.end)
        if not all(math.isfinite(x) for x in scalars):
            raise ValueError('选区和时间必须为有效数字。')
        if not (0 <= self.x0 < self.x1 <= 1 and 0 <= self.y0 < self.y1 <= 1):
            raise ValueError('选框须在画面内。')
        x0, y0, x1, y1 = self.bounds(video.width, video.height)
        if x1-x0 < 6 or y1-y0 < 6 or (x1-x0)*(y1-y0) > .40*video.width*video.height:
            raise ValueError('请把选框贴近字幕。选框尺寸须至少 6×6 像素，面积不能超过全画面的 40%。')
        if not (0 <= self.start < self.end <= video.duration + .01):
            raise ValueError('字幕起止时间超过视频范围，或开始时间未早于结束时间。')
        if self.mode not in ('text', 'region') or type(self.halo) is not int or not 0 <= self.halo <= 30:
            raise ValueError('修复模式或描边扩展值无效。')
        for ts in self.reference_times():
            if not math.isfinite(ts) or not 0 <= ts < video.duration or self.start <= ts < self.end:
                raise ValueError('干净参考帧应选在本段字幕出现时间以外。')

    def reference_times(self):
        return tuple(ts for ts in (self.clean_time, self.alternate_time) if ts is not None)

    def bounds(self, width, height):
        return (math.floor(self.x0*width), math.floor(self.y0*height),
                min(width, math.ceil(self.x1*width)), min(height, math.ceil(self.y1*height)))


def frame_image(frame, video):
    image = frame.to_ndarray(format='bgr24')
    rotations = {90: cv2.ROTATE_90_COUNTERCLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_CLOCKWISE}
    return cv2.rotate(image, rotations[video.rotation]) if video.rotation in rotations else image


def seek_frame(video, timestamp):
    with av.open(str(video.path)) as source:
        stream = source.streams[video.stream]
        target = max(video.video_start, video.start + timestamp)
        if target > video.video_start and stream.time_base:
            source.seek(int(target / stream.time_base), stream=stream, backward=True)
        previous = None
        for frame in source.decode(stream):
            if frame.time is None:
                return timestamp, frame_image(frame, video)
            if float(frame.time) > target + 1e-6:
                selected = previous if previous is not None else frame
                return max(0.0, float(selected.time) - video.start), frame_image(selected, video)
            previous = frame
        if previous is not None:
            return max(0.0, float(previous.time) - video.start), frame_image(previous, video)
    raise ValueError('该位置没有可预览的视频画面。')


def text_mask(image, halo):
    height, width = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    size = min(35, max(5, (height//3)|1))
    top_hat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size)))
    white = cv2.inRange(hsv, (0, 0, 175), (179, 108, 255)) > 0
    yellow = cv2.inRange(hsv, (14, 85, 155), (41, 255, 255)) > 0
    candidate = ((white | yellow) & (top_hat >= 27)).astype(np.uint8)
    candidate = cv2.morphologyEx(candidate, cv2.MORPH_CLOSE, np.ones((2, 2), dtype=np.uint8), anchor=(0, 0))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(candidate, connectivity=8)
    valid = np.zeros(count, dtype=np.uint8)
    for label in range(1, count):
        _, _, w, h, area = stats[label]
        if area >= max(4, height//15) and h >= max(2, height//18) and w < max(12, width*.72):
            valid[label] = 255
    mask = valid[labels]
    # A handful of isolated highlights should not trigger a repair between subtitles.
    if cv2.countNonZero(mask) < max(10, round(width*height*.002)):
        return np.zeros_like(mask)

    # White strokes can blend into light clothing. Near those strokes, pick up
    # the dark outline even when the bright-stroke mask misses a character.
    white_core = cv2.inRange(hsv, (0, 0, 180), (179, 95, 255))
    near_white = cv2.dilate(white_core, np.ones((7, 7), dtype=np.uint8)) > 0
    dark_detail = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT,
                                  cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))
    outline = (near_white & (gray < 106) & (hsv[:, :, 1] < 140) & (dark_detail >= 43)).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(outline, connectivity=8)
    valid_outline = np.zeros(count, dtype=np.uint8)
    for label in range(1, count):
        _, _, w, h, area = stats[label]
        if area >= max(6, height//13) and h >= max(3, height//16) and w < max(12, width*.65):
            valid_outline[label] = 255

    padding = halo + 1  # one pixel compensates for the even-sized closing kernel
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*padding+1, 2*padding+1))
    stroke_mask = cv2.dilate(mask, kernel)
    outline_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*halo+1, 2*halo+1))
    return cv2.bitwise_or(stroke_mask, cv2.dilate(valid_outline[labels], outline_kernel))


def matching_reference(patch, clean, mask):
    if clean is None or clean.shape != patch.shape:
        return False
    near = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17)))
    outside = (near > 0) & (mask == 0)
    if np.count_nonzero(outside) < 50:
        return False
    deviations = np.max(cv2.absdiff(patch, clean)[outside], axis=1)
    return np.median(deviations) <= 8 and np.quantile(deviations, .9) <= 25


def align_reference(patch, clean, mask, *, strict=False):
    if clean is None or clean.shape != patch.shape:
        return None
    if not strict and matching_reference(patch, clean, mask):
        return clean
    near = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17,17)))
    outside = (near > 0) & (mask == 0)
    if np.count_nonzero(outside) < 100:
        return None
    coarse = np.max(cv2.absdiff(patch, clean)[outside], axis=1)
    if np.median(coarse) > (30 if strict else 55):
        return None
    gray = cv2.inpaint(cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY), mask, 4, cv2.INPAINT_NS)
    clean_gray = cv2.cvtColor(clean, cv2.COLOR_BGR2GRAY)
    flow = cv2.calcOpticalFlowFarneback(gray, clean_gray, None, .5, 4, 25, 3, 7, 1.5, 0)
    # Flow estimated from the fill is unreliable over the characters themselves.
    # Extend surrounding motion into the text holes before sampling the clean frame.
    for axis in (0, 1):
        flow[:, :, axis] = cv2.inpaint(np.ascontiguousarray(flow[:, :, axis]), mask, 5, cv2.INPAINT_NS)
    if strict and np.quantile(np.linalg.norm(flow[mask > 0], axis=1), .9) > 14:
        return None
    yy, xx = np.mgrid[:patch.shape[0], :patch.shape[1]].astype(np.float32)
    grid_x, grid_y = xx+flow[:,:,0], yy+flow[:,:,1]
    known = (grid_x >= 1) & (grid_y >= 1) & (grid_x < patch.shape[1]-1) & (grid_y < patch.shape[0]-1)
    if np.count_nonzero(known & (mask > 0)) < .98*cv2.countNonZero(mask):
        return None
    float_image = cv2.remap(clean, grid_x, grid_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    deviations = np.max(cv2.absdiff(patch, float_image)[outside], axis=1)
    median_limit, tail_limit = (12, 32) if strict else (17, 46)
    if np.median(deviations) > median_limit or np.quantile(deviations, .9) > tail_limit:
        return None
    return float_image


class DetailInpainting:
    def __init__(self, *, reuse=False, device='cpu'):
        if device not in ('cpu', 'cuda', 'dml'):
            raise ValueError('无法识别精修设备。')
        model_path, model_hash = (LAMA_FILE, LAMA_SHA256) if device == 'cpu' else (LAMA_GPU_FILE, LAMA_GPU_SHA256)
        if not model_path.is_file():
            raise ValueError('未找到精修模型。可选择“快速修复”后继续。')
        with model_path.open('rb') as model_file:
            if hashlib.file_digest(model_file, 'sha256').hexdigest() != model_hash:
                raise ValueError('复杂背景精修模型校验失败。')
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = 3
        options.inter_op_num_threads = 1
        options.log_severity_level = 3
        providers = ['CPUExecutionProvider']
        expected_provider = providers[0]
        if device == 'cuda':
            expected_provider = 'CUDAExecutionProvider'
            if expected_provider not in ort.get_available_providers():
                raise ValueError('当前环境未安装 ONNX Runtime CUDA。')
            self.check_cuda_memory()
            cuda_directory = os.environ.get('SUBTITLE_CUDA_DLLS')
            local_config = ROOT / 'cuda_local_path.txt'
            if not cuda_directory and local_config.is_file():
                cuda_directory = local_config.read_text('utf-8-sig').strip()
            if cuda_directory:
                ort.preload_dlls(directory=cuda_directory, msvc=False)
            else:
                ort.preload_dlls()
            providers.insert(0, (expected_provider, {'device_id': 0, 'gpu_mem_limit': 4 * 1024**3,
                                                    'cudnn_conv_algo_search': 'HEURISTIC', 'use_tf32': 0}))
        elif device == 'dml':
            expected_provider = 'DmlExecutionProvider'
            if expected_provider not in ort.get_available_providers():
                raise ValueError('当前环境未安装 ONNX Runtime DirectML。')
            options.enable_mem_pattern = False
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            providers.insert(0, expected_provider)
        self.model = ort.InferenceSession(str(model_path), sess_options=options, providers=providers)
        if self.model.get_providers()[0] != expected_provider:
            raise ValueError(f'无法启用 GPU 精修后端 {expected_provider}。')
        self.reuse = reuse
        self.device = device
        self.reset_clip()

    def reset_clip(self):
        self.anchors = {}
        self.inferences = self.reused = 0
        self.scene_preview = None

    @staticmethod
    def check_cuda_memory():
        try:
            text = subprocess.check_output(
                ['nvidia-smi', '--query-gpu=memory.free', '--format=csv,noheader,nounits'],
                text=True, timeout=5, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            available = int(text.splitlines()[0].strip())
        except (OSError, subprocess.SubprocessError, IndexError, ValueError) as exc:
            raise ValueError('无法读取 NVIDIA 显存状态。请使用 CPU 版。') from exc
        if available < 6500:
            raise ValueError(f'GPU 当前仅剩 {available} MiB 显存。请等视频片段结束并释放显存，或使用 CPU 版。')

    def observe(self, image):
        if not self.reuse:
            return
        preview = cv2.resize(image[:max(1, round(.65*image.shape[0]))], (40,32), interpolation=cv2.INTER_AREA)
        if self.scene_preview is not None:
            change = cv2.absdiff(preview, self.scene_preview)
            if np.mean(change) > 19 and np.mean(np.max(change, axis=2) > 30) > .36:
                self.anchors.clear()
        self.scene_preview = preview

    def apply(self, patch, mask, region, timestamp):
        if self.reuse:
            for key, (at, *_rest) in list(self.anchors.items()):
                if timestamp-at > .23:
                    del self.anchors[key]
            anchor = self.anchors.get(region)
            if anchor is not None:
                _, previous_mask, previous_fill = anchor
                overlap = cv2.countNonZero(cv2.bitwise_and(mask, previous_mask))
                union = cv2.countNonZero(cv2.bitwise_or(mask, previous_mask))
                if overlap >= .64 * union:
                    filled = align_reference(patch, previous_fill, mask, strict=True)
                    if filled is not None:
                        self.reused += 1
                        return filled
        filled = self.infer(patch, mask)
        self.inferences += 1
        if self.reuse:
            anchor_frame = patch.copy()
            np.copyto(anchor_frame, filled, where=(mask > 0)[:, :, None])
            self.anchors[region] = (timestamp, mask.copy(), anchor_frame)
        return filled

    def infer(self, patch, mask):
        h, w = mask.shape
        side = max(h, w)
        dy, dx = (side-h)//2, (side-w)//2
        padded = cv2.copyMakeBorder(patch, dy, side-h-dy, dx, side-w-dx, cv2.BORDER_REPLICATE)
        matte = cv2.copyMakeBorder(mask, dy, side-h-dy, dx, side-w-dx, cv2.BORDER_CONSTANT)
        image_blob = cv2.dnn.blobFromImage(padded, 1/255, (512,512))
        alpha = cv2.resize(matte, (512,512), interpolation=cv2.INTER_NEAREST)[None,None]
        result = self.model.run(None, {'image': image_blob, 'mask': (alpha > 0).astype(np.float32)})[0]
        result = result[0].transpose(1,2,0).clip(0,255).astype(np.uint8)
        result = cv2.resize(result, (side,side), interpolation=cv2.INTER_LINEAR)
        return result[dy:dy+h, dx:dx+w]


def repair(image, regions, timestamp, references=None, *, mask_preview=False, detail=None):
    references = references or {}
    get_reference = references if callable(references) else references.get
    out = image.copy()
    height, width = image.shape[:2]
    combined = np.zeros((height, width), dtype=np.uint8) if mask_preview else None
    changed = reference_changes = 0
    for region in regions:
        if not region.start <= timestamp + 1e-7 < region.end:
            continue
        x0, y0, x1, y1 = region.bounds(width, height)
        area = image[y0:y1, x0:x1]
        mask = text_mask(area, region.halo) if region.mode == 'text' else np.full(area.shape[:2], 255, np.uint8)
        if not np.any(mask):
            continue
        context = max(56 if detail else 28, region.halo * 3)
        px0, py0 = max(0, x0-context), max(0, y0-context)
        px1, py1 = min(width, x1+context), min(height, y1+context)
        patch = image[py0:py1, px0:px1]
        inner = (slice(y0-py0, y1-py0), slice(x0-px0, x1-px0))
        padded = np.zeros(patch.shape[:2], dtype=np.uint8)
        padded[inner] = mask
        aligned = None
        for ts in sorted(region.reference_times(), key=lambda t: abs(t-timestamp)):
            clean = get_reference(ts)
            if clean is not None and clean.shape == image.shape:
                aligned = align_reference(patch, clean[py0:py1, px0:px1], padded)
                if aligned is not None:
                    break
        if aligned is not None:
            filled = aligned
            reference_changes += 1
        else:
            filled = detail.apply(patch, padded, region, timestamp) if detail is not None else cv2.inpaint(patch, padded, 4, cv2.INPAINT_NS)
        np.copyto(out[y0:y1, x0:x1], filled[inner], where=(mask > 0)[:, :, None])
        if combined is not None:
            combined[y0:y1, x0:x1] |= mask
        changed += cv2.countNonZero(mask)
    return out, combined, changed, reference_changes


def suggest_regions(image, engine, scope=None, *, proxy_width=None):
    height, width = image.shape[:2]
    left0, top, right0, bottom = (0, int(height * .57), width, height) if scope is None else (
        max(0, math.floor(scope[0]*width)), max(0, math.floor(scope[1]*height)),
        min(width, math.ceil(scope[2]*width)), min(height, math.ceil(scope[3]*height)))
    if right0-left0 < 20 or bottom-top < 14:
        return []
    crop = image[top:bottom, left0:right0]
    scale_x = scale_y = 1
    if proxy_width and crop.shape[1] > proxy_width:
        proxy_height = max(14, round(crop.shape[0]*proxy_width/crop.shape[1]))
        scale_x, scale_y = crop.shape[1]/proxy_width, crop.shape[0]/proxy_height
        crop = cv2.resize(crop, (proxy_width, proxy_height), interpolation=cv2.INTER_AREA)
    boxes, _ = engine(crop, use_det=True, use_cls=False, use_rec=True)
    suggestions = []
    for points, content, confidence in boxes or []:
        # Low confidence OCR commonly turns patterned fabrics into detections.
        if float(confidence) < .82 or sum(c.isalpha() or c.isdigit() for c in content) < 2:
            continue
        polygon = np.asarray(points) * (scale_x, scale_y)
        left, upper = np.floor(polygon.min(axis=0)).astype(int)
        right, lower = np.ceil(polygon.max(axis=0)).astype(int)
        if right-left < 18 or lower-upper < 7 or lower-upper > .18*height:
            continue
        pad = max(5, min(13, (lower-upper)//6))
        suggestions.append((max(0, left0+left-pad)/width, max(0, top+upper-pad)/height,
                            min(width, left0+right+pad)/width, min(height, top+lower+pad)/height))
    return sorted(suggestions, key=lambda b: (b[1], b[0]))


def sampled_frames(video, spacing, cancel, selected=None):
    cursor = 0.0
    last = None
    pending = set(selected) if selected is not None else None
    with av.open(str(video.path)) as source:
        stream = source.streams[video.stream]
        stream.thread_type = 'SLICE'
        stream.codec_context.thread_count = 2
        for i, frame in enumerate(source.decode(stream)):
            check_cancel(cancel)
            stamp = float(frame.time)-video.start if frame.time is not None else i/float(video.fps)
            stamp = max(0, stamp)
            if pending is not None:
                if stamp in pending:
                    pending.remove(stamp)
                    yield stamp, frame_image(frame, video)
                    if not pending:
                        break
                continue
            if stamp + 1e-6 < cursor:
                last = (stamp, frame)
                continue
            last = None
            cursor = stamp+spacing
            yield stamp, frame_image(frame, video)
        if last is not None:
            yield last[0], frame_image(last[1], video)


class SubtitleScanner:
    def __init__(self):
        self.local = threading.local()
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='subtitle-ocr')

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.pool.shutdown(wait=True, cancel_futures=True)

    def detect(self, image, scope, cancel, proxy_width):
        check_cancel(cancel)
        if not hasattr(self.local, 'engine'):
            from rapidocr_onnxruntime import RapidOCR
            self.local.engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
        return suggest_regions(image, self.local.engine, scope, proxy_width=proxy_width)

    def results(self, video, spacing, scope, cancel, *, retry=None):
        pending = deque()
        proxy_width = 512 if retry is None else None
        try:
            for stamp, image in sampled_frames(video, spacing, cancel, selected=retry):
                band = scope if retry is None else retry[stamp]
                pending.append((stamp, self.pool.submit(self.detect, image, band, cancel, proxy_width)))
                if len(pending) >= 4:
                    time, result = pending.popleft()
                    yield time, result.result()
            while pending:
                check_cancel(cancel)
                time, result = pending.popleft()
                yield time, result.result()
        finally:
            for _, result in pending:
                result.cancel()


def retry_scopes(samples, scope, spacing):
    # A low-resolution OCR miss can split a caption and turn a frame with
    # text into a repair reference. Check adjacent misses and the clip tail.
    left, top, right, bottom = scope or (0, .57, 1, 1)
    retry = {}
    final_stamp = samples[-1][0] if samples else 0
    for index, (stamp, boxes) in enumerate(samples):
        if boxes:
            continue
        adjacent = [box for at, nearby in samples[max(0, index-2):index+3]
                    if abs(at-stamp) <= 2*spacing+1e-6 for box in nearby]
        if adjacent:
            retry[stamp] = (left, max(top, min(b[1] for b in adjacent)-.07),
                            right, min(bottom, max(b[3] for b in adjacent)+.07))
        elif final_stamp-stamp <= max(.4, 2*spacing):
            retry[stamp] = (left, top, right, bottom)
    return retry


def scan_subtitles(video, engine=None, *, scope=None, spacing=None, progress=None, cancel=None, scanner=None):
    """Return OCR candidates in source frame order."""
    if engine is None and scanner is None:
        with SubtitleScanner() as parallel:
            return scan_subtitles(video, scope=scope, spacing=spacing, progress=progress, cancel=cancel, scanner=parallel)
    spacing = spacing if spacing is not None else (.125 if video.duration <= 20 else .25)
    callback = progress or (lambda *_: None)
    if scanner:
        results = scanner.results(video, spacing, scope, cancel)
    else:
        results = ((t, suggest_regions(image, engine, scope, proxy_width=512))
                   for t, image in sampled_frames(video, spacing, cancel))
    samples = []
    for stamp, boxes in results:
        samples.append((stamp, boxes))
        callback(min(.80, .80*stamp/video.duration), f'正在扫描 {stamp:.1f} / {video.duration:.1f} 秒')
    retry = retry_scopes(samples, scope, spacing)
    rescanned = {}
    if retry:
        if scanner:
            results = scanner.results(video, spacing, scope, cancel, retry=retry)
        else:
            results = ((t, suggest_regions(image, engine, retry[t]))
                       for t, image in sampled_frames(video, spacing, cancel, selected=retry))
        for stamp, boxes in results:
            rescanned[stamp] = boxes
            callback(.80+.19*len(rescanned)/len(retry), '正在按原尺寸复扫换句和片尾')

    hits, suggestions, clear = [], [], []
    for stamp, boxes in samples:
        check_cancel(cancel)
        boxes = rescanned.get(stamp, boxes)
        if boxes:
            winner = max(boxes, key=lambda r: (r[2]-r[0])*(r[3]-r[1]))
            group = [r for r in boxes if r[1] < winner[3] + .03 and r[3] > winner[1] - .03]
            hits.append((stamp, group))
        else:
            clear.append(stamp)
            if hits:
                suggestions.append(hits)
                hits = []
    if hits:
        suggestions.append(hits)
    regions = []
    for group in suggestions:
        boxes = [r for _, batch in group for r in batch]
        first, last = group[0][0], group[-1][0]
        before, after = bisect_left(clear, first)-1, bisect_right(clear, last)
        previous = clear[before] if before >= 0 and first-clear[before] <= .55 else None
        following = clear[after] if after < len(clear) and clear[after]-last <= .55 else None
        # Between the last OCR hit and the first clear sample, an untested frame
        # can still show a full subtitle. Keep the candidate through that interval.
        start = max(0, first-spacing+1e-5)
        if previous is not None:
            start = max(start, previous + 1e-5)
        end = following if following is not None else min(video.duration, last+spacing)
        if after == len(clear) and video.duration-last <= 2*spacing:
            end = video.duration
        region = Region(min(r[0] for r in boxes), min(r[1] for r in boxes),
                        max(r[2] for r in boxes), max(r[3] for r in boxes),
                        start, end, 'text', 11, previous, following)
        try:
            region.validate(video)
        except ValueError:
            continue
        regions.append(region)
    return regions


def encode(video, output, regions, callback, cancel, detail, temporal=None):
    @lru_cache(maxsize=6)
    def references(ts):
        return seek_frame(video, ts)[1]

    if detail is not None:
        detail.reset_clip()
    changed_frames = reference_hits = frame_count = 0
    first = None
    last_pts = -1
    with av.open(str(video.path)) as source, av.open(str(output), 'w') as target:
        input_stream = source.streams[video.stream]
        input_stream.thread_type = 'SLICE'
        input_stream.codec_context.thread_count = 2
        stream = target.add_stream('libx264', rate=video.fps, options={'crf': '16', 'preset': 'veryfast', 'bf': '0'})
        stream.width, stream.height = video.width, video.height
        stream.pix_fmt = 'yuv420p' if not (video.width % 2 or video.height % 2) else 'yuv444p'
        stream.time_base = ENCODE_TIME_BASE
        stream.codec_context.time_base = ENCODE_TIME_BASE
        stream.codec_context.thread_count = 2
        def decoded():
            for index, frame in enumerate(source.decode(input_stream)):
                check_cancel(cancel)
                t = float(frame.time) if frame.time is not None else video.video_start + index / float(video.fps)
                frame_time = frame.duration*frame.time_base if frame.duration and frame.time_base else 1/video.fps
                yield (t, frame_time), max(0.0, t-video.start), frame_image(frame, video)

        def single_frames(frames):
            for timing, timestamp, image in frames:
                if detail is not None:
                    detail.observe(image)
                filled, _, pixels, clean = repair(image, regions, timestamp, references, detail=detail)
                yield timing, timestamp, filled, bool(pixels), clean

        frames = (temporal.render(decoded(), video, regions, lambda: check_cancel(cancel))
                  if temporal is not None else single_frames(decoded()))
        for (t, frame_time), timestamp, filled, changed, clean in frames:
            check_cancel(cancel)
            if first is None:
                first = t
            pts = round((t-first)/ENCODE_TIME_BASE)
            if pts <= last_pts:
                pts = last_pts + max(1, round(1/(video.fps*ENCODE_TIME_BASE)))
            changed_frames += changed
            reference_hits += clean
            dst = av.VideoFrame.from_ndarray(filled, format='bgr24')
            dst.pts, dst.time_base = pts, ENCODE_TIME_BASE
            dst.duration = max(1, round(frame_time/ENCODE_TIME_BASE))
            for packet in stream.encode(dst):
                target.mux(packet)
            frame_count += 1
            last_pts = pts
            if frame_count % 6 == 1:
                callback(min(.95, .95*timestamp/video.duration), f'已处理 {timestamp:.1f} / {video.duration:.1f} 秒')
        if not frame_count:
            raise ValueError('没有解码到视频画面。')
        if not changed_frames:
            raise ValueError('选区内没有检出字幕像素。请检查时间和位置，或使用“整框修复”。')
        for packet in stream.encode():
            target.mux(packet)
    return first, frame_count, changed_frames, reference_hits, detail.inferences if detail else 0, detail.reused if detail else 0


def process(video: Video, destination, regions=(), *, progress: Callable | None = None,
            cancel: threading.Event | None = None, high_detail: bool = False, reuse_detail: bool = True,
            detail_device: str = 'cpu', detail_session=None, temporal_session=None, source_guard: Callable | None = None):
    callback = progress or (lambda *_: None)
    dest = Path(destination).resolve()
    if video.path == dest or dest.exists():
        raise FileExistsError('输出文件已存在。请换个名称，避免覆盖原片或已有成片。')
    if dest.suffix.lower() not in SUFFIXES:
        raise ValueError('请选择支持的媒体文件扩展名。')
    hard = bool(regions)
    if hard and dest.suffix.lower() not in ('.mp4', '.mkv', '.mov'):
        raise ValueError('画面修复支持导出 MP4、MKV 或 MOV。')
    if hard and (video.hdr or video.rotation % 90):
        raise ValueError('此版本的画面修复支持 SDR 和常规 90 度旋转。HDR 或特殊旋转可使用仅删除字幕轨。')
    if not hard and not video.subtitle_count:
        raise ValueError('没有独立字幕轨。如果能看到字幕，请使用“修复画面字幕”。')
    for r in regions:
        r.validate(video)
    if source_guard:
        source_guard()
    callback(0.0, '正在读取视频')
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.subtitle-', dir=dest.parent) as scratch:
        tmp = Path(scratch)
        final = tmp / ('ready' + dest.suffix)
        common = ['-v', 'error', '-nostdin', '-n']
        if hard:
            intermediate = tmp / 'video.mp4'
            detail = None
            if high_detail and temporal_session is None:
                detail = detail_session if detail_session is not None else DetailInpainting(reuse=reuse_detail, device=detail_device)
                if (detail.device, detail.reuse) != (detail_device, reuse_detail):
                    raise ValueError('精修模型设置与当前任务不一致。')
            first, frames, changed, copied, inferred, reused = encode(video, intermediate, regions, callback, cancel,
                                                                      detail, temporal_session)
            callback(.96, '正在复制原音轨')
            offset = first - video.start
            command('ffmpeg', [*common, '-copyts', '-start_at_zero', '-i', video.path,
                               '-itsoffset', f'{offset:.9f}', '-i', intermediate,
                               '-map', '1:v:0', '-map', '0:a?', '-map_metadata', '0', '-metadata:s:v:0', 'rotate=0',
                               '-c', 'copy', final], cancel)
        else:
            command('ffmpeg', [*common, '-i', video.path, '-map', '0', '-map', '-0:s', '-c', 'copy', final], cancel)
            frames = changed = copied = inferred = reused = 0
        check_cancel(cancel)
        output = inspect(final)
        if output.subtitle_count or output.audio_count != video.audio_count or abs(output.duration-video.duration) > max(.15, 2/float(video.fps)):
            raise ValueError('输出验收未通过：时长、音轨数量或字幕轨状态与预期不一致。')
        if hard and (output.width, output.height) != (video.width, video.height):
            raise ValueError('输出画面尺寸与源视频不一致。')
        if source_guard:
            source_guard()
        # On Windows rename does not replace an existing file. Other platforms
        # use a hard link so even a racing writer cannot be overwritten.
        if os.name == 'nt':
            final.rename(dest)
        else:
            os.link(final, dest)
    callback(1.0, '导出完成')
    return {'path': str(dest), 'frames': frames, 'changed_frames': changed,
            'reference_fills': copied, 'detail_inferences': inferred, 'detail_reuses': reused,
            'audio_tracks': output.audio_count, 'duration': output.duration}
