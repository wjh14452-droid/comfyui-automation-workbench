"""Coordinator diagnostics without exception values, source text or credentials."""
import re
import time
import traceback
import uuid
from pathlib import Path


def coordinator_error(exc, flow, build_id):
    frames = [{'file':Path(f.filename).name, 'line':f.lineno, 'function':f.name}
              for f in traceback.extract_tb(exc.__traceback__)[-12:]]
    result = {'id':uuid.uuid4().hex[:12], 'at':time.time(), 'build_id':build_id,
              'type':type(exc).__name__, 'project_id':flow.get('project_id'),
              'flow_id':flow.get('id'), 'stage':flow.get('stage'),
              'job_id':flow.get('job_id'), 'frames':frames}
    code = getattr(exc, 'code', None)
    if isinstance(code, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}', code):
        result['code'] = code
    # Arbitrary exception arguments may contain credentials or original scripts.
    # A simple missing field is useful for migrations and safe to identify.
    if isinstance(exc, KeyError) and exc.args and isinstance(exc.args[0], str):
        key = exc.args[0]
        if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,79}', key) and not re.search(r'key|token|secret|password|authorization', key, re.I):
            result['missing_field'] = key
    return result


def coordinator_message(diagnostic):
    location = diagnostic['frames'][-1] if diagnostic.get('frames') else None
    point = f"，{location['file']}:{location['line']}" if location else ''
    return f"自动流程推进失败（本地 {diagnostic['type']}{point}），诊断编号 {diagnostic['id']}；已保留任务和结果。"
