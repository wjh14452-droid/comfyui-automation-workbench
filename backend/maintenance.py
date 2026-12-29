"""Application coordination only; package application belongs to Velopack."""
from pathlib import Path
from .store import FlowError


def active(home):
    # Presence fails closed, including malformed/interrupted maintenance receipts.
    return (Path(home)/'updates'/'maintenance.json').exists()


def require_writable(home):
    if active(home):
        raise FlowError('UPDATE_MAINTENANCE', '正在更新维护，暂不接受业务修改或新任务；原任务与数据保留。', 423)
