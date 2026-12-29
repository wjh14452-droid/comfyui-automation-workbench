"""Deliver imports from the development workbench to its project Agent."""
import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import closing

if __package__:
    from . import library_images
    from .isolated_paths import ROOT, UI_PORT, WORKBENCH_PORT
else:
    import library_images
    from isolated_paths import ROOT, UI_PORT, WORKBENCH_PORT


def settings(engine,port):
    if (not os.environ.get('R52_AGENT_ROOT') or engine.store.root.resolve()!=ROOT/'数据'
            or port!=WORKBENCH_PORT or port==UI_PORT):
        return None
    return {'session_url':f'http://127.0.0.1:{UI_PORT}/',
            'reference_libraries':[{'id':library_images.SOURCE_PROJECT_ID,'name':'本地资产库'}]}


def create(engine,body,configuration):
    from backend.store import FlowError
    if not configuration:
        raise FlowError('AGENT_DISABLED','当前工作台未启用项目 Agent。',409)
    options=body['agent_import']
    if not isinstance(options,dict):
        raise FlowError('INVALID_AGENT_IMPORT','项目 Agent 导入参数无效。',422)
    try:
        request_id=uuid.UUID(options['request_id']).hex
    except (AttributeError,ValueError,KeyError,TypeError):
        raise FlowError('INVALID_AGENT_IMPORT','项目 Agent 导入编号无效。',422)
    reference=options.get('reference_project_id')
    if reference is not None and reference not in [library['id'] for library in configuration['reference_libraries']]:
        raise FlowError('UNKNOWN_REFERENCE_LIBRARY','参考资产库不存在。',422)
    fields={k:v for k,v in body.items() if k!='agent_import'}
    fingerprint=hashlib.sha256(json.dumps([fields,reference],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    # Engine.create shares the caller's project_write transaction. Both the native
    # project and the request survive a process exit, even before the HTTP reply.
    with engine.store.project_write(None):
        db=engine.store.connection
        db.execute("""CREATE TABLE IF NOT EXISTS native_agent_imports(
            request_id TEXT PRIMARY KEY,project_id TEXT NOT NULL UNIQUE,run_id TEXT NOT NULL UNIQUE,
            reference_project_id TEXT,ui_port INTEGER NOT NULL,fingerprint TEXT NOT NULL)""")
        previous=db.execute('SELECT * FROM native_agent_imports WHERE request_id=?',(request_id,)).fetchone()
        if previous:
            if fingerprint!=previous['fingerprint']:
                raise FlowError('IMPORT_REQUEST_CONFLICT','同一导入编号已用于另一份稿件。',409)
            row=db.execute('SELECT document FROM projects WHERE id=?',(previous['project_id'],)).fetchone()
            if not row or json.loads(row[0]).get('deleted_at'):
                raise FlowError('IMPORT_PROJECT_DELETED','导入的项目已删除。',410)
            project=engine._detail_from_db(json.loads(row[0]))
            run_id=previous['run_id']
        else:
            project=engine.create(fields)
            run_id=uuid.uuid4().hex
            db.execute('INSERT INTO native_agent_imports VALUES(?,?,?,?,?,?)',
                       (request_id,project['id'],run_id,reference,UI_PORT,fingerprint))
        return {**project,'agent_workflow':{'project_id':project['id'],'run_id':run_id,
                                             'reference_project_id':reference}}


def requests(already_claimed=()):
    database=ROOT/'数据'/'r52.sqlite3'
    if not os.environ.get('R52_AGENT_ROOT') or not database.is_file():
        return []
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
        db.row_factory=sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_agent_imports'").fetchone():
            return []
        return db.execute("""SELECT i.project_id,i.run_id,i.reference_project_id FROM native_agent_imports i
                             JOIN projects p ON p.id=i.project_id WHERE i.ui_port=?
                             AND i.run_id NOT IN (SELECT value FROM json_each(?))
                             AND coalesce(json_extract(p.document,'$.deleted_at'),'')='' ORDER BY i.rowid""",
                          (UI_PORT,json.dumps(list(already_claimed)))).fetchall()
