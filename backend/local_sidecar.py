"""Use the local Agent environment and the installed STTN runtime. Both services exit with the owning web process."""
from pathlib import Path
import os,sys,threading,argparse,ctypes,time
ROOT=Path(__file__).resolve().parents[1]
def parent_monitor(pid,stop):
    if os.name!='nt':return
    from ctypes import wintypes
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel.OpenProcess.restype=wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
    kernel.WaitForSingleObject.restype=wintypes.DWORD
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=kernel.OpenProcess(0x00100000,False,pid)
    if not handle:raise SystemExit('启动进程已退出。')
    def watch():
        try:
            if kernel.WaitForSingleObject(handle,0xFFFFFFFF)==0:
                stop()
        finally:kernel.CloseHandle(handle)
    threading.Thread(target=watch,daemon=True,name='R52-web-lifetime').start()

def run():
    p=argparse.ArgumentParser()
    p.add_argument('module',choices=('agent','subtitle'))
    p.add_argument('--data-dir',type=Path,required=True)
    p.add_argument('--port',type=int,required=True)
    p.add_argument('--workbench-port',type=int,required=True)
    p.add_argument('--owner',type=int,required=True)
    a=p.parse_args()
    data=a.data_dir.resolve(strict=True)
    if not (data/'r52.sqlite3').is_file():raise SystemExit('找不到工作台数据。')
    sys.path.insert(0,str(ROOT))
    from backend.local_companions import STTN
    if a.module=='agent':
        home=data/'workbench'/'project-agent'
        if home.resolve()!=home:raise SystemExit('Agent 配置目录不能是链接。')
        home.mkdir(parents=True,exist_ok=True)
        os.environ.update(R52_AGENT_ROOT=str(home),R52_AGENT_WORKBENCH_DATA=str(data),R52_AGENT_WORKBENCH_PORT=str(a.workbench_port),
             R52_AGENT_UI_PORT=str(a.port),R52_AGENT_FFMPEG=str(Path(os.getenv('R52_FFMPEG_BIN') or ROOT/'bin')/'ffmpeg.exe'),
             LANGSMITH_TRACING='false',LANGCHAIN_TRACING_V2='false')
        import uvicorn
        from agent_isolated_ui import server
        sys.modules.setdefault('server',server)
        service=uvicorn.Server(uvicorn.Config(server.app,host='127.0.0.1',port=a.port,log_level='warning',proxy_headers=False))
        parent_monitor(a.owner,lambda:setattr(service,'should_exit',True))
        service.run()
        return
    tool=STTN
    from backend import subtitle_service
    from backend.subtitle_exports import output_root
    output=output_root()
    if data.parent==ROOT/'tests/work' and data.name.startswith('r376-smoke-'):
        output=data/'result'
    sys.argv=[sys.argv[0],'--tool',str(tool),'--data-dir',str(data),'--output-dir',str(output),
              '--workbench-port',str(a.workbench_port),'--port',str(a.port)]
    subtitle_service.main(lambda stop:parent_monitor(a.owner,stop))
if __name__=='__main__':run()
