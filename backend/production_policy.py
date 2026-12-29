"""Production entry points never fall back to simulated providers.

Explicitly injected fixture engines belong only to developer offline regression.
The server/worker command lines do not expose a fixture runtime.
"""
from .store import FlowError


def production(engine):
    return getattr(engine.provider, 'execution_policy', None) in ('managed', 'configured', 'real')


def require_real(engine, mode):
    if production(engine) and mode != 'real':
        raise FlowError('PRODUCTION_REAL_ONLY', '正式工作台仅支持真实接口，离线模拟入口已移除。', 422)
