"""Internal Agent decisions relating isolated assets to the read-only image library."""
import hashlib
import json
from contextlib import closing

from langchain_core.tools import tool

if __package__:
    from . import library_images
else:
    import library_images


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _asset_identity(asset):
    return {key: asset.get(key) for key in ("asset_id", "asset_type", "name", "description", "parent_asset_id", "definition")}


def _project_assets(pid, project):
    snapshot = project(pid)
    if snapshot.get("id") != pid:
        raise ValueError("项目绑定不符")
    return snapshot["version"], {row["asset_id"]: row for row in snapshot.get("assets", [])}


def _init(connect):
    with closing(connect()) as conn, conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS reference_mapping_receipts(
                project_id TEXT NOT NULL,
                asset_id TEXT NOT NULL,
                revision INTEGER NOT NULL,
                document TEXT NOT NULL,
                PRIMARY KEY(project_id,asset_id,revision));
            CREATE TABLE IF NOT EXISTS reference_library_searches(
                project_id TEXT NOT NULL,
                asset_id TEXT NOT NULL,
                search_id TEXT NOT NULL,
                document TEXT NOT NULL,
                PRIMARY KEY(project_id,asset_id,search_id));
        """)


def _current(conn, pid):
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reference_mapping_receipts'").fetchone()
    if exists is None:
        return {}
    rows = conn.execute("""SELECT r.asset_id,r.document FROM reference_mapping_receipts r JOIN
        (SELECT asset_id,MAX(revision) AS revision FROM reference_mapping_receipts WHERE project_id=? GROUP BY asset_id) latest
        ON r.asset_id=latest.asset_id AND r.revision=latest.revision WHERE r.project_id=?""", (pid,pid))
    return {asset_id: json.loads(document) for asset_id, document in rows}


def _ownership(asset, assets, current):
    if asset["asset_type"] != "LOOK":
        return None
    parent_id = asset.get("parent_asset_id")
    owner = assets.get(parent_id)
    parent = current.get(parent_id)
    if not owner or owner["asset_type"] != "CHARACTER" or not parent or parent["asset_fingerprint"] != _digest(_asset_identity(owner)):
        raise ValueError("先核对并保存该造型的所属人物映射")
    return {"parent_asset_id": parent_id, "library_asset_id": parent["library_asset_id"], "status": parent["status"]}


def _receipt_current(asset, record, assets, current):
    if record["asset_fingerprint"] != _digest(_asset_identity(asset)):
        return False
    try:
        return record["owner"] == _ownership(asset, assets, current)
    except ValueError:
        return False


def _image(row):
    image = row.get("selected_image") or {}
    if (row.get("selectable") is not True or image.get("file_exists") is not True or image.get("sha256_verified") is not True
            or not image.get("sha256") or image.get("asset_id") != row["asset_id"]
            or not row.get("selected_candidate_id") or image.get("candidate_id") != row["selected_candidate_id"]):
        return None
    return {key: image[key] for key in ("id", "candidate_id", "relative_path", "sha256")}


def mapping_report(pid, *, project, connect, verify_images=False):
    """Read current mappings; revalidate exact source image choices when producing acceptance evidence."""
    version, assets = _project_assets(pid, project)
    with closing(connect()) as conn:
        current = _current(conn, pid)
    library = {}
    library_version = None
    if verify_images:
        source_ids = sorted({row["library_asset_id"] for aid, row in current.items() if aid in assets and row["library_asset_id"]})
        for offset in range(0, len(source_ids), 100):
            library.update(library_images.resolve_assets(source_ids[offset:offset + 100], verify_sha256=True))
        if any(aid in assets and row["missing_kind"] == "library_asset_missing" for aid, row in current.items()):
            library_version = library_images.read_catalog(limit=1)["project_version"]
    records = {}
    for aid, asset in assets.items():
        receipt = current.get(aid)
        status = "unmapped" if receipt is None else receipt["status"] if _receipt_current(asset, receipt, assets, current) else "stale"
        if verify_images and status in ("mapped", "missing") and receipt["library_asset_id"]:
            source = library.get(receipt["library_asset_id"])
            source_parent = receipt["owner"]["library_asset_id"] if receipt["owner"] else None
            if not source or source["asset_type"] != asset["asset_type"] or (source_parent and source.get("parent_asset_id") != source_parent):
                status = "stale"
            elif receipt["image"] and _image(source) != receipt["image"]:
                status = "stale"
            elif receipt["missing_kind"] == "selected_image_missing" and _image(source) is not None:
                status = "stale"
        if (verify_images and status == "missing" and receipt["missing_kind"] == "library_asset_missing"
                and receipt["missing_evidence"]["library_version"] != library_version):
            status = "stale"
        records[aid] = {"asset": _asset_identity(asset), "status": status, "receipt": receipt}
    return {"project_id": pid, "project_version": version, "records": records,
            "unresolved_asset_ids": [aid for aid, row in records.items() if row["status"] in ("unmapped", "stale")]}


def _scope(asset, owner):
    return {"asset_fingerprint": _digest(_asset_identity(asset)), "owner": owner}


def _complete_search(conn, pid, aid, scope, search_ids, library_version):
    pages = []
    for search_id in dict.fromkeys(search_ids):
        row = conn.execute("SELECT document FROM reference_library_searches WHERE project_id=? AND asset_id=? AND search_id=?",
                           (pid,aid,search_id)).fetchone()
        if row is None:
            raise ValueError("搜索回执不属于本项目或此资产")
        page = json.loads(row[0])
        if page["scope"] != scope or page["query"]:
            raise ValueError("缺失结论须使用当前资产、归属及类别的无关键词完整候选目录")
        pages.append(page)
    pages.sort(key=lambda page: page["offset"])
    expected_offset = 0
    if not pages or any(page["library_version"] != library_version for page in pages):
        raise ValueError("缺失结论须引用当前版本的候选目录")
    for page in pages:
        if page["offset"] != expected_offset:
            raise ValueError("缺失结论须覆盖候选目录的每一页")
        expected_offset = page["next_offset"]
    if expected_offset is not None:
        raise ValueError("请继续检查候选目录，并提交完整搜索回执")
    return {"library_version":library_version,"reviewed_asset_count":sum(len(page["candidate_asset_ids"]) for page in pages)}


def tools_for(pid, *, project, connect, run_id):
    """Build mapping tools bound to the isolated project, run, and receipt store."""
    _init(connect)

    @tool
    def read_project_reference_mappings(offset: int = 0, limit: int = 6, unresolved_only: bool = True,
                                        asset_id: str = "", verify_images: bool = False) -> str:
        """分页读取隔离项目资产编号、类别、归属及映射回执。unresolved_only 只列未映射或需复核项。"""
        if offset < 0 or not 1 <= limit <= 100:
            return _json({"error": "分页参数无效"})
        report = mapping_report(pid, project=project, connect=connect, verify_images=verify_images)
        items = list(report["records"].values())
        if asset_id:
            item = report["records"].get(asset_id)
            if item is None:
                return _json({"error": "资产编号不属于本项目"})
            items = [item]
            offset = 0
        elif unresolved_only:
            items = [row for row in items if row["status"] in ("unmapped", "stale")]
        items.sort(key=lambda row: (row["asset"]["asset_type"] != "CHARACTER", row["asset"]["asset_id"]))
        page = items[offset:offset + limit]
        exact = library_images.resolve_assets([row["asset"]["asset_id"] for row in page]) if page else {}
        rows = []
        for row in page:
            asset = dict(row["asset"])
            definition = asset.pop("definition")
            if isinstance(definition, str):
                try:
                    definition = json.loads(definition)
                except ValueError:
                    definition = None
            if isinstance(definition, dict):
                asset["source_name"] = definition.get("source_name")
                aliases = definition.get("aliases")
                if isinstance(aliases, list):
                    asset["aliases"] = aliases[:8]
            asset["description"] = str(asset.get("description") or "")[:550]
            result = {**row,"asset":asset}
            source = exact.get(asset["asset_id"])
            if source and source["asset_type"] == asset["asset_type"]:
                result["exact_library_asset"] = {key: source[key] for key in ("asset_id","name","asset_type","parent_asset_id",
                                                                           "selected_candidate_id","selectable")}
            rows.append(result)
        return _json({"project_id":pid,"project_version":report["project_version"],"rows":rows,
                      "unresolved_count":len(report["unresolved_asset_ids"]),
                      "next_offset":offset + limit if offset + limit < len(items) else None})

    @tool
    def search_reference_library(asset_id: str, query: str = "", offset: int = 0, limit: int = 12) -> str:
        """按隔离资产 ID 查询只读参考库中的同类候选；造型按已确认的人物归属过滤。无关键词并逐页读完可作为查无匹配的搜索凭据。"""
        _, assets = _project_assets(pid, project)
        asset = assets.get(asset_id)
        if asset is None:
            return _json({"error": "资产编号不属于本项目"})
        try:
            with closing(connect()) as conn:
                owner = _ownership(asset, assets, _current(conn, pid))
            if owner and not owner["library_asset_id"]:
                return _json({"rows": [], "owner": owner, "next_offset": None})
            query = query.strip()
            page = library_images.read_catalog(query=query, kind=asset["asset_type"], offset=offset, limit=limit)
            rows = page["rows"]
            if owner:
                rows = [row for row in rows if row.get("parent_asset_id") == owner["library_asset_id"]]
            search = {"scope":_scope(asset, owner),"query":query,"offset":page["offset"],"next_offset":page["next_offset"],
                      "library_version":page["project_version"],"candidate_asset_ids":[row["asset_id"] for row in rows]}
            search_id = _digest(search)
            with closing(connect()) as conn, conn:
                conn.execute("INSERT OR IGNORE INTO reference_library_searches VALUES(?,?,?,?)", (pid,asset_id,search_id,_json(search)))
            return _json({"library_project_id":page["project_id"],"asset_id":asset_id,"rows":rows,
                          "offset":page["offset"],"next_offset":page["next_offset"],"search_id":search_id})
        except (KeyError, ValueError) as exc:
            return _json({"error": str(exc)})

    @tool
    def save_reference_mapping(asset_id: str, status: str, reason: str, expected_project_version: int,
                               expected_revision: int = 0, library_asset_id: str = "", library_candidate_id: str = "",
                               identity_only: bool = False, search_ids: list[str] | None = None) -> str:
        """程序核对后保存一条依据。mapped 须明确库资产 ID 与当前有文件的候选 ID；人物归属可明确 identity_only。missing 可填同类库资产 ID 确认无可用选图，无对应项须补完整搜索凭据。修改已有回执时传当前 revision。"""
        try:
            if status not in ("mapped", "missing") or not reason.strip():
                raise ValueError("需要 mapped 或 missing 结论及具体核对依据")
            version, assets = _project_assets(pid, project)
            if expected_project_version != version:
                raise ValueError(f"项目版本已变化，当前版本 {version}，请重新读取资产")
            asset = assets.get(asset_id)
            if asset is None:
                raise ValueError("资产编号不属于本项目")
            source = None
            image = None
            if library_asset_id:
                source = library_images.resolve_assets([library_asset_id], verify_sha256=True).get(library_asset_id)
                if not source or source["asset_type"] != asset["asset_type"]:
                    raise ValueError("库资产不存在或类别与隔离资产不符")
                image = _image(source)
            if identity_only and (not source or asset["asset_type"] != "CHARACTER" or status != "mapped" or library_candidate_id):
                raise ValueError("仅人物的已选身份可使用 identity_only，且候选 ID 应为空")
            if status == "mapped" and not identity_only and (not image or image["candidate_id"] != library_candidate_id):
                raise ValueError("请指定该库资产中实际存在且经校验的当前选中候选 ID")
            if status == "missing" and (image or library_candidate_id):
                raise ValueError("该库资产已有可用图，请映射该图，或检查其他库资产是否相符")
            checked_searches = sorted(set(search_ids or []))
            library_version = None
            if status == "missing" and not source and checked_searches:
                library_version = library_images.read_catalog(kind=asset["asset_type"], limit=1)["project_version"]

            with closing(connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                current = _current(conn, pid)
                owner = _ownership(asset, assets, current)
                if source and owner and (not owner["library_asset_id"] or source.get("parent_asset_id") != owner["library_asset_id"]):
                    raise ValueError("库造型不属于已映射的对应人物")
                scope = _scope(asset, owner)
                missing_kind = None
                evidence = None
                if status == "missing":
                    if source:
                        missing_kind = "selected_image_missing"
                        evidence = {key: source.get(key) for key in ("asset_id", "asset_type", "parent_asset_id",
                                                                      "selected_candidate_id", "selected_image")}
                    elif owner and not owner["library_asset_id"]:
                        missing_kind = "owner_missing"
                        evidence = {"owner_receipt_id": current[owner["parent_asset_id"]]["receipt_id"]}
                    else:
                        evidence = _complete_search(conn, pid, asset_id, scope, checked_searches, library_version)
                        missing_kind = "library_asset_missing"
                payload = {"project_id":pid,"asset_id":asset_id,"asset_type":asset["asset_type"],**scope,
                           "status":status,"library_project_id":library_images.SOURCE_PROJECT_ID,
                           "library_asset_id":library_asset_id or None,"image":None if identity_only else image,
                           "identity_only":identity_only,"missing_kind":missing_kind,"search_ids":checked_searches,
                           "missing_evidence":evidence,
                           "reason":reason.strip()}
                old = current.get(asset_id)
                revision = old["revision"] if old else 0
                if old and all(old[key] == value for key, value in payload.items()):
                    return _json({"saved":True,"receipt":old})
                if revision != expected_revision:
                    raise ValueError(f"映射回执已变化，当前 revision={revision}，请重新读取")
                receipt = {**payload,"revision":revision + 1,"project_version":version,"run_id":run_id}
                receipt["receipt_id"] = _digest(receipt)
                conn.execute("INSERT INTO reference_mapping_receipts VALUES(?,?,?,?)", (pid,asset_id,revision + 1,_json(receipt)))
            return _json({"saved":True,"receipt":receipt})
        except (KeyError, ValueError) as exc:
            return _json({"saved":False,"error":str(exc)})

    return [read_project_reference_mappings, search_reference_library, save_reference_mapping]
