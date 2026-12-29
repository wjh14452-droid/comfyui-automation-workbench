"""R52 media boundary: real files, one submission, explicit unknown outcomes.

Protocol sources: OpenAI Images reference; MiniMax H3 V2 create/query reference
and MiniMax-AI/MiniMax-H3 official examples; ComfyUI server route reference.
No legacy store, GPU pool, Comfy process launcher or automatic POST retry.
"""
from pathlib import Path
import base64,copy,hashlib,io,json,mimetypes,os,re,shutil,subprocess,time,uuid
import urllib.request,urllib.error,urllib.parse
from PIL import Image,ImageDraw,ImageFont,ImageOps,PngImagePlugin
from .media_settings import MediaSettings
from .provider import NoRedirect

ROOT=Path(__file__).resolve().parents[1]
FIXTURES=Path(__file__).resolve().parent/'fixtures/media'

def sha256(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
    return h.hexdigest()

def file_url(relative):return '/api/workbench/media/files/'+urllib.parse.quote(str(relative).replace('\\','/'),safe='/')

def tools(ffmpeg_path=None):
    executable = Path(ffmpeg_path) if ffmpeg_path else Path(os.getenv("R52_FFMPEG_BIN") or ROOT/'bin')/'ffmpeg.exe'
    probe=executable.with_name('ffprobe.exe' if executable.suffix=='.exe' else 'ffprobe')
    if not executable.is_file() or not probe.is_file():raise ValueError('未配置本版本独立FFmpeg/ffprobe，未调用外部生成服务。')
    return executable,probe

def probe_video(path,ffmpeg_path=None):
    _,probe=tools(ffmpeg_path)
    result=subprocess.run([str(probe),'-v','error','-show_streams','-show_format','-show_data_hash','sha256','-of','json',str(path)],
                          capture_output=True,text=True,check=False,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:raise ValueError('视频文件无法由ffprobe读取。')
    data=json.loads(result.stdout);video=next((s for s in data.get('streams',[]) if s.get('codec_type')=='video'),None)
    if not video:raise ValueError('文件没有可播放的视频轨。')
    return {'width':int(video['width']),'height':int(video['height']),'duration':float(data['format']['duration']),
            'streams':data['streams'],'tags':data['format'].get('tags',{})}

_TRACK_KEYS=('codec_type','codec_name','profile','level','pix_fmt','width','height',
             'r_frame_rate','time_base','sample_rate','channels','extradata_hash')

def _concat_inband(facts):
    """Allow changing AVC parameter sets only for otherwise compatible tracks."""
    tracks=[f['streams'] for f in facts]
    def signature(stream):
        return tuple(stream.get(k) for k in _TRACK_KEYS)
    reference=list(map(signature,tracks[0]))
    if all(list(map(signature,streams))==reference for streams in tracks[1:]):
        return False
    videos=[]
    for number,streams in enumerate(tracks,1):
        def incompatible():
            raise ValueError(f'第{number}段与其他片段的视频或音轨规格不兼容，无法无损合并。请核对画面尺寸、帧率和音轨。')
        if len(streams)!=len(reference):incompatible()
        video=[s for s in streams if s.get('codec_type')=='video']
        if len(video)!=1 or video[0].get('codec_name')!='h264' or video[0].get('is_avc')!='true':
            incompatible()
        for stream,expected in zip(streams,reference):
            actual=signature(stream)
            if stream is video[0]:
                if not actual[-1] or actual[:-1]!=expected[:-1]:incompatible()
            elif stream.get('codec_type')!='audio' or actual!=expected:
                incompatible()
        videos.append(video[0])
    for key in ('color_range','color_space','color_transfer','color_primaries','sample_aspect_ratio','field_order'):
        known={v.get(key) for v in videos} - {None,'unknown','unspecified','N/A'}
        if len(known)>1:raise ValueError('片段色彩、像素比例或扫描方式冲突，不能无损合并。')
    return True

def _verify_inband_copy(executable,paths,target):
    # Compare decoded video frames and compressed audio packets, ignoring mux timestamps
    # and per-file AAC skip-sample side data. No encoded frames are written here.
    def content(files):
        by_stream={}
        for path in files:
            command=[str(executable),'-nostdin','-v','error','-xerror','-threads','4','-i',str(path),
                     '-map','0:v:0','-map','0:a?','-fps_mode:v','passthrough','-c:v','rawvideo',
                     '-threads:v','2','-c:a','copy','-f','framehash','-hash','md5','-']
            result=subprocess.run(command,capture_output=True,timeout=600,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if result.returncode:raise ValueError('片段或合并结果解码校验失败，未发布成片。')
            for line in result.stdout.splitlines():
                if not line or line.startswith(b'#'):continue
                fields=line.split(b',',6)
                if len(fields)<6:raise ValueError('无法核对合并后的音视频。')
                by_stream.setdefault(int(fields[0]),[]).append((int(fields[4]),fields[5].strip()))
        if not by_stream.get(0):raise ValueError('未读取到可验证的视频帧。')
        return by_stream
    expected=content(paths)
    if expected!=content([target]):
        raise ValueError('合并后的画面帧或音频包与原分段不一致，未发布成片。')

def endpoint(base,suffix,version='v1'):
    base=base.strip().rstrip('/')
    from .domains import _valid_base_url
    if not _valid_base_url(base) or not base:raise ValueError('媒体服务地址无效。')
    if base.endswith('/'+suffix):return base
    base=re.sub(r'/v[12]$','',base)
    return base+'/'+version+'/'+suffix

def multipart(fields,files):
    boundary='R52Media'+uuid.uuid4().hex;parts=[]
    for key,value in fields.items():
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n').encode())
    for key,name,mime,raw in files:
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"; filename="{name}"\r\nContent-Type: {mime}\r\n\r\n').encode()+raw+b'\r\n')
    parts.append(f'--{boundary}--\r\n'.encode())
    return b''.join(parts),'multipart/form-data; boundary='+boundary

class MediaProvider:
    def __init__(self,settings=None,data_root=None,ffmpeg_path=None,opener=None,download_opener=None):
        self.settings=settings;self.root=Path(data_root if data_root is not None else settings.store.root).resolve()
        self.ffmpeg_path=ffmpeg_path;self.opener=opener or urllib.request.build_opener(NoRedirect())
        self.download_opener=download_opener or opener or urllib.request.build_opener()
    def _path(self,relative):
        path=(self.root/str(relative)).resolve()
        if not path.is_relative_to(self.root) or not path.is_file():raise ValueError('媒体输入文件不存在或超出本版本数据目录。')
        return path
    def _out(self,folder):
        path=Path(folder).resolve()
        if not path.is_relative_to(self.root/'media'):raise ValueError('媒体输出必须位于本版本media目录。')
        path.mkdir(parents=True,exist_ok=True);return path
    def _record(self,path,mime,**fields):
        relative=path.relative_to(self.root).as_posix()
        return {'relative_path':relative,'url':file_url(relative),'mime_type':mime,'sha256':sha256(path),'bytes':path.stat().st_size,**fields}
    def _refs(self,request):
        result=[]
        for ref in request.get('references',[]):
            path=self._path(ref['relative_path']);raw=path.read_bytes();checksum=hashlib.sha256(raw).hexdigest()
            if checksum!=ref.get('sha256'):raise ValueError('参考图片文件与已冻结SHA256不符。')
            with Image.open(io.BytesIO(raw)) as image:image.verify()
            result.append({**ref,'raw':raw,'mime':mimetypes.guess_type(path.name)[0] or 'image/png','name':path.name})
        return result
    def _http(self,url,config,method='GET',payload=None,raw=None,content_type=None,timeout=120):
        headers={'Accept':'application/json','User-Agent':'Nailong-R52-Media/1'}
        if config.get('api_key'):headers['Authorization']='Bearer '+config['api_key']
        if payload is not None:raw=json.dumps(payload,ensure_ascii=False).encode();content_type='application/json'
        if content_type:headers['Content-Type']=content_type
        req=urllib.request.Request(url,data=raw,headers=headers,method=method)
        with self.opener.open(req,timeout=timeout) as response:return response.read()
    def _json(self,*a,**kw):return json.loads(self._http(*a,**kw))
    def _image(self,raw,folder):
        with Image.open(io.BytesIO(raw)) as source:
            source.load();im=ImageOps.exif_transpose(source).convert('RGBA');w,h=im.size
        original=folder/('original-'+uuid.uuid4().hex[:12]+'.'+({'JPEG':'jpg','WEBP':'webp'}.get(source.format,'png')))
        with original.open('xb') as stream:stream.write(raw)
        fitted=ImageOps.contain(im,(2048,1152),Image.Resampling.LANCZOS)
        canvas=Image.new('RGB',(2048,1152),'white')
        canvas.paste(fitted,((canvas.width-fitted.width)//2,(canvas.height-fitted.height)//2),fitted.getchannel('A'))
        target=folder/('image-'+uuid.uuid4().hex[:12]+'.png');canvas.save(target)
        return self._record(target,'image/png',width=canvas.width,height=canvas.height,original_relative_path=original.relative_to(self.root).as_posix(),original_width=w,original_height=h,
                            padding_only=fitted.size==im.size,processing={'mode':'contain_white_no_crop','scale':fitted.width/w,
                            'upscaled':fitted.width>w or fitted.height>h,'cropped':False,
                            'original_size':{'width':w,'height':h},'delivery_size':{'width':2048,'height':1152}})
    def _outfit_image(self,raw,folder,request):
        """Composite generated clothes over the approved full-resolution image."""
        refs=self._refs(request)
        if len(refs)!=1:raise ValueError('换装底图不存在或已变化。')
        mask_path=folder/'outfit-mask.png'
        if not mask_path.is_file():raise ValueError('换装蒙版不存在，未应用结果。')
        with Image.open(io.BytesIO(refs[0]['raw'])) as original:
            base=ImageOps.exif_transpose(original).convert('RGB')
        if base.size!=(2048,1152):
            fitted=ImageOps.contain(base,(2048,1152),Image.Resampling.LANCZOS)
            base=Image.new('RGB',(2048,1152),'white');base.paste(fitted,((2048-fitted.width)//2,(1152-fitted.height)//2))
        with Image.open(mask_path) as image:
            mask=ImageOps.invert(image.convert('RGBA').getchannel('A')).resize(base.size,Image.Resampling.LANCZOS)
        result=self._image(raw,folder);target=self.root/result['relative_path']
        with Image.open(target) as image:generated=image.convert('RGB')
        Image.composite(generated,base,mask).save(target)
        result.update(sha256=sha256(target),bytes=target.stat().st_size)
        result['processing'].update(mode='outfit_full_resolution_composite',base_outside_mask_preserved=True,
                                    base_reference_sha256=refs[0]['sha256'],mask_size={'width':mask.width,'height':mask.height})
        return result
    def _video(self,raw,folder,aspect=None):
        from .video_format import checked,SIZES
        source=folder/('source-video-'+uuid.uuid4().hex[:12]+'.mp4')
        with source.open('xb') as stream:stream.write(raw)
        facts=probe_video(source,self.ffmpeg_path)
        if abs(facts['duration']-10)>.15:raise ValueError('返回视频实际时长不是10秒，未裁剪或自动重发。')
        if aspect is None:
            if abs(facts['width']/facts['height']-16/9)>.02:raise ValueError('历史任务返回视频比例不符，原片已保留。')
        else:
            width,height=SIZES[checked(aspect)]
            if (facts['width'],facts['height'])!=(width,height):
                raise ValueError(f'服务返回 {facts["width"]}×{facts["height"]}，与项目的 {width}×{height} 不一致；原片已保留，未裁剪或转码。')
        target=folder/('video-'+uuid.uuid4().hex[:12]+'.mp4')
        os.replace(source,target)
        return self._record(target,'video/mp4',**{k:facts[k] for k in ('width','height','duration')})
    def _fixture(self,request,folder,refs,emit):
        emit('dispatch_started',{'physical':False,'provider':'r52-media-fixture'})
        if request['kind']=='video':
            source=FIXTURES/'offline-10s-1280x720.mp4';manifest=json.loads((FIXTURES/'fixture.json').read_text('utf-8'))
            expected=next(f['sha256'] for f in manifest['files'] if f['file']==source.name)
            if sha256(source)!=expected:raise ValueError('离线视频资源校验失败。')
            target=folder/'offline-fixture.mp4'
            if request.get('aspect') in ('9:16','16:9'):
                executable,_=tools(self.ffmpeg_path)
                vertical=request['aspect']=='9:16'
                vf='transpose=1,pad=736:1280:8:0' if vertical else 'pad=1280:736:0:8'
                result=subprocess.run([str(executable),'-hide_banner','-loglevel','error','-nostdin','-i',str(source),'-vf',vf,'-c:v','libx264','-preset','veryfast','-c:a','copy',str(target)],capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                if result.returncode:raise ValueError('离线测试资源转换失败。')
                outputs=[self._record(target,'video/mp4',width=736 if vertical else 1280,height=1280 if vertical else 736,duration=10.,offline_fixture=True)]
            else:
                with target.open('xb') as stream:stream.write(source.read_bytes())
                outputs=[self._record(target,'video/mp4',width=1280,height=720,duration=10.,offline_fixture=True)]
        else:
            outputs=[]
            for index in range(int(request.get('candidate_count',1))):
                color='#'+hashlib.sha256((str(request.get('request_id'))+str(index)).encode()).hexdigest()[:6]
                im=Image.new('RGB',(2048,1152),'#f5f0e7');draw=ImageDraw.Draw(im)
                draw.rectangle((40,40,2008,1112),outline=color,width=20);draw.rectangle((0,420,2048,640),fill='#ffb347')
                try:font=ImageFont.truetype('C:/Windows/Fonts/arialbd.ttf',120)
                except OSError:font=ImageFont.load_default()
                draw.text((100,450),'OFFLINE FIXTURE',font=font,fill='#172635')
                draw.text((100,760),'R52 ISOLATED TEST - NOT A PRODUCTION ASSET',fill='#172635',font=font.font_variant(size=44) if hasattr(font,'font_variant') else font)
                if refs:
                    with Image.open(io.BytesIO(refs[0]['raw'])) as ref:
                        thumbnail=ImageOps.contain(ref.convert('RGB'),(360,202));im.paste(thumbnail,(1600,840))
                target=folder/('fixture-'+str(index+1)+'.png');metadata=PngImagePlugin.PngInfo();metadata.add_text('Comment','OFFLINE FIXTURE - NOT FOR PRODUCTION');im.save(target,pnginfo=metadata)
                outputs.append(self._record(target,'image/png',width=2048,height=1152,offline_fixture=True))
        return {'status':'SUCCEEDED','outputs':outputs,'offline_fixture':True,'reference_sha256':[r['sha256'] for r in refs]}
    def generate_image(self,request,event_sink=None):return self.dispatch({**request,'kind':'image'},self.root/'media'/request['request_id'],event_sink)
    def generate_video(self,request,event_sink=None):return self.dispatch({**request,'kind':'video'},self.root/'media'/request['request_id'],event_sink)
    def dispatch(self,request,output_dir,event_sink=None):
        emit=event_sink or (lambda *a:None);submitted=False;task_id=None;config={}
        try:
            folder=self._out(output_dir)
            if request.get('kind') not in ('image','video') or not str(request.get('prompt','')).strip():raise ValueError('需要媒体类型与非空提示词。')
            if request['kind'] == 'video':
                from .video_prompt_language import verify_request
                verify_request(request)
            count=request.get('candidate_count',1)
            if type(count) is not int or not 1<=count<=8:raise ValueError('候选图数量需为1到8。')
            identity=request.get('provider_identity') or request.get('_provider_identity') or {}
            refs=self._refs(request)
            from .shot_audio_binding import verify as verify_shot_audio
            verify_shot_audio(request)
            audio_refs=[]
            for ref in request.get('audio_references',[]):
                path=self._path(ref['relative_path']);raw=path.read_bytes()
                if hashlib.sha256(raw).hexdigest()!=ref.get('sha256'):raise ValueError('角色音频文件已变化，未忽略绑定或发送生成。')
                if path.suffix.lower() not in ('.wav','.mp3') or not 0<len(raw)<=15*1024*1024:raise ValueError('角色参考音频格式或大小无效。')
                audio_refs.append({**ref,'raw':raw})
            if len(audio_refs)>3 or any(not 2<=r.get('duration',0)<=15 for r in audio_refs) or sum(r['duration'] for r in audio_refs)>15:
                raise ValueError('已绑定的角色音频超过接口数量或时长限制，未丢弃音频。')
            if identity.get('mode',request.get('provider_mode'))=='fixture':
                if self.settings is not None:
                    from .production_policy import require_real
                    require_real(self.settings.engine,'fixture')
                return self._fixture(request,folder,refs,emit)
            if not self.settings:raise ValueError('未配置R52媒体接口。')
            config=self.settings.load_configuration(identity)
            if not config.get('configured') or config.get('configuration_mismatch'):raise ValueError('媒体接口尚未配置或与任务冻结身份不一致；未发送。')
            protocol=config['protocol']
            from .comfy_legacy import is_h3_reference
            local_h3=protocol=='comfyui' and config.get('bindings',{}).get('strategy')=='legacy_h3' and is_h3_reference(config.get('workflow',{}))
            if audio_refs and (request['kind']!='video' or (protocol!='minimax-h3' and not local_h3)):
                raise ValueError('当前协议未接入角色音频引用，未忽略已上传音频。')
            if protocol=='comfyui' and request['kind']=='video':
                if not local_h3:raise ValueError('本地视频仅支持已接入的 H3 分阶段工作流，未提交生成。')
                return self._staged_h3(request,folder,config,emit)
            if protocol=='openai-images' and request['kind']=='image':
                payload={'model':config['model'],'prompt':request['prompt'],'n':count}
                if config.get('image_size'):payload['size']=config['image_size']
                if config.get('quality'):payload['quality']=config['quality']
                suffix='images/generations';raw=None;ctype=None
                if refs:
                    suffix='images/edits';raw,ctype=multipart(payload,[('image[]','reference-'+str(i)+'.png',r['mime'],r['raw']) for i,r in enumerate(refs)]);payload=None
                emit('dispatch_started',{'physical':True,'provider':protocol});submitted=True
                answer=self._json(endpoint(config['base_url'],suffix),config,method='POST',payload=payload,raw=raw,content_type=ctype,timeout=300)
                outputs=[]
                for item in answer.get('data',[]):
                    if item.get('b64_json'):raw=base64.b64decode(item['b64_json'],validate=True)
                    elif item.get('url'):raw=self._download(item['url'])
                    else:raise ValueError('接口未返回图片bytes/base64或可下载URL。')
                    outputs.append(self._image(raw,folder))
                if not outputs:return {'status':'UNKNOWN','outputs':[],'error':'接口成功响应但没有可用图片，未自动补发。'}
                return {'status':'SUCCEEDED','outputs':outputs,'usage':answer.get('usage',{})}
            if protocol=='minimax-h3' and request['kind']=='video':
                if len(refs)>9:raise ValueError('H3单次最多9张参考图片；未提交或自动拆分。')
                content=[{'type':'text','text':request['prompt']}]
                for ref in refs:content.append({'type':'image_url','image_url':{'url':'data:'+ref['mime']+';base64,'+base64.b64encode(ref['raw']).decode()},'role':'reference_image'})
                for ref in audio_refs:content.append({'type':'audio_url','audio_url':{'url':'data:'+ref['mime_type']+';base64,'+base64.b64encode(ref['raw']).decode()},'role':'reference_audio'})
                from .video_format import checked
                payload={'model':config['model'],'content':content,'resolution':config.get('resolution') or '768P','duration':10,'ratio':checked(request.get('aspect','16:9'))}
                if len(json.dumps(payload,ensure_ascii=False).encode('utf-8'))>64*1024*1024:raise ValueError('图片与音频合计超过接口请求大小限制；未提交。')
                emit('dispatch_started',{'physical':True,'provider':protocol});submitted=True
                answer=self._json(endpoint(config['base_url'],'video_generation','v2'),config,method='POST',payload=payload)
                task_id=str(answer.get('task_id') or '')
            elif protocol=='comfyui':
                graph=copy.deepcopy(config.get('workflow',{}));bindings=config.get('bindings',{})
                strategy=bindings.get('strategy')
                if strategy=='qwen_image_21':
                    if request['kind']!='image' or len(refs)>1:
                        raise ValueError('Qwen 生图仅使用一张参考图，人物图和工装母图不能同时发送。')
                    uploaded_images=[]
                    for ref in refs:
                        suffix=Path(ref['name']).suffix.lower() or '.png'
                        raw,ctype=multipart({'type':'input','overwrite':'false'},[('image','r52-'+uuid.uuid4().hex+suffix,ref['mime'],ref['raw'])])
                        uploaded=self._json(config['base_url'].rstrip('/')+'/upload/image',config,method='POST',raw=raw,content_type=ctype)
                        uploaded_images.append((str(uploaded.get('subfolder','')).rstrip('/')+'/' if uploaded.get('subfolder') else '')+uploaded['name'])
                    from .qwen_graph import build
                    graph=build(request['prompt'],request['request_id'],uploaded_images,width=request.get('width',2048),height=request.get('height',1152),count=count)
                    emit('dispatch_started',{'physical':True,'provider':protocol});submitted=True
                    answer=self._json(config['base_url'].rstrip('/')+'/prompt',config,method='POST',payload={'prompt':graph,'client_id':request['request_id']})
                    task_id=str(answer.get('prompt_id') or '')
                elif strategy=='legacy_flux':
                    if strategy=='legacy_flux' and request['kind']!='image':raise ValueError('本地图片工作流不能用于视频。')
                    if strategy=='legacy_flux' and len(refs)>2:raise ValueError('本地图片工作流最多支持两张参考图。')
                    uploaded_images=[]
                    outfit=request.get('reference_mode')=='outfit_base'
                    if outfit:
                        if strategy!='legacy_flux' or len(refs)!=1:raise ValueError('换装需要唯一一张已批准的全身造型底图。')
                        py=Path(config.get('mask_python') or '');model=Path(config.get('mask_model_dir') or '')
                        if not py.is_file() or not all((model/name).is_file() for name in ('config.json','preprocessor_config.json','model.safetensors','face_detector.onnx')):raise ValueError('本地服装分割或面部定位模型未配置，未发送生成。')
                        base=folder/'outfit-base.png';mask=folder/'outfit-mask.png'
                        from .outfit_geometry import wide_silhouette
                        mode='wide' if wide_silhouette(request['prompt']) else 'regular'
                        proc=subprocess.run([str(py),str(Path(__file__).with_name('local_clothing_mask.py')),str(self._path(refs[0]['relative_path'])),str(model),str(base),str(mask),mode],capture_output=True,timeout=180,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                        if proc.returncode or not base.is_file() or not mask.is_file():raise ValueError('本地衣服区域识别失败，未发送生成。')
                        refs=[{'raw':base.read_bytes(),'name':base.name,'mime':'image/png'},{'raw':mask.read_bytes(),'name':mask.name,'mime':'image/png'}]
                    for ref in refs:
                        suffix=Path(ref['name']).suffix.lower() or '.png'
                        raw,ctype=multipart({'type':'input','overwrite':'false'},[('image','r52-'+uuid.uuid4().hex+suffix,ref['mime'],ref['raw'])])
                        uploaded=self._json(config['base_url'].rstrip('/')+'/upload/image',config,method='POST',raw=raw,content_type=ctype)
                        uploaded_images.append((str(uploaded.get('subfolder','')).rstrip('/')+'/' if uploaded.get('subfolder') else '')+uploaded['name'])
                    from .comfy_legacy import prepare_flux,prepare_flux_inpaint
                    if outfit:graph=prepare_flux_inpaint(graph,request['prompt'],uploaded_images[0],uploaded_images[1],request['request_id'],count)
                    else:
                        person=request.get('asset_type') in ('CHARACTER','LOOK')
                        graph=prepare_flux(graph,request['prompt'],uploaded_images,request['request_id'],width=1536 if person else 1024,height=864 if person else 576,count=count)
                    emit('dispatch_started',{'physical':True,'provider':protocol});submitted=True
                    answer=self._json(config['base_url'].rstrip('/')+'/prompt',config,method='POST',payload={'prompt':graph,'client_id':request['request_id']})
                    task_id=str(answer.get('prompt_id') or '')
                else:
                    def bind(name,value):
                        rows=bindings.get(name,[]);rows=rows if isinstance(rows,list) else [rows]
                        if name=='prompt' and not rows:raise ValueError('ComfyUI缺少明确的prompt节点绑定。')
                        for row in rows:
                            node=str(row['node_id']);field=row['input']
                            if node not in graph:raise ValueError('ComfyUI绑定节点不存在。')
                            graph[node].setdefault('inputs',{})[field]=value
                    values=[('prompt',request['prompt']),('duration',request.get('duration',10))]
                    if request['kind']=='image':values += [('width',request.get('width',2048)),('height',request.get('height',1152)),('candidate_count',count)]
                    elif config.get('resolution'):values.append(('resolution',config['resolution']))
                    for name,value in values:bind(name,value)
                    reference_bindings=bindings.get('references',[])
                    if len(reference_bindings)<len(refs):raise ValueError('ComfyUI工作流缺少所选参考图的节点绑定；未提交生成。')
                    for index,ref in enumerate(refs):
                        raw,ctype=multipart({'type':'input','overwrite':'false'},[('image','r52-'+uuid.uuid4().hex+'.png',ref['mime'],ref['raw'])])
                        uploaded=self._json(config['base_url'].rstrip('/')+'/upload/image',config,method='POST',raw=raw,content_type=ctype)
                        name=(str(uploaded.get('subfolder','')).rstrip('/')+'/' if uploaded.get('subfolder') else '')+uploaded['name']
                        row=reference_bindings[index];graph[str(row['node_id'])].setdefault('inputs',{})[row['input']]=name
                    emit('dispatch_started',{'physical':True,'provider':protocol});submitted=True
                    answer=self._json(config['base_url'].rstrip('/')+'/prompt',config,method='POST',payload={'prompt':graph,'client_id':request['request_id']})
                    task_id=str(answer.get('prompt_id') or '')
            else:raise ValueError('此媒体类型未接入所选协议；未发送。')
            if not task_id:raise ValueError('服务未返回可追踪任务编号，结果未决，不自动重发。')
            emit('provider_submitted',{'provider_request_id':task_id,'protocol':protocol})
            return self.wait_for_result({**request, 'provider_request_id': task_id}, folder, event_sink, config=config)
        except urllib.error.HTTPError as exc:
            return {'status':'UNKNOWN' if submitted and (exc.code>=500 or exc.code<400) else 'FAILED','outputs':[],
                    'provider_request_id':task_id,'error':'媒体服务HTTP '+str(exc.code)+'，未自动重发。'}
        except (urllib.error.URLError,TimeoutError,ConnectionError,OSError) as exc:
            return {'status':'UNKNOWN' if submitted else 'FAILED','outputs':[],'provider_request_id':task_id,'error':'媒体连接/文件操作未完成；未自动重发。'}
        except Exception as exc:
            message=str(exc)
            if config.get('api_key'):message=message.replace(config['api_key'],'[REDACTED]')
            return {'status':'UNKNOWN' if submitted else 'FAILED','outputs':[],'provider_request_id':task_id,'error':message}
    def _download(self,url):
        parsed=urllib.parse.urlsplit(url)
        if parsed.scheme not in ('https','http') or parsed.username or parsed.password:raise ValueError('媒体下载地址无效。')
        # Never forward an API credential to a CDN.
        # A credential-free GET can follow ordinary CDN redirects. Generation
        # POSTs use the separate no-redirect/no-retry transport above.
        request=urllib.request.Request(url,method='GET',headers={'User-Agent':'Nailong-R52-Media/1'})
        with self.download_opener.open(request,timeout=300) as response:return response.read()
    def _staged_h3(self,request,folder,config,emit):
        from .h3_staged.runner import run_staged_h3
        return run_staged_h3(self,request,folder,config,emit)

    def wait_for_result(self, request, folder, event_sink=None, *, config=None):
        identity = request.get('provider_identity') or request.get('_provider_identity') or {}
        config = config or self.settings.load_configuration(identity)
        deadline = time.monotonic() + float(config.get('poll_timeout', 300))
        while True:
            result = self.poll(request, folder, event_sink, config=config)
            if result['status'] != 'UNKNOWN' or result.get('provider_state') not in ('queued', 'running'):
                return result
            if time.monotonic() >= deadline:
                return {**result, 'error': '等待同一任务超时，已保留任务编号，不会自动POST重发。'}
            time.sleep(float(config.get('poll_interval', 1)))

    def poll(self,request,output_dir=None,event_sink=None,config=None):
        emit=event_sink or (lambda *a:None);identity=request.get('provider_identity') or request.get('_provider_identity') or {}
        config=config or self.settings.load_configuration(identity);task_id=str(request['provider_request_id']);folder=self._out(output_dir or request.get('output_dir') or self.root/'media'/request['request_id'])
        if not config.get('configured') or config.get('configuration_mismatch'):
            return {'status':'FAILED','outputs':[],'provider_request_id':task_id,'error':'原任务媒体接口配置身份已改变，未发送查询。'}
        protocol=config['protocol']
        try:
            if protocol=='minimax-h3':
                answer=self._json(endpoint(config['base_url'],'query/video_generation/'+urllib.parse.quote(task_id,safe=''),'v2'),config)
                task=answer.get('task',{});state=task.get('status');emit('provider_state',{'provider_request_id':task_id,'state':state})
                if state in ('failed','cancelled'):return {'status':'FAILED','outputs':[],'provider_request_id':task_id,'upstream_terminal':True,'error':'服务端视频任务'+state}
                if state=='succeeded':return {'status':'SUCCEEDED','outputs':[self._video(self._download(task['content']['url']),folder,request.get('aspect'))],'provider_request_id':task_id,'usage':task.get('usage',{})}
            elif protocol=='comfyui':
                from .h3_staged.comfy_reads import retry_read
                history_url=config['base_url'].rstrip('/')+'/history/'+urllib.parse.quote(task_id,safe='')
                answer=retry_read(lambda timeout: self._json(history_url,config,timeout=timeout))
                item=answer.get(task_id,{})
                state=item.get('status',{});emit('provider_state',{'provider_request_id':task_id,'state':state})
                if state.get('status_str')=='error':return {'status':'FAILED','outputs':[],'provider_request_id':task_id,'upstream_terminal':True,'error':'ComfyUI执行失败，保留原任务编号。'}
                if state.get('completed') or state.get('status_str')=='success':
                    outputs=[]
                    nodes=item.get('outputs',{})
                    if request['kind']=='video':
                        prompt=item.get('prompt')
                        graph=prompt[2] if isinstance(prompt,list) and len(prompt)>2 and isinstance(prompt[2],dict) else {}
                        if any(n.get('class_type')=='ManjuV2SaveH3PreparedBundle' for n in graph.values() if isinstance(n,dict)):
                            return {'status':'UNKNOWN','outputs':[],'provider_request_id':task_id,'error':'原编号只有准备阶段记录，未查询到已提交的采样任务；查询不会继续提交。'}
                        final_ids={key for key,n in graph.items() if isinstance(n,dict) and n.get('class_type') in ('VHS_VideoCombine','SaveVideo')}
                        if final_ids:
                            nodes={key:node for key,node in nodes.items() if key in final_ids}
                    for node in nodes.values():
                        for values in node.values():
                            if not isinstance(values,list):continue
                            for entry in values:
                                if not isinstance(entry,dict) or not entry.get('filename'):continue
                                suffix=Path(entry['filename']).suffix.lower()
                                if suffix not in (('.png','.jpg','.jpeg','.webp') if request['kind']=='image' else ('.mp4',)):continue
                                query=urllib.parse.urlencode({k:entry.get(k,'output' if k=='type' else '') for k in ('filename','subfolder','type')})
                                raw=retry_read(lambda timeout: self._http(config['base_url'].rstrip('/')+'/view?'+query,config,timeout=timeout),timeout=120)
                                outputs.append((self._outfit_image(raw,folder,request) if request.get('reference_mode')=='outfit_base' else self._image(raw,folder)) if request['kind']=='image' else self._video(raw,folder,request.get('aspect')))
                    if not outputs:raise ValueError('服务完成但无可读取媒体文件。')
                    return {'status':'SUCCEEDED','outputs':outputs,'provider_request_id':task_id}
                state='running'
            else:raise ValueError('所选协议不支持异步查询。')
            return {'status':'UNKNOWN','outputs':[],'provider_request_id':task_id,'provider_state':state}
        except ValueError as exc:
            message=str(exc)
            if config.get('api_key'):message=message.replace(config['api_key'],'[REDACTED]')
            return {'status':'UNKNOWN','outputs':[],'provider_request_id':task_id,'error':message}
        except Exception:
            return {'status':'UNKNOWN','outputs':[],'provider_request_id':task_id,'error':'原任务状态/文件读取未完成，保留编号供手动查询；未重发。'}
    def concatenate(self,ordered_files,output_dir,event_sink=None):
        emit=event_sink or (lambda *a:None)
        manifest=target=None
        try:
            folder=self._out(output_dir);paths=[];facts=[]
            if not ordered_files:raise ValueError('没有可导出的分镜视频。')
            for item in ordered_files:
                item={'relative_path':str(item)} if isinstance(item,(str,Path)) else item
                path=self._path(item['relative_path'])
                if item.get('sha256') and sha256(path)!=item['sha256']:raise ValueError('导出输入视频SHA256与已批准记录不符。')
                paths.append(path);facts.append(probe_video(path,self.ffmpeg_path))
            inband=_concat_inband(facts)
            manifest=folder/('concat-'+uuid.uuid4().hex[:10]+'.txt');target=folder/('episode-'+uuid.uuid4().hex[:12]+'.mp4')
            manifest.write_text('ffconcat version 1.0\n'+''.join("file '"+str(path).replace('\\','/').replace("'","'\\''")+"'\n" for path in paths),'utf-8')
            executable,_=tools(self.ffmpeg_path);emit('dispatch_started',{'physical':False,'provider':'ffmpeg-concat-copy'})
            command=[str(executable),'-hide_banner','-loglevel','error','-nostdin','-f','concat','-safe','0','-auto_convert','1','-i',str(manifest),'-map','0','-c','copy','-movflags','+faststart']
            # avc3 keeps each segment's own SPS/PPS at its random access points.
            if inband:command+=['-tag:v','avc3']
            if any('OFFLINE FIXTURE' in str(fact['tags']) for fact in facts):command+=['-metadata','comment=Contains OFFLINE FIXTURE - NOT FOR PRODUCTION']
            result=subprocess.run(command+[str(target)],capture_output=True,check=False,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if result.returncode:raise ValueError('FFmpeg无损合并失败，原分镜文件已保留。')
            actual=probe_video(target,self.ffmpeg_path);expected=sum(fact['duration'] for fact in facts)
            if abs(actual['duration']-expected)>.1:raise ValueError('整集实际时长与分镜时长总和不符，未标记成功。')
            if inband:_verify_inband_copy(executable,paths,target)
            output=self._record(target,'video/mp4',**{k:actual[k] for k in ('width','height','duration')})
            return {'status':'SUCCEEDED','outputs':[output],'files':[output],'duration':actual['duration'],'expected_duration':expected,'stream_copy':True,'verified_inband':inband}
        except Exception as exc:
            if target is not None:target.unlink(missing_ok=True)
            return {'status':'FAILED','outputs':[],'files':[],'error':str(exc)}
        finally:
            if manifest is not None:manifest.unlink(missing_ok=True)

def concatenate(ordered_files,output_dir,*,data_root,ffmpeg_path=None,event_sink=None):
    return MediaProvider(data_root=data_root,ffmpeg_path=ffmpeg_path).concatenate(ordered_files,output_dir,event_sink)
