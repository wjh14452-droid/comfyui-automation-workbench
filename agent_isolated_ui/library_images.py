"""Read the selected images and identities of the local asset library."""
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path


import os
SOURCE_PROJECT_ID = os.environ.get("R52_AGENT_SOURCE_PROJECT", "")
if __package__:
    from .isolated_paths import FORMAL_CONFIG as SOURCE_ROOT, ROOT as NATIVE_ROOT
else:
    from isolated_paths import FORMAL_CONFIG as SOURCE_ROOT, ROOT as NATIVE_ROOT


def _snapshot():
    database = SOURCE_ROOT / "r52.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        row = conn.execute(
            """SELECT version,json_extract(document,'$.id'),json_extract(document,'$.name'),
                   json_extract(document,'$.deleted_at'),json_extract(document,'$.assets'),
                   json_extract(document,'$.visual_style'),json_extract(document,'$.visual_style_revision')
               FROM projects WHERE id=?""", (SOURCE_PROJECT_ID,)).fetchone()
        if not row or row[1] != SOURCE_PROJECT_ID or row[3]:
            raise ValueError("本地来源资产库不可读取")
        media = conn.execute(
            "SELECT json_extract(value,?) FROM meta WHERE key='workbench'",
            (f"$.media.projects.{SOURCE_PROJECT_ID}.assets",)).fetchone()
    project = {"id": row[1], "name": row[2], "version": row[0], "assets": json.loads(row[4] or "[]")}
    if row[5] is not None:
        project["visual_style"] = json.loads(row[5]) if str(row[5]).startswith("{") else row[5]
    if row[6] is not None:
        project["visual_style_revision"] = row[6]
    return project, json.loads(media[0]) if media and media[0] else {}


def _file(relative_path):
    if not isinstance(relative_path, str) or "\\" in relative_path or ":" in relative_path:
        return None
    parts = relative_path.split("/")
    if len(parts) < 2 or parts[0] != "media" or any(part in ("", ".", "..") for part in parts):
        return None
    base = SOURCE_ROOT.resolve()
    path = base.joinpath(*parts)
    try:
        for item in (path, *path.parents):
            if item == base:
                break
            if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
                return None
        return path if path.is_file() and path.resolve().is_relative_to(base / "media") else None
    except (OSError, ValueError):
        return None


def _native_manual_input(project, asset_id):
    if str(NATIVE_ROOT) not in sys.path:
        sys.path.insert(0, str(NATIVE_ROOT))
    from backend.media import MediaService
    from backend.store import FlowError
    try:
        return MediaService._manual_image_input(None, project, asset_id)
    except FlowError:
        return None


def _selected_image(project, asset_id, record, *, verify_sha256):
    selected_id = record.get("selected_candidate_id")
    if not selected_id:
        return None
    candidate = next((row for row in record.get("candidates", ()) if row.get("id") == selected_id), None)
    if candidate is None:
        return None
    path = _file(candidate.get("relative_path"))
    manual = candidate.get("fingerprint_kind") == "manual_asset_v1"
    expected_input = _native_manual_input(project, asset_id) if manual else None
    file_verified = None
    if verify_sha256:
        file_verified = False
        if path is not None and candidate.get("sha256"):
            try:
                with path.open("rb") as stream:
                    file_verified = hashlib.file_digest(stream, "sha256").hexdigest() == candidate["sha256"]
            except OSError:
                pass
    return {
        "id": selected_id,
        "candidate_id": selected_id,
        "asset_id": candidate.get("asset_id"),
        "status": candidate.get("status"),
        "source": candidate.get("source"),
        "provider_mode": candidate.get("provider_mode"),
        "fingerprint_kind": candidate.get("fingerprint_kind"),
        "relative_path": candidate.get("relative_path") if path is not None else None,
        "sha256": candidate.get("sha256"),
        "file_exists": path is not None,
        "sha256_verified": file_verified,
        "native_input_current": bool(expected_input and candidate.get("input_sha256") == expected_input) if manual else None,
    }


def _asset_row(project, asset, by_id, records, *, verify_sha256=False):
    asset_id = asset["asset_id"]
    record = records.get(asset_id) or {}
    image = _selected_image(project, asset_id, record, verify_sha256=verify_sha256)
    parent_id = asset.get("parent_asset_id")
    parent = by_id.get(parent_id) or {}
    definition = asset.get("definition") or {}
    if isinstance(definition, str):
        try:
            definition = json.loads(definition)
        except json.JSONDecodeError:
            definition = {}
    if not isinstance(definition, dict):
        definition = {}
    aliases = definition.get("aliases") or []
    if not isinstance(aliases, list):
        aliases = []
    return {
        "asset_id": asset_id, "name": asset.get("name"), "asset_type": asset.get("asset_type"),
        "parent_asset_id": parent_id, "parent_name": parent.get("name"),
        "source_name": definition.get("source_name"),
        "aliases": [item for item in aliases if isinstance(item, str)],
        "description": asset.get("description"), "definition_status": asset.get("definition_status"),
        "selected_candidate_id": record.get("selected_candidate_id"), "selected_image": image,
        "selectable": bool(image and image["asset_id"] == asset_id and image["status"] == "APPROVED"
                           and image["provider_mode"] == "real" and image["file_exists"]
                           and image["native_input_current"] and image["sha256_verified"] is not False),
    }


def resolve_assets(asset_ids, *, verify_sha256=False):
    """Resolve exact formal asset IDs to selected image evidence. Unknown IDs are absent."""
    if not isinstance(asset_ids, (list, tuple)) or any(not isinstance(aid, str) for aid in asset_ids):
        raise ValueError("请提供资产编号列表")
    project, records = _snapshot()
    by_id = {asset["asset_id"]: asset for asset in project["assets"]}
    return {aid: _asset_row(project, by_id[aid], by_id, records, verify_sha256=verify_sha256)
            for aid in dict.fromkeys(asset_ids) if aid in by_id}


def project_uses_library(pid, connect):
    with closing(connect()) as conn:
        if 'reference_project_id' not in {row[1] for row in conn.execute("PRAGMA table_info(runs)")}:
            return False
        last = conn.execute("""SELECT reference_project_id FROM runs WHERE project_id=? AND stage='workflow'
                               ORDER BY rowid DESC LIMIT 1""", (pid,)).fetchone()
    return bool(last and last[0] == SOURCE_PROJECT_ID)


def selected_catalog_brief(pid, connect):
    if not project_uses_library(pid, connect):
        return None
    project, _ = _snapshot()
    return {'project_id': SOURCE_PROJECT_ID, 'version': project['version'],
            'instruction': '先按身份、年龄、造型和场次核对。匹配到已有资产时沿用其原编号及归属，只写入本集所需项。'
                           '如需分辨候选可调用 read_reference_assets 查看定义与当前选图。'
                           '未匹配的剧情需求登记为新增或缺图。资产库保留名称，分镜等阶段仅通过编号引用；对白仍逐字保留。',
            'columns':['asset_id','name','parent_asset_id'],
            'assets':[[a['asset_id'],a.get('name'),a.get('parent_asset_id')] for a in project['assets']]}


def read_catalog(*, offset=0, limit=40, query="", kind="", selectable_only=False):
    """Filter and paginate the asset catalog. No file bytes are exposed."""
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("请指定非负偏移和 1–100 个资产")
    if not isinstance(query, str) or not isinstance(kind, str):
        raise ValueError("请使用文本查询和资产类型")
    project, records = _snapshot()
    by_id = {asset["asset_id"]: asset for asset in project["assets"]}
    rows = [_asset_row(project, by_id[aid], by_id, records) for aid in sorted(by_id)]
    coverage = {"asset_count": len(rows), "asset_types": dict(Counter(row["asset_type"] for row in rows)),
                "selectable_count": sum(row["selectable"] for row in rows),
                "selectable_types": dict(Counter(row["asset_type"] for row in rows if row["selectable"]))}
    text = query.strip().casefold()
    kind = kind.strip().upper()
    filtered = []
    for row in rows:
        if kind and row["asset_type"] != kind or selectable_only and not row["selectable"]:
            continue
        searchable = (row["asset_id"], row["name"], row["source_name"], row["parent_asset_id"],
                      row["parent_name"], row["selected_candidate_id"], *row["aliases"])
        if not text or any(isinstance(field, str) and text in field.casefold() for field in searchable):
            filtered.append(row)
    end = offset + limit
    return {"project_id": SOURCE_PROJECT_ID, "project_version": project["version"], "total": len(filtered),
            "offset": offset, "next_offset": end if end < len(filtered) else None,
            "coverage": coverage, "rows": filtered[offset:end]}
