"""Install pinned ComfyUI weights. Uses the standard library and never loads a checkpoint."""
import argparse
import hashlib
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import shutil
import sys
import time
from urllib import error, request

ROOT = Path(__file__).resolve().parents[1]
CATALOG = json.loads((ROOT / "weights/catalog.json").read_text(encoding="utf-8"))
BLOCK = 4 << 20


def digest_at(stream, begin, size):
    stream.seek(begin)
    h = hashlib.sha256()
    while size:
        data = stream.read(min(BLOCK, size))
        if not data:
            raise EOFError("文件短于预期")
        h.update(data)
        size -= len(data)
    return h.hexdigest()


def matches(path, row):
    if not path.is_file() or path.stat().st_size != row["size"]:
        return False
    with path.open("rb") as f:
        return digest_at(f, 0, row["size"]) == row["sha256"]


def safe_path(base, relative):
    dest = (base / relative).resolve()
    if not dest.is_relative_to(base.resolve()):
        raise ValueError("模型路径越界")
    return dest


def transfer(f, start, part, url, label):
    """Resume a single remote file at its own offset in the final local stream."""
    size = part["size"]
    for attempt in range(4):
        end = f.seek(0, os.SEEK_END)
        have = end - start
        if have < 0:
            raise ValueError("缺少先前的分卷")
        if have >= size:
            if digest_at(f, start, size) == part["sha256"]:
                print("复用已完成部分", label)
                return
            f.truncate(start)
            have = 0
        headers = {"Accept-Encoding": "identity", "User-Agent": "ComfyUI-Workbench-Weights/1"}
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            with request.urlopen(request.Request(url, headers=headers), timeout=120) as r:
                if not r.geturl().startswith("https://"):
                    raise ValueError("下载链接必须使用 HTTPS")
                if r.status == 206:
                    if r.headers.get("Content-Range") != f"bytes {have}-{size - 1}/{size}":
                        raise ValueError("上游返回的续传范围不匹配")
                elif r.status == 200:
                    have = 0
                    f.truncate(start)
                else:
                    raise OSError(f"HTTP {r.status}")
                if r.headers.get("Content-Length") is not None and int(r.headers["Content-Length"]) != size - have:
                    raise ValueError("上游文件大小与清单不符")
                f.seek(start + have)
                last = 0
                while have < size:
                    data = r.read(min(BLOCK, size - have))
                    if not data:
                        raise OSError("下载提前中断")
                    f.write(data)
                    have += len(data)
                    if have < size and time.monotonic() - last >= 2:
                        print(f"\r{label}  {have / size:6.1%}", end="", flush=True)
                        last = time.monotonic()
                print(f"\r{label}  100%   ")
            if digest_at(f, start, size) != part["sha256"]:
                f.truncate(start)
                raise ValueError("文件内容校验失败，请核对下载源")
            return
        except error.HTTPError as exc:
            if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == 3:
                raise OSError(f"{label} 下载失败，HTTP {exc.code}") from None
        except (OSError, EOFError, IncompleteRead) as exc:
            if attempt == 3:
                raise OSError(f"{label} 连接中断，已保留下载进度") from exc
        time.sleep(2 ** attempt)


def install(row, dest, upstream=False):
    if dest.exists():
        raise FileExistsError("已有同名文件，内容不匹配，保留原文件")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{row['sha256'][:12]}.partial")
    if tmp.is_symlink() or (tmp.exists() and (not tmp.is_file() or tmp.stat().st_nlink != 1)):
        raise ValueError("临时路径异常")
    done = tmp.stat().st_size if tmp.exists() else 0
    if done > row["size"]:
        raise ValueError(f"临时文件超出预期大小，保留原文件 {tmp.name}")
    if shutil.disk_usage(dest.parent).free < row["size"] - done:
        raise OSError("模型目录空间不足")
    if row.get("bundled"):
        src = safe_path(ROOT, row["bundled"])
        if not matches(src, row):
            raise OSError("仓库自带的文件缺失或无效，请重新获取源码")
        if src == dest:
            return
        shutil.copyfile(src, tmp)
    else:
        with tmp.open("r+b" if tmp.exists() else "x+b") as f:
            if row.get("assets") and not upstream:
                offset = 0
                for part in row["assets"]:
                    transfer(f, offset, part, CATALOG["release"] + part["name"], part["name"])
                    offset += part["size"]
            else:
                if not row["source"].startswith("https://huggingface.co/"):
                    raise ValueError("无法识别权重来源")
                transfer(f, 0, row, row["source"], dest.name)
    if not matches(tmp, row):
        raise ValueError("整文件 SHA-256 不符，未安装")
    if dest.exists():
        raise FileExistsError("已有同名文件，未覆盖")
    if os.name == "nt":
        tmp.rename(dest)
    else:
        os.link(tmp, dest)
        tmp.unlink()


def choose_target(args):
    value = args.comfy
    if value is None:
        config = ROOT / "data" / "workbench" / "local_runtime.json"
        if config.is_file():
            value = json.loads(config.read_text("utf-8-sig")).get("comfy_dir") or None
    if not value and args.interactive:
        value = input("输入 ComfyUI 根目录（包含 main.py）> ").strip().strip('"')
    if not value:
        raise ValueError("请用 --comfy 指定 ComfyUI 根目录")
    base = Path(value).expanduser().resolve()
    if not (base / "main.py").is_file():
        raise ValueError("目录中没有 ComfyUI 的 main.py，请核对路径")
    return base / "models"


def main(argv=None):
    parser = argparse.ArgumentParser(description="工作台模型权重安装与校验")
    parser.add_argument("--comfy", help="ComfyUI 根目录，包含 main.py")
    parser.add_argument("--group", choices=["public", "image", "video", "subtitle", "all"], default="public")
    parser.add_argument("--check", action="store_true", help="只校验本地文件")
    parser.add_argument("--interactive", action="store_true", help="交互选择模型")
    parser.add_argument("--upstream", action="store_true", help="公开大权重也从原发布方下载")
    parser.add_argument("--authorized", action="store_true", help="已确认所选上游模型的用途、地区和许可范围")
    args = parser.parse_args(argv)
    if args.interactive:
        print("1 公开组件   2 生图   3 视频   4 去字幕   5 全部   6 只校验全部")
        sel = input("选择编号 [1] > ").strip() or "1"
        if sel not in {"1","2","3","4","5","6"}:
            raise ValueError("无效编号")
        args.group = ["public", "image", "video", "subtitle", "all", "all"][int(sel)-1]
        args.check = sel == "6"
    target = None if args.group == "subtitle" else choose_target(args)
    rows = [r for r in CATALOG["files"] if args.group in ("all", r["group"])
            or (args.group == "public" and (r.get("bundled") or r.get("assets")))]
    print(f"所选范围共 {len(rows)} 个权重，约 {sum(r['size'] for r in rows) / 1e9:.2f} GB。")
    if target:
        print("ComfyUI 模型目录", target)
    pending = []
    failed = 0
    for row in rows:
        base = ROOT / "addons/subtitles/models" if row["group"] == "subtitle" else target
        dst = safe_path(base, row["path"])
        if matches(dst, row):
            print("校验通过", dst.name)
        elif dst.exists():
            print("文件不同，已保留", dst)
            failed += 1
        elif args.check or row["group"] == "subtitle":
            print("缺少", dst)
            failed += 1
        else:
            pending.append((row, dst))
    restricted = {r["license"] for r, _ in pending if not r.get("bundled") and not r.get("assets")}
    if restricted:
        print("请核对 weights/NOTICE.md 中的上游许可。")
        if "Qwen-Research" in restricted:
            print("Qwen Image 2.1 研究许可仅限非商业研究或评估，商用需另行授权。")
            print("https://huggingface.co/Qwen/Qwen-Image-2.1/blob/main/LICENSE")
        if restricted.intersection(("MiniMax-H3","H3-LoRA")):
            print("MiniMax H3 社区许可排除欧盟、英国、韩国和美国。请确认用途、地区和 LoRA 条款。")
            print("https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE")
            print("https://huggingface.co/lightx2v/Minimax-h3-Turbo")
        if args.interactive and not args.authorized:
            args.authorized = input("符合所选模型的授权条件时输入 YES，否则仅处理公开组件 > ").strip() == "YES"
    for row, dst in sorted(pending, key=lambda x: x[0]["size"]):
        if row["license"] in restricted and not args.authorized:
            print("未确认授权，跳过", dst.name)
            failed += 1
            continue
        try:
            print("安装", dst.name)
            install(row, dst, args.upstream)
            print("校验通过", dst.name)
        except (OSError, ValueError, EOFError) as e:
            print("未安装", dst.name, str(e))
            failed += 1
    print(f"已就绪 {len(rows)-failed}/{len(rows)}，未就绪 {failed}。")
    return int(bool(failed))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
