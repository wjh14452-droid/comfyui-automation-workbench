"""Generator boundary for the local drama workbench.

The UI and project services only depend on ImageGenerator / VideoGenerator.
Mock providers write deterministic media artifacts to the project folder.
ComfyUI providers submit API-format workflows and archive returned media in the
active project folder.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from html import escape
from pathlib import Path
from typing import Any
import hashlib
import os
import json
import mimetypes
import shutil
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
import http.client

from .comfy_reads import retry_read, ComfyReadInterrupted


@dataclass(frozen=True)
class GenerationResult:
    relative_path: str
    poster_path: str | None
    provider: str
    metadata: dict[str, Any]

    def json(self) -> dict[str, Any]:
        return asdict(self)


class ImageGenerator(ABC):
    def has_identity_marker(self, title: str = "WORKBENCH_IDENTITY") -> bool:
        return False

    @abstractmethod
    def generate(self, project_dir: Path, *, name: str, prompt: str,
                 aspect: str, seed: int | None = None, reference_image: str | None = None) -> GenerationResult:
        raise NotImplementedError


class VideoGenerator(ABC):
    @abstractmethod
    def generate(self, project_dir: Path, *, name: str, prompt: str,
                 duration: float, aspect: str, seed: int | None = None,
                 references: list[str] | None = None,
                 audio_references: list[dict] | None = None) -> GenerationResult:
        raise NotImplementedError


def _slug(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:14]


def _palette(text: str) -> tuple[str, str, str]:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    hue = int.from_bytes(digest[:2], "big") % 360
    return f"hsl({hue} 34% 25%)", f"hsl({(hue + 32) % 360} 50% 48%)", "#d7b77b"


class MockImageGenerator(ImageGenerator):
    """Writes an SVG contact-sheet style placeholder to real project media."""

    def generate(self, project_dir: Path, *, name: str, prompt: str,
                 aspect: str, seed: int | None = None, reference_image: str | None = None) -> GenerationResult:
        token = _slug(f"{name}|{prompt}|{seed}|{aspect}")
        rel = Path("media") / "images" / f"mock-{token}-{uuid.uuid4().hex[:12]}.svg"
        target = project_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        width, height = (1280, 720) if aspect == "16:9" else (720, 1280)
        bg, accent, gold = _palette(prompt + name)
        safe_name, safe_prompt = escape(name), escape(prompt[:220])
        svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
<defs><linearGradient id="g" x2="1" y2="1"><stop stop-color="{bg}"/><stop offset="1" stop-color="#10141b"/></linearGradient><filter id="n"><feTurbulence baseFrequency=".5" numOctaves="2" stitchTiles="stitch"/><feBlend mode="soft-light" in2="SourceGraphic"/></filter></defs>
<rect width="100%" height="100%" fill="url(#g)"/><circle cx="{width*.72}" cy="{height*.33}" r="{min(width,height)*.22}" fill="{accent}" opacity=".28"/><rect x="{width*.08}" y="{height*.12}" width="{width*.84}" height="{height*.76}" rx="24" fill="none" stroke="{gold}" opacity=".55" stroke-width="3"/>
<path d="M {width*.12} {height*.72} C {width*.35} {height*.38}, {width*.58} {height*.94}, {width*.9} {height*.48}" fill="none" stroke="{accent}" opacity=".52" stroke-width="{max(12,width//70)}"/>
<text x="{width*.1}" y="{height*.18}" fill="{gold}" font-family="Segoe UI,Microsoft YaHei,sans-serif" font-size="{max(18,width//45)}" letter-spacing="5">MOCK ASSET · LOCAL</text>
<text x="{width*.1}" y="{height*.58}" fill="#f0f3f8" font-family="Segoe UI,Microsoft YaHei,sans-serif" font-size="{max(34,width//22)}" font-weight="600">{safe_name}</text>
<foreignObject x="{width*.1}" y="{height*.64}" width="{width*.76}" height="{height*.18}"><div xmlns="http://www.w3.org/1999/xhtml" style="font: {max(16,width//62)}px/1.65 Segoe UI,Microsoft YaHei,sans-serif;color:#bac2ce;">{safe_prompt}</div></foreignObject>
<text x="{width*.9}" y="{height*.9}" fill="#8d98a8" text-anchor="end" font-family="monospace" font-size="{max(14,width//70)}">SEED {seed if seed is not None else 0} · {aspect}</text></svg>'''
        target.write_text(svg, encoding="utf-8")
        return GenerationResult(str(rel).replace("\\", "/"), None, "mock-image", {
            "seed": seed or 0, "aspect": aspect, "kind": "mock_image", "format": "svg"
        })


class MockVideoGenerator(VideoGenerator):
    """Writes a poster SVG and a JSON clip manifest; no fake MP4 is claimed."""

    def generate(self, project_dir: Path, *, name: str, prompt: str,
                 duration: float, aspect: str, seed: int | None = None,
                 references: list[str] | None = None,
                 audio_references: list[dict] | None = None) -> GenerationResult:
        token = _slug(f"{name}|{prompt}|{duration}|{seed}|{aspect}|{references}|{audio_references}")
        poster_rel = Path("media") / "videos" / f"mock-{token}-poster.svg"
        manifest_rel = Path("media") / "videos" / f"mock-{token}.mock.json"
        poster = project_dir / poster_rel
        manifest = project_dir / manifest_rel
        poster.parent.mkdir(parents=True, exist_ok=True)
        width, height = (1280, 720) if aspect == "16:9" else (720, 1280)
        bg, accent, gold = _palette(prompt + name)
        safe_name, safe_prompt = escape(name), escape(prompt[:250])
        bars = "".join(f'<rect x="{width*(.12+i*.075):.0f}" y="{height*.78}" width="{width*.045:.0f}" height="{height*(.03+(i%4)*.018):.0f}" rx="4" fill="{accent}" opacity="{.35+i*.035:.2f}"/>' for i in range(10))
        svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}"><defs><radialGradient id="g"><stop stop-color="{accent}" stop-opacity=".55"/><stop offset="1" stop-color="{bg}"/></radialGradient></defs><rect width="100%" height="100%" fill="#0e1218"/><rect x="{width*.06}" y="{height*.07}" width="{width*.88}" height="{height*.86}" rx="26" fill="url(#g)" opacity=".82"/><circle cx="{width*.5}" cy="{height*.42}" r="{min(width,height)*.11}" fill="#0b0f14" opacity=".8"/><path d="M {width*.47} {height*.35} L {width*.47} {height*.49} L {width*.59} {height*.42} Z" fill="{gold}"/><text x="{width*.1}" y="{height*.16}" fill="{gold}" font-family="Segoe UI,Microsoft YaHei,sans-serif" font-size="{max(18,width//50)}" letter-spacing="5">MOCK VIDEO · H3 SLOT</text><text x="{width*.1}" y="{height*.63}" fill="#f2f4f8" font-family="Segoe UI,Microsoft YaHei,sans-serif" font-size="{max(32,width//26)}" font-weight="600">{safe_name}</text><foreignObject x="{width*.1}" y="{height*.67}" width="{width*.78}" height="{height*.1}"><div xmlns="http://www.w3.org/1999/xhtml" style="font:{max(14,width//70)}px/1.5 Segoe UI,Microsoft YaHei,sans-serif;color:#c0c8d5;">{safe_prompt}</div></foreignObject>{bars}<text x="{width*.9}" y="{height*.88}" text-anchor="end" fill="#d6dde8" font-family="monospace" font-size="{max(16,width//62)}">{duration:.1f}s · {aspect}</text></svg>'''
        poster.write_text(svg, encoding="utf-8")
        payload = {"type": "mock_video", "name": name, "prompt": prompt,
                   "duration": duration, "aspect": aspect, "seed": seed or 0,
                   "references": references or [], "audio_references": audio_references or [],
                   "poster": str(poster_rel).replace("\\", "/")}
        manifest.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return GenerationResult(str(manifest_rel).replace("\\", "/"), str(poster_rel).replace("\\", "/"), "mock-video", payload)


class ComfyUIClient:
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    def _read_json(self, route, *, timeout=15, deadline=None):
        def read(seconds):
            with urllib.request.urlopen(self.base_url + route, timeout=seconds) as response:
                data = json.load(response)
                if not isinstance(data, dict):
                    raise ValueError('ComfyUI 状态返回格式错误')
                return data
        return retry_read(read, timeout=timeout, deadline=deadline, on_retry=getattr(self, 'on_read_retry', None))

    def test_connection(self, timeout: float = 4) -> dict[str, Any]:
        with urllib.request.urlopen(self.base_url + "/system_stats", timeout=timeout) as response:
            payload = json.load(response)
        device = (payload.get("devices") or [{}])[0]
        total = int(device.get("vram_total") or 0)
        free = int(device.get("vram_free") or 0)
        return {"ok": True, "version": payload.get("system", {}).get("comfyui_version", "unknown"),
                "device": device.get("name", "unknown"), "vram_total": total, "vram_free": free,
                "vram_total_gb": round(total / 1024 ** 3, 1), "vram_free_gb": round(free / 1024 ** 3, 1)}

    def queue_snapshot(self, timeout: float = 5) -> dict:
        with urllib.request.urlopen(self.base_url + '/queue', timeout=timeout) as response:
            queue = json.load(response)
        if (not isinstance(queue, dict) or not isinstance(queue.get('queue_running'), list)
                or not isinstance(queue.get('queue_pending'), list)):
            raise RuntimeError('ComfyUI 队列状态不可读取，暂不清理')
        return queue

    def free_memory(self, timeout: float = 10) -> None:
        body = json.dumps({"unload_models": True, "free_memory": True}).encode("utf-8")
        request = urllib.request.Request(self.base_url + "/free", data=body,
                                         headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=timeout):
            pass

    def submit(self, workflow: dict[str, Any]) -> str:
        intent = getattr(self, 'local_submission', None)
        data = {"prompt": workflow, "client_id": intent['client_id'] if intent else uuid.uuid4().hex}
        if intent:
            data['prompt_id'] = intent['provider_request_id']
        body = json.dumps(data).encode("utf-8")
        request = urllib.request.Request(self.base_url + "/prompt", data=body,
                                         headers={"Content-Type": "application/json"}, method="POST")
        try:
            from .submission import POST_TIMEOUT
            with urllib.request.urlopen(request, timeout=POST_TIMEOUT if intent else 30) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            if intent and exc.code in (408, 500, 502, 503, 504):
                exc.close()
                raise TimeoutError('本地生成服务未返回完整回执。') from exc
            detail = exc.read().decode("utf-8", "replace")[:2000]
            raise RuntimeError(f"ComfyUI 拒绝工作流（HTTP {exc.code}）：{detail}") from exc
        prompt_id = payload.get("prompt_id") if isinstance(payload,dict) else None
        if not isinstance(prompt_id,str) or not prompt_id.strip():
            if intent:
                raise TimeoutError('本地生成服务未返回任务编号。')
            raise RuntimeError(f"ComfyUI 没有返回任务编号：{payload}")
        return str(prompt_id)

    def wait(self, prompt_id: str, timeout: float = 1800, interval: float = 1.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        next_probe = time.monotonic() + 20
        absent = False
        while time.monotonic() < deadline:
            history = self._read_json('/history/' + urllib.parse.quote(prompt_id, safe=''), deadline=deadline)
            item = history.get(prompt_id)
            if not item and time.monotonic() >= next_probe:
                queue = self._read_json('/queue', deadline=deadline)
                keys = ('queue_running','queue_pending')
                valid = all(isinstance(queue.get(k),list) and all(
                    isinstance(row,list) and len(row)>1 for row in queue[k]) for k in keys)
                missing = valid and not any(row[1] == prompt_id for k in keys for row in queue[k])
                if missing and absent:
                    raise ComfyReadInterrupted('本地服务已无原任务记录，需根据原文件核对，未重复提交。')
                absent = missing
                next_probe = time.monotonic() + 20
            if item:
                absent = False
                status = item.get("status", {})
                if status.get("status_str") == "error":
                    messages = status.get("messages") or []
                    error = RuntimeError("ComfyUI 生成失败：" + json.dumps(messages[-2:], ensure_ascii=False)[:3000])
                    error.comfy_messages = messages
                    raise error
                if status.get("completed") or status.get("status_str") == "success":
                    return item
            time.sleep(interval)
        raise ComfyReadInterrupted(f"ComfyUI 任务等待超时（{int(timeout)}秒）")

    def prompt_state(self, prompt_id: str) -> tuple[str, dict[str, Any] | None]:
        """Inspect a saved Comfy prompt before a V2 retry resubmits it."""
        history = self._read_json('/history/' + urllib.parse.quote(prompt_id, safe=''))
        item = history.get(prompt_id)
        if item:
            status = item.get('status', {})
            if status.get('status_str') == 'error':
                return 'error', item
            if status.get('completed') or status.get('status_str') == 'success':
                return 'success', item
        queue = self._read_json('/queue')
        if not all(isinstance(queue.get(k), list) for k in ('queue_running','queue_pending')):
            raise ValueError('ComfyUI 队列状态不完整，未判定任务丢失')
        for key in ('queue_running', 'queue_pending'):
            if any(len(row) > 1 and row[1] == prompt_id for row in queue.get(key, [])):
                return ('running' if key == 'queue_running' else 'pending'), None
        return 'missing', None

    @staticmethod
    def output_files(history_item: dict[str, Any]) -> list[dict[str, str]]:
        found: list[dict[str, str]] = []
        for node in (history_item.get("outputs") or {}).values():
            for value in node.values():
                if isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict) and item.get("filename"):
                            found.append(item)
        return found

    def download(self, item: dict[str, str], target: Path) -> None:
        query = urllib.parse.urlencode({"filename": item["filename"],
                                        "subfolder": item.get("subfolder", ""),
                                        "type": item.get("type", "output")})
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + '.' + uuid.uuid4().hex + '.part')
        def read(seconds):
            with urllib.request.urlopen(self.base_url + "/view?" + query, timeout=seconds) as response, tmp.open("wb") as stream:
                shutil.copyfileobj(response, stream)
                size = response.headers.get('Content-Length')
                if size is not None and int(size) != stream.tell():
                    raise http.client.IncompleteRead(b'')
        try:
            retry_read(read, timeout=120, on_retry=getattr(self, 'on_read_retry', None))
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)

    def upload_image(self, source: Path, timeout: float = 120) -> str:
        boundary = "----DramaWorkbench" + uuid.uuid4().hex
        mime = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
        chunks = []
        for name, value in (("overwrite", "true"), ("type", "input")):
            chunks.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
        chunks.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{source.name}\"\r\nContent-Type: {mime}\r\n\r\n".encode())
        chunks.append(source.read_bytes())
        chunks.append(f"\r\n--{boundary}--\r\n".encode())
        request = urllib.request.Request(self.base_url + "/upload/image", data=b"".join(chunks), method="POST",
                                         headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
        name = payload.get("name")
        if not name:
            raise RuntimeError(f"ComfyUI 上传参考图失败：{payload}")
        subfolder = payload.get("subfolder") or ""
        return (subfolder.rstrip("/") + "/" if subfolder else "") + name

    def upload_audio(self, source: Path, timeout: float = 120) -> str:
        """ComfyUI's generic input uploader also accepts files for LoadAudio."""
        if source.suffix.lower() not in {'.wav', '.mp3', '.m4a', '.flac', '.ogg'}:
            raise RuntimeError('参考音频格式不支持')
        return self.upload_image(source, timeout=timeout)


def _workflow(path_text: str) -> dict[str, Any]:
    if not path_text:
        raise RuntimeError("尚未配置 ComfyUI Workflow 路径")
    path = Path(path_text).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    if not path.is_file():
        raise RuntimeError(f"Workflow 文件不存在：{path}")
    try:
        payload = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"无法读取 Workflow：{exc}") from exc
    if not isinstance(payload, dict) or not all(isinstance(v, dict) and "class_type" in v for v in payload.values()):
        raise RuntimeError("Workflow 必须是 ComfyUI API 格式 JSON")
    return payload


def video_workflow_image_capacity(path_text: str) -> int:
    """Return the image-reference capacity of the configured H3 workflow."""
    from .policy import MAX_IMAGE_REFERENCES
    kinds = {node['class_type'] for node in _workflow(path_text).values()}
    if 'MiniMaxH3ReferenceToVideo' in kinds:
        return MAX_IMAGE_REFERENCES
    if 'MiniMaxH3ImageToVideo' in kinds:
        return 1
    raise RuntimeError('视频 Workflow 缺少 MiniMax H3 生视频节点')


def resolve_h3_audio_references(project_dir: Path, references: list[dict] | None) -> list[dict[str, Any]]:
    """Resolve versioned character samples without allowing paths outside a project."""
    from .policy import MAX_AUDIO_REFERENCES
    if not isinstance(references or [], list) or len(references or []) > MAX_AUDIO_REFERENCES:
        raise RuntimeError(f'每段最多 {MAX_AUDIO_REFERENCES} 份人物参考音频')
    root = project_dir.resolve()
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in references or []:
        if not isinstance(item, dict):
            raise RuntimeError('人物参考音频记录无效')
        audio_id = str(item.get('audio_id') or '')
        relative = str(item.get('relative_path') or '')
        candidate = (root / relative).resolve()
        if (not audio_id or audio_id in seen or root not in candidate.parents or
                not candidate.is_file() or candidate.suffix.lower() not in {'.wav', '.mp3', '.m4a', '.flac', '.ogg'}):
            raise RuntimeError('人物参考音频不存在、重复或路径不属于当前项目')
        seen.add(audio_id)
        digest = hashlib.sha256()
        with candidate.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(block)
        if item.get('sha256') and digest.hexdigest() != item['sha256']:
            raise RuntimeError('该分镜已绑定的参考录音内容已变化。')
        found.append({'audio_id': audio_id, 'character_id': str(item.get('character_id') or item.get('speaker_ref') or ''),
                      'look_asset_id': str(item.get('look_asset_id') or ''),
                      'version': int(item.get('version') or 0), 'relative_path': relative,
                      'sha256': digest.hexdigest(), 'absolute_path': candidate})
    return found


def wire_h3_audio_references(client: ComfyUIClient, graph: dict[str, Any],
                             condition: dict[str, Any], references: list[dict[str, Any]]) -> None:
    """Connect at most ten seconds per sample to bound H3 audio encoding."""
    for key in list(condition):
        if key.startswith('ref_audios.'):
            del condition[key]
    for index, item in enumerate(references):
        uploaded = client.upload_audio(item['absolute_path'])
        node_id = str(max((int(key) for key in graph if str(key).isdigit()), default=900) + 1)
        graph[node_id] = {'class_type': 'LoadAudio', 'inputs': {'audio': uploaded}}
        trim_id = str(max((int(key) for key in graph if str(key).isdigit()), default=900) + 1)
        graph[trim_id] = {'class_type': 'TrimAudioDuration', 'inputs': {
            'audio': [node_id, 0], 'start_index': 0.0, 'duration': 10.0}}
        condition[f'ref_audios.ref_audio_{index}'] = [trim_id, 0]


def _node(workflow: dict[str, Any], class_type: str) -> dict[str, Any]:
    for value in workflow.values():
        if value.get("class_type") == class_type:
            return value
    raise RuntimeError(f"Workflow 缺少节点：{class_type}")


def _nodes(workflow: dict[str, Any], class_type: str) -> list[tuple[str, dict[str, Any]]]:
    return [(key, value) for key, value in workflow.items() if value.get("class_type") == class_type]


def _node_by_title(workflow: dict[str, Any], title: str) -> tuple[str, dict[str, Any]]:
    matches = [(key, node) for key, node in workflow.items()
               if node.get("_meta", {}).get("title") == title]
    if len(matches) != 1:
        raise RuntimeError(f"Workflow 缺少节点标记：{title}")
    return matches[0]


def _safe_filename(name: str) -> str:
    cleaned = "".join(c if c.isalnum() or c in "-_" else "_" for c in name).strip("_")
    return cleaned[:48] or "generation"


class ComfyUIImageGenerator(ImageGenerator):
    def __init__(self, client: ComfyUIClient, workflow_path: str):
        self.client, self.workflow_path = client, workflow_path

    def has_identity_marker(self, title: str = "WORKBENCH_IDENTITY") -> bool:
        try:
            workflow = _workflow(self.workflow_path)
            self.identity_node(workflow, title)
            return True
        except Exception:
            return False


    @staticmethod
    def workflow_identity_capabilities(workflow_path: str) -> dict[str, Any]:
        """Describe whether a ComfyUI workflow can lock character identity.

        FLUX.2 ReferenceLatent is useful for loose visual guidance, but it is not
        enough for the workbench's strict same-face outfit triptych requirement.
        Strict mode requires a dedicated identity node family such as FaceID,
        IP-Adapter, InstantID, PhotoMaker, PuLID, InsightFace, or ReActor.
        """
        result: dict[str, Any] = {
            "configured": bool(str(workflow_path or "").strip()),
            "strict_identity": False,
            "loose_reference": False,
            "reason": "未配置严格同脸服装 Workflow",
            "node_classes": [],
        }
        if not result["configured"]:
            return result
        try:
            workflow = _workflow(workflow_path)
        except Exception as exc:
            result["reason"] = "严格同脸 Workflow 无法读取：" + str(exc)
            return result
        classes = [str(node.get("class_type", "")) for node in workflow.values()]
        result["node_classes"] = sorted(set(c for c in classes if c))[:80]
        loose_terms = ("ReferenceLatent", "CLIPVisionEncode")
        strict_terms = ("IPAdapter", "InstantID", "PhotoMaker", "PuLID", "FaceID", "InsightFace", "ReActor")
        result["loose_reference"] = any(any(term.lower() in c.lower() for term in loose_terms) for c in classes)
        hits = sorted({term for term in strict_terms for c in classes if term.lower() in c.lower()})
        if hits:
            result["strict_identity"] = True
            result["reason"] = "已检测到严格身份约束节点：" + "、".join(hits)
        elif result["loose_reference"]:
            result["reason"] = "当前 Workflow 只有相似参考节点，不能保证同脸"
        else:
            result["reason"] = "未检测到 FaceID / IP-Adapter / InstantID / PhotoMaker / PuLID 等身份约束节点"
        return result

    @staticmethod
    def require_strict_identity_workflow(workflow_path: str) -> dict[str, Any]:
        info = ComfyUIImageGenerator.workflow_identity_capabilities(workflow_path)
        if not info.get("strict_identity"):
            raise RuntimeError("服装三视图需要严格同脸 Workflow。" + str(info.get("reason") or ""))
        return info

    @staticmethod
    def identity_node(workflow, title="WORKBENCH_IDENTITY"):
        nodes=[(key,node) for key,node in workflow.items() if node.get('class_type')=='LoadImage'
               and node.get('_meta',{}).get('title')==title]
        if len(nodes)!=1:
            raise RuntimeError('本地工作流缺少参考接口 '+title+'：需要同名标记的 LoadImage 节点并接入生成链路；不会退回纯文字生图')
        key,node=nodes[0]
        if any(n.get('class_type') == 'ReferenceLatent' for n in workflow.values()):
            # FLUX.2 workflows attach optional references only after we know whether the
            # current task is a base portrait, a LOOK triptych, or a body-consistency
            # regeneration. Existence of the marked LoadImage node is the contract here;
            # _set_flux2_reference_chain wires it into CFGGuider before submission.
            return node
        def depends(current, seen):
            if current==key:return True
            if current in seen:return False
            seen.add(current)
            return any(isinstance(value,list) and len(value)==2 and str(value[0]) in workflow
                       and depends(str(value[0]),seen) for value in workflow[current].get('inputs',{}).values())
        if not any(depends(k,set()) for k,n in workflow.items() if n.get('class_type')=='SaveImage'):
            raise RuntimeError('脸部参考图节点未连接输出链路，禁止生成')
        return node

    @staticmethod
    def _reference_latent_node(workflow: dict[str, Any], title: str) -> tuple[str, dict[str, Any]]:
        return _node_by_title(workflow, title)

    @staticmethod
    def _set_flux2_reference_chain(workflow: dict[str, Any], *, identity: bool, body: bool) -> None:
        """Wire optional Flux.2 edit references only when the request provides them."""
        def remove_titles(titles: tuple[str, ...]) -> None:
            for title in titles:
                found = [(key, node) for key, node in workflow.items()
                         if node.get("_meta", {}).get("title") == title]
                for key, _ in found:
                    workflow.pop(key, None)

        try:
            prompt_key, _ = _node_by_title(workflow, "WORKBENCH_PROMPT")
        except RuntimeError:
            prompt_key, _ = _nodes(workflow, "CLIPTextEncode")[0]
        guider = _node(workflow, "CFGGuider" if _nodes(workflow, "CFGGuider") else "BasicGuider")
        current: list[Any] = [prompt_key, 0]
        if not identity:
            remove_titles(("WORKBENCH_IDENTITY", "WORKBENCH_IDENTITY_ENCODE", "WORKBENCH_IDENTITY_REF",
                           "WORKBENCH_BODY", "WORKBENCH_BODY_ENCODE", "WORKBENCH_BODY_REF"))
        elif not body:
            remove_titles(("WORKBENCH_BODY", "WORKBENCH_BODY_ENCODE", "WORKBENCH_BODY_REF"))
        if identity:
            ref_key, ref_node = ComfyUIImageGenerator._reference_latent_node(workflow, "WORKBENCH_IDENTITY_REF")
            ref_node["inputs"]["conditioning"] = current
            current = [ref_key, 0]
        if body:
            ref_key, ref_node = ComfyUIImageGenerator._reference_latent_node(workflow, "WORKBENCH_BODY_REF")
            ref_node["inputs"]["conditioning"] = current
            current = [ref_key, 0]
        if guider["class_type"] == "CFGGuider":
            guider["inputs"]["positive"] = current
        else:
            guider["inputs"]["conditioning"] = current

    @staticmethod
    def _verify_flux2_models(workflow_path: str, workflow: dict[str, Any]) -> None:
        path = Path(workflow_path).expanduser()
        root = None
        for parent in path.parents:
            if parent.name.lower() == "workflows":
                root = parent.parent / "ComfyUI_windows_portable" / "ComfyUI"
                break
        if root is None or not root.exists():
            marker = Path(os.environ["COMFYUI_DIR"]) if os.environ.get("COMFYUI_DIR") else None
            root = marker if marker and marker.is_dir() else None
        if not root:
            return
        required: list[tuple[str, str]] = []
        for _, node in _nodes(workflow, "UNETLoader"):
            name = str(node.get("inputs", {}).get("unet_name", ""))
            if name:
                required.append(("models/diffusion_models", name))
        for _, node in _nodes(workflow, "CLIPLoader"):
            name = str(node.get("inputs", {}).get("clip_name", ""))
            if name:
                required.append(("models/text_encoders", name))
        for _, node in _nodes(workflow, "VAELoader"):
            name = str(node.get("inputs", {}).get("vae_name", ""))
            if name:
                required.append(("models/vae", name))
        missing = [f"{folder}/{name}" for folder, name in required if not (root / folder / name).is_file()]
        if missing:
            raise RuntimeError("FLUX.2 Klein 本地模型未安装完整，缺少：" + "；".join(missing))


    def generate(self, project_dir: Path, *, name: str, prompt: str,
                 aspect: str, seed: int | None = None, reference_image: str | None = None, body_reference: str | None = None) -> GenerationResult:
        workflow = _workflow(self.workflow_path)
        provider_name = "comfyui"
        if any(str(n.get("inputs", {}).get("unet_name", "")).startswith("flux-2-klein")
               for _, n in _nodes(workflow, "UNETLoader")):
            provider_name = "comfyui-flux2-klein-4b-distilled"
            self._verify_flux2_models(self.workflow_path, workflow)
        if body_reference:
            if not reference_image:raise RuntimeError('身体参考必须同时使用脸部参考')
            body_node=self.identity_node(workflow, 'WORKBENCH_BODY')
            body_source=(project_dir/body_reference).resolve()
            if project_dir.resolve() not in body_source.parents or not body_source.is_file():raise RuntimeError('身体比例基准图片不存在')
            body_node['inputs']['image']=self.client.upload_image(body_source)
        if reference_image:
            node = self.identity_node(workflow)
            source = (project_dir / reference_image).resolve()
            if project_dir.resolve() not in source.parents or not source.is_file():
                raise RuntimeError('已批准脸部参考图不存在或路径无效')
            node['inputs']['image'] = self.client.upload_image(source)
        if any(node.get("class_type") == "IPAdapterFaceID" for node in workflow.values()):
            sizes = {"16:9": (1536, 864), "9:16": (864, 1536), "1:1": (1024, 1024)}
        else:
            sizes = {"16:9": (1024, 576), "9:16": (576, 1024), "1:1": (1024, 1024)}
        width, height = sizes.get(aspect, sizes["16:9"])
        seed_value = int(seed if seed is not None else int.from_bytes(hashlib.sha256((name + prompt).encode()).digest()[:8], "big") % (2 ** 63))
        _node(workflow, "CLIPTextEncode")["inputs"]["text"] = prompt
        latent_nodes = _nodes(workflow, "EmptyFlux2LatentImage") or _nodes(workflow, "EmptySD3LatentImage") or _nodes(workflow, "EmptyLatentImage")
        if not latent_nodes:
            raise RuntimeError("Workflow 缺少空白画布节点")
        latent = latent_nodes[0][1]["inputs"]
        latent.update({"width": width, "height": height, "batch_size": 1})
        for _, scheduler in _nodes(workflow, "Flux2Scheduler"):
            scheduler["inputs"].update({"width": width, "height": height})
        if _nodes(workflow, "RandomNoise"):
            sampler = _node(workflow, "RandomNoise")["inputs"]
            sampler["noise_seed"] = seed_value
        else:
            sampler = _node(workflow, "KSampler")["inputs"]
            sampler["seed"] = seed_value
        if _nodes(workflow, "ReferenceLatent"):
            self._set_flux2_reference_chain(workflow, identity=bool(reference_image), body=bool(body_reference))
        prefix = "drama_workbench/" + _safe_filename(name)
        _node(workflow, "SaveImage")["inputs"]["filename_prefix"] = prefix
        prompt_id = self.client.submit(workflow)
        history = self.client.wait(prompt_id)
        outputs = [item for item in self.client.output_files(history)
                   if Path(item["filename"]).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}]
        if not outputs:
            raise RuntimeError("ComfyUI 已完成任务，但没有返回图片")
        suffix = Path(outputs[0]["filename"]).suffix.lower() or ".png"
        rel = Path("media") / "images" / f"comfy-{_slug(prompt_id + name)}{suffix}"
        self.client.download(outputs[0], project_dir / rel)
        return GenerationResult(str(rel).replace("\\", "/"), None, provider_name, {
            "prompt_id": prompt_id, "seed": seed_value, "width": width, "height": height,
            "workflow": self.workflow_path, "source_file": outputs[0]["filename"]
        })


class ComfyUIVideoGenerator(VideoGenerator):
    def __init__(self, client: ComfyUIClient, workflow_path: str, settings: dict | None = None):
        self.client, self.workflow_path = client, workflow_path
        self.settings = settings or {}


    def generate(self, project_dir: Path, *, name: str, prompt: str,
                 duration: float, aspect: str, seed: int | None = None,
                 references: list[str] | None = None,
                 audio_references: list[dict] | None = None) -> GenerationResult:
        workflow = _workflow(self.workflow_path)
        audio_refs = resolve_h3_audio_references(project_dir, audio_references)
        w, h, q = (max(32, int(self.settings.get(key, default))) // 32 * 32
                   for key, default in (("video_width", 768), ("video_height", 448), ("video_square", 512)))
        sizes = {"16:9": (w, h), "9:16": (h, w), "1:1": (q, q)}
        width, height = sizes.get(aspect, sizes["16:9"])
        length = max(5, round(duration * 24))
        length += (5 - length % 17) % 17
        ref_mode = any(n.get("class_type") == "MiniMaxH3ReferenceToVideo" for n in workflow.values())
        if audio_refs and not ref_mode:
            raise RuntimeError('当前首帧 Workflow 不支持人物参考音频，请使用 H3 多参考工作流')
        condition = _node(workflow, "MiniMaxH3ReferenceToVideo" if ref_mode else "MiniMaxH3ImageToVideo")["inputs"]
        from .policy import MAX_IMAGE_REFERENCES
        if ref_mode and len(references or []) > MAX_IMAGE_REFERENCES:
            raise RuntimeError(f"多图参考模式每段最多 {MAX_IMAGE_REFERENCES} 张参考图")
        if not ref_mode and len(references or []) > 1:
            raise RuntimeError("首帧模式只支持一张图，请使用多图参考工作流")
        condition.update({"prompt": prompt, "width": width, "height": height, "length": length})
        seed_value = int(seed if seed is not None else int.from_bytes(hashlib.sha256((name + prompt).encode()).digest()[:8], "big"))
        selflift = bool(_nodes(workflow, "SelfLiftH3Sampler"))
        if selflift:
            _node(workflow, "SelfLiftH3Sampler")["inputs"]["seed"] = seed_value
            _node(workflow, "VHS_VideoCombine")["inputs"]["filename_prefix"] = "drama_workbench/" + _safe_filename(name)
        else:
            _node(workflow, "RandomNoise")["inputs"]["noise_seed"] = seed_value
            _node(workflow, "SaveVideo")["inputs"]["filename_prefix"] = "drama_workbench/" + _safe_filename(name)
        workflow = {key: node for key, node in workflow.items() if node.get("class_type") != "SaveAnimatedWEBP"}
        used_reference = None
        used_references = []
        if ref_mode:
            for key in list(condition):
                if key.startswith("ref_images."):
                    del condition[key]
            condition["ref_image_size"] = "match"
        for index, relative in enumerate(references or []):
            candidate = (project_dir / relative).resolve()
            if project_dir.resolve() not in candidate.parents or not candidate.is_file() or candidate.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                raise RuntimeError("参考图片不存在或格式不支持，请重新选择资产")
            uploaded = self.client.upload_image(candidate)
            load_id = str(90 + index)
            while load_id in workflow:
                load_id = str(int(load_id) + 1)
            workflow[load_id] = {"class_type": "LoadImage", "inputs": {"image": uploaded}}
            condition[f"ref_images.ref_image_{index}" if ref_mode else "first_frame"] = [load_id, 0]
            used_references.append(relative)
            used_reference = used_reference or relative
        if ref_mode:
            wire_h3_audio_references(self.client, workflow, condition, audio_refs)
        prompt_id = self.client.submit(workflow)
        history = self.client.wait(prompt_id, timeout=3600)
        outputs = [item for item in self.client.output_files(history)
                   if Path(item["filename"]).suffix.lower() in {".mp4", ".webm", ".mov", ".mkv"}]
        if not outputs:
            raise RuntimeError("ComfyUI 已完成任务，但没有返回视频")
        suffix = Path(outputs[0]["filename"]).suffix.lower() or ".mp4"
        rel = Path("media") / "videos" / f"comfy-{_slug(prompt_id + name)}{suffix}"
        self.client.download(outputs[0], project_dir / rel)
        previews = [item for item in self.client.output_files(history)
                    if Path(item["filename"]).suffix.lower() in {".webp", ".gif", ".png", ".jpg", ".jpeg"}]
        poster_rel = None
        if previews:
            poster_suffix = Path(previews[0]["filename"]).suffix.lower() or ".webp"
            poster_rel = Path("media") / "videos" / f"comfy-{_slug(prompt_id + name)}-preview{poster_suffix}"
            self.client.download(previews[0], project_dir / poster_rel)
        return GenerationResult(str(rel).replace("\\", "/"),
                                str(poster_rel).replace("\\", "/") if poster_rel else None,
                                "comfyui-minimax-h3", {
            "prompt_id": prompt_id, "seed": seed_value, "width": width, "height": height,
            "length": length, "fps": 24, "duration": duration, "workflow": self.workflow_path,
            "reference": used_reference, "references": used_references, "reference_mode": "ref2v" if ref_mode else "first_frame",
            "sampler": "selflift" if selflift else "standard", "source_file": outputs[0]["filename"],
            "audio_references": [{key: value for key, value in ref.items() if key != 'absolute_path'} for ref in audio_refs]
        })
