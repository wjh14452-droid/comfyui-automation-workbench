"""Shared identities for STTN and exports. No job submission or project writes."""
import hashlib
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DEFAULT_VARIANT = 'prefer_clean'
VARIANTS = (DEFAULT_VARIANT, 'original')


def output_root():
    parent = Path(__file__).resolve().parents[1] / 'data'
    return parent / 'subtitle-exports'


def parts_sha256(files):
    # Keep the wire format of existing subtitle-batches receipts, including order.
    parts = [dict(relative_path=item['relative_path'], sha256=item['sha256']) for item in files]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def same_episode_source(job, merged, parts):
    """A saved merge and its exact ordered, hashed inputs name the same episode."""
    if job.get('source_parts'):
        return bool(parts and job.get('source_sha256') == parts)
    return bool((merged and job.get('source_sha256') == merged) or
                (parts and job.get('source_parts_sha256') == parts))


@dataclass(frozen=True)
class Source:
    path: Path
    digest: str | None
    reason: str
    job_id: str | None = None

    @property
    def label(self):
        return '去字幕' if self.reason == 'clean' else '原片'


@lru_cache(maxsize=256)
def _probe(path, size, modified_ns):
    # Old receipts do not include a byte count. Check the container once per file version.
    from .media_providers import probe_video
    return probe_video(path)


class SubtitleIndex:
    """Read the durable receipts once per export, independently of the sidecar or UI history limit."""
    def __init__(self, data, pid, variant):
        self.rows = {}
        self.requested = {}
        self.pid = pid
        self.variant = variant
        if variant == 'original':
            return
        # A batch is saved before its planner emits per-episode jobs. During that
        # window a user-requested episode must not be mistaken for an unscanned one.
        for f in (data / 'runtime' / 'subtitle-batches').glob('*.json'):
            try:
                batch=json.loads(f.read_text('utf-8'))
                if (not isinstance(batch,dict) or batch.get('pid')!=pid or batch.get('id')!=f.stem
                        or not isinstance(batch.get('episodes'),list) or batch.get('device') not in ('cpu','cuda','auto')
                        or not isinstance(batch.get('created'),(int,float))):
                    continue
                for eid in batch['episodes']:
                    if isinstance(eid,str) and self.requested.get(eid,{}).get('created',-1)<batch['created']:
                        self.requested[eid]=batch
            except (ValueError,OSError):
                continue
        for f in (data / 'runtime' / 'subtitle-jobs').glob('*.json'):
            try:
                job = json.loads(f.read_text('utf-8'))
                if (not isinstance(job, dict) or job.get('project_id') != pid or job.get('segment_id')
                        or job.get('id') != f.stem or not re.fullmatch('[a-f0-9]{32}', f.stem)
                        or not isinstance(job.get('created'), (float, int))
                        or not isinstance(job.get('episode_id'), str)):
                    continue
                self.rows.setdefault(job['episode_id'], []).append(job)
            except (OSError, ValueError):
                continue

    def _clean_copy(self, row, output):
        proof = row.get('result')
        if not isinstance(proof, dict) or not isinstance(proof.get('path'), str):
            return None
        path = Path(proof['path'])
        prefix = row['episode_id'] + '_整集_去字幕_' + row['id'][:8]
        if (not re.fullmatch(r'PRJ_[0-9a-f]{32}', self.pid) or not path.is_absolute()
                or path.parent != output_root() / self.pid
                or not re.fullmatch(re.escape(prefix) + r'(?:_恢复\d+)?\.(?:mp4|mkv)', path.name)):
            return None
        try:
            if path.resolve(strict=True) != path or not path.is_file():
                return None
            stat = path.stat()
            if not stat.st_size:
                return None
            info = _probe(path, stat.st_size, stat.st_mtime_ns)
            if (info['duration'] <= 0 or
                    any(abs(info['duration'] - float(d)) > 0.5
                        for d in (proof.get('duration'), output.get('duration')) if d)):
                return None
            if any(output.get(k) and info[k] != output[k] for k in ('width', 'height')):
                return None
            if proof.get('audio_tracks') and not any(s.get('codec_type') == 'audio' for s in info['streams']):
                return None
            return Source(path, None, 'clean', row['id'])
        except (KeyError, ValueError, OSError, TypeError, RuntimeError):
            return None

    def matching(self, eid, output, ordered_files):
        rows = self.rows.get(eid, ())
        try:
            parts = parts_sha256(ordered_files) if ordered_files else None
        except (KeyError, TypeError):
            parts = None
        # The actual exported job owns the ordered manifest. Never select a copy by EP number alone.
        matched = []
        for row in rows:
            if same_episode_source(row,output.get('sha256'),parts):
                matched.append(row)
        matched.sort(key=lambda row: row['created'], reverse=True)
        return matched

    def choose(self, eid, original, output, ordered_files):
        def fallback(why):
            return Source(original, output.get('sha256'), why)

        if self.variant == 'original':
            return fallback('original')
        if not self.rows.get(eid):
            return fallback('unscanned')
        matched = self.matching(eid,output,ordered_files)
        if not matched:
            return fallback('outdated')
        for row in matched:
            if row.get('status') == 'SUCCEEDED':
                cleaned = self._clean_copy(row, output)
                if cleaned:
                    return cleaned
        if any(row.get('status') in ('RUNNING','QUEUED') for row in matched):
            return fallback('pending')
        if matched[0].get('status')=='NO_SUBTITLES':
            return fallback('no_subtitles')
        if any(row.get('status') == 'SUCCEEDED' for row in matched):
            return fallback('unavailable')
        return fallback({'NO_SUBTITLES': 'no_subtitles', 'RUNNING': 'pending', 'QUEUED': 'pending',
                         'FAILED': 'failed'}.get(matched[0].get('status'), 'unscanned'))
