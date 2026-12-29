"""Freeze the real R52 app, then call the official pinned Velopack CLI.

This script is a build orchestrator, not a package installer or delta engine.
No application data, credentials, user Skill files, tests or real script seeds
are included. Customer builds require Windows publisher signing; unsigned output
is available only for an explicitly named Isolation test application/channel.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

ROOT=Path(__file__).resolve().parents[1]
PILOT=ROOT.parent/'velopack-pilot'
PINNED_VELOPACK='1.2.161'


def hash_file(path):
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):
            digest.update(block)
    return digest.hexdigest()


def parser():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--version',required=True)
    p.add_argument('--pack-id',default='Nailong.Workbench.R52')
    p.add_argument('--channel',default='customer')
    p.add_argument('--output-dir',required=True)
    p.add_argument('--python',default=str(PILOT/'venv/Scripts/python.exe'))
    p.add_argument('--dependency-site',default=str(Path(__file__).resolve().parents[1]/'.venv/Lib/site-packages'))
    p.add_argument('--vpk-dll',default=str(PILOT/'vpk/tools/net8.0/any/vpk.dll'))
    p.add_argument('--dotnet',default='dotnet')
    p.add_argument('--allow-unsigned-test',action='store_true')
    p.add_argument('--trusted-publisher-thumbprint',default=None)
    p.add_argument('--freeze-only',action='store_true')
    return p


def run(command,log,env):
    started=time.perf_counter()
    with Path(log).open('w',encoding='utf-8') as output:
        result=subprocess.run(command,cwd=ROOT,env=env,stdout=output,stderr=subprocess.STDOUT,
                              creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    elapsed=time.perf_counter()-started
    if result.returncode:
        raise RuntimeError('构建命令失败（'+str(result.returncode)+'），日志：'+str(log))
    return elapsed


def build(args):
    if not re.fullmatch(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?',args.version):
        raise ValueError('Velopack版本必须是明确的SemVer。')
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9._-]{2,79}',args.pack_id):
        raise ValueError('发行AppId格式无效。')
    if args.allow_unsigned_test:
        if 'Isolation' not in args.pack_id or args.channel not in ('isolation','pilot'):
            raise ValueError('未签名包只允许Isolation AppId和isolation/pilot频道。')
    elif not args.trusted_publisher_thumbprint:
        raise ValueError('客户发行默认要求真实发布证书指纹；没有证书不能伪装签名发行。')
    elif not re.fullmatch(r'[0-9A-Fa-f]{40}',args.trusted_publisher_thumbprint):
        raise ValueError('Windows发布证书指纹应为40位十六进制SHA1标识。')
    executable=Path(args.python).resolve()
    dependency=Path(args.dependency_site).resolve()
    vpk=Path(args.vpk_dll).resolve()
    if not executable.is_file() or not dependency.is_dir() or not vpk.is_file():
        raise ValueError('缺少已验证的隔离Python、应用依赖目录或官方vpk工具。')
    rule=ROOT/'backend/policies/storyboard_defaults.json'
    if not rule.is_file():
        raise ValueError('缺少不含项目资料的通用分镜规则模板；拒绝打包真实seed剧本。')
    output=Path(args.output_dir).resolve()
    artifacts=output/'artifacts'
    artifacts.mkdir(parents=True,exist_ok=True)
    if list(artifacts.glob('*-'+args.version+'-*-full.nupkg')):
        raise ValueError('该版本发行包已存在，不覆盖已制作的版本。')
    workspace=ROOT/'work/velopack-builds'/(args.version+'-'+uuid.uuid4().hex[:8])
    workspace.mkdir(parents=True,exist_ok=False)
    release_marker=workspace/'packaged_release.json'
    release_marker.write_text(json.dumps({'product':'nailong-workbench-r52','version':args.version,'app_id':args.pack_id,
                                         'channel':args.channel,'unsigned_isolation_fixture':args.allow_unsigned_test},ensure_ascii=False,indent=2),'utf-8')
    env=dict(os.environ)
    env['PYTHONPATH']=str(dependency)+(os.pathsep+env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    env['PYTHONDONTWRITEBYTECODE']='1'
    if not args.allow_unsigned_test and not any(env.get(key) for key in ('VPK_SIGN_PARAMS','VPK_SIGN_TEMPLATE','VPK_AZURE_TRUSTED_SIGN_FILE')):
        # Official vpk delegates this to bundled signtool and the current user's
        # Windows certificate store. The public thumbprint is not a private key.
        env['VPK_SIGN_PARAMS']='/sha1 '+args.trusted_publisher_thumbprint.upper()+' /fd sha256 /tr http://timestamp.digicert.com /td sha256'
    probe=subprocess.run([str(executable),'-c',"import importlib.metadata,PyInstaller,json;print(json.dumps({'velopack':importlib.metadata.version('velopack'),'pyinstaller':PyInstaller.__version__}))"],
                         env=env,text=True,capture_output=True,check=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    versions=json.loads(probe.stdout.strip())
    if versions['velopack']!=PINNED_VELOPACK:
        raise ValueError('Python Velopack SDK与固定CLI版本不一致。')
    cli_probe=subprocess.run([args.dotnet,str(vpk),'-h','--skip-updates','-x'],env=env,text=True,capture_output=True,check=True,
                             creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    cli_version=re.search(r'Velopack CLI\s+(\d+\.\d+\.\d+)',cli_probe.stdout)
    if not cli_version or cli_version.group(1)!=PINNED_VELOPACK:
        raise ValueError('官方vpk CLI必须与SDK固定为'+PINNED_VELOPACK+'。')
    versions['vpk']=cli_version.group(1)
    metadata=['fastapi','uvicorn','starlette','pydantic','pydantic_core','typing_extensions','annotated_doc']
    freeze=[str(executable),'-m','PyInstaller','--onedir','--console','--noconfirm','--clean','--name','NailongR52',
            '--distpath',str(workspace/'dist'),'--workpath',str(workspace/'analysis'),'--specpath',str(workspace),
            '--paths',str(dependency),'--collect-submodules','uvicorn',
            '--hidden-import','backend.server','--hidden-import','backend.worker',
            '--hidden-import','backend.native',
            '--add-data',str(release_marker)+os.pathsep+'.',
            '--add-data',str(ROOT/'web')+os.pathsep+'web',
            '--add-data',str(ROOT/'backend/vendor/core')+os.pathsep+'backend/vendor/core',
            '--add-data',str(ROOT/'backend/policies')+os.pathsep+'backend/policies']
    for name in metadata:freeze+=['--copy-metadata',name]
    freeze.append(str(ROOT/'r52_desktop.py'))
    # New media capability ships its own tools and offline verification samples.
    for source,destination in ((ROOT/'bin','bin'),(ROOT/'backend/fixtures/media','backend/fixtures/media')):
        if source.is_dir():freeze[-1:-1]=['--add-data',str(source)+os.pathsep+destination]
    freeze_seconds=run(freeze,workspace/'freeze.log',env)
    distribution=workspace/'dist/NailongR52'
    files=[p for p in distribution.rglob('*') if p.is_file()]
    for item in files:
        relative=item.relative_to(distribution)
        if any(part.lower() in ('data','credentials','tests','seed','qa-data') for part in relative.parts):
            raise RuntimeError('冻结输出包含保护目录：'+str(relative))
        if item.suffix.lower() in ('.sqlite3','.db','.dpapi'):
            raise RuntimeError('冻结输出包含应用数据文件：'+str(relative))
    receipt={'app_id':args.pack_id,'version':args.version,'channel':args.channel,
             'unsigned_isolation_fixture':args.allow_unsigned_test,'versions':versions,
             'vpk_dll_sha256':hash_file(vpk),'rule_sha256':hash_file(rule),
             'freeze_seconds':freeze_seconds,'freeze_directory':str(distribution),
             'freeze_files':len(files),'protected_data_included':False,'package_directory':str(artifacts)}
    if not args.freeze_only:
        pack=[args.dotnet,str(vpk),'pack','--packId',args.pack_id,'--packVersion',args.version,
              '--packDir',str(distribution),'--mainExe','NailongR52.exe','--packTitle','Nailong R52 Workbench',
              '--runtime','win-x64','--channel',args.channel,'--noInst' if args.allow_unsigned_test else '--noPortable',
              '--outputDir',str(artifacts),'--delta','BestSpeed','--skip-updates','-x','-y']
        receipt['pack_seconds']=run(pack,workspace/'vpk-pack.log',env)
        receipt['artifacts']=[{'file':p.name,'bytes':p.stat().st_size,'sha256':hash_file(p)} for p in artifacts.iterdir() if p.is_file()]
        if not args.allow_unsigned_test:
            sys.path.insert(0,str(ROOT))
            from backend.publisher_trust import sign_feed
            receipt['publisher_signature']=sign_feed(artifacts,args.trusted_publisher_thumbprint)
    (workspace/'build-receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),'utf-8')
    (output/('build-receipt-'+args.version+'.json')).write_text(json.dumps(receipt,ensure_ascii=False,indent=2),'utf-8')
    return receipt


if __name__=='__main__':
    try:
        print(json.dumps(build(parser().parse_args()),ensure_ascii=False,indent=2))
    except Exception as exc:
        print(json.dumps({'status':'BUILD_FAILED','error':str(exc)},ensure_ascii=False))
        raise SystemExit(1)
