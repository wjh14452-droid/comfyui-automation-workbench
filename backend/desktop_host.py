"""R52 process lifecycle coordination. Package replacement belongs to Velopack.

The mailbox is application coordination, not an update/install engine. Only
Popen objects created by this supervisor may be stopped. No PID from a stored
record is ever used as authority to terminate a process.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.parse
import uuid

from .build_info import BUILD_ID

IDENTIFIER = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$')
FINAL = {'NO_UPDATE', 'UPDATE_AVAILABLE', 'INSTALLED', 'ROLLED_BACK', 'FAILED', 'STOPPED'}


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the temp leaf short independently of a long receipt filename.
    temporary = path.with_name('.t-' + uuid.uuid4().hex[:12] + '.tmp')
    with temporary.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text('utf-8'))
    except FileNotFoundError:
        return default


class HostLock:
    def __init__(self, path):
        self.path = Path(path)
        self.stream = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = self.path.open('a+b')
        self.stream.seek(0)
        self.stream.write(b'0')
        self.stream.flush()
        self.stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.stream.close()
            self.stream = None
            raise RuntimeError('此专属数据目录已有桌面主机；未停止其他进程。') from None
        return self

    def __exit__(self, *_args):
        if self.stream:
            self.stream.close()
            self.stream = None


class WindowsChildJob:
    """OS-owned lifetime for this host's Popen children, never persisted PIDs."""
    def __init__(self):
        import ctypes
        from ctypes import wintypes
        if os.name!='nt':raise RuntimeError('桌面宿主需要Windows Job Object。')
        class Basic(ctypes.Structure):
            _fields_=[('PerProcessUserTimeLimit',ctypes.c_longlong),('PerJobUserTimeLimit',ctypes.c_longlong),
                      ('LimitFlags',wintypes.DWORD),('MinimumWorkingSetSize',ctypes.c_size_t),('MaximumWorkingSetSize',ctypes.c_size_t),
                      ('ActiveProcessLimit',wintypes.DWORD),('Affinity',ctypes.c_size_t),('PriorityClass',wintypes.DWORD),('SchedulingClass',wintypes.DWORD)]
        class Counters(ctypes.Structure):
            _fields_=[(field,ctypes.c_ulonglong) for field in ('ReadOperationCount','WriteOperationCount','OtherOperationCount','ReadTransferCount','WriteTransferCount','OtherTransferCount')]
        class Extended(ctypes.Structure):
            _fields_=[('BasicLimitInformation',Basic),('IoInfo',Counters),('ProcessMemoryLimit',ctypes.c_size_t),('JobMemoryLimit',ctypes.c_size_t),
                      ('PeakProcessMemoryUsed',ctypes.c_size_t),('PeakJobMemoryUsed',ctypes.c_size_t)]
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.CreateJobObjectW.argtypes=[wintypes.LPVOID,wintypes.LPCWSTR];kernel.CreateJobObjectW.restype=wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes=[wintypes.HANDLE,ctypes.c_int,wintypes.LPVOID,wintypes.DWORD];kernel.SetInformationJobObject.restype=wintypes.BOOL
        kernel.AssignProcessToJobObject.argtypes=[wintypes.HANDLE,wintypes.HANDLE];kernel.AssignProcessToJobObject.restype=wintypes.BOOL
        kernel.CloseHandle.argtypes=[wintypes.HANDLE];kernel.CloseHandle.restype=wintypes.BOOL
        self.kernel,self.handle=kernel,kernel.CreateJobObjectW(None,None)
        if not self.handle:raise ctypes.WinError(ctypes.get_last_error())
        limits=Extended();limits.BasicLimitInformation.LimitFlags=0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(self.handle,9,ctypes.byref(limits),ctypes.sizeof(limits)):
            error=ctypes.get_last_error();self.close();raise ctypes.WinError(error)
    def assign(self,child):
        import ctypes
        # Popen's real process handle is the capability. A stored PID is never used.
        if not self.kernel.AssignProcessToJobObject(self.handle,int(child._handle)):
            raise ctypes.WinError(ctypes.get_last_error())
    def close(self):
        if self.handle:self.kernel.CloseHandle(self.handle);self.handle=None
    def __enter__(self):return self
    def __exit__(self,*_):self.close()


class DesktopHost:
    def __init__(self, args, *, sdk=None, process_factory=None, data_api=None, verifier=None):
        if sdk is None:
            import velopack as sdk
        if data_api is None:
            from . import data_home as data_api
        if verifier is None:
            from .publisher_trust import verify_feed as verifier
        self.args, self.sdk, self.data_api = args, sdk, data_api
        self.process_factory, self.verifier = process_factory or subprocess.Popen, verifier
        candidate = Path(args.data_dir).expanduser().absolute()
        if not (candidate / '.r52-data-home.json').is_file():
            data_api.initialize_home(candidate)
        self.home = data_api.validate_home(candidate)
        self.updates, self.runtime = self.home / 'updates', self.home / 'runtime'
        self.updates.mkdir(exist_ok=True)
        self.runtime.mkdir(exist_ok=True)
        self.host_id = uuid.uuid4().hex
        self.command_hashes = {}
        self.children, self.streams = {}, {}
        self.child_job = None
        self.port, self.should_exit = args.port, False
        self.manager = sdk.UpdateManager(str(self.updates))
        self.current_version = str(self.manager.get_current_version())
        self.app_id = str(self.manager.get_app_id())
        if args.app_id and args.app_id != self.app_id:
            raise RuntimeError('当前安装AppId与启动配置不一致。')
        if args.allow_unsigned_test and (args.provider != 'fixture' or 'Isolation' not in self.app_id):
            raise RuntimeError('未签名测试仅限fixture且实际AppId含Isolation的隔离安装。')
        self.worker_shutdown = self.runtime / ('worker-shutdown-' + self.host_id + '.json')

    def operation(self, operation_id, status, phase, **fields):
        old=read_json(self.updates / 'operations' / (operation_id + '.json'), {})
        value = {'operation_id': operation_id, 'status': status, 'phase': phase,
                 'current_version': self.current_version, 'app_id': self.app_id,
                 'build_id': BUILD_ID, 'api_calls': 0, 'command_sha256':self.command_hashes.get(operation_id,old.get('command_sha256')), 'updated_at': time.time(), **fields}
        atomic_json(self.updates / 'operations' / (operation_id + '.json'), value)
        atomic_json(self.updates / 'operation.json', value)
        return value

    def maintenance(self, operation_id, state):
        atomic_json(self.updates / 'maintenance.json', {'operation_id': operation_id, 'state': state,
                                                       'host_id': self.host_id, 'updated_at': time.time()})

    def clear_maintenance(self):
        path = self.updates / 'maintenance.json'
        record = read_json(path, {})
        if record.get('host_id') in (None, self.host_id):
            with contextlib.suppress(FileNotFoundError):
                path.unlink()

    def queue_snapshot(self, barrier=False):
        db = self.home / 'r52.sqlite3'
        if not db.exists():
            return {'running': 0,'jobs_running':0,'interface_running':0, 'queued': 0, 'controls': {}}
        with contextlib.closing(sqlite3.connect(db.as_uri() + ('?mode=rw' if barrier else '?mode=ro'), uri=True, timeout=3)) as connection:
            # The write reservation waits for any pre-fence claiming transaction
            # to commit. No rows are changed. New claims must check the fence
            # under their own BEGIN IMMEDIATE transaction before sending.
            if barrier:connection.execute('BEGIN IMMEDIATE')
            counts = dict(connection.execute('SELECT status,COUNT(*) FROM jobs GROUP BY status'))
            row = connection.execute("SELECT value FROM meta WHERE key='controls'").fetchone()
            has_requests=connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='text_interface_requests'").fetchone()
            interface_running=connection.execute("SELECT COUNT(*) FROM text_interface_requests WHERE json_extract(document,'$.status')='RUNNING'").fetchone()[0] if has_requests else 0
            if barrier:connection.rollback()
        return {'running': counts.get('RUNNING', 0)+interface_running,'jobs_running':counts.get('RUNNING',0),'interface_running':interface_running,'queued': counts.get('QUEUED', 0),
                'controls': json.loads(row[0]) if row else {}}

    def drain(self, operation_id, timeout):
        self.maintenance(operation_id, 'DRAINING')
        snapshot = self.queue_snapshot(barrier=True)
        deadline = time.monotonic() + max(0, min(float(timeout), 600))
        while snapshot['running']:
            if time.monotonic() >= deadline:
                self.clear_maintenance()
                raise RuntimeError('仍有运行中的任务，未停止任何服务；请等待后再更新。')
            time.sleep(.2)
            snapshot = self.queue_snapshot()
        return snapshot

    def child_command(self, role):
        cmd = [sys.executable]
        if not getattr(sys, 'frozen', False):
            cmd.append(str(Path(__file__).resolve().parents[1] / 'r52_desktop.py'))
        cmd += ['--role', role, '--data-dir', str(self.home), '--provider', self.args.provider]
        if role == 'web':
            cmd += ['--port', str(self.port)]
        else:
            cmd += ['--shutdown-file', str(self.worker_shutdown)]
        return cmd

    def spawn(self, role):
        if self.child_job is None or not (self.updates/'maintenance.json').is_file():
            raise RuntimeError('启动子进程前必须建立Windows生命周期Job和维护保护。')
        if role in self.children and self.children[role].poll() is None:
            raise RuntimeError('本主机已拥有该角色进程。')
        stdout = (self.runtime / (role + '-' + self.host_id + '.out')).open('wb')
        stderr = (self.runtime / (role + '-' + self.host_id + '.err')).open('wb')
        self.streams[role] = (stdout, stderr)
        self.children[role] = self.process_factory(self.child_command(role), cwd=str(Path(sys.executable).parent),
             stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
             close_fds=True,creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            self.child_job.assign(self.children[role])
        except Exception:
            child=self.children.pop(role)
            if child.poll() is None:child.terminate();child.wait(timeout=10)
            for stream in self.streams.pop(role,()):stream.close()
            raise
        return self.children[role]

    def web_record(self):
        path = self.runtime / ('web-' + self.host_id + '.out')
        if path.exists():
            for line in path.read_text('utf-8', errors='replace').splitlines():
                try:
                    record = json.loads(line)
                    if record.get('role') == 'R52-web':
                        return record
                except (ValueError, AttributeError):
                    pass
        return None

    def health(self, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            child = self.children.get('web')
            if child is None or child.poll() is not None:
                raise RuntimeError('本主机启动的网页进程已退出，请查看专属runtime日志。')
            record = self.web_record()
            if record:
                if record.get('pid') != child.pid:
                    raise RuntimeError('网页启动握手PID不属于本主机Popen子进程。')
                if Path(record['data_dir']).resolve() != self.home.resolve():
                    raise RuntimeError('网页数据目录握手不一致。')
                self.port = int(record['port'])
                try:
                    with urllib.request.urlopen('http://127.0.0.1:' + str(self.port) + '/api/health', timeout=2) as response:
                        result = json.load(response)
                    if result.get('build_id') == BUILD_ID and result.get('status') == 'ok':
                        result['frontend'] = self.frontend_health()
                        return result
                except (OSError, ValueError):
                    pass
            time.sleep(.1)
        raise RuntimeError('网页健康检查超时。')

    def frontend_health(self):
        class Assets(HTMLParser):
            def __init__(self):super().__init__();self.scripts=[];self.styles=[]
            def handle_starttag(self,tag,attributes):
                values=dict(attributes)
                if tag=='script' and values.get('src'):self.scripts.append(values['src'])
                if tag=='link' and 'stylesheet' in values.get('rel','').split() and values.get('href'):self.styles.append(values['href'])
        origin='http://127.0.0.1:'+str(self.port)
        with urllib.request.urlopen(origin+'/',timeout=3) as response:
            if response.status!=200:raise RuntimeError('前端入口未成功返回。')
            page=response.read().decode('utf-8')
        assets=Assets();assets.feed(page)
        if not assets.scripts or not assets.styles:
            raise RuntimeError('前端入口缺少JavaScript或CSS资源引用。')
        build_match=False
        for kind,paths in [('js',assets.scripts),('css',assets.styles)]:
            for path in paths:
                url=urllib.parse.urljoin(origin+'/',path)
                if urllib.parse.urlsplit(url).netloc!=urllib.parse.urlsplit(origin).netloc:
                    raise RuntimeError('工作台静态资源必须由此隔离网页服务提供。')
                with urllib.request.urlopen(url,timeout=3) as response:
                    content=response.read()
                    mime=response.headers.get('Content-Type','').split(';')[0].strip()
                    if response.status!=200 or not content or mime=='text/html':
                        raise RuntimeError('前端静态资源缺失或返回了HTML替代页：'+path)
                    if kind=='js' and BUILD_ID.encode('utf-8') in content:build_match=True
        if not build_match:
            raise RuntimeError('前端JavaScript构建标识与此后端不一致。')
        return {'entry':'ok','scripts':len(assets.scripts),'styles':len(assets.styles),'build_id':BUILD_ID}

    def start_services(self):
        self.worker_shutdown = self.runtime / ('worker-shutdown-' + uuid.uuid4().hex + '.json')
        self.spawn('web')
        self.health()
        # An empty home receives its business DB from web startup. Record the
        # deployment schema in that new DB before the independent worker starts.
        from . import build_info
        self.data_api.migrate_schema(self.home,target=getattr(build_info,'DEPLOYMENT_SCHEMA',1))
        self.spawn('worker')
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.children['worker'].poll() is not None:
                raise RuntimeError('本主机启动的worker已退出。')
            try:
                with urllib.request.urlopen('http://127.0.0.1:' + str(self.port) + '/api/workbench/bootstrap', timeout=2) as response:
                    value = json.load(response)
                if value['worker']['available'] and value['worker'].get('pid') == self.children['worker'].pid:
                    self.publish_owner()
                    return
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(.1)
        raise RuntimeError('独立worker启动握手超时。')

    def publish_owner(self):
        children={role:p.pid for role,p in list(self.children.items()) if p.poll() is None}
        atomic_json(self.updates / 'host.json', {'host_id': self.host_id, 'instance_id':self.host_id,'pid': os.getpid(),
                    'heartbeat':time.time(),'children':children,
                    'web_pid':children.get('web'), 'worker_pid':children.get('worker'),
                    'port': self.port, 'data_dir': str(self.home), 'provider': self.args.provider,
                    'version': self.current_version,'current_version':self.current_version,'entry_mode':'VELOPACK' if getattr(sys,'frozen',False) else 'SOURCE_LAUNCHER', 'app_id': self.app_id, 'build_id': BUILD_ID,
                    'trust_configured':bool(self.args.trusted_publisher_thumbprint),'trusted_publisher_thumbprint':self.args.trusted_publisher_thumbprint,
                    'allow_unsigned_test': self.args.allow_unsigned_test, 'updated_at': time.time()})

    def stop_services(self):
        # The maintenance fence and zero RUNNING barrier must precede this call.
        if self.queue_snapshot(barrier=True)['running']:
            raise RuntimeError('存在运行任务；拒绝停止执行进程。')
        atomic_json(self.worker_shutdown, {'host_id': self.host_id, 'requested_at': time.time()})
        for role in ('worker', 'web'):
            child = self.children.get(role)
            if child is None:
                continue
            if child.poll() is None:
                if role == 'worker':
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        if self.queue_snapshot()['running']:
                            raise RuntimeError('worker仍在运行任务，未终止。')
                        child.terminate()
                        child.wait(timeout=10)
                else:
                    child.terminate()
                    child.wait(timeout=10)
            for stream in self.streams.pop(role, ()):
                stream.close()
            self.children.pop(role, None)

    def restart_args(self):
        args = ['--role', 'host', '--data-dir', str(self.home), '--port', str(self.port),
                '--provider', self.args.provider, '--app-id', self.app_id]
        if self.args.allow_unsigned_test:
            args.append('--allow-unsigned-test')
        if self.args.trusted_publisher_thumbprint:
            args += ['--trusted-publisher-thumbprint', self.args.trusted_publisher_thumbprint]
        if self.args.test_feed_root:
            args += ['--test-feed-root',self.args.test_feed_root]
        if self.args.no_browser:
            args.append('--no-browser')
        return args

    def update_manager(self, feed, downgrade=False):
        path = Path(feed).expanduser().resolve()
        if not path.is_dir():
            raise RuntimeError('更新源必须是已导入的本地发行目录。')
        approved=(self.updates/'feeds').resolve()
        if not path.is_relative_to(approved):
            test_root=Path(self.args.test_feed_root).resolve() if self.args.test_feed_root else None
            if not (self.args.allow_unsigned_test and test_root and path.is_relative_to(test_root)):
                raise RuntimeError('更新源必须位于此专属数据目录的updates/feeds中。')
        self.verifier(path, trusted_thumbprint=self.args.trusted_publisher_thumbprint,
                      allow_unsigned_test=self.args.allow_unsigned_test)
        options = self.sdk.UpdateOptions(AllowVersionDowngrade=bool(downgrade),
                                        MaximumDeltasBeforeFallback=-1 if downgrade else 10)
        return self.sdk.UpdateManager(str(path), options=options)

    def handle(self, command):
        operation_id = command.get('id')
        if not isinstance(operation_id, str) or not IDENTIFIER.fullmatch(operation_id):
            raise ValueError('命令需要安全且唯一的id。')
        command_hash=hashlib.sha256(json.dumps(command,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()
        previous = read_json(self.updates / 'operations' / (operation_id + '.json'))
        if previous:
            if previous.get('command_sha256')!=command_hash:
                value={'operation_id':operation_id,'status':'FAILED','phase':'validation','error':'REQUEST_ID_CONFLICT：该命令编号已用于另一计划。','api_calls':0,'updated_at':time.time()}
                atomic_json(self.updates/'operation.json',value)
                return value
            atomic_json(self.updates / 'operation.json', previous)
            return previous
        self.command_hashes[operation_id]=command_hash
        action = command.get('action')
        if action not in ('check', 'apply', 'rollback', 'shutdown'):
            return self.operation(operation_id, 'FAILED', 'validation', error='不支持的桌面命令。')
        if action != 'check' and command.get('expected_version') != self.current_version:
            return self.operation(operation_id, 'FAILED', 'validation', error='当前安装版本已变化，请刷新后重试。')
        if command.get('app_id',self.app_id)!=self.app_id:
            return self.operation(operation_id,'FAILED','validation',error='当前安装AppId与命令不一致。')
        stopped = False
        try:
            if action == 'shutdown':
                self.drain(operation_id, command.get('drain_timeout', 30))
                self.stop_services()
                self.clear_maintenance()
                self.should_exit = True
                return self.operation(operation_id, 'STOPPED', 'completed')
            self.operation(operation_id, 'CHECKING', 'verify_source')
            manager = self.update_manager(command.get('feed', ''), action == 'rollback')
            update = manager.check_for_updates()
            if not update:
                return self.operation(operation_id, 'NO_UPDATE', 'completed')
            target = update.TargetFullRelease
            target_version = str(target.Version)
            if target.PackageId != self.app_id or (command.get('target_version') and command['target_version'] != target_version):
                raise RuntimeError('更新目标的AppId或版本与已确认计划不一致。')
            if action == 'apply' and update.IsDowngrade:
                raise RuntimeError('降级必须使用显式回滚命令。')
            if action == 'rollback' and not update.IsDowngrade:
                raise RuntimeError('回滚源必须提供比当前安装更早的完整版本。')
            if action == 'check':
                return self.operation(operation_id, 'UPDATE_AVAILABLE', 'completed', target_version=target_version,
                                      package=target.FileName, package_bytes=target.Size, sha256=target.SHA256)
            # A viable rollback source is checked before stopping any service.
            rollback_feed = command.get('rollback_feed')
            if action == 'apply':
                if not rollback_feed:
                    raise RuntimeError('应用更新前必须提供当前版本完整包的回滚源。')
                old_manager = self.update_manager(rollback_feed, True)
                old_manager.check_for_updates()
                # Equal-version rollback feed is checked by its official index; SDK returns no update.
                self._require_feed_version(rollback_feed, self.current_version)
            self.operation(operation_id, 'DOWNLOADING', 'official_sdk_download', target_version=target_version)
            manager.download_updates(update)
            self.operation(operation_id, 'DRAINING', 'wait_running_tasks', target_version=target_version)
            snapshot = self.drain(operation_id, command.get('drain_timeout', 30))
            self.stop_services()
            stopped = True
            backup = self.data_api.backup_home(self.home, operation_id)
            restore_from = None
            if action == 'rollback':
                last = read_json(self.updates / 'last-install.json', {})
                if last.get('previous_version') != target_version or not last.get('backup_path'):
                    raise RuntimeError('未找到目标版本对应的数据备份；拒绝仅回退代码。')
                restore_from = last['backup_path']
            pending = {'operation_id': operation_id, 'action': action, 'state': 'AWAITING_RESTART',
                       'command_sha256':command_hash,
                       'previous_version': self.current_version, 'target_version': target_version,
                       'backup_path': str(backup), 'restore_from': restore_from,
                       'rollback_feed': str(Path(rollback_feed).resolve()) if rollback_feed else None,
                       'feed': str(Path(command['feed']).resolve()), 'queue_snapshot': snapshot,
                       'started_at': time.time()}
            atomic_json(self.updates / 'pending.json', pending)
            self.maintenance(operation_id, 'APPLYING')
            self.operation(operation_id, 'APPLY_REQUESTED', 'official_updater_waiting_for_host_exit',
                           target_version=target_version, backup_path=str(backup))
            # The native updater waits for this host to exit. It owns every application-file change.
            manager.wait_exit_then_apply_updates(update, silent=True, restart=True, restart_args=self.restart_args())
            self.should_exit = True
            return read_json(self.updates / 'operation.json')
        except Exception as exc:
            pending = read_json(self.updates / 'pending.json')
            if pending and pending.get('operation_id') == operation_id:
                return self.operation(operation_id, 'RECOVERY_REQUIRED', 'apply_unconfirmed', error=str(exc))
            if stopped:
                try:
                    self.start_services()
                except Exception:
                    return self.operation(operation_id, 'RECOVERY_REQUIRED', 'old_services_restart_failed', error=str(exc))
            self.clear_maintenance()
            return self.operation(operation_id, 'FAILED', 'not_applied', error=str(exc))

    def _require_feed_version(self, feed, version):
        found = False
        for index in Path(feed).glob('releases.*.json'):
            value = read_json(index, {})
            for asset in value.get('Assets', []):
                if asset.get('PackageId') == self.app_id and str(asset.get('Version')) == version and asset.get('Type') == 'Full':
                    name = asset.get('FileName', '')
                    if Path(name).name != name or not (Path(feed) / name).is_file():
                        continue
                    checksum=hashlib.sha256()
                    with (Path(feed)/name).open('rb') as stream:
                        for block in iter(lambda:stream.read(1024*1024),b''):
                            checksum.update(block)
                    if checksum.hexdigest()!=str(asset.get('SHA256','')).lower():
                        raise RuntimeError('回滚完整发行包与官方feed校验和不一致。')
                    found = True
        if not found:
            raise RuntimeError('回滚源缺少同AppId、当前版本的官方完整发行包。')

    def startup(self):
        pending = read_json(self.updates / 'pending.json')
        if not pending:
            self.maintenance('startup-'+self.host_id,'VERIFYING_STARTUP')
        if pending:
            self.command_hashes[pending['operation_id']]=pending.get('command_sha256')
            self.maintenance(pending['operation_id'],'VERIFYING_CANDIDATE')
            if pending.get('target_version') != self.current_version:
                if pending.get('previous_version')==self.current_version:
                    pending.update(action='automatic_rollback',target_version=self.current_version,restore_from=pending['backup_path'])
                    atomic_json(self.updates/'pending.json',pending)
                else:
                    raise RuntimeError('更新结果尚未达到目标版本；保持维护状态，等待人工核对。')
            if pending.get('restore_from'):
                try:
                    self.data_api.restore_home(self.home, Path(pending['restore_from']))
                except Exception as exc:
                    self.operation(pending['operation_id'],'RECOVERY_REQUIRED','data_restore_failed',error=str(exc))
                    raise
        try:
            from . import build_info
            self.data_api.migrate_schema(self.home, target=getattr(build_info, 'DEPLOYMENT_SCHEMA', 1))
            self.start_services()
            if pending:
                status = 'ROLLED_BACK' if pending['action'] in ('rollback', 'automatic_rollback') else 'INSTALLED'
                self.operation(pending['operation_id'], status, 'healthy', target_version=self.current_version,
                               backup_path=pending['backup_path'])
                atomic_json(self.updates / 'last-install.json', pending)
                (self.updates / 'pending.json').unlink()
            self.clear_maintenance()
            if not self.args.no_browser:
                import webbrowser
                with contextlib.suppress(Exception):webbrowser.open('http://127.0.0.1:'+str(self.port)+'/',new=2)
        except Exception as exc:
            if not pending or not pending.get('rollback_feed'):
                if self.children:
                    self.stop_services()
                raise
            self._rollback_failed_start(pending, exc)

    def _rollback_failed_start(self, pending, failure):
        operation_id = pending['operation_id']
        self.maintenance(operation_id, 'ROLLING_BACK_FAILED_START')
        # Worker is started only after web health; stop any children that this host did create.
        self.stop_services()
        manager = self.update_manager(pending['rollback_feed'], True)
        update = manager.check_for_updates()
        if not update or update.TargetFullRelease.PackageId != self.app_id or str(update.TargetFullRelease.Version) != pending['previous_version']:
            raise RuntimeError('候选启动失败且官方回滚源不可用；保持维护状态。') from failure
        manager.download_updates(update)
        self.data_api.restore_home(self.home, Path(pending['backup_path']))
        pending.update(action='automatic_rollback', previous_version=self.current_version,
                       target_version=str(update.TargetFullRelease.Version), restore_from=pending['backup_path'],
                       startup_error=str(failure))
        atomic_json(self.updates / 'pending.json', pending)
        self.operation(operation_id, 'ROLLBACK_REQUESTED', 'official_updater_waiting_for_failed_host_exit',
                       target_version=pending['target_version'], error=str(failure))
        manager.wait_exit_then_apply_updates(update, silent=True, restart=True, restart_args=self.restart_args())
        self.should_exit = True

    def run(self):
        with HostLock(self.home / '.r52-desktop-host.lock'), WindowsChildJob() as child_job:
            self.child_job=child_job
            self.startup()
            heartbeat_stop=threading.Event()
            def heartbeat():
                while not heartbeat_stop.wait(2):
                    try:self.publish_owner()
                    except OSError:pass  # A stale heartbeat disables install actions until a later successful write.
            thread=threading.Thread(target=heartbeat,daemon=True);thread.start()
            try:
                while not self.should_exit:
                    mailbox=self.updates/'command.json'
                    claimed=self.updates/('command-processing-'+uuid.uuid4().hex+'.json')
                    try:
                        os.replace(mailbox,claimed)
                    except FileNotFoundError:
                        pass
                    else:
                        try:
                            self.handle(read_json(claimed))
                        except Exception as exc:
                            self.operation('rejected-'+uuid.uuid4().hex,'FAILED','invalid_command',error=str(exc))
                        finally:
                            claimed.unlink()
                    time.sleep(.2)
                return 0
            finally:
                heartbeat_stop.set();thread.join(3)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    default = Path(os.environ.get('LOCALAPPDATA', str(Path.home() / 'AppData/Local'))) / 'NailongR52' / 'Data'
    parser.add_argument('--role', choices=('host', 'web', 'worker'), default='host')
    parser.add_argument('--data-dir', default=str(default))
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--provider', choices=('fixture', 'managed'), default='managed')
    parser.add_argument('--app-id', default=None)
    parser.add_argument('--allow-unsigned-test', action='store_true')
    parser.add_argument('--trusted-publisher-thumbprint', default=None)
    parser.add_argument('--test-feed-root',default=None)
    parser.add_argument('--shutdown-file', default=None)
    parser.add_argument('--no-browser',action='store_true',help='自动验收模式，不打开浏览器；更新重启保留此偏好。')
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if args.role == 'web':
        from .server import main as web_main
        sys.argv = [sys.argv[0], '--data-dir', args.data_dir, '--port', str(args.port), '--provider', args.provider,
                    '--meta-dir', str(Path(args.data_dir) / 'runtime')]
        web_main()
        return 0
    if args.role == 'worker':
        from .worker import main as worker_main
        sys.argv = [sys.argv[0], '--data-dir', args.data_dir, '--provider', args.provider]
        if args.shutdown_file:
            sys.argv += ['--shutdown-file', args.shutdown_file]
        worker_main()
        return 0
    try:
        return DesktopHost(args).run()
    except Exception as exc:
        print(json.dumps({'role': 'R52-desktop-host', 'status': 'FAILED', 'error': str(exc)}, ensure_ascii=False), flush=True)
        return 1
