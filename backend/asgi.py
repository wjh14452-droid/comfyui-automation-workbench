"""R52 FastAPI boundary for the validated new text workflow and durable queue."""
from pathlib import Path
import json
import mimetypes
import socket
import threading
from urllib.parse import quote, unquote

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response
import uvicorn

from .store import FlowError

BODY_LIMIT = 24 * 1024 * 1024
STATIC_EXTENSIONS = frozenset(('.html','.js','.css','.svg','.png','.jpg','.jpeg','.webp','.ico','.woff','.woff2','.ttf'))


def json_response(status, value, head=False):
    data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
    return Response(content=b'' if head else data, status_code=status,
                    headers={'Content-Type':'application/json; charset=utf-8',
                             'Content-Length':str(len(data)), 'Cache-Control':'no-store',
                             'X-Content-Type-Options':'nosniff'})


def create_app(engine, ui_dir=None, port=0, domain_service=None):
    ui = Path(ui_dir).resolve() if ui_dir else None
    app = FastAPI(title='R52 Unified New Text Workbench', docs_url=None,
                  redoc_url=None, openapi_url=None, redirect_slashes=False,
                  telemetry={'auto_configure':False,'tracing':False,'metrics':False,'logs':False,'operation_spans':False})
    app.state.port = port
    app.state.engine = engine
    app.state.transport = 'fastapi+uvicorn'
    app.state.version = 'R52'
    from . import project_agent, project_text_route
    agent = project_agent.configuration(engine.store.root, port)

    @app.on_event('startup')
    def start_project_agent():
        try:
            project_agent.start_service(agent, Path(__file__).resolve().parents[1])
        except OSError:
            print('项目 Agent 服务未启动，请检查 Agent 运行记录。', flush=True)

    @app.on_event('shutdown')
    def stop_local_modules():
        project_agent.stop_service(agent)

    @app.exception_handler(HTTPException)
    async def framework_error(request,exc):
        if isinstance(exc.detail,dict) and isinstance(exc.detail.get('code'),str):
            return json_response(exc.status_code,{'error':exc.detail},request.method=='HEAD')
        return json_response(exc.status_code,{'error':{
            'code':'METHOD_NOT_ALLOWED' if exc.status_code==405 else 'NOT_FOUND',
            'message':'接口或操作方式不支持。'}},request.method=='HEAD')

    @app.exception_handler(RequestValidationError)
    async def validation_error(request,exc):
        return json_response(400,{'error':{'code':'INVALID_REQUEST','message':'请求格式无效。'}},request.method=='HEAD')

    @app.exception_handler(FlowError)
    async def domain_error(request,exc):
        error={'code':exc.code,'message':exc.message}
        if exc.details is not None:error['details']=exc.details
        return json_response(exc.status,{'error':error},request.method=='HEAD')

    @app.exception_handler(json.JSONDecodeError)
    async def malformed_json(request,exc):
        return json_response(400,{'error':{'code':'INVALID_JSON','message':'请求不是有效JSON。'}},request.method=='HEAD')

    def guard(request):
        expected = f'127.0.0.1:{app.state.port}'
        for name in ('host','origin','content-length','transfer-encoding'):
            if len(request.headers.getlist(name)) > 1:
                raise FlowError('DUPLICATE_HEADER','请求包含重复的边界标头。',400)
        if request.headers.get('host') != expected:
            raise FlowError('HOST_FORBIDDEN','只允许当前本地端口。',403)
        if request.headers.get('transfer-encoding'):
            raise FlowError('TRANSFER_ENCODING_FORBIDDEN','不支持分块请求正文。',400)
        if request.method not in ('GET','HEAD','OPTIONS'):
            origin = request.headers.get('origin')
            if origin and origin != 'http://' + expected:
                raise FlowError('ORIGIN_FORBIDDEN','禁止跨来源发起付费操作。',403)
            if request.headers.get('sec-fetch-site') in ('cross-site','same-site'):
                raise FlowError('ORIGIN_FORBIDDEN','禁止跨来源操作。',403)
            if request.headers.get('content-type','').split(';',1)[0].strip().lower() != 'application/json':
                raise FlowError('CONTENT_TYPE_REQUIRED','操作请求需要application/json。',415)

    @app.middleware('http')
    async def boundary(request,call_next):
        try:
            guard(request)
            if request.method not in ('GET','HEAD','OPTIONS') and not request.url.path.startswith('/api/workbench/update/'):
                from .maintenance import require_writable
                require_writable(engine.store.root)
            if request.method in ('GET','HEAD') and request.headers.get('content-length') not in (None,'0'):
                raise FlowError('READ_BODY_FORBIDDEN','读取请求不可携带正文。')
            if request.method not in ('GET','HEAD','OPTIONS'):
                try:length=int(request.headers.get('content-length','0'))
                except ValueError:raise FlowError('INVALID_LENGTH','请求长度无效。')
                if length<1 or length>BODY_LIMIT:
                    raise FlowError('BODY_TOO_LARGE','请求正文为空或过大。',413)
            return await call_next(request)
        except FlowError as exc:
            return await domain_error(request,exc)

    # Domain routes precede the text/static catch-all; all share one project namespace.
    from .domains import DomainService, create_router
    service=domain_service if domain_service is not None else DomainService(engine)
    app.state.domains=service
    from .branding import create_router as branding_router
    app.include_router(branding_router(engine.store),prefix='/api/workbench')
    app.include_router(create_router(service, subtitle_service=agent),prefix='/api/workbench')
    from .langgraph_runtime import activate
    if activate():
        from .langgraph_routes import create_router as create_text_router
        app.include_router(create_text_router(engine, service), prefix='/api/langgraph')

    @app.api_route('/api/workbench/production-draft-template/{language}', methods=['GET', 'HEAD'])
    def production_draft_template(request: Request, language: str):
        from production_draft_format import template_text
        if language not in ('zh', 'en'):
            raise FlowError('NOT_FOUND', '没有该语言的制作稿模板。', 404)
        text = template_text(language).replace('\n', '\r\n').encode('utf-8-sig')
        name = 'R52_标准制作稿模板_' + ('英文对白' if language == 'en' else '中文对白') + '.txt'
        return Response(content=b'' if request.method == 'HEAD' else text, headers={
            'Content-Type': 'text/plain; charset=utf-8',
            'Content-Disposition': "attachment; filename*=UTF-8''" + quote(name),
            'Content-Length': str(len(text)), 'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff',
        })

    @app.get('/api/health')
    async def health():
        from .build_info import BUILD_ID, RELEASE
        return json_response(200,{'status':'ok','version':'R52','release':RELEASE,'build_id':BUILD_ID,'transport':'fastapi+uvicorn'})

    def dispatch(method, path, body, head=False):
        prefix = '/api/flow'
        if path == prefix or path.startswith(prefix + '/'):
            parts = path[len(prefix):].strip('/').split('/')
            if method=='GET' and parts==['bootstrap']: value=engine.bootstrap()
            elif method=='GET' and parts==['project-agent']: value=project_agent.descriptor(agent)
            elif method=='GET' and parts==['subtitle-service']: value=project_agent.subtitles(agent)
            elif method=='POST' and parts==['projects']: value=project_agent.create_project(engine,body,agent)
            elif len(parts)>=2 and parts[0]=='projects':
                pid=parts[1]
                if len(parts)==2 and method=='GET': value=engine.detail(pid)
                elif len(parts)==3 and parts[2]=='text-route' and method in ('GET','PATCH'):
                    if method=='GET':
                        with engine.store.read_context():
                            db=engine.store.connection
                            if not db.execute("SELECT 1 FROM projects WHERE id=? AND coalesce(json_extract(document,'$.deleted_at'),'')=''",(pid,)).fetchone():
                                raise FlowError('NOT_FOUND','项目不存在。',404)
                            value={'mode':project_text_route.selected(db,pid)}
                    else: value=project_text_route.change(engine,pid,body)
                elif len(parts)==3 and parts[2]=='agent-repair' and method=='POST':
                    if not agent:
                        raise FlowError('AGENT_UNAVAILABLE','项目 Agent 服务尚未配置。',503)
                    from .agent_recovery import resolve
                    value=resolve(engine,pid,body)
                elif len(parts) in (3,4) and parts[2]=='workspace' and method=='GET':
                    value=engine.workspace(pid,parts[3] if len(parts)==4 else None)
                elif len(parts)==5 and parts[2]=='workspace' and parts[4]=='overview' and method=='GET':
                    value=engine.workspace(pid,parts[3],compact_history=True)
                elif len(parts)==2 and method=='PATCH': value=engine.patch(pid,body)
                elif len(parts)==3 and method=='POST' and parts[2]=='delete': value=engine.delete_project(pid,body)
                elif len(parts)==3 and method=='POST' and parts[2]=='restore': value=engine.restore_project(pid,body)
                elif len(parts)==3 and method=='POST' and parts[2]=='confirm': value=engine.confirm(pid,body)
                elif len(parts)==3 and method=='POST' and parts[2]=='check': value=engine.check(pid,body)
                elif len(parts)==3 and method=='POST' and parts[2]=='jobs':
                    if body.get('kind') == 'plan':
                        from .auto_workflow import AutoWorkflow
                        value = AutoWorkflow(engine).start_manual_planning(pid, body)
                    else:
                        value = engine.start_job(pid,body)
                elif len(parts)==3 and method=='POST' and parts[2]=='integration': value=engine.integration(pid,body)
                elif len(parts)==3 and method=='POST' and parts[2]=='reassemble-plan': value=engine.reassemble_plan(pid,body)
                elif len(parts)==6 and parts[2]=='storyboards' and parts[4]=='segments' and method=='PATCH':
                    from .scoped_storyboard_edit import save
                    value=save(engine,pid,parts[3],parts[5],body)
                elif len(parts)==4 and parts[2]=='storyboards' and method=='PATCH':
                    from .text_results import TextResults
                    value=TextResults(engine).save(pid,parts[3],body)
                elif len(parts)==5 and parts[2]=='storyboards' and parts[4]=='recover-source' and method=='POST':
                    from .text_results import TextResults
                    value=TextResults(engine).recover_restricted_source(pid,parts[3],body)
                elif len(parts)==4 and parts[2]=='storyboards' and method=='POST':
                    from .text_results import TextResults
                    value=TextResults(engine).save(pid,parts[3],body,recover=True)
                else: raise FlowError('NOT_FOUND','接口不存在。',404)
            elif method=='GET' and len(parts)==3 and parts[0]=='jobs' and parts[2]=='progress': value=engine.job_progress(parts[1])
            elif method=='GET' and len(parts) in (2,3) and parts[0]=='jobs' and (len(parts)==2 or parts[2]=='result'):
                value=engine.get_job(parts[1],len(parts)==3)
            else: raise FlowError('NOT_FOUND','接口不存在。',404)
            return json_response(200,value,head)
        if method != 'GET': raise FlowError('NOT_FOUND','接口不存在。',404)
        if ui is None: raise FlowError('UI_NOT_CONFIGURED','尚未指定界面目录。',404)
        relative=path.lstrip('/') or 'index.html'
        if relative=='index.html' and (ui/'flow'/'index.html').is_file():
            relative='flow/index.html'
        target=(ui/relative).resolve()
        if not target.is_relative_to(ui) or any(x.startswith('.') for x in Path(relative).parts):
            raise FlowError('PATH_FORBIDDEN','文件路径不可访问。',403)
        if not target.is_file() or target.suffix.lower() not in STATIC_EXTENSIONS:
            raise FlowError('NOT_FOUND','文件不存在。',404)
        data=target.read_bytes();mime=mimetypes.guess_type(str(target))[0] or 'application/octet-stream'
        headers={'Content-Type':mime,'Content-Length':str(len(data)),'X-Content-Type-Options':'nosniff'}
        if target.suffix.lower()=='.html':
            headers['Cache-Control']='no-store'
        return Response(content=b'' if head else data,headers=headers)

    @app.api_route('/{route:path}',methods=['GET','HEAD','POST','PATCH','PUT','DELETE','OPTIONS'])
    async def handle(request: Request):
        head=request.method=='HEAD'
        try:
            guard(request)
            if request.method=='OPTIONS':
                return json_response(405,{'error':{'code':'METHOD_NOT_ALLOWED','message':'不支持跨来源访问。'}})
            method='GET' if head else request.method
            if method not in ('GET','POST','PATCH'):
                raise FlowError('METHOD_NOT_ALLOWED','接口不支持此操作。',405)
            path=unquote(request.url.path)
            if any(c in path for c in ('\\','\x00','\r','\n')) or any(x in ('.','..') for x in path.split('/')):
                raise FlowError('PATH_FORBIDDEN','文件路径不可访问。',403)
            body={}
            if method!='GET':
                try: length=int(request.headers.get('content-length','0'))
                except ValueError: raise FlowError('INVALID_LENGTH','请求长度无效。')
                if length<1 or length>BODY_LIMIT:
                    raise FlowError('BODY_TOO_LARGE','请求正文为空或过大。',413)
                chunks=[];received=0
                async for chunk in request.stream():
                    received+=len(chunk)
                    if received>BODY_LIMIT or received>length:
                        raise FlowError('BODY_TOO_LARGE','请求正文超过声明或允许的大小。',413)
                    chunks.append(chunk)
                if received!=length: raise FlowError('INVALID_LENGTH','请求正文未完整接收。')
                try:
                    body=json.loads(b''.join(chunks).decode('utf-8'),parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
                except (ValueError,UnicodeError): raise FlowError('INVALID_JSON','请求不是有效JSON。')
                if not isinstance(body,dict): raise FlowError('INVALID_JSON','正文必须是JSON对象。')
            elif request.headers.get('content-length') not in (None,'0'):
                raise FlowError('READ_BODY_FORBIDDEN','读取请求不可携带正文。')
            return await run_in_threadpool(dispatch,method,path,body,head)
        except FlowError as exc:
            error={'code':exc.code,'message':exc.message}
            if exc.details is not None: error['details']=exc.details
            return json_response(exc.status,{'error':error},head)
        except Exception:
            return json_response(500,{'error':{'code':'INTERNAL_ERROR','message':'本地处理失败，数据已保留；请检查输入格式。'}},head)

    return app


class UvicornHost:
    """Small lifecycle adapter; all HTTP parsing and request handling belong to ASGI."""
    def __init__(self, app, port):
        self.socket=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
        try: self.socket.bind(('127.0.0.1',port))
        except Exception: self.socket.close();raise
        self.server_port=self.socket.getsockname()[1]
        self.server_address=('127.0.0.1',self.server_port)
        app.state.port=self.server_port
        self.app=app
        self.server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=self.server_port,
            loop='asyncio',http='h11',ws='none',proxy_headers=False,access_log=False,log_level='error',
            server_header=False,date_header=True,timeout_keep_alive=5,timeout_graceful_shutdown=10))
        self.closed=threading.Event()

    def serve_forever(self):
        try: self.server.run(sockets=[self.socket])
        finally: self.closed.set();self.socket.close()

    def shutdown(self): self.server.should_exit=True
    def server_close(self): self.server.should_exit=True;self.socket.close()


def create_server(engine,ui_dir=None,port=0,domain_service=None):
    if port in (55361,57566,58319,52392,58623):
        raise ValueError('R52必须使用新端口，禁止占用已有工作台和测试服务。')
    return UvicornHost(create_app(engine,ui_dir,port,domain_service),port)
