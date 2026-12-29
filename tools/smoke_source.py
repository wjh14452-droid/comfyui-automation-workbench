"""Local smoke check with blank data and a synthetic draft, no model calls."""
from pathlib import Path
import json
import re
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.build_info import BUILD_ID
from backend.langgraph_runtime import activate
from backend.server import build_engine, create_server
from backend.worker import Worker


def main():
    if not activate():
        raise RuntimeError("请先安装 requirements.txt 中的文本流程依赖。")
    work = ROOT / "tests" / "work"
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="source-smoke-", dir=work) as tmp:
        engine, domains = build_engine(tmp, "managed")
        host = create_server(engine, ROOT / "web", 0, domains)
        thread = threading.Thread(target=host.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{host.server_port}"
        local = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def fetch(route, body=None):
            data = None if body is None else json.dumps(body).encode()
            req = urllib.request.Request(origin + route, data, {"Content-Type": "application/json"})
            with local.open(req, timeout=8) as response:
                return response.read()

        try:
            end = time.monotonic() + 15
            while not host.server.started and time.monotonic() < end:
                time.sleep(0.05)
            assert host.server.started, "Server did not start"
            assert json.loads(fetch("/api/health"))["build_id"] == BUILD_ID
            home = fetch("/").decode()
            assets = re.findall(r'(?:src|href)="(/flow/assets/[^"]+)"', home)
            assert any(url.endswith(".js") for url in assets)
            for url in assets:
                content = fetch(url)
                assert content
                if url.endswith(".js"):
                    assert BUILD_ID.encode() in content
            for path in ("/assets/workbench.svg", "/assets/theme/scene.svg"):
                assert b"<svg" in fetch(path)
            with Worker(engine) as worker:
                worker.run_once()
                bootstrap = json.loads(fetch("/api/workbench/bootstrap"))
                assert bootstrap["worker"]["available"]
                assert not bootstrap.get("projects")
                fetch("/api/flow/projects", {
                    "source_kind": "production_draft", "name": "车站练习",
                    "project_type": "domestic", "dialogue_language": "zh",
                    "source_text": "第1集\n1-1 车站 日 外\n△ 风吹起站台上的纸飞机。\n小林：下一班车快到了。\n",
                    "start_text_analysis": False,
                })
                with engine.store.read_context():
                    db = engine.store.connection
                    row = db.execute("SELECT document FROM projects").fetchone()
                    assert row and len(json.loads(row[0])["episodes"]) == 1
                    assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
                assert not worker._may_have_work(worker._scheduling_signature())
            print(f"PASS {BUILD_ID} | web, worker, draft import, empty queue")
        finally:
            host.shutdown()
            thread.join(15)
            host.server_close()


if __name__ == "__main__":
    main()
