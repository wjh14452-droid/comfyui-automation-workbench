"""Process-lifetime protection for R52's independent launcher on Windows.

The web server never starts workers. This monitor can only start the local
worker for the already verified instance. The worker lock is authoritative.
"""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing

import psutil


def _value(argv, name):
    return argv[argv.index(name) + 1] if name in argv and argv[-1] != name else ''


def _read_owner(data):
    uri = (data / 'r52.sqlite3').as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute('SELECT * FROM worker_owner WHERE singleton=1').fetchone()
        return dict(row) if row else {}


def _process(pid, data, provider, app):
    if type(pid) is not int or pid <= 0:
        return None
    try:
        proc = psutil.Process(pid)
        args = proc.cmdline()
        if (_value(args, '-m') != 'backend.worker' or
                Path(_value(args, '--data-dir')).resolve() != data or
                _value(args, '--provider') != provider or
                Path(proc.cwd()).resolve() != app or '--once' in args):
            return None
        return proc
    except (psutil.Error, OSError, ValueError):
        return None


def _worker_lock_free(data):
    """Do not even start a second loader while another process owns the slot."""
    import msvcrt
    path = data / 'R52-text-worker.lock'
    try:
        with path.open('r+b') as handle:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


class WorkerWatch:
    def __init__(self, app, data, provider, current, emit):
        self.app = Path(app).resolve(strict=True)
        self.data = Path(data).resolve(strict=True)
        self.runtime = self.data / 'runtime'
        self.provider = provider
        self.current = current
        self.emit = emit
        self.child = None
        self.previous = None
        self.shutdown = None
        self.held = False
        self.expected_stop = False
        self.failures = 0
        self.next_try = 0
        self.started = 0
        self.stable_since = None
        self.last_state = None
        self.stop = threading.Event()

    def note(self, value, **details):
        key = (value, details.get('pid'))
        if key != self.last_state:
            self.emit(value, **details)
            self.last_state = key

    def maintenance(self):
        return (any((self.runtime / name).exists() for name in ('web-guard.pause','worker-guard.pause'))
                or (self.data / 'updates' / 'maintenance.json').exists() or not self.current())

    def start_worker(self):
        if self.maintenance():
            return
        import uuid
        stop_path = self.runtime / ('worker-shutdown-' + uuid.uuid4().hex + '.json')
        args = [sys.executable, '-B', '-X', 'utf8', '-X', 'faulthandler',
                '-m', 'backend.worker', '--data-dir', str(self.data), '--provider',
                self.provider, '--shutdown-file', str(stop_path), '--restore-held']
        # Never silently release a held queue if its runtime revision is absent.
        if self.held:
            uri=(self.data/'r52.sqlite3').as_uri()+'?mode=ro'
            with closing(sqlite3.connect(uri,uri=True,timeout=1)) as db:
                row=db.execute("SELECT json_extract(value,'$.worker_runtime.held_projects') FROM meta WHERE key='workbench'").fetchone()
            if not row or row[0] is None:args+=['--hold-existing']
        env = {**os.environ,'TEMP':str(self.runtime/'tmp'),'TMP':str(self.runtime/'tmp'),
               'PYTHONNOUSERSITE':'1','PYTHONUNBUFFERED':'1'}
        for k in ('PYTHONHOME','PYTHONPATH','__PYVENV_LAUNCHER__'):
            env.pop(k,None)
        with (self.runtime/'worker-recovery.out').open('ab') as log, \
                (self.runtime/'worker-recovery.err').open('ab') as err:
            self.child = subprocess.Popen(args,cwd=self.app,stdin=subprocess.DEVNULL,
                stdout=log,stderr=err,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),env=env)
        self.started = time.monotonic()
        self.shutdown = stop_path
        self.note('worker_start',pid=self.child.pid,attempt=self.failures)

    def tick(self):
        mono = time.monotonic()
        if self.maintenance():
            self.note('worker_maintenance')
            return
        owner = _read_owner(self.data)
        process = _process(owner.get('pid'), self.data, self.provider, self.app)
        if process is not None:
            if self.previous != (owner.get('owner_id'),process.pid):
                args = process.cmdline()
                stop = _value(args,'--shutdown-file')
                self.shutdown = Path(stop) if stop and Path(stop).parent == self.runtime else None
                self.held = '--hold-existing' in args
                self.previous = owner.get('owner_id'),process.pid
                self.expected_stop = False
                self.stable_since = None
            if (owner.get('lease_until') or 0) > time.time():
                if self.stable_since is None:
                    self.stable_since = mono
                if mono - self.stable_since > 90:
                    self.failures = 0
                    self.next_try = 0
                self.note('worker_online',pid=process.pid,owner=owner['owner_id'])
            else:
                self.stable_since = None
                self.note('worker_lease_expired',pid=process.pid)
            return
        self.stable_since = None
        if self.shutdown and self.shutdown.exists():
            self.expected_stop = True
        if self.expected_stop:
            self.note('worker_requested_stop')
            return
        if self.child is not None and self.child.poll() is None:
            self.note('worker_starting',pid=self.child.pid)
            return
        if (owner.get('lease_until') or 0) > time.time():
            self.note('worker_lease_pending',pid=owner.get('pid'))
            return
        if mono < self.next_try:
            return
        if not _worker_lock_free(self.data):
            self.note('worker_lock_busy')
            return
        # Includes the small window between process creation and lock acquisition.
        if any(_process(p.pid,self.data,self.provider,self.app)
               for p in psutil.process_iter(['name'])
               if (p.info.get('name') or '').lower() in ('python.exe','pythonw.exe')):
            self.note('worker_manual_start')
            return
        refreshed = _read_owner(self.data)
        if refreshed != owner or self.maintenance() or not _worker_lock_free(self.data):
            return
        self.failures += 1
        self.next_try = mono + (5 if self.failures == 1 else 15 if self.failures == 2 else 180)
        self.start_worker()

    def run(self):
        self.emit('worker_guard_armed',pid=os.getpid())
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception as error:
                self.note('worker_guard_error',error=type(error).__name__)
            self.stop.wait(3)

