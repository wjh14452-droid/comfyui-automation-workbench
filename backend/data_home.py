"""Version-independent R52 data homes, verified SQLite snapshots and rollback.

These helpers never decrypt credentials or invoke providers. Lifecycle control
belongs to the supervisor: web and worker must be stopped before backup/restore
for an application update. The module additionally refuses a held worker lock.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager, closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import time
import uuid

PRODUCT = 'nailong-workbench-r52'
MARKER = '.r52-data-home.json'
DEPLOYMENT_FILE = '.r52-deployment-schema.json'
BUSINESS_SCHEMA = 2
DEPLOYMENT_SCHEMA = 1
DB = 'r52.sqlite3'
SAFE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z')
WORKSPACE = Path(__file__).resolve().parent.parent
REQUIRED = {
    'meta': {'key', 'value'}, 'projects': {'id', 'version', 'document'},
    'jobs': {'id', 'project_id', 'kind', 'status', 'owner_id', 'lease_until', 'raw_available', 'document'},
    'request_receipts': {'project_id', 'request_id', 'job_id', 'created_at'},
    'revisions': {'project_id', 'version', 'reason', 'snapshot'},
    'dispatches': {'job_id', 'trace_id', 'owner_id', 'state', 'intent_at', 'started_at', 'physical', 'identity'},
}


class DataHomeError(ValueError):
    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def _error(code, message, **details):
    raise DataHomeError(code, message, details)


def _is_link(path):
    if not path.exists() and not path.is_symlink():
        return False
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))


def _path(value):
    path = Path(value).absolute()
    if '..' in path.parts:
        _error('DATA_PATH_INVALID', '数据目录不能包含上级路径片段。')
    for part in (path, *path.parents):
        if _is_link(part):
            _error('DATA_LINK_FORBIDDEN', '数据目录及其父目录不能为符号链接或目录联接。')
    return path.resolve()


def _relative(value):
    if not isinstance(value, str) or not value or '\\' in value or ':' in value:
        _error('BACKUP_PATH_INVALID', '备份清单包含无效路径。')
    parts = value.split('/')
    if any(x in ('', '.', '..') or x.endswith((' ', '.')) for x in parts):
        _error('BACKUP_PATH_INVALID', '备份清单路径不能越界。')
    if parts[0].casefold() in ('updates', 'runtime') or value.casefold() == MARKER.casefold() or _runtime_file(value):
        _error('BACKUP_PATH_INVALID', '备份清单不能覆盖更新器、身份标记或运行锁。')
    return value


def _inside(base, relative):
    target = _path(base / _relative(relative))
    if not target.is_relative_to(base):
        _error('BACKUP_PATH_INVALID', '备份文件超出数据目录。')
    return target


def _atomic_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep staging names independent of user operation IDs and target names.
    # Frozen Windows hosts may run with legacy MAX_PATH; avoid doubling UUIDs.
    temporary = path.with_name('.t-' + uuid.uuid4().hex[:12])
    payload = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')
    created = False
    try:
        with temporary.open('xb') as f:
            created = True
            f.write(payload); f.flush(); os.fsync(f.fileno())
        os.replace(temporary, path)
    finally:
        if created and temporary.exists():
            temporary.unlink()


def _read_json(path):
    if _is_link(path) or not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
        _error('DATA_METADATA_INVALID', '数据身份或备份清单无效。')
    try:
        return json.loads(path.read_text('utf-8'))
    except (ValueError, UnicodeError, OSError):
        _error('DATA_METADATA_INVALID', '数据身份或备份清单无法读取。')


def _marker(home):
    value = _read_json(home / MARKER)
    if not isinstance(value, dict) or value.get('product') != PRODUCT or value.get('kind') != 'external-data-home' or value.get('format') != 1:
        _error('DATA_HOME_NOT_R52', '此目录不是受支持的 R52 外置数据目录。')
    try:
        uuid.UUID(value['home_id'])
    except (ValueError, KeyError, TypeError, AttributeError):
        _error('DATA_HOME_NOT_R52', 'R52 数据目录身份无效。')
    return value


def _deployment_record(home):
    path = home / DEPLOYMENT_FILE
    if not path.exists():
        return {'product': PRODUCT, 'format': 1, 'version': 0, 'migrations': []}
    value = _read_json(path)
    if not isinstance(value, dict) or value.get('product') != PRODUCT or value.get('format') != 1 or type(value.get('version')) is not int or not isinstance(value.get('migrations'), list):
        _error('DEPLOYMENT_SCHEMA_INVALID', '部署迁移记录无效。')
    if not 0 <= value['version'] <= DEPLOYMENT_SCHEMA:
        _error('DATA_HOME_REQUIRES_NEWER_APP', '数据目录来自更新版本，当前程序不能降级打开。')
    return value


def _open_readonly(path):
    return sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=10)


def _quote(value):
    return '"' + value.replace('"', '""') + '"'


def _database_evidence(path, connection=None, exclude_runtime=False):
    own = connection is None
    db = connection or _open_readonly(path)
    try:
        if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            _error('R52_DATABASE_INVALID', '数据库一致性检查未通过。')
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name, required in REQUIRED.items():
            if name not in tables or not required.issubset({r[1] for r in db.execute('PRAGMA table_info(' + _quote(name) + ')')}):
                _error('DATA_HOME_NOT_R52', '数据库不符合 R52 数据结构，拒绝迁移旧工作台。')
        row = db.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
        if not row or json.loads(row[0]) != BUSINESS_SCHEMA:
            _error('BUSINESS_SCHEMA_UNSUPPORTED', '此数据库业务版本不受当前 R52 支持。')
        versions = []
        if 'deployment_migrations' in tables:
            versions = [r[0] for r in db.execute('SELECT version FROM deployment_migrations')]
            if any(type(v) is not int or v > DEPLOYMENT_SCHEMA or v < 1 for v in versions):
                _error('DATA_HOME_REQUIRES_NEWER_APP', '部署数据库版本高于当前程序。')
        counts = {}; digest = hashlib.sha256()
        for name in sorted(tables - {'sqlite_sequence'}):
            if exclude_runtime and name == 'worker_owner': continue
            columns = [r[1] for r in db.execute('PRAGMA table_info(' + _quote(name) + ')')]
            if not columns:
                continue
            digest.update(name.encode('utf-8') + b'\0')
            count = 0
            query = 'SELECT * FROM ' + _quote(name) + ' ORDER BY ' + ','.join(_quote(c) for c in columns)
            for row in db.execute(query):
                if exclude_runtime and name == 'meta' and row[0] == 'workbench':
                    value = json.loads(row[1])
                    if isinstance(value, dict): value.pop('worker_runtime', None)
                    row = (row[0], json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')))
                values = []
                for value in row:
                    if isinstance(value, bytes): values.append(['bytes', base64.b64encode(value).decode('ascii')])
                    elif isinstance(value, float): values.append(['float', value.hex()])
                    else: values.append([type(value).__name__, value])
                digest.update(json.dumps(values, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n')
                count += 1
            counts[name] = count
        return {'business_schema': BUSINESS_SCHEMA, 'deployment_schema': max(versions, default=0),
                'table_rows': counts, 'content_sha256': digest.hexdigest()}
    except sqlite3.Error:
        _error('R52_DATABASE_INVALID', '无法读取受支持的 R52 数据库。')
    finally:
        if own: db.close()


def _database_schema(path):
    """Check identity and supported schema without hashing all history on startup.

    Full integrity/evidence remains mandatory for explicit backup and migration.
    """
    try:
        with closing(_open_readonly(path)) as db:
            tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for name,required in REQUIRED.items():
                if name not in tables or not required.issubset({r[1] for r in db.execute('PRAGMA table_info('+_quote(name)+')')}):
                    _error('DATA_HOME_NOT_R52','数据库不符合 R52 数据结构，拒绝迁移旧工作台。')
            row=db.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
            if not row or json.loads(row[0])!=BUSINESS_SCHEMA:
                _error('BUSINESS_SCHEMA_UNSUPPORTED','此数据库业务版本不受当前 R52 支持。')
            if 'deployment_migrations' in tables:
                versions=[r[0] for r in db.execute('SELECT version FROM deployment_migrations')]
                if any(type(v) is not int or v>DEPLOYMENT_SCHEMA or v<1 for v in versions):
                    _error('DATA_HOME_REQUIRES_NEWER_APP','部署数据库版本高于当前程序。')
    except DataHomeError:
        raise
    except (sqlite3.Error,ValueError):
        _error('R52_DATABASE_INVALID','无法读取受支持的 R52 数据库。')


def _validate(home, allow_incomplete=False, database_mode='full'):
    home = _path(home)
    if not home.is_dir():
        _error('DATA_HOME_MISSING', '请先初始化新的 R52 外置数据目录。')
    _marker(home)
    if not allow_incomplete: _deployment_record(home)
    journal = home / 'updates' / 'restore-journal.json'
    if journal.exists() and not allow_incomplete and _read_json(journal).get('phase') in ('APPLYING', 'ROLLING_BACK'):
        _error('RESTORE_RECOVERY_REQUIRED', '上次数据恢复中断，须由更新监督器完成恢复后再启动。')
    if any((home / p).exists() for p in ('flow-store.json', 'workbench.db', 'jobs-v2.db')):
        _error('DATA_HOME_NOT_R52', '检测到旧工作台数据，不得作为 R52 外置目录使用。')
    if (home / DB).exists():
        if _is_link(home / DB): _error('DATA_LINK_FORBIDDEN', '数据库不能为符号链接。')
        if not allow_incomplete:
            (_database_schema if database_mode=='schema' else _database_evidence)(home / DB)
    return home


def validate_home(path):
    """Validate an already initialized external home without creating files."""
    return _validate(path)


def validate_store_path(path, workspace=WORKSPACE):
    """Legacy local R52 paths remain valid; external paths require a marker."""
    target = _path(path); workspace = _path(workspace)
    if any(target == workspace / n or target.is_relative_to(workspace / n) for n in ('data', 'tests', 'work')):
        if any((target / p).exists() for p in ('flow-store.json', 'workbench.db', 'jobs-v2.db')):
            _error('DATA_HOME_NOT_R52', '本目录含旧工作台数据库，拒绝原地使用。')
        if (target / DB).exists(): _database_schema(target / DB)
        return target
    return _validate(target,database_mode='schema')


def initialize_home(path):
    """Initialize only a new/empty directory. Never adopt existing user files."""
    home = _path(path)
    if home.exists() and (not home.is_dir() or any(home.iterdir())):
        _error('DATA_HOME_NOT_EMPTY', '目标必须是全新空目录，不覆盖既有数据。')
    home.mkdir(parents=True, exist_ok=True)
    marker = {'product': PRODUCT, 'kind': 'external-data-home', 'format': 1,
              'home_id': str(uuid.uuid4()), 'created_at': time.time()}
    try:
        with (home / MARKER).open('xb') as stream:
            stream.write(json.dumps(marker, ensure_ascii=False).encode('utf-8'))
            stream.flush(); os.fsync(stream.fileno())
    except FileExistsError:
        _error('DATA_HOME_NOT_EMPTY', '目标目录已被初始化，未覆盖。')
    return {'status': 'INITIALIZED', 'path': str(home), 'home_id': marker['home_id']}


def _runtime_file(relative):
    name = Path(relative).name.lower()
    return name.endswith(('.lock', '-wal', '-shm', '-journal', '.tmp')) or name in ('runtime_web.json', 'runtime_worker.json')


def _files(home):
    result = []
    def walk(folder):
        for item in sorted(folder.iterdir(), key=lambda p: p.name):
            relative = item.relative_to(home).as_posix()
            if relative.casefold() in ('updates', 'runtime', MARKER.casefold()) or _runtime_file(relative):
                continue
            if _is_link(item): _error('DATA_LINK_FORBIDDEN', '数据快照不支持符号链接或目录联接。')
            if item.is_dir(): walk(item)
            elif item.is_file(): result.append(relative)
            else: _error('DATA_FILE_UNSUPPORTED', '数据目录包含不支持的文件。')
    walk(home)
    return result


def _hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024): digest.update(chunk)
    return digest.hexdigest()


def _copy_verified(source, target):
    before = source.stat()
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or _hash(source) != _hash(target):
        _error('USER_FILE_CHANGED', '用户文件在快照期间发生变化，请停止任务后重试。')


def _sqlite_backup(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    db = _open_readonly(source)
    try:
        db.execute('BEGIN')
        before = _database_evidence(source, db)
        with closing(sqlite3.connect(target)) as destination:
            db.backup(destination)
        after = _database_evidence(target)
        if before != after:
            _error('DATABASE_COPY_MISMATCH', 'SQLite 快照表内容不一致，未采用目标。')
        return after
    finally:
        db.close()


def _snapshot(home, destination):
    destination.mkdir(parents=True, exist_ok=False)
    db_evidence = None; rows = []
    for relative in _files(home):
        source = _inside(home, relative); target = _inside(destination, relative)
        if relative == DB: db_evidence = _sqlite_backup(source, target)
        else: _copy_verified(source, target)
        rows.append({'path': relative, 'size': target.stat().st_size, 'sha256': _hash(target)})
    return rows, db_evidence


def _remove_tree(path, permitted_parent):
    path = _path(path); permitted_parent = _path(permitted_parent)
    if path == permitted_parent or not path.is_relative_to(permitted_parent):
        _error('DATA_DELETE_SCOPE', '清理目录超出本轮临时范围。')
    if path.exists(): shutil.rmtree(path)


def _legacy_source(source):
    source = _path(source)
    if (source / MARKER).exists(): return validate_home(source)
    local = any(source.is_relative_to(WORKSPACE / n) for n in ('data', 'tests', 'work'))
    named_r52 = source.name == 'data' and re.match(r'^R52(?:[._-]|$)', source.parent.name, re.I)
    if not local and not named_r52:
        _error('DATA_HOME_NOT_R52', '无身份标记的来源仅允许本版或已识别 R52 数据目录。')
    if not (source / DB).is_file(): _error('R52_DATABASE_MISSING', '来源缺少 R52 数据库。')
    _database_evidence(source / DB)
    return source


def migrate_home(source, target):
    """Copy a recognized R52 source into a new external home; source is retained."""
    source = _legacy_source(source)
    with _worker_stopped(source):
        return _migrate_home_copy(source, target)


def _migrate_home_copy(source, target):
    target = _path(target)
    if target == source or target.is_relative_to(source) or source.is_relative_to(target):
        _error('DATA_MIGRATION_OVERLAP', '来源和目标不能相同或互相包含。')
    existed = target.exists()
    if existed and (not target.is_dir() or any(target.iterdir())):
        _error('DATA_HOME_NOT_EMPTY', '目标已存在数据，未覆盖。')
    stage = target.with_name(target.name + '.migrating-' + uuid.uuid4().hex)
    try:
        rows, evidence = _snapshot(source, stage)
        business_before = _database_evidence(stage / DB, exclude_runtime=True)
        with closing(sqlite3.connect(stage / DB)) as db:
            with db:
                db.execute('DELETE FROM worker_owner')
                row = db.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()
                if row:
                    wb = json.loads(row[0])
                    if isinstance(wb, dict) and 'worker_runtime' in wb:
                        wb.pop('worker_runtime')
                        db.execute("UPDATE meta SET value=? WHERE key='workbench'", (json.dumps(wb, ensure_ascii=False, sort_keys=True, separators=(',', ':')),))
        business_after = _database_evidence(stage / DB, exclude_runtime=True)
        if business_before != business_after:
            _error('DATABASE_COPY_MISMATCH', '清理运行归属时业务记录发生变化，未采用目标。')
        target_evidence = _database_evidence(stage / DB)
        marker = {'product': PRODUCT, 'kind': 'external-data-home', 'format': 1,
                  'home_id': str(uuid.uuid4()), 'created_at': time.time(),
                  'migration': {'source_home_id': _marker(source)['home_id'] if (source / MARKER).exists() else None,
                                'source_content_sha256': evidence['content_sha256']}}
        _atomic_json(stage / MARKER, marker)
        validate_home(stage)
        if existed: target.rmdir()
        try: os.replace(stage, target)
        except BaseException:
            if existed and not target.exists(): target.mkdir()
            raise
        return {'status': 'MIGRATED', 'source': str(source), 'target': str(target),
                'home_id': marker['home_id'], 'files_copied': len(rows), 'database': target_evidence,
                'source_database': evidence, 'business_content_sha256': business_after['content_sha256'],
                'source_retained': True, 'runtime_ownership_reset': True}
    finally:
        if stage.exists(): _remove_tree(stage, target.parent)


def _create_backup(home, operation_id):
    home = validate_home(home)
    if not isinstance(operation_id, str) or not SAFE_ID.fullmatch(operation_id) or operation_id in ('.', '..'):
        _error('BACKUP_ID_INVALID', '备份编号无效。')
    folder = _path(home / 'updates' / 'backups'); folder.mkdir(parents=True, exist_ok=True)
    destination = folder / operation_id
    if destination.exists(): _error('BACKUP_EXISTS', '备份编号已存在，未覆盖。')
    stage = folder / ('.b-' + uuid.uuid4().hex[:12])
    created = False
    try:
        stage.mkdir()
        created = True
        rows, evidence = _snapshot(home, stage / 'snapshot')
        manifest = {'product': PRODUCT, 'backup_format': 1, 'home_id': _marker(home)['home_id'],
                    'operation_id': operation_id, 'created_at': time.time(), 'files': rows, 'database': evidence}
        _atomic_json(stage / 'manifest.json', manifest)
        os.replace(stage, destination)
        return destination
    finally:
        if created and stage.exists(): _remove_tree(stage, folder)


def backup_home(home, operation_id):
    home = validate_home(home)
    with _worker_stopped(home):
        return _create_backup(home, operation_id)


def _verify_backup(home, backup):
    backup = _path(backup); parent = _path(home / 'updates' / 'backups')
    if backup.parent != parent or not backup.is_dir():
        _error('BACKUP_WRONG_HOME', '只能恢复本数据目录 updates/backups 下的备份。')
    manifest = _read_json(backup / 'manifest.json')
    if not isinstance(manifest, dict) or manifest.get('product') != PRODUCT or manifest.get('backup_format') != 1 or manifest.get('home_id') != _marker(home)['home_id']:
        _error('BACKUP_WRONG_HOME', '备份身份与当前数据目录不匹配。')
    rows = manifest.get('files')
    if not isinstance(rows, list): _error('BACKUP_MANIFEST_INVALID', '备份文件清单无效。')
    seen = set(); snapshot = _path(backup / 'snapshot')
    for row in rows:
        if not isinstance(row, dict): _error('BACKUP_MANIFEST_INVALID', '备份文件记录无效。')
        relative = _relative(row.get('path')); key = relative.casefold()
        if key in seen: _error('BACKUP_MANIFEST_INVALID', '备份文件路径重复。')
        seen.add(key); path = _inside(snapshot, relative)
        if not path.is_file() or type(row.get('size')) is not int or path.stat().st_size != row['size'] or _hash(path) != row.get('sha256'):
            _error('BACKUP_INTEGRITY_FAILED', '备份文件完整性核对失败。')
    actual = {p.casefold() for p in _files(snapshot)}
    if seen != actual: _error('BACKUP_INTEGRITY_FAILED', '备份目录与清单不一致。')
    if manifest.get('database') is not None and _database_evidence(snapshot / DB) != manifest['database']:
        _error('BACKUP_INTEGRITY_FAILED', '备份数据库表内容核对失败。')
    return backup, manifest


@contextmanager
def _worker_stopped(home):
    path = home / 'R52-text-worker.lock'; handle = None
    try:
        if path.exists():
            if _is_link(path): _error('DATA_LINK_FORBIDDEN', '运行锁不能为链接。')
            handle = path.open('r+b'); handle.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError: _error('DATA_HOME_IN_USE', '任务后台仍持有数据目录，请先完全停止进程。')
        yield
    finally:
        if handle: handle.close()


def _apply_snapshot(home, backup, manifest):
    wanted = {r['path'] for r in manifest['files']}
    work = _path(home / 'updates' / ('restore-files-' + uuid.uuid4().hex)); work.mkdir(parents=True)
    try:
        for row in manifest['files']:
            relative = row['path']; source = _inside(backup / 'snapshot', relative)
            temporary = _inside(work, relative); _copy_verified(source, temporary)
            target = _inside(home, relative); target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(temporary, target)
        # Deletes are individual checked files, never a recursive operation on home.
        for relative in _files(home):
            if relative not in wanted: _inside(home, relative).unlink()
        for suffix in ('-wal', '-shm', '-journal'):
            path = _path(home / (DB + suffix))
            if path.exists(): path.unlink()
        for row in manifest['files']:
            if _hash(_inside(home, row['path'])) != row['sha256']:
                _error('RESTORE_VERIFY_FAILED', '恢复后的文件校验未通过。')
        if manifest.get('database') is not None and _database_evidence(home / DB) != manifest['database']:
            _error('RESTORE_VERIFY_FAILED', '恢复后的数据库内容校验未通过。')
    finally:
        if work.exists(): _remove_tree(work, home / 'updates')


def restore_home(home, backup):
    """Restore a verified same-home snapshot, with a rollback snapshot on error."""
    home = _validate(home, allow_incomplete=True)
    backup, manifest = _verify_backup(home, backup)
    journal_path = home / 'updates' / 'restore-journal.json'
    with _worker_stopped(home):
        if journal_path.exists():
            interrupted = _read_json(journal_path)
            if interrupted.get('phase') in ('APPLYING', 'ROLLING_BACK'):
                previous, old = _verify_backup(home, interrupted.get('rollback_backup', ''))
                _atomic_json(journal_path, {**interrupted, 'phase': 'ROLLING_BACK'})
                _apply_snapshot(home, previous, old)
                _atomic_json(journal_path, {**interrupted, 'phase': 'ROLLED_BACK'})
        previous = _create_backup(home, 'pre-restore-' + uuid.uuid4().hex)
        state = {'product': PRODUCT, 'phase': 'APPLYING', 'backup': str(backup),
                 'rollback_backup': str(previous), 'started_at': time.time()}
        _atomic_json(journal_path, state)
        try:
            _apply_snapshot(home, backup, manifest)
        except BaseException as exc:
            _atomic_json(journal_path, {**state, 'phase': 'ROLLING_BACK'})
            prior, old = _verify_backup(home, previous)
            try:
                _apply_snapshot(home, prior, old)
            except BaseException:
                _error('RESTORE_ROLLBACK_FAILED', '恢复及回滚未完成；保留备份并阻止业务启动。', rollback_backup=str(previous))
            _atomic_json(journal_path, {**state, 'phase': 'ROLLED_BACK', 'finished_at': time.time()})
            _error('RESTORE_FAILED_ROLLED_BACK', '恢复失败，已恢复操作前数据。', rollback_backup=str(previous), cause=type(exc).__name__)
        _atomic_json(journal_path, {**state, 'phase': 'COMMITTED', 'finished_at': time.time()})
        return {'status': 'RESTORED', 'path': str(home), 'backup': str(backup),
                'files_restored': len(manifest['files']), 'rollback_backup': str(previous)}


def migrate_schema(home, target=DEPLOYMENT_SCHEMA):
    """Apply only registered deployment steps; the business meta.schema stays 2."""
    home = validate_home(home)
    if type(target) is not int or not 0 <= target <= DEPLOYMENT_SCHEMA:
        _error('DEPLOYMENT_TARGET_UNSUPPORTED', '目标部署版本超出当前程序支持范围。')
    record = _deployment_record(home); current = record['version']; business = None
    database_current = 0
    if (home / DB).exists():
        evidence = _database_evidence(home / DB); business = evidence['business_schema']; database_current = evidence['deployment_schema']
    if target < max(current, database_current):
        _error('DEPLOYMENT_DOWNGRADE_FORBIDDEN', '不能以旧程序覆盖更新的数据部署版本。')
    steps = list(record['migrations'])
    if target >= 1 and not any(s.get('version') == 1 for s in steps if isinstance(s, dict)):
        steps.append({'version': 1, 'migration_id': 'external-data-home-v1', 'applied_at': time.time()})
    if business is not None and target >= 1:
        with closing(sqlite3.connect(home / DB, timeout=10)) as db:
            with db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('CREATE TABLE IF NOT EXISTS deployment_migrations(version INTEGER PRIMARY KEY,migration_id TEXT NOT NULL UNIQUE,applied_at REAL NOT NULL)')
                for step in steps:
                    db.execute('INSERT OR IGNORE INTO deployment_migrations VALUES(?,?,?)', (step['version'], step['migration_id'], step['applied_at']))
    status = 'CURRENT' if current == target and (business is None or database_current == target) else 'APPLIED'
    if current != target or steps != record['migrations']:
        _atomic_json(home / DEPLOYMENT_FILE, {'product': PRODUCT, 'format': 1, 'version': target, 'migrations': steps})
    return {'status': status, 'path': str(home), 'deployment_schema': target, 'business_schema': business}
