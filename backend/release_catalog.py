"""Local customer/release bookkeeping. Velopack execution belongs to the desktop host.

No key creation, ZIP format, network discovery, build, signing or install lives
here. Human records are explicitly unverified and never become install proof.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import time
import uuid

from .store import FlowError

SEMVER = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?\Z')
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,95}\Z')
CUSTOMER_VERSION = re.compile(r'seq([1-9][0-9]{0,5})\Z')
UPDATER = {
    'engine': 'Velopack', 'integration_status': 'SOURCE_LAUNCHER',
    'capabilities': {'package_build': False, 'signing': False, 'verification': False,
                     'download': False, 'install': False, 'rollback': False},
    'provider_plan': {'destination': 'local_publishing_console', 'package_format': 'Velopack official packages',
                      'status': 'INTEGRATED', 'notes': '官方工具链已接入；实际能力由桌面入口和本机工具/签名配置确定。'},
}


def _fail(code, message, status=422, details=None):
    raise FlowError(code, message, status, details)


def _text(value, label, limit, required=False):
    if not isinstance(value, str):
        _fail('INVALID_RELEASE_CATALOG', label + '必须为文本。')
    value = value.strip()
    if len(value) > limit or any(ord(c) < 32 and c not in '\n\r\t' for c in value):
        _fail('INVALID_RELEASE_CATALOG', label + '过长或含无效控制字符。')
    if required and not value:
        _fail('INVALID_RELEASE_CATALOG', label + '不能为空。')
    return value


def _version(value, required=False):
    value = _text(value, '应用版本', 160, required)
    if not value and not required:
        return ''
    m = SEMVER.fullmatch(value)
    if not m or (m.group(4) and any(x.isdecimal() and len(x) > 1 and x.startswith('0') for x in m.group(4).split('.'))):
        _fail('INVALID_APP_VERSION', '应用版本必须为明确 SemVer，例如 1.2.3；不能从 seq 或 r 编号猜测。')
    return value


def _customer_version(value):
    value = _text(value, '客户发行编号', 12)
    if value and not CUSTOMER_VERSION.fullmatch(value):
        _fail('INVALID_CUSTOMER_SEQUENCE', '客户版本仅接受 seq正整数，例如 seq24；不能填写本机 r 编号。')
    return value


def _object(value, allowed, label):
    if not isinstance(value, dict) or set(value) - set(allowed):
        _fail('INVALID_RELEASE_CATALOG', label + '字段无效。')
    return value


class ReleaseCatalog:
    def __init__(self, domains):
        self.domains = domains
        self.store = domains.store

    @staticmethod
    def _empty():
        return {'releases': {}, 'customers': {}, 'receipts': {}, 'requests': {}}

    def _state(self, create=False):
        wb = self.store.state['workbench']
        if create:
            return wb.setdefault('release_catalog', self._empty())
        return wb.get('release_catalog', self._empty())

    def _list_locked(self):
        state = self._state()
        from .update_service import UpdateService
        runtime=UpdateService(self.store).status();host=runtime.get('host') or {}
        updater=copy.deepcopy(UPDATER)
        updater['integration_status']=runtime['integration_status']
        updater['capabilities'].update(package_build=runtime['publisher']['available'],signing=runtime['publisher']['production_signing_configured'],
            verification=bool(host.get('trust_configured') or runtime['publisher']['production_signing_configured']),
            download=runtime['install_allowed'],install=runtime['install_allowed'],rollback=bool(runtime['install_allowed'] and runtime['last_install']))
        updater['provider_plan'].update(status='INTEGRATED',notes='官方桌面宿主已接入；实际能力依启动方式、发布工具和签名配置。')
        return {'revision': self.store.state['workbench']['revision'],
                'releases': sorted(copy.deepcopy(list(state['releases'].values())), key=lambda r: (r['edition'], -r['sequence'])),
                'customers': sorted(copy.deepcopy(list(state['customers'].values())), key=lambda r: (r['name'], r['id'])),
                'receipts': sorted(copy.deepcopy(list(state['receipts'].values())), key=lambda r: (r['created_at'], r['id']), reverse=True),
                'updater': updater}

    def list(self):
        scoped=not getattr(self.store.lock.local,'depth',0)
        with (self.store.read_context() if scoped else self.store.lock):
            if scoped:
                row=self.store.connection.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()
                self.store.state['workbench']=json.loads(row['value']) if row else {}
            return self._list_locked()

    def _request(self, body, operation, payload):
        rid = _text(body.get('request_id'), 'request_id', 200, True)
        digest = hashlib.sha256(json.dumps({'operation': operation, 'payload': payload}, ensure_ascii=False,
                                         sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        state = self._state()
        old = state['requests'].get(rid)
        if old:
            if old['sha256'] != digest:
                _fail('REQUEST_ID_CONFLICT', '该登记编号已用于其他内容。', 409)
            result = self._list_locked()
            result.update(replayed=True, item=copy.deepcopy(state[old['collection']][old['id']]))
            return rid, digest, result
        actual = self.store.state['workbench']['revision']
        expected = body.get('expected_revision')
        if type(expected) is not int or expected < 0:
            _fail('EXPECTED_REVISION_REQUIRED', '需要非负整数 expected_revision。')
        if expected != actual:
            _fail('REVISION_CONFLICT', '台账或设置已变化，请刷新后重新核对。', 409, {'current_revision': actual})
        return rid, digest, None

    def _commit(self, rid, digest, collection, item):
        state = self._state(True)
        state[collection][item['id']] = copy.deepcopy(item)
        state['requests'][rid] = {'sha256': digest, 'collection': collection, 'id': item['id']}
        self.store.state['workbench']['revision'] += 1
        self.store.save()
        result = self._list_locked()
        result.update(replayed=False, item=copy.deepcopy(item))
        return result

    @staticmethod
    def _target_id(value, label):
        if value is None:
            return None
        if not isinstance(value, str) or not ID.fullmatch(value):
            _fail('INVALID_RELEASE_CATALOG', label + '无效。')
        return value

    def save_release(self, body):
        _object(body, {'expected_revision', 'request_id', 'release_id', 'release'}, '请求')
        data = _object(body.get('release'), {'edition', 'sequence', 'app_version', 'channel', 'title', 'notes'}, '发行草稿')
        edition = data.get('edition')
        if edition not in ('customer', 'maintenance'):
            _fail('INVALID_RELEASE_EDITION', 'edition必须为customer或maintenance。')
        sequence = data.get('sequence')
        if type(sequence) is not int or not 1 <= sequence <= 999999:
            _fail('INVALID_RELEASE_SEQUENCE', 'sequence必须为1到999999的整数。')
        channel = data.get('channel')
        if channel not in ('stable', 'test'):
            _fail('INVALID_RELEASE_CHANNEL', 'channel必须为stable或test。')
        clean = {'edition': edition, 'sequence': sequence, 'app_version': _version(data.get('app_version'), True),
                 'channel': channel, 'title': _text(data.get('title', ''), '发行标题', 200),
                 'notes': _text(data.get('notes', ''), '发行备注', 6000)}
        target = self._target_id(body.get('release_id'), 'release_id')
        with (self.store.project_write(None) if not getattr(self.store.lock.local,'depth',0) else self.store.lock):
            rid, digest, replay = self._request(body, 'save_release', {'release_id': target, **clean})
            if replay is not None:
                return replay
            state = self._state()
            old = state['releases'].get(target) if target else None
            if target and old is None:
                _fail('RELEASE_NOT_FOUND', '发行草稿不存在。', 404)
            if old and (old['edition'], old['sequence']) != (edition, sequence):
                _fail('RELEASE_IDENTITY_IMMUTABLE', '发行类别和序号不能原地改写，请创建新的草稿。', 409)
            if any(r['edition'] == edition and r['sequence'] == sequence and r['id'] != target for r in state['releases'].values()):
                _fail('RELEASE_SEQUENCE_EXISTS', '该类别的发行编号已存在，不能覆盖。', 409)
            at = time.time()
            item = {**clean, 'id': target or 'REL_' + uuid.uuid4().hex,
                    'label': ('seq' if edition == 'customer' else 'r') + str(sequence),
                    'status': 'DRAFT', 'package_status': 'NOT_BUILT',
                    'created_at': old['created_at'] if old else at, 'updated_at': at}
            return self._commit(rid, digest, 'releases', item)

    def save_customer(self, body):
        _object(body, {'expected_revision', 'request_id', 'customer_id', 'customer'}, '请求')
        data = _object(body.get('customer'), {'name', 'reported_seq', 'reported_app_version', 'notes'}, '客户记录')
        clean = {'name': _text(data.get('name'), '客户名', 160, True),
                 'reported_seq': _customer_version(data.get('reported_seq', '')),
                 'reported_app_version': _version(data.get('reported_app_version', '')),
                 'notes': _text(data.get('notes', ''), '客户备注', 6000)}
        target = self._target_id(body.get('customer_id'), 'customer_id')
        with (self.store.project_write(None) if not getattr(self.store.lock.local,'depth',0) else self.store.lock):
            rid, digest, replay = self._request(body, 'save_customer', {'customer_id': target, **clean})
            if replay is not None:
                return replay
            old = self._state()['customers'].get(target) if target else None
            if target and old is None:
                _fail('CUSTOMER_NOT_FOUND', '客户记录不存在。', 404)
            at = time.time()
            item = {**clean, 'id': target or 'CUS_' + uuid.uuid4().hex,
                    'verification': 'UNVERIFIED', 'source': 'operator_record',
                    'created_at': old['created_at'] if old else at, 'updated_at': at}
            return self._commit(rid, digest, 'customers', item)

    def record_receipt(self, body):
        _object(body, {'expected_revision', 'request_id', 'receipt'}, '请求')
        data = _object(body.get('receipt'), {'customer_id', 'release_id', 'reported_seq', 'reported_app_version', 'action', 'notes'}, '人工登记')
        customer_id = self._target_id(data.get('customer_id'), 'customer_id')
        if customer_id is None:
            _fail('CUSTOMER_REQUIRED', '请选择客户记录。')
        release_id = self._target_id(data.get('release_id'), 'release_id')
        action = data.get('action')
        if action not in ('installed', 'updated', 'rolled_back', 'reported'):
            _fail('INVALID_RECEIPT_ACTION', 'action必须为installed、updated、rolled_back或reported。')
        clean = {'customer_id': customer_id, 'release_id': release_id, 'action': action,
                 'reported_seq': _customer_version(data.get('reported_seq', '')),
                 'reported_app_version': _version(data.get('reported_app_version', '')),
                 'notes': _text(data.get('notes', ''), '人工登记备注', 6000)}
        with (self.store.project_write(None) if not getattr(self.store.lock.local,'depth',0) else self.store.lock):
            rid, digest, replay = self._request(body, 'record_receipt', clean)
            if replay is not None:
                return replay
            state = self._state()
            customer = state['customers'].get(customer_id)
            if customer is None:
                _fail('CUSTOMER_NOT_FOUND', '客户记录不存在。', 404)
            release = state['releases'].get(release_id) if release_id else None
            if release_id and release is None:
                _fail('RELEASE_NOT_FOUND', '发行草稿不存在。', 404)
            if release and release['edition'] != 'customer':
                _fail('CUSTOMER_RELEASE_REQUIRED', '客户安装记录不能关联本机r维护版本。')
            if release:
                if clean['reported_seq'] and clean['reported_seq'] != release['label']:
                    _fail('RECEIPT_VERSION_MISMATCH', '上报seq与关联发行编号不一致。')
                if clean['reported_app_version'] and clean['reported_app_version'] != release['app_version']:
                    _fail('RECEIPT_VERSION_MISMATCH', '上报应用版本与关联发行记录不一致。')
                clean.update(reported_seq=release['label'], reported_app_version=release['app_version'])
            if not clean['reported_seq'] or not clean['reported_app_version']:
                _fail('RECEIPT_VERSION_REQUIRED', '请明确填写客户seq和应用SemVer，或选择客户发行记录。')
            at = time.time()
            item = {**clean, 'id': 'REC_' + uuid.uuid4().hex, 'source': 'operator_record',
                    'verification': 'UNVERIFIED', 'status': 'RECORDED_UNVERIFIED', 'created_at': at}
            return self._commit(rid, digest, 'receipts', item)
