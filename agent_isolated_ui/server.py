"""Project Agent, with a repair role when hosted by the workbench."""
import json, os, re, sqlite3, sys, threading, time, uuid
from collections import Counter
from contextlib import asynccontextmanager, closing
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from openai import APIStatusError
from deepagents import create_deep_agent
import uvicorn

if __package__:
    from . import chat_memory, chats, duplicate_assets, library_images, media_tools, native_imports, production, skill_changes
    from .isolated_paths import BASE, DB, INTEGRATED, PROFILE_DATA, PROJECT_DATA, ROOT, UI_PORT, WORKBENCH_PORT
else:
    import chat_memory, chats, duplicate_assets, library_images, media_tools, native_imports, production, skill_changes
    from isolated_paths import BASE, DB, INTEGRATED, PROFILE_DATA, PROJECT_DATA, ROOT, UI_PORT, WORKBENCH_PORT

os.environ['LANGSMITH_TRACING'] = 'false'
WORKBENCH = ROOT
STAGES = {'analysis':'剧本分析', 'assets':'资产匹配', 'relationships':'场次关系', 'storyboard':'分镜', 'video_prompts':'视频提示词'}
PAGE_OWNER = f'agent-page:{UI_PORT}'
REFERENCE_LIBRARIES = {} if INTEGRATED else {library_images.SOURCE_PROJECT_ID: '本地资产库'}
DEFAULT_REPLY_STYLE = ('用五岁小孩也听得懂的短句。先回答我问的事。汇报进度时，说清第几集、第几段、什么做好了。'
                       '如果要我帮忙，只告诉我下一步要做什么。')
REASONING_EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max', 'ultra')

def reply_style(conn, pid):
    row = conn.execute('SELECT content FROM reply_preferences WHERE project_id=?', (pid,)).fetchone()
    return row['content'] if row else DEFAULT_REPLY_STYLE

@asynccontextmanager
async def lifespan(app):
    runtime.start()
    try:
        yield
    finally:
        runtime.close()

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
if INTEGRATED:
    from . import interface_settings, workbench_failures
    from backend.agent_recovery import enable_automatic
    from backend.project_agent import INTEGRATION_BUILD, instance_id
    interface_settings.install(app)

def connect():
    c=sqlite3.connect(DB,timeout=20); c.row_factory=sqlite3.Row
    return c


def _recover_skill_compatibility(conn, boot_id):
    """Resume only the affected owned run after installing the compatible Skill modules."""
    conn.execute("""CREATE TABLE IF NOT EXISTS workflow_compatibility_recoveries(
        run_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, change_id TEXT NOT NULL,
        boot_id TEXT NOT NULL, reason TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP)""")
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='skill_changes'").fetchone():
        return
    candidates=conn.execute("""SELECT r.id,r.project_id,s.change_id FROM runs r JOIN skill_changes s
        ON s.project_id=r.project_id AND s.status='pending'
        WHERE r.owner=? AND r.stage='workflow' AND r.state='unknown' AND r.error=?
        AND r.rowid=(SELECT max(rowid) FROM runs WHERE owner=? AND project_id=r.project_id AND stage='workflow')
        AND NOT EXISTS(SELECT 1 FROM runs active WHERE active.project_id=r.project_id AND active.state='running')
        AND NOT EXISTS(SELECT 1 FROM workflow_compatibility_recoveries recovery WHERE recovery.run_id=r.id)
        ORDER BY s.rowid""",(PAGE_OWNER,"'unreviewed_predecessors'",PAGE_OWNER)).fetchall()
    for item in candidates:
        rid,pid,change_id=item
        updated=conn.execute("UPDATE runs SET state='running',error=NULL WHERE id=? AND state='unknown'",(rid,)).rowcount
        if updated:
            conn.execute("""INSERT INTO workflow_compatibility_recoveries(run_id,project_id,change_id,boot_id,reason)
                VALUES(?,?,?,?,?)""",(rid,pid,change_id,boot_id,'startup: skill change schema compatibility'))

def init():
    DB.parent.mkdir(parents=True,exist_ok=True)
    with closing(connect()) as c, c:
        c.executescript('''CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,project_id TEXT NOT NULL,role TEXT NOT NULL,content TEXT NOT NULL,created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS settings(project_id TEXT NOT NULL,stage TEXT NOT NULL,content TEXT NOT NULL,PRIMARY KEY(project_id,stage));
        CREATE TABLE IF NOT EXISTS reply_preferences(project_id TEXT PRIMARY KEY,content TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,project_id TEXT NOT NULL,stage TEXT NOT NULL,state TEXT NOT NULL,error TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE UNIQUE INDEX IF NOT EXISTS one_running_per_project ON runs(project_id) WHERE state='running';''')
        c.executescript('''
            CREATE TABLE IF NOT EXISTS agent_model_choices(project_id TEXT PRIMARY KEY, profile_id TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS agent_run_models(run_id TEXT PRIMARY KEY, profile_id TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS agent_reasoning_choices(
                project_id TEXT NOT NULL, profile_id TEXT NOT NULL, config_revision INTEGER NOT NULL,
                effort TEXT NOT NULL, PRIMARY KEY(project_id, profile_id));
            CREATE TABLE IF NOT EXISTS agent_run_reasoning(
                run_id TEXT PRIMARY KEY, profile_id TEXT NOT NULL, config_revision INTEGER NOT NULL, effort TEXT);
            CREATE TABLE IF NOT EXISTS agent_run_activity(
                run_id TEXT PRIMARY KEY, step TEXT NOT NULL, activity TEXT NOT NULL,
                model_calls INTEGER NOT NULL, started_at REAL NOT NULL, updated_at REAL NOT NULL);
            CREATE TRIGGER IF NOT EXISTS capture_agent_model AFTER INSERT ON runs BEGIN
                INSERT INTO agent_run_models(run_id,profile_id)
                SELECT NEW.id,profile_id FROM agent_model_choices WHERE project_id=NEW.project_id;
            END;
        ''')
        c.execute('''CREATE TABLE IF NOT EXISTS workflow_steps(
            project_id TEXT, episode_id TEXT, stage TEXT, segment_id TEXT, source_hash TEXT,
            receipt TEXT, PRIMARY KEY(project_id,episode_id,stage,segment_id))''')
        chats.initialize(c)
        c.execute('''CREATE TABLE IF NOT EXISTS duplicate_chat_scans(project_id TEXT,chat_id TEXT,
            version INTEGER NOT NULL,pairs TEXT NOT NULL,PRIMARY KEY(project_id,chat_id))''')
        chat_memory.initialize(c)
        production.initialize(c)
        columns={row['name'] for row in c.execute('PRAGMA table_info(runs)')}
        for column in ('owner','reference_project_id','trigger','resume_from'):
            if column not in columns:
                c.execute(f'ALTER TABLE runs ADD COLUMN {column} TEXT')
        c.execute('''CREATE TABLE IF NOT EXISTS workflow_dispatches(
            id INTEGER PRIMARY KEY,run_id TEXT NOT NULL,project_id TEXT NOT NULL,
            boot_id TEXT NOT NULL,kind TEXT NOT NULL,created TEXT DEFAULT CURRENT_TIMESTAMP)''')
        c.execute('CREATE INDEX IF NOT EXISTS dispatches_by_project ON workflow_dispatches(project_id,id)')
        c.execute('''CREATE TABLE IF NOT EXISTS workflow_skill_requests(
            change_id TEXT PRIMARY KEY,project_id TEXT NOT NULL,run_id TEXT NOT NULL)''')

def api(path, method='GET', body=None):
    headers={'Origin':BASE} if method!='GET' else {}
    r=httpx.request(method,BASE+path,json=body,headers=headers,timeout=40,trust_env=False)
    if r.status_code in (408,429) or r.is_server_error:
        r.raise_for_status()
    if r.is_error:
        try: detail=r.json()
        except Exception: detail={'message':r.text[:300]}
        raise ValueError(json.dumps(detail,ensure_ascii=False))
    return r.json()

def project(pid):
    if not re.fullmatch(r'PRJ_[a-zA-Z0-9]+',pid): raise ValueError('无效项目编号')
    return api('/api/flow/projects/'+pid)

def safe_id(value):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',value): raise ValueError('无效编号')
    return quote(value,safe='')

def text_registry():
    db = PROFILE_DATA/'r52.sqlite3'
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro', uri=True)) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()
    return (json.loads(row[0]) if row else {}).get('text_interfaces', {})


def active_text_profile():
    registry = text_registry()
    profile = registry.get('items', {}).get(registry.get('active_id'))
    return profile if profile and not profile.get('deleted') else {}


def selectable_profile(p):
    if not p or p.get('deleted') or p.get('status')!='PASSED' or not p.get('model') or not p.get('base_url'):
        return False
    ref=p.get('credential_ref') or ''
    return bool(p.get('api_key_configured') and re.fullmatch(r'[A-Za-z0-9_-]+',ref)
                and (PROFILE_DATA/'workbench'/'credentials'/(ref+'.dpapi')).is_file())


def reasoning_levels(profile):
    # Codex offers Ultra on some models separately from the public OpenAI API.
    host = urlsplit(profile.get('base_url') or '').hostname
    model = profile.get('model', '').casefold().rsplit('/', 1)[-1]
    if host == 'api.openai.com' or model in ('gpt-6-luna', 'gpt-5.6-luna'):
        return REASONING_EFFORTS[:-1]
    return REASONING_EFFORTS


def project_model_choice(db, pid, registry):
    row = db.execute('SELECT profile_id FROM agent_model_choices WHERE project_id=?', (pid,)).fetchone()
    selected = row['profile_id'] if row else None
    return selected, registry.get('items', {}).get(selected or registry.get('active_id'))


def project_reasoning(db, pid, profile):
    row = db.execute('SELECT effort FROM agent_reasoning_choices WHERE project_id=? AND profile_id=? '
                     'AND config_revision=?', (pid, profile['id'], profile.get('config_revision', 0))).fetchone()
    return row['effort'] if row and row['effort'] in reasoning_levels(profile) else None


def selected_run_profile(rid):
    with closing(connect()) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='agent_run_models' AND type='table'").fetchone():
            return None
        row=c.execute('''SELECT m.profile_id,r.config_revision,r.effort FROM agent_run_models m
            LEFT JOIN agent_run_reasoning r ON r.run_id=m.run_id AND r.profile_id=m.profile_id
            WHERE m.run_id=?''',(rid,)).fetchone()
    if not row:
        return None
    profile=text_registry().get('items',{}).get(row[0])
    revision=row['config_revision']
    if not selectable_profile(profile) or (revision is not None and revision!=profile.get('config_revision',0)):
        raise ValueError('所选模型已不可用，请重新验证接口或选择其他模型。')
    return {**profile, 'reasoning_effort': row['effort']}


def config(max_tokens=3000, *, profile=None):
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from backend.domains import _windows_unprotect
    p = active_text_profile() if profile is None else profile
    ref = p.get('credential_ref') or ''
    if INTEGRATED and not selectable_profile(p):
        raise ValueError('请先在 Agent 设置中验证接口并选用模型。')
    if not (p.get('base_url') and p.get('model') and re.fullmatch(r'[A-Za-z0-9_-]+', ref)):
        raise ValueError('请在开发版设置的“文本接口管理”中保存完整接口并设为当前。')
    try:
        encrypted = (PROFILE_DATA/'workbench'/'credentials'/(ref+'.dpapi')).read_bytes()
        key = _windows_unprotect(encrypted).decode('utf-8')
    except (OSError, RuntimeError, UnicodeError):
        raise ValueError('接口密钥不可用，请在 Agent 接口设置中重新保存。') from None
    base_url=p['base_url'].rstrip('/').removesuffix('/chat/completions')
    effort=p.get('reasoning_effort')
    if effort is not None and effort not in reasoning_levels(p):
        raise ValueError('当前接口不提供所选思考强度。')
    return ChatOpenAI(model=p['model'],base_url=base_url,api_key=key,timeout=240,max_retries=0,
                      max_tokens=max_tokens,use_responses_api=False,reasoning_effort=effort)


def reasoning_rejection(error):
    if not isinstance(error, APIStatusError) or error.status_code not in (400, 422):
        return None
    body=error.body if isinstance(error.body,dict) else {}
    description=' '.join(str(v) for v in (error.param, body.get('message'), error.message)).casefold()
    if any(field in description for field in ('reasoning_effort','reasoning.effort','reasoning effort')):
        return '服务商拒绝所选思考强度，请改用该接口支持的档位或选择接口默认，再重新发送。'
    return None

def message(pid,role,content,rid=None):
    with connect() as c:
        c.execute('''INSERT INTO messages(project_id,role,content,chat_id) VALUES(?,?,?,
                  coalesce((SELECT chat_id FROM runs WHERE id=? AND project_id=?),'main'))''',(pid,role,content,rid,pid))

def tools_for(pid):
    @tool
    def inspect_project() -> str:
        """读取当前项目的集数、资产清单、阶段状态和版本。"""
        p=project(pid)
        return json.dumps({'name':p['name'],'version':p['version'],'episodes':[{'id':e['id'],'title':e.get('title')} for e in p.get('episodes',[])], 'assets':p.get('assets',[]), 'steps':p.get('steps'), 'storyboard_episodes':list(p.get('storyboards',{}))},ensure_ascii=False)
    @tool
    def read_episode(episode_id: str) -> str:
        """读取当前项目指定集的原剧本、场次关系和已保存分镜。episode_id 例如 EP040。"""
        safe_id(episode_id); p=project(pid)
        e=next((x for x in p.get('episodes',[]) if x['id']==episode_id),None)
        if not e: return '该项目没有此集。'
        return json.dumps({'episode':e,'relationships':p.get('relationships',{}).get('episodes',{}).get(episode_id),'storyboard':p.get('storyboards',{}).get(episode_id)},ensure_ascii=False)
    @tool
    def read_prompt(episode_id: str, segment_id: str) -> str:
        """读取当前项目指定集和片段的工作台视频提示词，使用 EP040 和 SEG0006 一类的编号。"""
        path=f'/api/workbench/media/projects/{pid}/videos/{safe_id(episode_id)}/segments/{safe_id(segment_id)}/prompt'
        return json.dumps(api(path),ensure_ascii=False)
    @tool
    def read_video_prompt_rules(episode_id: str, segment_id: str) -> str:
        """读取指定集、指定段由工作台编译的实际视频提示词阶段规则；不提交任务。"""
        safe_id(episode_id); safe_id(segment_id)
        if str(WORKBENCH) not in sys.path: sys.path.insert(0,str(WORKBENCH))
        from backend.storyboard_expansion import request
        compiled=request(project(pid),episode_id,[segment_id])
        return json.dumps({'system':compiled['system']},ensure_ascii=False)
    @tool
    def replace_prompt_text(episode_id: str, segment_id: str, old_text: str, new_text: str) -> str:
        """用户要求修改指定片段时，将原文中唯一一次出现的 old_text 替换成 new_text 并通过工作台保存。"""
        path=f'/api/workbench/media/projects/{pid}/videos/{safe_id(episode_id)}/segments/{safe_id(segment_id)}/prompt'
        cur=api(path); txt=cur['editable_prompt']; count=txt.count(old_text) if old_text else 0
        if count!=1: return json.dumps({'saved':False,'reason':'原文必须恰好出现一次','matches':count},ensure_ascii=False)
        res=api(path,'PUT',{'expected_version':cur['project_version'],'base_input_sha256':cur['base_input_sha256'],'text':txt.replace(old_text,new_text,1)})
        return json.dumps({'saved':True,'project_version':res.get('project_version')},ensure_ascii=False)
    @tool
    def read_stage_skill(stage: str) -> str:
        """读取工作台现有阶段规则和本项目补充 Skill。stage 是 analysis、assets、relationships、storyboard 或 video_prompts。"""
        if stage not in STAGES: return '未知阶段'
        with connect() as c: row=c.execute('SELECT content FROM settings WHERE project_id=? AND stage=?',(pid,stage)).fetchone()
        mapping={'analysis':'arrange','assets':'assets','relationships':'plan_rel_batch','storyboard':'storyboard'}
        if stage in mapping:
            if str(WORKBENCH) not in sys.path: sys.path.insert(0,str(WORKBENCH))
            from backend import native
            baseline=native.baseline_skill_text(mapping[stage])
        else:
            baseline='视频提示词规则依赖具体项目及分段编译，请调用 read_video_prompt_rules 加载指定集和段的规则。'
        active=None
        if stage in ('assets','storyboard'):
            selected=next((s for s in api('/api/workbench/skills')['items'] if s.get('stage')==stage and s.get('enabled')),None)
            if selected and not selected.get('builtin'):
                active=api('/api/workbench/skills/'+safe_id(selected['id'])+'/content')
        bundle={'base':baseline,'active_workbench_skill':active,'project_supplement':row['content'] if row else ''}
        if stage=='assets':
            reference=library_images.selected_catalog_brief(pid,connect)
            if reference:
                bundle['reference_library']=reference
        return json.dumps(bundle,ensure_ascii=False)
    @tool
    def update_stage_skill(stage: str, content: str) -> str:
        """仅当用户要求修改规则时，保存当前项目指定阶段的完整补充 Skill；不会修改工作台内置规则。"""
        if stage not in STAGES: return '未知阶段'
        return json.dumps(save_skill(pid,stage,content),ensure_ascii=False)
    return [inspect_project,read_episode,read_prompt,read_video_prompt_rules,replace_prompt_text,read_stage_skill,update_stage_skill,
            *duplicate_assets.tools_for(pid,duplicate_assets.saved_project,connect)]

def media_review_ffmpeg():
    configured = os.environ.get('R52_AGENT_FFMPEG')
    path = Path(configured) if configured else ROOT / 'bin' / 'ffmpeg.exe'
    if not path.is_absolute() or not path.is_file():
        raise ValueError('独立开发版还没有可用的 FFmpeg，无法读取成片画面。')
    return path


_ACTIVITY_STEPS = {
    'inspect_project':'读取项目资料', 'read_episode':'读取剧本原文',
    'read_stage_skill':'读取阶段规则', 'read_workflow_context':'核对本阶段的原稿与绑定',
    'read_video_prompt_rules':'读取视频提示词规则',
    'confirm_import':'确认剧本导入', 'read_cast_source_page':'通读剧本查找人物',
    'inspect_cast_observations':'核对人物身份依据', 'read_cast_group':'核对本批人物身份',
    'save_cast_character':'保存已核对的人物', 'save_cast_group':'保存本批人物身份',
    'inspect_cast_grade_evidence':'读取人物分级依据',
    'record_cast_observations':'记录人物出场依据', 'submit_cast_grades':'整理角色身份与分级',
    'finish_series_cast':'保存全剧人物表', 'save_series_catalog':'保存全剧资产目录',
    'save_episode_analysis_batch':'按集保存剧本分析',
    'generate_native_candidate':'起草当前成果', 'put_candidate':'保存草稿',
    'inspect_candidate_dialogue':'核对对白原文与说话人',
    'commit_candidate':'提交已复核的草稿', 'commit_reviewed_stage':'保存已复核成果',
    'perform_step':'推进文本流程', 'finish':'核对全剧结果',
}


class RunActivity(BaseCallbackHandler):
    def __init__(self, run_id):
        self.run_id=run_id
        self.started_at=time.time()
        self.receiving=False
        self.last_receive_notice=0.0

    def record(self, activity, *, step=None, model_call=False):
        try:
            with closing(sqlite3.connect(DB,timeout=.35)) as c,c:
                c.execute('''INSERT INTO agent_run_activity(run_id,step,activity,model_calls,started_at,updated_at)
                    VALUES(?,?,?,?,?,?)
                    ON CONFLICT(run_id) DO UPDATE SET
                    step=coalesce(?,agent_run_activity.step),activity=excluded.activity,
                    model_calls=excluded.model_calls+CASE WHEN agent_run_activity.started_at=excluded.started_at
                        THEN agent_run_activity.model_calls ELSE 0 END,
                    started_at=excluded.started_at,updated_at=excluded.updated_at''',
                    (self.run_id,step or '',activity,int(model_call),self.started_at,time.time(),step))
        except sqlite3.OperationalError:
            # Progress can wait for the next event when the shared database is busy.
            pass

    def on_chat_model_start(self, serialized, messages, **kwargs):
        self.receiving=False
        self.record('等待模型回复',model_call=True)

    def on_llm_new_token(self, token, **kwargs):
        now=time.monotonic()
        if not self.receiving or now-self.last_receive_notice>=5:
            self.receiving=True
            self.last_receive_notice=now
            self.record('正在接收模型响应')

    def on_tool_start(self, serialized, input_str, **kwargs):
        name=kwargs.get('name') or (serialized or {}).get('name')
        self.record('执行中',step=_ACTIVITY_STEPS.get(name,'处理项目资料'))

    def workflow_notice(self, value):
        if catalog := re.fullmatch(r'资产目录批次 (EP\d+(?:、EP\d+)*) · 处理中',value):
            episodes = '、'.join(str(int(eid[2:])) for eid in catalog[1].split('、'))
            self.record('正在处理',step=f'第{episodes}集 · 资产目录')
            return
        if saved := re.fullmatch(r'资产目录已保存 (EP\d+(?:、EP\d+)*)',value):
            episodes = '、'.join(str(int(eid[2:])) for eid in saved[1].split('、'))
            self.record('已保存',step=f'第{episodes}集 · 资产目录')
            return
        if batch := re.fullmatch(r'剧本分析批次 (EP\d+(?:、EP\d+)*) · 处理中',value):
            episodes = '、'.join(str(int(eid[2:])) for eid in batch[1].split('、'))
            self.record('正在处理',step=f'第{episodes}集 · 批量分析')
            return
        cast_page=re.fullmatch(r'人物通读 EP(\d+) (\d+)/(\d+) 页 处理中',value)
        if cast_page:
            episode,page,total=map(int,cast_page.groups())
            self.record('正在处理',step=f'第{episode}集人物通读 {page}/{total} 页')
            return
        stage=re.match(r'EP(\d+)\s*(?:SEG(\d+))?\s*·\s*(\w+)\s+(处理中|已写入)',value)
        if stage:
            episode,segment,key,status=stage.groups()
            caption=STAGES.get(key) or ("对白补译" if key=="dialogue_translate" else None)
            if caption:
                where='第'+str(int(episode))+'集'+('第'+str(int(segment))+'段' if segment else '')
                self.record('正在处理' if status=='处理中' else '已保存',step=where+' '+caption)
        else:
            chosen=re.match(r'Agent 总控选择 (\w+)。',value)
            if chosen and chosen[1] not in ('perform_step','record_cast_observations','save_episode_analysis_batch'):
                self.record('执行中',step=_ACTIVITY_STEPS.get(chosen[1],'核对文本流程'))
            elif value.startswith('连接中断'):
                self.record('接口连接中断，正在等待恢复')


def run_agent(rid,pid,stage,text,shot_only=False):
    try:
        activity=RunActivity(rid)
        activity.record('已接收消息',step='读取当前会话')
        @lru_cache(maxsize=1)
        def chat_model(tokens):
            profile=selected_run_profile(rid)
            model=config(tokens,profile=profile) if profile else config(tokens)
            model.callbacks=[activity]
            return model
        with connect() as c:
            rules=c.execute('SELECT content FROM settings WHERE project_id=? AND stage=?',(pid,stage)).fetchone()
            style=reply_style(c,pid)
        if shot_only:
            if __package__:
                from . import shot_requests
            else:
                import shot_requests
            try:
                reply=shot_requests.handle(pid,rid,text,connect,lambda:chat_model(3000),style,
                                           workbench_api=api if INTEGRATED else None)
            except ValueError as exc:
                message(pid,'assistant',str(exc),rid)
                with connect() as c: c.execute("UPDATE runs SET state='blocked',error=? WHERE id=?",(str(exc),rid))
                return
            message(pid,'assistant',reply,rid)
            with connect() as c: c.execute("UPDATE runs SET state='completed' WHERE id=?",(rid,))
            return
        if __package__:
            from .workflow_tools import WORKFLOW_INSTRUCTIONS, tools_for as stage_tools
        else:
            from workflow_tools import WORKFLOW_INSTRUCTIONS, tools_for as stage_tools
        if stage=='auto':
            task_scope=('根据用户最新一句话、当前项目会话和已有成果判断要做的事。读剧本用 analysis，'
                        '整理人物造型场景道具用 assets，核对出场与场次用 relationships，排镜头用 storyboard，'
                        '写视频说明用 video_prompts。执行每一步前用 read_stage_skill 读取该步规则；多步请求按用户顺序做。'
                        '闲聊和进度查询直接回答；范围确实无法从上下文确定时，先问一个简短问题。')
        else:
            task_scope=f'当前阶段：{STAGES[stage]}。项目阶段补充规则：'+(rules['content'] if rules else '无')
            if stage=='storyboard':
                if str(WORKBENCH) not in sys.path: sys.path.insert(0,str(WORKBENCH))
                from backend.directing_rules import STORYBOARD_FRAMING_RULES
                task_scope+='\n'+STORYBOARD_FRAMING_RULES
        role=('你负责处理当前项目里工作台已发生的报错。根据工作台任务与回执说明停在哪一步。'
              '项目文本流程由工作台执行。用户给出明确镜号时，可以核对该镜。范围不明时请对方说明报错或镜号。'
              if INTEGRATED else WORKFLOW_INSTRUCTIONS+'\n你是本项目内部 Agent。按授权处理当前项目。'
              '文本做到视频提示词；用户另外要求执行媒体任务时使用工作台媒体工具。')
        system=(role+
                '只有确认保存后才能说做好了；说明写完时称为“视频说明写好了”。'
                '回顾约定和进度时，按用户的最后确认或保存回执回答。分别复述已完成的事和仍待做的事。'
                '待办保持待办，不能按编号推算进度。旧的助手答复有冲突时，调用 find_earlier_messages 核对用户原话。'
                '日常回复用“第8集第3段”这样的写法，省略内部编号和检查记录。用户要原文或完整成果时，按要求提供。'
                +('' if INTEGRATED else task_scope+'\n'+media_tools.INSTRUCTIONS)+
                '\n以下是用户给聊天回复设定的表达方式，只影响给用户看的回答：\n'+style)
        if __package__:
            from . import progress_reply
        else:
            import progress_reply
        duplicate_intent=duplicate_assets.chat_intent(text)
        if not duplicate_intent:
            history=chat_memory.context(connect,pid,rid,lambda:chat_model(1400))
        if duplicate_intent:
            reply=duplicate_assets.chat_reply(pid,rid,text,duplicate_intent,connect,lambda:chat_model(500))
        elif progress_reply.is_progress_question(text) and not media_tools.MEDIA_TOPIC.search(text):
            reply=progress_reply.checked_reply(connect,project,pid,rid,text,chat_model(1200))
        else:
            active_tools=[t for t in tools_for(pid) if t.name!='merge_mentioned_identity']+stage_tools(pid,api,project,connect,run_id=rid)+[chat_memory.recall_tool(connect,pid,rid)]
            if INTEGRATED:
                active_tools=[t for t in active_tools if t.name not in ('commit_reviewed_stage','replace_prompt_text','update_stage_skill')]
            else:
                active_tools += media_tools.tools_for(pid,api=api,project=project,safe_id=safe_id,run_id=rid,user_text=text,
                    data_root=PROJECT_DATA,model=lambda:chat_model(3000),ffmpeg=media_review_ffmpeg)
            model=chat_model(16000); agent=create_deep_agent(model=model,tools=active_tools,system_prompt=system)
            result=agent.invoke({'messages':history},config={'recursion_limit':30,'callbacks':[activity]})
            reply=result['messages'][-1].text.strip()
        if not reply: raise ValueError('没有收到回复文字')
        message(pid,'assistant',reply,rid)
        with connect() as c: c.execute("UPDATE runs SET state='completed' WHERE id=?",(rid,))
    except Exception as exc:
        rejection=reasoning_rejection(exc)
        if rejection:
            message(pid,'assistant',rejection,rid)
        with connect() as c:
            c.execute('UPDATE runs SET state=?,error=? WHERE id=?',
                      ('blocked' if rejection else 'unknown',
                       rejection or '请求或处理未完成：'+type(exc).__name__+'；请检查后再决定是否重试。',rid))

@app.middleware('http')
async def local_only(request,call_next):
    if request.headers.get('host')!=f'127.0.0.1:{UI_PORT}': return JSONResponse({'detail':'仅支持本机访问'},status_code=403)
    route=r'/api/session/PRJ_[A-Za-z0-9]+/(?:chats|repair)' if INTEGRATED else r'/api/session/PRJ_[A-Za-z0-9]+/chats'
    shelf=(request.headers.get('origin')==BASE and re.fullmatch(route,request.url.path))
    if shelf and request.method=='OPTIONS':
        return JSONResponse({},headers={'Access-Control-Allow-Origin':BASE,'Access-Control-Allow-Methods':'GET, POST',
                                        'Access-Control-Allow-Headers':'Content-Type','Vary':'Origin'})
    if request.method not in ('GET','HEAD'):
        if (not shelf and request.headers.get('origin')!=f'http://127.0.0.1:{UI_PORT}') or request.headers.get('content-type','').split(';')[0]!='application/json':
            return JSONResponse({'detail':'禁止跨来源操作'},status_code=403)
    response=await call_next(request)
    if INTEGRATED:
        response.headers['Content-Security-Policy']=f"frame-ancestors 'self' {BASE}"
    if shelf:
        response.headers['Access-Control-Allow-Origin']=BASE
        response.headers['Vary']='Origin'
    return response

@app.get('/')
def home(project_id: str = '', panel: bool = False):
    if panel:
        return FileResponse(Path(__file__).with_name('index.html'))
    project_query = '&project_id=' + quote(project_id, safe='') if project_id else ''
    return RedirectResponse(BASE + '/?agent=1' + project_query)

@app.get('/api/health')
def health():
    return {'status':'ready' if runtime.accepting else 'starting',
            'build_id':INTEGRATION_BUILD if INTEGRATED else 'isolated',
            'instance_id':instance_id(PROJECT_DATA, WORKBENCH_PORT) if INTEGRATED else None,
            'workbench_port':WORKBENCH_PORT, 'configured':selectable_profile(active_text_profile())}

@app.get('/workbench')
def open_workbench(): return RedirectResponse(BASE + '/#videos')

@app.get('/text-settings')
def open_text_settings():
    return interface_settings.page() if INTEGRATED else RedirectResponse(BASE + '/#settings')

@app.get('/api/active-text-interface')
def active_text_interface():
    p = active_text_profile()
    return {field:p.get(field) for field in ('id','name','model','base_url')}


@app.get('/api/session/{pid}/chats')
def list_chats(pid:str):
    safe_id(pid)
    with closing(connect()) as db: return chats.listing(db,pid)


@app.post('/api/session/{pid}/chats')
async def create_chat(pid:str,request:Request):
    project(pid)
    body=await request.json()
    with closing(connect()) as db,db: return chats.create(db,pid,body.get('id') if isinstance(body,dict) else None)


@app.get('/api/session/{pid}/model')
def model_menu(pid:str):
    safe_id(pid)
    reg=text_registry()
    items=reg.get('items',{})
    default=items.get(reg.get('active_id')) or {}
    with closing(connect()) as c:
        selected_id, current=project_model_choice(c,pid,reg)
        usable=selectable_profile(current)
        effort=project_reasoning(c,pid,current) if usable else None
    # The same model ID can have different capabilities on different interfaces.
    profiles=sorted((p for p in items.values() if selectable_profile(p)),
                    key=lambda p:(p['model'].casefold(),p['id']!=selected_id,p['id']!=reg.get('active_id'),p['id']))
    counts=Counter(p['model'] for p in profiles)
    options=[]
    for profile in profiles:
        model=profile['model']
        item={'model':model,'id':profile['id']}
        if counts[model]>1:
            item['label']=f"{model} · {profile.get('name') or urlsplit(profile['base_url']).hostname}"
        options.append(item)
    return {'selected_id':selected_id,
            'default_model':default.get('model') if (selectable_profile(default) if INTEGRATED else not default.get('deleted')) else None,
            'options':options,
            'reasoning_effort':effort, 'reasoning_options':reasoning_levels(current) if usable else (),
            'effective_profile_id':current['id'] if usable else None}


def formal_run_profile(db,pid):
    _,profile=project_model_choice(db,pid,text_registry())
    if not selectable_profile(profile):
        if INTEGRATED:
            raise HTTPException(409,'请先在 Agent 设置中验证接口并选择模型。')
        return None
    return {**profile,'reasoning_effort':project_reasoning(db,pid,profile)}


def freeze_model(db,rid,profile):
    if profile:
        db.execute('INSERT OR REPLACE INTO agent_run_models(run_id,profile_id) VALUES(?,?)',(rid,profile['id']))
        db.execute('INSERT OR REPLACE INTO agent_run_reasoning(run_id,profile_id,config_revision,effort) '
                   'VALUES(?,?,?,?)',(rid,profile['id'],profile.get('config_revision',0),profile['reasoning_effort']))


@app.put('/api/session/{pid}/model')
async def choose_model(pid:str,request:Request):
    project(pid)
    data=await request.json()
    if not isinstance(data,dict) or not data or set(data)-{'profile_id','reasoning_effort','effective_profile_id'}:
        raise HTTPException(422,'请选择模型或思考强度。')
    if 'profile_id' not in data and 'reasoning_effort' not in data:
        raise HTTPException(422,'请选择模型或思考强度。')
    effort=data.get('reasoning_effort')
    if effort is not None and effort not in REASONING_EFFORTS:
        raise HTTPException(422,'无效的思考强度。')
    with closing(connect()) as c,c:
        c.execute('BEGIN IMMEDIATE')
        reg=text_registry()
        if 'profile_id' in data:
            profile_id=data['profile_id']
            if profile_id is None:
                c.execute('DELETE FROM agent_model_choices WHERE project_id=?',(pid,))
            else:
                if not isinstance(profile_id,str) or not selectable_profile(reg.get('items',{}).get(profile_id)):
                    raise HTTPException(409,'这个接口还未通过验证，请刷新模型列表。')
                c.execute('INSERT INTO agent_model_choices VALUES(?,?) ON CONFLICT(project_id) '
                          'DO UPDATE SET profile_id=excluded.profile_id',(pid,profile_id))
        if 'reasoning_effort' in data:
            _,profile=project_model_choice(c,pid,reg)
            if not selectable_profile(profile) or ('effective_profile_id' in data and data['effective_profile_id']!=profile['id']):
                raise HTTPException(409,'可用模型已变化，请重新选择思考强度。')
            if effort is None:
                c.execute('DELETE FROM agent_reasoning_choices WHERE project_id=? AND profile_id=?',(pid,profile['id']))
            else:
                if effort not in reasoning_levels(profile):
                    raise HTTPException(422,'当前接口不提供所选思考强度。')
                c.execute('INSERT INTO agent_reasoning_choices(project_id,profile_id,config_revision,effort) '
                          'VALUES(?,?,?,?) ON CONFLICT(project_id,profile_id) DO UPDATE SET '
                          'config_revision=excluded.config_revision,effort=excluded.effort',
                          (pid,profile['id'],profile.get('config_revision',0),effort))
    return model_menu(pid)

@app.get('/api/projects')
def projects(): return api('/api/flow/bootstrap')['projects']

def check_library(reference_project_id):
    if reference_project_id is not None and (
            not isinstance(reference_project_id,str) or reference_project_id not in REFERENCE_LIBRARIES):
        raise HTTPException(400,'请选择现有参考资产库')
    return reference_project_id

@app.get('/api/reference-libraries')
def reference_libraries():
    return [{'id':key,'name':name} for key,name in REFERENCE_LIBRARIES.items()]

def execute_project_workflow(pid,rid,notify,*,restarting=False,reference_project_id=None,
                             model_factory=None,on_disconnect=None,after_step=None,activity=None):
    """One Agent entry for a page run, a CLI run and its recovery."""
    if __package__:
        from . import agent_host
    else:
        import agent_host
    check_library(reference_project_id)
    @lru_cache(maxsize=1)
    def run_profile():
        return selected_run_profile(rid) or active_text_profile()
    @lru_cache(maxsize=4)
    def streaming_model(tokens,*,role):
        model=config(tokens,profile=run_profile())
        model.streaming=True
        if activity:
            model.callbacks=[activity]
        return model
    return agent_host.drive(pid,rid,notify,model_factory=model_factory or streaming_model,
                            on_disconnect=on_disconnect,after_step=after_step,restarting=restarting,
                            library_mapping_enabled=bool(reference_project_id))

class PageRuntime:
    """An OS lock fences writers for the lifetime of this service and its workers."""
    def __init__(self):
        self.lock=threading.RLock()
        self.workers=set()
        self.handle=None
        self.accepting=False
        self.boot_id=None
        self.native_stop=None
        self.repair_stop=None
        self.imported=set()

    def start(self):
        with self.lock:
            if self.handle is not None:
                raise RuntimeError('项目 Agent 服务已持有工作目录')
            DB.parent.mkdir(parents=True,exist_ok=True)
            handle=DB.with_suffix('.page.lock').open('a+b')
            try:
                if os.name=='nt':
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except OSError as exc:
                handle.close()
                raise RuntimeError('已有项目 Agent 服务持有该隔离数据库') from exc
            self.handle=handle
            self.boot_id=uuid.uuid4().hex
            try:
                init()
                with closing(connect()) as c, c:
                    c.execute("""UPDATE runs SET state='unknown',error='服务中断，请核对上次对话及保存回执。'
                              WHERE owner=? AND state='running' AND stage!='workflow'""",(PAGE_OWNER,))
                    _recover_skill_compatibility(c,self.boot_id)
                    if INTEGRATED:
                        c.execute("""UPDATE runs SET state='paused',error='原 Agent 文本任务已保留。请从工作台继续文本流程。'
                                     WHERE owner=? AND state='running' AND stage='workflow'""",(PAGE_OWNER,))
                        rows=[]
                        enable_automatic(c)
                    else:
                        rows=c.execute("""SELECT id,project_id,reference_project_id FROM runs
                                        WHERE owner=? AND stage='workflow' AND state='running'""",(PAGE_OWNER,)).fetchall()
                self.accepting=True
                for row in rows:
                    self.dispatch(row['project_id'],row['id'],row['reference_project_id'],restarting=True)
                self.schedule_skill_reviews()
                if INTEGRATED:
                    self.repair_stop=threading.Event()
                    self.thread('workbench-auto-repair',workbench_failures.watch,self.repair_stop,DB,record_repair)
                if os.environ.get('R52_AGENT_ROOT') and not INTEGRATED:
                    self.imported.clear()
                    self.native_stop=threading.Event()
                    threading.Thread(target=self.watch_native_imports,args=(self.native_stop,),
                                     daemon=True,name='native-imports').start()
            except BaseException:
                self.close()
                raise

    def close(self):
        with self.lock:
            self.accepting=False
            if self.native_stop is not None:
                self.native_stop.set()
            if self.repair_stop is not None:
                self.repair_stop.set()
            if self.handle is not None and not self.workers:
                self.handle.close()
                self.handle=None

    def watch_native_imports(self,stop):
        while not stop.is_set():
            try:
                self.collect_native_imports()
            except sqlite3.OperationalError:
                # A restarting or busy workbench retains unclaimed imports in SQLite.
                pass
            if stop.wait(2):
                break

    def collect_native_imports(self):
        with self.lock:
            if not self.accepting:
                return
            pending=native_imports.requests(self.imported)
            if not pending:
                return
            with closing(connect()) as db,db:
                db.execute('BEGIN IMMEDIATE')
                dispatch=[]
                for item in pending:
                    pid,rid,reference=item
                    if db.execute('SELECT 1 FROM runs WHERE id=?',(rid,)).fetchone():
                        self.imported.add(rid)
                        continue
                    if db.execute("SELECT 1 FROM runs WHERE project_id=? AND state='running'",(pid,)).fetchone():
                        continue
                    db.execute("""INSERT INTO runs(id,project_id,stage,state,owner,reference_project_id,trigger)
                                VALUES(?,?,'workflow','running',?,?,'native_import')""",(rid,pid,PAGE_OWNER,reference))
                    freeze_model(db,rid,formal_run_profile(db,pid))
                    dispatch.append((pid,rid,reference))
            for pid,rid,reference in dispatch:
                self.dispatch(pid,rid,reference,restarting=False)
                self.imported.add(rid)

    def thread(self,rid,target,*args,finish=None):
        with self.lock:
            if not self.accepting:
                raise HTTPException(503,'项目 Agent 服务正在关闭')
            if rid in self.workers:
                return
            def run():
                returned=False
                try:
                    result=target(*args)
                    returned=True
                finally:
                    with self.lock:
                        try:
                            if returned and finish:
                                finish(result)
                        finally:
                            self.workers.discard(rid)
                            if not self.accepting:
                                self.close()
            self.workers.add(rid)
            try:
                threading.Thread(target=run,name='agent-'+rid,daemon=True).start()
            except BaseException:
                self.workers.discard(rid)
                raise

    def dispatch(self,pid,rid,library,restarting):
        self.thread(rid,self.workflow_worker,pid,rid,library,restarting,
                    finish=lambda result:self.finish_workflow(pid,rid,*result))

    def schedule_skill_reviews(self,pid=None):
        # Saving the revision is the durable request. On boot, also discover saves
        # committed just before a service exit or while a chat owned the project.
        with self.lock:
            if not self.accepting or INTEGRATED:
                return None
            with closing(connect()) as c, c:
                c.execute('BEGIN IMMEDIATE')
                if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='skill_changes'").fetchone():
                    return None
                rows=c.execute("""SELECT sc.project_id,sc.change_id,prev.id AS previous,prev.reference_project_id,prev.chat_id
                    FROM skill_changes sc JOIN runs prev ON prev.rowid=(
                      SELECT max(rowid) FROM runs WHERE project_id=sc.project_id AND owner=? AND stage='workflow')
                    WHERE sc.status='pending' AND prev.state='completed' AND (? IS NULL OR sc.project_id=?)
                    AND EXISTS(SELECT 1 FROM workflow_steps WHERE project_id=sc.project_id AND stage=sc.stage
                               AND json_extract(receipt,'$.saved')=1)
                    AND NOT EXISTS(SELECT 1 FROM runs WHERE project_id=sc.project_id AND state='running')
                    AND NOT EXISTS(SELECT 1 FROM workflow_skill_requests WHERE change_id=sc.change_id)
                    ORDER BY sc.rowid""",(PAGE_OWNER,pid,pid)).fetchall()
                tasks={}
                for row in rows:
                    project_id=row['project_id']
                    if project_id not in tasks:
                        from backend.store import FlowError
                        try:
                            profile=formal_run_profile(c,project_id)
                        except (FlowError,HTTPException):
                            continue
                        rid=uuid.uuid4().hex
                        tasks[project_id]=(rid,row['reference_project_id'])
                        c.execute("""INSERT INTO runs(id,project_id,stage,state,owner,reference_project_id,trigger,resume_from,chat_id)
                            VALUES(?,?,'workflow','running',?,?,'skill',?,?)""",
                            (rid,project_id,PAGE_OWNER,row['reference_project_id'],row['previous'],row['chat_id']))
                        freeze_model(c,rid,profile)
                    c.execute("INSERT INTO workflow_skill_requests VALUES(?,?,?)",
                              (row['change_id'],project_id,tasks[project_id][0]))
            for project_id,(rid,library) in tasks.items():
                self.dispatch(project_id,rid,library,restarting=False)
            return tasks[pid][0] if pid in tasks else None

    def workflow_worker(self,pid,rid,library,restarting):
        with closing(connect()) as c, c:
            full=c.execute('SELECT trigger FROM runs WHERE id=?',(rid,)).fetchone()[0]=='production'
            c.execute('INSERT INTO workflow_dispatches(run_id,project_id,boot_id,kind) VALUES(?,?,?,?)',
                      (rid,pid,self.boot_id,'restart' if restarting else 'start'))
        try:
            activity=RunActivity(rid)
            activity.record('已接收任务',step='读取项目状态')
            def notify(value):
                message(pid,'tool',value,rid)
                activity.workflow_notice(value)
            def text_work():
                execute_project_workflow(pid,rid,notify,restarting=restarting,reference_project_id=library,
                                         activity=activity)
            state,error,role,body='completed',None,'assistant','每一集的视频说明都写好了，已经保存了。'
            if full:
                model=config(3000,profile=selected_run_profile(rid))
                job=production.Production(sys.modules[__name__],pid,rid,model)
                def sign_text():
                    text_work()
                    return production.text_signature(project(pid))
                signature=job.cached('signed-text',sign_text)
                if signature!=production.text_signature(project(pid)):
                    raise ValueError('已签发的剧本或分镜发生了变化，请重新核对文本。')
                body=job.run()
            else:
                text_work()
        except Exception as exc:
            rejection=reasoning_rejection(exc)
            error=rejection or (str(exc)[:1200] if isinstance(exc,(ValueError,KeyError,RuntimeError)) else type(exc).__name__)
            state,role,body='failed' if rejection else 'unknown','tool','流程停在当前阶段。'+error
            if full:
                role,body='assistant','制作停下来了。'+error
        return state,error,role,body

    def finish_workflow(self,pid,rid,state,error,role,body):
        with closing(connect()) as c, c:
            changed=c.execute("""UPDATE runs SET state=?,error=? WHERE id=? AND owner=? AND state='running'""",
                              (state,error,rid,PAGE_OWNER)).rowcount
            if changed:
                c.execute('INSERT INTO messages(project_id,role,content,chat_id) SELECT ?,?,?,chat_id FROM runs WHERE id=?',(pid,role,body,rid))
        if state=='completed':
            self.schedule_skill_reviews(pid)

runtime=PageRuntime()

def save_skill(pid,stage,content,expected_revision=None):
    with runtime.lock:
        result=skill_changes.update(connect,pid,stage,content,expected_revision=expected_revision)
        if result['changed']:
            result['workflow_run_id']=runtime.schedule_skill_reviews(pid)
        return result

def launch_workflow(pid,reference_project_id=None,*,inherit_reference=True,chat_id='main',full=False,utterance=None):
    check_library(reference_project_id)
    if INTEGRATED:
        raise HTTPException(409,'请在工作台执行文本流程。遇到报错可交给 Agent 处理。')
    with runtime.lock:
        if not runtime.accepting:
            raise HTTPException(503,'项目 Agent 服务尚未就绪')
        if not INTEGRATED:runtime.collect_native_imports()
        with closing(connect()) as c, c:
            c.execute('BEGIN IMMEDIATE')
            formal_profile=formal_run_profile(c,pid)
            chats.require(c,pid,chat_id)
            active=c.execute("SELECT * FROM runs WHERE project_id=? AND state='running'",(pid,)).fetchone()
            if active and (active['owner']!=PAGE_OWNER or active['stage']!='workflow'):
                raise HTTPException(409,'当前项目已有任务正在运行')
            if active:
                if full and active['trigger']!='production':
                    raise HTTPException(409,'当前项目正在整理文本，请等这次任务结束。')
                row=active
            else:
                row=c.execute("""SELECT * FROM runs WHERE project_id=? AND owner=? AND stage='workflow'
                               ORDER BY rowid DESC LIMIT 1""",(pid,PAGE_OWNER)).fetchone()
                if row and row['state'] not in ('failed','unknown','paused'):
                    if inherit_reference and reference_project_id is None:
                        reference_project_id=row['reference_project_id']
                    row=None
                if row and (row['trigger']=='production')!=full:
                    row=None
            if row:
                if row['chat_id']!=chat_id: raise HTTPException(409,'请回到原聊天继续这个项目任务。')
                rid=row['id']
                if reference_project_id and reference_project_id!=row['reference_project_id']:
                    raise HTTPException(409,'本次运行已经绑定参考库')
                reference_project_id=row['reference_project_id']
                if not active:
                    c.execute('DELETE FROM agent_run_models WHERE run_id=?',(rid,))
                    c.execute('DELETE FROM agent_run_reasoning WHERE run_id=?',(rid,))
                    c.execute('INSERT INTO agent_run_models SELECT ?,profile_id FROM agent_model_choices WHERE project_id=?',(rid,pid))
                c.execute("UPDATE runs SET state='running',error=NULL WHERE id=?",(rid,))
            else:
                rid=uuid.uuid4().hex
                c.execute("""INSERT INTO runs(id,project_id,stage,state,owner,reference_project_id,chat_id,trigger)
                            VALUES(?,?,'workflow','running',?,?,?,?)""",(rid,pid,PAGE_OWNER,reference_project_id,chat_id,'production' if full else None))
            if not active:freeze_model(c,rid,formal_profile)
            if utterance:
                c.execute('INSERT INTO messages(project_id,role,content,chat_id) VALUES(?,?,?,?)',(pid,'user',utterance,chat_id))
        runtime.dispatch(pid,rid,reference_project_id,restarting=bool(row))
        return {'run_id':rid,'project_id':pid}

@app.post('/api/import')
async def import_script(request: Request):
    if INTEGRATED:
        raise HTTPException(409,'请从正式工作台的新建项目入口导入剧本。')
    body=await request.json()
    library=check_library(body.get('reference_project_id'))
    fields=('name','filename','source_text','file_base64','project_type','source_kind')
    try:
        created=api('/api/flow/projects','POST',{k:body[k] for k in fields if k in body})
    except ValueError as exc:
        raise HTTPException(422,str(exc))
    return launch_workflow(created['id'],library,full=body.get('through_export') is True)

@app.post('/api/session/{pid}/workflow')
async def workflow(pid:str,request:Request,chat_id:str='main'):
    project(pid)
    body=await request.body()
    data=await request.json() if body else {}
    return launch_workflow(pid,data.get('reference_project_id'),inherit_reference='reference_project_id' not in data,
                           chat_id=chat_id,full=data.get('through_export') is True)
@app.get('/api/session/{pid}')
def session(pid:str,chat_id:str='main'):
    project(pid)
    changes=skill_changes.list_changes(connect,pid,pending_only=False)
    with connect() as c:
        chats.require(c,pid,chat_id)
        return {'messages':[dict(r) for r in c.execute('SELECT role,content,created FROM messages WHERE project_id=? AND chat_id=? ORDER BY id',(pid,chat_id))],
                'repair_revision':automatic_repair_revision(c,pid) if INTEGRATED and chat_id=='main' else 0,
                'runs':[dict(r) for r in c.execute('''SELECT r.*,m.effort AS reasoning_effort,
                    a.step AS activity_step,a.activity,a.model_calls,a.started_at AS activity_started_at,
                    a.updated_at AS activity_at FROM runs r
                    LEFT JOIN agent_run_reasoning m ON m.run_id=r.id
                    LEFT JOIN agent_run_activity a ON a.run_id=r.id
                    WHERE r.project_id=? AND r.chat_id=? ORDER BY r.rowid DESC LIMIT 10''',(pid,chat_id))],
                'dispatches':[dict(r) for r in c.execute('''SELECT run_id,boot_id,kind,created FROM workflow_dispatches
                              WHERE project_id=? AND run_id IN (SELECT id FROM runs WHERE project_id=? AND chat_id=?) ORDER BY id DESC LIMIT 20''',(pid,pid,chat_id))],
                'skill_changes':changes,
                'reply_style':reply_style(c,pid),
                'skill_revisions':{stage:max((r['revision'] for r in changes if r['stage']==stage),default=0) for stage in STAGES},
                'skills':{r['stage']:r['content'] for r in c.execute('SELECT stage,content FROM settings WHERE project_id=?',(pid,))}}

@app.get('/api/session/{pid}/series')
def series_insights(pid:str):
    if __package__:
        from . import series_cast, series_review, series_catalog, duplicate_assets
    else:
        import series_cast, series_review, series_catalog, duplicate_assets
    snapshot=duplicate_assets.saved_project(pid)
    def readonly():
        db=sqlite3.connect(DB.resolve().as_uri()+'?mode=ro',uri=True,timeout=20)
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        return db
    roster=series_cast.roster(snapshot,readonly)
    return {'cast':roster,'duplicates':duplicate_assets.candidates(snapshot,roster),'cast_progress':series_cast.status(snapshot,readonly),
            'catalog':series_catalog.status(snapshot),'review':series_review.status(snapshot,readonly)}

@app.put('/api/session/{pid}/reply-style')
async def set_reply_style(pid:str, request:Request):
    project(pid)
    data=await request.json()
    content=data.get('content') if isinstance(data,dict) else None
    if not isinstance(content,str) or len(content)>4000:
        raise HTTPException(400,'请把回复要求写在4000字以内。')
    with closing(connect()) as conn, conn:
        if content.strip():
            conn.execute('INSERT INTO reply_preferences VALUES(?,?) ON CONFLICT(project_id) DO UPDATE SET content=excluded.content',
                         (pid,content.strip()))
        else:
            conn.execute('DELETE FROM reply_preferences WHERE project_id=?',(pid,))
        return {'content':reply_style(conn,pid)}

@app.put('/api/session/{pid}/skill')
async def skill(pid:str,request:Request):
    project(pid); d=await request.json(); stage=d.get('stage'); content=d.get('content')
    if stage not in STAGES or not isinstance(content,str): raise HTTPException(400,'无效规则')
    try:
        return save_skill(pid,stage,content,expected_revision=d.get('expected_revision'))
    except ValueError as exc:
        raise HTTPException(409,str(exc))


def requested_text_workflow(text):
    text=re.sub(r'\s+','',text).rstrip('。！!')
    lead=r'(?:(?:请|麻烦)(?:你)?)?(?:帮我|给我|直接)?'
    action=r'(?:开始(?:做)?|启动|继续|恢复|完成|跑完|走完|做完)'
    project=r'(?:(?:本|当前|这个|该|整个)?项目|本剧|这部剧|全剧|整部剧|全部集数|所有集数)?(?:的)?'
    task=project+r'(?:全部|整个|完整的?)?文本(?:流程|任务)'
    return bool(re.fullmatch(lead+fr'(?:{action}{task}|把{task}(?:全部|完整|都)?{action})(?:吧)?',text))


def confirmed_full_scope(db, pid, chat_id, text, episode_count):
    def all_episodes(value):
        value=re.sub(r'\s+','',value).rstrip('。！!')
        match=re.fullmatch(r'(?:做|跑)?(?:全剧|整部(?:剧)?|(?:全|全部|所有)(?:(\d{1,4})集)?)(?:都做|都跑|吧)?',value)
        return bool(match and (match[1] is None or int(match[1])==episode_count))

    if not episode_count or not all_episodes(text):
        return False
    rows=db.execute("""SELECT role,content FROM messages WHERE project_id=? AND chat_id=?
        AND role IN ('user','assistant') ORDER BY id DESC LIMIT 8""",(pid,chat_id)).fetchall()
    index=0
    # A repeated scope reply in the same chat may follow an earlier failed send.
    while index<len(rows) and rows[index]['role']=='user' and all_episodes(rows[index]['content']):
        index+=1
    recent=rows[index:index+2]
    return bool(len(recent)==2 and recent[0]['role']=='assistant' and
                re.search(r'全部\s*(?:\d+\s*集|集数)|所有集数|全剧|整部剧',recent[0]['content']) and
                recent[1]['role']=='user' and requested_text_workflow(recent[1]['content']))


def recovery_command(text):
    utterance=re.sub(r'\s+','',text).rstrip('。!！')
    return bool(re.fullmatch(r'(?:请|帮我)?(?:处理|修复)(?:一下)?(?:当前|这次|这个)?'
                             r'(?:(?:工作台|自动流程)(?:的)?)?(?:报错|故障|卡住的步骤)(?:吧)?',utterance))


def record_repair(pid, chat_id, body, text):
    if not re.fullmatch(r'PRJ_[A-Za-z0-9]+',pid):
        raise HTTPException(422,'无效项目编号。')
    with closing(connect()) as db:
        chats.require(db,pid,chat_id)
    try:
        result=api('/api/flow/projects/'+pid+'/agent-repair','POST',body)
    except (ValueError,httpx.HTTPStatusError) as exc:
        try:
            error=exc.response.json() if isinstance(exc,httpx.HTTPStatusError) else json.loads(str(exc))
            detail=error.get('error',{}).get('message')
        except (ValueError,AttributeError):
            detail=None
        raise HTTPException(409,detail or '工作台未接受本次处理，请刷新故障记录。') from None
    rid='repair-'+result['request_id']
    state='blocked' if result['status'] in ('blocked','partial') else 'completed'
    trigger='workbench_auto' if result.get('automatic') else None
    with closing(connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT 1 FROM runs WHERE id=? AND project_id=?',(rid,pid)).fetchone():
            db.execute('INSERT INTO runs(id,project_id,stage,state,owner,chat_id,trigger) VALUES(?,?,?,?,?,?,?)',
                       (rid,pid,'repair',state,PAGE_OWNER,chat_id,trigger))
            if text and not trigger:
                db.execute('INSERT INTO messages(project_id,role,content,chat_id) VALUES(?,?,?,?)',(pid,'user',text,chat_id))
            db.execute('INSERT INTO messages(project_id,role,content,chat_id) VALUES(?,?,?,?)',
                       (pid,'assistant',result['message'],chat_id))
    return {**result,'run_id':rid,'chat_id':chat_id}


def automatic_repair_revision(db,pid):
    return db.execute("""SELECT coalesce(max(rowid),0) FROM runs
                      WHERE project_id=? AND chat_id='main' AND trigger='workbench_auto'""",(pid,)).fetchone()[0]


@app.get('/api/session/{pid}/repair-revision')
def repair_revision(pid:str):
    if not INTEGRATED or not re.fullmatch(r'PRJ_[A-Za-z0-9]+',pid):
        return {'revision':0}
    with closing(connect()) as db:
        return {'revision':automatic_repair_revision(db,pid)}


@app.post('/api/session/{pid}/repair')
async def repair_workbench(pid:str,request:Request):
    if not INTEGRATED:
        raise HTTPException(404,'工作台未接入此功能。')
    body=await request.json()
    if not isinstance(body,dict):
        raise HTTPException(422,'需要工作台的故障记录。')
    return await run_in_threadpool(record_repair,pid,'main',body,'处理这条工作台报错。')


@app.post('/api/session/{pid}/message')
async def submit(pid:str,request:Request,chat_id:str='main'):
    current=project(pid); d=await request.json()
    if not isinstance(d,dict) or not isinstance(d.get('text'),str): raise HTTPException(400,'请输入有效消息')
    stage=d.get('stage','auto'); text=d['text'].strip()
    if not isinstance(stage,str) or (stage!='auto' and stage not in STAGES) or not text or len(text)>30000:
        raise HTTPException(400,'请输入有效消息')
    if __package__:
        from .shot_requests import is_bare_address, refers_to_shot_edit
    else:
        from shot_requests import is_bare_address, refers_to_shot_edit
    workflow_requested=False
    with closing(connect()) as db:
        chats.require(db,pid,chat_id)
        if INTEGRATED and stage=='auto':
            workflow_requested=(requested_text_workflow(text) or
                                confirmed_full_scope(db,pid,chat_id,text,len(current.get('episodes',[]))))
    if stage=='auto' and production.requested(text):
        return launch_workflow(pid,chat_id=chat_id,full=True,utterance=text)
    if workflow_requested:
        return launch_workflow(pid,chat_id=chat_id,utterance=text)
    if INTEGRATED and stage=='auto' and recovery_command(text):
        return await run_in_threadpool(record_repair, pid, chat_id,
            {'expected_version':current['version'],'request_id':uuid.uuid4().hex},text)
    shot_only = (d.get('shot_repair') is True or is_bare_address(text) or refers_to_shot_edit(text,pid,connect,chat_id) or text.startswith(('修镜头','只修这一镜'))
                 or bool(re.search(r'(?:[\d零〇一二两三四五六七八九十百千]+\s*个?镜|镜头?\s*\d+).*?(?:有问题|太快|说不完|不对|修一下|改好|改成|改为)',text,re.S)))
    if shot_only and stage=='auto':
        stage='storyboard'
    rid=uuid.uuid4().hex
    try:
        with connect() as c:
            c.execute('BEGIN IMMEDIATE')
            formal_profile=formal_run_profile(c,pid)
            c.execute('INSERT INTO runs(id,project_id,stage,state,owner,chat_id) VALUES(?,?,?,?,?,?)',(rid,pid,stage,'running',PAGE_OWNER,chat_id))
            freeze_model(c,rid,formal_profile)
            c.execute('INSERT INTO messages(project_id,role,content,chat_id) VALUES(?,?,?,?)',(pid,'user',text,chat_id))
    except sqlite3.IntegrityError: raise HTTPException(409,'当前项目已有任务正在运行')
    runtime.thread(rid,run_agent,rid,pid,stage,text,shot_only,finish=lambda _:runtime.schedule_skill_reviews(pid))
    return {'run_id':rid}

if __name__=='__main__':
    sys.modules.setdefault('server',sys.modules[__name__])
    uvicorn.run(app,host='127.0.0.1',port=UI_PORT,log_level='warning')
