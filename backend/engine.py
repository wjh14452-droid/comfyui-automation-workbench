"""Versioned workflow orchestration. Model review is separate; no local semantic audit."""
import base64, copy, io, json, re, threading, time, uuid, zipfile
from xml.etree import ElementTree
from .job_capacity import independent_media
from .store import Store, FlowError
from .snapshot_copy import copy_data
from .input_budget import active_capacity, input_budget, request_cost, known_input
from .provider import FixtureProvider, RealProvider, ProviderFailure, redact
from . import native
from . import assets as asset_library
from . import visual_style
from . import text_tasks

def now(): return time.time()
def fresh_id(prefix): return prefix + '_' + uuid.uuid4().hex

def _project_type(p):
    return p.get('project_type')

IMPLEMENTATION = [
    {'id':'isolated','title':'独立项目和版本记录','status':'implemented','detail':'R52独立SQLite事务保存；独立后台与持久回执，旧数据库不连接。'},
    {'id':'text_api','title':'手动真实文本API','status':'implemented','detail':'单语原稿按原文整理；中英混合稿可按已有对应关系选择目标语言版本。'},
    {'id':'relationships','title':'资产目录与场次关系规划','status':'implemented','detail':'建立全剧目录，再完成场次关系；生成前核验编号、归属、版本及引用。'},
    {'id':'asset_prompts','title':'独立资产库图片提示词文本','status':'implemented','detail':'手动批量生成选中资产或编辑保存；输入变化保留旧文本并标记过期，实际结果见任务回执。'},
    {'id':'image_generation','title':'资产图片生成','status':'implemented_unverified_live','detail':'已接入独立媒体流程并通过离线验证，真实创作质量待验收。'},
    {'id':'image_approval','title':'资产图片审批','status':'implemented_unverified_live','detail':'已接入独立媒体流程并通过离线验证，真实创作质量待验收。'},
    {'id':'library_publish','title':'资产图片入库','status':'implemented_unverified_live','detail':'已接入独立媒体流程并通过离线验证，真实创作质量待验收。'},
    {'id':'media','title':'图片与视频','status':'implemented_unverified_live','detail':'候选图人工审核、实际参考图视频生成与整集导出已接入；仅完成离线验收。'}]
INTEGRATION = [
    {'id':'arrange_live','title':'整理阶段真实API验收','status':'pending','detail':'需用户手动触发并检查新回执。'},
    {'id':'plan_live','title':'资产及关系联合规划验收','status':'pending','detail':'需用户手动触发并检查新回执。'},
    {'id':'storyboard_live','title':'整集分镜真实API验收','status':'pending','detail':'需用户手动触发并检查新回执。'},
    {'id':'asset_prompts_live','title':'资产图片提示词真实API验收','status':'pending','detail':'需用户手动选择资产并触发，文本回执不代表图片完成。'},
    {'id':'image_generation','title':'接入资产图片生成','status':'implemented_unverified_live','detail':'已接入独立媒体流程并通过离线验证，真实创作质量待验收。'},
    {'id':'image_approval','title':'接入资产图片审批','status':'implemented_unverified_live','detail':'已接入独立媒体流程并通过离线验证，真实创作质量待验收。'},
    {'id':'library_publish','title':'接入资产图片入库','status':'implemented_unverified_live','detail':'已接入独立媒体流程并通过离线验证，真实创作质量待验收。'},
    {'id':'image_integration','title':'图片候选与人工审核','status':'implemented_unverified_live','detail':'已接入独立媒体流程并通过离线验证，真实创作质量待验收。'},
    {'id':'video_integration','title':'接入视频生成','status':'implemented_unverified_live','detail':'已接入独立媒体流程并通过离线验证，真实创作质量待验收。'},
    {'id':'asset_image_upload','title':'导入外部图片文件','status':'not_integrated','detail':'待接入；当前可在已生成候选中替换选定图。'}]

class Engine:
    def __init__(self, data_dir, provider=None, seed=False):
        self.store = Store(data_dir)
        self.provider = provider if provider is not None else FixtureProvider()
        self.threads = []
        self._skill_loader=None;self._public_loader=None;self._private_loader=None
        self._detail_cache={};self._detail_cache_lock=threading.RLock();self._detail_key_locks={};self._detail_payloads={}
        if seed:
            raise ValueError("请用自己的制作稿创建项目。公开版未附带预置项目。")

    def bind_profile_loaders(self,public_loader,private_loader):
        self._public_loader=public_loader;self._private_loader=private_loader
        if isinstance(self.provider,RealProvider):
            self.provider.public_profile_loader=public_loader;self.provider.profile_loader=private_loader

    def bind_provider_identity_matcher(self,matcher):
        if isinstance(self.provider,RealProvider):self.provider.identity_matcher=matcher

    def bind_skill_loader(self,loader):self._skill_loader=loader

    def worker_status(self):
        from .queue_controls import live_owner
        owner=self.store.owner();return {'available':live_owner(owner,now()),'owner':owner,'role':'R52-worker'}

    def queue_state(self,project_id=None):
        if hasattr(self.store,'read_context') and not getattr(self.store.lock.local,'depth',0):
            with self.store.read_context():
                db=self.store.connection; row=db.execute("SELECT value FROM meta WHERE key='controls'").fetchone()
                from .queue_controls import view
                return view(db, json.loads(row['value']) if row else {}, project_id)
        with self.store.lock:
            controls=self.store.state['controls'];key=project_id or '_global'
            jobs=[j for j in self.store.state['jobs'].values() if project_id is None or j['project_id']==project_id]
            global_paused=bool(controls.get('_global',{}).get('paused'));scope_paused=bool(controls.get(key,{}).get('paused'))
            effective_paused=global_paused or scope_paused
            from .queue_controls import owns_job,live_owner
            clock=now();owner=self.store.owner() if hasattr(self.store,'owner') else None
            busy=[j for j in jobs if j['status']=='RUNNING']
            count=sum(owns_job(j,owner,clock) for j in busy)
            return {'paused':effective_paused,'scope_paused':scope_paused,'global_paused':global_paused,'effective_paused':effective_paused,'queued':sum(j['status']=='QUEUED' for j in jobs),'running':count,'disconnected':len(busy)-count,'worker_available':live_owner(owner,clock),'scope':project_id or 'global','revision':controls.get(key,{}).get('revision',0)}

    def _pause(self,project_id,paused,expected_revision=None):
        from .queue_controls import set_paused
        return set_paused(self.store,project_id,paused,expected_revision)
    def pause_queue(self,project_id=None,expected_revision=None):return self._pause(project_id,True,expected_revision)
    def resume_queue(self,project_id=None,expected_revision=None):return self._pause(project_id,False,expected_revision)
    def queue_control(self,project_id=None):return self.queue_state(project_id)
    def set_project_paused(self,project_id,paused,expected_revision=None):return self._pause(project_id,paused,expected_revision)
    def cancel_job(self,job_id):
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        if scoped:
            with self.store.read_context():
                row=self.store.connection.execute('SELECT project_id FROM jobs WHERE id=?',(job_id,)).fetchone()
                if not row:raise FlowError('NOT_FOUND','任务不存在。',404)
                pid=row['project_id']
        with (self.store.project_write(pid) if scoped else self.store.lock):
            if scoped:self.store.load_scoped_jobs(ids=[job_id])
            j=self.store.state['jobs'].get(job_id)
            if not j:raise FlowError('NOT_FOUND','任务不存在。',404)
            dispatch=self.store.connection.execute('SELECT started_at FROM dispatches WHERE job_id=?',(job_id,)).fetchone()
            if j['status']!='QUEUED' or (dispatch and dispatch['started_at'] is not None):raise FlowError('JOB_ALREADY_DISPATCHED','任务已发送或已结束，不能取消或撤销计费。',409)
            j.update(status='CANCELLED',stage='cancelled_before_dispatch',finished_at=now());self.store.save();return self._public_job(j)

    def _base(self, name, text, filename, video_aspect='16:9'):
        from .cinematic_direction import KEY, VERSION
        return {KEY:VERSION,'id':fresh_id('PRJ'),'name':name,'version':1,'created_at':now(),
            'source':{'text':text,'filename':filename,'original_text':text,'original_filename':filename,
                      'original_sha256':native.digest(text),'revision':1},
            'draft':{'text':'','analysis_materials':'','non_story_only':False,'confirmed':False,'confirmed_version':None},
            'episodes':[],'assets':[],'asset_prompts':{},'visual_style':asset_library.DEFAULT_STYLE,'video_aspect':video_aspect,
            'scene_header_policy':native.SCENE_HEADER_POLICY,
            'relationships':{'episodes':{}},'storyboards':{},
            'relationship_binding':None,'seed_notes':[],'integration_steps':copy.deepcopy(INTEGRATION)}

    def _binding(self, p):
        return {'draft':p['draft']['confirmed_version'],'assets':native.digest(p['assets'])}

    def create(self, body):
        for key in ('name','filename','source_text','file_base64'):
            if key in body and not isinstance(body[key],str): raise FlowError('INVALID_FIELD',key+'必须是文本。')
        text = body.get('source_text',''); filename = body.get('filename') or '粘贴剧本.txt'
        dialogue_language=body.get('dialogue_language')
        project_type=body.get('project_type')
        if project_type is not None:
            if project_type not in ('domestic','overseas'):raise FlowError('INVALID_PROJECT_TYPE','剧本类型只能选择国内或海外。',422)
            required_language={'domestic':'zh','overseas':'en'}[project_type]
            if dialogue_language not in (None,required_language):raise FlowError('PROJECT_LANGUAGE_CONFLICT','剧本类型与对白语言不一致。',422)
            dialogue_language=required_language
        independent_review=body.get('independent_dialogue_review',True)
        if type(independent_review) is not bool:raise FlowError('INVALID_FIELD','独立对白复核设置无效。')
        source_kind=body.get('source_kind','raw')
        analyze=body.get('start_text_analysis',False)
        strict_batches=body.get('complete_text_batches',False)
        if type(strict_batches) is not bool or (strict_batches and not analyze):
            raise FlowError('INVALID_BATCH_POLICY','整批验收只可随确认稿新建自动文本流程。',422)
        if type(analyze) is not bool or (analyze and source_kind!='production_draft'):
            raise FlowError('INVALID_TEXT_START','直接分析仅适用于已完成的制作稿。',422)
        if source_kind not in ('raw','production_draft'):
            raise FlowError('INVALID_FIELD','请选择原始剧本或已完成的制作稿。',422)
        if dialogue_language is not None and dialogue_language not in ('zh','en'):
            raise FlowError('INVALID_DIALOGUE_LANGUAGE','剧本类型只能选择国内或海外。')
        from .local_exports import checked_directory
        export_directory=checked_directory(body['export_directory']) if body.get('export_directory') else None
        revision_count=0
        if body.get('file_base64'):
            try: data = base64.b64decode(body['file_base64'], validate=True)
            except Exception: raise FlowError('INVALID_FILE','文件编码无效。')
            if len(data) > 16*1024*1024: raise FlowError('FILE_TOO_LARGE','文件超过16MB。',413)
            suffix = filename.rsplit('.',1)[-1].lower()
            if suffix == 'docx':
                try:
                    with zipfile.ZipFile(io.BytesIO(data)) as z:
                        info=z.getinfo('word/document.xml')
                        if info.file_size>32*1024*1024: raise ValueError()
                        root=ElementTree.fromstring(z.read(info))
                    ns={'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
                    def word_text(node):
                        # itertext alone drops Word's in-paragraph line breaks
                        # and tabs, potentially merging adjacent speakers.
                        # Import the final Word view: inserted text stays, while
                        # deleted/moved-away text remains only in the source file.
                        if node.tag in (f"{{{ns['w']}}}del",f"{{{ns['w']}}}moveFrom",f"{{{ns['w']}}}delText"):
                            return ''
                        parts=[node.text or '']
                        for child in node:
                            if child.tag in (f"{{{ns['w']}}}br",f"{{{ns['w']}}}cr"):parts.append('\n')
                            elif child.tag==f"{{{ns['w']}}}tab":parts.append('\t')
                            parts.append(word_text(child));parts.append(child.tail or '')
                        return ''.join(parts)
                    def paragraphs(node):
                        if node.tag in (f"{{{ns['w']}}}del",f"{{{ns['w']}}}moveFrom"):
                            return
                        if node.tag==f"{{{ns['w']}}}p":
                            yield node
                        else:
                            for child in node:yield from paragraphs(child)
                    text='\n'.join(word_text(n) for n in paragraphs(root))
                    revision_count=sum(1 for n in root.iter() if n.tag in (f"{{{ns['w']}}}del",f"{{{ns['w']}}}ins",f"{{{ns['w']}}}moveFrom",f"{{{ns['w']}}}moveTo"))
                except Exception: raise FlowError('INVALID_DOCX','DOCX正文无法读取。')
            elif suffix in ('txt','md'):
                if data.startswith((b'\xff\xfe', b'\xfe\xff')):
                    encodings = ('utf-16',)
                elif data.startswith(b'\xef\xbb\xbf'):
                    encodings = ('utf-8-sig',)
                elif b'\x00' in data and len(data) % 2 == 0:
                    # ASCII punctuation and line breaks reveal the byte order in BOM-less UTF-16.
                    encodings = ('utf-16-le' if data[1::2].count(0) > data[::2].count(0) else 'utf-16-be',)
                else:
                    encodings = ('utf-8','gb18030')
                for encoding in encodings:
                    try: text=data.decode(encoding);break
                    except UnicodeError: pass
                else: raise FlowError('INVALID_ENCODING','无法识别文本文件编码。')
            else: raise FlowError('INVALID_FILE_TYPE','只支持TXT、MD、DOCX。')
        if not isinstance(text,str) or not text.strip(): raise FlowError('SOURCE_REQUIRED','请导入或粘贴原始剧本。')
        # Match browser textarea, DOCX and UTF-8 file input before indexing
        # paragraphs. Never change the source file or reindex an existing draft.
        if source_kind=='production_draft':
            text=text.replace('\r\n','\n').replace('\r','\n')
        name = body.get('name') or filename.rsplit('.',1)[0] or '新项目'
        if not isinstance(name,str): raise FlowError('INVALID_NAME','项目名必须是文本。')
        from .video_format import NEW_PROJECT_ASPECT
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.project_write(None) if scoped else self.store.lock):
            p=self._base(name,text,filename,NEW_PROJECT_ASPECT)
            if export_directory:p['export_directory']=export_directory
            # New projects opt in; old saved turn/speaker identities stay frozen.
            p['speaker_resolution_policy']='scene_scoped_v1'
            from .scene_timeline import POLICY as TIMELINE
            p['scene_timeline_policy']=TIMELINE
            from .native import SOURCE_VISUAL_LABEL_POLICY
            p['source_visual_label_policy']=SOURCE_VISUAL_LABEL_POLICY
            from production_source_projection import VISUAL_ROLES_POLICY
            p['source_projection_policy']=VISUAL_ROLES_POLICY
            p['source']['source_kind']=source_kind
            # Both import buttons can lead to the same production run. Persist
            # its acceptance policy without changing the source or old projects.
            if source_kind=='production_draft' and body.get('complete_text_batches',True):
                from .text_atomic import POLICY
                p['text_batch_policy']=POLICY
                # Explicit complete_text_batches keeps its legacy one-retry contract.
                if 'complete_text_batches' not in body:
                    from .continuous_text import POLICY as RUN_POLICY
                    p['text_run_policy']=RUN_POLICY
                    if dialogue_language is not None:
                        from .production_localization import MARKER, POLICY as LANGUAGE_POLICY
                        p[MARKER]=LANGUAGE_POLICY
            p['source']['independent_dialogue_review']=False
            if dialogue_language is not None:
                p['source']['dialogue_language']=dialogue_language
            if project_type is not None:
                p['project_type']=project_type
            if revision_count:p['source']['docx_revision_view']='final'
            if source_kind=='production_draft':self._use_source_as_draft(p)
            self.store.state['projects'][p['id']]=p
            self.store.state['active_project_id']=p['id']
            if analyze:
                # Register the text run in this same SQLite transaction. The
                # worker starts after commit, even if the browser disconnects.
                from .auto_workflow import AutoWorkflow
                if not p.get('episodes') or not p.get('draft',{}).get('confirmed'):
                    raise FlowError('DRAFT_REQUIRED','制作稿未能识别有效集数，未启动分析。',422)
                workflow=AutoWorkflow(self)
                started=workflow.start(p['id'],p['version'],production_entry=True)
                if strict_batches:
                    from .text_atomic import POLICY
                    flow=workflow._flows()[started['id']]
                    flow['batch_policy']=POLICY
                    # Preserve the explicitly requested bounded transport retry.
                    flow.pop('confirm_unknown_retries',None)
                    self.store.save()
            else:
                self.store.save()
            return self._detail(p)

    def patch(self, project_id, body):
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        if scoped:
            with self.store.project_write(project_id):
                self._patch_project(project_id,body)
            return self.detail(project_id)
        with self.store.lock:
            return self._detail(self._patch_project(project_id,body))

    def _patch_project(self,project_id,body):
        p=self.store.project(project_id);self.store.expected(p,body)
        if ('project_type' in body and body['project_type']!=_project_type(p)) or ('dialogue_language' in body and body['dialogue_language']!=p.get('source',{}).get('dialogue_language')):
            raise FlowError('PROJECT_LANGUAGE_LOCKED','项目对白语言已锁定，请按目标类型新建项目，避免混用已有结果。',422)
        allowed = {'source_text':str,'draft_text':str,'assets':list,'relationships':dict,'asset_prompts':dict,'visual_style':str}
        changes = {k:v for k,v in body.items() if k in allowed}
        for k,v in changes.items():
            if not isinstance(v,allowed[k]): raise FlowError('INVALID_FIELD',k+'类型不正确。')
        current={'source_text':p['source']['text'],'draft_text':p['draft']['text'],'assets':p['assets'],'relationships':p['relationships'],'visual_style':visual_style.snapshot(p)['text']}
        changes={k:v for k,v in changes.items() if k=='asset_prompts' or v!=current.get(k)}
        if not changes: return p
        q=copy_data(p)
        if 'visual_style' in changes:
            style=changes['visual_style'].strip()
            if not style or len(style)>500:raise FlowError('INVALID_STYLE','画风需要1至500字。',422)
            changes['visual_style']=style
            if style != visual_style.snapshot(p)['text']:
                q['visual_style']=style;q['visual_style_revision']=p.get('visual_style_revision',1)+1
        self._apply_fields(q,changes)
        prompt_edits=changes.get('asset_prompts',{})
        fingerprints = asset_library.FingerprintContext(q) if prompt_edits else None
        by_id = fingerprints.by_id if fingerprints else {}
        for aid,edit in prompt_edits.items():
            if not isinstance(aid,str) or aid not in by_id:raise FlowError('ASSET_NOT_FOUND','提示词对应资产不存在：'+str(aid),422)
            if not isinstance(edit,dict) or not isinstance(edit.get('text'),str) or not edit['text'].strip():
                raise FlowError('INVALID_ASSET_PROMPT','手工提示词需要非空text。')
            available,reason=asset_library.availability(by_id[aid],by_id)
            if not available:raise FlowError('ASSET_NOT_DRAWABLE',reason,422,{'asset_id':aid})
            expected=edit.get('expected_input_sha256');current=fingerprints.fingerprint(aid)
            if not current or expected!=current:
                raise FlowError('INPUT_FINGERPRINT_CONFLICT','资产输入已变更，请刷新并对照当前定义后保存。',409,
                    {'asset_id':aid,'current_input_sha256':current})
        for aid,edit in prompt_edits.items():
            prior=q.setdefault('asset_prompts',{}).get(aid,{})
            asset=by_id[aid];parent=by_id.get(asset.get('parent_asset_id'))
            q['asset_prompts'][aid]={'text':edit['text'],'design_suggestions':copy.deepcopy(prior.get('design_suggestions',[])),
                'origin':'manual','job_id':None,'input_sha256':fingerprints.fingerprint(aid),'updated_at':now(),
                'style_snapshot':visual_style.snapshot(q),
                'assembled_prompt':visual_style.image_prompt(q,edit['text'],asset_library.render_rules(asset,parent,project=q),
                    asset_library.definition(asset).get('setting_context'),asset=asset)}
            if prior.get('api_casting_gender') in ('male','female') and prior.get('input_sha256')==fingerprints.fingerprint(aid):
                q['asset_prompts'][aid]['api_casting_gender']=prior['api_casting_gender']
        self.store.checkpoint(p,'manual_edit:'+','.join(changes));q['version']=p['version']
        p.clear();p.update(q)
        self.store.save();return p

    @staticmethod
    def _mark_storyboard_changes(before, after):
        """Retain outputs and mark only episodes whose source, relation or referenced assets changed."""
        old_assets={a.get('asset_id'):a for a in before.get('assets',[]) if a.get('asset_id')}
        new_assets={a.get('asset_id'):a for a in after.get('assets',[]) if a.get('asset_id')}
        changed={k for k in old_assets.keys() | new_assets.keys() if old_assets.get(k)!=new_assets.get(k)}
        old_eps={e['id']:e.get('text') for e in before.get('episodes',[])}
        new_eps={e['id']:e.get('text') for e in after.get('episodes',[])}
        old_rels=before.get('relationships',{}).get('episodes',{})
        new_rels=after.get('relationships',{}).get('episodes',{})
        def strings(value):
            if isinstance(value,str): return {value}
            if isinstance(value,dict): return set().union(*(strings(x) for x in value.values())) if value else set()
            if isinstance(value,list): return set().union(*(strings(x) for x in value)) if value else set()
            return set()
        for eid, board in after.get('storyboards',{}).items():
            refs=strings(old_rels.get(eid,{})) | strings(new_rels.get(eid,{})) | strings(board.get('technical',{}))
            for aid in list(refs):
                for catalog in (old_assets,new_assets):
                    parent=catalog.get(aid,{}).get('parent_asset_id')
                    if parent:refs.add(parent)
            if old_eps.get(eid)!=new_eps.get(eid) or old_rels.get(eid)!=new_rels.get(eid) or bool(refs & changed):
                board['input_stale']=True

    def _apply_fields(self,p,changes):
            before=copy.deepcopy(p)
            if any(k in changes for k in ('source_text','draft_text','assets')):
                from .prop_ranking_input import retain_legacy_key
                old_catalog=((p.get('planning_staging') or {}).get('frozen') or {}).get('catalog',p.get('assets',[]))
                retain_legacy_key(p,old_catalog)
            if ('source_text' in changes or 'draft_text' in changes) and p.get('draft_staging'):
                p.setdefault('draft_staging_history',[]).append({**p.pop('draft_staging'),'status':'input_changed'})
            if 'source_text' in changes:
                staging=p.get('planning_staging')
                if staging and 'source_basis' not in staging:
                    from .flow_planning import planning_source_basis
                    staging['source_basis']=planning_source_basis(p)
                if p.get('polish_staging'):p.setdefault('polish_staging_history',[]).append({**p.pop('polish_staging'),'status':'input_changed'})
                if p['source'].get('source_polish'):p.setdefault('source_polish_history',[]).append(p['source'].pop('source_polish'))
                p['source'].pop('polish_complete_sha256',None);p.pop('polish_format_retries',None)
                p['source']['text']=changes['source_text'];p['source']['revision']+=1
                p['draft']['confirmed']=False;p['draft']['confirmed_version']=None;p['relationship_binding']=None
                p['draft']['source_stale']=True
            if 'draft_text' in changes:
                p['draft']={**p['draft'],'text':changes['draft_text'],'non_story_only':not bool(changes['draft_text'].strip()),'confirmed':False,'confirmed_version':None,'source_stale':False}
                p['episodes']=native.split_episodes(changes['draft_text']);p['relationship_binding']=None
            if 'assets' in changes:
                p['assets']=copy.deepcopy(changes['assets'])
                p['relationship_binding']=self._binding(p) if p['draft']['confirmed'] and before.get('relationship_binding')==self._binding(before) else None
            if 'relationships' in changes:
                p['relationships']=copy.deepcopy(changes['relationships'])
                p['relationship_binding']=self._binding(p) if p['draft']['confirmed'] else None
            if any(k in changes for k in ('source_text','draft_text','assets','relationships')):
                self._mark_storyboard_changes(before,p)

    def confirm(self, project_id, body):
        with self.store.project_write(project_id):
            p=self.store.project(project_id);self.store.expected(p,body)
            if body.get('from_source') is True:
                if p['draft'].get('confirmed'):
                    raise FlowError('DRAFT_ALREADY_CONFIRMED','已有确认稿，请在制作稿编辑区处理。',409)
                if self.store.connection.execute("SELECT 1 FROM jobs WHERE project_id=? AND status IN ('QUEUED','RUNNING','UNKNOWN') AND kind IN ('source_polish','arrange','dialogue_review','dialogue_repair','dialogue_translate') LIMIT 1",(project_id,)).fetchone():
                    raise FlowError('JOB_IN_PROGRESS','请先处理尚未结束的制作稿任务。',409)
                flows=[flow for flow in self.store.state.get('workbench',{}).get('auto_flows',{}).values()
                       if flow['project_id']==project_id and flow['status'] in ('ACTIVE','PAUSED','REVIEW')]
                if any(flow['status']!='PAUSED' or flow['stage']!='draft' for flow in flows):
                    raise FlowError('JOB_IN_PROGRESS','请先暂停制作稿流程。',409)
                self.store.checkpoint(p,'use_imported_production_draft')
                self._use_source_as_draft(p)
                for flow in flows:
                    flow.update(stage='plan',index=0,batch=0,job_id=None,job_ids=[],
                                accepted_results=0,version=p['version'],error=None)
                self.store.save()
                return self._detail(p)
            if (p.get('draft_staging') or {}).get('translation'):
                raise FlowError('TRANSLATION_PENDING','目标语言对白尚未翻译完成，完成后会自动确认制作稿。',422)
            if p['draft'].get('source_stale'):
                raise FlowError('DRAFT_SOURCE_CHANGED','原始剧本已修改，请重新整理或编辑制作稿后再确认。',409)
            self._confirmable(p['draft']['text'])
            self.store.checkpoint(p,'confirm_draft')
            if p.get('draft_staging'):p.setdefault('draft_staging_history',[]).append({**p.pop('draft_staging'),'status':'manual_confirmation'})
            self._confirm(p);p['relationship_binding']=None
            compatible=p.setdefault('storyboard_compatible_versions',{})
            for eid,board in p.get('storyboards',{}).items():
                if not board.get('input_stale'):compatible[eid]=p['draft']['confirmed_version']
            self.store.save()
        return self.detail(project_id)

    def _use_source_as_draft(self,p):
        self._arrange_original(p,{'kind':'arrange','request':{}})
        p['source']['source_kind']='production_draft'

    def _arrange_original(self,p,job,*,checkpoint=False):
        from .verbatim_draft import prepare
        try:
            original,result=prepare(p['source'])
        except (KeyError,TypeError,ValueError) as exc:
            raise FlowError('DRAFT_TECHNICAL_INPUT','制作稿原文无法确认：'+str(exc),422) from exc
        self._confirmable(result['draft_text'])
        if checkpoint:
            self.store.checkpoint(p,'arrange_original_dialogue')
        draft_staging=p.pop('draft_staging',None)
        if draft_staging:
            p.setdefault('draft_staging_history',[]).append({**draft_staging,'status':'verbatim_source'})
        polish_staging=p.pop('polish_staging',None)
        if polish_staging:
            p.setdefault('polish_staging_history',[]).append({**polish_staging,'status':'verbatim_source'})
        source=p['source']
        polish=source.pop('source_polish',None)
        if polish:
            p.setdefault('source_polish_history',[]).append(polish)
        source.update(text=original,independent_dialogue_review=False)
        for key in ('polish_policy','polish_complete_sha256','translation_policy','bilingual_assembly_policy','span_contract','bilingual_selection_only'):
            source.pop(key,None)
        self._publish(p,{'kind':'arrange','request':{'_translation_finalized':True}},result)
        job.update(status='SUCCEEDED',stage='completed',published=True,finished_at=now(),lease_until=None,
                   draft_coverage={'complete':True},artifacts={'original_dialogue_preserved':True})

    def finish_legacy_draft_locally(self,project_id,job_id,owner_id):
        """A pre-update queued text job uses the original draft instead of sending an API request."""
        with self.store.project_write(project_id):
            self.store.load_scoped_jobs(project_id=project_id,ids=[job_id])
            job=self.store.state['jobs'][job_id];p=self.store.project(project_id)
            if job['status']!='RUNNING' or job.get('owner_id')!=owner_id:
                raise FlowError('WORKER_OWNERSHIP_LOST','后台身份不符。',409)
            if job.get('storyboard_after_translation'):
                job.update(status='FAILED',stage='failed_before_dispatch',finished_at=now(),lease_until=None,
                           error='已取消自动补译。继续生成分镜将按制作稿原对白进行。')
            elif p['version']!=job['base_version']:
                job.update(status='SUCCEEDED',stage='retained_historical',finished_at=now(),lease_until=None,
                           error='项目内容已变化，请从当前原稿重新整理。')
            else:
                try:
                    self._arrange_original(p,job,checkpoint=True)
                except FlowError as exc:
                    job.update(status='FAILED',stage='failed_before_dispatch',finished_at=now(),lease_until=None,error=exc.message)
            self.store.save()

    def _confirmable(self, text):
        if not text.strip(): raise FlowError('DRAFT_REQUIRED','请先整理或编辑制作稿。')
        try:
            episodes=native.split_episodes(text)
            ids=[e['id'] for e in episodes]
            if len(set(ids))!=len(ids):raise ValueError('正式制作稿出现重复集号，请修正标题。')
            for e in episodes:native.structure(e['text'])
        except Exception as e: raise FlowError('DRAFT_TECHNICAL_INPUT','制作稿格式无法建立引用：'+str(e))

    def _confirm(self,p,*,previous=None):
        p['draft'].update(confirmed=True,confirmed_version=native.digest(p['draft']['text']))
        p['episodes']=native.split_episodes(p['draft']['text'])
        for e in p['episodes']: e['status']='confirmed'
        if p.get('planning_staging'):
            from .flow_planning import discard_stale_planning
            discard_stale_planning(p,previous)

    def validation(self,p,episode_id=None):
        try: return self._validation(p,episode_id)
        except (TypeError,KeyError,AttributeError,ValueError):
            return {'ready':False,'issues':[{'code':'MALFORMED_TECHNICAL_FIELD','message':'资产或关系字段类型有误；内容已保存，可继续编辑修正。',
                                           'path':'assets/relationships','severity':'error'}]}

    def _validation(self,p,episode_id=None):
        issues=[]
        def issue(code,msg,path,ep=None,severity='error',**extra):
            row={'code':code,'message':msg,'path':path,'severity':severity}
            if ep: row['episode_id']=ep
            row.update(extra)
            issues.append(row)
        if not p['draft']['confirmed']: issue('DRAFT_UNCONFIRMED','制作稿尚未确认。','draft.confirmed')
        assets=p.get('assets',[]); by_id={}
        for i,a in enumerate(assets):
            path=f'assets[{i}]'
            if not isinstance(a,dict): issue('ASSET_OBJECT','资产必须是对象。',path);continue
            aid=a.get('asset_id')
            if not isinstance(aid,str) or not aid: issue('ASSET_ID','资产缺少asset_id。',path);continue
            if aid in by_id: issue('DUPLICATE_ID','重复资产ID：'+aid,path)
            by_id[aid]=a
            if a.get('asset_type') not in ('CHARACTER','LOOK','LOCATION','PROP','GROUP','VOICE'):
                issue('ASSET_TYPE','资产类型缺失或不支持。',path+'.asset_type')
            if isinstance(a.get('definition'),str):
                try: json.loads(a['definition'])
                except Exception: issue('DEFINITION_JSON','资产definition不是有效JSON。',path+'.definition')
        if not assets: issue('ASSETS_REQUIRED','尚未规划资产。','assets')
        for aid,a in by_id.items():
            if a.get('asset_type')=='LOOK' and by_id.get(a.get('parent_asset_id'),{}).get('asset_type')!='CHARACTER':
                issue('LOOK_OWNER','LOOK必须归属现有CHARACTER：'+aid,'assets.'+aid)
        rel=p.get('relationships',{}).get('episodes',{})
        if not isinstance(rel,dict): rel={};issue('RELATIONSHIPS_FORMAT','episodes必须是对象。','relationships.episodes')
        if p.get('relationship_binding')!=self._binding(p): issue('RELATIONSHIP_VERSION','资产/关系与当前确认稿版本尚未绑定，请重新规划或保存关系表。','relationships')
        selected=[e for e in p['episodes'] if not episode_id or e['id']==episode_id]
        if episode_id and not selected: issue('EPISODE_NOT_FOUND','集数不存在。','episodes',episode_id)
        for e in selected:
            eid=e['id'];entry=rel.get(eid)
            if not isinstance(entry,dict): issue('RELATIONSHIP_REQUIRED','本集缺少场次关系。','relationships.episodes',eid);continue
            scenes=entry.get('scenes')
            if not isinstance(scenes,list) or not scenes: issue('SCENES_REQUIRED','本集场次不能为空。','relationships.episodes.'+eid,eid);continue
            try: ids=[b['id'] for b in native.structure(e['text'])['blocks']]
            except Exception as err: issue('SOURCE_STRUCTURE','制作稿引用格式不可用：'+str(err),'draft',eid);continue
            covered=[];seen=set()
            for i,s in enumerate(scenes):
                path=f'relationships.episodes.{eid}.scenes[{i}]'
                if not isinstance(s,dict): issue('SCENE_OBJECT','场次必须是对象。',path,eid);continue
                sid=s.get('scene_id')
                if not isinstance(sid,str) or not sid or sid in seen: issue('SCENE_ID','场次ID为空或重复。',path,eid)
                seen.add(str(sid))
                paras=s.get('source_paragraph_ids',[])
                if not isinstance(paras,list): paras=[];issue('SOURCE_IDS','段落ID必须是数组。',path,eid)
                covered+=paras
                evidence=s.get('source_evidence_ids',[])
                if not isinstance(evidence,list) or any(x not in ids for x in evidence): issue('SOURCE_REFERENCE','来源证据ID不存在。',path,eid)
                loc=s.get('location_refs',[])
                if not isinstance(loc,list) or not loc or any(by_id.get(x,{}).get('asset_type')!='LOCATION' for x in loc): issue('LOCATION_REFERENCE','场景LOCATION引用缺失或无效。',path,eid,scene_id=sid);loc=[]
                people=s.get('people',[])
                if not isinstance(people,list): issue('PEOPLE_FORMAT','people必须是数组。',path,eid);people=[]
                for person_index,person in enumerate(people):
                    if not isinstance(person,dict): issue('PERSON_OBJECT','人物引用必须是对象。',path,eid);continue
                    owner=person.get('person_ref')
                    if by_id.get(owner,{}).get('asset_type')!='CHARACTER': issue('PERSON_REFERENCE','人物CHARACTER引用无效。',path,eid)
                    looks=person.get('look_refs',[])
                    from .presence import presence_type, VALID
                    presence=presence_type(person); supplied=person.get('presence_type')
                    ppath=f'{path}.people[{person_index}]'; metadata={'scene_id':sid,'person_ref':owner,'person_index':person_index}
                    if supplied is not None and (not isinstance(supplied,str) or supplied not in VALID):
                        issue('PRESENCE_TYPE_INVALID','出场类型必须是 visible、offscreen 或 mentioned。',ppath+'.presence_type',eid,**metadata)
                    elif presence is None and not looks:
                        issue('PRESENCE_TYPE_REQUIRED','无法无歧义确定本场出场类型，请选择出镜、画外音或仅提及。',ppath+'.presence_type',eid,**metadata)
                    if not isinstance(looks,list) or (not looks and presence=='visible'):
                        issue('LOOK_REQUIRED','本场出镜人物必须具有LOOK引用。',ppath+'.look_refs',eid,**metadata);looks=[]
                    for look in looks:
                        a=by_id.get(look,{})
                        from group_vehicle_asset_policy import look_allows_person
                        if not look_allows_person(a,owner): issue('LOOK_OWNERSHIP','人物LOOK归属不匹配。',path,eid)
                    pl=person.get('location_refs',[])
                    if not isinstance(pl,list) or any(x not in loc for x in pl): issue('PERSON_LOCATION','人物位置引用不在该场次内。',path,eid)
            if covered!=ids: issue('SOURCE_COVERAGE','关系表段落ID顺序或覆盖与当前制作稿不同。','relationships.episodes.'+eid,eid)
            for s in scenes:
                if isinstance(s,dict) and s.get('return_to') and s['return_to'] not in seen: issue('RETURN_REFERENCE','返回场次引用不存在。','relationships.episodes.'+eid,eid)
            for hint in entry.get('unresolved',[]) if isinstance(entry.get('unresolved',[]),list) else []:
                issue('UNRESOLVED_HINT',str(hint),'relationships.episodes.'+eid+'.unresolved',eid,'warning')
        return {'ready':not any(i['severity']=='error' for i in issues),'issues':issues}

    def check(self,project_id,body):
        with self.store.read_context():
            p=self._read_project(project_id);self.store.expected(p,body)
            v=self.validation(p,body.get('episode_id'))
            if body.get('validation_only') is True:return {'version':p['version'],'validation':v}
            return {'project':self._detail_cached(p),'validation':v}

    def integration(self,project_id,body):
        with self.store.project_write(project_id):
            p=self.store.project(project_id);self.store.expected(p,body)
            steps=self._integration_rows(p)
            step=next((s for s in steps if s['id']==body.get('step_id')),None)
            if not step: raise FlowError('INVALID_STEP','不存在该接入跟踪项。')
            status=body.get('status','pending')
            if step['id'] in ('image_generation','image_approval','library_publish','image_integration','video_integration') and status!='not_integrated':
                raise FlowError('FEATURE_NOT_INTEGRATED','该功能尚未接入，不能通过勾选进度启用或标为完成。',422)
            if status not in ('pending','in_progress','done','not_integrated'): raise FlowError('INVALID_STATUS','跟踪状态不支持。')
            self.store.checkpoint(p,'user_integration_tracking');p['integration_steps']=steps;step['status']=status
            step['user_tracked']=True;self.store.save()
        return self.detail(project_id)

    def delete_project(self,project_id,body):
        from .project_delete import delete_project
        return delete_project(self,project_id,body)

    def restore_project(self,project_id,body):
        with self.store.project_write(project_id):
            p=self.store.state['projects'].get(project_id)
            if not p or not p.get('deleted_at') or p.get('permanent_delete_requested'):
                raise FlowError('NOT_FOUND','可恢复的项目不存在。',404)
            self.store.expected(p,body);self.store.checkpoint(p,'project_restore');p.pop('deleted_at',None)
            if not self.store.state.get('active_project_id'):self.store.state['active_project_id']=project_id
            self.store.save()
        return self.detail(project_id)

    def bootstrap(self):
        if not getattr(self.store.lock.local,'depth',0):
            with self.store.read_context():
                db=self.store.connection
                rows=db.execute("""SELECT p.id,p.version,c.name,c.episode_count,c.deleted_at,c.project_type,c.dialogue_language
                  FROM projects p JOIN project_cards c ON c.project_id=p.id
                  LEFT JOIN project_deletions removal ON removal.project_id=p.id
                  WHERE removal.project_id IS NULL ORDER BY p.rowid""").fetchall()
                active=db.execute("SELECT value FROM meta WHERE key='active_project_id'").fetchone()
                projects=[{'id':r['id'],'name':r['name'],'version':r['version'],'episode_count':r['episode_count'] or 0,'project_type':r['project_type'],'dialogue_language':r['dialogue_language']} for r in rows if not r['deleted_at']]
                deleted=[{'id':r['id'],'name':r['name'],'version':r['version'],'episode_count':r['episode_count'] or 0,'project_type':r['project_type'],'dialogue_language':r['dialogue_language']} for r in rows if r['deleted_at']]
                active_id=json.loads(active['value']) if active else None
            return {'projects':projects,'deleted_projects':deleted,'active_project_id':active_id,'capabilities':{'real_text_api':True,'media_generation':False},'profile':self.provider.profile(),'implementation':copy.deepcopy(IMPLEMENTATION),'integration_steps':copy.deepcopy(INTEGRATION)}
        with self.store.lock:
            return {'projects':[{'id':p['id'],'name':p['name'],'version':p['version'],'episode_count':len(p['episodes']),'project_type':_project_type(p),'dialogue_language':p.get('source',{}).get('dialogue_language')} for p in self.store.state['projects'].values() if not p.get('deleted_at')],
                'deleted_projects':[{'id':p['id'],'name':p['name'],'version':p['version'],'episode_count':len(p['episodes']),'project_type':_project_type(p),'dialogue_language':p.get('source',{}).get('dialogue_language')} for p in self.store.state['projects'].values() if p.get('deleted_at') and not p.get('permanent_delete_requested')],
                'active_project_id':self.store.state['active_project_id'],'capabilities':{'real_text_api':True,'media_generation':False},
                'profile':self.provider.profile(),'implementation':copy.deepcopy(IMPLEMENTATION),'integration_steps':copy.deepcopy(INTEGRATION)}

    def detail(self,project_id):
        if getattr(self.store.lock.local,'depth',0):
            with self.store.lock:return self._detail(self.store.project(project_id))
        with self.store.read_context():
            return self._detail_cached(self._read_project(project_id))

    def _read_project(self,project_id):
        state=self.store.state['projects']
        if project_id not in state:
            row=self.store.connection.execute('SELECT document FROM projects WHERE id=?',(project_id,)).fetchone()
            if row:state[project_id]=json.loads(row['document'])
        return self.store.project(project_id)

    def workspace(self,project_id,episode_id=None,*,compact_history=False):
        """Small project view for navigation, with one full board for the editor."""
        with self.store.read_context():
            p=self._read_project(project_id)
            ids=[e['id'] for e in p['episodes']]
            selected=(episode_id if episode_id in ids else ids[0] if ids else None) if episode_id is not None else None
            db=self.store.connection
            text_only=" AND j.kind NOT GLOB 'media_*'"
            scope=" WHERE j.project_id=?"+text_only
            query = self.store.JOB_WORKSPACE_SUMMARY_SELECT if compact_history or episode_id is None else self.store.JOB_DETAIL_SUMMARY_SELECT
            query = query.replace('FROM jobs j', 'FROM jobs j INDEXED BY jobs_status_kind_project')
            if episode_id is None:
                job_rows=db.execute(query+scope+" AND j.status IN ('QUEUED','RUNNING') ORDER BY j.rowid",(project_id,))
            else:
                job_rows=db.execute(query+scope+""" AND (
                    j.status IN ('QUEUED','RUNNING') OR j.kind IN ('plan','plan_catalog','plan_rel_batch','plan_props','plan_prop_evidence','plan_assembly')
                    OR json_extract(s0.public_document,'$.episode_id')=?
                ) ORDER BY j.rowid""",(project_id,selected))
            jobs=[self._public_job(self.store.decode_job(row), inspect_recovery=not compact_history) for row in job_rows]
            count=db.execute('SELECT count(*) FROM jobs WHERE project_id=?',(project_id,)).fetchone()[0]
            return self._detail(p,public_jobs=jobs,workspace=True,workspace_editor=episode_id is not None,selected_episode=selected,job_count=count)

    def _detail_cached(self,p,document=None):
            db=self.store.connection;project_id=p['id']
            marks=db.execute('''SELECT j.id,j.status,j.owner_id,j.lease_until,j.raw_available,s.revision,d.state,
              l.provider_dispatch_count,l.physical_dispatch_count,l.fixture_dispatch_count,l.usage,l.usage_known,l.cost,l.cost_known,l.outcome,
              sp.chars,sp.last_content_at,sp.started_at FROM jobs j JOIN job_search_projection s ON s.job_id=j.id
              LEFT JOIN dispatches d ON d.job_id=j.id LEFT JOIN usage_ledger l ON l.job_id=j.id
              LEFT JOIN job_stream_progress sp ON sp.job_id=j.id WHERE j.project_id=? ORDER BY j.rowid''',(project_id,)).fetchall()
            can_cache=not any(r['status'] in ('QUEUED','RUNNING') for r in marks)
            revisions=db.execute('SELECT count(*),max(version) FROM revisions WHERE project_id=?',(project_id,)).fetchone()
            signature=native.digest({'document':document if document is not None else p,'jobs':[tuple(r) for r in marks],'revisions':tuple(revisions)}) if can_cache else None
            if can_cache:
                with self._detail_cache_lock:
                    key_lock=self._detail_key_locks.setdefault(project_id,threading.RLock())
                with key_lock:
                    with self._detail_cache_lock:cached=self._detail_cache.get(project_id)
                    if cached and cached[0]==signature:return copy.deepcopy(cached[1])
                    result=self._detail_from_db(p)
                    with self._detail_cache_lock:
                        if len(self._detail_cache)>=2 and project_id not in self._detail_cache:self._detail_cache.pop(next(iter(self._detail_cache)))
                        self._detail_cache[project_id]=(signature,copy.deepcopy(result))
                    return result
            return self._detail_from_db(p)

    def _detail_from_db(self,p):
        db=self.store.connection;pid=p['id'];public_jobs=[]
        for row in db.execute(self.store.JOB_DETAIL_SUMMARY_SELECT+' WHERE j.project_id=? ORDER BY j.rowid',(pid,)):
            job=self.store.decode_job(row);public_jobs.append(self._public_job(job))
        self.store.state['revisions']={pid:[{'version':r['version'],'reason':r['reason']} for r in db.execute('SELECT version,reason FROM revisions WHERE project_id=? ORDER BY version',(pid,))]}
        return self._detail(p,public_jobs=public_jobs)

    def _detail(self,p,public_jobs=None,*,workspace=False,workspace_editor=False,selected_episode=None,job_count=None):
        if workspace:
            keys=('id','name','version','project_type','source','draft','episodes','assets','visual_style','relationship_binding','relationships')
            d={key:p[key] for key in keys if key in p}
            d['storyboards']={
                eid:copy.deepcopy(board) if eid==selected_episode else {
                    key:board[key] for key in ('contract','input_stale','confirmed_version','style_snapshot') if key in board
                }
                for eid,board in p.get('storyboards',{}).items()
            }
            d['workspace_episode']=selected_episode
            d['workspace_detail']=workspace_editor
            d['job_count']=job_count
            d['episodes']=[{key:e[key] for key in ('id','title') if key in e} for e in p['episodes']]
            if not workspace_editor:
                d['source']={key:p['source'][key] for key in ('filename','dialogue_language') if key in p['source']}
                d['draft']={key:p['draft'][key] for key in ('confirmed','source_stale','confirmed_version') if key in p['draft']}
                d.pop('relationships',None)
        else:
            d=copy.deepcopy(p)
        v=self.validation(p);d['validation']=v
        d['project_type']=_project_type(p);d['dialogue_language']=p.get('source',{}).get('dialogue_language')
        d['style_snapshot']=visual_style.snapshot(p)
        from .text_results import TextResults
        d['empty_storyboard_sha256']=TextResults.fingerprint(None)
        shared=None
        projection=None
        if (selected_episode in p.get('storyboards',{}) if workspace else p.get('storyboards')):
            try:
                projection=(native.storyboard_projection_key(p),id(native.storyboard_request))
            except (ValueError,KeyError,TypeError): pass
        for eid,board in d.get('storyboards',{}).items():
            if workspace and eid!=selected_episode:continue
            board['result_sha256']=TextResults.fingerprint(p['storyboards'][eid])
            board['style_stale']=visual_style.legacy_storyboard_style_stale(p,board)
            from . import storyboard_expansion as expansion
            if board.get('contract')==expansion.PLAN_CONTRACT:
                valid_plan=expansion.plan_current(p,eid)
                try:
                    key = native.storyboard_episode_key(p,eid) if projection else None
                    with self._detail_cache_lock:
                        cached = self._detail_payloads.get(projection,{}).get(eid) if projection else None
                    payload = copy.deepcopy(cached[1]) if cached and cached[0] == key else None
                    if payload is None:
                        if shared is None:
                            shared=native.storyboard_batch(p)
                        payload=expansion.validation_payload(p,eid,shared)
                        if projection:
                            with self._detail_cache_lock:
                                if len(self._detail_payloads)>=2 and projection not in self._detail_payloads:
                                    self._detail_payloads.pop(next(iter(self._detail_payloads)))
                                self._detail_payloads.setdefault(projection,{})[eid]=key,copy.deepcopy(payload)
                except (ValueError,KeyError,TypeError):
                    if valid_plan:raise
                    payload={}
                missing=set(expansion.missing_segments(p,eid,payload)) if valid_plan else set()
                board['prompt_expansion_status']={sid:('stale' if not valid_plan else 'missing' if sid in missing else 'ready') for sid,_ in expansion.segment_rows(board)}
                turns={t['turn_ref']:t for t in payload.get('required_dialogue',[])}; person_names={a['asset_id']:a.get('name',a['asset_id']) for a in p.get('assets',[]) if a.get('asset_id')}
                def effective_voice(line):
                    turn=turns.get(line.get('turn_ref'),{})
                    if line.get('delivery') in ('off_screen','offscreen') and (turn.get('voice_mode')=='spoken' or turn.get('ambiguous_os') is True):return 'off_screen'
                    return turn.get('voice_mode')
                board['director_dialogue']={sid:[[dict(line, text=(turns.get(line.get('turn_ref'),{}).get('text','')[line.get('part_start',0):line.get('part_end',0)]), speaker_ref=(line.get('speaker_choice') or line.get('speaker_ref') or turns.get(line.get('turn_ref'),{}).get('speaker_ref')), speaker=(person_names.get(line.get('speaker_choice')) if line.get('speaker_choice') is not None else turns.get(line.get('turn_ref'),{}).get('speaker') or person_names.get(turns.get(line.get('turn_ref'),{}).get('speaker_ref'))), voice_mode=effective_voice(line)) for line in shot.get('dialogue',[])] for shot in segment.get('shots',[])] for sid,segment in expansion.segment_rows(board)}
        d['asset_prompts']=asset_library.prompt_rows(p)
        # Keep derived labels outside editable asset rows, including on round trips.
        from .asset_identity import character_labels
        d['character_labels']=character_labels(p,prompt_rows=d['asset_prompts'])
        d['asset_workflow']=asset_library.workflow(p,d['asset_prompts'],v)
        d['integration_steps']=self._integration_rows(p)
        d['jobs']=public_jobs if public_jobs is not None else [self._public_job(j) for j in self.store.state['jobs'].values() if j['project_id']==p['id']]
        if not workspace:d['history']=[{'version':r['version'],'reason':r['reason']} for r in self.store.state['revisions'].get(p['id'],[])]
        episode_ids=[e['id'] for e in d.get('episodes',[]) if e.get('id')]
        current_boards=sum(1 for eid in episode_ids if visual_style.storyboard_current(p,eid,p.get('storyboards',{}).get(eid)))
        d['steps']=[
            {'id':'import','title':'导入原始剧本','status':'done','ready':True,'detail':'原始导入保留不可变快照。'},
            {'id':'arrange','title':'整理制作稿','status':'stale' if p['draft'].get('source_stale') else 'done' if p['draft']['text'] else 'pending','ready':bool(p['source']['text']),'detail':'成功后自动成为确认版本。'},
            {'id':'confirm','title':'当前制作稿确认','status':'done' if p['draft']['confirmed'] else 'pending','ready':bool(p['draft']['text']) and not p['draft'].get('source_stale',False),'detail':'可编辑并重新确认。'},
            {'id':'plan','title':'全剧资产目录规划','status':'done' if p['assets'] else 'pending','ready':p['draft']['confirmed'],'detail':'按全剧剧情建立统一身份、造型、地点和群体目录。'},
            {'id':'relationships','title':'场次人物造型地点关系','status':'done' if p['relationships'].get('episodes') else 'pending','ready':p['draft']['confirmed'],'detail':'绑定各场次资产，缺项完成补齐后继续。'},
            {'id':'check','title':'技术引用检查','status':'done' if v['ready'] else 'pending','ready':p['draft']['confirmed'],'detail':'只查ID、归属、版本及必需引用。'},
            {'id':'storyboard','title':'整集分镜','status':'done' if episode_ids and current_boards==len(episode_ids) else 'in_progress' if current_boards else 'pending','ready':v['ready'],'detail':f'{current_boards} / {len(episode_ids)} 集已有当前分镜'},
            {'id':'asset_images','title':'资产图片与人工审核','status':'available','ready':bool(p['assets']),'detail':'在资产库生成候选图，人工批准并选定后供视频引用。'},
            {'id':'video_production','title':'视频制作与整集导出','status':'available' if p['storyboards'] else 'pending','ready':bool(p['storyboards']),'detail':'按集检查资产参考、手动提交视频段，完成后按分镜顺序合并导出。'}]
        return redact(d)

    def _integration_rows(self,p):
        rows=copy.deepcopy(p.get('integration_steps',[]));present={x['id'] for x in rows}
        rows.extend(copy.deepcopy(x) for x in INTEGRATION if x['id'] not in present)
        for row in rows:
            if row['id'] in ('image_generation','image_approval','library_publish','image_integration','video_integration'):
                row.update(status='implemented_unverified_live',detail='图片生成、人工审核、视频与导出已接入；离线闭环可验证，真实接口与创作质量另行验收。')
                if row['id']=='image_integration': row['title']='图片候选与人工审核'
        return rows

    def _public_job(self,j,*,inspect_recovery=True):
        result=redact({k:copy.deepcopy(v) for k,v in j.items() if k not in ('input_snapshot','request','raw','artifacts','technical','provider_result','repair_candidate_raw','assembled_raw','marker_repaired_wire')})
        if result.get('expansion_coverage'):
            from .storyboard_expansion import public_stage, separate_notes
            separate_notes(result['expansion_coverage'])
            result['stage']=public_stage(result)
        if j.get('status')=='RUNNING':
            owner=self.store.owner()
            from .queue_controls import owns_job
            result['worker_disconnected']=not owns_job(j,owner,now())
            result['upstream_cancel_supported']=False
        if j['kind'].startswith('media_'):result['provider_mode']=j.get('media_mode')
        if j.get('kind') == 'media_video' and j.get('status') == 'RUNNING' and not result.get('worker_disconnected'):
            # A single indexed journal lookup; no polling of the GPU or writes.
            from contextlib import nullcontext
            with (nullcontext() if getattr(self.store.lock.local,'depth',0) else self.store.read_context()):
                event=self.store.connection.execute("SELECT kind,payload,created_at FROM provider_events WHERE job_id=? AND kind IN ('provider_stage','provider_submitted') ORDER BY event_id DESC LIMIT 1",(j['id'],)).fetchone()
                if event:
                    try:
                        data=json.loads(event['payload'])
                        stage=data.get('stage') if isinstance(data,dict) else None
                        if stage in ('preparing_inputs','prepare','switching_service','starting_sample','sample','releasing_models','retrying_decode','decode','saving'):
                            result['media_progress']={'stage':stage,'updated_at':event['created_at']}
                    except (TypeError,ValueError):pass
        from .text_results import TextResults
        result['handling']=TextResults(self).handling(j, inspect_recovery=inspect_recovery)
        if j.get('status')=='FAILED' and not j['kind'].startswith('media_'):
            from .content_review import job_notice
            lookup = (lambda jid: self._read_job(jid,full=True)) if hasattr(self.store,'read_context') else None
            if reviewed:=job_notice(j,lookup):
                result['error']=reviewed
                if not result['handling'].get('automatic_retry'):
                    result['handling']['message']='原回执已保留。'
        if result.get('worker_disconnected'):
            result['handling']['message']='后台已断开，任务结果待确认；请核对原回执，不会自动重发。'
        result['reassemblable']=False
        if not inspect_recovery:
            return result
        project=self.store.state.get('projects',{}).get(j.get('project_id'))
        if text_tasks.recoverable_receipt(j) and project and not project.get('deleted_at') and self._reassembly_matches(j):
            from .catalog_response_candidates import CatalogCandidateReview
            if not result.get('catalog_candidate_review'):
                try:
                    parsed=self._parse_result(j,j.get('raw',''),allow_legacy_catalog=True,allow_partial_prompts=j['status']!='UNKNOWN')
                    if j['kind']=='asset_prompts':
                        from .flow_prompts import keep_unchanged_targets
                        keep_unchanged_targets(parsed,j['asset_ids'],asset_library.unchanged_prompt_targets(project,j))
                    result['reassemblable']=True
                except CatalogCandidateReview as exc:result['catalog_candidate_review']=copy.deepcopy(exc.review)
                except Exception:pass
            if result.get('catalog_candidate_review'):
                result['catalog_candidate_review']['input_current']=True
        return result

    @staticmethod
    def storyboard_input_fingerprint(project):
        # Episode jobs share these frozen facts; sibling outputs and UI version
        # increments do not change the input to an already submitted episode.
        return native.digest({k:project.get(k) for k in ('source','draft','episodes','assets',
            'relationships','relationship_binding','visual_style','visual_style_revision')})

    def storyboard_parallel_limit(self,profile_id=None):
        if profile_id is None:
            identity=self.provider.profile()
            if identity.get('mode')=='fixture':return 2
            profile_id=identity.get('profile_id')
        if profile_id=='fixture':return 2
        if hasattr(self.store,'read_context') and not getattr(self.store.lock.local,'depth',0):
            with self.store.read_context():
                row=self.store.connection.execute(
                    "SELECT json_extract(value,'$.text_interfaces') FROM meta WHERE key='workbench'"
                ).fetchone()
                registry=json.loads(row[0]) if row and row[0] else {}
        else:
            registry=self.store.state.get('workbench',{}).get('text_interfaces',{})
        profile=registry.get('items',{}).get(profile_id or registry.get('active_id'),{})
        value=profile.get('max_concurrency',1)
        from .job_capacity import TEXT_SLOTS
        return max(1,min(TEXT_SLOTS,value)) if type(value) is int else 1

    def _storyboard_publishable(self,project,job,*,expected_board_sha256=None):
        snapshot=job.get('input_snapshot')
        if not isinstance(snapshot,dict):return False
        expected=job.get('storyboard_input_sha256') or self.storyboard_input_fingerprint(snapshot)
        target=expected_board_sha256 or job.get('storyboard_target_sha256') or native.digest(snapshot.get('storyboards',{}).get(job.get('episode_id')))
        effective=(project.get('restricted_effective_episodes') or {}).get(job.get('episode_id'))
        if 'storyboard_effective_sha256' in job and job['storyboard_effective_sha256']!=native.digest(effective):return False
        if 'storyboard_language_sha256' in job:
            from .storyboard_language import effective as effective_dialogue
            translated = effective_dialogue(project, job.get('episode_id')) or {}
            if job['storyboard_language_sha256'] != translated.get('translation_sha256'):return False
        current=self.storyboard_input_fingerprint(project)
        if expected!=current:
            # Evidence-backed cast additions in a sibling episode do not change
            # this job's frozen script, shots, assets or own scene assignments.
            for change in project.get('storyboard_cast_revisions', []):
                if change['before']==expected and change['episode_id']!=job.get('episode_id'):
                    expected=change['after']
        return (expected==current and
                target==native.digest(project.get('storyboards',{}).get(job.get('episode_id'))))

    def _commit_storyboard_cast(self,p,j):
        from .storyboard_cast_repair import apply_to_project
        artifacts=j.get('artifacts',{})
        additions=artifacts.get('scene_cast_additions') or []
        if not additions or not self._storyboard_publishable(p,j):
            return
        eid=j['episode_id']; before=self.storyboard_input_fingerprint(p)
        entry=apply_to_project(p,eid,additions)
        if entry is None:
            raise ValueError('本场已有场次或造型引用变化，不能应用这次自动补充。')
        self.store.checkpoint(p,'storyboard_cast:'+j['id'])
        p['relationships']['episodes'][eid]=entry
        after=self.storyboard_input_fingerprint(p)
        p.setdefault('storyboard_cast_revisions',[]).append({'before':before,'after':after,'episode_id':eid})
        j['storyboard_input_sha256']=after
        artifacts['scene_cast_additions_applied']=True
        for flow in self.store.state.get('workbench',{}).get('auto_flows',{}).values():
            if (flow.get('project_id')==p['id'] and flow.get('stage')=='storyboard'
                    and flow.get('storyboard_input_sha256') in (None,before)):
                flow.update(storyboard_input_sha256=after,version=p['version'])

    def _reassembly_matches(self,j,*,staged_relationship=False,project=None):
        p=self.store.project(j['project_id']) if project is None else project
        snapshot=j.get('input_snapshot',{})
        if j.get('kind')=='asset_prompts':
            return bool(asset_library.unchanged_prompt_targets(p,j))
        fields=('source','draft','assets','relationships','visual_style','visual_style_revision')
        if not staged_relationship and j.get('kind') in ('plan_catalog','plan_rel_batch','plan_props','plan_prop_evidence'):
            fields+=('planning_staging',)
        if j.get('kind')=='arrange':fields+=('draft_staging',)
        if j.get('kind') in ('plan','plan_rel_batch','plan_props'):fields+=('storyboards',)
        if j.get('kind') in ('plan_props','plan_prop_evidence'):fields+=('prop_selection','prop_evidence_staging')
        if not all(p.get(k)==snapshot.get(k) for k in fields):
            return False
        from .catalog_wardrobe_recovery import is_finalization, matches_current
        return not is_finalization(j) or matches_current(p,j)

    @staticmethod
    def _current_staged_relationship_receipt(project,job):
        if (job.get('kind')!='plan_rel_batch' or job.get('status')!='SUCCEEDED'
                or job.get('stage')!='planning_partial' or not job.get('published') or not job.get('raw')):
            return False
        technical=job.get('technical') or {}
        staging=project.get('planning_staging') or {}
        frozen=staging.get('frozen') or {}
        prior=(job.get('input_snapshot',{}).get('planning_staging') or {}).get('frozen') or {}
        digest=technical.get('catalog_sha256')
        if not digest or digest!=frozen.get('catalog_sha256') or digest!=prior.get('catalog_sha256'):
            return False
        return any(batch.get('source_job_id')==job['id']
                   and batch.get('source_versions')==technical.get('source_versions')
                   and batch.get('relationships')==technical.get('relationships')
                   for batch in staging.get('batches',()))

    def reassemble_plan(self,project_id,body):
        if not getattr(self.store.lock.local,'depth',0):
            with self.store.project_write(project_id):
                result=self.reassemble_plan(project_id,{**body,'_compact_result':True})
            if not body.get('_compact_result'):result['project']=self.detail(project_id)
            return result
        with self.store.lock:
            p=self.store.project(project_id);self.store.expected(p,body)
            scoped=getattr(self.store.lock.local,'project_scope',None)==project_id
            jobs=self.store.state['jobs']
            def load_job(job_id):
                if scoped and isinstance(job_id,str) and job_id not in jobs:
                    self.store.load_scoped_jobs(project_id=project_id,ids=[job_id])
                    self.store.lock.local.readonly_job_ids.add(job_id)
                return jobs.get(job_id) if isinstance(job_id,str) else None
            source=load_job(body.get('source_job_id'))
            if source and source.get('batch_policy') and source.get('status')!='SUCCEEDED':
                raise FlowError('BATCH_POLICY','整批未通过，禁止重新装配部分结果。请按原范围重做。',409)
            staged_relationship=bool(source and body.get('replay_staged_relationship') is True
                                     and self._current_staged_relationship_receipt(p,source))
            if (not source or source['project_id'] != project_id
                    or not (staged_relationship or text_tasks.recoverable_receipt(source))):
                raise FlowError('PLAN_NOT_REASSEMBLABLE','只可装配已有完整响应的规划技术失败记录。',422)
            asset_targets=(asset_library.unchanged_prompt_targets(p,source)
                           if source['kind']=='asset_prompts' else None)
            current=(bool(asset_targets) if asset_targets is not None else
                     self._reassembly_matches(source,staged_relationship=staged_relationship))
            if not current:
                raise FlowError('INPUT_CHANGED','规划输入已有新修改，请重新规划。',409)
            active=(self.store.connection.execute("SELECT 1 FROM jobs WHERE project_id=? AND status IN ('QUEUED','RUNNING') LIMIT 1",(project_id,)).fetchone()
                    if scoped else any(j['project_id']==project_id and j['status'] in ('QUEUED','RUNNING') for j in jobs.values()))
            if active:
                raise FlowError('JOB_IN_PROGRESS','请等待当前任务结束。',409)
            if body.get('retain_catalog_candidate') is True:
                return self._retain_catalog_candidate(p,source,load_job)
            if source['kind']=='plan_catalog':
                from .catalog_repair import reconciliation_scope
                source={**source,**reconciliation_scope(source,load_job)}
            selection_fields=[field for field in ('catalog_candidate_index','catalog_candidate_assets') if field in body]
            selection=body[selection_fields[0]] if selection_fields else None
            if selection_fields and (len(selection_fields)!=1 or source['kind']!='plan_catalog'
                    or (type(selection) is not (int if selection_fields[0]=='catalog_candidate_index' else dict))):
                raise FlowError('PLAN_CANDIDATE_INVALID','请选择一个目录版本，或逐项确认所有冲突资产。',422)
            stream_replayed=False;gap_stream_replayed=False
            try:
                if source.get('catalog_partial_recovery') and source.get('repair_candidate_raw') and selection is None:
                    from .catalog_repair import assembled_request
                    replay={**source,'request':assembled_request(source['request'])}
                    parsed=self._parse_result(replay,source['repair_candidate_raw'],allow_legacy_catalog=True)
                else:
                    parsed=self._parse_result(copy.deepcopy(source),source.get('raw',''),allow_legacy_catalog=True,
                        allow_partial_prompts=source['status']!='UNKNOWN',catalog_selection=selection)
            except Exception as e:
                from .planning_followup import closed_relationship_stream_entries
                try:
                    stream = closed_relationship_stream_entries(source)
                    if stream is not None:
                        assembled = json.dumps(stream,ensure_ascii=False,separators=(',',':'))
                        parsed = self._parse_result(copy.deepcopy(source),assembled,allow_legacy_catalog=True,
                                                    allow_partial_prompts=True)
                        stream_replayed = True
                    else:
                        from .catalog_gap_replay import closed_gap_stream_wire, revalidate
                        recovered = revalidate(self,p,source) if closed_gap_stream_wire(source) else None
                        if recovered is None:
                            raise e
                        parsed,_ = recovered
                        gap_stream_replayed = True
                except Exception as retry_error:
                    raise FlowError('PLAN_STILL_INVALID','技术装配仍无法通过：'+str(retry_error),422) from retry_error
            if asset_targets is not None:
                from .flow_prompts import keep_unchanged_targets
                try:
                    parsed=keep_unchanged_targets(parsed,source['asset_ids'],asset_targets)
                except ValueError as exc:
                    raise FlowError('PLAN_STILL_INVALID',str(exc),422) from exc
            if staged_relationship:
                from .planning_followup import gap_counts
                old=source['technical']
                if parsed['source_versions']!=old['source_versions']:
                    raise FlowError('PLAN_STILL_INVALID','装配结果与当前暂存集数不一致。',422)
                before,after=gap_counts([old]),gap_counts([parsed])
                if (sum(row['count'] for row in after.values())>=sum(row['count'] for row in before.values())
                        or any(row['count']>before.get(key,{}).get('count',0) for key,row in after.items())):
                    raise FlowError('PLAN_STILL_INVALID','原回执尚不能减少当前场次缺项。',422)
            snapshot=copy.deepcopy(p);self.store.checkpoint(p,'technical_reassembly:'+source['id']);at=now()
            j={'id':fresh_id('JOB'),'project_id':project_id,'kind':source['kind'] if source['kind']!='plan' else 'plan_assembly','source_job_id':source['id'],
               'episode_id':None,'asset_ids':copy.deepcopy(source.get('asset_ids')),'request_id':None,'status':'SUCCEEDED','stage':'completed',
               'started_at':at,'finished_at':at,'created_at':at,'usage':{},'error':None,'dispatch_count':0,
               'published':True,'raw_available':True,'raw':source['raw'],'technical':parsed,
               'artifacts':{'source_job_id':source['id'],'source_raw_sha256':native.digest(source['raw']),
                            'assembly_only':True,'api_calls':0},'input_snapshot':snapshot,
               'base_version':p['version'],'request':{'source_job_id':source['id'],'api_calls':0}}
            from .catalog_wardrobe_recovery import is_finalization, previous_attempt
            if is_finalization(source):
                j['request']['catalog_wardrobe_finalize']=source['request']['catalog_wardrobe_finalize']
            if source.get('relationship_recheck') or staged_relationship:j['relationship_recheck']=True
            if staged_relationship:j['artifacts']['staged_relationship_replay']=True
            if stream_replayed:j['artifacts']['complete_episodes_from_interrupted_stream']=True
            if source.get('catalog_reconcile'):
                j['catalog_reconcile']=True
                if gap_stream_replayed:
                    scenes=parsed['catalog_gap_resolution']['ready_scenes']
                    j['batch_episode_ids']=sorted(scenes)
                    j['artifacts'].update(complete_scenes_from_interrupted_stream=True,ready_scenes=scenes)
                else:
                    j['batch_episode_ids']=copy.deepcopy(source['batch_episode_ids'])
            if source.get('catalog_review_only') or source.get('request',{}).get('catalog_review_only'):
                j['catalog_review_only']=True
            if parsed.get('prompt_coverage'):
                j['asset_ids']=[row['asset_id'] for row in parsed['prompts']]
                j['artifacts']['prompt_coverage']=copy.deepcopy(parsed['prompt_coverage'])
            if parsed.get('relationship_coverage'):
                j['batch_episode_ids']=copy.deepcopy(parsed['relationship_coverage']['recovered_episode_ids'])
                j['artifacts']['relationship_coverage']=copy.deepcopy(parsed['relationship_coverage'])
            for key in ('prompt_coverage','relationship_coverage'):
                if parsed.get(key):
                    j[key]=copy.deepcopy({field:value for field,value in parsed[key].items() if field!='issues'})
            self._publish(p,j,parsed);self.store.state['jobs'][j['id']]=j
            # A local publication has no request builder to copy the original
            # batch. Keep the actual recovered subset when coverage is partial.
            if ('batch_episode_ids' not in j and source.get('batch_episode_ids')
                    and not parsed.get('relationship_coverage') and not stream_replayed
                    and not gap_stream_replayed):
                j['batch_episode_ids']=list(source['batch_episode_ids'])
            from .receipt_coverage import remaining
            missing=remaining(j)
            if missing.get('draft_incomplete'):
                j['stage']='draft_staged'
            elif missing:
                j['stage']='planning_partial'
            elif j['kind']=='plan_catalog' and p.get('planning_staging'):
                j['stage']='planning_staged'
            def recovers_flow_job(flow):
                current=flow.get('job_id');seen=set()
                if current and current!=source['id'] and source.get('kind')=='plan_catalog':
                    active_receipt=load_job(current)
                    if (is_finalization(source) and previous_attempt(flow,active_receipt or {},source)
                            and self._reassembly_matches(active_receipt,project=snapshot)):
                        return True
                    from .catalog_task_contract import replaces_catalog_rerun
                    if replaces_catalog_rerun(flow,active_receipt,source):
                        return True
                if (current and flow.get('status')=='PAUSED' and flow.get('stage')=='plan'
                        and flow.get('plan_phase')=='catalog' and not flow.get('job_ids')
                        and source.get('kind')=='plan_catalog' and source.get('status')=='FAILED'
                        and source.get('stage')=='response_format'
                        and source.get('require_targeted_catalog_repair') is True
                        and source.get('auto_repair_of_job_id')==current):
                    previous=load_job(current)
                    if (previous and previous.get('project_id')==project_id and previous.get('kind')=='plan_catalog'
                            and previous.get('status')=='FAILED' and previous.get('stage')=='response_format'):
                        return True
                while current and current not in seen:
                    if current==source['id']:return True
                    seen.add(current);job=load_job(current)
                    if not job or job.get('project_id')!=project_id or job.get('status') not in ('FAILED','SUCCEEDED'):
                        return False
                    current=job.get('auto_repair_of_job_id')
                return False
            for flow in self.store.state['workbench'].get('auto_flows',{}).values():
                if flow.get('project_id')==project_id and recovers_flow_job(flow) and flow.get('stage') in ('draft','plan','asset_prompts') and flow.get('status') in ('ACTIVE','PAUSED'):
                    flow.update(job_id=j['id'],version=p['version'],error=None)
                    if parsed.get('prompt_coverage'):flow['prompt_fill_round']=1
                elif (staged_relationship and flow.get('project_id')==project_id
                        and flow.get('status')=='PAUSED' and flow.get('stage')=='plan'
                        and flow.get('plan_phase')=='relationships' and not flow.get('job_ids')
                        and flow.get('job_id') is None and flow.get('version')==snapshot['version']):
                    flow.update(job_id=j['id'],version=p['version'],error=None)
            self.store.save()
            return {'project':{'id':p['id'],'version':p['version']} if body.get('_compact_result') else self._detail(p),'job':self._public_job(j)}

    def _retain_catalog_candidate(self,p,source,load_job):
        from .catalog_continuation import eligible
        if eligible(source):
            receipt=self.recover_catalog_prefix(p,source)
            if not receipt:
                raise FlowError('PLAN_STILL_INVALID','回执中没有能独立核验和保留的新增资产。',422)
            readonly=getattr(self.store.lock.local,'readonly_job_ids',None)
            if readonly is not None:readonly.discard(source['id'])
            for flow in self.store.state['workbench'].get('auto_flows',{}).values():
                if (flow.get('project_id')==p['id'] and flow.get('status')=='PAUSED'
                        and flow.get('job_id')==source['id'] and flow.get('plan_phase')=='catalog'):
                    flow.update(job_id=None,version=p['version'],error='已离线保留可用资产，剩余目录待补。')
            self.store.save()
            return {'project':{'id':p['id'],'version':p['version']},'job':self._public_job(source)}
        from .catalog_repair import salvage_completed_patch
        if source.get('kind')!='plan_catalog' or source.get('status')!='FAILED' or source.get('stage')!='response_format':
            raise FlowError('PLAN_NOT_REASSEMBLABLE','只能从已完整返回的目录补缺回执保留候选。',422)
        request=source.get('request') or {}
        if request.get('catalog_coverage_repair'):
            # A contract update can validate more of an earlier patch than the
            # persisted fallback. Recheck the original receipt without dispatching.
            from .catalog_task_contract import CatalogValidationError,failure_details,failure_message
            replay=copy.deepcopy(source)
            try:
                self._parse_result(replay,source.get('raw',''),allow_legacy_catalog=True)
            except CatalogValidationError as exc:
                candidate=replay.get('repair_candidate_raw')
                previous=source.get('repair_candidate_raw')
                if candidate and candidate!=previous and exc.next_action=='targeted_repair':
                    source['repair_candidate_raw']=candidate
                    source['catalog_validation']=failure_details(exc)
                    source['error']=failure_message(source['catalog_validation'])+'；通过校验的候选已保留。'
                    if replay.get('artifacts',{}).get('catalog_patch_normalizations'):
                        source.setdefault('artifacts',{})['catalog_patch_normalizations']=replay['artifacts']['catalog_patch_normalizations']
                    readonly=getattr(self.store.lock.local,'readonly_job_ids',None)
                    if readonly is not None:readonly.discard(source['id'])
                    for flow in self.store.state['workbench'].get('auto_flows',{}).values():
                        if (flow.get('project_id')!=p['id'] or flow.get('status')!='PAUSED'
                                or flow.get('stage')!='plan' or flow.get('plan_phase')!='catalog' or flow.get('job_ids')):
                            continue
                        current=load_job(flow.get('job_id'))
                        seen=set()
                        while (current and current.get('project_id')==p['id'] and current.get('status')=='FAILED'
                               and current['id'] not in seen):
                            if current['id']==source['id']:
                                flow.update(job_id=source['id'],version=p['version'],error=source['error'],auto_catalog_repairs=0)
                                break
                            seen.add(current['id'])
                            current=load_job(current.get('auto_repair_of_job_id'))
                    self.store.save()
                    return {'project':{'id':p['id'],'version':p['version']},'job':self._public_job(source)}
            except ValueError:
                pass
            else:
                return self.reassemble_plan(p['id'],{'expected_version':p['version'],
                    'source_job_id':source['id'],'_compact_result':True})
        if source.get('repair_candidate_raw') and not source.get('retained_catalog_candidate_ids'):
            raise FlowError('PLAN_NOT_REASSEMBLABLE','回执已保留完整候选，继续补缺时将沿用该候选。',422)
        candidate=salvage_completed_patch(request,source.get('raw',''))
        if not candidate:
            raise FlowError('PLAN_STILL_INVALID','回执中没有能独立核验和保留的新增资产。',422)
        previous={row['asset_id'] for row in request['candidate_before_patch']['new_assets']}
        kept=[row['asset_id'] for row in candidate['new_assets'] if row['asset_id'] not in previous]
        source['repair_candidate_raw']=json.dumps(candidate,ensure_ascii=False,separators=(',',':'))
        source['retained_catalog_candidate_ids']=kept
        readonly=getattr(self.store.lock.local,'readonly_job_ids',None)
        if readonly is not None:readonly.discard(source['id'])
        flows=self.store.state.get('workbench',{}).get('auto_flows',{}).values()
        for flow in flows:
            if (flow.get('project_id')!=p['id'] or flow.get('status')!='PAUSED' or flow.get('stage')!='plan'
                    or flow.get('job_ids') or not flow.get('job_id')):
                continue
            predecessor=source;seen=set()
            while predecessor and predecessor['id'] not in seen:
                job_id=predecessor['id']
                if job_id==flow['job_id']:
                    flow.update(job_id=source['id'],version=p['version'],
                                error='已保留通过核验的资产候选，其余目录缺项仍待处理。')
                    break
                seen.add(job_id)
                predecessor=load_job(predecessor.get('auto_repair_of_job_id'))
        self.store.save()
        return {'project':{'id':p['id'],'version':p['version']},'job':self._public_job(source)}

    def recover_catalog_prefix(self,p,job):
        from .catalog_continuation import recover
        from .flow_planning import planning_source_basis
        if not self._reassembly_matches(job):
            return None
        staging=p.get('planning_staging') or {}
        previous=staging.get('frozen') or {}
        if staging.get('batches'):
            return None
        try:
            result=recover(job,previous.get('catalog',p['assets']),previous.get('source_versions',{}))
        except (ValueError,KeyError,TypeError):
            return None
        if not result:
            return None
        frozen,receipt=result
        earlier=staging.get('catalog_continuation')
        if earlier:
            for field in ('episode_ids','retained_ids','returned_types','scope_update_ids'):
                receipt[field]=list(dict.fromkeys(earlier[field]+receipt[field]))
            receipt['rejected']=[row for row in earlier['rejected']+receipt['rejected']
                if row['asset_id'] not in receipt['retained_ids']]
        self.store.checkpoint(p,'catalog_prefix:'+job['id'])
        p['planning_staging']={**staging,'frozen':frozen,'batches':[],
            'draft_version':p['draft']['confirmed_version'],'source_basis':planning_source_basis(p),
            'catalog_continuation':receipt}
        job['catalog_prefix_recovery']=receipt
        return receipt

    def recover_catalog_patch_prefix(self,p,job):
        if not self._reassembly_matches(job):
            return False
        from .catalog_repair import assembled_request,recover_prefix,refresh_location_policy
        from .catalog_task_contract import CatalogValidationError,failure_details,failure_message
        original=job['request']
        snapshot=job['input_snapshot']
        prior=(snapshot.get('planning_staging') or {}).get('frozen',{}).get('catalog',snapshot.get('assets',[]))
        try:
            recovered=recover_prefix(refresh_location_policy(original,prior),job.get('raw') or '')
        except (TypeError,ValueError,KeyError):
            return False
        if not recovered:
            return False
        candidate,audit=recovered
        assembled=json.dumps(candidate,ensure_ascii=False,separators=(',',':'))
        replay={**job,'request':assembled_request(original)}
        try:
            self._parse_result(replay,assembled,allow_legacy_catalog=True)
        except CatalogValidationError as exc:
            details=failure_details(exc)
            if details.get('next_action')!='targeted_repair':
                return False
            job.update(status='FAILED',stage='response_format',catalog_validation=details,
                       error=failure_message(details)+'；已保留中断前通过校验的补缺记录。')
        except (TypeError,ValueError,KeyError):
            return False
        job['repair_candidate_raw']=assembled
        before={row['asset_id'] for row in original['candidate_before_patch']['new_assets']}
        job['catalog_partial_recovery']={'retained_ids':[row['asset_id'] for row in candidate['new_assets']
                                                        if row['asset_id'] not in before],
                                         'normalizations':audit}
        self.store.save()
        if job['status']=='UNKNOWN':
            self.reassemble_plan(p['id'],{'expected_version':p['version'],'source_job_id':job['id'],'_compact_result':True})
        return True

    def _read_job(self, job_id, *, full=False):
        db = self.store.connection
        if not full:
            row = db.execute(self.store.JOB_WORKSPACE_SUMMARY_SELECT+' WHERE j.id=?',(job_id,)).fetchone()
            if row:
                return self.store.decode_job(row)
        row = db.execute(self.store.JOB_SELECT+' WHERE j.id=?',(job_id,)).fetchone()
        if not row:
            raise FlowError('NOT_FOUND','任务不存在。',404)
        return self.store.decode_job(row)

    def job_progress(self,job_id):
        with self.store.read_context():
            return {'job':self._public_job(self._read_job(job_id))}

    def get_job(self,job_id,result=False):
        scoped=not getattr(self.store.lock.local,'depth',0)
        with (self.store.read_context() if scoped else self.store.lock):
            if scoped:
                j=self._read_job(job_id,full=result)
                if text_tasks.needs_receipt_detail(j['kind'],j['status'],j.get('stage')):
                    if not result:
                        j=self._read_job(job_id,full=True)
                    row=self.store.connection.execute('SELECT document FROM projects WHERE id=?',(j['project_id'],)).fetchone()
                    if row:self.store.state['projects'][j['project_id']]=json.loads(row[0])
            else:
                j=self.store.state['jobs'].get(job_id)
                if not j: raise FlowError('NOT_FOUND','任务不存在。',404)
            if result:
                ev=self.store.journal_snapshot(job_id)
                return {'job':self._public_job(j),'raw':j.get('raw') or ev['raw'],'technical':copy.deepcopy(j.get('technical')),'artifacts':copy.deepcopy(j.get('artifacts',{})) or {'transport_raw':ev['wire']},'evidence':redact(self.store.evidence(job_id))}
            if scoped:
                # The public projection and version must come from the same read transaction.
                row=self.store.connection.execute("""SELECT p.version FROM projects p
                    JOIN project_cards c ON c.project_id=p.id WHERE p.id=? AND NOT coalesce(c.deleted_at,0)""",
                    (j['project_id'],)).fetchone()
                if not row: raise FlowError('NOT_FOUND','项目不存在。',404)
                version=row[0]
            else:
                version=self.store.project(j['project_id'])['version']
            return {'job':self._public_job(j),'project_version':version}

    def catalog_review_sources(self,p,include_ids=None):
        from .planning import compact_sources
        from formal_scene_relationships import planning_request
        frozen=(p.get('planning_staging') or {}).get('frozen') or {}
        wanted=set(include_ids if include_ids is not None else frozen.get('source_versions',{}))
        if not wanted or 'episodes' not in p:return []
        selected={**p,'episodes':[episode for episode in p['episodes'] if episode['id'] in wanted]}
        _,payload=planning_request(native.rows_for(selected),())
        return compact_sources(payload['confirmed_sources'])

    def catalog_review_state(self,p):
        from .catalog_review import model_review_summary
        frozen=(p.get('planning_staging') or {}).get('frozen') or {}
        if not frozen:return {}
        return {**model_review_summary(), 'catalog_sha256':frozen.get('catalog_sha256'),
                'draft_version':p.get('draft',{}).get('confirmed_version')}

    def _catalog_review_result(self,j,result,rows):
        from .catalog_review import accept_review
        previous=((j['input_snapshot'].get('planning_staging') or {}).get('frozen') or {}).get('coverage_review') or {}
        sources=self.catalog_review_sources(j['input_snapshot'],result['frozen']['source_versions'])
        # Historical requests retain their own frozen source representation.
        if not sources:sources=j['request']['payload'].get('confirmed_sources',[])
        from .catalog_evidence import normalize_catalog_evidence
        rows,reference_repairs,_=normalize_catalog_evidence(rows,sources)
        result.setdefault('technical_normalizations',[]).extend(reference_repairs)
        review=accept_review(j['request'],rows,result['frozen']['catalog'],sources,previous.get('decisions',[]))
        review.update(contract='R52_CATALOG_COVERAGE_V1',catalog_sha256=result['frozen']['catalog_sha256'],
                      draft_version=j['input_snapshot'].get('draft',{}).get('confirmed_version'))
        result['frozen']['coverage_review']=review
        result['catalog_coverage']={'pending_count':len(review['pending']),'complete':review['complete'],
                                   'error_count':len(review['errors'])}
        return result

    def _input_capacity(self):
        return active_capacity(getattr(self, 'store', None))

    def request_for(self,p,kind,episode_id=None,asset_ids=None,batch_episode_ids=None,segment_ids=None,catalog_reconcile=False,*,catalog_scope_only=False,catalog_wardrobe_finalize=False,include_reference_status=True,prepared_episode=None):
        stage = text_tasks.handler(kind)
        if stage == 'draft':
            from .flow_draft import request
            return request(self, p, kind)
        if stage == 'plan':
            from .flow_planning import request
            return request(self, p, kind, asset_ids, batch_episode_ids, catalog_reconcile,
                           catalog_scope_only, catalog_wardrobe_finalize)
        if stage == 'storyboard' and kind == 'storyboard':
            from .flow_storyboard import request
            return request(self, p, episode_id, include_reference_status, prepared_episode)
        if stage in ('asset_prompts','video_prompts'):
            from .flow_prompts import request
            return request(p, kind, episode_id, asset_ids, segment_ids, prepared_episode)
        raise FlowError('INVALID_KIND','任务阶段没有对应的请求规则。',422)

    def start_job(self,project_id,body,*,episode_translation=None,storyboard_after=None):
        if not getattr(self.store.lock.local,'depth',0):
            with self.store.project_write(project_id):
                self.store.load_text_jobs(project_id)
                result=self.start_job(project_id,{**body,'_compact_result':True},episode_translation=episode_translation,
                                      storyboard_after=storyboard_after)
            if body.get('_compact_result') is not True:result['project']=self.detail(project_id)
            return result
        with self.store.lock:
            from .maintenance import require_writable
            require_writable(self.store.root)
            p=self.store.project(project_id);request_id=body.get('request_id')
            if not isinstance(request_id,str) or not request_id.strip() or len(request_id)>200: raise FlowError('REQUEST_ID_REQUIRED','需要唯一request_id。')
            identity=project_id+':'+request_id
            kind=body.get('kind');asset_ids=body.get('asset_ids') if kind in ('asset_prompts','plan_prop_evidence') else None
            if not str(kind).startswith('media_'):
                from .project_text_route import require
                require(self.store.connection,project_id,'auto')
            restore_dialogue = body.get('restore_source_dialogue', False)
            restore_storyboard = kind == 'storyboard' and restore_dialogue is True
            repair_source_id=body.get('auto_repair_of_job_id')
            wardrobe_retry_id=body.get('catalog_wardrobe_retry_of_job_id')
            tail_only=body.get('tail_dialogue_repair',False)
            if type(tail_only) is not bool or (tail_only and (kind!='storyboard' or not repair_source_id)):
                raise FlowError('REPAIR_SCOPE_INVALID','末段接续需要本集失败的分镜回执。',422)
            bounded_storyboard=body.get('require_bounded_storyboard_repair',False)
            if type(bounded_storyboard) is not bool or (bounded_storyboard and (kind!='storyboard' or not repair_source_id)):
                raise FlowError('REPAIR_SCOPE_INVALID','指定接续必须引用同集分镜回执。',422)
            bounded_storyboard=bool(kind=='storyboard' and repair_source_id)
            retry_zero_body=body.get('retry_zero_body_scope',False)
            if type(retry_zero_body) is not bool or (retry_zero_body and (not bounded_storyboard or
                    request_id!='storyboard:bounded:zero-body:'+str(repair_source_id))):
                raise FlowError('REPAIR_SCOPE_INVALID','断开后的定向接续只能按原范围执行一次。',422)
            targeted_catalog_repair=body.get('require_targeted_catalog_repair',False)
            if type(targeted_catalog_repair) is not bool or (
                    targeted_catalog_repair and (kind!='plan_catalog' or not repair_source_id)):
                raise FlowError('REPAIR_SCOPE_INVALID','定向目录补缺必须绑定同一失败回执。',422)
            restriction_source_id=body.get('restriction_source_job_id')
            if getattr(self.store.lock.local,'project_scope',None)==project_id:
                ids=[x for x in (repair_source_id,restriction_source_id,body.get('catalog_gap_retry_of_job_id'),
                                 wardrobe_retry_id,self.store.state['requests'].get(identity)) if isinstance(x,str)]
                board=p.get('storyboards',{}).get(body.get('episode_id')) or {}
                basis=(board.get('summary') or {}).get('job_id') if restriction_source_id else None
                if isinstance(basis,str):ids.append(basis)
                self.store.load_scoped_jobs(project_id=project_id,ids=ids)
            old_id=self.store.state['requests'].get(identity)
            if kind=='arrange' and old_id and self.store.state['jobs'].get(old_id,{}).get('kind')=='source_polish':
                body={**body,'kind':'source_polish'};kind='source_polish'
            restriction_source=None;restriction_basis=None
            if restriction_source_id is not None:
                restriction_source=self.store.state['jobs'].get(restriction_source_id) if isinstance(restriction_source_id,str) else None
                diagnostic=(restriction_source or {}).get('artifacts',{}).get('diagnostic',{})
                if (kind!='restricted_rewrite' or not restriction_source or restriction_source.get('project_id')!=project_id
                    or restriction_source.get('kind') not in ('storyboard','video_prompts') or restriction_source.get('episode_id')!=body.get('episode_id')
                    or restriction_source.get('status')!='FAILED' or diagnostic.get('category')!='content_restriction'):
                    raise FlowError('RESTRICTION_SOURCE_INVALID','仅能处理当前输入下模型明确拒绝的分镜任务。',422)
                if restriction_source['kind']=='storyboard':
                    if not self._storyboard_publishable(p,restriction_source):raise FlowError('INPUT_CHANGED','原分镜输入已变化。',409)
                    restriction_basis=restriction_source
                else:
                    from .storyboard_expansion import plan_current,inputs_current
                    eid=body.get('episode_id');board=p.get('storyboards',{}).get(eid) or {}
                    restriction_basis=self.store.state['jobs'].get((board.get('summary') or {}).get('job_id'))
                    if not plan_current(p,eid) or not restriction_basis or restriction_basis.get('kind')!='storyboard':
                        raise FlowError('RESTRICTION_SOURCE_INVALID','无法定位当前分镜的来源任务。',422)
                    if not inputs_current(p,restriction_source):
                        raise FlowError('INPUT_CHANGED','视频提示词输入已变化，原回执保留。',409)
            elif kind=='restricted_rewrite':raise FlowError('RESTRICTION_SOURCE_INVALID','缺少明确的模型限制回执。',422)
            catalog_reconcile=body.get('catalog_reconcile',False)
            if type(catalog_reconcile) is not bool or (catalog_reconcile and (kind!='plan_catalog' or repair_source_id is not None)):
                raise FlowError('CATALOG_RECONCILE_INVALID','目录复核参数无效。',422)
            gap_scope=body.get('catalog_gap_target_ids')
            if gap_scope is not None and (not catalog_reconcile or body.get('catalog_review_only')
                    or not isinstance(gap_scope,list) or not gap_scope or any(not isinstance(g,str) for g in gap_scope)
                    or len(set(gap_scope))!=len(gap_scope)):
                raise FlowError('CATALOG_GAP_CONTRACT','目录补缺范围参数无效。',422)
            costume_continuity=body.get('catalog_costume_continuity')
            if costume_continuity is not None:
                from .catalog_costume_continuity import valid_spec
                if not catalog_reconcile or body.get('catalog_review_only') or not valid_spec(costume_continuity):
                    raise FlowError('CATALOG_COSTUME_CONTINUITY','服装接续仅允许已批准的定向造型补缺。',422)
            catalog_review_only=body.get('catalog_review_only',False)
            if type(catalog_review_only) is not bool or (catalog_review_only and not catalog_reconcile):
                raise FlowError('CATALOG_REVIEW_INVALID','目录覆盖核对必须使用定向目录接续。',422)
            relationship_recheck=body.get('relationship_recheck',False)
            if type(relationship_recheck) is not bool or (relationship_recheck and kind!='plan_rel_batch'):
                raise FlowError('RELATIONSHIP_RECHECK_INVALID','场次复核参数无效。',422)
            if repair_source_id is not None:
                source=self.store.state['jobs'].get(repair_source_id) if isinstance(repair_source_id,str) else None
                if (not source or source.get('project_id')!=project_id or source.get('kind')!=kind
                    or kind not in ('arrange','asset_prompts','video_prompts','plan_catalog','plan_rel_batch','plan_prop_evidence','plan_props','storyboard','wardrobe_review')
                    or (kind in ('storyboard','video_prompts') and source.get('episode_id')!=body.get('episode_id'))):
                    raise FlowError('REPAIR_SOURCE_INVALID','自动补缺来源任务不匹配。',422)
                if relationship_recheck and not source.get('relationship_recheck'):
                    raise FlowError('RELATIONSHIP_RECHECK_INVALID','场次复核来源不匹配。',422)
                if request_id.startswith(('auto:', 'response-repair:')):
                    from .response_repair import provider_blocked
                    if provider_blocked(source) or source.get('restriction_source_job_id') or source.get('restriction_basis_job_id'):
                        raise FlowError('REPAIR_SOURCE_INVALID','接口限制、额度或权限回执仅供人工核对。',422)
            segment_ids=body.get('segment_ids') if kind=='video_prompts' else None
            if segment_ids is not None and (not isinstance(segment_ids,list) or not segment_ids or any(not isinstance(x,str) or not x for x in segment_ids) or len(set(segment_ids))!=len(segment_ids)):
                raise FlowError('SEGMENT_IDS_INVALID','需要不重复的分镜段ID。',422)
            batch_episode_ids=body.get('batch_episode_ids') if kind in ('plan_catalog','plan_rel_batch','plan_prop_evidence') else None
            if (kind in ('plan_rel_batch','plan_prop_evidence') or batch_episode_ids is not None) and (not isinstance(batch_episode_ids,list) or not batch_episode_ids or any(not isinstance(x,str) or not x for x in batch_episode_ids) or len(set(batch_episode_ids))!=len(batch_episode_ids)):
                raise FlowError('PLAN_BATCH_INPUT_INVALID','需要不重复的批次集数。',422)
            catalog_context={}
            if kind=='plan_catalog' and repair_source_id:
                from .catalog_repair import reconciliation_scope

                def load_catalog_ancestor(job_id):
                    jobs=self.store.state['jobs']
                    local=self.store.lock.local
                    if getattr(local,'project_scope',None)==project_id and job_id not in jobs:
                        self.store.load_scoped_jobs(project_id=project_id,ids=[job_id])
                        local.readonly_job_ids.add(job_id)
                    return jobs.get(job_id)

                catalog_context=reconciliation_scope(source,load_catalog_ancestor)
                if catalog_context and set(batch_episode_ids or ())!=set(source.get('batch_episode_ids') or ()):
                    raise FlowError('CATALOG_RECONCILE_SCOPE','目录补缺必须沿用来源任务的受影响集数。',422)
            effective_reconcile=catalog_reconcile or bool(catalog_context.get('catalog_reconcile'))
            effective_catalog_review=catalog_review_only or bool(catalog_context.get('catalog_review_only'))
            catalog_scope_only=body.get('catalog_scope_only',False)
            if type(catalog_scope_only) is not bool or (catalog_scope_only and
                    (kind!='plan_catalog' or not batch_episode_ids or catalog_reconcile or repair_source_id)):
                raise FlowError('PLAN_BATCH_INPUT_INVALID','目录分批必须指定本批集数。',422)
            finalize_wardrobe=body.get('catalog_wardrobe_finalize',False)
            if type(finalize_wardrobe) is not bool or (finalize_wardrobe and (
                    kind!='plan_catalog' or not batch_episode_ids or catalog_reconcile or catalog_scope_only or repair_source_id)):
                raise FlowError('CATALOG_WARDROBE_SCOPE','全剧日常装收口任务参数无效。',422)
            if wardrobe_retry_id is not None and (not isinstance(wardrobe_retry_id,str) or not finalize_wardrobe):
                raise FlowError('CATALOG_WARDROBE_RETRY_SCOPE','服装修复必须绑定本轮明确校验失败的回执。',422)
            if kind=='asset_prompts' or (kind=='plan_prop_evidence' and asset_ids is not None):
                if not isinstance(asset_ids,list) or not asset_ids or any(not isinstance(a,str) or not a for a in asset_ids) or len(set(asset_ids))!=len(asset_ids):
                    raise FlowError('ASSET_IDS_REQUIRED','需要非空且不重复的asset_ids数组。')
                asset_ids=sorted(asset_ids)
            if identity in self.store.state['requests']:
                old=self.store.state['jobs'][self.store.state['requests'][identity]]
                if bool(old.get('request',{}).get('tail_dialogue_repair')) != tail_only:
                    raise FlowError('REQUEST_ID_CONFLICT','request_id已用于不同的分镜返修范围。',409)
                if bool(old.get('request',{}).get('catalog_wardrobe_finalize'))!=finalize_wardrobe:
                    raise FlowError('REQUEST_ID_CONFLICT','request_id已用于不同的目录收口范围。',409)
                if wardrobe_retry_id is not None and old.get('catalog_wardrobe_retry_of_job_id') not in (None,wardrobe_retry_id):
                    raise FlowError('REQUEST_ID_CONFLICT','request_id已用于其他服装校验回执。',409)
                if bool(old.get('catalog_scope_only'))!=catalog_scope_only:
                    raise FlowError('REQUEST_ID_CONFLICT','request_id已用于不同的目录输入范围。',409)
                old_context=reconciliation_scope(old,load_catalog_ancestor) if catalog_context else old
                if bool(old_context.get('catalog_review_only') or old.get('request',{}).get('catalog_review_only'))!=effective_catalog_review:
                    raise FlowError('REQUEST_ID_CONFLICT','request_id已用于不同的目录核对范围。',409)
                if (bool(old.get('dialogue_supplement_rerun')) != restore_storyboard
                        or bool(old.get('dialogue_supplement_expansion')) != (restore_dialogue is True and not restore_storyboard)):
                    raise FlowError('REQUEST_ID_CONFLICT','request_id已用于不同的对白展开范围。',409)
                if old['kind']!=kind or old.get('episode_id')!=body.get('episode_id') or old.get('asset_ids')!=asset_ids or old.get('batch_episode_ids')!=batch_episode_ids or old.get('requested_segment_ids')!=segment_ids or old.get('auto_repair_of_job_id')!=repair_source_id or old.get('restriction_source_job_id')!=restriction_source_id or bool(old_context.get('catalog_reconcile'))!=effective_reconcile or bool(old.get('relationship_recheck'))!=relationship_recheck: raise FlowError('REQUEST_ID_CONFLICT','request_id已用于不同任务。',409)
                if targeted_catalog_repair and not old.get('require_targeted_catalog_repair'):
                    raise FlowError('REQUEST_ID_CONFLICT','request_id已用于非定向的目录任务。',409)
                detail=({'id':p['id'],'version':p['version']} if body.get('_compact_result') is True else
                        self._detail_from_db(p) if getattr(self.store.lock.local,'project_scope',None)==project_id else self._detail(p))
                return {'job':self._public_job(old),'project':detail}
            self.store.expected(p,body);kind=body.get('kind');eid=body.get('episode_id')
            if not isinstance(kind,str) or kind not in text_tasks.TEXT_TASKS: raise FlowError('INVALID_KIND','任务阶段不支持。')
            active=[j for j in self.store.state['jobs'].values() if j['project_id']==project_id and j['status'] in ('QUEUED','RUNNING')]
            supplement_expansion = restore_dialogue if not restore_storyboard else False
            if supplement_expansion:
                from . import dialogue_supplement
                targets = {f'SEG{number:04d}' for number in dialogue_supplement.CHANGED.get(eid, ())}
                if (supplement_expansion is not True or kind != 'video_prompts' or not segment_ids
                        or set(segment_ids) - targets or not dialogue_supplement.active(p, eid)
                        or repair_source_id or restriction_source_id):
                    raise FlowError('DIALOGUE_SUPPLEMENT_SCOPE','请只展开已经回补对白的分镜段。',422)
                active = [job for job in active if not dialogue_supplement.unaffected_video(job, eid)]
            candidate={'project_id':project_id,'kind':kind,'episode_id':eid}
            independent_ids={job['id'] for job in active if independent_media(candidate,job)}
            self.store.lock.local.readonly_job_ids.update(independent_ids)
            active=[job for job in active if job['id'] not in independent_ids]
            parallel_kinds = ('storyboard','video_prompts','restricted_rewrite')
            def episode_text_job(job):
                return job['kind'] in parallel_kinds or bool(job.get('storyboard_after_translation'))
            if active and ((kind not in parallel_kinds and not episode_translation) or len(active)>=self.storyboard_parallel_limit()
                           or any(not episode_text_job(j) or j.get('episode_id')==eid or
                                  (j['kind']=='storyboard' and not self._storyboard_publishable(p,j)) for j in active)):
                raise FlowError('JOB_IN_PROGRESS','本项目已有执行中的任务；仅相同输入下的不同集可按接口并发数同时处理。',409)
            from . import production_localization as language_run
            localize=kind=='dialogue_translate' and language_run.permitted(self.store.state['workbench'],p,request_id)
            if kind in ('source_polish','dialogue_review','dialogue_repair','dialogue_translate') and not episode_translation and not localize:
                raise FlowError('DIALOGUE_EDIT_REMOVED','自动对白润色、复写和补译已停用。请按原稿整理制作稿。',422)
            if kind=='arrange':
                from .verbatim_draft import bilingual_dialogue, prepare
                from .source_draft import AUDITED_CONTRACT
                from .bilingual_assembly import POLICY as BILINGUAL_POLICY
                try:
                    original, prepared=prepare(p['source'])
                except (KeyError,TypeError,ValueError) as exc:
                    raise FlowError('DRAFT_TECHNICAL_INPUT','制作稿原文无法确认：'+str(exc),422) from exc
                source=p['source']
                bilingual=(source.get('dialogue_language') in ('zh','en') and
                           bilingual_dialogue(prepared['draft_text'],p.get('source_projection_policy')))
                if bilingual and not source.get('bilingual_selection_only'):
                    self.store.checkpoint(p,'prepare_bilingual_selection')
                    for key in ('draft_staging','polish_staging'):
                        previous=p.pop(key,None)
                        if previous:
                            p.setdefault(key+'_history',[]).append({**previous,'status':'verbatim_source'})
                    polish=source.pop('source_polish',None)
                    if polish:
                        p.setdefault('source_polish_history',[]).append(polish)
                    for key in ('polish_policy','polish_complete_sha256','translation_policy'):
                        source.pop(key,None)
                    source.update(text=original,independent_dialogue_review=False,span_contract=AUDITED_CONTRACT,
                                  bilingual_assembly_policy=BILINGUAL_POLICY,bilingual_selection_only=True)
            if kind=='arrange' and not bilingual:
                job={'id':fresh_id('JOB'),'project_id':project_id,'kind':kind,'request_id':request_id,
                     'episode_id':None,'asset_ids':None,'batch_episode_ids':None,'segment_ids':None,
                     'created_at':now(),'started_at':now(),'base_version':p['version'],'dispatch_count':0,
                     'usage':{},'raw_available':False,'error':None,'request':{'local_original_draft':True}}
                self._arrange_original(p,job,checkpoint=True)
                self.store.state['jobs'][job['id']]=job
                self.store.state['requests'][identity]=job['id']
                self.store.save()
                detail=({'id':p['id'],'version':p['version']} if body.get('_compact_result') is True else self._detail(p))
                return {'job':self._public_job(job),'project':detail}
            if kind in ('plan','plan_catalog','plan_rel_batch','plan_props','plan_prop_evidence','storyboard','asset_prompts') and not p['draft']['confirmed']: raise FlowError('DRAFT_UNCONFIRMED','请先整理或确认制作稿。',422)
            if kind in ('plan_catalog','plan_rel_batch','plan_props','plan_prop_evidence') and p.get('planning_staging'):
                from .flow_planning import discard_stale_planning
                discard_stale_planning(p,checkpoint=self.store.checkpoint)
            if kind in ('plan_props','plan_prop_evidence') and p.get('prop_evidence_staging'):
                from .prop_ranking_input import migrate_evidence_stage, ranking_key
                catalog=((p.get('planning_staging') or {}).get('frozen') or {}).get('catalog',p.get('assets',[]))
                stage=migrate_evidence_stage(p,catalog)
                if stage.get('input_key')!=ranking_key(catalog,p['episodes']):
                    p.pop('prop_evidence_staging',None)
            if kind=='plan_props' and p.get('prop_evidence_staging'):
                batches=p['prop_evidence_staging'].get('batches',[])
                if {eid for batch in batches for eid in batch.get('episode_ids',[])}!={ep['id'] for ep in p['episodes']}:
                    raise FlowError('PROP_EVIDENCE_INCOMPLETE','道具事实批次尚未全部完成，未发送最终排序。',422)
            if kind=='asset_prompts':
                fingerprints = asset_library.FingerprintContext(p)
                by_id = fingerprints.by_id
                for aid in asset_ids:
                    available,reason=asset_library.availability(by_id.get(aid),by_id)
                    if not available:raise FlowError('ASSET_NOT_DRAWABLE',reason,422,{'asset_id':aid})
                    if not fingerprints.fingerprint(aid):raise FlowError('TECHNICAL_INPUT_MISSING','无法建立资产及父身份输入指纹。',422,{'asset_id':aid})
            if kind=='storyboard':
                if not eid: raise FlowError('EPISODE_REQUIRED','请选择本次生成的集数。',422)
                restore_marker = None
                if restore_storyboard:
                    from . import dialogue_supplement
                    if eid not in dialogue_supplement.FULL_RERUN_SOURCE or repair_source_id or restriction_source_id or body.get('segment_ids') is not None:
                        raise FlowError('DIALOGUE_SUPPLEMENT_SCOPE','请为已核对对白的集数启动整集分镜。',422)
                    try:
                        restore_marker = dialogue_supplement.source_fingerprint(p, eid)
                    except (ValueError, StopIteration) as exc:
                        raise FlowError('DIALOGUE_SUPPLEMENT_SCOPE',str(exc),422) from None
                v=self.validation(p,eid)
                if not v['ready']: raise FlowError('TECHNICAL_INPUT_MISSING','生成前需要补齐技术引用。',422,v)
                if repair_source_id:
                    known_truncation = (source.get('stage') in ('failed','failed_before_dispatch')
                                        and '上游输出被截断：length' in str(source.get('error','')))
                    from .storyboard_repair import bounded_repair
                    diagnostic=(source.get('artifacts') or {}).get('diagnostic') or {}
                    accepted_zero_body=(retry_zero_body and source.get('status')=='UNKNOWN' and not source.get('raw')
                        and not source.get('retry_zero_body_scope') and bounded_repair(source.get('request',{}))
                        and diagnostic.get('phase')=='connect_or_wait_headers' and diagnostic.get('partial_content_chars')==0
                        and diagnostic.get('category')=='connection_error' and diagnostic.get('http_status') is None)
                    if retry_zero_body and not accepted_zero_body:
                        raise FlowError('REPAIR_SOURCE_INVALID','此回执不是可保留原范围的无正文连接中断。',422)
                    published_variant=(p.get('restricted_effective_episodes') or {}).get(eid) or {}
                    restricted_suffix=bool(bounded_storyboard and source.get('status')=='FAILED'
                        and diagnostic.get('category')=='content_restriction'
                        and published_variant.get('source_job_id')==source['id'])
                    check_project=p
                    if restricted_suffix:
                        check_project={**p,'restricted_effective_episodes':{
                            k:v for k,v in p.get('restricted_effective_episodes',{}).items() if k!=eid}}
                    from .transient_retry import interrupted_response, temporary_service_error
                    retained_stream=bool(request_id=='service-retry:'+source['id']+':1' and source.get('raw') and
                        ((source.get('status')=='UNKNOWN' and interrupted_response(diagnostic))
                         or (source.get('status')=='FAILED' and temporary_service_error(diagnostic))))
                    if ((not accepted_zero_body and not restricted_suffix and not retained_stream and
                        (source.get('status')!='FAILED' or (source.get('stage')!='response_format' and not known_truncation)))
                            or not self._storyboard_publishable(check_project,source)):
                        raise FlowError('REPAIR_SOURCE_INVALID','分镜回执未明确结束、输入已变化或无法安全返修。',422)
                from production_source_projection import CAST_ROSTER_POLICY, MARKED_DIALOGUE_POLICY
                policy=p.get('source_projection_policy')
                if policy == CAST_ROSTER_POLICY:
                    policy=MARKED_DIALOGUE_POLICY
            requested_segment_ids=segment_ids
            if kind=='video_prompts':
                from . import storyboard_expansion as expansion
                if not eid or not expansion.plan_current(p,eid): raise FlowError('LOCKED_STORYBOARD_REQUIRED','需要当前已锁定的整集导演分镜。',422)
                prepared_episode=None
                if p['storyboards'][eid].get('prompt_expansion'):
                    prepared_episode=native.storyboard_request(p,eid,for_expansion=True)
                missing=expansion.missing_segments(p,eid,prepared_episode['payload'] if prepared_episode else None)
                segment_ids=segment_ids if segment_ids is not None else missing
                if not segment_ids or any(sid not in missing for sid in segment_ids): raise FlowError('EXPANSION_SEGMENTS_INVALID','请选择当前待展开的分镜段。',422)
            request_project=p
            if episode_translation:
                request_project = {**p, '_storyboard_dialogue_translation':episode_translation}
            if kind=='storyboard':
                request_project={**p, '_new_storyboard_policy_episode':eid,
                                 '_new_storyboard_policy_version':native.SOURCE_VISUAL_LABEL_POLICY}
                if policy and policy != p.get('source_projection_policy'):
                    request_project['_storyboard_source_projection_episode'] = eid
                    request_project['_storyboard_source_projection'] = policy
                if restore_marker:
                    # Preserve the original board's source-projection policy and all issued turn refs.
                    request_project = {**p, 'dialogue_supplements': {**p.get('dialogue_supplements', {}), eid: restore_marker}}
                    prior_translation = p.get('storyboards', {}).get(eid, {}).get('source_dialogue_translation_sha256')
                    if prior_translation:
                        request_project['_storyboard_language_sha256'] = prior_translation
            try:
                if kind=='restricted_rewrite':
                    from .restricted_rewrite import request as restriction_request
                    if request_id.startswith('auto:') and ':action-version:' in request_id:
                        from .restricted_rewrite import action_request as restriction_request
                    request=restriction_request(restriction_basis['request'])
                elif kind=='wardrobe_review' and repair_source_id:
                    from .response_json import decode_response
                    from .wardrobe_review import repair_request
                    snapshot=source.get('input_snapshot') or {}
                    if (source.get('status')!='FAILED' or source.get('stage')!='response_format'
                            or source.get('auto_repair_of_job_id') or snapshot.get('draft')!=p.get('draft')
                            or snapshot.get('assets')!=p.get('assets')):
                        raise FlowError('WARDROBE_REVIEW_REPAIR_SCOPE','仅能按同一确认稿补核一次特殊服装证据。',409)
                    request=repair_request(source['request'],decode_response(source['raw'])[0])
                elif kind=='plan_catalog' and repair_source_id:
                    request=None  # Build from the retained receipt below.
                elif kind=='plan_catalog' and catalog_reconcile:
                    request=self.request_for(p,kind,eid,asset_ids,batch_episode_ids,segment_ids,catalog_reconcile=True)
                elif finalize_wardrobe:
                    request=self.request_for(p,kind,eid,asset_ids,batch_episode_ids,segment_ids,catalog_wardrobe_finalize=True)
                    if wardrobe_retry_id is not None:
                        from .catalog_wardrobe import STAGED_WIRE_VERSION
                        from .catalog_wardrobe_retry import apply_feedback, current_source, feedback, request_id as retry_request_id
                        flow_id=request_id.split(':',3)[1] if request_id.startswith('auto:') else None
                        retry_flow=(self.store.state['workbench'].get('auto_flows') or {}).get(flow_id) or {}
                        previous=self.store.state['jobs'].get(wardrobe_retry_id) or {}
                        action=request['payload']['catalog_sha256'][:24]
                        if (not current_source(retry_flow,p,previous,batch_episode_ids)
                                or request_id!=retry_request_id(retry_flow,STAGED_WIRE_VERSION,action,1)
                                or not self._reassembly_matches(previous)
                                or not (issues:=feedback(previous))):
                            raise FlowError('CATALOG_WARDROBE_RETRY_SCOPE','服装修复须沿用本轮原稿、目录与明确失败的回执。',409)
                        apply_feedback(request,previous,issues)
                        from .input_budget import input_cost
                        capacity=self._input_capacity()
                        if known_input(capacity) and input_cost(request,capacity)>input_budget(capacity):
                            raise FlowError('CATALOG_WARDROBE_CAPACITY','服装修复输入超过接口容量，已保留原回执，未发送。',422)
                elif catalog_scope_only:
                    request=self.request_for(p,kind,eid,asset_ids,batch_episode_ids,segment_ids,catalog_scope_only=True)
                elif kind=='video_prompts' and prepared_episode is not None:
                    request=self.request_for(request_project,kind,eid,segment_ids=segment_ids,prepared_episode=prepared_episode)
                else:request=self.request_for(request_project,kind,eid,asset_ids,batch_episode_ids,segment_ids)
            except FlowError: raise
            except Exception as e: raise FlowError('TECHNICAL_INPUT_MISSING','无法建立本次请求的技术引用：'+str(e),422)
            if kind=='plan_catalog' and body.get('require_prop_inventory') and not request.get('catalog_prop_review'):
                raise FlowError('PROP_SCOPE_CHANGED','道具核对准备期间目录已变化，未发送。',409)
            if kind=='plan_catalog' and catalog_scope_only and request_id.startswith('auto:') and ':catalog-batch-rerun:' in request_id:
                from .catalog_task_contract import rerun_feedback
                prior_job=self.store.state['jobs'].get(request_id.rsplit(':',1)[-1])
                request['catalog_full_batch_rerun']=True
                request['system']=(rerun_feedback(prior_job,project_id,batch_episode_ids,request['payload'])+
                    '本次完整重跑confirmed_sources指定的整批原稿。给出本批全部有效新增和范围增补。'
                    '同一既有地点和证据只交一次。\n'+request['system'])
            if kind=='plan_rel_batch':
                from .planning_batches import prior_relationship_issues
                prior_issues=prior_relationship_issues(self.store.connection,p['id'],p['draft']['confirmed_version'],batch_episode_ids)
                if prior_issues:
                    request['payload']['previous_episode_technical_issues']=prior_issues
                    request['system']+='\nprevious_episode_technical_issues只提示此前的技术错误。以本次段落和固定目录为准。列入relationship_scene_patch的集仅修指定场次并原样沿用场界；其余集返回完整场次。人物造型只能引用归属本人的LOOK或明确关联的固定成员群像LOOK。'
            if kind=='plan_rel_batch' and repair_source_id:
                previous_catalog=(source.get('request',{}).get('payload') or {}).get('catalog_sha256')
                current_catalog=(request.get('payload') or {}).get('catalog_sha256')
                if (source.get('status')!='FAILED' or source.get('stage')!='response_format'
                        or not set(batch_episode_ids).issubset(set(source.get('batch_episode_ids') or []))
                        or not previous_catalog or previous_catalog!=current_catalog):
                    raise FlowError('REPAIR_SOURCE_INVALID','场次重试来源、批次或固定目录已变化。',422)
                request['payload']['previous_format_error']=str(source.get('error') or '')[:1500]
                request['system']+='\n上一次格式问题见previous_format_error。只交付本次指定范围，保持场界和原稿覆盖。'
            if relationship_recheck:
                from .planning_followup import add_relationship_recheck
                try:add_relationship_recheck(request,p.get('planning_staging') or {},batch_episode_ids)
                except ValueError as exc:raise FlowError('RELATIONSHIP_RECHECK_INVALID',str(exc),422) from exc
            if catalog_reconcile and catalog_review_only:
                from .catalog_review import attach_review
                from .catalog_repair import _affected_sources
                from .text_rules import REPAIR_WARDROBE_RULE
                review=self.catalog_review_state(p)
                frozen=(p.get('planning_staging') or {}).get('frozen') or {}
                pending=[q for q in review.get('pending',[]) if set(q['episode_ids'])<=set(batch_episode_ids or [])]
                if not pending or not set(batch_episode_ids or [])<=set(frozen.get('source_versions',{})):
                    raise FlowError('CATALOG_REVIEW_INVALID','本批没有当前原稿的待核对目录项。',422)
                sources,_=_affected_sources(self.catalog_review_sources(p),pending)
                from .planning_batches import catalog_request
                request=catalog_request(sources,frozen['catalog'])
                request['system']=('只复核已列出的原稿疑点和现有目录。基于准确的原文编号给出当前范围内的结论，保持已锁定设计。'
                                   + REPAIR_WARDROBE_RULE)
                attach_review(request,frozen['catalog'],sources,review.get('decisions',[]))
                request['catalog_review_only']=True
                request['system']+='\n本次仅补coverage_questions涉及的目录缺项，保留已有正确身份和设计；无需修改的项只返回核对结论，不重复输出已有资产。'
            if catalog_reconcile and not catalog_review_only:
                staging=p.get('planning_staging') or {};frozen=staging.get('frozen') or {};versions=frozen.get('source_versions') or {}
                if not batch_episode_ids or not set(batch_episode_ids).issubset(versions):
                    raise FlowError('CATALOG_RECONCILE_INVALID','仅能复核当前已规划集数。',422)
                from .planning_batches import relationship_reconcile_hints
                hints=relationship_reconcile_hints(staging,batch_episode_ids)
                enrichment=staging.get('enrichment_request') or {}
                enrich_q=enrichment.get('kind')=='chibi' and set(enrichment.get('episode_ids',[]))==set(batch_episode_ids)
                if not hints and not enrich_q:raise FlowError('CATALOG_RECONCILE_INVALID','当前批次没有待复核关系。',422)
                if hints and not enrich_q:
                    from .catalog_gap_closure import targets as catalog_gap_targets, scoped_targets
                    try:pending=scoped_targets(catalog_gap_targets(staging,batch_episode_ids,remaining=True),body.get('catalog_gap_target_ids'))
                    except ValueError as exc:raise FlowError('CATALOG_GAP_CONTRACT',str(exc),422) from exc
                    scopes={(t['episode_id'],t['scene_id']) for t in pending.values()}
                    for row in hints:
                        narrowed_scenes=[scene for scene in row['source_linked_scenes']
                                         if (row['episode_id'],scene.get('scene_id')) in scopes]
                        if narrowed_scenes:
                            row['source_linked_scenes']=narrowed_scenes
                            row['scene_context_scope']='matched'
                    from .planning_followup import narrowed_catalog_sources
                    from .planning_batches import catalog_request
                    narrowed=narrowed_catalog_sources(request['payload']['confirmed_sources'],hints)
                    if narrowed:
                        request=catalog_request(narrowed,frozen['catalog'],p['draft'].get('analysis_materials',''))
                request['payload']['relationship_review_hints']=hints
                from .planning_followup import relationship_conflict_review
                conflicts=relationship_conflict_review(staging,batch_episode_ids)
                if conflicts:
                    request['payload']['existing_location_conflicts']=[
                        {'episode_id':row['episode_id'],'conflicts':row['conflicts']} for row in conflicts]
                from .missing_look import catalog_missing_look_requirements
                required_looks=catalog_missing_look_requirements(staging,batch_episode_ids)
                if required_looks:
                    request['payload']['required_look_bindings']=required_looks
                if enrich_q:
                    from .catalog_enrichment import INSTRUCTION
                    request['system']=INSTRUCTION+' 只交付本批补充的new_assets和existing_updates。'
                    request['payload']['catalog_enrichment']={'kind':'chibi','episode_ids':batch_episode_ids}
                from .planning_batches import prior_catalog_reconciliations
                prior_attempts=prior_catalog_reconciliations(self.store.connection,p['id'],p['draft']['confirmed_version'],batch_episode_ids)
                if prior_attempts:request['payload']['prior_catalog_reconciliations']=prior_attempts
                if not enrich_q:
                    from .catalog_gap_closure import attach as attach_catalog_gaps
                    try:
                        attach_catalog_gaps(request,staging,batch_episode_ids,body.get('catalog_gap_target_ids'))
                        from .continuous_text import POLICY as continuous_policy
                        if p.get('text_run_policy')==continuous_policy and costume_continuity is None:
                            from .gap_continuity import attach as attach_history
                            attach_history(request,p,self.catalog_review_sources)
                        if body.get('_focus_gap_scene') and costume_continuity is None:
                            from .gap_choices import attach as attach_choices
                            request['payload'].pop('prior_catalog_reconciliations',None)
                            attach_choices(request,staging)
                        retry_gap_id=body.get('catalog_gap_retry_of_job_id')
                        if retry_gap_id is not None:
                            previous=self.store.state['jobs'].get(retry_gap_id)
                            from .catalog_gap_closure import resolve_retry_id, MAX_BATCH_GAPS
                            old_rows=((previous or {}).get('request') or {}).get('payload',{}).get('gap_targets',[])
                            current_rows={t['gap_id']:t for t in request['payload']['gap_targets']}
                            stable_ids={t['gap_id']:resolve_retry_id(current_rows,t) for t in old_rows}
                            previous_targets=set(stable_ids.values())
                            current_targets={t['gap_id'] for t in request['payload']['gap_targets']}
                            if (not previous or previous.get('project_id')!=p['id'] or previous.get('kind')!='plan_catalog'
                                    or previous.get('status')!='FAILED' or previous.get('stage')!='response_format'
                                    or (previous_targets!=current_targets and not (len(previous_targets)>MAX_BATCH_GAPS
                                        and not previous['request'].get('catalog_gap_scene_policy') and current_targets<previous_targets))):
                                raise ValueError('目录补缺重试回执或缺项范围不一致。')
                            issues=(previous.get('catalog_validation') or {}).get('issues') or []
                            request['payload']['previous_batch_issues']=[
                                {k:(stable_ids.get(v,v) if k=='gap_id' else v) for k,v in item.items() if k in ('code','gap_id','episode_id','scene_id','kind','message')}
                                for item in issues if not item.get('gap_id') or stable_ids.get(item['gap_id'],item['gap_id']) in current_targets][:30] or [{'message':str(previous.get('error') or '')[:1600]}]
                            request['system']+='\nprevious_batch_issues是上一轮同批错误；逐项修正，再完整交付本批全部GAP键和必要增量，不重复旧错误。'
                        if costume_continuity is not None:
                            from .catalog_costume_continuity import attach as approve_costume_reference
                            approve_costume_reference(self,p,request,costume_continuity)
                    except ValueError as exc:raise FlowError('CATALOG_GAP_CONTRACT',str(exc),422) from exc
            if kind=='plan_catalog' and repair_source_id:
                from .catalog_repair import (CONTRACT as CATALOG_PATCH, build as build_catalog_patch,
                                             missing_look_number_collision, salvage_completed_patch)
                if source.get('status')!='FAILED' or source.get('stage')!='response_format' or not self._reassembly_matches(source):
                    raise FlowError('REPAIR_SOURCE_INVALID','目录回执未明确结束或输入已变化。',422)
                original=source.get('request',{})
                collision=missing_look_number_collision(source)
                validation=source.get('catalog_validation')
                if collision:
                    validation={'category':'coverage_gap','issues':original['payload']['technical_issues'],
                                'next_action':'targeted_repair'}
                candidate_is_decoded=original.get('catalog_patch_contract')==CATALOG_PATCH
                existing_catalog=(p.get('planning_staging') or {}).get('frozen',{}).get('catalog',p.get('assets',[]))
                try:
                    if original.get('catalog_visual_marker_repair') and source.get('marker_repaired_wire'):
                        candidate=source['marker_repaired_wire']
                        original=original['original_request']
                    elif candidate_is_decoded:
                        candidate=source.get('repair_candidate_raw')
                        if not candidate:
                            candidate=salvage_completed_patch(original,source.get('raw',''))
                        if candidate is None:
                            candidate=original['candidate_before_patch']
                        original=original['original_request']
                    else:
                        candidate=source.get('raw','')
                    from .catalog_reference_repair import build as build_reference_repair, is_reference_failure
                    from .catalog_visual_marker import build as build_marker_repair, is_failure as is_marker_failure
                    if is_reference_failure(source) or is_marker_failure(source):
                        if is_marker_failure(source):
                            request=build_marker_repair(original,candidate)
                        else:
                            request=build_reference_repair(original,candidate,candidate_is_decoded=candidate_is_decoded,
                                                           existing_catalog=existing_catalog)
                        cap = self._input_capacity()
                        if known_input(cap) and request_cost(request,cap)>input_budget(cap):
                            raise ValueError('目录定向修复请求超过当前接口输入容量，未发送。')
                    else:
                        request=build_catalog_patch(original,candidate,source.get('error'),
                                                    candidate_is_decoded=candidate_is_decoded,existing_catalog=existing_catalog,
                                                    validation=validation,
                                                    load_sources=lambda ids:self.catalog_review_sources(p,ids))
                        from .catalog_evidence import assert_repair_progress
                        if not (collision and (request.get('catalog_coverage_repair') or {}).get('new_look_ids')):
                            assert_repair_progress(source.get('request',{}),request)
                except (ValueError,KeyError,TypeError) as exc:raise FlowError('REPAIR_SCOPE_INVALID','目录回执无法用于补缺：'+str(exc),422)
                if targeted_catalog_repair and not (request.get('catalog_coverage_repair') or request.get('catalog_target_ids')
                                                    or request.get('catalog_reference_repair')
                                                    or request.get('catalog_visual_marker_repair')):
                    raise FlowError('REPAIR_SCOPE_INVALID','回执没有可安全定位的目录补缺项，请核对原回执。',422)
            if kind=='arrange' and repair_source_id:
                from .source_draft import SUPPORTED_CONTRACTS, PAIRED_CONTRACTS, AUDITED_CONTRACT, lines, retained_spans, valid_prefix, continuation_references, pack, source_episode_boundaries
                from .text_stage_schema import arrange_format
                source_contract=source.get('request',{}).get('payload',{}).get('source_contract')
                if source.get('status')!='FAILED' or not text_tasks.recoverable_receipt(source) or source_contract not in SUPPORTED_CONTRACTS:
                    raise FlowError('REPAIR_SOURCE_INVALID','只能补齐已明确结束的原文范围格式失败任务。',422)
                if source.get('input_snapshot',{}).get('source')!=p.get('source') or source.get('input_snapshot',{}).get('draft')!=p.get('draft'):
                    raise FlowError('INPUT_CHANGED','原稿或制作稿已修改，原回执保留。',409)
                spans=source.get('request',{}).get('source_span_prefix',[])
                if not source.get('draft_missing_dialogue_manifest'):
                    spans=spans+retained_spans(source.get('raw',''))
                prefix,cursor=valid_prefix(p['source']['text'],spans,contract=source_contract,language=p['source'].get('dialogue_language'));units=lines(p['source']['text'])
                cross_start=source.get('draft_cross_batch_start')
                if cross_start:
                    lookup={row['id']:i for i,row in enumerate(units)};target=lookup.get(cross_start)
                    if target is None or target>=cursor:raise FlowError('REPAIR_SCOPE_INVALID','跨批对白复核范围无效。',422)
                    kept=[];start=0
                    for span in prefix:
                        stop=lookup[span['source_end_id']]
                        if start<=target<=stop:break
                        kept.append(span);start=stop+1
                    prefix=kept;cursor=start
                end_id=source.get('request',{}).get('source_batch_end_id') or units[-1]['id']
                end_index=next((i+1 for i,row in enumerate(units) if row['id']==end_id),0)
                if not end_index or cursor>=end_index:raise FlowError('REPAIR_SCOPE_INVALID','本批原文范围已完整，需处理其他格式问题。',422)
                request['source_span_prefix']=prefix
                request['system']+='\n这是原任务的缺项补齐。source_lines仅含尚未确定范围的原文，首个范围从其中第一行开始；prior_context仅供理解，不返回或重分类。'
                if source.get('draft_missing_dialogue_manifest'):
                    request['system']+='\n上次覆盖了行号范围，但把本批全部对白引用留空。逐场登记实际发声的对白，只有确实无对白的范围才返回空的 dialogue_refs。'
                repair_schema=lambda payload:arrange_format(paired=source_contract in PAIRED_CONTRACTS,
                    audited=source_contract==AUDITED_CONTRACT,cross_batch=bool(payload.get('prior_unpaired_dialogue')))
                if source_contract==AUDITED_CONTRACT:
                    capacity = self._input_capacity()
                    try:safe_batch,prior=pack(units,cursor,request['system'],p['source']['filename'],capacity,contract=source_contract,prefix=prefix,schema_factory=repair_schema)
                    except ValueError as exc:raise FlowError('REPAIR_INPUT_CAPACITY',str(exc),422) from exc
                    end_index=min(end_index,cursor+len(safe_batch))
                    request['payload']['prior_context']=prior
                else:request['payload']['prior_context']=units[max(0,cursor-8):cursor]
                request['source_batch_end_id']=units[end_index-1]['id']
                request['payload']['source_lines']=units[cursor:end_index]
                request['payload']['source_episode_boundaries']=source_episode_boundaries(request['payload']['source_lines'])
                if source_contract==AUDITED_CONTRACT:
                    request['payload'].pop('prior_dialogue_refs',None);request['payload'].pop('prior_alternate_refs',None);request['payload'].pop('prior_unpaired_dialogue',None)
                    request['payload'].update(continuation_references(prefix,request['payload']['source_lines'],units))
                request['response_format']=repair_schema(request['payload'])
                if cross_start:
                    pairs=source.get('draft_cross_batch_pairs') or []
                    allowed=sorted({item for pair in pairs for item in pair})
                    if not allowed:raise FlowError('REPAIR_SCOPE_INVALID','跨批对白复核缺少原文编号。',422)
                    request['controlled_base_spans']=copy.deepcopy(spans)
                    request['controlled_allowed_ids']=allowed
                    request['payload']['controlled_allowed_ids']=allowed
                    request['system']+='\n本次只修正controlled_allowed_ids列出的跨批对白及其对应关系。其他原文行的分类、集标题和既有引用均须保持不变。'
            preflight_cast = request.get('preflight_scene_cast', []) if kind=='storyboard' else []
            if kind=='storyboard' and repair_source_id:
                from .storyboard_repair import bounded_repair, build, rebase_candidate, retained_candidate, repeated_scene_cast_conflict, same_repair_scope
                original,candidate=retained_candidate(source)
                try:
                    candidate,truncated=rebase_candidate(original,candidate,request,with_truncation=True)
                    request=build(request,candidate,tail_only=tail_only,bounded=True,truncated=truncated)
                except (ValueError,KeyError,TypeError) as exc:raise FlowError('REPAIR_SCOPE_INVALID','无法确定分镜返修范围：'+str(exc),422)
                if restricted_suffix and not request.get('append_only'):
                    raise FlowError('REPAIR_SCOPE_INVALID','不能证明现有前段连续，未提交分镜请求。',422)
                if bounded_storyboard and not bounded_repair(request):
                    raise FlowError('REPAIR_SCOPE_INVALID','未能定位仅需要返修的片段，本次未入队；保留原回执。',422)
                from .storyboard_locked_pacing import explain_count_failure
                explain_count_failure(source,request)
                conflict = repeated_scene_cast_conflict(source.get('request', {}), request)
                if conflict:
                    raise FlowError('REPAIR_CAST_UNRESOLVED', conflict, 422)
                if not retry_zero_body and (bounded_storyboard or request_id.startswith('auto:')) and same_repair_scope(source.get('request', {}), request):
                    raise FlowError('REPAIR_SCOPE_INVALID','上一轮返修未缩小同一组问题；原分镜回执已保留。',422)
                from .storyboard_expansion import PLAN_CONTRACT
                request['plan_contract']=PLAN_CONTRACT
            if kind=='video_prompts' and repair_source_id:
                expansion.add_repair_feedback(request, source, request_project)
            from . import response_repair
            if kind=='plan_props' and repair_source_id:
                if not response_repair.repairable(source) or not self._reassembly_matches(source):
                    raise FlowError('REPAIR_SOURCE_INVALID','道具选择回执或输入已变化。',422)
                try:request=response_repair.prop_reason_request(source)
                except (AttributeError,ValueError,TypeError,KeyError) as exc:
                    raise FlowError('REPAIR_SCOPE_INVALID',str(exc),422) from exc
            # Explicit storyboard continuation is a new bounded chain. The
            # coordinator records the exact terminal receipt in the same project
            # transaction, and the unchanged-scope check above still applies.
            flow_id=request_id.split(':',3)[1] if request_id.startswith('auto:') else None
            flow=(self.store.state['workbench'].get('auto_flows') or {}).get(flow_id) or {}
            reopened_storyboard=(kind=='storyboard' and repair_source_id
                and request_id.startswith(f'auto:{flow_id}:storyboard:')
                and flow.get('project_id')==project_id and flow.get('status')=='ACTIVE'
                and (flow.get('auto_storyboard_reopened_sources') or {}).get(body.get('episode_id'))==repair_source_id
                and source.get('status')=='FAILED' and bool(source.get('raw')))
            automatic_format_repair = (repair_source_id and kind in response_repair.KINDS and not reopened_storyboard
                and source.get('stage')=='response_format' and request_id.startswith(('response-repair:', 'auto:'))
                and (request_id.startswith('response-repair:') or source.get('response_repair_policy')==response_repair.POLICY))
            if automatic_format_repair:
                if not response_repair.repairable(source) or source.get('response_repair_job_id'):
                    raise FlowError('REPAIR_SCOPE_INVALID','原回执已处理或返修次数已用完。',422)
                response_repair.check_request(source,request,body)
            profile=self.provider.profile()
            expected_mode=body.get('expected_provider_mode')
            if expected_mode is not None and (expected_mode not in ('fixture','real') or profile.get('mode')!=expected_mode):
                raise FlowError('EXECUTION_MODE_CHANGED','执行模式已变化，本次未入队、未发送；请刷新后核对。',409)
            provider_identity={k:profile[k] for k in ('mode','profile_id','model','endpoint','configuration_sha256','config_revision') if k in profile}
            compare_identity=getattr(self.provider,'matches_frozen_identity',lambda frozen,current:frozen==current)
            if automatic_format_repair and not compare_identity(source.get('provider_identity'),provider_identity):
                raise FlowError('EXECUTION_MODE_CHANGED','原任务接口配置已变化，请核对后继续；原回执保留。',409)
            if restriction_source and restriction_source.get('provider_identity') and not compare_identity(restriction_source['provider_identity'],provider_identity):
                raise FlowError('EXECUTION_MODE_CHANGED','原任务的接口配置已变化，请核对后继续；原回执保留。',409)
            if repair_source_id and provider_identity.get('mode')=='real' and source.get('provider_identity') and not compare_identity(source['provider_identity'],provider_identity):
                raise FlowError('EXECUTION_MODE_CHANGED','原任务接口配置已变化，请核对后继续；原回执保留。',409)
            if active and any(not compare_identity(j.get('provider_identity'),provider_identity) for j in active):
                raise FlowError('EXECUTION_MODE_CHANGED','已有分镜任务的接口配置不同，请等待当前任务完成。',409)
            if kind in ('plan_catalog','plan') and request.get('system'):
                from .uniform_visual_rules import scoped_design_rules
                request['system']=scoped_design_rules(p, request['system'])
            if kind in ('storyboard','video_prompts') and request.get('system'):
                from .restricted_rewrite import DIRECTION_RULE, PROMPT_RULE
                request['system']+='\n'+(DIRECTION_RULE if kind=='storyboard' else PROMPT_RULE)
            isolated_catalog_rules=kind=='plan_catalog' and (finalize_wardrobe or effective_reconcile or repair_source_id or request.get('catalog_prop_review'))
            skill=self._skill_loader(kind) if self._skill_loader and not isolated_catalog_rules and kind not in ('restricted_rewrite','source_polish') else {'stage':kind,'id':'builtin','content':'','sha256':native.digest(request['system']),'builtin':True}
            if skill.get('content') and not skill.get('builtin'):request['system']+='\n用户选择的附加Skill（不替代固定输出协议）：\n'+skill['content']
            request['_provider_identity']=copy.deepcopy(provider_identity)
            if kind in ('plan_catalog','storyboard','video_prompts') and request_id.startswith('auto:'):
                from . import continuous_text, catalog_sparse
                flow_id=request_id.split(':',2)[1]
                current_flow=self.store.state['workbench'].get('auto_flows',{}).get(flow_id,{})
                if continuous_text.enabled(current_flow) and current_flow.get('project_id')==p['id']:
                    if (kind=='plan_catalog' and
                            (request.get('response_format') or {}).get('json_schema',{}).get('name') in catalog_sparse.FORMATS):
                        request[catalog_sparse.KEY]=True
                    # Compile provider output contracts only for director calls.
                    # Local offline fixtures already yield the native saved format.
                    if provider_identity.get('mode')=='real' and not (repair_source_id or restriction_source):
                        if catalog_reconcile and request.get('catalog_gap_contract'):
                            from .gap_choices import retain
                            retain(request,p['planning_staging'])
                        continuous_text.compile_delivery(kind,request)
            if 'transport_output_limit' in profile:
                request.setdefault('_transport_options',{})['frozen_output_limit']=copy.deepcopy(profile['transport_output_limit'])
            self.store.checkpoint(p,'manual_job:'+kind)
            j={'id':fresh_id('JOB'),'project_id':project_id,'kind':kind,'episode_id':eid,'asset_ids':asset_ids,'batch_episode_ids':batch_episode_ids,'segment_ids':segment_ids,'requested_segment_ids':requested_segment_ids,'request_id':request_id,
                'status':'QUEUED','started_at':None,'finished_at':None,'usage':{},'error':None,'stage':'queued','raw_available':False,
                'created_at':now(),'base_version':p['version'],'dispatch_count':0,'published':False,'request':request,'input_snapshot':(language_run.snapshot(p,request) if localize else expansion.receipt_snapshot(request_project,eid) if kind=='video_prompts' else copy_data(request_project)),'provider_identity':provider_identity,'skill_snapshot':copy.deepcopy(skill)}
            if kind in ('storyboard','video_prompts'):
                from .text_provider_state import EPISODE_RULES
                j['episode_input_rules']=EPISODE_RULES
            if kind=='dialogue_repair':j['repair_source_scope']=native.digest(request.get('repair_allowed_ids') or [])
            if repair_source_id is not None:j['auto_repair_of_job_id']=repair_source_id
            if wardrobe_retry_id is not None:j['catalog_wardrobe_retry_of_job_id']=wardrobe_retry_id
            if kind in response_repair.KINDS and (automatic_format_repair or
                    (not repair_source_id and not restriction_source_id and not restore_dialogue
                     and not body.get('catalog_gap_retry_of_job_id') and not request_id.startswith('service-retry:'))):
                j['response_repair_policy']=response_repair.POLICY
            if automatic_format_repair:
                j.update(response_repair_attempt=source.get('response_repair_attempt',0)+1,
                         response_repair_of_job_id=source['id'],
                         response_repair_reason=source['response_format_validation']['message'])
                source['response_repair_job_id']=j['id']
                if kind=='storyboard':
                    j['require_bounded_storyboard_repair']=True
                    request['require_bounded_storyboard_repair']=True
            if targeted_catalog_repair:j['require_targeted_catalog_repair']=True
            if retry_zero_body:j['retry_zero_body_scope']=True
            if restriction_source_id is not None:j['restriction_source_job_id']=restriction_source_id
            if restriction_basis is not None:j['restriction_basis_job_id']=restriction_basis['id']
            if effective_reconcile:j['catalog_reconcile']=True
            if catalog_scope_only:j['catalog_scope_only']=True
            if effective_catalog_review:j['catalog_review_only']=True
            if relationship_recheck:j['relationship_recheck']=True
            if kind=='video_prompts':
                issued=expansion.request_contexts(request, request_project)
                j['expansion_input_sha256']={sid:expansion.context_fingerprint(issued[sid]) for sid in segment_ids}
                if supplement_expansion:
                    j['dialogue_supplement_expansion']=True
            if kind in ('storyboard','restricted_rewrite'):
                j['storyboard_input_sha256']=self.storyboard_input_fingerprint(p)
                j['storyboard_target_sha256']=native.digest(p.get('storyboards',{}).get(eid))
                j['storyboard_effective_sha256']=native.digest((p.get('restricted_effective_episodes') or {}).get(eid))
            if kind=='storyboard':
                if restore_storyboard:
                    j['dialogue_supplement_rerun'] = restore_marker
                if preflight_cast:
                    j['artifacts'] = {'scene_cast_additions':preflight_cast}
                    self._commit_storyboard_cast(p, j)
                    if not j['artifacts'].get('scene_cast_additions_applied'):
                        raise FlowError('INPUT_CHANGED','原稿补齐的场次名单已经变化。',409)
                    # Replaying the same failed receipt is still safe after this
                    # exact source-backed cast addition.
                    j['base_version'] = p['version']
                    j['preflight_scene_cast'] = preflight_cast
            if storyboard_after:
                j['storyboard_after_translation'] = storyboard_after
            self.store.state['jobs'][j['id']]=j;self.store.state['requests'][identity]=j['id'];self.store.save()
            detail=({'id':p['id'],'version':p['version']} if body.get('_compact_result') is True else
                    self._detail_from_db(p) if getattr(self.store.lock.local,'project_scope',None)==project_id else self._detail(p))
            response={'job':self._public_job(j),'project':detail}
            return response

    def finish_job(self,job_id,owner_id,result=None,error=None):
        if not getattr(self.store.lock.local,'depth',0):
            with self.store.read_context():
                row=self.store.connection.execute('SELECT project_id FROM jobs WHERE id=?',(job_id,)).fetchone()
                pid=row['project_id'] if row else None
            if not pid:raise FlowError('NOT_FOUND','任务不存在。',404)
            with self.store.project_write(pid):
                self.store.load_scoped_jobs(project_id=pid,ids=[job_id])
                job=self.store.state['jobs'].get(job_id)
                if not job:raise FlowError('NOT_FOUND','任务不存在。',404)
                refs=[job.get(k) for k in ('source_job_id','restriction_source_job_id','auto_repair_of_job_id')]
                self.store.load_scoped_jobs(project_id=pid,ids=[x for x in refs if isinstance(x,str)])
                return self.finish_job(job_id,owner_id,result,error)
        with self.store.lock:
            j=self.store.state['jobs'][job_id];p=self.store.project(j['project_id'])
            if j['status']!='RUNNING' or j.get('owner_id')!=owner_id:raise FlowError('WORKER_OWNERSHIP_LOST','后台身份不符。',409)
            from . import text_atomic
            strict_batch=text_atomic.owns(self.store.state.get('workbench',{}),j)
            if strict_batch:
                j['batch_policy']=text_atomic.POLICY
                from .continuous_text import enabled, POLICY as RUN_POLICY
                if any(enabled(flow) and flow['project_id']==j['project_id'] and
                       (flow.get('job_id')==j['id'] or j['id'] in flow.get('job_ids',()))
                       for flow in self.store.state['workbench'].get('auto_flows',{}).values()):
                    j['run_policy']=RUN_POLICY
            if error:
                evidence=self.store.journal_snapshot(job_id)
                from .storyboard_binding_codec import restore
                evidence['raw']=restore(j.get('request') or {},evidence['raw'])
                j.update(status='NEEDS_USER_ACTION' if getattr(error,'needs_action',False) else 'UNKNOWN' if error.unknown else 'FAILED',error=str(error),raw=redact(error.raw or evidence['raw']),usage=redact(error.usage or evidence['usage']),artifacts={**redact(error.artifacts),'transport_raw':evidence['wire']})
                j['stage']='unknown' if error.unknown else 'failed_before_dispatch' if not j.get('physical_dispatch_count') else 'failed'
                if (not strict_batch and j['kind']=='video_prompts' and j['status']=='UNKNOWN' and j.get('raw')
                        and (j.get('artifacts',{}).get('diagnostic') or {}).get('category')=='incomplete_stream'):
                    self._recover_video_stream_prefix(p,j)
            else:
                result=redact(result);j.update(raw=result.get('raw',''),usage=result.get('usage',{}),artifacts=result.get('artifacts',{}))
                try:
                    from . import receipt_delta,scheduled_shots,keyed_prompts,text_delivery_pages as pages
                    if pages.KEY in j['request'] and not pages.receive(j):
                        j.update(status='SUCCEEDED',published=False,stage=pages.STAGED,finished_at=now(),
                                 raw_available=True,lease_until=None)
                        self.store.save()
                        return
                    from . import gap_choices
                    if ((gap_choices.KEY in j['request'] or gap_choices.HELD in j['request'])
                            and j['artifacts'].get('provider')!='local_verified_gaps'
                            and (j.get('provider_identity') or {}).get('mode')=='real'):
                        field='scene_choices_raw' if gap_choices.KEY in j['request'] else 'scene_remaining_raw'
                        j['artifacts'][field]=j['raw']
                        j['raw']=gap_choices.assemble(j['request'],j['raw'])
                    for codec,field in ((receipt_delta,'receipt_changes_raw'),(scheduled_shots,'scheduled_shots_raw'),
                                        (keyed_prompts,'keyed_prompts_raw')):
                        if codec.KEY in j['request']:
                            j['artifacts'][field]=j['raw']
                            j['raw']=codec.assemble(j['request'],j['raw'])
                            break
                    if j['kind']=='storyboard':
                        try:
                            parsed=self._parse_result(j,j['raw'],allow_cast_addition=True)
                        finally:
                            if not strict_batch:self._commit_storyboard_cast(p,j)
                    else:
                        partial_relationship=(not strict_batch and j['kind']=='plan_rel_batch' and bool(j['request'].get('relationship_scene_patch')))
                        parsed=self._parse_result(j,j['raw'],allow_partial_prompts=partial_relationship)
                    j['technical']=parsed
                    if j.get('storyboard_after_translation'):
                        from .storyboard_language import current as translation_current
                        current = translation_current(p, j['episode_id'], j['input_snapshot']['_storyboard_dialogue_translation'])
                    else:
                        current=(True if j['kind']=='video_prompts' else
                                 asset_library.prompt_batch_compatible(p,j) if j['kind']=='asset_prompts' else
                                 self._storyboard_publishable(p,j) if j['kind'] in ('storyboard','restricted_rewrite') else
                                 p['version']==j['base_version'])
                    if not current:
                        message=('结果已返回，但本批资产设计、原稿、视觉风格或目标提示词已有修改，未覆盖当前内容。原回执已保留。'
                                 if j['kind']=='asset_prompts' else
                                 '结果已返回，但因项目内容变化未应用。请先核对修改范围和已有回执，再决定是否重新生成。')
                        j.update(status='SUCCEEDED',stage='retained_historical',error=message)
                    else:
                        if strict_batch or j['kind'] in ('plan_catalog','plan_rel_batch'):
                            candidate=copy_data(p)
                            self._publish(candidate,j,parsed)
                            if strict_batch:
                                text_atomic.require_complete(j,parsed)
                                if j['kind']=='storyboard':
                                    self._commit_storyboard_cast(p,j)
                                    candidate['relationships']=p['relationships']
                                    if 'storyboard_cast_revisions' in p:
                                        candidate['storyboard_cast_revisions']=p['storyboard_cast_revisions']
                            self.store.checkpoint(p,'job_result:'+j['kind']);candidate['version']=p['version'];p.clear();p.update(candidate)
                        else:
                            self.store.checkpoint(p,'job_result:'+j['kind']);self._publish(p,j,parsed)
                        partial_plan = ((j['kind']=='plan' and not parsed.get('validation',{}).get('ready',True))
                                        or bool(j.get('unresolved_validation'))
                                        or bool(j.get('catalog_coverage',{}).get('pending_count'))
                                        or bool(parsed.get('relationship_coverage',{}).get('missing_episode_ids'))
                                        or bool(j.get('evidence_coverage',{}).get('missing_asset_ids')))
                        if partial_plan and j['kind']=='plan':
                            j['unresolved_validation']=[{**copy.deepcopy(issue),'source_batch_job_id':j['id'],'batch_scope':'current','batch_scope_label':'当前批次'} for issue in parsed['validation']['issues']]
                        j.update(status='SUCCEEDED',published=True,stage=('draft_staged' if j.get('draft_coverage') and not j['draft_coverage'].get('complete') else 'planning_partial' if partial_plan else 'expansion_partial' if j['kind']=='video_prompts' and not j.get('expansion_coverage',{}).get('complete') else 'planning_staged' if j['kind'] in ('plan_catalog','plan_rel_batch') and p.get('planning_staging') else 'completed'))
                        if j['kind']=='video_prompts':
                            from .storyboard_expansion import public_stage
                            j['stage']=public_stage(j)
                            coverage=j.get('expansion_coverage',{})
                            if coverage.get('stale_segment_ids') and not coverage.get('applied_segment_ids'):
                                j.update(published=False,stage='retained_historical',error='结果已返回，但因分镜内容变化未应用。原回执已保留，请核对当前分镜。')
                            elif coverage.get('stale_segment_ids'):
                                j.update(error='部分结果已应用；其余结果因分镜内容变化未应用，原回执已保留。')
                except Exception as e:
                    if strict_batch:
                        j.pop('technical',None)
                        if j.get('expansion_coverage'):
                            j['expansion_coverage'].update(applied_segment_ids=[],complete=False)
                    from .restricted_rewrite import ExplicitContentRestriction
                    if isinstance(e,ExplicitContentRestriction):
                        j.setdefault('artifacts',{}).setdefault('diagnostic',{})['category']='content_restriction'
                        j.update(status='FAILED',stage='failed',error='模型表示不能按原文处理，原始回执已保留。')
                    else:
                        j.update(status='FAILED',stage='response_format',error='响应技术格式不完整，原始输出已保留：'+str(e))
                        if j.get('request',{}).get('catalog_wardrobe_finalize'):
                            from .catalog_wardrobe_retry import record_failure
                            j['wardrobe_validation_issues']=record_failure(j,e)
                        from .response_repair import register
                        register(self.store.state['workbench'],j,e)
                        if j['kind']=='plan_catalog' and j.get('request',{}).get('catalog_task_contract'):
                            from .catalog_task_contract import failure_details,failure_message
                            from .catalog_response_candidates import CatalogCandidateReview
                            if isinstance(e,CatalogCandidateReview):
                                j['catalog_candidate_review']=e.review
                            j['catalog_validation']=failure_details(e)
                            j['error']=failure_message(j['catalog_validation'])+'；原回执已保留。'
            j.update(finished_at=now(),raw_available=bool(j.get('raw')),lease_until=None)
            if error and not j['kind'].startswith('media_'):
                from .text_provider_state import hold
                for flow in self.store.state['workbench'].get('auto_flows',{}).values():
                    hold(flow,p,j)
            if j.get('storyboard_after_translation') and j.get('published'):
                try:
                    continuation = {**j['storyboard_after_translation'], 'expected_version':p['version'], '_compact_result':True}
                    if j['draft_coverage'].get('awaiting_translation'):
                        state=p['storyboard_dialogue_staging'][j['episode_id']]
                        token=native.digest([state['basis_sha256'],sorted(state['completed'])])[:24]
                        successor=self.start_job(p['id'],{'kind':'dialogue_translate','episode_id':j['episode_id'],
                            'request_id':'episode-translate:'+j['episode_id']+':'+token,'expected_version':p['version'],
                            '_compact_result':True},episode_translation=state,storyboard_after=j['storyboard_after_translation'])['job']
                    else:
                        successor = self.start_job(p['id'], continuation)['job']
                    if successor['id'] != j['id']:
                        j['storyboard_successor_job_id'] = successor['id']
                except FlowError as exc:
                    j['error'] = '本集对白已补译，分镜接续未入队：'+str(exc)
            review=(p.get('draft_staging') or {}).get('independent_review')
            flows=self.store.state.get('workbench',{}).get('auto_flows',{}).values()
            has_flow=any(f.get('project_id')==p['id'] and (f.get('status') in ('ACTIVE','REVIEW')
                         or (f.get('status')=='PAUSED' and f.get('job_id')==j['id'])) for f in flows)
            if (j.get('kind')=='arrange' and j.get('request',{}).get('bilingual_selection_only')
                    and j.get('stage')=='draft_staged' and not has_flow):
                try:
                    self.start_job(p['id'],{'kind':'arrange','expected_version':p['version'],
                        'request_id':'bilingual-arrange:'+str(p['version']), '_compact_result':True})
                except FlowError as exc:
                    j['error']='双语筛选下一批尚未排队：'+str(exc)
            if j.get('kind')=='source_polish' and not has_flow:
                retryable_polish=(j.get('status')=='FAILED' and j.get('stage')=='response_format' and p['version']==j['base_version']
                                  and (j.get('input_snapshot') or {}).get('source')==p.get('source'))
                count=p.get('polish_format_retries',0)
                if (j.get('status')=='SUCCEEDED' and j.get('published') and j.get('stage')!='retained_historical') or (retryable_polish and count<2):
                    if retryable_polish:p['polish_format_retries']=count+1
                    else:p.pop('polish_format_retries',None)
                    pending=p.get('polish_staging') or {}
                    kind='source_polish' if pending else 'arrange'
                    token=native.digest([p['source']['text'],pending.get('cursor',0),p.get('polish_format_retries',0)])[:24]
                    try:self.start_job(p['id'],{'kind':kind,'expected_version':p['version'],'request_id':'standalone-polish:'+kind+':'+token,'_compact_result':True})
                    except FlowError as exc:j['error']='原稿润色后续任务尚未排队：'+str(exc)
            retryable=(j.get('kind') in ('dialogue_review','dialogue_repair') and j.get('status')=='FAILED'
                       and j.get('stage')=='response_format' and p['version']==j['base_version']
                       and (j.get('input_snapshot') or {}).get('source')==p.get('source'))
            if review and j.get('kind')=='dialogue_repair' and p['version']==j['base_version'] and (j.get('input_snapshot') or {}).get('source')==p.get('source'):
                review.pop('repair_scope_feedback',None)
                if retryable and j.get('raw'):
                    try:
                        from .response_json import decode_response
                        from .source_review import sparse_scope_diagnostic,visible_repair_ids,stage_repair_continuation
                        stage_repair_continuation(review,p['source'],j)
                        failed,_=decode_response(j['raw'])
                        diagnostic=sparse_scope_diagnostic(failed,j['request'])
                        if diagnostic:
                            review['repair_scope_feedback']={'allowed_ids':j['request'].get('repair_allowed_ids'),'diagnostic':diagnostic,'candidate_sha':native.digest(review['candidate']['source_span_prefix']),'source_sha':native.digest(p['source'])}
                            visible=visible_repair_ids(j['request'])
                            allowed=set(j['request'].get('repair_allowed_ids') or [])
                            clues=review.setdefault('context_verification_ids',[])
                            for patch in failed.get('patches',[]):
                                sid=patch.get('source_line_id') if isinstance(patch,dict) else None
                                if isinstance(patch,dict) and patch.get('unchanged') is not True and isinstance(sid,str) and sid in visible-allowed and sid not in clues:clues.append(sid)
                    except (ValueError,TypeError,KeyError):pass
            review_length_cut=(review and j.get('kind')=='dialogue_review' and j.get('status')=='FAILED'
                and ((j.get('artifacts',{}).get('diagnostic') or {}).get('category')=='output_truncated'
                     or '上游输出被截断：length' in str(j.get('error',''))))
            if review_length_cut:
                width=len(j.get('request',{}).get('payload',{}).get('review_line_ids') or []) or j.get('request',{}).get('review_end_index',0)-review.get('cursor',0)
                if width>1 and p['version']==j['base_version'] and (j.get('input_snapshot') or {}).get('source')==p.get('source'):review['batch_limit']=max(1,width//2);retryable=True
            retry_count=(review or {}).get('standalone_format_retries',0)
            if review and not has_flow and ((j.get('status')=='SUCCEEDED' and j.get('published') and j.get('stage')!='retained_historical') or (retryable and retry_count<2)) and j.get('kind') in ('arrange','dialogue_review','dialogue_repair'):
                from .source_draft import lines
                if retryable:retry_count+=1;review['standalone_format_retries']=retry_count
                else:retry_count=0;review.pop('standalone_format_retries',None)
                kind='dialogue_repair' if review.get('issues') and review.get('cursor')==len(lines(p['source']['text'])) else 'dialogue_review'
                token=native.digest([review.get('cursor'),review.get('issues'),review.get('repair_round'),review.get('batch_limit'),review.get('candidate',{}).get('source_span_prefix')])[:20]
                try:
                    self.start_job(p['id'],{'kind':kind,'expected_version':p['version'],
                        'request_id':'standalone-review:'+token+':r'+str(retry_count),'_compact_result':True})
                except FlowError as exc:
                    j['error']='独立对白复核尚未排队：'+str(exc)
            translation=(p.get('draft_staging') or {}).get('translation')
            if translation and not has_flow and j.get('status')=='SUCCEEDED' and j.get('published') and j.get('stage')!='retained_historical' and j.get('kind') in ('arrange','dialogue_review','dialogue_repair','dialogue_translate'):
                token=native.digest([translation['basis_sha256'],sorted(translation['completed'])])[:24]
                try:self.start_job(p['id'],{'kind':'dialogue_translate','expected_version':p['version'],'request_id':'standalone-translate:'+token,'_compact_result':True})
                except FlowError as exc:j['error']='目标语言对白翻译尚未排队：'+str(exc)
            self.store.save()

    def _recover_video_stream_prefix(self,p,j):
        from .storyboard_expansion import parse_incomplete_stream, expansion_matches, plan_current, validation_payload
        if (j.get('kind')!='video_prompts' or j.get('status')!='UNKNOWN' or not j.get('raw')
                or (j.get('artifacts',{}).get('diagnostic') or {}).get('category')!='incomplete_stream'):
            return []
        try:
            request=j.get('request') or {}
            parsed=parse_incomplete_stream(j['raw'],j['episode_id'],j['segment_ids'],j['input_snapshot'],
                                           response_contract=request.get('response_contract'),request=request)
            if not plan_current(p,j['episode_id']):return []
            payload=validation_payload(p,j['episode_id'])
            parsed['segments']={sid:row for sid,row in parsed['segments'].items()
                if not expansion_matches(p,j['episode_id'],sid,payload)}
            if not parsed['segments']:return []
            self.store.checkpoint(p,'partial_stream:'+j['id'])
            self._publish(p,j,parsed)
            j['expansion_coverage']['complete']=False
            j['expansion_coverage']['stream_incomplete']=True
            return j['expansion_coverage']['applied_segment_ids']
        except (ValueError,KeyError,TypeError):
            return []

    def _parse_result(self,j,raw,allow_legacy_catalog=False,allow_partial_prompts=False,*,allow_cast_addition=False,catalog_selection=None,rebalance_cuts=True):
        from .response_json import CONFLICTING_ROOTS, decode_response, response_prologue
        try:
            if j['kind']=='storyboard' and (j.get('request') or {}).get('patch_contract'):
                from .storyboard_locked_pacing import decode_reply
                obj,repeated_roots=decode_reply(raw,j['request'])
                if repeated_roots>1:
                    # The persisted job retains the entire receipt. Pass one
                    # verified wire object to the normal merge and save path.
                    raw=json.dumps(obj,ensure_ascii=False,separators=(',',':'))
            else:
                obj, repeated_roots = decode_response(raw)
            if prefix:=response_prologue(raw):
                j.setdefault('artifacts',{})['response_json_prologue']={'characters':len(prefix),'raw_preserved':True}
        except ValueError as exc:
            from .catalog_response_candidates import resolve, supported
            if str(exc)!=CONFLICTING_ROOTS or not supported(j):
                raise
            return resolve(raw, lambda candidate: self._parse_result({**j,'artifacts':copy.deepcopy(j.get('artifacts') or {})},candidate,allow_legacy_catalog,
                allow_partial_prompts,allow_cast_addition=allow_cast_addition), catalog_selection)
        if catalog_selection is not None:
            raise ValueError('该回执无需选择候选目录。')
        return self._parse_decoded_result(j,raw,obj,repeated_roots,allow_legacy_catalog,allow_partial_prompts,
                                         allow_cast_addition=allow_cast_addition,rebalance_cuts=rebalance_cuts)

    def _parse_decoded_result(self,j,raw,obj,repeated_roots,allow_legacy_catalog=False,allow_partial_prompts=False,*,allow_cast_addition=False,rebalance_cuts=True):
        if j['kind'] in ('storyboard','video_prompts'):
            from .restricted_rewrite import explicit_response_restriction,ExplicitContentRestriction
            if explicit_response_restriction(obj):raise ExplicitContentRestriction('模型明确表示无法按原文处理。')
        stage = text_tasks.handler(j['kind'])
        if stage == 'draft':
            from .flow_draft import parse
            return parse(self, j, obj)
        if stage == 'plan':
            from .flow_planning import parse
            return parse(self, j, obj, repeated_roots, allow_legacy_catalog, allow_partial_prompts)
        if stage == 'storyboard':
            from .flow_storyboard import parse
            return parse(self, j, raw, obj, allow_cast_addition, rebalance_cuts)
        if stage in ('asset_prompts','video_prompts'):
            from .flow_prompts import parse
            return parse(j, obj, allow_partial_prompts)
        raise FlowError('INVALID_KIND','无法确定文本回执所属阶段。',422)

    def _validation_view(self, job, assets, relationships):
        """Validation is read-only. Publication still works on a separate candidate."""
        candidate = {**job['input_snapshot'], 'assets': assets, 'relationships': relationships}
        candidate['relationship_binding'] = self._binding(candidate)
        return candidate

    def _reference_check(self,obj,j,*,rebalance_cuts=False):
        payload=j['request']['payload']
        from .storyboard_cut_points import ORDERED_SPEECH
        if j['request'].get(ORDERED_SPEECH):
            from .storyboard_repair import deduplicate_audible_runs
            repeated=deduplicate_audible_runs(obj,payload.get('required_dialogue',[]))
            if repeated:j.setdefault('artifacts',{})['duplicate_audible_source_runs_removed']=repeated
        from .scene_look_integrity import check as check_scene_bindings, resolve_locked_looks
        look_changes = resolve_locked_looks(obj, j['request'])
        if look_changes:
            j.setdefault('artifacts', {})['scene_look_normalizations'] = look_changes
        from .source_content import action_issues, expand_action_refs, discard_redundant_markers
        redundant=discard_redundant_markers(obj,payload)
        if redundant:j.setdefault('artifacts',{})['redundant_action_markers']=redundant
        assigned_actions,spans = {},{}
        missing_actions = action_issues(obj, payload, assignment=assigned_actions,spans=spans)
        if assigned_actions:
            j.setdefault('artifacts', {})['source_actions_by_shot'] = assigned_actions
        if missing_actions:
            raise ValueError(missing_actions[0]['detail'])
        if spans:
            j.setdefault('artifacts',{})['action_continuations']=[
                dict(segment=i+1,shot=h,paragraph_id=pid,part=part+1,span=value)
                for ((i,h),pid,part),value in spans.items()]
        expand_action_refs(obj,payload,spans)
        from .shot_identity import compile_plan
        identity_changes = compile_plan(obj, j['request'])
        if identity_changes:
            j.setdefault('artifacts', {})['shot_identity_compilation'] = identity_changes
        from .dialogue_continuation import ledger
        if rebalance_cuts and j['request'].get(ORDERED_SPEECH):
            from .dialogue_continuation import apply_bridges, bridge_moves
            segments = [item.get('segment', item) for item in obj['segments']]
            moves = bridge_moves(segments, {t['turn_ref']:t for t in payload.get('required_dialogue', ())},
                                 {b['binding_ref']:b for b in payload.get('visual_binding_directory', ())})
            apply_bridges(segments, moves)
            from .dialogue_continuation import resume_at_opening
            resumed = resume_at_opening(segments, {t['turn_ref']: t for t in payload.get('required_dialogue', ())},
                                        {b['binding_ref']: b for b in payload.get('visual_binding_directory', ())})
            if resumed:
                j.setdefault('artifacts', {})['dialogue_resumptions'] = resumed
            if moves:
                j.setdefault('artifacts', {})['dialogue_bridges'] = [
                    {'from_segment':move.origin.segment+1, 'to_segment':move.target_segment+1,
                     'to_shot':move.target_shot+1, 'turn_ref':move.origin.value['turn_ref']}
                    for move in moves
                ]
        j.setdefault('artifacts', {})['dialogue_continuation'] = ledger(obj, payload.get('required_dialogue', []))
        # Compile notation in this parsed copy; keep the received raw response.
        def collect(value,key):
            found=[]
            if isinstance(value,dict):
                for k,v in value.items():
                    if k==key and isinstance(v,str):found.append(v)
                    found+=collect(v,key)
            elif isinstance(value,list):
                for v in value:found+=collect(v,key)
            return found
        for key in ('binding_ref','turn_ref'):
            allowed=set(collect(payload,key))
            for ref in collect(obj,key):
                if ref not in allowed: raise ValueError('未发行的'+key+':'+ref)
        # Check the source-owned speech ledger only: exact ordered ranges, not
        # interpretation of story content or acting. Splits must cover each turn.
        from .storyboard_source_bindings import (check as check_shot_actors, normalize_voice_evidence,
                                                 normalize_explicit_offscreen, normalize_visible_anonymous_group)
        normalize_voice_evidence(obj, j['request'])
        notation_changes=normalize_explicit_offscreen(obj, j['request'])
        if notation_changes:
            j.setdefault('artifacts',{})['offscreen_notation_normalizations']=notation_changes
        group_changes=normalize_visible_anonymous_group(obj,j['request'])
        if group_changes:
            j.setdefault('artifacts',{})['anonymous_group_notation_normalizations']=group_changes
        from .source_content import bind_listeners
        listener_changes = bind_listeners(obj, payload)
        if listener_changes:
            j.setdefault('artifacts', {})['source_listener_repairs'] = listener_changes
        check_shot_actors(obj, j['request'])
        check_scene_bindings(obj, j['request'])
        turns=payload.get('required_dialogue',[])
        index=0;offset=0
        from .storyboard_wire_ownership import enabled as owns_source_wire
        lengths={t['turn_ref']:t.get('char_length') for t in turns} if owns_source_wire(j['request']) else {}
        for segment_index,item in enumerate(obj['segments']):
            segment=item.get('segment',item)
            previous_end=0
            for shot_index,shot in enumerate(segment.get('shots',[])):
                ss=shot.get('start');se=shot.get('end')
                if type(ss) not in (int,float) or type(se) not in (int,float) or not 0<=ss<se<=10 or ss!=previous_end:
                    raise ValueError(f'镜头时间范围无效：第{segment_index+1}段第{shot_index+1}镜为{ss}–{se}秒，前镜结束{previous_end}秒；同段镜头必须连续覆盖0–10秒。')
                previous_end=se
                for line in shot.get('dialogue',[]):
                    if lengths and line.get('turn_ref') in lengths:
                        found=line['turn_ref']; a,b=line.get('part_start'),line.get('part_end')
                        if type(a) is not int or type(b) is not int or not 0<=a<b<=lengths[found]:
                            raise ValueError(f'对白字符范围超出所选原句：第{segment_index+1}段第{shot_index+1}镜'
                                             f'{found}实际[{a},{b})，原句长度{lengths[found]}。')
                    if index>=len(turns):raise ValueError('对白超出原稿，存在重复或额外引用。')
                    expected=turns[index];ref=expected['turn_ref']
                    # Check the actual turn before comparing its recipient. An
                    # unfinished preceding sentence must not lend its identity
                    # to the next speaker and produce a false recipient error.
                    if line.get('turn_ref')!=ref:raise ValueError(f"对白引用缺失、重复或顺序不符：第{segment_index+1}段第{shot_index+1}镜实际{line.get('turn_ref')}[{line.get('part_start')},{line.get('part_end')})，预期{ref}从句内字符{offset}继续。")
                    start=line.get('part_start');end=line.get('part_end');length=expected.get('char_length')
                    if type(start) is not int or type(end) is not int or type(length) is not int or start!=offset or not start<end<=length:
                        raise ValueError(f'对白字符范围缺失、重复或无效：第{segment_index+1}段第{shot_index+1}镜{ref}实际[{start},{end})，预期句内起点{offset}，原句长度{length}。')
                    offset=end
                    if offset==length:index+=1;offset=0
            if previous_end!=10:raise ValueError('镜头未连续覆盖完整10秒。')
        if index!=len(turns) or offset:raise ValueError('分镜未完整覆盖原稿对白。')
        from .storyboard_repair import dialogue_identity_issues
        identity_errors=dialogue_identity_issues(obj,payload,listeners_bound=True)
        if identity_errors:
            issue=identity_errors[0]
            if issue['code']=='UNKNOWN_ADDRESSEE':
                raise ValueError('对白对象未发行或无法映射：'+str(issue['addressee_ref']))
            if issue['code']=='INCONSISTENT_ADDRESSEE':
                raise ValueError(f"第{issue['segment_index']+1}段第{issue['shot_index']+1}镜对白对象不一致，受话人变化缺少原文依据："+issue['turn_ref'])
            raise ValueError(issue.get('detail') or '对白发声方式与锁定原文不一致。')
        from .storyboard_repair import dialogue_timing_issues, rebalance_dialogue_cuts
        from .storyboard_cut_points import ORDERED_SPEECH
        ordered_speech = j['request'].get(ORDERED_SPEECH, False)
        if rebalance_cuts and ordered_speech:
            changes = rebalance_dialogue_cuts(obj, turns)
            if changes:
                j.setdefault('artifacts', {})['dialogue_cut_adjustments'] = changes
        timing = dialogue_timing_issues(obj, turns, ordered_speech=ordered_speech)
        if timing:raise ValueError(timing[0]['detail'])
        from .storyboard_coverage import check
        check(obj,j['request'],check_actions=False)
        from .scene_reference_integrity import check as check_scene_references, inherit_scene_time
        inherited = inherit_scene_time(obj, j['request'])
        if inherited:
            j.setdefault('artifacts', {})['scene_time_inherited'] = inherited
        check_scene_references(obj,j['request'])
        from .screenplay_timing import check as check_screenplay_timing
        check_screenplay_timing(obj,j['request'])
        from .video_reference_binding import budget_issues
        capacity=budget_issues(obj,j['request'])
        if capacity:raise ValueError('；'.join(row['detail'] for row in capacity))

    def _finalize_review_candidate(self,p,j,candidate):
        if not candidate['non_story_only']:
            from .episode_headers import headings
            if headings(p['source']['text']):
                source_ids={episode['id'] for episode in native.split_episodes(p['source']['text'])}
                result_ids={episode['id'] for episode in native.split_episodes(candidate['draft_text'])} if headings(candidate['draft_text']) else set()
                missing=sorted(source_ids-result_ids)
                if missing:raise ValueError('制作稿缺少原文集标题：'+','.join(missing))
            self._confirmable(candidate['draft_text'])
        review=(p.get('draft_staging') or {}).get('independent_review') or {}
        p['draft_review_progress']={'source_text_sha':native.digest(p['source']['text']),
            'round':review.get('repair_round',0),'counts':copy.deepcopy(review.get('round_progress') or {})}
        self._publish(p,{'kind':'arrange','request':{'_review_finalized':True}},candidate)
        j['draft_coverage']={'complete':bool(p.get('draft',{}).get('confirmed')),'awaiting_translation':bool((p.get('draft_staging') or {}).get('translation'))}

    def _publish(self,p,j,result):
        stage = text_tasks.handler(j['kind'])
        if stage == 'draft':
            from .flow_draft import publish
        elif stage == 'plan':
            from .flow_planning import publish
        elif stage == 'storyboard':
            from .flow_storyboard import publish
        elif stage in ('asset_prompts','video_prompts'):
            from .flow_prompts import publish
        else:
            raise FlowError('INVALID_KIND','无法确定文本结果所属阶段。',422)
        return publish(self, p, j, result)

    def wait(self,timeout=10):
        """Observe only. A web process never executes queued work."""
        until=now()+timeout
        while now()<until:
            if not any(j['status'] in ('QUEUED','RUNNING') for j in self.store.snapshot()['jobs'].values()):return
            time.sleep(.05)
