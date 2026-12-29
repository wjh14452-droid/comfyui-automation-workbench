"""Read shot-level library IDs from the saved R52 storyboard and verified mappings."""
import sys

if __package__:
    from .library_images import NATIVE_ROOT, SOURCE_PROJECT_ID
    from .library_mapping import mapping_report
else:
    from library_images import NATIVE_ROOT, SOURCE_PROJECT_ID
    from library_mapping import mapping_report

if str(NATIVE_ROOT) not in sys.path:
    sys.path.insert(0, str(NATIVE_ROOT))

from backend import native, storyboard_expansion as expansion
from backend.video_reference_binding import require_shot_images
from backend.store import FlowError


def _empty_reference(asset_type, asset_id=None, *, status):
    return {"asset_type": asset_type, "project_asset_id": asset_id,
            "library_asset_id": None, "library_candidate_id": None, "status": status}


def _asset_reference(asset_type, asset_id, assets, records):
    if not asset_id:
        return _empty_reference(asset_type, status="asset_reference_missing")
    asset = assets.get(asset_id)
    if asset is None or asset.get("asset_type") != asset_type:
        return _empty_reference(asset_type, asset_id, status="asset_reference_invalid")
    row = records.get(asset_id) or {}
    status = row.get("status") or "unmapped"
    receipt = row.get("receipt") or {}
    ref = _empty_reference(asset_type, asset_id, status=status)
    if status not in ("mapped", "missing"):
        return ref
    if receipt.get("asset_id") != asset_id or receipt.get("library_project_id") != SOURCE_PROJECT_ID:
        return {**ref, "status": "mapping_receipt_invalid"}
    if status == "missing":
        return {**ref, "library_asset_id": receipt.get("library_asset_id"),
                "missing_kind": receipt.get("missing_kind")}
    candidate = (receipt.get("image") or {}).get("candidate_id")
    library_id = receipt.get("library_asset_id")
    if not candidate or not library_id:
        return {**ref, "status": "image_reference_missing"}
    return {**ref, "library_asset_id": library_id, "library_candidate_id": candidate}


def _look_reference(visible, bindings, assets, records):
    binding_id = visible.get("binding_ref")
    binding = (bindings or {}).get(binding_id)
    if binding is None:
        status = "binding_directory_unavailable" if bindings is None else "binding_reference_missing"
        return {**_empty_reference("LOOK", status=status), "binding_ref": binding_id, "person_ref": None}
    look = _asset_reference("LOOK", binding.get("look_ref"), assets, records)
    return {**look, "binding_ref": binding_id, "person_ref": binding.get("person_ref")}


def _shot(shot, index, bindings, assets, records, dialogue):
    looks = [_look_reference(item, bindings, assets, records) for item in shot.get("visible_characters", ())]
    scene = {**_asset_reference("LOCATION", shot.get("scene_ref"), assets, records),
             "image_required": shot.get("scene_image_required") is True}
    props = [_asset_reference("PROP", asset_id, assets, records) for asset_id in shot.get("prop_refs", ())]
    refs = [*looks, scene, *props]
    verified = [{"asset_id":ref["project_asset_id"]} for ref in refs if ref["status"] == "mapped"]
    error = None
    if any(ref["status"] in ("binding_reference_missing", "binding_directory_unavailable") for ref in looks):
        error = "无法确认出镜人物的造型绑定"
    else:
        try:
            require_shot_images({"shots":[shot]}, verified, list((bindings or {}).values()), assets, dialogue)
        except ValueError as exc:
            error = str(exc)
    return {"shot_index": index, "look_refs": looks, "scene_ref": scene, "prop_refs": props,
            "missing_refs": [ref for ref in refs if ref["status"] != "mapped"], "required_image_issue":error}


def project_storyboard_refs(snapshot, mappings, *, episode_id=None, segment_id=None):
    """Project a project snapshot and its image-verified mapping report to an ID-only storyboard."""
    project_id, project_version = snapshot["id"], snapshot["version"]
    if (mappings.get("project_id"), mappings.get("project_version")) != (project_id, project_version):
        raise ValueError("分镜与资产映射的项目版本不一致")
    if segment_id is not None and episode_id is None:
        raise ValueError("读取指定段时须同时指定集号")
    episodes = snapshot.get("episodes", ())
    if episode_id is not None and not any(row["id"] == episode_id for row in episodes):
        raise ValueError("指定集号不属于本项目")
    records = mappings.get("records", {})
    assets = {row["asset_id"]: row for row in snapshot.get("assets", ())}
    result = []
    for episode in episodes:
        eid = episode["id"]
        if episode_id is not None and eid != episode_id:
            continue
        board = snapshot.get("storyboards", {}).get(eid) or {}
        rows = [(sid, segment) for sid, segment in expansion.segment_rows(board) if segment_id is None or sid == segment_id]
        if segment_id is not None and not rows:
            raise ValueError("指定段号不属于本集已保存分镜")
        bindings = {}
        dialogue = []
        if any(shot.get("visible_characters") for _, segment in rows for shot in segment.get("shots", ())):
            try:
                payload = native.storyboard_payload(snapshot, eid)
                bindings = {row["binding_ref"]: row for row in payload.get("visual_binding_directory", ())}
                dialogue = payload.get("required_dialogue", [])
            except (FlowError, KeyError, TypeError, ValueError):
                bindings = None
        segments = [{"segment_id": sid, "shots": [_shot(shot, index, bindings, assets, records, dialogue)
                     for index, shot in enumerate(segment.get("shots", ()), 1)]} for sid, segment in rows]
        scene_looks = set()
        scenes = snapshot.get("relationships", {}).get("episodes", {}).get(eid, {}).get("scenes", [])
        for scene in scenes:
            for person in scene.get("people", []):
                if person.get("presence_type") not in ("offscreen", "mentioned"):
                    scene_looks.update(person.get("look_refs") or [])
        shot_looks = {ref["project_asset_id"] for seg in segments for shot in seg["shots"]
                      for ref in shot["look_refs"] if ref.get("project_asset_id")}
        result.append({"episode_id": eid, "board_current": expansion.plan_current(snapshot, eid),
                       "scene_look_ids": sorted(scene_looks), "visible_shot_look_ids": sorted(shot_looks), "segments": segments})
    return {"project_id": project_id, "project_version": project_version, "episodes": result}


def read_storyboard_refs(pid, *, project, connect, episode_id=None, segment_id=None, mappings=None):
    """Read the isolated storyboard and revalidate the formal images before projecting references."""
    snapshot = project(pid)
    if snapshot.get("id") != pid:
        raise ValueError("项目绑定不符")
    if mappings is None:
        mappings = mapping_report(pid, project=lambda _: snapshot, connect=connect, verify_images=True)
    return project_storyboard_refs(snapshot, mappings, episode_id=episode_id, segment_id=segment_id)
