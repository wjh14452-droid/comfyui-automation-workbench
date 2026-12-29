"""Shared paths and loopback endpoints of one isolated workbench installation."""
import os
from pathlib import Path

PREVIOUS_DEFAULT_ROOT = Path(__file__).resolve().parents[1] / "agent-sandbox"
ROOT = Path(os.environ.get("R52_AGENT_ROOT", PREVIOUS_DEFAULT_ROOT)).resolve()
FORMAL_CONFIG = Path(os.environ.get("R52_AGENT_WORKBENCH_DATA") or os.environ.get("R52_AGENT_SOURCE_DIR") or Path(__file__).resolve().parents[1] / "data").resolve()
PROJECT_HOME_OVERRIDE = os.environ.get('R52_AGENT_WORKBENCH_DATA')
INTEGRATED = bool(PROJECT_HOME_OVERRIDE)
PROJECT_DATA = Path(PROJECT_HOME_OVERRIDE).resolve(strict=True) if INTEGRATED else ROOT/'数据'
PROFILE_DATA = ROOT/'配置' if INTEGRATED else PROJECT_DATA
if INTEGRATED and (ROOT != PROJECT_DATA/'workbench'/'project-agent' or not (PROJECT_DATA/'r52.sqlite3').is_file()):
    raise ValueError('正式 Agent 必须由工作台启动并使用专用配置目录')
if not INTEGRATED and ROOT.is_relative_to(FORMAL_CONFIG.resolve()):
    raise ValueError("隔离工作目录与正式数据目录重叠")
DB = PROJECT_DATA/'r52.sqlite3' if INTEGRATED else ROOT/"10_项目会话与恢复验证"/"agent_interface.sqlite3"
CANDIDATES = (ROOT if INTEGRATED else DB.parent)/"candidate_workspace"
LEGACY_CANDIDATES = CANDIDATES if INTEGRATED else PREVIOUS_DEFAULT_ROOT/"10_项目会话与恢复验证"/"candidate_workspace"
WORKBENCH_PORT = int(os.environ.get("R52_AGENT_WORKBENCH_PORT", 59025))
UI_PORT = int(os.environ.get("R52_AGENT_UI_PORT", 59026))
if UI_PORT in (59024, WORKBENCH_PORT) or (not INTEGRATED and WORKBENCH_PORT == 59024):
    raise ValueError("59024 为 R52 正式工作台端口，请指定独立开发版端口")
BASE = f"http://127.0.0.1:{WORKBENCH_PORT}"
