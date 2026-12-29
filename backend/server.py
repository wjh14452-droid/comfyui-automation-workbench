"""R52 web entrypoint. Never owns, launches or stops the durable worker."""
from pathlib import Path
import argparse
import json
import os
import sys
import uuid

if __package__ in (None,''):
    sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
    from backend.engine import Engine
    from backend.provider import make_provider, FixtureProvider
    from backend.domains import DomainService
    from backend.asgi import create_server, create_app
else:
    from .engine import Engine
    from .provider import make_provider, FixtureProvider
    from .domains import DomainService
    from .asgi import create_server, create_app

ROOT=Path(__file__).resolve().parent.parent
OfflineProvider=FixtureProvider


def isolated_data_path(value):
    from backend.data_home import validate_store_path
    return validate_store_path(value,ROOT)


def build_engine(data_dir,mode='fixture',fixture_delay=0):
    provider=make_provider(mode=mode,fixture_delay=fixture_delay)
    engine=Engine(data_dir,provider=provider,seed=False)
    domains=DomainService(engine)
    engine.bind_profile_loaders(domains.public_profile,domains.load_provider_configuration)
    engine.bind_skill_loader(domains.frozen_skill_for_new_job)
    return engine,domains


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port',type=int,default=0)
    parser.add_argument('--data-dir',default=str(ROOT/'data'))
    parser.add_argument('--web-dir',default=str(ROOT/'web'))
    parser.add_argument('--provider',choices=('configured','managed'),default='managed')
    parser.add_argument('--fixture-delay',type=float,default=0,help=argparse.SUPPRESS)
    parser.add_argument('--meta-dir',default=str(ROOT/'报告'))
    args=parser.parse_args()
    try:
        data=isolated_data_path(args.data_dir)
        web=Path(args.web_dir).resolve()
        if not web.is_dir() or not web.is_relative_to(ROOT):
            raise ValueError('网页目录必须位于当前R52版本内。')
        meta=Path(args.meta_dir).resolve()
        if not (meta.is_relative_to(ROOT) or meta.is_relative_to(data/'runtime')) or meta==web or meta.is_relative_to(web):
            raise ValueError('运行记录必须放在当前R52的非公开目录。')
        engine,domains=build_engine(data,args.provider,max(0,args.fixture_delay))
        server=create_server(engine,web,args.port,domain_service=domains)
    except (ValueError,OSError) as exc:
        parser.error(str(exc))
    from backend.build_info import BUILD_ID, RELEASE
    record={'version':'R52','release':RELEASE,'build_id':BUILD_ID,'role':'R52-web','transport':'fastapi+uvicorn','pid':os.getpid(),
        'url':f'http://127.0.0.1:{server.server_port}','port':server.server_port,
        'data_dir':str(data),'provider':args.provider,'offline_fake':bool(engine.provider.profile().get('offline_fake',False)),
        'worker_owned_by_web':False}
    meta.mkdir(parents=True,exist_ok=True)
    temporary=meta/('web-'+uuid.uuid4().hex+'.tmp')
    temporary.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
    os.replace(temporary,meta/'runtime_web.json')
    print(json.dumps(record,ensure_ascii=False),flush=True)
    # Persist the exit reason when the interpreter can still run Python code.
    # Forced exits are recorded by the independent guard through a process handle.
    def lifecycle(reason, error=None):
        from datetime import datetime
        event=dict(at=datetime.now().astimezone().isoformat(timespec='milliseconds'),
                   pid=os.getpid(),parent=os.getppid(),port=server.server_port,reason=reason,
                   build=BUILD_ID)
        if error is not None:
            event.update(error=type(error).__name__,errno=getattr(error,'errno',None))
        try:
            with (meta/'web-lifecycle.jsonl').open('a',encoding='utf8')as sink:
                sink.write(json.dumps(event,ensure_ascii=False)+'\n')
        except OSError:pass
    lifecycle('serving')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        lifecycle('keyboard_interrupt')
    except BaseException as exc:
        lifecycle('interpreter_error',exc)
        raise
    else:
        lifecycle('server_returned')
    finally:
        server.server_close()


if __name__=='__main__':main()
