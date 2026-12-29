"""Project chats. Existing rows belong to the project's original chat."""
import re
from fastapi import HTTPException


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS project_chats(
        project_id TEXT NOT NULL, id TEXT NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(project_id,id))""")
    for table in ('messages','runs'):
        if 'chat_id' not in {r[1] for r in db.execute(f'PRAGMA table_info({table})')}:
            db.execute(f"ALTER TABLE {table} ADD COLUMN chat_id TEXT NOT NULL DEFAULT 'main'")
        db.execute(f'CREATE INDEX IF NOT EXISTS {table}_by_chat ON {table}(project_id,chat_id)')


def require(db, pid, chat_id):
    if chat_id!='main' and not db.execute(
        'SELECT 1 FROM project_chats WHERE project_id=? AND id=?',(pid,chat_id)
    ).fetchone():
        raise HTTPException(404,'这个项目里没有这条聊天。')


def create(db, pid, chat_id):
    if not isinstance(chat_id,str) or not re.fullmatch(r'[a-f0-9]{32}',chat_id):
        raise HTTPException(400,'聊天编号无效。')
    db.execute('INSERT INTO project_chats(project_id,id) VALUES(?,?) ON CONFLICT DO NOTHING',(pid,chat_id))
    return {'id':chat_id}


def listing(db, pid):
    rows=db.execute("""WITH threads(id,created) AS (
        SELECT 'main','' UNION ALL SELECT id,created FROM project_chats WHERE project_id=?
    ) SELECT id,
        (SELECT substr(content,1,80) FROM messages WHERE project_id=? AND chat_id=threads.id AND role='user'
         ORDER BY messages.id LIMIT 1) AS first_message
        FROM threads ORDER BY max(created, coalesce((SELECT m.created FROM messages m
        WHERE m.project_id=? AND m.chat_id=threads.id ORDER BY m.id DESC LIMIT 1),'')) DESC, id""",(pid,pid,pid))
    return [{'id':r[0],'title':' '.join((r[1] or '').split())[:36] or
             ('项目聊天' if r[0]=='main' else '新聊天')} for r in rows]
