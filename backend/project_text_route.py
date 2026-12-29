"""Compatibility for callers of the former second text-workflow entry."""
from .store import FlowError


def selected(db, pid):
    return 'auto'


def require(db, pid, mode):
    if mode != 'auto':
        raise FlowError('AGENT_REPAIR_ONLY','请用工作台执行文本流程，遇到报错时可交给 Agent 处理。',409)


def change(engine, pid, body):
    with engine.store.read_context():
        if not engine.store.connection.execute("SELECT 1 FROM projects WHERE id=? AND coalesce(json_extract(document,'$.deleted_at'),'')=''",(pid,)).fetchone():
            raise FlowError('NOT_FOUND','项目不存在。',404)
        mode = body.get('mode')
        if mode not in ('auto','agent'):
            raise FlowError('INVALID_TEXT_ROUTE','请选择工作台文本流程。',422)
        require(engine.store.connection,pid,mode)
        return {'mode':'auto'}
