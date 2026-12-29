"""Per-installation editing preferences. Text instructions are never executed as scripts."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import threading
import time
import uuid
import zipfile

from .store import FlowError

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = 'r52-auto-edit'
LIMIT = 128 * 1024


def problem(message, status=422):
    return FlowError('EDIT_SKILL', message, status)


def text_digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name('.' + uuid.uuid4().hex + '.tmp')
    try:
        with temp.open('x', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def codex_path():
    """Discover an external CLI, including desktop and npm native Windows installs."""
    override = os.environ.get('R52_CODEX_CLI')
    if override:
        p = Path(override)
        return p.resolve() if p.is_absolute() and p.is_file() and p.name.lower() in ('codex.exe','codex') else None
    name = 'codex.exe' if os.name == 'nt' else 'codex'
    found = shutil.which(name)
    if found:
        return Path(found).resolve()
    home = Path.home()
    local = Path(os.environ.get('LOCALAPPDATA') or home/'AppData/Local')
    roaming = Path(os.environ.get('APPDATA') or home/'AppData/Roaming')
    candidates = [home/'.local/bin'/name, home/'bin'/name, local/'Programs/Codex'/name]
    try:
        candidates.extend((local/'OpenAI/Codex/bin').glob('*/codex.exe'))
        npm = roaming/'npm/node_modules/@openai/codex'
        for location in (npm,npm/'node_modules/@openai/codex-win32-x64',npm/'node_modules/@openai/codex-win32-arm64'):
            candidates.extend(location.glob('vendor/*-pc-windows-msvc/codex/codex.exe'))
        return max((p for p in candidates if p.is_file()), key=lambda p:p.stat().st_mtime_ns, default=None)
    except OSError:
        return None


def skill_text(body):
    content = body.get('content')
    if 'archive' in body:
        encoded = body['archive']
        if not isinstance(encoded,str) or len(encoded)>8*1024*1024:
            raise problem('Skill 压缩包请控制在 6 MB 以内。')
        try:
            with zipfile.ZipFile(io.BytesIO(base64.b64decode(encoded, validate=True))) as bundle:
                entries = [item for item in bundle.infolist() if not item.is_dir()
                           and item.filename.replace('\\','/').split('/')[-1].lower()=='skill.md'
                           and '__MACOSX' not in item.filename.split('/')]
                if len(entries)!=1:
                    raise problem('请选择只包含一份 SKILL.md 的压缩包。')
                entry = entries[0]
                if entry.file_size>LIMIT:
                    raise problem('SKILL.md 超过 128 KB，请精简内容。')
                with bundle.open(entry) as stream:
                    content = stream.read(LIMIT+1).decode('utf-8-sig')
        except (ValueError, zipfile.BadZipFile, OSError, RuntimeError, EOFError) as exc:
            raise problem('请使用未加密的 ZIP 和 UTF-8 编码的 SKILL.md。') from exc
    if not isinstance(content,str):
        raise problem('请上传或填写剪辑说明。')
    content = content.lstrip('\ufeff').strip()
    if not content or '\x00' in content or '\ufffd' in content or len(content.encode('utf-8'))>LIMIT:
        raise problem('剪辑说明需要是非空的 UTF-8 文本，最大 128 KB。')
    return content


class SkillLibrary:
    def __init__(self, root):
        self.path = root/'workbench'/'auto-edit'/'settings.json'
        self.lock = threading.RLock()
        self.default = {'id':DEFAULT,'name':'短剧精剪 · 保留剧情与原声','builtin':True,
                        'content':(ROOT/'backend/policies'/DEFAULT/'SKILL.md').read_text('utf-8-sig').strip()}

    def _load(self):
        if not self.path.is_file():
            return {'revision':0,'selected':DEFAULT,'skills':[],'cli_mode':False}
        try:
            data = json.loads(self.path.read_text('utf-8-sig'))
            if not isinstance(data.get('skills'),list) or type(data.get('revision')) is not int:
                raise ValueError
            return data
        except (OSError, ValueError, AttributeError) as exc:
            raise problem('剪辑设置读取失败，原文件已保留。',409) from exc

    def _pick(self, data, key=None):
        key = key or data['selected']
        skill = next((s for s in [self.default,*data['skills']] if s['id']==key),None)
        if not skill:
            raise problem('这份剪辑 Skill 已删除，请刷新后重新选择。',404)
        return {**skill,'sha256':text_digest(skill['content'])}

    def current(self, key=None):
        with self.lock:
            return self._pick(self._load(),key)

    def snapshot(self, brief=False):
        with self.lock:
            data = self._load()
            path = codex_path()
            cli = bool(data.get('cli_mode'))
            result = {'detected':bool(path),'cli_mode':cli,'show':bool(path) or cli,
                      'cli':str(ROOT/'r52-edit.cmd'),'revision':data['revision'],'selected':data['selected']}
            if not brief:
                result['agent_path'] = str(path or '')
                result['skills'] = [{**s,'sha256':text_digest(s['content'])} for s in [self.default,*data['skills']]]
            return result

    def change(self, body):
        with self.lock:
            data = self._load()
            if body.get('revision')!=data['revision']:
                raise problem('剪辑设置已在其他窗口修改，请刷新后再操作。',409)
            action = body.get('action')
            if action=='cli_mode':
                if type(body.get('enabled')) is not bool:
                    raise problem('请指定是否开启外部 CLI 接入。')
                data['cli_mode']=body['enabled']
            elif action in ('select','delete'):
                key=body.get('id')
                if not key:
                    raise problem('请选择剪辑 Skill。')
                item=self._pick(data,key)
                if action=='select':
                    data['selected']=key
                else:
                    if item['builtin']:
                        raise problem('内置默认方案保留用于恢复。可以删除自己添加的 Skill。')
                    data['skills']=[s for s in data['skills'] if s['id']!=key]
                    if data['selected']==key:
                        data['selected']=DEFAULT
            elif action in ('save','upload'):
                name=body.get('name')
                if not isinstance(name,str) or not 1<=len(name.strip())<=80 or not name.strip().isprintable():
                    raise problem('请填写 1 到 80 个字符的方案名称。')
                name=name.strip()
                content=skill_text(body)
                key=body.get('id')
                if key and self._pick(data,key)['builtin']:
                    raise problem('内置方案请另存为新 Skill。')
                if any(s['id']!=key and s['name'].casefold()==name.casefold() for s in [self.default,*data['skills']]):
                    raise problem('已有同名方案，请换个名称或编辑原方案。',409)
                key=key or uuid.uuid4().hex
                new=dict(id=key,name=name,content=content,builtin=False,updated_at=time.time())
                data['skills']=[s for s in data['skills'] if s['id']!=key]+[new]
                if body.get('select',True):
                    data['selected']=key
            else:
                raise problem('不支持的剪辑设置操作。')
            data['revision']+=1
            write_json(self.path,data)
            return self.snapshot()
