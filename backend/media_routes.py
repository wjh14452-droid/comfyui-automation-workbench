"""R52 media HTTP adapters; no legacy store or process control."""
from fastapi import Body,Query,Request
from starlette.responses import FileResponse,Response
from .store import FlowError
from pathlib import PurePosixPath
from threading import Lock, BoundedSemaphore
from functools import lru_cache
from io import BytesIO


_preview_slots = BoundedSemaphore(2)


@lru_cache(maxsize=192)
def _card_jpeg(path, file_stamp):
    """Only picture cards use scaled previews. Do not change any stored candidate."""
    from PIL import Image, ImageOps
    with _preview_slots, Image.open(path) as image:
        if image.width * image.height > 24_000_000 or getattr(image, 'is_animated', False):
            return None
        image.draft("RGB", (512, 288))
        image.thumbnail((512, 288))
        result = ImageOps.exif_transpose(image)
        if 'A' in result.getbands() or 'transparency' in result.info:
            rgba = result.convert('RGBA')
            result = Image.new('RGB', rgba.size, 'white')
            result.paste(rgba, mask=rgba.getchannel('A'))
        buffer = BytesIO()
        result.convert('RGB').save(buffer, 'JPEG', quality=85)
        return buffer.getvalue()


def add_routes(router,engine,*,subtitle_service=None):
    from .media import MediaService
    from .media_providers import MediaSettings
    service=MediaService(engine);settings=MediaSettings(engine)
    bulk_progress={}
    progress_lock=Lock()
    from .local_exports import LocalExports
    from .subtitle_exports import DEFAULT_VARIANT
    local_exports=LocalExports(service,subtitle_service=subtitle_service)
    from .auto_edit import add_routes as add_editing_routes
    add_editing_routes(router,service,local_exports)
    from .character_audio import CharacterAudio
    audio=CharacterAudio(service)

    @router.get('/media/projects/{pid}/audio')
    def character_audio(pid:str):return audio.listing(pid)
    @router.post('/media/projects/{pid}/audio/{speaker}')
    def save_character_audio(pid:str,speaker:str,body:dict=Body(...)):return audio.save(pid,speaker,body)

    @router.get('/media/settings')
    def profile():return settings.public()
    @router.post('/media/settings')
    def configure(body:dict=Body(...)):return settings.configure(body)
    @router.get('/media/local-runtime')
    def local_runtime():
        from .local_runtime import status
        return status(engine.store.root)
    @router.post('/media/local-runtime')
    def configure_local_runtime(body:dict=Body(...)):
        from .local_runtime import save_config,status
        save_config(engine.store.root,body)
        return status(engine.store.root)
    @router.get('/media/projects/{pid}/library')
    def library(pid:str,known_version:int|None=Query(None,ge=0),compact:bool=False):return service.library(pid,known_version=known_version,compact=compact)
    @router.post('/media/projects/{pid}/images')
    def images(pid:str,body:dict=Body(...)):return service.start_image(pid,body)
    @router.post('/media/projects/{pid}/assets/{aid}/candidates/upload')
    def upload_candidate(pid:str,aid:str,body:dict=Body(...)):return service.upload_candidate(pid,aid,body)
    @router.post('/media/projects/{pid}/assets/import-images')
    def import_images(pid:str,body:dict=Body(...)):return service.upload_candidate_batch(pid,body)
    @router.get('/media/projects/{pid}/assets/{aid}/usage')
    def asset_usage(pid:str,aid:str):
        from .asset_reference_usage import read_usage
        return read_usage(engine.store,pid,aid)
    @router.get('/media/projects/{pid}/assets/manifest')
    def asset_manifest(pid:str):
        import json
        from urllib.parse import quote
        from . import assets
        from .store import FlowError
        from asset_manifest_export import ASSET_CATEGORIES
        with engine.store.read_context():
            row=engine.store.connection.execute('SELECT document FROM projects WHERE id=?',(pid,)).fetchone()
            if not row:raise FlowError('NOT_FOUND','项目不存在。',404)
            p=json.loads(row['document'])
            if p.get('deleted_at'):raise FlowError('NOT_FOUND','项目不存在。',404)
            by_id=assets.catalog(p)
            rows=[a for a in p.get('assets',[]) if a.get('asset_type') in ('LOOK','LOCATION','PROP','GROUP') and assets.availability(a,by_id)[0]]
        if not rows:raise FlowError('ASSET_MANIFEST_EMPTY','当前没有需要出图的资产。',422)
        # Parent identity remains metadata for naming but is not an export row.
        ASSET_CATEGORIES.setdefault('GROUP','群像')
        from asset_manifest_export import asset_manifest_rows
        from .asset_identity import character_labels, entry, apply_manifest_name, SEX
        labels=character_labels(p)
        fields={a['asset_id']:entry(a,by_id,labels) for a in rows}
        enriched=asset_manifest_rows(list(by_id.values()))
        names={r['asset_id']:r for r in enriched}
        # The existing exporter derives parent names from its input. Give it the
        # full catalog, then filter rows before composing the ZIP below.
        import csv,io,zipfile
        from asset_manifest_export import CSV_FIELDS,_csv_cell
        # Keep the stable import ID first and the raw role name available to integrators.
        selected=[]
        for asset in rows:
            item=names[asset['asset_id']]
            info=fields[asset['asset_id']]
            if card:=info.get('character_label'):
                item['original_character_name']=item['character_name']
                apply_manifest_name(item,card)
                item['character_gender']=SEX.get(card['gender'],'性别未明')
                item['gender_basis']=card['basis']
                if info.get('expected_identity'):item['expected_identity']=info['expected_identity']
            selected.append(item)
        columns=CSV_FIELDS
        if any('character_gender' in r for r in selected):columns+=(('character_gender','性别'),('gender_basis','命名依据'),('expected_identity','角色设定'))
        text=io.StringIO(newline='');writer=csv.writer(text,lineterminator='\r\n')
        writer.writerow([label for _,label in columns])
        for item in selected:writer.writerow([_csv_cell(item.get(key,'')) for key,_ in columns])
        manifest={'format':'nailong-v2-asset-manifest','schema_version':2,'project':{'id':pid,'name':p.get('name','')},'asset_count':len(selected),'assets':selected}
        archive=io.BytesIO()
        with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr('资产清单.csv',text.getvalue().encode('utf-8-sig'))
            bundle.writestr('资产清单.json',(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n').encode('utf-8'))
        return Response(archive.getvalue(),media_type='application/zip',headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote('资产清单.zip')})
    @router.post('/media/projects/{pid}/assets/{aid}/candidates/{cid}/review')
    def review(pid:str,aid:str,cid:str,body:dict=Body(...)):return service.review(pid,aid,cid,body)
    @router.post('/media/projects/{pid}/assets/approve-latest')
    def approve_latest(pid:str,body:dict=Body(...)):return service.approve_latest(pid,body)
    @router.get('/media/projects/{pid}/preflight')
    def preflight(pid:str,episode_id:str=Query(...)):return service.preflight(pid,episode_id)
    @router.get('/media/projects/{pid}/videos')
    def videos(pid:str,episode_id:str|None=None,compact:bool=False):
        from .recovered_video_candidates import for_episode
        result=service.videos(pid,episode_id,compact=compact)
        result['recovered_candidates']=for_episode(engine.store,pid,episode_id)
        return result
    @router.get('/media/projects/{pid}/subtitle-sources')
    def subtitle_sources(pid:str,episodes:str):
        from .subtitle_sources import identify
        return identify(service,pid,episodes.split(','))
    @router.get('/media/projects/{pid}/video-status')
    def video_status(pid:str,episode_id:str=Query(...)):return service.video_status(pid,episode_id)
    @router.get('/media/projects/{pid}/videos/{eid}/segments/{sid}/prompt')
    def read_video_prompt(pid:str,eid:str,sid:str):return service.video_prompt(pid,eid,sid)
    @router.get('/media/projects/{pid}/videos/{eid}/local-dialogue-expansion')
    def inspect_local_dialogue_expansion(pid:str,eid:str):
        from .local_dialogue_expansion import inspect
        return inspect(engine,pid,eid)
    @router.post('/media/projects/{pid}/videos/{eid}/local-dialogue-expansion')
    def save_local_dialogue_expansion(pid:str,eid:str,body:dict=Body(...)):
        from .local_dialogue_expansion import save
        return save(engine,pid,eid,body)
    @router.get('/media/projects/{pid}/videos/{eid}/segments/{sid}/submission')
    def video_submission(pid:str,eid:str,sid:str,job_id:str=Query(...)):return service.video_submission(pid,eid,sid,job_id)
    @router.post('/media/projects/{pid}/videos/{eid}/segments/{sid}/text-person/{binding_ref}')
    def approve_text_person(pid:str,eid:str,sid:str,binding_ref:str,body:dict=Body(...)):return service.approve_text_person(pid,eid,sid,binding_ref,body)
    @router.put('/media/projects/{pid}/videos/{eid}/segments/{sid}/prompt')
    def save_video_prompt(pid:str,eid:str,sid:str,body:dict=Body(...)):return service.video_prompt(pid,eid,sid,body)
    @router.post('/media/projects/{pid}/videos')
    def generate(pid:str,body:dict=Body(...)):return service.start_video(pid,body)
    @router.post('/media/projects/{pid}/videos/all')
    def generate_all(pid:str,body:dict=Body(...)):
        request_id=body.get('request_id')
        if not isinstance(request_id,str) or not request_id.strip() or len(request_id)>200:
            return service.start_all_videos(pid,body)
        key=(pid,request_id)
        with progress_lock:
            track=key not in bulk_progress
            if track:
                bulk_progress[key]={'stage':'preparing','episode':0,'total':0}
        if not track:
            return service.start_all_videos(pid,body)

        def update(value):
            with progress_lock:
                bulk_progress[key]=value
        try:
            return service.start_all_videos(pid,body,progress=update)
        finally:
            with progress_lock:
                bulk_progress.pop(key,None)

    @router.get('/media/projects/{pid}/videos/all/progress')
    def read_bulk_video_progress(pid:str,request_id:str=Query(...,min_length=1,max_length=200)):
        with progress_lock:
            return bulk_progress.get((pid,request_id),{'stage':'idle','episode':0,'total':0})
    @router.post('/media/projects/{pid}/videos/approve-all')
    def approve_videos(pid:str,body:dict=Body(...)):return service.approve_all_videos(pid,body)
    @router.post('/media/projects/{pid}/videos/{job_id}/approve')
    def approve_video(pid:str,job_id:str,body:dict=Body(...)):return service.approve_video(pid,job_id,body)
    @router.post('/media/projects/{pid}/exports')
    def export(pid:str,body:dict=Body(...)):return service.start_export(pid,body)
    @router.post('/media/projects/{pid}/exports/approved')
    def export_approved(pid:str,body:dict=Body(...)):return service.start_approved_exports(pid,body)
    @router.get('/media/projects/{pid}/exports/approved/status')
    def approved_status(pid:str,request_id:str|None=None):return service.approved_export_status(pid,request_id)
    @router.get('/media/projects/{pid}/exports/settings')
    def export_settings(pid:str):return local_exports.settings(pid)
    @router.put('/media/projects/{pid}/exports/settings')
    def save_export_settings(pid:str,body:dict=Body(...)):return local_exports.save_settings(pid,body)
    @router.post('/media/projects/{pid}/exports/approved/local')
    def start_local_export(pid:str,body:dict=Body(...)):return local_exports.start(pid,body.get('request_id'),body.get('variant',DEFAULT_VARIANT))
    @router.api_route('/media/projects/{pid}/exports/episode/{jid}/download',methods=['GET','HEAD'])
    def download_episode(pid:str,jid:str,variant:str=DEFAULT_VARIANT):
        source,name=local_exports.download(pid,jid,variant)
        mime='video/x-matroska' if source.path.suffix.lower()=='.mkv' else 'video/mp4'
        return FileResponse(source.path,media_type=mime,filename=name,headers={
            'X-R52-Export-Source':source.reason,'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})
    @router.get('/media/projects/{pid}/exports/approved/local')
    def latest_local_export(pid:str):return {'export':local_exports.latest(pid)}
    @router.get('/media/projects/{pid}/exports/approved/local/{token}')
    def local_export_status(pid:str,token:str):return local_exports.status(pid,token)
    @router.post('/media/projects/{pid}/exports/approved/local/{token}/open')
    def open_local_export(pid:str,token:str):return local_exports.open_folder(pid,token)
    @router.get('/media/projects/{pid}/exports/approved/download')
    def approved_download(pid:str,request_id:str|None=None):
        # A cached old page must not start another heavyweight ZIP operation.
        raise FlowError('EXPORT_MOVED_TO_LOCAL', '导出已改为保存到项目指定文件夹，请刷新工作台后使用一键导出。', 410)
    @router.post('/media/projects/{pid}/jobs/{jid}/poll')
    def poll(pid:str,jid:str,body:dict=Body(...)):return service.start_poll(pid,jid,body)
    @router.api_route('/media/files/{relative:path}',methods=['GET','HEAD'])
    def file(relative:str,request:Request):
        parts=PurePosixPath(relative).parts
        if not parts or parts[0]!='media' or any(p in ('.','..') for p in parts) or '\\' in relative or ':' in relative:
            raise FlowError('MEDIA_FILE_INVALID','媒体文件路径无效。',422)
        path=(engine.store.root/relative).resolve()
        if not path.is_relative_to(engine.store.root.resolve()/'media') or not path.is_file():
            raise FlowError('MEDIA_FILE_MISSING','媒体文件不存在。',404)
        mime={'.png':'image/png','.jpg':'image/jpeg','.jpeg':'image/jpeg','.webp':'image/webp','.mp4':'video/mp4','.wav':'audio/wav','.mp3':'audio/mpeg'}.get(path.suffix.lower())
        if not mime:raise FlowError('MEDIA_FILE_TYPE','该媒体类型不支持预览。',422)
        if mime.startswith('image/') and request.query_params.get('preview') == '1':
            from .library_file_cache import stamp
            try:
                content = _card_jpeg(path, stamp(path))
            except (ImportError, OSError, ValueError, SyntaxError):
                content = None
            if content:
                return Response(content,media_type='image/jpeg',headers={'X-Content-Type-Options':'nosniff','Cache-Control':'private, max-age=3600'})
        # Range playback must not rehash an entire episode on every seek.
        return FileResponse(path,media_type=mime,filename=path.name,content_disposition_type='inline',headers={'X-Content-Type-Options':'nosniff','Cache-Control':'private, max-age=3600'})
