"""Small, persistent UI branding; independent from project data and API profiles."""
import base64
import binascii
import io
import json
from contextlib import closing
from PIL import Image, ImageOps, UnidentifiedImageError
from fastapi import APIRouter, Body
from .store import FlowError

DEFAULT_NAME = 'comfyui自动化工作台'
MAX_IMAGE_BYTES = 2 * 1024 * 1024


def default():
    return {'name': DEFAULT_NAME, 'logo': None, 'revision': 0}


def initialize(store):
    with store._short_write() as db:
        db.execute('CREATE TABLE IF NOT EXISTS workbench_branding (id INTEGER PRIMARY KEY CHECK(id=1), document TEXT NOT NULL)')


def read(store):
    with closing(store._connect()) as db:
        row = db.execute('SELECT document FROM workbench_branding WHERE id=1').fetchone()
    return json.loads(row['document']) if row else default()


def normalize_logo(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > MAX_IMAGE_BYTES * 4 // 3 + 64:
        raise FlowError('INVALID_LOGO', '图片最大为 2 MB，请选择 PNG、JPG 或 WebP。', 422)
    try:
        header, encoded = value.split(',', 1)
        if header not in ('data:image/png;base64', 'data:image/jpeg;base64', 'data:image/webp;base64'):
            raise ValueError('type')
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError('size')
        with Image.open(io.BytesIO(raw)) as original:
            if original.format not in ('PNG', 'JPEG', 'WEBP') or original.width * original.height > 16_000_000:
                raise ValueError('dimensions')
            image = ImageOps.exif_transpose(original).convert('RGBA')
            image.thumbnail((256, 256), Image.Resampling.LANCZOS)
            result = io.BytesIO()
            image.save(result, 'PNG')
        return 'data:image/png;base64,' + base64.b64encode(result.getvalue()).decode('ascii')
    except (ValueError, binascii.Error, OSError, UnidentifiedImageError, Image.DecompressionBombError):
        raise FlowError('INVALID_LOGO', '无法读取图片，请选择有效的 PNG、JPG 或 WebP（最大 2 MB、1600 万像素）。', 422)


def save(store, body):
    revision = body.get('expected_revision')
    if type(revision) is not int or revision < 0:
        raise FlowError('INVALID_REVISION', '请先读取工作台外观设置。', 422)
    reset = body.get('reset') is True
    name = DEFAULT_NAME if reset else body.get('name')
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 30 or any(ord(c) < 32 for c in name):
        raise FlowError('INVALID_NAME', '工作台名称需为 1–30 个字符，不能包含换行。', 422)
    logo = None if reset else normalize_logo(body.get('logo'))
    with store._short_write() as db:
        row = db.execute('SELECT document FROM workbench_branding WHERE id=1').fetchone()
        previous = json.loads(row['document']) if row else default()
        if previous['revision'] != revision:
            raise FlowError('VERSION_CONFLICT', '外观已在其他页面修改，请重新读取后保存。', 409)
        result = {'name': name.strip(), 'logo': logo, 'revision': revision + 1}
        db.execute('INSERT INTO workbench_branding VALUES(1,?) ON CONFLICT(id) DO UPDATE SET document=excluded.document', (json.dumps(result, ensure_ascii=False),))
    return result


def create_router(store):
    initialize(store)
    router = APIRouter()

    @router.get('/branding')
    def get_branding():
        return read(store)

    @router.put('/branding')
    def put_branding(body: dict = Body(...)):
        return save(store, body)

    return router
