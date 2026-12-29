"""Validated image stamps for browsing. Approvals and dispatch always read the file."""
import hashlib
import json
import os
import secrets
from collections import OrderedDict
from threading import RLock

_entries = OrderedDict()
_lock = RLock()
_LIMIT = 2048


def stamp(path):
    s = path.stat()
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _manifest(root, project_id):
    name = hashlib.sha256(project_id.encode()).hexdigest() + '.json'
    return root / 'runtime' / 'gallery-stamps' / name


class GalleryStamps:
    """One replaceable set per project. Unreadable cache is just a cold start."""
    def __init__(self, root, project_id):
        self.path = _manifest(root, project_id)
        self.used = set()
        self.saved = set()
        try:
            records = json.loads(self.path.read_bytes())
            if isinstance(records, list):
                self.saved = {key for key in records if isinstance(key, str)}
        except (ValueError, OSError, RecursionError):
            pass

    def save(self):
        if self.used == self.saved:
            return
        tmp = self.path.with_suffix('.' + secrets.token_hex(10) + '.tmp')
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tmp.open('xb') as stream:
                stream.write(json.dumps(sorted(self.used)).encode('ascii'))
            os.replace(tmp, self.path)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def verify(path, expected, strict, gallery=None):
    # The caller checks containment / links on every visit. Never serialize I/O
    # for unrelated files behind the process-wide LRU lock.
    key = (str(path), expected)
    before = stamp(path)
    token = None
    if gallery is not None and expected:
        token = hashlib.sha256(json.dumps([*key, before]).encode('ascii')).hexdigest()
    with _lock:
        old = _entries.get(key)
        if old is not None and old[0] == before:
            _entries.move_to_end(key)
            if token:
                gallery.used.add(token)
            return old[1]
    if token and token in gallery.saved:
        result = (path, expected)
    else:
        result = strict()
    if stamp(path) == before:
        if token:
            gallery.used.add(token)
        with _lock:
            _entries[key] = (before, result)
            _entries.move_to_end(key)
            while len(_entries) > _LIMIT:
                _entries.popitem(last=False)
    return result
