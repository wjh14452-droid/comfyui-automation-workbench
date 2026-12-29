"""R52 non-text workbench domains.

Media execution uses the R52 canonical worker; legacy stores are never connected.
Text jobs remain owned by the core Engine.
"""
from __future__ import annotations

import base64
import hashlib
import io
import ipaddress
import json
import os
import re
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Body, HTTPException, Query, Request

from . import text_provider_identity as identity_contract

MAX_SKILL_BYTES = 5 * 1024 * 1024
MAX_ZIP_FILES = 64
MAX_ZIP_EXPANDED = 5 * 1024 * 1024
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
RESERVED = {"assets", "asset_image", "storyboard", "video", "voice", "image"}


def _err(status: int, code: str, message: str, details: Any = None):
    body = {"error": {"code": code, "message": message}}
    if details is not None:
        body["error"]["details"] = details
    raise HTTPException(status_code=status, detail=body["error"])


def _safe_id(value: str) -> str:
    if not SAFE_ID.fullmatch(value):
        _err(400, "INVALID_ID", "Invalid identifier")
    return value


def _revision(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        _err(422, "INVALID_REVISION", "expected_revision must be a non-negative integer")
    return value


def _valid_base_url(value):
    if not value: return True
    try:
        parsed = urlsplit(value)
        if not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
            return False
        _ = parsed.port
        if parsed.scheme == "https": return True
        if parsed.scheme != "http": return False
        if parsed.hostname.lower() == "localhost": return True
        return ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        return False


def _profile_public(profile: dict) -> dict:
    return {
        "name": profile.get("name", ""),
        "base_url": profile.get("base_url", ""),
        "model": profile.get("model", ""),
        "config_revision": int(profile.get("config_revision", 0)),
        "api_key_configured": bool(profile.get("api_key_configured", False)),
        "api_key_masked": "••••••••" if profile.get("api_key_configured") else "",
    }


def _windows_protect(value: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Credential protection is unavailable on this platform")
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    crypt = ctypes.windll.crypt32
    kernel = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(value)
    src = DATA_BLOB(len(value), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    dst = DATA_BLOB()
    if not crypt.CryptProtectData(ctypes.byref(src), "R52 workbench credential", None, None, None, 0, ctypes.byref(dst)):
        raise OSError("Credential protection failed")
    try:
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        kernel.LocalFree(dst.pbData)


def _windows_unprotect(value: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Credential protection is unavailable on this platform")
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    crypt = ctypes.windll.crypt32
    kernel = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(value)
    src = DATA_BLOB(len(value), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    dst = DATA_BLOB()
    if not crypt.CryptUnprotectData(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(dst)):
        raise OSError("Credential decryption failed")
    try:
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        kernel.LocalFree(dst.pbData)


class DomainService:
    """R52 domain adapters over the canonical Engine Store.

    The Store lock is the transaction boundary. All workbench metadata is
    isolated under state['workbench']; project/job core records are read only.
    """

    def __init__(self, engine):
        self.engine = engine
        self.store = engine.store
        self.data_dir = Path(getattr(self.store, "data_dir", getattr(engine, "data_dir", ".")))
        self.domain_dir = self.data_dir / "workbench"
        self.skills_dir = self.domain_dir / "skills"
        self.credentials_dir = self.domain_dir / "credentials"
        self.domain_dir.mkdir(parents=True, exist_ok=True)
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self.credentials_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_state()
        if hasattr(self.store,'_connect'):
            from .text_interfaces import TextInterfaceService
            self.text_interfaces=TextInterfaceService(self)
        binder = getattr(engine, "bind_profile_loaders", None)
        if binder:
            binder(self.public_profile, self.load_provider_configuration)
        identity_binder=getattr(engine,'bind_provider_identity_matcher',None)
        if identity_binder:identity_binder(self.provider_identity_matches)
        skill_binder = getattr(engine, "bind_skill_loader", None)
        if skill_binder:
            skill_binder(self.frozen_skill_for_new_job)

    def _ensure_state(self):
        with (self.store.project_write(None) if hasattr(self.store,'project_write') else self.store.lock):
            wb = self.store.state.setdefault("workbench", {})
            wb.setdefault("revision", 0)
            wb.setdefault("settings", {"name": "", "base_url": "", "model": "", "config_revision": 0, "api_key_configured": False})
            wb.setdefault("skills", {})
            wb.setdefault("active_skills", {"assets": "builtin_assets", "asset_image": "builtin_asset_image", "storyboard": "builtin_storyboard"})
            if "active_skill_id" in wb and "active_skills" not in wb:
                wb["active_skills"] = {"assets": "builtin_assets", "asset_image": "builtin_asset_image", "storyboard": "builtin_storyboard"}
            wb.setdefault("update", {"available": False, "status": "reserved"})
            self.store.save()

    def _snapshot(self):
        if hasattr(self.store,'read_context') and not getattr(self.store.lock.local,'depth',0):
            with self.store.read_context():
                row=self.store.connection.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()
                return json.loads(row['value']) if row else {}
        with self.store.lock:
            return json.loads(json.dumps(self.store.state.get("workbench", {})))

    def _credential_path(self, credential_ref):
        if not isinstance(credential_ref, str) or not SAFE_ID.fullmatch(credential_ref):
            return None
        return self.credentials_dir / (credential_ref + ".dpapi")

    def _has_credential(self, settings):
        path = self._credential_path(settings.get("credential_ref"))
        return bool(settings.get("api_key_configured") and path and path.is_file())

    def _mutate(self, expected_revision: int | None, fn):
        with self.store.lock:
            wb = self.store.state.setdefault("workbench", {})
            wb.setdefault("revision", 0)
            if expected_revision is not None and _revision(expected_revision) != int(wb["revision"]):
                _err(409, "REVISION_CONFLICT", "Workbench state changed", {"current_revision": wb["revision"]})
            result = fn(wb)
            wb["revision"] += 1
            self.store.save()
            return result, wb["revision"]

    def public_profile(self):
        if hasattr(self,'text_interfaces'):
            if getattr(getattr(self.engine,'provider',None),'execution_policy',None)=='managed':return self.text_interfaces.enqueue_profile()
            with self.store.lock:
                has_items=any(not p.get('deleted') for p in self.text_interfaces._registry()['items'].values())
            if has_items:return self.text_interfaces.active_profile()
        settings = self._snapshot().get("settings", {})
        configured = bool(self._has_credential(settings) and settings.get("base_url") and settings.get("model"))
        return {**identity_contract.advertised(identity_contract.from_legacy_settings(settings),configured),
            'mode':'real' if configured else 'unconfigured'}

    def provider_identity_matches(self,frozen,current):
        """Compare two frozen text identities from configuration metadata only."""
        wb=self._snapshot()
        if hasattr(self,'text_interfaces'):
            p=(wb.get('text_interfaces') or {}).get('items',{}).get(current.get('profile_id'))
        else:
            p=identity_contract.from_legacy_settings(wb.get('settings',{}))
        return bool(p and not p.get('deleted') and self._has_credential(p)
            and identity_contract.matching_version(p,current)=='current'
            and identity_contract.matching_version(p,frozen))

    def load_provider_configuration(self, frozen_identity: dict | None = None) -> dict:
        """Return current secret only to the in-process provider adapter.

        A frozen job identity is validated before returning credentials, so a
        settings edit can never silently retarget an already queued task.
        """
        # Keep the Store transaction open through DPAPI unprotect. Otherwise a
        # concurrent settings PATCH could replace the credential between the
        # identity check and the secret read.
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        # This transaction loads workbench metadata only and holds the same
        # writer barrier across identity validation and credential reading.
        with (self.store.project_write(None) if scoped else self.store.lock):
            if hasattr(self,'text_interfaces'):
                return self.text_interfaces.load_configuration(frozen_identity)
            return self._load_provider_configuration_locked(frozen_identity)

    def _load_provider_configuration_locked(self, frozen_identity):
        root_state = self.store.state
        wb = root_state.get("workbench", {})
        settings = wb.get("settings", {})
        profile=identity_contract.from_legacy_settings(settings)
        configured=bool(self._has_credential(settings) and settings.get('base_url') and settings.get('model'))
        ident=identity_contract.advertised(profile,configured)
        credential_path = self._credential_path(settings.get("credential_ref"))
        if not configured:return {**ident,'mode':'unconfigured','api_key':''}
        version=identity_contract.matching_version(profile,frozen_identity)
        if not version:
            return {**ident,'mode':'unconfigured','configured':False,'configuration_mismatch':True,'api_key':''}
        ident=identity_contract.execution_identity(profile,ident,frozen_identity,version)
        raw = _windows_unprotect(credential_path.read_bytes()).decode("utf-8")
        return {"mode": "real", "configured": True, **ident, "api_key": raw}

    def bootstrap(self):
        from .build_info import BUILD_ID, RELEASE
        wb = self._snapshot()
        public = _profile_public(wb.get("settings", {}))
        provider = getattr(self.engine, "provider", None)
        provider_profile = {}
        profile_fn = getattr(provider, "profile", None)
        if callable(profile_fn):
            value = profile_fn()
            if isinstance(value, dict): provider_profile = value
        offline_fake = bool(provider_profile.get("offline_fake") or provider_profile.get("mode") == "fixture" or getattr(provider, "offline_fake", False) or getattr(provider, "is_fake", False))
        provider_configured = bool(self._has_credential(wb.get("settings", {})) and public["base_url"] and public["model"])
        provider_model = provider_profile.get("model") if offline_fake else None
        worker = self._worker_summary()
        runtime=wb.get('worker_runtime',{})
        worker['build_id']=runtime.get('build_id') if worker.get('available') and runtime.get('owner_id')==worker.get('owner_id') else None
        return {"version": "R52", "release": RELEASE, "build_id": BUILD_ID, "workspace_id": "r52", "revision": wb.get("revision", 0), "profile": {"configured": provider_configured or offline_fake, "model": provider_model or ("OFFLINE_FAKE_NO_NETWORK" if offline_fake else public["model"]), "offline_fake": offline_fake}, "capabilities": {"text_flow": True, "durable_worker": True, "storyboard_edit": True, "local_storyboard_recovery": True, "image_generation": hasattr(self.store,"_connect"), "image_approval": hasattr(self.store,"_connect"), "video_generation": hasattr(self.store,"_connect"), "episode_export": hasattr(self.store,"_connect"), "voice_generation": False, "canvas_execution": False, "update_install": False}, "worker": worker, "queue": self.queue_state(), "skills": self.list_skills()}

    def _worker_summary(self):
        status_fn = getattr(self.engine, "worker_status", None)
        if callable(status_fn):
            status = status_fn()
            if isinstance(status, dict):
                owner = status.get("owner") if isinstance(status.get("owner"), dict) else {}
                return {
                    "available": bool(status.get("available")),
                    "owner_id": status.get("owner_id", owner.get("owner_id")),
                    "heartbeat_at": status.get("heartbeat_at", owner.get("heartbeat")),
                    "pid": status.get("pid", owner.get("pid")),
                    "lease_until": status.get("lease_until", owner.get("lease_until")),
                }
        owner_fn = getattr(self.store, "owner", None)
        if not callable(owner_fn):
            return {"available": False, "owner_id": None, "heartbeat_at": None, "pid": None, "lease_until": None}
        owner = owner_fn()
        if not owner:
            return {"available": False, "owner_id": None, "heartbeat_at": None, "pid": None, "lease_until": None}
        lease_until = owner.get("lease_until")
        try:
            available = float(lease_until) > time.time()
        except (TypeError, ValueError):
            available = False
        heartbeat = owner.get("heartbeat")
        return {"available": available, "owner_id": owner.get("owner_id"), "heartbeat_at": heartbeat,
                "pid": owner.get("pid"), "lease_until": lease_until}

    def queue_state(self, project_id=None):
        fn = getattr(self.engine, "queue_state", None)
        if fn:
            result = fn(project_id)
            return self._queue_view(result, project_id)
        return {"available": False}

    @staticmethod
    def _queue_view(value, project_id=None):
        if not isinstance(value, dict) or type(value.get("paused")) is not bool:
            return {"available": False}
        scope_paused = value.get("scope_paused", value["paused"])
        effective_paused = value.get("effective_paused", value["paused"])
        global_paused = value.get("global_paused", False)
        if type(scope_paused) is not bool or type(effective_paused) is not bool or type(global_paused) is not bool:
            return {"available": False}
        view = {"available": True, "paused": scope_paused, "scope_paused": scope_paused,
                "effective_paused": effective_paused, "global_paused": global_paused,
                "queued": value.get("queued"), "running": value.get("running"), "scope": "project" if project_id else "workspace", "project_id": project_id}
        for field in ("worker_available","disconnected"):
            if field in value: view[field] = value[field]
        if isinstance(value.get("revision"), int): view["revision"] = value["revision"]
        return view

    def get_settings(self):
        wb = self._snapshot()
        return {"revision": wb["revision"], "profile": _profile_public(wb["settings"])}

    def patch_settings(self, body):
        if hasattr(self,'text_interfaces'):
            from .store import FlowError
            try:
                current=self.text_interfaces.list();result=self.text_interfaces.save(body,current['active_id'])
            except FlowError as exc:_err(exc.status,exc.code,exc.message,exc.details)
            return {'revision':result['revision'],'profile':self.get_settings()['profile']}
        expected = body.get("expected_revision")
        if expected is None:
            _err(422, "EXPECTED_REVISION_REQUIRED", "expected_revision is required")
        expected = _revision(expected)
        p = body.get("profile") or {}
        if not isinstance(p, dict):
            _err(422, "INVALID_SETTINGS", "profile must be an object")
        allowed = {"name", "base_url", "model", "api_key"}
        if set(p) - allowed:
            _err(422, "INVALID_SETTINGS", "Unsupported settings field")
        clean = {k: str(p.get(k, "")).strip() for k in ("name", "base_url", "model") if k in p}
        if any(not isinstance(p.get(k), str) for k in clean):
            _err(422, "INVALID_SETTINGS", "name, base_url and model must be text")
        key = p.get("api_key")
        if key is not None and not isinstance(key, str):
            _err(422, "INVALID_SETTINGS", "api_key must be text")
        if "base_url" in clean and not _valid_base_url(clean["base_url"]):
            _err(422, "INVALID_SETTINGS", "base_url must use HTTPS or loopback HTTP")
        protected = _windows_protect(key.encode()) if key else None
        credential_ref = f"cred_{uuid4().hex}" if protected else None
        if protected:
            # Credential files are immutable. A failed optimistic transaction
            # may leave an encrypted orphan, but cannot replace the credential
            # referenced by the currently committed profile.
            credential_path = self._credential_path(credential_ref)
            with credential_path.open("xb") as credential_file:
                credential_file.write(protected)
        def apply(wb):
            settings = wb.setdefault("settings", {})
            routing_changed=bool(key) or any(k in clean and clean[k]!=settings.get(k) for k in ('base_url','model'))
            if not routing_changed:
                legacy=identity_contract.from_legacy_settings(settings)
                identity_contract.freeze_legacy_alias(legacy)
                settings['legacy_queued_identity']=legacy['legacy_queued_identity']
            settings.update(clean)
            if key:
                settings["api_key_configured"] = True
                settings["credential_ref"] = credential_ref
            if routing_changed:
                settings["config_revision"] = int(settings.get("config_revision", 0)) + 1
                settings['legacy_queued_identity']=None
            return _profile_public(settings)
        with self.store.lock:
            wb = self.store.state.setdefault("workbench", {})
            wb.setdefault("revision", 0)
            if _revision(expected) != int(wb["revision"]):
                _err(409, "REVISION_CONFLICT", "Workbench state changed", {"current_revision": wb["revision"]})
            profile = apply(wb)
            wb["revision"] += 1
            rev = wb["revision"]
            self.store.save()
        return {"revision": rev, "profile": profile}

    def list_skills(self):
        wb = self._snapshot()
        active = wb.get("active_skills", {})
        out = [self._builtin_skill(stage, active.get(stage, f"builtin_{stage}") == f"builtin_{stage}") for stage in ("assets", "asset_image", "storyboard")]
        for sid, meta in wb.get("skills", {}).items():
            out.append({**meta, "id": sid, "builtin": False, "enabled": bool(meta.get("enabled"))})
        return out

    @staticmethod
    def _builtin_skill(stage, enabled=False):
        from .native import baseline_skill_text
        content = baseline_skill_text(stage)
        return {"id": f"builtin_{stage}", "stage": stage, "name": f"R52 文本基线：{stage}", "sha256": hashlib.sha256(content.encode()).hexdigest(), "size_bytes": len(content.encode()), "created_at": None, "enabled": enabled, "builtin": True, "read_only": True}

    def upload_skill(self, filename: str, data: bytes, stage="storyboard", expected_revision=None):
        if expected_revision is None:
            _err(422, "EXPECTED_REVISION_REQUIRED", "expected_revision is required")
        expected_revision = _revision(expected_revision)
        if not isinstance(filename, str) or not filename.strip():
            _err(422, "INVALID_FILENAME", "filename is required")
        if not isinstance(data, bytes):
            _err(422, "INVALID_CONTENT", "skill content must be bytes")
        if len(data) > MAX_SKILL_BYTES:
            _err(413, "SKILL_TOO_LARGE", "Skill upload exceeds size limit")
        suffix = Path(filename).suffix.lower()
        files = {}
        if suffix == ".zip":
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as zf:
                    all_infos = zf.infolist()
                    if len(all_infos) > MAX_ZIP_FILES:
                        _err(413, "SKILL_TOO_LARGE", "Too many files in skill archive")
                    infos = [i for i in all_infos if not i.is_dir()]
                    total = 0
                    for info in infos:
                        name = info.filename.replace("\\", "/")
                        path = PurePosixPath(name)
                        mode = (info.external_attr >> 16) & 0o170000
                        if path.is_absolute() or ".." in path.parts or mode == 0o120000 or ":" in name:
                            _err(422, "UNSAFE_ARCHIVE", "Unsafe path in skill archive")
                        total += info.file_size
                        if total > MAX_ZIP_EXPANDED:
                            _err(413, "SKILL_TOO_LARGE", "Expanded skill archive exceeds limit")
                        files[str(path)] = zf.read(info)
            except zipfile.BadZipFile:
                _err(422, "INVALID_ARCHIVE", "Invalid ZIP archive")
        elif suffix in (".txt", ".md", ".json"):
            files[Path(filename).name] = data
        else:
            _err(422, "UNSUPPORTED_SKILL_TYPE", "Only TXT, MD, JSON and ZIP are supported")
        if not files or any(Path(n).suffix.lower() not in (".txt", ".md", ".json") for n in files):
            _err(422, "UNSUPPORTED_SKILL_TYPE", "Skill archive may contain only TXT, MD and JSON")
        if suffix == ".zip" and not any(Path(name).name.lower() == "skill.md" for name in files):
            _err(422, "INVALID_SKILL_ARCHIVE", "ZIP skill must contain SKILL.md")
        try:
            for content in files.values():
                content.decode("utf-8")
        except UnicodeDecodeError:
            _err(422, "INVALID_ENCODING", "Skill content must be UTF-8")
        sid = "skill_" + uuid4().hex[:16]
        folder = self.skills_dir / sid
        folder.mkdir(parents=True, exist_ok=False)
        for name, content in files.items():
            target = (folder / name).resolve()
            if self.skills_dir.resolve() not in target.parents:
                _err(422, "UNSAFE_ARCHIVE", "Unsafe archive path")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        if stage not in ("assets", "asset_image", "storyboard"):
            _err(422, "INVALID_STAGE", "Unknown skill stage")
        meta = {"name": Path(filename).stem, "stage": stage, "files": sorted(files), "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data), "created_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(), "enabled": False}
        def apply(wb):
            wb.setdefault("skills", {})[sid] = meta
            return sid
        try:
            _, revision = self._mutate(expected_revision, apply)
        except Exception:
            import shutil
            shutil.rmtree(folder, ignore_errors=True)
            raise
        item = {**meta, "id": sid, "builtin": False}
        return {"revision": revision, "item": item, "items": self.list_skills()}

    def activate_skill(self, skill_id: str, body):
        if body.get("expected_revision") is None:
            _err(422, "EXPECTED_REVISION_REQUIRED", "expected_revision is required")
        _revision(body["expected_revision"])
        skill_id = _safe_id(skill_id)
        builtin_stage = {"builtin_assets": "assets", "builtin_asset_image": "asset_image", "builtin_storyboard": "storyboard"}
        if skill_id not in builtin_stage and skill_id not in self._snapshot().get("skills", {}):
            _err(404, "SKILL_NOT_FOUND", "Skill not found")
        meta = self._snapshot().get("skills", {}).get(skill_id)
        stage = builtin_stage.get(skill_id) or meta.get("stage")
        def apply(wb):
            wb.setdefault("active_skills", {})[stage] = skill_id
            for sid, row in wb.get("skills", {}).items():
                if row.get("stage") == stage: row["enabled"] = sid == skill_id
        _, rev = self._mutate(body.get("expected_revision"), apply)
        return {"revision": rev, "items": self.list_skills()}

    def skill_content(self, skill_id):
        skill_id = _safe_id(skill_id)
        if skill_id in ("builtin_assets", "builtin_asset_image", "builtin_storyboard"):
            item = next(x for x in self.list_skills() if x["id"] == skill_id)
            return {"item": item, "content": self._builtin_content(item["stage"])}
        meta = self._snapshot().get("skills", {}).get(skill_id)
        if not meta:
            _err(404, "SKILL_NOT_FOUND", "Skill not found")
        files = {}
        for name in meta["files"]:
            files[name] = (self.skills_dir / skill_id / name).read_text("utf-8")
        return {"item": {"id": skill_id, **meta, "builtin": False}, "content": "\n\n".join(f"--- {name} ---\n{text}" for name, text in files.items())}

    @staticmethod
    def _builtin_content(stage):
        from .native import baseline_skill_text
        return baseline_skill_text(stage)

    def frozen_skill_for_new_job(self, stage: str):
        """Core may snapshot this at enqueue time; existing job inputs never change."""
        if stage in ("plan", "plan_rel_batch"):
            return self._builtin_skill(stage, True) | {"content": ""}
        stage_map = {"plan_catalog": "assets", "asset_prompts": "asset_image"}
        stage = stage_map.get(stage, stage)
        if stage not in ("assets", "asset_image", "storyboard"):
            return {"id": "builtin_text", "stage": stage, "content": "", "sha256": hashlib.sha256(b"").hexdigest(), "builtin": True}
        wb = self._snapshot()
        sid = wb.get("active_skills", {}).get(stage, f"builtin_{stage}")
        meta = wb.get("skills", {}).get(sid)
        if meta and meta.get('stage') == stage:
            contents = [(self.skills_dir / sid / n).read_text("utf-8") for n in meta["files"]]
            content = "\n\n".join(contents)
            return {"id": sid, "stage": stage, "content": content, "sha256": hashlib.sha256(content.encode()).hexdigest(), "builtin": False}
        baseline = self._builtin_content(stage)
        # Native core requests already contain these built-in rules. Return the
        # identity/hash for provenance without appending a second copy to prompts.
        return {"id": f"builtin_{stage}", "stage": stage, "content": "", "sha256": hashlib.sha256(baseline.encode()).hexdigest(), "builtin": True}

    def list_jobs(self, page=1, page_size=25, status=None, kind=None, search=None, project_id=None):
        if hasattr(self.store, 'read_context') and not getattr(self.store.lock.local,'depth',0):
            return self._list_jobs_sql(page,page_size,status,kind,project_id,search)
        with self.store.lock:
            raw = self.store.state.get("jobs", {})
            jobs = json.loads(json.dumps(list(raw.values()) if isinstance(raw, dict) else list(raw)))
        if project_id:
            project_id = _safe_id(project_id)
            jobs = [j for j in jobs if j.get("project_id") == project_id]
        scoped_jobs = jobs
        all_jobs = scoped_jobs
        from .job_recovery import recovered
        recovered_jobs = recovered(scoped_jobs) if not status else {}
        if recovered_jobs:
            jobs = [j for j in jobs if j['id'] not in recovered_jobs]
        if status:
            jobs = [j for j in jobs if j.get("status") == status]
        if kind:
            jobs = [j for j in jobs if j.get("kind") == kind]
        if search:
            q = search.casefold()
            jobs = [j for j in jobs if q in json.dumps(self._job_list_item(j), ensure_ascii=False).casefold()]
        jobs.sort(key=lambda j: (j.get("created_at", ""), j.get("id", "")), reverse=True)
        total = len(jobs)
        start = (page - 1) * page_size
        stats = {"total": len(all_jobs), "queued": 0, "running": 0, "succeeded": 0, "failed": 0, "unknown": 0, "cancelled": 0}
        for row in all_jobs:
            status_key = str(row.get("status", "")).lower()
            if status_key in stats and status_key != "total": stats[status_key] += 1
            elif status_key in ("needs_user_action", "interrupted"): stats["unknown"] += 1
        with self.store.lock:
            present=getattr(self.engine,'_public_job',lambda j:j)
            items=[self._job_list_item(present(j)) for j in jobs[start:start + page_size]]
        summary=self.queue_state(project_id)
        if summary.get('running') is not None: stats.update(running=summary['running'],disconnected=summary.get('disconnected',0))
        return {"items": items, "page": page, "page_size": page_size, "total": total, "pages": max(1, (total + page_size - 1) // page_size), "scope": "project" if project_id else "workspace", "project_id": project_id, "stats": stats, "queue": summary}

    def _list_jobs_sql(self,page,page_size,status,kind,project_id,search=None):
        if project_id:project_id=_safe_id(project_id)
        with self.store.read_context():
            db=self.store.connection;scope=' WHERE project_id=?' if project_id else '';scope_args=[project_id] if project_id else []
            counts={r['status']:r['n'] for r in db.execute('SELECT status,COUNT(*) n FROM jobs'+scope+' GROUP BY status',scope_args)}
            stats={'total':sum(counts.values()),'queued':counts.get('QUEUED',0),'running':counts.get('RUNNING',0),'succeeded':counts.get('SUCCEEDED',0),'failed':counts.get('FAILED',0),'unknown':sum(counts.get(k,0) for k in ('UNKNOWN','NEEDS_USER_ACTION','INTERRUPTED')),'cancelled':counts.get('CANCELLED',0)}
            where=[];args=[]
            if project_id:where.append('j.project_id=?');args.append(project_id)
            if status:where.append('j.status=?');args.append(status)
            if kind:where.append('j.kind=?');args.append(kind)
            if not status:
                from .job_recovery import recovered_sql
                recovered_ids = list(recovered_sql(db,project_id))
                if recovered_ids:
                    where.append('j.id NOT IN (SELECT value FROM json_each(?))');args.append(json.dumps(recovered_ids))
            if search:
                search_term=search.casefold()
                keys=('document','status','owner_id','lease_until','raw_available','send_state','provider_dispatch_count','physical_dispatch_count','fixture_dispatch_count','ledger_usage','usage_known','cost','cost_known','progress_job_id','progress_chars','progress_last_content_at','progress_started_at')
                def matches(*values):
                    job=self.store.decode_job(dict(zip(keys,values)))
                    return int(search_term in json.dumps(self._job_list_item(job),ensure_ascii=False).casefold())
                db.create_function('r52_job_matches',len(keys),matches)
                where.append('r52_job_matches(s.document,j.status,j.owner_id,j.lease_until,j.raw_available,d.state,l.provider_dispatch_count,l.physical_dispatch_count,l.fixture_dispatch_count,l.usage,l.usage_known,l.cost,l.cost_known,sp.job_id,sp.chars,sp.last_content_at,sp.started_at)=1')
            clause=' WHERE '+' AND '.join(where) if where else ''
            joins=' FROM jobs j JOIN job_search_projection s ON s.job_id=j.id LEFT JOIN dispatches d ON d.job_id=j.id LEFT JOIN usage_ledger l ON l.job_id=j.id LEFT JOIN job_stream_progress sp ON sp.job_id=j.id' if search else ' FROM jobs j'
            total=db.execute('SELECT COUNT(*)'+joins+clause,args).fetchone()[0]
            query=self.store.JOB_DETAIL_SUMMARY_SELECT+(' JOIN job_search_projection s ON s.job_id=j.id' if search else '')+clause
            rows=db.execute(query+" ORDER BY json_extract(j.document,'$.created_at') DESC,j.id DESC LIMIT ? OFFSET ?",args+[page_size,(page-1)*page_size])
            present=getattr(self.engine,'_public_job',lambda j:j)
            items=[];loaded=set()
            for row in rows:
                job=self.store.decode_job(row);pid=job['project_id']
                # Only text receipts can require the full project for repair or editing.
                # A page of video/image tasks only needs the task summaries.
                if pid not in loaded and not job['kind'].startswith('media_'):
                    project=db.execute('SELECT document FROM projects WHERE id=?',(pid,)).fetchone()
                    if project:self.store.state['projects'][pid]=json.loads(project['document'])
                    loaded.add(pid)
                items.append(self._job_list_item(present(job)))
            record=db.execute("SELECT value FROM meta WHERE key='controls'").fetchone();controls=json.loads(record['value']) if record else {}
            from .queue_controls import view as queue_view
            queue=self._queue_view(queue_view(db,controls,project_id,counts=counts),project_id)
            stats['running']=queue['running']
            stats['disconnected']=queue['disconnected']
            return {'items':items,'page':page,'page_size':page_size,'total':total,'pages':max(1,(total+page_size-1)//page_size),'scope':'project' if project_id else 'workspace','project_id':project_id,'stats':stats,'queue':queue}

    @classmethod
    def _job_list_item(cls, job):
        fields = ("stream_progress", "id", "project_id", "kind", "episode_id", "asset_ids", "asset_id", "segment_id", "provider_request_id", "media_mode", "provider_mode", "source_job_id", "auto_repair_of_job_id", "handling", "request_id", "status", "stage", "error", "created_at", "started_at", "finished_at", "base_version", "dispatch_count", "provider_dispatch_count", "physical_dispatch_count", "fixture_dispatch_count", "usage", "usage_known", "cost", "cost_known", "raw_available", "published", "owner_id", "lease_until", "send_state", "outcome")
        return cls._job_public({key: job[key] for key in (*fields, 'reassemblable','worker_disconnected','upstream_cancel_supported') if key in job})

    @staticmethod
    def _job_public(job):
        # Never expose provider credentials or private configuration.
        forbidden = {"api_key", "apikey", "credential", "credential_ref", "credentials_ref", "secret", "secret_ref", "provider_config", "encrypted_credential", "credential_path", "access_token", "password"}
        def clean(value):
            if isinstance(value, dict): return {k: clean(v) for k, v in value.items() if str(k).lower() not in forbidden}
            if isinstance(value, list): return [clean(v) for v in value]
            return value
        return clean(job)

    def get_job(self, job_id, summary=False):
        job_id = _safe_id(job_id)
        getter = getattr(self.engine, "get_job", None)
        if getter:
            try:
                result = getter(job_id, not summary)
                if result: return self._job_public(result)
            except (TypeError, KeyError): pass
        with self.store.lock:
            jobs = json.loads(json.dumps(self.store.state.get("jobs", {})))
        job = jobs.get(job_id) if isinstance(jobs, dict) else next((x for x in jobs if x.get("id") == job_id), None)
        if not job:
            _err(404, "JOB_NOT_FOUND", "Job not found")
        if summary: return {"job": self._job_list_item(job)}
        return {"job": self._job_public(job), "raw": job.get("raw"), "technical": job.get("technical"), "artifacts": job.get("artifacts", []), "evidence": job.get("evidence")}

    def set_paused(self, project_id, paused, body):
        if project_id is not None: project_id = _safe_id(project_id)
        scoped_control = getattr(self.engine, "set_project_paused", None)
        fn = getattr(self.engine, "pause_queue" if paused else "resume_queue", None)
        if scoped_control or fn:
            result = scoped_control(project_id, paused, expected_revision=body.get("expected_revision")) if scoped_control else fn(project_id)
            queue_result = result.get("queue", result) if isinstance(result, dict) else None
            queue = self._queue_view(queue_result, project_id) if queue_result is not None else self.queue_state(project_id)
            if not queue.get("available") or queue.get("scope_paused", queue.get("paused")) is not paused:
                _err(503, "CONTROL_NOT_CONFIRMED", "Queue state could not be confirmed")
            return {"queue": queue, "message": result.get("message", "Queue control persisted") if isinstance(result, dict) else "Queue state confirmed"}
        fn = getattr(self.engine, "set_project_paused", None) if project_id is not None else None
        if not fn:
            _err(501, "CONTROL_UNAVAILABLE", "Core worker controls are unavailable")
        result = fn(project_id, paused, expected_revision=body.get("expected_revision"))
        queue_result = result.get("queue", result) if isinstance(result, dict) else None
        queue = self._queue_view(queue_result, project_id) if queue_result is not None else self.queue_state(project_id)
        if not queue.get("available") or queue.get("scope_paused", queue.get("paused")) is not paused:
            _err(503, "CONTROL_NOT_CONFIRMED", "Queue state could not be confirmed")
        return {"queue": queue, "message": result.get("message", "Queue control persisted") if isinstance(result, dict) else "Queue state confirmed"}

    def cancel_queued(self, job_id):
        job_id = _safe_id(job_id)
        fn = getattr(self.engine, "cancel_job", None)
        if not fn:
            _err(501, "CONTROL_UNAVAILABLE", "Core worker controls are unavailable")
        try:
            result = fn(job_id)
        except ValueError as exc:
            if "DISPATCH" in str(exc).upper() or "RUNNING" in str(exc).upper():
                _err(409, "JOB_ALREADY_DISPATCHED", "Task has already started; its request cannot be cancelled")
            raise
        if not isinstance(result, dict):
            detail = self.get_job(job_id)
            job = detail.get("job", {})
            if job.get("status") != "CANCELLED":
                _err(503, "CONTROL_NOT_CONFIRMED", "Cancellation was not confirmed")
            return {"job": job, "message": "Queued task cancelled"}
        job = result.get("job", result)
        if not isinstance(job, dict) or job.get("status") != "CANCELLED":
            _err(503, "CONTROL_NOT_CONFIRMED", "Cancellation was not confirmed")
        return {"job": self._job_public(job), "message": "Queued task cancelled"}


def create_router(service, *, subtitle_service=None) -> APIRouter:
    router = APIRouter()
    from .text_interfaces import add_routes
    if hasattr(service,'text_interfaces'):add_routes(router,service.text_interfaces)
    from .release_catalog import ReleaseCatalog
    catalog=ReleaseCatalog(service)
    from .update_service import add_routes as add_update_routes
    add_update_routes(router,service.store)
    if hasattr(service.engine.store,'_connect'):
        from .media_routes import add_routes as add_media_routes
        add_media_routes(router,service.engine,subtitle_service=subtitle_service)
        from .auto_workflow import AutoWorkflow
        auto = AutoWorkflow(service.engine)

        @router.post('/auto-flow/projects/{pid}/start')
        def auto_start(pid: str, body: dict = Body(...)):
            return auto.start(pid, body.get('expected_version'),production_entry=True,
                              catalog_two_batches=body.get('catalog_two_batches',False),
                              langgraph_enabled=body.get('langgraph_enabled',False))

        @router.get('/auto-flow/{flow_id}')
        def auto_get(flow_id: str):
            return auto.get(flow_id)

        @router.get('/auto-flow/projects/{pid}/current')
        def auto_current(pid: str):
            return auto.for_project(pid)

        @router.post('/auto-flow/{flow_id}/expansion-retries')
        def grant_expansion_retries(flow_id: str, body: dict = Body(...)):
            return auto.grant_expansion_retries(flow_id,body)

        @router.post('/auto-flow/{flow_id}/resume')
        def auto_resume(flow_id: str, body: dict = Body(...)):
            return auto.resume(flow_id, body.get('expected_version'), body.get('retry_failed', False),
                               body.get('retry_unknown_job_id') if body.get('accept_duplicate_charge') is True else None,
                               body.get('relationship_batch_size'),body.get('catalog_costume_continuity'),body.get('stop_after_plan',False))

        @router.post('/auto-flow/{flow_id}/restart-draft')
        def auto_restart_draft(flow_id: str, body: dict = Body(...)):
            return auto.restart_draft(flow_id, body.get('expected_version'))

        @router.post('/auto-flow/{flow_id}/restart-plan-batched')
        def auto_restart_plan_batched(flow_id: str, body: dict = Body(...)):
            return auto.restart_plan_batched(flow_id, body.get('expected_version'),body.get('relationship_batch_size',20),
                body.get('discard_staging',False),body.get('catalog_batch_size'),catalog_two_batches=body.get('catalog_two_batches',False),
                retry_unknown_job_id=body.get('retry_unknown_job_id'),accept_duplicate_charge=body.get('accept_duplicate_charge',False))

        @router.post('/auto-flow/{flow_id}/regenerate-catalog')
        def auto_regenerate_catalog(flow_id: str, body: dict = Body(...)):
            return auto.regenerate_catalog_from_checkpoint(flow_id,body.get('expected_version'),body.get('source_job_id'))

        @router.post('/auto-flow/{flow_id}/reconcile-catalog')
        def auto_reconcile_catalog(flow_id: str, body: dict = Body(...)):
            return auto.reconcile_staged_catalog(flow_id,body.get('expected_version'),body.get('retry_unknown_job_id'),body.get('accept_duplicate_charge',False))

        @router.post('/auto-flow/{flow_id}/enrich-chibi')
        def auto_enrich_chibi(flow_id: str, body: dict = Body(...)):
            from .catalog_enrichment import start
            return start(auto,flow_id,body.get('expected_version'),body.get('episode_ids'))

    @router.get('/release-catalog')
    def release_catalog():return catalog.list()

    @router.post('/release-catalog/releases')
    def release_save(body:dict=Body(...)):return catalog.save_release(body)

    @router.post('/release-catalog/customers')
    def customer_save(body:dict=Body(...)):return catalog.save_customer(body)

    @router.post('/release-catalog/receipts')
    def receipt_save(body:dict=Body(...)):return catalog.record_receipt(body)

    @router.get("/bootstrap")
    def bootstrap():
        return service.bootstrap()

    @router.get("/settings")
    def get_settings():
        return service.get_settings()

    @router.patch("/settings")
    def patch_settings(body: dict = Body(...)):
        return service.patch_settings(body)

    @router.get("/skills")
    def get_skills():
        return {"items": service.list_skills(), "revision": service._snapshot().get("revision", 0)}

    @router.post("/skills")
    async def post_skill(request: Request):
        body = await request.json()
        try: data = base64.b64decode(body.get("content_base64", ""), validate=True)
        except Exception: _err(422, "INVALID_CONTENT", "content_base64 must be valid base64")
        return service.upload_skill(body.get("filename"), data, body.get("stage", "storyboard"), body.get("expected_revision"))

    @router.post("/skills/{skill_id}/activate")
    def activate_skill(skill_id: str, body: dict = Body(default={} )):
        return service.activate_skill(skill_id, body)

    @router.get("/skills/{skill_id}/content")
    def skill_content(skill_id: str):
        return service.skill_content(skill_id)

    @router.get("/jobs")
    def jobs(project_id: str | None = None, page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100), status: str | None = None, kind: str | None = None, search: str | None = None):
        return service.list_jobs(page, page_size, status, kind, search, project_id)

    @router.get("/jobs/{job_id}")
    def job_detail(job_id: str, summary: bool = False):
        return service.get_job(job_id, summary=summary)

    @router.get("/diagnostics/queue")
    def diagnostics_queue(project_id: str | None = None):
        from .queue_diagnostics import inspect_queue
        return inspect_queue(service.engine, _safe_id(project_id) if project_id else None)

    @router.get("/queue")
    def queue_state(project_id: str | None = None):
        if project_id: project_id = _safe_id(project_id)
        return {"queue": service.queue_state(project_id)}

    @router.post("/queue/pause")
    def pause(body: dict = Body(default={} )):
        return service.set_paused(body.get("project_id"), True, body)

    @router.post("/queue/resume")
    def resume(body: dict = Body(default={} )):
        return service.set_paused(body.get("project_id"), False, body)

    @router.post("/jobs/{job_id}/cancel")
    def cancel(job_id: str):
        return service.cancel_queued(job_id)

    @router.get("/videos")
    def videos(project_id: str | None = None):
        if project_id: _safe_id(project_id)
        return {"items": [], "capability": False, "status": "FEATURE_RESERVED", "next_step": "Media integration required"}

    @router.get("/canvases")
    def canvases():
        return {"items": [], "capability": False, "status": "FEATURE_RESERVED", "next_step": "Canvas execution not implemented"}

    @router.api_route("/{reserved_path:path}", methods=["POST", "PUT", "PATCH", "DELETE"])
    def reserved(reserved_path: str):
        _err(501, "FEATURE_RESERVED", "This media or legacy operation is reserved")

    return router


def create_workbench_router(engine) -> APIRouter:
    return create_router(DomainService(engine))
