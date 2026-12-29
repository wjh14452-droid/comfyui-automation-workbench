from __future__ import annotations

import hashlib
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from cleanup import Cancelled, DetailInpainting, Region, SubtitleScanner, Video, check_cancel, inspect, process, scan_subtitles


@dataclass(frozen=True)
class Source:
    path: Path
    signature: tuple
    digest: str

    @staticmethod
    def signature_for(path):
        stat = path.stat()
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    @classmethod
    def read(cls, path, cancel=None):
        path = Path(path).resolve(strict=True)
        signature = cls.signature_for(path)
        digest = hashlib.sha256()
        with path.open('rb') as file:
            for chunk in iter(lambda: file.read(4*1024**2), b''):
                check_cancel(cancel)
                digest.update(chunk)
        result = cls(path, signature, digest.hexdigest())
        result.check()
        return result

    def check(self):
        if self.signature_for(self.path) != self.signature:
            raise ValueError('源视频在处理期间发生变化，请重新打开并核对字幕区间。')


@dataclass(frozen=True)
class Plan:
    method: str
    regions: tuple[Region, ...] = ()

    def validate(self, video):
        if self.method == 'hard' and self.regions:
            if video.hdr or video.rotation % 90:
                raise ValueError('HDR 或特殊旋转视频可使用仅删除字幕轨。')
            for region in self.regions:
                region.validate(video)
            return
        if self.method == 'soft' and not self.regions and video.subtitle_count:
            return
        raise ValueError('请核对要去除的画面字幕选区或独立字幕轨。')


class ReviewedPlans:
    def __init__(self, root=None):
        data = Path(os.getenv('LOCALAPPDATA') or Path.home())
        self.root = Path(root) if root is not None else data / '去字幕工具' / '已核对选区'

    def get(self, source, video):
        source.check()
        try:
            data = json.loads((self.root / (source.digest + '.json')).read_text('utf-8'))
            if (data['schema'], data['source_sha256'], data['geometry']) != (1, source.digest, self.geometry(video)):
                return None
            plan = Plan(data['method'], tuple(Region(**r) for r in data['regions']))
            plan.validate(video)
            return plan
        except (OSError, KeyError, TypeError, ValueError):
            return None

    def save(self, source, video, plan):
        plan.validate(video)
        source.check()
        self.root.mkdir(parents=True, exist_ok=True)
        record = {'schema': 1, 'source_sha256': source.digest, 'geometry': self.geometry(video),
                  'method': plan.method, 'regions': [asdict(r) for r in plan.regions]}
        with TemporaryDirectory(dir=self.root, prefix='.plan-') as temporary:
            temp = Path(temporary) / 'plan.json'
            temp.write_text(json.dumps(record, ensure_ascii=False), encoding='utf-8')
            source.check()
            os.replace(temp, self.root / (source.digest + '.json'))

    @staticmethod
    def geometry(video):
        return [video.width, video.height, video.duration, video.rotation, video.stream]


@dataclass(frozen=True)
class Prepared:
    source: Source
    video: Video
    approved: Plan | None
    candidates: tuple[Region, ...]


def prepare(path, cache, scanner, cancel, *, progress=None):
    source = Source.read(path, cancel)
    video = inspect(source.path)
    approved = cache.get(source, video)
    regions = () if approved else tuple(scan_subtitles(video, scanner=scanner, progress=progress, cancel=cancel))
    source.check()
    return Prepared(source, video, approved, regions)


def destination(folder, source, method):
    folder = Path(folder)
    suffix = '.mkv' if method == 'soft' else '.mp4'
    stem = source.stem + ('_无字幕轨' if method == 'soft' else '_画面去字幕')
    output = folder / (stem + suffix)
    number = 2
    while output.exists():
        output = folder / (f'{stem}_{number}' + suffix)
        number += 1
    return output


def run_batch(paths, folder, cache, review, progress, *, cancel=None, device='cpu', high_detail=True, reuse_detail=True,
              use_temporal=False):
    """Prepare one following clip while applying the current approved plan."""
    cancel = cancel if cancel is not None else threading.Event()
    paths = list(dict.fromkeys(Path(p).resolve() for p in paths))
    done, errors, skipped = [], [], []
    detail = None
    temporal = None
    cancelled = False

    def release_model():
        nonlocal detail, temporal
        detail = None
        temporal = None

    with SubtitleScanner() as scanner, ThreadPoolExecutor(max_workers=1, thread_name_prefix='subtitle-prepare') as preparation:
        def submit(path, index):
            return preparation.submit(prepare, path, cache, scanner, cancel,
                                      progress=lambda p, text: progress('scan', index, path.name, p, text))

        ahead = submit(paths[0], 1) if paths else None
        try:
            for i, path in enumerate(paths, 1):
                check_cancel(cancel)
                try:
                    clip = ahead.result()
                except Cancelled:
                    raise
                except Exception as exc:
                    errors.append((path.name, str(exc)))
                    clip = None
                ahead = submit(paths[i], i+1) if i < len(paths) else None
                if clip is None:
                    continue
                try:
                    plan = clip.approved
                    if plan is None:
                        plan = review(clip, i, release_model)
                        check_cancel(cancel)
                        if plan is None:
                            skipped.append(path.name)
                            continue
                        cache.save(clip.source, clip.video, plan)
                    use_detail = high_detail and not use_temporal and plan.method == 'hard'
                    if use_temporal and plan.method == 'hard' and temporal is None:
                        from temporal_sttn import start
                        temporal = start(device)
                    if use_detail and detail is None:
                        detail = DetailInpainting(device=device, reuse=reuse_detail)
                    proof = process(clip.video, destination(folder, path, plan.method), plan.regions, cancel=cancel,
                                    high_detail=use_detail, reuse_detail=reuse_detail, detail_device=device,
                                    detail_session=detail if use_detail else None, source_guard=clip.source.check,
                                    temporal_session=temporal if plan.method == 'hard' else None,
                                    progress=lambda p,t: progress('render', i, path.name, p, t))
                    done.append(proof)
                except Cancelled:
                    raise
                except Exception as exc:
                    release_model()
                    errors.append((path.name, str(exc)))
        except Cancelled:
            cancelled = True
        finally:
            release_model()
            if ahead is not None:
                cancel.set()
                ahead.cancel()
    return {'completed': done, 'errors': errors, 'skipped': skipped, 'cancelled': cancelled}
