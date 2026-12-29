"""Memory admission for the dedicated local H3 service."""
import os

from ..local_runtime import read_config
from .policy import DEFAULT_HOST_MEMORY_GIB, PAGEFILE_LIMIT_GIB
from .v2_h3_two_stage import _available_commit_gib, _system_memory_gib

# Leave room for decoding allocations above the in-flight emergency floor.
START_AVAILABLE_GIB = DEFAULT_HOST_MEMORY_GIB + 4
START_COMMIT_GIB = 12
MEMORY_RETRY_COOLDOWN_SECONDS = 45


def is_decode_oom(error, sample_id):
    if not sample_id:
        return False
    for item in getattr(error, 'comfy_messages', ()):
        if not isinstance(item, (list, tuple)) or len(item)!=2 or item[0]!='execution_error':
            continue
        detail = item[1]
        if (isinstance(detail, dict) and detail.get('prompt_id')==sample_id
                and detail.get('node_type')=='VAEDecodeTiled'
                and 'DefaultCPUAllocator: not enough memory' in str(detail.get('exception_message',''))):
            return True
    return False


def managed_h3_endpoint(root):
    config = read_config(root)
    if config.get('enabled') and config.get('port'):
        return 'http://127.0.0.1:' + str(config['port'])
    return None


def commit_available():
    if os.name != 'nt':
        return None
    try:
        return _available_commit_gib()
    except OSError:
        return None


def memory_wait_reason():
    if os.name != 'nt':
        return None
    try:
        available, pagefile = _system_memory_gib()
        commit = _available_commit_gib()
    except OSError:
        return '暂时无法读取主机内存，等待恢复后续接。'
    if available < START_AVAILABLE_GIB:
        return f'主机可用内存 {available:.2f} GiB，等待回升至 {START_AVAILABLE_GIB} GiB 后续接。'
    if commit < START_COMMIT_GIB:
        return f'系统剩余可提交内存 {commit:.2f} GiB，等待回升至 {START_COMMIT_GIB} GiB 后续接。'
    if pagefile > PAGEFILE_LIMIT_GIB:
        return f'页面文件已用 {pagefile:.2f} GiB，等待降至 {PAGEFILE_LIMIT_GIB} GiB 后续接。'
    return None
