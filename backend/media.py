"""R52 media queue and human selections; technical provenance checks only.

Media jobs share the text queue, journal and revisions. Providers own transport
and actual file production; this module never silently retries a sent request.
"""
import copy
import base64
import io
import hashlib
import json
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path
import time
import uuid
from types import SimpleNamespace
from urllib.parse import quote

from .dialogue_binding import materialize as _materialize_dialogue_line, photo_redirects, render_segment
from .job_capacity import independent_media
from . import assets, native, visual_style
from .maintenance import require_writable
from .store import FlowError, RequestReceipts, sqlite_busy


def problem(code, message, **fields):
    return {'code': code, 'message': message, **fields}


def _reviewed_agent_storyboard(project, eid, board):
    if board.get('origin') != 'agent' or board.get('quality_status') != 'agent_reviewed':
        return False
    from agent_isolated_ui.board_review import on_hold
    run_id = board.get('agent_run_id')
    receipt = project.get('agent_stage_receipts', {}).get(run_id, {})
    checkpoint = receipt.get('workflow_checkpoint') or {}
    episode = next((row for row in project.get('episodes', []) if row['id'] == eid), None)
    review = checkpoint.get('review')
    return bool(
        run_id and episode
        and (receipt.get('run_id'), receipt.get('project_id'), receipt.get('episode_id'), receipt.get('stage'))
        == (run_id, project['id'], eid, 'storyboard')
        and receipt.get('technical_sha256') == native.digest(board.get('technical'))
        and checkpoint.get('scope_stage') == 'storyboard'
        and checkpoint.get('scope_segment_id', '') == ''
        and checkpoint.get('segment_ids') == []
        and checkpoint.get('source_hash') == hashlib.sha256(episode['text'].encode()).hexdigest()
        and isinstance(review, str) and review.strip() and not on_hold(review) and not checkpoint.get('remaining_issues')
    )


def _video_fingerprint_variants(fingerprint_input, board_inputs, audio, legacy_audio, resolved, frozen_reference, override):
    """Recompute advisory-only historical signatures from identical live inputs.

    Every prompt, voice, reference and setting remains inside the same digest
    chain. No saved fingerprint is accepted as proof of current content.
    """
    from .video_reference_binding import POLICY
    variants=[]
    for board_input in board_inputs:
        source={**fingerprint_input,'board':board_input}
        legacy=native.digest({**source,**({'audio_references':legacy_audio} if legacy_audio else {})})
        pre=native.digest({**source,'audio_binding':'character_identity',
            'audio_references':audio,'resolved_speakers':resolved}) if audio or any(resolved) else native.digest(source)
        current=native.digest({'reference_policy':POLICY,'input_sha256':pre,'frozen_reference':frozen_reference})
        variants.append({'_base_input_sha256':current,'_pre_reference_base_input_sha256':pre,
                         '_legacy_base_input_sha256':legacy})
    valid_override=bool(override and any(override.get('base_input_sha256')==base
        for row in variants for base in row.values()))
    for row in variants:
        for field,base_field in (('input_sha256','_base_input_sha256'),
                ('_pre_reference_input_sha256','_pre_reference_base_input_sha256'),
                ('_legacy_input_sha256','_legacy_base_input_sha256')):
            base=row[base_field]
            row[field]=native.digest({'base_input_sha256':base,'manual_prompt':override['text']}) if valid_override else base
    return variants,valid_override


class MediaService:
    def __init__(self, engine):
        self.engine, self.store = engine, engine.store

    def _state(self, create=False):
        wb = self.store.state['workbench']
        return wb.setdefault('media', {'projects': {}, 'requests': {}}) if create else wb.get('media', {'projects': {}, 'requests': {}})

    def _project_media(self, pid, create=False):
        root = self._state(create)
        return root['projects'].setdefault(pid, {'assets': {}}) if create else root['projects'].get(pid, {'assets': {}})

    def approve_text_person(self, pid, eid, sid, binding_ref, body):
        """Explicit approval for a non-speaking background person in one segment."""
        with self.store.project_write(pid):
            p=self.store.project(pid)
            if not p:raise FlowError('NOT_FOUND','项目不存在。',404)
            self.store.expected(p,body)
            self._load_episode_source(p,eid)
            rows,_=self._segments(p,eid,self._profile('video')['mode'])
            row=next((r for r in rows if r['segment_id']==sid),None)
            if not row:raise FlowError('SEGMENT_NOT_FOUND','分镜段不存在。',404)
            payload=native.storyboard_payload(p,eid)
            binding=next((b for b in payload.get('visual_binding_directory',[]) if b.get('binding_ref')==binding_ref),None)
            if not binding or binding.get('look_ref'):raise FlowError('TEXT_PERSON_INVALID','仅可授权没有造型图的已登记人物。',422)
            if not any(v.get('binding_ref')==binding_ref for s in row['_segment'].get('shots',[]) for v in s.get('visible_characters',[])):
                raise FlowError('TEXT_PERSON_INVALID','该人物未出现在此段分镜中。',422)
            if any(d.get('speaker_ref')==binding.get('person_ref') for d in row['_dialogue']):
                raise FlowError('TEXT_PERSON_SPEAKER','有对白的人物不能作为无对白背景人物处理。',422)
            description=body.get('description')
            if not isinstance(description,str) or not description.strip() or len(description)>500:raise FlowError('TEXT_PERSON_INVALID','请填写简短的文字人物描述。',422)
            approvals=self._project_media(pid,True).setdefault('text_person_approvals',{})
            approvals.setdefault(eid,{}).setdefault(sid,{})[binding_ref]={'person_ref':binding['person_ref'],'description':description.strip()}
            self.store.save()
            return {'episode_id':eid,'segment_id':sid,'binding_ref':binding_ref,'person_ref':binding['person_ref']}

    def _settings(self):
        from .media_providers import MediaSettings
        return MediaSettings(self.engine)

    def _profile(self, kind):
        profile = self._settings().enqueue_profile(kind)
        policy = getattr(self.engine.provider, 'execution_policy', 'fixture')
        if policy == 'fixture':
            return profile if profile.get('mode') == 'fixture' else {'mode': 'fixture', 'configured': True, 'kind': kind,
                'protocol': 'fixture', 'provider_id': 'r52-media-fixture', 'profile_id': 'r52-media-fixture',
                'configuration_sha256': 'r52-media-fixture-v1', 'offline_fake': True}
        return profile

    def _safe_media_path(self, relative):
        if not isinstance(relative, str) or '\\' in relative or ':' in relative:
            raise FlowError('MEDIA_FILE_INVALID', '媒体文件路径无效。', 422)
        parts = relative.split('/')
        if parts[0] != 'media' or any(p in ('', '.', '..') for p in parts):
            raise FlowError('MEDIA_FILE_INVALID', '文件必须在本版媒体目录。', 422)
        base = self.store.root.resolve(); path = base.joinpath(*parts)
        for item in (path, *path.parents):
            if item == base: break
            if item.is_symlink() or (hasattr(item, 'is_junction') and item.is_junction()):
                raise FlowError('MEDIA_FILE_INVALID', '媒体文件不可经过链接。', 422)
        if not path.is_file() or not path.resolve().is_relative_to(base / 'media'):
            raise FlowError('MEDIA_FILE_MISSING', '媒体文件尚未保存或已丢失。', 422)
        return path

    def _file(self, relative, digest=None):
        path = self._safe_media_path(relative)
        if getattr(self, "_listing_checks", False):
            from .library_file_cache import verify
            return verify(path, digest, lambda: self._file_strict(relative, digest), self._listing_checks)
        return self._file_strict(relative, digest)

    def _file_strict(self, relative, digest=None):
        path = self._safe_media_path(relative)
        hasher = hashlib.sha256()
        with path.open('rb') as stream:
            while chunk := stream.read(1024 * 1024): hasher.update(chunk)
        actual = hasher.hexdigest()
        if digest and actual != digest:
            raise FlowError('MEDIA_FILE_CHANGED', '媒体文件内容已变化，请重新检查。', 422)
        return path, actual

    def _file_exists(self,relative):
        if not isinstance(relative,str) or '\\' in relative or ':' in relative:
            raise FlowError('MEDIA_FILE_INVALID','媒体文件路径无效。',422)
        parts=relative.split('/')
        if not parts or parts[0]!='media' or any(p in ('','.','..') for p in parts):raise FlowError('MEDIA_FILE_INVALID','媒体文件路径无效。',422)
        path=(self.store.root/relative).resolve()
        if not path.is_relative_to((self.store.root/'media').resolve()) or not path.is_file():raise FlowError('MEDIA_FILE_MISSING','媒体文件已丢失。',422)
        return path

    def _verified_file_stamp(self,relative,digest,*,with_digest=False):
        path=self._file_exists(relative);before=path.stat()
        stamp=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns)
        verified,actual=self._file(relative,digest);after=verified.stat()
        if path!=verified or stamp(before)!=stamp(after):
            raise FlowError('MEDIA_FILE_CHANGED','媒体文件内容已变化，请重新检查。',422)
        return (stamp(after),actual) if with_digest else stamp(after)

    @staticmethod
    def _url(relative):
        return '/api/workbench/media/files/' + quote(relative, safe='/')

    def _manual_image_fingerprints(self,p,aid):
        by_id=assets.catalog(p);asset=by_id.get(aid);available,reason=assets.availability(asset,by_id)
        if not available or asset.get('asset_type')=='CHARACTER':
            raise FlowError('ASSET_NOT_DRAWABLE',reason or '请选择需要出图的造型、场景、道具或群像。',422,{'asset_id':aid})
        parent=by_id.get(asset.get('parent_asset_id'))
        def design(a):
            if not a:return None
            return {k:copy.deepcopy(a.get(k)) for k in ('asset_id','asset_type','name','parent_asset_id','description','definition')}
        item=design(asset)
        body={'contract':'R52_MANUAL_ASSET_IMAGE_V1','asset':item,'parent':design(parent),
              'visual_style':visual_style.snapshot(p)}
        definition=item.get('definition')
        if (asset.get('asset_type')!='LOOK' or not isinstance(definition,dict)
                or 'daily_phase_start_episode' not in definition):
            return (native.digest(body),)
        # An episode threshold guides scene selection. It is not part of
        # the uploaded picture's design, identity, or visual style.
        legacy=native.digest(body)
        definition.pop('daily_phase_start_episode')
        return native.digest(body),legacy

    def _manual_image_input(self,p,aid):
        return self._manual_image_fingerprints(p,aid)[0]

    def _candidate_input(self,p,aid,candidate,mode):
        if candidate.get('fingerprint_kind')=='manual_asset_v1':
            compatible=self._manual_image_fingerprints(p,aid)
            issued=candidate.get('input_sha256')
            return issued if issued in compatible else compatible[0]
        return self._image_input(p,aid,mode)[0]

    @staticmethod
    def _candidate_mode_matches(candidate,mode):
        return candidate.get('fingerprint_kind')=='manual_asset_v1' or candidate.get('provider_mode')==mode

    def _selected(self, p, aid, mode):
        record = self._project_media(p['id'])['assets'].get(aid, {})
        candidate = next((c for c in record.get('candidates', []) if c['id'] == record.get('selected_candidate_id')), None)
        if not candidate or candidate['status'] != 'APPROVED':
            return None, problem('APPROVED_IMAGE_REQUIRED', '缺少已批准并选用的资产图片。', asset_id=aid)
        if candidate.get('asset_id') != aid:
            return None, problem('IMAGE_ASSET_BINDING_MISMATCH', '所选候选图片不属于该资产，未替换或发送。', asset_id=aid)
        if not self._candidate_mode_matches(candidate,mode):
            return None, problem('MEDIA_MODE_MISMATCH', '资产图片来源与当前模式不一致，需要对应模式的图片。', asset_id=aid)
        try:
            current = self._candidate_input(p,aid,candidate,mode)
            self._file(candidate['relative_path'], candidate['sha256'])
        except FlowError as exc:
            return None, problem(exc.code, exc.message, asset_id=aid)
        if candidate['input_sha256'] != current:
            return None, problem('ASSET_IMAGE_STALE', '资产定义、提示词或父身份参考已变化。', asset_id=aid)
        return copy.deepcopy(candidate), None

    @staticmethod
    def _local_outfit_group(asset):
        from identity_age_form_policy import infant_form_reference
        from group_vehicle_asset_policy import group_look
        if asset.get('asset_type')!='LOOK' or group_look(asset) or assets.anonymous_crowd_look(asset) or infant_form_reference(asset):return None
        d=assets.definition(asset);parent=asset.get('parent_asset_id')
        if not parent:return None
        # Unknown non-adult age forms are not silently grouped with adults.
        age=d.get('visual_stage') or d.get('visual_age') or d.get('age_stage') or d.get('age_form') or d.get('source_age_stage')
        if d.get('identity_reference_mode')=='own_age_form':return (parent,'own',str(age) if age else asset['asset_id'])
        age=age or 'default'
        return (parent,str(age))

    def _duty_reference(self, p, asset, mode, references):
        """Keep input fingerprinting independent of self-references and temporary garment files."""
        from .uniform_visual_rules import NAVY_PERSON_USE, NAVY_REFERENCE_USE, stage_navy_reference
        if references:
            # _image_input already validated this character's approved base look.
            return [references[0]], NAVY_PERSON_USE
        aid = asset['asset_id']
        group = self._local_outfit_group(asset)
        def candidates():
            yield aid
            if group is not None:
                catalog = assets.catalog(p)
                for other in p.get('assets', ()):
                    if (other.get('asset_id')!=aid and self._local_outfit_group(other)==group
                            and assets.availability(other,catalog)[0]):
                        yield other['asset_id']
        for key in candidates():
            selected,missing = self._selected(p,key,mode)
            if selected and not missing:
                return [self._reference(selected)], NAVY_PERSON_USE
        try:
            return [stage_navy_reference(self.store.root)], NAVY_REFERENCE_USE
        except (OSError, ValueError) as exc:
            raise FlowError('DUTY_REFERENCE_INVALID','缺少可用人物图，固定深蓝工装母图缺失或校验失败。',422) from exc

    def _upgrade_unsent_duty_image(self, p, request, profile):
        # Never rewrite a sent request, provider receipt or polling snapshot.
        if request.get('kind')!='image' or request.get('asset_type')!='LOOK':
            return
        from .uniform_visual_rules import (_LEGACY_PAIRED_USE, NAVY_REFERENCE_USE, NAVY_REFERENCE_SHA256,
                                           duty_reference_enabled)
        refs=request.get('references') or []
        if (len(refs) not in (1,2) or refs[-1].get('asset_id')!='R52_MODERN_CN_DUTY_WARDROBE'
                or refs[-1].get('sha256')!=NAVY_REFERENCE_SHA256):
            return
        suffix=_LEGACY_PAIRED_USE if len(refs)==2 else NAVY_REFERENCE_USE
        if not request.get('prompt','').endswith(suffix):
            return
        catalog=assets.catalog(p)
        asset=catalog.get(request.get('asset_id')) or {}
        if not duty_reference_enabled(p,asset,catalog.get(asset.get('parent_asset_id')),profile):
            return
        _,current=self._image_input(p,asset['asset_id'],profile['mode'])
        selected,use=self._duty_reference(p,asset,profile['mode'],current)
        request['references']=selected
        request['prompt']=request['prompt'][:-len(suffix)]+use
        request.setdefault('prompt_assembly',{})['final_prompt']=request['prompt']

    def _image_input(self, p, aid, mode):
        context=getattr(self,'_library_context',None)
        by_id = context.by_id if context else assets.catalog(p); asset = by_id.get(aid)
        available, reason = assets.availability(asset, by_id)
        if not available: raise FlowError('ASSET_NOT_DRAWABLE', reason, 422, {'asset_id': aid})
        if mode=='real' and asset.get('asset_type')=='CHARACTER':
            raise FlowError('CHARACTER_IDENTITY_IMAGE_NOT_REQUIRED','人物身份保留为文字资料；请生成人物服装造型图。',422,{'asset_id':aid})
        row = self._prompt_row(p,aid)
        if row.get('status') != 'current':
            raise FlowError('CURRENT_IMAGE_PROMPT_REQUIRED', '必须先保存当前资产输入对应的图片提示词。', 422, {'asset_id': aid})
        references = []
        local_person=mode=='real' and self._profile('image').get('protocol')=='comfyui' and asset['asset_type'] in ('CHARACTER','LOOK')
        if local_person and asset['asset_type']=='LOOK':
            group=self._local_outfit_group(asset)
            siblings=[a for a in p.get('assets',[]) if group is not None and self._local_outfit_group(a)==group and assets.availability(a,by_id)[0]]
            if siblings and siblings[0]['asset_id']!=aid:
                base_id=siblings[0]['asset_id'];candidate,missing=self._selected(p,base_id,mode)
                profile=self._profile('image')
                if missing:
                    from .uniform_visual_rules import duty_reference_enabled
                    parent=by_id.get(asset.get('parent_asset_id'))
                    if not duty_reference_enabled(p,asset,parent,profile):
                        raise FlowError('OUTFIT_BASE_REVIEW_REQUIRED','请先生成并批准该人物的第一套正面全身造型，再生成其他服装。',422,{'asset_id':aid,'base_asset_id':base_id})
                else:
                    if not (profile.get('supports_outfit_inpaint') or profile.get('supports_outfit_reference')):
                        raise FlowError('OUTFIT_INPAINT_NOT_CONFIGURED','本地服装局部换装尚未配置，未生成其他造型。',422,{'asset_id':aid})
                    references.append(self._reference(candidate))
        from . import visual_style
        fingerprint = native.digest({'asset_input': row['current_input_sha256'], 'prompt': row['text'],
                                     **({'style_snapshot':visual_style.snapshot(p)} if p.get('visual_style_revision',1)>1 else {}),
                                     **({'local_person_view':visual_style.LOCAL_PERSON_VIEW_VERSION} if local_person else {}),
                                     'mode': mode, 'references': references})
        return fingerprint, references

    @staticmethod
    def _reference(candidate):
        return {**{k: candidate[k] for k in ('asset_id', 'id', 'relative_path', 'sha256', 'provider_mode')}, 'candidate_id': candidate['id']}

    def _asset_row(self, p, asset, mode):
        aid = asset['asset_id']; state = self._project_media(p['id'])['assets'].get(aid, {})
        context=getattr(self,'_library_context',None)
        by_id=context.by_id if context else assets.catalog(p)
        available, reason = assets.availability(asset, by_id); missing = []
        try: fingerprint, _ = self._image_input(p, aid, mode)
        except FlowError as exc:
            fingerprint = None; missing.append(problem(exc.code, exc.message, asset_id=aid))
        candidates = []
        manual_fingerprint=None
        for item in state.get('candidates', []):
            row = copy.deepcopy(item)
            if item.get('fingerprint_kind')=='manual_asset_v1':
                try:
                    if manual_fingerprint is None:manual_fingerprint=self._manual_image_fingerprints(p,aid)
                    current=item['input_sha256'] in manual_fingerprint
                except FlowError:current=False
            else:current=bool(fingerprint and item['input_sha256'] == fingerprint and self._candidate_mode_matches(item,mode))
            try: self._file(item['relative_path'], item['sha256'])
            except FlowError: current = False
            row.update(current=current, stale=not current, url=self._url(item['relative_path']), fixture=item.get('provider_mode') == 'fixture')
            candidates.append(row)
        selected = next((c for c in candidates if c['id'] == state.get('selected_candidate_id')), None)
        jobs = [j for j in self.store.state['jobs'].values() if j.get('asset_id') == aid and j['project_id'] == p['id'] and self._target_kind(j) == 'media_image']
        status = 'APPROVED' if selected and selected['current'] and selected['status'] == 'APPROVED' else 'PENDING_REVIEW' if any(c['current'] and c['status'] == 'PENDING_REVIEW' for c in candidates) else 'STALE' if candidates else 'FAILED' if jobs and jobs[-1]['status'] in ('FAILED', 'UNKNOWN') else 'NOT_GENERATED'
        # The production gallery omits CHARACTER rows. Resolve the owner from the
        # same snapshot without changing stored asset names or image fingerprints.
        owner=by_id.get(asset.get('parent_asset_id')) if asset.get('asset_type')=='LOOK' else None
        label={'owner_name':owner['name']} if owner and owner.get('asset_type')=='CHARACTER' and owner.get('name') else {}
        if owner or asset.get('asset_type')=='CHARACTER':
            from .asset_identity import character_labels, entry
            labels=getattr(self,'_listing_labels',None)
            if labels is None:labels=character_labels(p,context)
            label.update(entry(asset,by_id,labels))
        return {**copy.deepcopy(asset), **label, 'available': available, 'unavailable_reason': reason,
                'prompt_status': self._prompt_row(p,aid).get('status'), 'missing': missing,
                'selected_candidate_id': state.get('selected_candidate_id'), 'candidates': candidates, 'image_status': status}

    def _prompt_row(self,p,aid):
        cache=getattr(self,'_library_prompt_cache',None)
        if cache is None:return assets.prompt_row(p,aid)
        if aid not in cache:cache[aid]=assets.prompt_row(p,aid,getattr(self,'_library_context',None))
        return cache[aid]

    def library(self, pid, known_version=None, compact=False):
        # Nested callers already own a transaction; retain their exact view.
        if getattr(self.store.lock.local,'depth',0):return self._library_locked(pid,known_version,compact)
        with self.store.read_context():
            db=self.store.connection
            # The grid only needs asset inputs when the caller already holds the
            # current project. Keep source and draft text in the snapshot for
            # the existing prompt fingerprints, but never return it in the grid.
            row=db.execute("SELECT version,CASE WHEN ? OR version=? THEN json_remove(document,'$.storyboards','$.relationships','$.episodes','$.source_history','$.draft_history','$.draft_staging_history','$.planning_staging_history') ELSE document END AS document FROM projects WHERE id=?",(compact,known_version,pid)).fetchone()
            if not row:raise FlowError('NOT_FOUND','项目不存在。',404)
            p=json.loads(row['document'])
            if p.get('deleted_at'):raise FlowError('NOT_FOUND','项目不存在。',404)
            need_project=not compact and (known_version is None or known_version!=p['version'])
            path='$.media.projects.'+json.dumps(pid,ensure_ascii=False)
            meta=db.execute("SELECT json_extract(value,'$.media_settings'),json_extract(value,?),json_extract(value,'$.revision') FROM meta WHERE key='workbench'",(path,)).fetchone()
            settings=json.loads(meta[0]) if meta and meta[0] else {'mode':'fixture','active':{'image':None,'video':None},'items':{}}
            project_media=json.loads(meta[1]) if meta and meta[1] else {'assets':{}}
            state=self.store.state
            state['workbench']={'revision':meta[2] or 0 if meta else 0,'media_settings':settings,'media':{'projects':{pid:project_media},'requests':{}}}
            state['projects'][pid]=p
            detail=self.engine._detail_cached(p,row['document']) if need_project else None
            suffix=""" WHERE j.rowid IN (SELECT rowid FROM jobs INDEXED BY jobs_status_kind_project
                WHERE status IN (SELECT DISTINCT status FROM jobs) AND project_id=? AND kind IN ('media_image','media_poll'))"""
            public_jobs={};image_jobs=[]
            for row in db.execute(self.store.JOB_DETAIL_SUMMARY_SELECT+suffix+' ORDER BY j.rowid',(pid,)):
                job=self.store.decode_job(row);public=self.engine._public_job(job)
                if self._target_kind(job)=='media_image':
                    image_jobs.append(job);public_jobs[job['id']]=public;state['jobs'][job['id']]=job
            profile=self._profile('image')
        # All expensive fingerprinting, file verification and detail rendering happen
        # after releasing the shared lock and the SQLite read transaction.
        snapshot_store=SimpleNamespace(state=state,root=self.store.root)
        snapshot_engine=copy.copy(self.engine);snapshot_engine.store=snapshot_store
        snapshot_engine._public_job=lambda j:public_jobs[j['id']]
        view=MediaService(snapshot_engine);view._profile=lambda kind:profile
        try:view._library_context=assets.FingerprintContext(p)
        except (ValueError,TypeError):view._library_context=None
        view._library_prompt_cache={}
        from .library_file_cache import GalleryStamps
        view._listing_checks=GalleryStamps(self.store.root,pid)
        mode=profile['mode']
        rows=[view._asset_row(p,a,mode) for a in p['assets'] if mode!='real' or a.get('asset_type')!='CHARACTER']
        view._listing_checks.save()
        counts={'total':len(rows),**{s.lower():sum(r['image_status']==s for r in rows) for s in ('APPROVED','PENDING_REVIEW','STALE','FAILED','NOT_GENERATED')}}
        pending=[{'asset_id':aid,'error':b.get('error') or ('图片接口已变更，请重新点击生成。' if b.get('mode')!=mode or b.get('configuration_sha256')!=profile.get('configuration_sha256') else None)} for b in project_media.get('deferred_image_batches',{}).values() for aid in b.get('pending',{})]
        return {'project_id':pid,'version':p['version'],'project':detail,'mode':mode,
                'assets':rows,'counts':counts,'deferred_images':pending,'jobs':[public_jobs[j['id']] for j in image_jobs]}

    def _library_locked(self, pid, known_version=None, compact=False):
        with self.store.lock:
            p = self.store.project(pid); profile=self._profile('image');mode=profile['mode']
            from .asset_identity import character_labels
            view = copy.copy(self)
            view._listing_labels=character_labels(p)
            rows = [view._asset_row(p, a, mode) for a in p['assets'] if mode!='real' or a.get('asset_type')!='CHARACTER']
            counts = {'total': len(rows), **{s.lower(): sum(r['image_status'] == s for r in rows) for s in ('APPROVED', 'PENDING_REVIEW', 'STALE', 'FAILED', 'NOT_GENERATED')}}
            project=None if compact or known_version==p['version'] else self.engine._detail(p)
            pending=[{'asset_id':aid,'error':b.get('error') or ('图片接口已变更，请重新点击生成。' if b.get('mode')!=mode or b.get('configuration_sha256')!=profile.get('configuration_sha256') else None)} for b in self._project_media(pid).get('deferred_image_batches',{}).values() for aid in b.get('pending',{})]
            return {'project_id': pid, 'version': p['version'], 'project': project, 'mode': mode,
                    'assets': rows, 'counts': counts, 'deferred_images':pending, 'jobs': [self.engine._public_job(j) for j in self.store.state['jobs'].values() if j['project_id'] == pid and self._target_kind(j) == 'media_image']}

    def _identity(self, pid, body, action):
        rid = body.get('request_id')
        if not isinstance(rid, str) or not rid.strip() or len(rid) > 200:
            raise FlowError('REQUEST_ID_REQUIRED', '需要唯一request_id。', 422)
        digest = native.digest({'action': action, **{k: v for k, v in body.items() if k not in ('expected_version', 'request_id')}})
        key = pid + ':' + rid; old = self._state()['requests'].get(key)
        if old and old['sha256'] != digest: raise FlowError('REQUEST_ID_CONFLICT', 'request_id已用于不同媒体操作。', 409)
        if not old and key in self.store.state['requests']:
            raise FlowError('REQUEST_ID_CONFLICT', 'request_id已用于其他任务。', 409)
        return key, digest, old

    def _admit(self, p, body, kind, allow_queued_video=False):
        self.store.expected(p, body)
        profile = self._profile(kind)
        if body.get('expected_provider_mode') != profile.get('mode'):
            raise FlowError('EXECUTION_MODE_CHANGED', '媒体模式已变化，未入队、未发送。', 409)
        if not profile.get('configured', profile.get('mode') == 'fixture'):
            raise FlowError('MEDIA_UNCONFIGURED', '真实媒体接口未配置完整。', 422)
        candidate={'project_id':p['id'],'kind':'media_'+kind,'episode_id':body.get('episode_id')}
        if any(j.get('project_id') == p['id'] and j.get('status') in ('QUEUED','RUNNING')
               and j.get('kind')!='media_export' and not independent_media(j,candidate)
               and not (allow_queued_video and j.get('kind')=='media_video') for j in self.store.state['jobs'].values()):
            raise FlowError('JOB_IN_PROGRESS', '本项目已有待处理任务，请等待或取消。', 409)
        return profile

    def _enqueue(self, p, body, key, digest, profile, inputs, *, attached=(), receipt_fields=None):
        self.store.advance_media_version(p)
        jobs = []
        for fields, request, fingerprint in inputs:
            jid = 'JOB_' + uuid.uuid4().hex
            request.update(request_id=jid, provider_identity=copy.deepcopy(profile))
            job = {'id': jid, 'project_id': p['id'], 'request_id': body['request_id'], 'status': 'QUEUED',
                   'kind': 'media_' + request['kind'], 'created_at': time.time(), 'started_at': None, 'finished_at': None,
                   'base_version': p['version'], 'stage': 'queued', 'error': None, 'usage': {}, 'published': False,
                   'raw_available': False, 'dispatch_count': 0, 'provider_identity': copy.deepcopy(profile),
                   'media_mode': profile['mode'], 'media_fingerprint': fingerprint, 'request': request, **fields}
            if request['kind'] == 'video' and (profile.get('mode'), profile.get('protocol')) == ('real', 'comfyui'):
                if not fields.get('retry_source_job_id'):
                    # Freeze the sampler seed in the job without changing its content fingerprint.
                    request['seed'] = secrets.randbits(63)
                    if not request.get('continuity_first_frame'):
                        job['automatic_tail_frame'] = True
            if request.get('prompt_assembly'):
                job['artifacts']={'prompt_assembly':copy.deepcopy(request['prompt_assembly'])}
            self.store.state['jobs'][jid] = job; jobs.append(job)
        self.store.state['requests'][key] = jobs[0]['id']
        jobs.extend(attached)
        self._state(True)['requests'][key] = {'sha256': digest, 'job_ids': [j['id'] for j in jobs], **(receipt_fields or {})}
        self.store.save(); return self._jobs_response(p, jobs, False, compact=body.get('compact_result') is True)

    def _jobs_response(self, p, jobs, replayed, compact=False):
        rows = [self.engine._public_job(j) for j in jobs]
        scoped=getattr(getattr(self.store.lock,'local',None),'project_scope',None)==p['id']
        return {'project': None if compact else (self.engine._detail_from_db(p) if scoped else self.engine._detail(p)), 'version':p['version'], 'jobs': rows, 'job': rows[0] if rows else None, 'replayed': replayed}

    def start_image(self, pid, body):
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.project_write(pid) if scoped else self.store.lock):
            if scoped:
                self.store.load_scoped_jobs(project_id=pid,statuses=('QUEUED','RUNNING'))
                self.store.lock.local.readonly_job_ids.update(self.store.state['jobs'])
            require_writable(self.store.root); p = self.store.project(pid)
            key, digest, old = self._identity(pid, body, 'image')
            if old:
                if scoped:
                    self.store.load_scoped_jobs(project_id=pid,ids=old['job_ids'])
                    self.store.lock.local.readonly_job_ids.update(old['job_ids'])
                return self._jobs_response(p, [self.store.state['jobs'][i] for i in old['job_ids']], True, compact=body.get('compact_result') is True)
            profile = self._admit(p, body, 'image'); ids = body.get('asset_ids'); count = body.get('candidate_count', 1)
            if not isinstance(ids, list) or not ids or any(not isinstance(a, str) for a in ids) or len(set(ids)) != len(ids):
                raise FlowError('ASSET_IDS_REQUIRED', '需要不重复的资产ID数组。', 422)
            if type(count) is not int or not 1 <= count <= 4: raise FlowError('INVALID_CANDIDATE_COUNT', '每个资产候选数量为1到4。', 422)
            inputs = [];by_id=assets.catalog(p);pending={}
            defer=body.get('defer_outfit_bases') is True
            for aid in ids:
                try: fingerprint, references = self._image_input(p, aid, profile['mode'])
                except FlowError as exc:
                    if defer and exc.code=='OUTFIT_BASE_REVIEW_REQUIRED':
                        pending[aid]=assets.fingerprint(p,aid);continue
                    raise
                from . import visual_style
                raw_prompt=p['asset_prompts'][aid]['text'];asset=by_id[aid]
                parent=by_id.get(asset.get('parent_asset_id'))
                local_person=profile['mode']=='real' and profile.get('protocol')=='comfyui' and asset['asset_type'] in ('CHARACTER','LOOK')
                from group_vehicle_asset_policy import group_look
                if asset['asset_type']=='LOOK' and not group_look(asset) and not assets.anonymous_crowd_look(asset):
                    raw_for_render=visual_style.local_person_prompt(raw_prompt) if local_person else visual_style.without_face_base(raw_prompt)
                else:raw_for_render=raw_prompt
                recipe = assets.render_rules(asset,parent,local_person=local_person,project=p)
                final_prompt=visual_style.image_prompt(p,raw_for_render,recipe,assets.definition(asset).get('setting_context'),asset=asset)
                from .uniform_visual_rules import duty_reference_enabled
                duty_use = None
                if duty_reference_enabled(p,asset,parent,profile,recipe=recipe):
                    references,duty_use = self._duty_reference(p,asset,profile['mode'],references)
                if (local_person and profile.get('supports_outfit_reference') and asset['asset_type']=='LOOK'
                        and not group_look(asset) and not assets.anonymous_crowd_look(asset)
                        and 'Show exactly one person in one full-body front view' in final_prompt):
                    from .qwen_graph import person_prompt
                    final_prompt=person_prompt(final_prompt)
                if duty_use:
                    final_prompt += '\n' + duty_use
                elif local_person and references and profile.get('supports_outfit_reference'):
                    final_prompt += ('\nUse the attached approved image as the identity reference. '
                        'Keep the same face, complexion, established ethnicity, apparent age and hair. '
                        'Preserve the visible body proportions and change only the specified, period-appropriate outfit. '
                        'Output one head-to-toe front view including shoes.')
                inputs.append(({'asset_id': aid, 'asset_ids': [aid], 'episode_id': None},
                 {'kind': 'image', 'asset_id': aid, 'asset_type':asset.get('asset_type'), 'reference_mode':('qwen_outfit_reference' if profile.get('supports_outfit_reference') else 'outfit_base') if local_person and references else None, 'prompt': final_prompt, 'width': 2048,
                                'prompt_assembly':{'source_job_id':p['asset_prompts'][aid].get('job_id'),'raw_prompt':raw_prompt,'final_prompt':final_prompt,'style_snapshot':visual_style.snapshot(p)},
                                'height': 1152, 'candidate_count': count, 'references': references}, fingerprint))
            if not body.get('_deferred_continuation'):
                batches=self._project_media(pid,True).setdefault('deferred_image_batches',{})
                for previous_key,previous in list(batches.items()):
                    for aid in ids:previous.get('pending',{}).pop(aid,None)
                    if not previous.get('pending'):batches.pop(previous_key,None)
            if pending:
                self._project_media(pid,True).setdefault('deferred_image_batches',{})[key]={
                    'pending':pending,'mode':profile['mode'],
                    'configuration_sha256':profile.get('configuration_sha256'), 'candidate_count':count}
            if inputs:
                result=self._enqueue(p, body, key, digest, profile, inputs)
            else:
                self._state(True)['requests'][key]={'sha256':digest,'job_ids':[]}
                self.store.save();result=self._jobs_response(p,[],False)
            if pending:result['deferred']=list(pending)
            return result

    def _resume_deferred_images(self, p):
        """Continue a previously requested image batch after its base is selected."""
        pid=p['id'];state=self._project_media(pid);batches=state.get('deferred_image_batches',{})
        profile=self._profile('image');mode=profile.get('mode');changed=False
        for key,batch in list(batches.items()):
            if batch.get('mode')!=mode or batch.get('configuration_sha256')!=profile.get('configuration_sha256'):continue
            ready=[];pending=batch.get('pending',{})
            for aid,fingerprint in list(pending.items()):
                if assets.fingerprint(p,aid)!=fingerprint:
                    batch['error']='部分待生成造型已更改，请更新后重新点击生成。';changed=True;continue
                record=state.get('assets',{}).get(aid,{})
                active=any(j.get('project_id')==pid and j.get('asset_id')==aid and j.get('kind')=='media_image' and j.get('status') in ('QUEUED','RUNNING') for j in self.store.state['jobs'].values())
                if record.get('candidates') or active:
                    pending.pop(aid,None);changed=True;continue
                try:self._image_input(p,aid,mode)
                except FlowError:continue
                ready.append(aid)
            if ready:
                token=native.digest({'batch':key,'assets':sorted(ready)})[:40]
                try:
                    self.start_image(pid,{'expected_version':p['version'],'request_id':'deferred-image:'+token,
                        'expected_provider_mode':mode,'asset_ids':ready,'candidate_count':batch['candidate_count'],'_deferred_continuation':True})
                except FlowError as exc:
                    batch['error']=exc.message;changed=True;continue
                for aid in ready:pending.pop(aid,None)
                changed=True
            if not pending:batches.pop(key,None);changed=True
        if changed:self.store.save()

    def approve_latest(self, pid, body):
        """Explicit project-wide approval of the newest candidate for each drawable asset."""
        # Large candidate files are checked outside the database writer lock.
        # Revalidate their identity and file metadata before committing below.
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.project_write(pid) if scoped else self.store.lock):
            p=self.store.project(pid)
            key,digest,old=self._identity(pid,body,'approve_latest')
            if not old:
                self.store.expected(p,body)
                snapshots={aid:copy.deepcopy(choice) for aid,rec in self._project_media(pid)['assets'].items()
                           if (choice:=next((item for item in reversed(rec.get('candidates',[]))
                                            if item.get('status')!='REJECTED'),None)) is not None}
            else:snapshots={}
        checked={}
        for aid,candidate in snapshots.items():
            try:
                checked[aid]=(candidate,self._verified_file_stamp(candidate['relative_path'],candidate['sha256']),None)
            except (FlowError,OSError) as exc:
                checked[aid]=(candidate,None,exc if isinstance(exc,FlowError) else FlowError('MEDIA_FILE_MISSING','媒体文件尚未保存或已丢失。',422))
        with (self.store.project_write(pid) if scoped else self.store.lock):
            require_writable(self.store.root);p=self.store.project(pid)
            if scoped and self._project_media(pid).get('deferred_image_batches'):
                # Continuation needs the original project jobs and idempotency
                # records. It is rare and must retain the existing behavior.
                for row in self.store.connection.execute(self.store.JOB_SELECT+' WHERE j.project_id=?',(pid,)):
                    job=self.store.decode_job(row);self.store.state['jobs'][job['id']]=job;self.store.lock.local.readonly_job_ids.add(job['id'])
            key,digest,old=self._identity(pid,body,'approve_latest')
            if old:
                self._resume_deferred_images(p)
                return {'project':None if body.get('compact_result') else (self.engine._detail_from_db(p) if scoped else self.engine._detail(p)), 'version':p['version'],'summary':copy.deepcopy(old['summary']),'replayed':True}
            self.store.expected(p,body)
            mode=self._profile('image')['mode'];catalog=assets.catalog(p)
            # Context is scoped to this request, never shared between threads.
            view=copy.copy(self)
            try:view._library_context=assets.FingerprintContext(p)
            except (ValueError,TypeError):view._library_context=None
            view._library_prompt_cache={}
            records=self._project_media(pid)['assets']
            approved=[];skipped=[];changed=False
            ordered=sorted(p['assets'],key=lambda a: 0 if a.get('asset_type')=='CHARACTER' else 1)
            for asset in ordered:
                aid=asset.get('asset_id');available,_=assets.availability(asset,catalog)
                if mode=='real' and asset.get('asset_type')=='CHARACTER':continue
                if not available:continue
                record=records.get(aid,{});items=record.get('candidates',[])
                if not items:
                    skipped.append({'asset_id':aid,'reason':'没有候选图片'});continue
                candidate=next((item for item in reversed(items) if item.get('status')!='REJECTED'),None)
                if candidate is None:
                    skipped.append({'asset_id':aid,'reason':'候选图片均已拒绝'});continue
                try:
                    fingerprint=view._candidate_input(p,aid,candidate,mode)
                    checked_candidate,signature,file_error=checked.get(aid,(None,None,None))
                    if checked_candidate != candidate:
                        raise FlowError('ASSET_IMAGE_STALE','候选图片已变化，请刷新后重试。')
                    if file_error:raise file_error
                    path=self._file_exists(candidate['relative_path']);stat=path.stat()
                    if signature!=(stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns):
                        raise FlowError('MEDIA_FILE_CHANGED','媒体文件内容已变化，请重新检查。')
                    if fingerprint!=candidate['input_sha256'] or not self._candidate_mode_matches(candidate,mode):
                        raise FlowError('ASSET_IMAGE_STALE','最新候选图片已失效')
                except FlowError as exc:
                    skipped.append({'asset_id':aid,'reason':exc.message});continue
                except OSError:
                    skipped.append({'asset_id':aid,'reason':'媒体文件已丢失。'});continue
                other_approved = [item for item in items if item.get('id') != candidate['id'] and item.get('status') == 'APPROVED']
                if candidate.get('status')=='APPROVED' and record.get('selected_candidate_id')==candidate['id'] and not other_approved:
                    approved.append(aid);continue
                if not changed:
                    self.store.checkpoint(p,'media_review:approve_latest');changed=True
                for item in other_approved:
                    item['status']='PENDING_REVIEW'
                candidate['status']='APPROVED';candidate['reviewed_at']=time.time()
                record['selected_candidate_id']=candidate['id'];approved.append(aid)
            summary={'approved':approved,'skipped':skipped}
            self._state(True)['requests'][key]={'sha256':digest,'review':True,'summary':copy.deepcopy(summary)}
            self.store.save()
            self._resume_deferred_images(p)
            return {'project':None if body.get('compact_result') else (self.engine._detail_from_db(p) if scoped else self.engine._detail(p)), 'version':p['version'],'summary':summary,'replayed':False}

    def _uploaded_preview(self, item):
        """Return a displayable candidate without storing route URLs in the project."""
        return {**copy.deepcopy(item), 'url': self._url(item['relative_path'])}

    def upload_candidate(self, pid, asset_id, body):
        from PIL import Image, UnidentifiedImageError
        from .media_providers import MediaProvider
        encoded = body.get('data_base64')
        limit = 15 * 1024 * 1024
        if not isinstance(encoded, str) or len(encoded) > (limit + 2) // 3 * 4:
            raise FlowError('IMAGE_FILE_INVALID', '请选择不超过15MB的 PNG、JPEG 或 WebP 图片。', 422)
        try:
            raw = base64.b64decode(encoded, validate=True)
            if not raw or len(raw) > limit: raise ValueError()
            with Image.open(io.BytesIO(raw)) as image:
                if image.format not in ('PNG', 'JPEG', 'WEBP') or image.width * image.height > 40000000: raise ValueError()
                image.verify()
        except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError):
            raise FlowError('IMAGE_FILE_INVALID', '图片格式无效、损坏或尺寸过大。', 422)
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.project_write(pid) if scoped else self.store.lock):
            require_writable(self.store.root); p = self.store.project(pid)
            identity = {k:v for k,v in body.items() if k != 'data_base64'}
            identity.update(asset_id=asset_id, content_sha256=hashlib.sha256(raw).hexdigest())
            key, digest, old = self._identity(pid, identity, 'manual_image_upload')
            if old:
                record = self._project_media(pid)['assets'][asset_id]
                candidate = next(c for c in record['candidates'] if c['id'] == old['candidate_id'])
                return {'project': None if body.get('compact_result') else (self.engine._detail_from_db(p) if scoped else self.engine._detail(p)), 'version':p['version'], 'candidate': self._uploaded_preview(candidate), 'replayed': True}
            self.store.expected(p, body)
            mode = self._profile('image')['mode']
            if body.get('expected_provider_mode') != mode:
                raise FlowError('EXECUTION_MODE_CHANGED', '媒体模式已变化，请刷新后重试。', 409)
            fingerprint = self._manual_image_input(p,asset_id)
            cid = 'UPLOAD_' + uuid.uuid4().hex
            folder = self.store.root / 'media' / 'manual_upload' / cid
            folder.mkdir(parents=True, exist_ok=False)
            try:
                item = MediaProvider(data_root=self.store.root)._image(raw, folder)
            except (ValueError, OSError, Image.DecompressionBombError):
                import shutil
                shutil.rmtree(folder, ignore_errors=True)
                raise FlowError('IMAGE_FILE_INVALID', '图片无法处理。', 422)
            candidate = {**item, 'id': cid, 'candidate_id': cid, 'asset_id': asset_id,
                'source': 'manual_upload', 'provider_mode': mode, 'fixture': mode == 'fixture',
                'status': 'PENDING_REVIEW', 'input_sha256': fingerprint, 'fingerprint_kind':'manual_asset_v1', 'created_at': time.time()}
            self.store.checkpoint(p, 'manual_image_upload')
            record = self._project_media(pid, True)['assets'].setdefault(asset_id, {'candidates': [], 'selected_candidate_id': None})
            record['candidates'].append(candidate)
            self._state(True)['requests'][key] = {'sha256': digest, 'candidate_id': cid}
            self.store.save()
            return {'project': None if body.get('compact_result') else (self.engine._detail_from_db(p) if scoped else self.engine._detail(p)), 'version':p['version'], 'candidate': self._uploaded_preview(candidate), 'replayed': False}

    def _batch_receipt(self, pid, version, imported, failed, *, replayed):
        assets = self._project_media(pid)['assets']
        candidates = []
        for row in imported:
            record = assets.get(row['asset_id'], {})
            item = next((c for c in record.get('candidates',()) if c['id'] == row['candidate_id']), None)
            if item:
                candidates.append(self._uploaded_preview(item))
        return {'version':version, 'imported':copy.deepcopy(imported), 'failed':copy.deepcopy(failed),
                'candidates':candidates, 'replayed':replayed}

    def upload_candidate_batch(self,pid,body):
        """Import a small batch of user-matched images; never auto-approve."""
        from PIL import Image,UnidentifiedImageError
        from .media_providers import MediaProvider
        import shutil
        entries=body.get('images')
        if not isinstance(entries,list) or not 1<=len(entries)<=4:
            raise FlowError('IMAGE_BATCH_INVALID','每次上传须包含1至4张图片。',422)
        if any(not isinstance(x,dict) or not isinstance(x.get('data_base64'),str) or len(x['data_base64'])>(15*1024*1024+2)//3*4 for x in entries):
            raise FlowError('IMAGE_FILE_INVALID','图片数据无效或超过15MB。',422)
        identity={'request_id':body.get('request_id'),'expected_version':body.get('expected_version'),
            'expected_provider_mode':body.get('expected_provider_mode'),
            'images':[{'asset_id':x.get('asset_id'),'filename':x.get('filename'),'client_id':x.get('client_id'),
                'content_sha256':hashlib.sha256(x['data_base64'].encode('ascii',errors='replace')).hexdigest()} for x in entries]}
        with self.store.project_write(pid):
            require_writable(self.store.root);p=self.store.project(pid)
            key,digest,old=self._identity(pid,identity,'manual_image_batch')
            if old:return self._batch_receipt(pid,p['version'],old['imported'],old['failed'],replayed=True)
            self.store.expected(p,body);mode=self._profile('image')['mode']
            if body.get('expected_provider_mode')!=mode:raise FlowError('EXECUTION_MODE_CHANGED','媒体模式已变化，请刷新后重试。',409)
            initial={}
            for x in entries:
                aid=x.get('asset_id')
                if not isinstance(aid,str):raise FlowError('ASSET_NOT_DRAWABLE','资产编号无效。',422)
                initial[aid]=self._manual_image_input(p,aid)
        prepared=[];created=[];failed=[];committed=False
        try:
            for x in entries:
                aid=x['asset_id'];filename=str(x.get('filename') or '')[:255];client_id=x.get('client_id');folder=None
                try:
                    raw=base64.b64decode(x['data_base64'],validate=True)
                    if not raw or len(raw)>15*1024*1024:raise ValueError()
                    with Image.open(io.BytesIO(raw)) as image:
                        if image.format not in ('PNG','JPEG','WEBP') or image.width*image.height>40000000:raise ValueError()
                        image.verify()
                    cid='UPLOAD_'+uuid.uuid4().hex;folder=self.store.root/'media'/'manual_upload'/cid
                    folder.mkdir(parents=True,exist_ok=False);created.append(folder)
                    item=MediaProvider(data_root=self.store.root)._image(raw,folder)
                    prepared.append({**item,'id':cid,'candidate_id':cid,'asset_id':aid,'filename':filename,'import_client_id':client_id,
                        'source':'manual_upload','provider_mode':mode,'fixture':False,'status':'PENDING_REVIEW',
                        'input_sha256':initial[aid],'fingerprint_kind':'manual_asset_v1','created_at':time.time()})
                except (ValueError,OSError,UnidentifiedImageError,Image.DecompressionBombError):
                    if folder is not None and folder in created:
                        shutil.rmtree(folder,ignore_errors=True);created.remove(folder)
                    failed.append({'asset_id':aid,'filename':filename,'client_id':client_id,'reason':'图片无效、损坏或超过大小限制。'})
            with self.store.project_write(pid):
                require_writable(self.store.root);p=self.store.project(pid)
                key,digest,old=self._identity(pid,identity,'manual_image_batch')
                if old:return self._batch_receipt(pid,p['version'],old['imported'],old['failed'],replayed=True)
                self.store.expected(p,body)
                if self._profile('image')['mode']!=mode:raise FlowError('EXECUTION_MODE_CHANGED','媒体模式已变化，请刷新后重试。',409)
                if any(self._manual_image_input(p,aid)!=value for aid,value in initial.items()):raise FlowError('ASSET_IMAGE_STALE','资产定义已变化，请重新匹配图片。',409)
                if prepared:self.store.checkpoint(p,'manual_image_batch')
                records=self._project_media(pid,True)['assets']
                for candidate in prepared:
                    records.setdefault(candidate['asset_id'],{'candidates':[],'selected_candidate_id':None})['candidates'].append(candidate)
                imported=[{'asset_id':c['asset_id'],'candidate_id':c['id'],'filename':c['filename'],'client_id':c.get('import_client_id')} for c in prepared]
                self._state(True)['requests'][key]={'sha256':digest,'imported':imported,'failed':failed}
                result=self._batch_receipt(pid,p['version'],imported,failed,replayed=False)
                self.store.save()
            committed=True
            return result
        finally:
            if not committed:
                for folder in created:
                    if folder.is_relative_to(self.store.root/'media'/'manual_upload'):shutil.rmtree(folder,ignore_errors=True)

    def review(self, pid, asset_id, candidate_id, body):
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.project_write(pid) if scoped else self.store.lock):
            require_writable(self.store.root); p = self.store.project(pid)
            if scoped and self._project_media(pid).get('deferred_image_batches'):
                self.store.load_scoped_jobs(project_id=pid)
            action = body.get('action') or {'APPROVED': 'approve', 'REJECTED': 'reject'}.get(body.get('status'))
            identity_body = {**body, 'asset_id': asset_id, 'candidate_id': candidate_id}
            key, digest, old = self._identity(pid, identity_body, 'review')
            if old:
                if action!='reject':self._resume_deferred_images(p)
                return {'project': None if body.get('compact_result') else (self.engine._detail_from_db(p) if scoped else self.engine._detail(p)), 'version':p['version'], 'asset': self._asset_row(p, assets.catalog(p)[asset_id], self._profile('image')['mode']), 'replayed': True}
            self.store.expected(p, body)
            if action not in ('approve', 'reject', 'select'): raise FlowError('INVALID_REVIEW_ACTION', '请选择批准、拒绝或选用。', 422)
            record = self._project_media(pid)['assets'].get(asset_id, {})
            candidate = next((c for c in record.get('candidates', []) if c['id'] == candidate_id), None)
            if not candidate: raise FlowError('CANDIDATE_NOT_FOUND', '候选图片不存在。', 404)
            mode = self._profile('image')['mode']
            if action != 'reject':
                current = self._candidate_input(p,asset_id,candidate,mode); self._file(candidate['relative_path'], candidate['sha256'])
                if current != candidate['input_sha256'] or not self._candidate_mode_matches(candidate,mode): raise FlowError('ASSET_IMAGE_STALE', '候选图输入或模式已变化，不能选用。', 409)
                if action == 'select' and candidate['status'] != 'APPROVED': raise FlowError('CANDIDATE_NOT_APPROVED', '只可选用已批准候选。', 422)
            self.store.checkpoint(p, 'media_review:' + action)
            if action != 'reject':
                for item in record.get('candidates', []):
                    if item.get('id') != candidate_id and item.get('status') == 'APPROVED':
                        item['status'] = 'PENDING_REVIEW'
            candidate['status'] = 'REJECTED' if action == 'reject' else 'APPROVED'; candidate['reviewed_at'] = time.time()
            if action != 'reject': record['selected_candidate_id'] = candidate_id
            elif record.get('selected_candidate_id') == candidate_id: record['selected_candidate_id'] = None
            self._state(True)['requests'][key] = {'sha256': digest, 'review': True}
            self.store.save()
            if action!='reject':self._resume_deferred_images(p)
            return {'project': None if body.get('compact_result') else (self.engine._detail_from_db(p) if scoped else self.engine._detail(p)), 'version':p['version'], 'asset': self._asset_row(p, assets.catalog(p)[asset_id], mode), 'replayed': False}

    def _segments(self, p, eid, mode, selected_cache=None, shared=None, *, project_speech=True):
        board = p.get('storyboards', {}).get(eid)
        if not board: return [], [problem('STORYBOARD_REQUIRED', '需要先保存本集完整分镜。', episode_id=eid)]
        issues = []
        if board.get('input_stale'):
            issues.append(problem('STORYBOARD_INPUT_STALE','本集分镜的剧本、场次或引用资产已变化，请更新本集分镜。',episode_id=eid))
        from . import visual_style
        if visual_style.legacy_storyboard_style_stale(p,board):
            issues.append(problem('STORYBOARD_STYLE_STALE','历史分镜的画风来源未确认，请核对后更新。',episode_id=eid))
        if not p['draft'].get('confirmed'):
            issues.append(problem('DRAFT_UNCONFIRMED', '当前制作稿尚未确认。'))
        if not visual_style.storyboard_current(p,eid,board) and not board.get('input_stale') and not visual_style.legacy_storyboard_style_stale(p,board):
            issues.append(problem('STORYBOARD_STALE', '分镜与当前确认稿版本不一致。'))
        source_job = self.store.state['jobs'].get(board.get('summary', {}).get('job_id') or board.get('source_job_id'), {})
        seen = set()
        while source_job.get('kind') in ('storyboard_edit', 'storyboard_recovery') and source_job.get('source_job_id') and source_job.get('id') not in seen:
            seen.add(source_job.get('id')); source_job = self.store.state['jobs'].get(source_job['source_job_id'], {})
        real_storyboard = (source_job.get('kind') == 'storyboard' and source_job.get('project_id') == p['id']
                           and source_job.get('episode_id') == eid and source_job.get('provider_identity', {}).get('mode') == 'real')
        if mode == 'real' and not (real_storyboard or _reviewed_agent_storyboard(p, eid, board)):
            issues.append(problem('REAL_STORYBOARD_REQUIRED', '真实视频需要真实文本流程来源的已保存分镜，fixture结果不可用于真实视频。'))
        technical = board.get('technical', {}); rows = technical.get('segments', [])
        if not isinstance(rows, list) or not rows: return [], issues + [problem('STORYBOARD_REQUIRED', '保存分镜缺少segments。')]
        native_request = native.storyboard_request(p, eid, shared=shared)
        payload = native_request['payload']
        from .scene_reference_integrity import scene_enclosures
        scenes = p.get('relationships', {}).get('episodes', {}).get(eid, {}).get('scenes', ())
        enclosures = scene_enclosures(payload.get('source_units', ()), scenes)
        bindings = {b['binding_ref']: b for b in payload.get('visual_binding_directory', [])}
        turns = {t['turn_ref']: t for t in payload.get('required_dialogue', [])}
        from .storyboard_repair import brisk_turns
        brisk=brisk_turns(payload)
        result = []
        photo_fixes = photo_redirects(scenes, turns)
        selected_images = selected_cache if selected_cache is not None else {}
        by_id = assets.catalog(p)
        from . import storyboard_expansion as expansion
        from .video_reference_binding import (
            ADAPTIVE_BUDGET_POLICIES, BUDGET_POLICY, LEGACY_BUDGET_POLICY, catalog_text_appearance,
            locked_reference_issues, prepare_locked_reference_check,
            render_reference_budget, require_shot_images,
        )
        locked_reference_check = (prepare_locked_reference_check(native_request, p, eid)
                                  if board.get('contract') == expansion.PLAN_CONTRACT else None)
        projection = None
        reference_budget_policy=board.get('reference_budget_policy',LEGACY_BUDGET_POLICY)
        locked_adaptive_budget=board.get('reference_budget_policy') in ADAPTIVE_BUDGET_POLICIES
        for index, item in enumerate(rows):
            adaptive_budget=locked_adaptive_budget
            sid = item.get('segment_id') or f'SEG{index + 1:04d}'; segment = item.get('segment', item)
            original_segment = segment; audit_mapping = None; audit_projection_error = None
            missing = copy.deepcopy(issues); ids = []; dialogue = []; used_bindings = []; voice_details = []; text_people = []; offscreen_people = []; text_props={}
            if board.get('contract')==expansion.PLAN_CONTRACT:
                expanded=expansion.materialize_if_current(p,eid,sid,segment,payload)
                if expanded is not None:
                    segment=expanded
                else:
                    missing.append(problem('VIDEO_PROMPT_EXPANSION_REQUIRED','本段导演分镜已锁定，视频提示词待展开。',segment_id=sid))
            segment = render_segment(segment, turns, bindings, photo_fixes)
            if type(segment.get('duration')) not in (int, float) or segment.get('duration') != 10:
                missing.append(problem('SEGMENT_DURATION_INVALID', '视频段必须为10秒。'))
            for shot in segment.get('shots', []):
                from .storyboard_source_bindings import binding_mentions
                _, offscreen_refs = binding_mentions(shot.get('director_plan'))
                for ref in sorted(offscreen_refs):
                    binding = bindings.get(ref)
                    if not binding and any(a.get('asset_id') == ref and a.get('asset_type') == 'CHARACTER' for a in p.get('assets', [])):
                        # An off-camera identity has no image/look requirement.
                        if ref not in offscreen_people:offscreen_people.append(ref)
                        continue
                    if not binding:
                        missing.append(problem('OFFSCREEN_BINDING_MISSING', '画外人物技术引用不存在。', binding_ref=ref))
                    elif binding not in used_bindings:
                        # Identity context only; never append a reference image
                        # or create a speaking turn for an off-camera mention.
                        used_bindings.append(copy.deepcopy(binding))
                for visible in shot.get('visible_characters', []):
                    binding = bindings.get(visible.get('binding_ref'))
                    if not binding or not binding.get('look_ref'):
                        approval=self._project_media(p['id']).get('text_person_approvals',{}).get(eid,{}).get(sid,{}).get(visible.get('binding_ref'),{})
                        speaker_refs={turns.get(line.get('turn_ref'),{}).get('speaker_ref') for sh in segment.get('shots',[]) for line in sh.get('dialogue',[])}
                        if binding and approval.get('person_ref')==binding.get('person_ref') and isinstance(approval.get('description'),str) and approval['description'].strip() and binding.get('person_ref') not in speaker_refs:
                            if binding not in used_bindings:used_bindings.append(copy.deepcopy(binding))
                            person={'person_ref':binding['person_ref'],'look_ref':None,'text_description':approval['description']}
                            if person not in text_people:text_people.append(person)
                        else:missing.append(problem('BINDING_REFERENCE_MISSING', '分镜人物造型技术引用不存在。', binding_ref=visible.get('binding_ref')))
                    else:
                        ids.append(binding['look_ref'])
                        if binding not in used_bindings: used_bindings.append(copy.deepcopy(binding))
                if shot.get('scene_image_required'): ids.append(shot.get('scene_ref'))
                ids.extend(shot.get('prop_refs', []))
                for line in shot.get('dialogue', []):
                    turn = turns.get(line.get('turn_ref'))
                    if turn is None: missing.append(problem('DIALOGUE_REFERENCE_MISSING', '对白turn_ref不存在。', turn_ref=line.get('turn_ref')))
                    else:
                        text = turn.get('text', turn.get('spoken_text', '')); start = line.get('part_start', 0); end = line.get('part_end', len(text))
                        if type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(text): missing.append(problem('DIALOGUE_RANGE_INVALID', '对白引用范围无效。'))
                        else:
                            from .character_audio import line_voice
                            merged = _materialize_dialogue_line(turn, line, text, start, end)
                            if turn.get('source_listener', {}).get('group'):
                                merged['source_listener_group'] = True
                            matches = [bindings.get(v.get('binding_ref')) for v in shot.get('visible_characters', [])]
                            matches = [b for b in matches if b and b.get('person_ref') == merged.get('speaker_ref')]
                            # Multiple possible appearances are ambiguous; do not guess.
                            detail = line_voice(p, merged, matches[0] if len(matches) == 1 and merged.get('voice_mode') not in ('offscreen', 'off_screen', 'internal', 'voiceover', 'voice_over') and merged.get('delivery') != 'off_screen' else None)
                            merged['_voice_stage'] = detail['stage_id']; detail['turn_ref'] = merged.get('turn_ref')
                            dialogue.append(merged); voice_details.append(detail)
            from .character_audio import CharacterAudio, visible_source_speaker
            from .video_six_fields import dialogue_continuity, resolved_speakers
            _, continuous_voices = dialogue_continuity(segment.get('shots', []), dialogue, voice_details)
            audible_lines = [
                {**line, '_voice_stage': continuous_voices[index]['stage_id']} if index in continuous_voices else dict(line)
                for index, line in enumerate(dialogue) if line.get('delivery') != 'visual_only'
            ]
            offset = 0
            invalid_dialogue = any(m.get('code') in ('DIALOGUE_REFERENCE_MISSING','DIALOGUE_RANGE_INVALID') for m in missing)
            for shot in ([] if invalid_dialogue else segment.get('shots', [])):
                visible = [bindings.get(v.get('binding_ref')) for v in shot.get('visible_characters', [])]
                count = len(shot.get('dialogue', []))
                for line in dialogue[offset:offset + count]:
                    owner = visible_source_speaker(line, visible, by_id)
                    if owner != line.get('speaker_ref'):
                        line['_resolved_speaker_ref'] = owner
                offset += count
            resolved_speakers(segment.get('shots', []), dialogue)
            from .h3_staged.policy import MAX_IMAGE_REFERENCES
            original_image_count = len(dict.fromkeys(ids))
            if original_image_count > MAX_IMAGE_REFERENCES:
                try:
                    # The frozen native projections derive the exact selected image
                    # union from the response's appearance candidates and bindings.
                    from storyboard_v4_wire import build_snapshot
                    from storyboard_v47_turns import expand as expand_turns
                    from storyboard_v46_wire_projection import expand as expand_bindings
                    from storyboard_v42_references import expand as expand_references
                    if projection is None:
                        snapshot = build_snapshot(native_request['context'])
                        from . import dialogue_supplement
                        if dialogue_supplement.active(p, eid):
                            dialogue_supplement.update_reference_snapshot(snapshot, payload)
                        projection_input = copy.deepcopy(technical)
                        if board.get('contract') == expansion.PLAN_CONTRACT:
                            # Reference projection consumes legacy-shaped copies only;
                            # unavailable descriptions never influence reference choice.
                            for part_index, part in enumerate(projection_input.get('segments', [])):
                                part_sid=part.get('segment_id') or f'SEG{part_index+1:04d}'
                                planned=part.get('segment',part)
                                projected=expansion.materialize_if_current(p,eid,part_sid,planned,payload)
                                if projected is None:
                                    projected=copy.deepcopy(planned)
                                    for sh in projected.get('shots',[]):
                                        sh.pop('director_plan',None);sh['video_direction']=''
                                    projected['video_prompt_fields']={'summary':'','retention_analysis':'','overall_soundscape':'','non_diegetic_music':'N/A'}
                                # Legacy reference projection has a strict wire shape;
                                # keep the authoritative plan only on the render copy.
                                for sh in projected.get('shots',[]): sh.pop('director_plan',None)
                                if 'segment' in part: part['segment']=projected
                                else: projection_input['segments'][part_index]=projected
                        for part in projection_input.get('segments', []):
                            for shot in part.get('segment', part).get('shots', []):
                                shot.setdefault('visible_characters', [])
                                shot.setdefault('prop_refs', [])
                                for line in shot.setdefault('dialogue', []):
                                    for key in ('voice_stage', 'voice_gender', 'voice_evidence_ref', 'addressee_ref'): line.pop(key, None)
                        ordered_speech=any('start' not in line and 'end' not in line
                                           for part in projection_input.get('segments', [])
                                           for shot in part.get('segment', part).get('shots', [])
                                           for line in shot.get('dialogue', []))
                        expanded, turn_projection = expand_turns(projection_input, snapshot['turn_ledger'], ordered_speech=ordered_speech)
                        expanded, _ = expand_bindings(expanded, snapshot['binding_directory'])
                        projection = (expanded, turn_projection, snapshot)
                    expanded, turn_projection, snapshot = projection
                    scoped = {**expanded, 'segments': [expanded['segments'][index]]}
                    scoped_turns = {'segments': [turn_projection['segments'][index]]}
                    budget,adaptive_budget=render_reference_budget(
                        segment,used_bindings,by_id,dialogue,adaptive=adaptive_budget,
                        limit=snapshot['wire']['image_reference_limit'],policy=reference_budget_policy)
                    required=budget['required']
                    crowd_text_pairs=budget['crowd_text_pairs']
                    text_props=dict(budget['text_props'])
                    support_looks=set(budget['support_looks'])
                    selected, mapping = expand_references(
                        scoped, snapshot, native_request['context'], turn_projection=scoped_turns,
                        required_images_by_segment={0: required}, describe_locked_look=catalog_text_appearance,
                        excluded_images_by_segment={0: set(text_props) | support_looks})
                    master = {r['text_ref']: r for r in selected['text_only_people']}
                    master.update(snapshot['locked'])
                    mapped = mapping['segments'][0]
                    resolved_images = mapped['selected_image_union']
                    if len(resolved_images) > MAX_IMAGE_REFERENCES:
                        raise ValueError(f'最终参考图超过视频端 {MAX_IMAGE_REFERENCES} 张上限。')
                    projected_text_people = []
                    for key in mapped['text_only_person_refs']:
                        descriptor = master[key]
                        identity = snapshot['text_keys'][key]
                        pair = (identity['person_ref'], identity['look_ref'])
                        projected_text_people.append({'person_ref': identity['person_ref'], 'look_ref': identity['look_ref'],
                                                      'text_description': descriptor['text_description'],
                                                      **({'crowd_reference': True} if pair in crowd_text_pairs else {}),
                                                      **({'budget_text_support': True} if pair[1] in support_looks else {})})
                    audit_mapping = {**mapped, 'text_only_prop_refs':list(text_props)}
                    if text_props or support_looks:
                        audit_mapping['selection']='budget_props_then_support'
                    ids = resolved_images
                    text_people.extend(projected_text_people)
                except (KeyError, ValueError, TypeError, IndexError) as exc:
                    audit_projection_error = str(exc)
                    # The source references remain visible in the audit. An
                    # unsuccessful projection has no final image selection.
                    ids = []; text_props={}
                    if getattr(exc, 'code', None) == 'R42_REQUIRED_REFERENCE_CAPACITY':
                        missing.append(problem('VIDEO_REQUIRED_IMAGE_CAPACITY', str(exc)))
                    else:
                        missing.append(problem('VIDEO_REFERENCE_PROJECTION_FAILED', '无法安全确定超限图片和文字人物，请检查原分镜引用：'+str(exc)))
            references = []
            for aid in dict.fromkeys(ids):
                asset = by_id.get(aid)
                if not asset or asset.get('asset_type') not in ('LOOK', 'LOCATION', 'PROP'):
                    missing.append(problem('VIDEO_ASSET_REFERENCE_INVALID', '视频引用必须指向已登记LOOK、LOCATION或PROP。', asset_id=aid)); continue
                if aid not in selected_images:selected_images[aid] = self._selected(p, aid, mode)
                candidate, error = selected_images[aid]
                if error: missing.append(error)
                else: references.append(self._reference(candidate))
            if not references and not audit_projection_error:
                missing.append(problem('VIDEO_REFERENCE_REQUIRED', '本段至少需要一张已批准参考图。'))
            audio_service = CharacterAudio(self)
            legacy_audio, legacy_audio_issues = audio_service.references(p, audible_lines, legacy=True)
            legacy_missing = missing + legacy_audio_issues
            audio_references, audio_issues = audio_service.references(p, [
                {**line, 'speaker_ref': line.get('_resolved_speaker_ref', line.get('speaker_ref'))}
                for line in dialogue if line.get('delivery') != 'visual_only'
            ])
            missing.extend(audio_issues)
            if (audio_references or legacy_audio) and mode == 'real':
                video_profile=self._profile('video')
                if not video_profile.get('supports_audio_references',video_profile.get('protocol')=='minimax-h3'):
                    issue = problem('AUDIO_PROVIDER_UNSUPPORTED', '当前视频接口尚未接入角色音频引用，请使用支持音频引用的H3接口。')
                    if audio_references: missing.append(issue)
                    if legacy_audio: legacy_missing.append(issue)
            from .video_constraints import VERSION as CONSTRAINTS_VERSION
            from .video_six_fields import FINGERPRINT_CONTRACT as VIDEO_COMPILER_VERSION
            fingerprint_segment = copy.deepcopy(segment)
            if board.get('contract') == expansion.PLAN_CONTRACT:
                # The locked plan is already included in board's fingerprint;
                # preserve the pre-renderer input identity for completed videos.
                for shot in fingerprint_segment.get('shots', []): shot.pop('director_plan', None)
            board_context=expansion.segment_context(p,eid,sid,payload) if board.get('contract')==expansion.PLAN_CONTRACT else None
            if board_context is not None:
                board_context=expansion.saved_segment_context(board,board_context)
            board_input=expansion.context_fingerprint(board_context) if board_context is not None else board
            fingerprint_input = {'constraints_version': CONSTRAINTS_VERSION, 'compiler_version': VIDEO_COMPILER_VERSION, 'board': board_input, 'segment_id': sid, 'segment': fingerprint_segment, 'mode': mode, 'references': references,
                                         **({'video_aspect':'9:16'} if p.get('video_aspect')=='9:16' else {}),
                                         **({'style_snapshot':visual_style.snapshot(p)} if p.get('visual_style_revision',1)>1 else {}),
                                         **({'text_people': text_people} if text_people else {}),
                                         **({'text_props':text_props} if text_props else {}),
                                         **({'voice_details': voice_details} if any('voice_stage' in d for d in dialogue) and any(v['stage_id'] != 'unknown' or v['gender'] != 'unknown' for v in voice_details) else {})}
            legacy_base = native.digest({**fingerprint_input, **({'audio_references': legacy_audio} if legacy_audio else {})})
            resolved = [d.get('_resolved_speaker_ref') for d in dialogue]
            if audio_references or any(resolved):
                fingerprint = native.digest({**fingerprint_input, 'audio_binding': 'character_identity',
                                             'audio_references': audio_references, 'resolved_speakers': resolved})
            else:
                fingerprint = native.digest(fingerprint_input)
            base_fingerprint=fingerprint
            override=p.get('video_prompt_overrides',{}).get(eid,{}).get(sid)
            legacy_fingerprint = legacy_base
            if override and override.get('base_input_sha256') == legacy_base:
                legacy_fingerprint = native.digest({'base_input_sha256':legacy_base,'manual_prompt':override['text']})
                if base_fingerprint != legacy_base:
                    override = {**override, 'base_input_sha256': base_fingerprint}
            elif override:
                legacy_missing.append(problem('VIDEO_PROMPT_EDIT_STALE','分镜或参考资料已变化。'))
            if override:
                if override.get('base_input_sha256')!=base_fingerprint:
                    missing.append(problem('VIDEO_PROMPT_EDIT_STALE','分镜或参考资料已变化，请重新核对并保存本段提示词。'))
                else:
                    fingerprint=native.digest({'base_input_sha256':base_fingerprint,'manual_prompt':override['text']})
            # A new rendering policy versions new requests without relabelling
            # or invalidating the exact frozen inputs of historical videos.
            from .video_reference_binding import POLICY as REFERENCE_POLICY, has_legacy_ordinals, restore_legacy_ordinals
            pre_reference_fingerprint=fingerprint;pre_reference_base=base_fingerprint
            pre_reference_missing=copy.deepcopy(missing)
            if locked_reference_check is not None:
                missing.extend(locked_reference_issues(segment, locked_reference_check, by_id))
            frozen_reference=None
            if has_legacy_ordinals(segment):
                frozen_reference=self._frozen_reference_wire(p['id'],eid,sid,segment)
                try:restore_legacy_ordinals(segment,frozen_reference)
                except ValueError as exc:missing.append(problem('VIDEO_LEGACY_REFERENCE_UNRESOLVED',str(exc)))
            base_fingerprint=native.digest({'reference_policy':REFERENCE_POLICY,'input_sha256':pre_reference_base,
                                            'frozen_reference':frozen_reference})
            if override and override.get('base_input_sha256')==base_fingerprint:
                missing=[m for m in missing if m.get('code')!='VIDEO_PROMPT_EDIT_STALE']
                pre_reference_missing=[m for m in pre_reference_missing if m.get('code')!='VIDEO_PROMPT_EDIT_STALE']
                pre_reference_fingerprint=native.digest({'base_input_sha256':pre_reference_base,'manual_prompt':override['text']})
                legacy_missing=[m for m in legacy_missing if m.get('code')!='VIDEO_PROMPT_EDIT_STALE']
                legacy_fingerprint=native.digest({'base_input_sha256':legacy_base,'manual_prompt':override['text']})
            if override and override.get('base_input_sha256')==pre_reference_base:
                override={**override,'base_input_sha256':base_fingerprint}
            fingerprint=(native.digest({'base_input_sha256':base_fingerprint,'manual_prompt':override['text']})
                         if override and override.get('base_input_sha256')==base_fingerprint else base_fingerprint)
            advisory_variants=[]
            if board_context is not None:
                board_inputs=[board_input,*sorted(expansion._context_fingerprints(board_context)-{board_input})]
                original_override=p.get('video_prompt_overrides',{}).get(eid,{}).get(sid)
                advisory_variants,valid_override=_video_fingerprint_variants(fingerprint_input,board_inputs,
                    audio_references,legacy_audio,resolved,frozen_reference,original_override)
                if valid_override:
                    canonical=advisory_variants[0]
                    base_fingerprint=canonical['_base_input_sha256'];fingerprint=canonical['input_sha256']
                    pre_reference_base=canonical['_pre_reference_base_input_sha256']
                    pre_reference_fingerprint=canonical['_pre_reference_input_sha256']
                    legacy_base=canonical['_legacy_base_input_sha256'];legacy_fingerprint=canonical['_legacy_input_sha256']
                    override={**original_override,'base_input_sha256':base_fingerprint}
                    missing=[m for m in missing if m.get('code')!='VIDEO_PROMPT_EDIT_STALE']
                    pre_reference_missing=[m for m in pre_reference_missing if m.get('code')!='VIDEO_PROMPT_EDIT_STALE']
                    legacy_missing=[m for m in legacy_missing if m.get('code')!='VIDEO_PROMPT_EDIT_STALE']
            from .video_reference_audit import safe_audit
            audit_result = safe_audit(original_segment, bindings, references, text_people, by_id, audit_mapping,
                                      audit_projection_error, original_image_count)
            from .video_constraints import screen_actions
            if not audit_projection_error:
                try:require_shot_images(segment,references,used_bindings,by_id,dialogue,text_people=text_people,text_props=text_props,adaptive=adaptive_budget,policy=reference_budget_policy)
                except ValueError as exc:missing.append(problem('REQUIRED_SHOT_IMAGE_MISSING',str(exc)))
            result.append({'segment_id': sid, '_screen_actions':screen_actions(payload,segment), '_source_actions':board.get('source_actions_by_shot',{}).get(str(index+1),{}), 'duration': 10, 'ready': not missing, 'missing': missing, 'references': references, 'reference_audit': audit_result,
                           'audio_references': audio_references,
                           'input_sha256': fingerprint, '_base_input_sha256':base_fingerprint, '_prompt_override':copy.deepcopy(override), '_segment': copy.deepcopy(segment), '_dialogue': dialogue,
                           **({'_brisk_turns':sorted(local_brisk)} if (local_brisk:=brisk.intersection(d.get('turn_ref') for d in dialogue)) else {}),
                           '_legacy_input_sha256': legacy_fingerprint, '_legacy_base_input_sha256': legacy_base,
                           '_legacy_missing': legacy_missing, '_legacy_audio_references': legacy_audio,
                           '_pre_reference_input_sha256':pre_reference_fingerprint,'_pre_reference_base_input_sha256':pre_reference_base,
                           '_pre_reference_missing':pre_reference_missing,'_frozen_reference_wire':frozen_reference,
                           **({'_advisory_fingerprint_variants':advisory_variants} if advisory_variants else {}),
                           '_person_roster':copy.deepcopy(payload.get('person_roster') or []),
                           '_binding_directory': used_bindings, '_voice_details': voice_details, '_scene_enclosures': enclosures, **({'_text_people': text_people, '_text_props':text_props,'_adaptive_budget':adaptive_budget} if text_people or text_props or adaptive_budget else {}),
                           **({'_reference_budget_policy': BUDGET_POLICY} if reference_budget_policy==BUDGET_POLICY else {}),
                           **({'_offscreen_people': offscreen_people} if offscreen_people else {})})
        from .dialogue_continuation import clip_links
        if project_speech:
            self._project_speech_bridges(p, result, turns, bindings)
        links = clip_links([row['_segment'] for row in result], [row['segment_id'] for row in result])
        from .speaker_voice_gender import episode_cast
        casting = episode_cast(result)
        for row in result:
            row['_clip_speech_links'] = links.get(row['segment_id'], {})
            row['_episode_casting'] = casting
        return result, issues

    def _project_speech_bridges(self, project, rows, turns, bindings):
        """Prepare a consistent fresh render without editing historical plans or saved requests."""
        from .character_audio import CharacterAudio
        from .dialogue_continuation import bridge_moves

        moves = bridge_moves([row['_segment'] for row in rows], turns, bindings)
        if not moves:
            return
        audio = CharacterAudio(self)
        affected = set()
        for move in reversed(moves):
            donor = rows[move.origin.segment]
            target = rows[move.target_segment]
            if any(issue.get('code') != 'VIDEO_PROMPT_EDIT_STALE'
                   for row in (donor, target) for issue in row['missing']):
                continue
            shots = donor['_segment']['shots']
            index = sum(len(shot.get('dialogue', ())) for shot in shots[:move.origin.shot]) + move.origin.line
            line = donor['_dialogue'][index]
            if (line.get('_resolved_speaker_ref') not in (None, line.get('speaker_ref'))
                    or target['_dialogue']):
                continue
            remaining = donor['_dialogue'][:index] + donor['_dialogue'][index+1:]
            donor_audio, donor_issues = audio.references(project, [
                {**part, 'speaker_ref':part.get('_resolved_speaker_ref', part.get('speaker_ref'))}
                for part in remaining if part.get('delivery') != 'visual_only'
            ])
            target_audio, target_issues = audio.references(project, [line])
            if donor_issues or target_issues:
                continue
            target['_segment']['shots'][move.target_shot].setdefault('dialogue', []).append(
                shots[move.origin.shot]['dialogue'].pop(move.origin.line)
            )
            donor['_dialogue'] = remaining
            target['_dialogue'] = [line]
            target['_voice_details'] = [donor['_voice_details'].pop(index)]
            donor['audio_references'] = donor_audio
            target['audio_references'] = target_audio
            affected.update((move.origin.segment, move.target_segment))
        for index in affected:
            row = rows[index]
            old_base = row['_base_input_sha256']
            base = native.digest({'dialogue_bridge_of':old_base, 'dialogue':row['_dialogue'],
                                  'speech_shots':[s.get('dialogue', []) for s in row['_segment']['shots']],
                                  'audio_references':row['audio_references']})
            override = row['_prompt_override']
            if override and override.get('base_input_sha256') in (old_base, base):
                row['_prompt_override'] = override = {**override, 'base_input_sha256':base}
                row['missing'] = [issue for issue in row['missing'] if issue['code'] != 'VIDEO_PROMPT_EDIT_STALE']
            row['_base_input_sha256'] = base
            row['input_sha256'] = (native.digest({'base_input_sha256':base, 'manual_prompt':override['text']})
                                   if override and override.get('base_input_sha256') == base else base)
            row['_advisory_fingerprint_variants'] = []
            row['_pre_reference_missing'] = row['_legacy_missing'] = [True]
            row['ready'] = not row['missing']

    def preflight(self, pid, episode_id):
        if not getattr(self.store.lock.local,'depth',0):
            return self.videos(pid,episode_id,compact=True,preflight_only=True)
        return self._preflight_locked(pid,episode_id)

    def _display_references(self, references, names, project_media=None):
        rows=[]
        for number, ref in enumerate(references, 1):
            path=ref.get('relative_path')
            if not isinstance(path,str) or not path.startswith('media/'):
                continue
            aid=ref.get('asset_id')
            candidates=(project_media or {}).get('assets',{}).get(aid,{}).get('candidates',[])
            candidate=next((c for c in candidates if c['id']==ref.get('candidate_id') and c.get('relative_path')==path),{})
            thumbnail=candidate.get('thumbnail_relative_path')
            rows.append({**ref,'picture_number':number,'asset_name':names.get(aid) or aid,'url':self._url(path),
                         **({'thumbnail_url':self._url(thumbnail)} if isinstance(thumbnail,str) and thumbnail.startswith('media/') else {})})
        return rows

    def _public_segments(self, p, rows):
        names={aid: a.get('name') for aid,a in assets.catalog(p).items()}
        project_media=self._project_media(p['id'])
        return [{**{k:v for k,v in row.items() if not k.startswith('_')},
                 'references':self._display_references(row.get('references',[]),names,project_media)} for row in rows]

    @staticmethod
    def _matching_video_variant(row, job):
        fingerprint = job.get('media_fingerprint')
        if not row:return None
        for variant in [row,*row.get('_advisory_fingerprint_variants',[])]:
            if row['ready'] and variant.get('input_sha256')==fingerprint:
                return variant,'current'
            if (not job.get('reference_binding_policy') and not row.get('_pre_reference_missing',[True])
                    and variant.get('_pre_reference_input_sha256')==fingerprint):
                return variant,'pre_reference'
            if (not job.get('voice_binding_policy') and not row.get('_legacy_missing',[True])
                    and variant.get('_legacy_input_sha256')==fingerprint):
                return variant,'legacy'
        return None

    @staticmethod
    def _video_matches(row,job):
        return MediaService._matching_video_variant(row,job) is not None

    @staticmethod
    def _video_input_fingerprints(row):
        return {variant.get(field) for variant in [row,*row.get('_advisory_fingerprint_variants',[])]
                for field in ('input_sha256','_pre_reference_input_sha256','_legacy_input_sha256')
                if variant.get(field)}

    def _frozen_reference_wire(self,pid,eid,sid,segment):
        """Bounded exact historical snapshots, never infer an old image order."""
        from .video_reference_binding import validate_directory
        rows=self.store.connection.execute("""SELECT json_extract(document,'$.request') request FROM jobs
            WHERE project_id=? AND kind='media_video'
              AND json_extract(document,'$.episode_id')=? AND json_extract(document,'$.segment_id')=?
            ORDER BY json_extract(document,'$.created_at') DESC,id DESC LIMIT 8""",(pid,eid,sid)).fetchall()
        for row in rows:
            try:
                request=json.loads(row['request']);assembly=request.get('prompt_assembly',{});raw=assembly.get('raw_prompt')
                frozen=assembly.get('legacy_reference_wire') or (json.loads(raw) if isinstance(raw,str) else None)
                if not isinstance(frozen,dict) or frozen.get('segment')!=segment:continue
                references=frozen.get('_frozen_references',request.get('references',[]))
                validate_directory(references,frozen.get('image_directory',[]),frozen.get('visual_binding_directory',[]))
                frozen['_frozen_references']=copy.deepcopy(references)
                return frozen
            except (ValueError,TypeError,KeyError):continue
        return None

    def _tail_frame_source(self, p, episode_id, rows, index, jobs, *, automatic=False, batch_request_id=None):
        from .video_tail_continuity import continuous_scene, source_record
        from .uniform_visual_rules import legacy_duty_frame_risk, navy_vehicle_shots

        if not index:
            raise FlowError('TAIL_FRAME_NO_PREVIOUS_SEGMENT', '本集首段没有可接续的上一段。', 422)
        previous, current = rows[index - 1:index + 1]
        scenes = p.get('relationships', {}).get('episodes', {}).get(episode_id, {}).get('scenes', [])
        if not continuous_scene(previous['_segment'], current['_segment'], scenes):
            raise FlowError('TAIL_FRAME_SCENE_CHANGED', '当前首镜与上一段末镜无法确认为同一连续场次。', 422)
        if automatic:
            from .video_tail_continuity import compatible_cut
            if not compatible_cut(previous['_segment'], current['_segment'], scenes=scenes):
                raise FlowError('TAIL_FRAME_CUT_CHANGED', '首末镜明确换景别、画面人物或机位，分别生成。', 422)
        first = (current['_segment'].get('shots') or [])[:1]
        scene_id = first[0].get('scene_ref') if first else None
        duty_opening = automatic and navy_vehicle_shots(p, first,
            {a['asset_id']:a for a in p.get('assets', ()) if a.get('asset_id') == scene_id}, episode_id=episode_id)
        previous_id = previous['segment_id']
        approved = self._project_media(p['id']).get('approved_videos', {})
        candidates = sorted(
            (job for job in jobs if job.get('project_id') == p['id'] and job.get('episode_id') == episode_id
             and job.get('segment_id') == previous_id and self._target_kind(job) == 'media_video'
             and job.get('status') == 'SUCCEEDED' and job.get('published') and job.get('media_mode') == 'real'
             and self._video_matches(previous, job)),
            key=lambda job: (bool(batch_request_id and job.get('request_id') == batch_request_id),
                             job['id'] in approved, job.get('created_at') or 0, job['id']), reverse=True,
        )
        if automatic and batch_request_id and self.store.connection.execute(
                """SELECT 1 FROM jobs WHERE project_id=? AND kind='media_video'
                   AND json_extract(document,'$.request_id')=? AND json_extract(document,'$.episode_id')=?
                   AND json_extract(document,'$.segment_id')=? LIMIT 1""",
                (p['id'], batch_request_id, episode_id, previous_id)).fetchone():
            # A batch that remakes its predecessor must use that result.
            candidates = [job for job in candidates if job.get('request_id') == batch_request_id]
        old_marking_cue = False
        for job in candidates:
            if duty_opening:
                row = self.store.connection.execute(
                    """SELECT coalesce(json_extract(document,'$.request.original_request.prompt'),
                                       json_extract(document,'$.request.prompt'))
                       FROM jobs WHERE id=?""",(job['id'],)).fetchone()
                if row and legacy_duty_frame_risk(row[0]):
                    old_marking_cue = True
                    continue
            output = (job.get('media_outputs') or [{}])[0]
            source = source_record(p['id'], episode_id, previous_id, job, output or {})
            if source is None:
                continue
            try:
                self._safe_media_path(source['source_relative_path'])
            except FlowError:
                continue
            return source
        if old_marking_cue:
            raise FlowError('TAIL_FRAME_DUTY_VEHICLE_CONFLICT',
                            '上一段旧提交可能携带车辆标识，按锁定场次和动作重新起镜。', 422)
        raise FlowError('TAIL_FRAME_PREVIOUS_VIDEO_UNAVAILABLE',
                        '上一段没有与当前分镜和引用匹配、已保存且可用的成片。', 422)

    def _supports_tail_frame(self, profile, *, fresh=False):
        if (profile.get('mode'), profile.get('protocol')) != ('real', 'comfyui'):
            return False
        from .video_tail_continuity import supported
        return supported(self.store.root, self._settings().load_configuration(profile), fresh=fresh)

    def _tail_video_jobs(self, pid, episode_id, segment_id):
        return [self.store.decode_job(row) for row in self.store.connection.execute(
            self.store.JOB_DETAIL_SUMMARY_SELECT +
            " WHERE j.project_id=? AND j.kind IN ('media_video','media_poll') AND j.status='SUCCEEDED'"
            " AND json_extract(s0.document,'$.episode_id')=? AND json_extract(s0.document,'$.segment_id')=?",
            (pid, episode_id, segment_id))]

    def _cached_tail_frame(self, source, target_segment_id):
        records = self.store.connection.execute(
            """SELECT json_extract(document,'$.request.continuity_first_frame') AS frame FROM jobs
               WHERE id IN (
                   SELECT j.id FROM jobs j JOIN job_search_projection s ON s.job_id=j.id
                   WHERE j.project_id=? AND j.kind='media_video'
                     AND json_extract(s.document,'$.episode_id')=? AND json_extract(s.document,'$.segment_id')=?
                   ORDER BY json_extract(s.document,'$.created_at') DESC,j.id DESC LIMIT 8
               )""", (source['source_project_id'], source['source_episode_id'], target_segment_id)).fetchall()
        return [json.loads(record['frame']) for record in records if record['frame']]

    def _preflight_locked(self, pid, episode_id):
        with self.store.lock:
            p = self.store.project(pid); mode = self._profile('video')['mode']
            if not any(e['id'] == episode_id for e in p['episodes']): raise FlowError('EPISODE_NOT_FOUND', '集数不存在。', 404)
            rows, issues = self._segments(p, episode_id, mode)
            missing = [{**m, 'segment_id': row['segment_id']} for row in rows for m in row['missing']] or issues
            return {'project_id': pid, 'version': p['version'], 'episode_id': episode_id, 'mode': mode,
                    'ready': bool(rows) and not missing, 'segments_total': len(rows), 'missing': missing,
                    'segments': self._public_segments(p,rows)}

    @contextmanager
    def _video_read(self, pid):
        self._settings()
        with self.store.read_context():
            db = self.store.connection
            state = self.store.state
            state['requests'] = RequestReceipts(db, pid)
            state['workbench'] = json.loads(db.execute(
                "SELECT value FROM meta WHERE key='workbench'").fetchone()[0])
            yield self.engine._read_project(pid)

    def _requested_video_rows(self, p, eid, mode, selected):
        if not isinstance(eid, str) or not any(e['id'] == eid for e in p['episodes']):
            raise FlowError('EPISODE_NOT_FOUND', '集数不存在。', 404)
        all_rows, issues = self._segments(p, eid, mode)
        if selected is not None:
            if (not isinstance(selected, list) or not selected
                    or any(not isinstance(sid, str) for sid in selected) or len(set(selected)) != len(selected)):
                raise FlowError('SEGMENT_IDS_INVALID', '需要不重复的分镜段ID。', 422)
            if set(selected) - {row['segment_id'] for row in all_rows}:
                raise FlowError('SEGMENT_NOT_FOUND', '分镜段不存在。', 422)
        rows = all_rows if selected is None else [row for row in all_rows if row['segment_id'] in selected]
        return all_rows, rows, issues

    def _video_request_plan(self, pid, body):
        with self._video_read(pid) as p:
            _, _, old = self._identity(pid, body, 'video')
            if old:
                return None
            self.store.expected(p, body)
            profile = self._profile('video')
            if body.get('expected_provider_mode') != profile['mode']:
                raise FlowError('EXECUTION_MODE_CHANGED', '媒体模式已变化，未入队、未发送。', 409)
            eid = body.get('episode_id')
            if not isinstance(eid, str):
                raise FlowError('EPISODE_NOT_FOUND', '集数不存在。', 404)
            self._load_episode_source(p, eid)
            episode_rows, rows, issues = self._requested_video_rows(p, eid, profile['mode'], body.get('segment_ids'))
            missing = [{**item, 'segment_id': row['segment_id']} for row in rows for item in row['missing']]
            if not rows or missing or issues:
                raise FlowError('VIDEO_PREFLIGHT_FAILED', '视频前置引用尚未齐全，未自动补图或发送。', 422,
                                {'missing': missing or issues})
            inputs = self._video_inputs(p, eid, rows, episode_rows=episode_rows, profile=profile)
            segments = {row['segment_id']: self._video_input_fingerprints(row) for row in rows}
            return profile, inputs, segments

    def _start_prepared_video(self, pid, body):
        require_writable(self.store.root)
        plan = self._video_request_plan(pid, body)
        with self.store.project_write(pid):
            p = self.store.project(pid)
            key, digest, old = self._identity(pid, body, 'video')
            compact = body.get('compact_result') is True
            if old:
                self.store.load_scoped_jobs(project_id=pid, ids=old['job_ids'])
                return self._jobs_response(p, [self.store.state['jobs'][jid] for jid in old['job_ids']],
                                           True, compact=compact)
            self.store.expected(p, body)
            if plan is None:
                raise FlowError('VERSION_CONFLICT', '入队计划已变化，请刷新后重试。', 409)
            profile, inputs, segments = plan
            eid = body['episode_id']
            for row in self.store.connection.execute(
                """SELECT id,project_id,kind,status,json_extract(document,'$.episode_id') episode_id,
                          json_extract(document,'$.segment_id') segment_id FROM jobs
                   WHERE project_id=? AND status IN ('QUEUED','RUNNING') AND kind!='media_export'
                     AND (kind!='media_video' OR json_extract(document,'$.episode_id')=?)""", (pid, eid)):
                self.store.state['jobs'][row['id']] = dict(row)
                self.store.lock.local.readonly_job_ids.add(row['id'])
            if self._admit(p, body, 'video', allow_queued_video=True) != profile:
                raise FlowError('EXECUTION_MODE_CHANGED', '媒体配置已变化，未入队、未发送。', 409)
            if any(j['kind'] == 'media_video' and j.get('segment_id') in segments
                   for j in self.store.state['jobs'].values()):
                raise FlowError('VIDEO_ALREADY_QUEUED', '所选视频段已在队列中，请勿重复提交。', 409)
            unresolved = self._unresolved_video_inputs(pid, eid, profile['mode'])
            if any((eid, sid, fp) in unresolved for sid, fingerprints in segments.items() for fp in fingerprints):
                raise FlowError('MEDIA_RESULT_UNCONFIRMED', '所选视频段原请求结果待确认，请先核对原任务。', 409)
            return self._enqueue(p, body, key, digest, profile, inputs)

    def start_video(self, pid, body, *, _continuity=None):
        use_tail = body.get('use_previous_tail_frame', False)
        if type(use_tail) is not bool:
            raise FlowError('TAIL_FRAME_OPTION_INVALID', '是否使用上一段尾帧必须为布尔值。', 422)
        if (not use_tail and body.get('retry_unknown_job_id') is None and hasattr(self.store,'read_context')
                and not getattr(self.store.lock.local,'depth',0)):
            return self._start_prepared_video(pid, body)
        if use_tail and _continuity is None:
            from .video_tail_continuity import extract, verified_cached

            if getattr(getattr(self.store.lock, 'local', None), 'depth', 0):
                raise FlowError('TAIL_FRAME_SINGLE_SEGMENT_REQUIRED', '请从视频页独立提交一个分镜段。', 422)
            inspection = self.start_video(pid, body, _continuity='inspect')
            if isinstance(inspection, dict):
                return inspection
            source, profile, cached = inspection
            if not self._supports_tail_frame(profile, fresh=True):
                raise FlowError('TAIL_FRAME_H3_UNAVAILABLE', '专属本地 H3 的首帧引导不可用，未提交视频。', 422)
            frozen = verified_cached(self, source, cached)
            created = frozen is None
            if created:
                frozen = extract(self, source)
            keep_frame = False
            try:
                result = self.start_video(pid, body, _continuity=(source, profile, frozen))
                keep_frame = not result['replayed']
            finally:
                if created and not keep_frame:
                    try:
                        self._safe_media_path(frozen['relative_path']).unlink(missing_ok=True)
                    except (FlowError, OSError):
                        pass
            return result
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.project_write(pid) if scoped else self.store.lock):
            require_writable(self.store.root); p = self.store.project(pid)
            key, digest, old = self._identity(pid, body, 'video')
            if old:
                if scoped:
                    self.store.load_scoped_jobs(project_id=pid,ids=old['job_ids'])
                jobs = [self.store.state['jobs'][i] for i in old['job_ids']]
                if use_tail and (len(jobs) != 1 or not (jobs[0].get('request') or {}).get('continuity_first_frame')):
                    raise FlowError('REQUEST_ID_CONFLICT', '原请求没有冻结上一段尾帧，请使用新的请求编号。', 409)
                return self._jobs_response(p, jobs, True, compact=body.get('compact_result') is True)
            eid=body.get('episode_id')
            if not isinstance(eid,str) or not any(e['id']==eid for e in p['episodes']):
                raise FlowError('EPISODE_NOT_FOUND', '集数不存在。', 404)
            if scoped:
                for row in self.store.connection.execute(
                    """SELECT id,project_id,kind,status,json_extract(document,'$.episode_id') episode_id,
                       json_extract(document,'$.segment_id') segment_id FROM jobs
                       WHERE project_id=? AND status IN ('QUEUED','RUNNING') AND kind!='media_export'
                         AND (kind!='media_video' OR json_extract(document,'$.episode_id')=?)""",
                    (pid,eid)):
                    self.store.state['jobs'][row['id']]=dict(row)
                    self.store.lock.local.readonly_job_ids.add(row['id'])
                self._load_episode_source(p,eid)
            profile = self._admit(p, body, 'video', allow_queued_video=True)
            all_rows, issues = self._segments(p, eid, profile['mode']); selected = body.get('segment_ids')
            rows = all_rows
            if selected is not None and (not isinstance(selected, list) or not selected or any(not isinstance(x, str) for x in selected) or len(set(selected)) != len(selected)):
                raise FlowError('SEGMENT_IDS_INVALID', '需要不重复的分镜段ID。', 422)
            if selected is not None:
                if set(selected) - {r['segment_id'] for r in rows}: raise FlowError('SEGMENT_NOT_FOUND', '分镜段不存在。', 422)
                rows = [r for r in rows if r['segment_id'] in selected]
            if use_tail and (not selected or len(selected) != 1 or body.get('retry_unknown_job_id') is not None):
                raise FlowError('TAIL_FRAME_SINGLE_SEGMENT_REQUIRED', '上一段尾帧仅用于独立生成一个明确选择的分镜段。', 422)
            if use_tail and (profile.get('mode'), profile.get('protocol')) != ('real', 'comfyui'):
                raise FlowError('TAIL_FRAME_H3_UNAVAILABLE', '上一段尾帧仅支持专属本地 H3 视频。', 422)
            pending = {j.get('segment_id') for j in self.store.state['jobs'].values()
                       if j.get('project_id') == pid and j.get('episode_id') == eid
                       and j.get('kind') == 'media_video' and j.get('status') in ('QUEUED', 'RUNNING')}
            if any(row['segment_id'] in pending for row in rows):
                raise FlowError('VIDEO_ALREADY_QUEUED', '所选视频段已在队列中，请勿重复提交。', 409)
            missing = [{**m, 'segment_id': r['segment_id']} for r in rows for m in r['missing']]
            if not rows or missing or issues: raise FlowError('VIDEO_PREFLIGHT_FAILED', '视频前置引用尚未齐全，未自动补图或发送。', 422, {'missing': missing or issues})
            if use_tail:
                index = all_rows.index(rows[0])
                previous_id = all_rows[index - 1]['segment_id'] if index else None
                jobs = self._tail_video_jobs(pid, eid, previous_id) if previous_id else []
                source = self._tail_frame_source(p, eid, all_rows, index, jobs)
                if _continuity == 'inspect':
                    return source, profile, self._cached_tail_frame(source, rows[0]['segment_id'])
                if (source, profile) != _continuity[:2]:
                    raise FlowError('TAIL_FRAME_SOURCE_CHANGED', '准备尾帧时上一段成片或媒体配置已变化，请重新提交。', 409)
            inputs = self._video_inputs(p,eid,rows,episode_rows=all_rows,profile=profile)
            if use_tail:
                inputs[0][1]['continuity_first_frame'] = _continuity[2]
            retry_id=body.get('retry_unknown_job_id')
            if retry_id is not None:
                if not isinstance(retry_id,str) or body.get('accept_duplicate_charge') is not True or len(rows)!=1:
                    raise FlowError('MEDIA_RETRY_CONFIRM_REQUIRED','重试未决视频须明确确认原任务编号和可能的重复生成，且一次只选一个片段。',422)
                original = self.store.connection.execute(
                    """SELECT project_id, kind, status, json_extract(document,'$.episode_id') AS eid,
                              json_extract(document,'$.segment_id') AS sid, json_extract(document,'$.media_mode') AS mode,
                              json_extract(document,'$.authorized_retry_job_id') AS retry_id,
                              json_extract(document,'$.request.continuity_first_frame') AS continuity,
                              json_extract(document,'$.request.seed') AS seed
                         FROM jobs WHERE id=?""", (retry_id,)).fetchone()
                if not original or (original['project_id'],original['kind'],original['status'],original['eid'],original['sid'],original['mode'])!=(pid,'media_video','UNKNOWN',eid,rows[0]['segment_id'],profile['mode']) or original['retry_id']:
                    raise FlowError('MEDIA_RETRY_TARGET_CHANGED','原视频状态或目标已变化，或已使用过本次重试授权，请刷新核对。',409)
                authorization={'source_job_id':retry_id,'accepted_duplicate_charge':True,'authorized_at':time.time(),'request_id':body['request_id']}
                inputs=[({**fields,'retry_source_job_id':retry_id,'retry_authorization':authorization},request,fingerprint) for fields,request,fingerprint in inputs]
                if original['continuity']:
                    inputs[0][1]['continuity_first_frame'] = json.loads(original['continuity'])
                if original['seed'] is not None and (profile['mode'], profile.get('protocol')) == ('real', 'comfyui'):
                    inputs[0][1]['seed'] = original['seed']
            if use_tail or retry_id:
                self._compose_video_request(p, eid, all_rows, rows[0], inputs[0][1])
            unresolved = self._unresolved_video_inputs(pid, eid, profile['mode'],exclude_job_id=retry_id)
            if any((eid,row['segment_id'],fingerprint) in unresolved for row in rows
                   for fingerprint in self._video_input_fingerprints(row)):
                raise FlowError('MEDIA_RESULT_UNCONFIRMED', '所选视频段原请求结果待确认，请先核对原任务。', 409)
            result=self._enqueue(p, body, key, digest, profile, inputs)
            if retry_id:
                self.store.connection.execute("UPDATE jobs SET document=json_set(document,'$.authorized_retry_job_id',?,'$.retry_authorization',json(?)) WHERE id=? AND status='UNKNOWN'",(result['job']['id'],json.dumps(authorization),retry_id))
            return result

    def _unresolved_video_inputs(self, pid, eid, mode, exclude_job_id=None):
        rows = self.store.connection.execute(
            """SELECT json_extract(j.document,'$.episode_id'),json_extract(j.document,'$.segment_id'),
                      json_extract(j.document,'$.media_fingerprint')
               FROM jobs j WHERE j.project_id=? AND j.kind='media_video' AND j.status='UNKNOWN'
                 AND (? IS NULL OR json_extract(j.document,'$.episode_id')=?) AND json_extract(j.document,'$.media_mode')=?
                 AND (? IS NULL OR j.id!=?)
                 AND NOT EXISTS (SELECT 1 FROM jobs retry WHERE retry.id=json_extract(j.document,'$.authorized_retry_job_id')
                   AND retry.project_id=j.project_id AND retry.kind='media_video' AND retry.status='SUCCEEDED'
                   AND json_extract(retry.document,'$.retry_source_job_id')=j.id
                   AND json_extract(retry.document,'$.retry_authorization.accepted_duplicate_charge')=1)
                 AND NOT EXISTS (SELECT 1 FROM jobs poll WHERE poll.project_id=j.project_id AND poll.kind='media_poll'
                   AND json_extract(poll.document,'$.source_job_id')=j.id
                   AND (poll.status='SUCCEEDED' OR json_extract(poll.document,'$.provider_result.upstream_terminal')=1))""",
            (pid, eid, eid, mode, exclude_job_id, exclude_job_id))
        return {tuple(row) for row in rows}

    def _bulk_video_states(self, pid, mode):
        """Take one targeted snapshot of already-covered segment identities."""
        states = {}
        queue = self.store.connection.execute(
            """SELECT status, json_extract(document,'$.episode_id') eid,
                      json_extract(document,'$.segment_id') sid,
                      json_extract(document,'$.media_outputs[0].relative_path') path
               FROM jobs
               WHERE project_id=? AND (
                 (kind IN ('media_video','media_poll') AND status IN ('QUEUED','RUNNING'))
                 OR (status='SUCCEEDED' AND json_extract(document,'$.published')=1
                     AND json_extract(document,'$.media_mode')=?
                     AND (kind='media_video' OR (kind='media_poll'
                         AND json_extract(document,'$.request.original_request.kind')='video')))
               )""", (pid, mode))
        for status, eid, sid, path in queue:
            if not eid or not sid:
                continue
            identity = (eid, sid)
            if status == 'SUCCEEDED':
                try:
                    self._file_exists(path)
                except FlowError:
                    continue
                states[identity] = 'COMPLETED'
            else:
                states.setdefault(identity, 'ALREADY_QUEUED')
        # An unresolved generation can already have consumed time/GPU/credits.
        # Never implicitly retry it even if the current storyboard hash changed.
        for eid, sid, _ in self._unresolved_video_inputs(pid, None, mode):
            states.setdefault((eid, sid), 'RESULT_UNCONFIRMED')
        return states

    def _bulk_video_read(self, pid, body, progress=None):
        # WAL snapshot: expensive storyboard/media checks and prompt assembly
        # must not hold the queue writer lock or delay the worker heartbeat.
        with self.store.read_context():
            from .store import RequestReceipts
            db = self.store.connection
            self.store.state['requests'] = RequestReceipts(db, pid)
            self.store.state['workbench'] = json.loads(db.execute(
                "SELECT value FROM meta WHERE key='workbench'").fetchone()[0])
            p = self.engine._read_project(pid)
            _, _, old = self._identity(pid, body, 'all_videos')
            if old:
                return None
            self.store.expected(p, body)
            profile = self._profile('video')
            if body.get('expected_provider_mode') != profile.get('mode'):
                raise FlowError('EXECUTION_MODE_CHANGED', '媒体模式已变化，未入队、未发送。', 409)
            if not profile.get('configured', profile.get('mode') == 'fixture'):
                raise FlowError('MEDIA_UNCONFIGURED', '真实媒体接口未配置完整。', 422)
            mode = profile['mode']
            covered = self._bulk_video_states(pid, mode)
            inputs, skipped, selected_cache = [], [], {}
            speaker_names = None
            voice_cast = {}
            total = len(p['episodes'])
            for number, episode in enumerate(p['episodes'], 1):
                eid = episode['id']
                if progress is not None:
                    progress({'stage':'preparing', 'episode_id':eid, 'episode':number, 'total':total})
                self._load_episode_source(p, eid)
                rows, issues = self._segments(p, eid, mode, selected_cache)
                if not rows:
                    skipped.append(self._bulk_video_skip(eid, None, 'PREFLIGHT_FAILED', issues))
                    continue
                ready = []
                for row in rows:
                    sid = row['segment_id']
                    code = covered.get((eid, sid))
                    if code:
                        skipped.append(self._bulk_video_skip(eid, sid, code))
                    elif issues or not row['ready']:
                        skipped.append(self._bulk_video_skip(eid, sid, 'PREFLIGHT_FAILED', issues or row['missing']))
                    else:
                        ready.append(row)
                if not ready:
                    continue
                if speaker_names is None:
                    from .character_audio import speakers
                    speaker_names = speakers(p, voice_cast=voice_cast)
                try:
                    inputs.extend(self._video_inputs(p, eid, ready, speaker_names=speaker_names, voice_cast=voice_cast, episode_rows=rows, profile=profile))
                except FlowError:
                    for row in ready:
                        try:
                            inputs.extend(self._video_inputs(p, eid, [row], speaker_names=speaker_names, voice_cast=voice_cast, episode_rows=rows, profile=profile))
                        except FlowError as exc:
                            skipped.append(self._bulk_video_skip(
                                eid, row['segment_id'], 'PREFLIGHT_FAILED', [problem(exc.code, exc.message)]))
            if progress is not None:
                progress({'stage':'enqueueing', 'total':total, 'episode':total, 'ready':len(inputs)})
            return profile, inputs, skipped

    @staticmethod
    def _bulk_video_skip(eid, sid, code, issues=()):
        reasons = {'COMPLETED': '已完成', 'ALREADY_QUEUED': '已排队或正在处理',
                   'RESULT_UNCONFIRMED': '原任务结果待确认',
                   'PREFLIGHT_FAILED': '分镜或视频前置条件未就绪'}
        out = {'episode_id': eid, 'code': code, 'reason': reasons[code]}
        if sid is not None:
            out['segment_id'] = sid
        if issues:
            out['issues'] = [{'code': issue['code'], 'message': issue['message']} for issue in issues]
        return out

    def start_all_videos(self,pid,body,*,progress=None):
        if body.get('use_previous_tail_frame', False) is not False:
            raise FlowError('TAIL_FRAME_SINGLE_SEGMENT_REQUIRED', '整剧批量生成不支持上一段尾帧，请从视频页选择一个段。', 422)
        require_writable(self.store.root)
        self._settings()  # initialize an empty registry before opening the read snapshot
        plan = self._bulk_video_read(pid, body, progress)
        with self.store.project_write(pid):
            require_writable(self.store.root)
            p = self.store.project(pid)
            key, digest, old = self._identity(pid, body, 'all_videos')
            compact = body.get('compact_result') is True
            if old:
                self.store.load_scoped_jobs(project_id=pid, ids=old['job_ids'])
                result = self._jobs_response(p, [self.store.state['jobs'][i] for i in old['job_ids']], True, compact=compact)
                result['skipped'] = old.get('skipped', [])
                return result
            if plan is None:
                raise FlowError('VERSION_CONFLICT', '入队计划已变化，请刷新后重试。', 409)
            self.store.expected(p, body)
            profile, planned, skipped = plan
            if self._profile('video') != profile:
                raise FlowError('EXECUTION_MODE_CHANGED', '媒体配置已变化，未入队、未发送。', 409)
            # Recheck current queue state under the same short transaction as
            # insertion; a changing worker lease never creates a second job.
            covered = self._bulk_video_states(pid, profile['mode'])
            inputs = []
            for item in planned:
                fields = item[0]
                eid, sid = fields['episode_id'], fields['segment_id']
                if (code := covered.get((eid, sid))):
                    skipped.append(self._bulk_video_skip(eid,sid,code))
                else:
                    inputs.append(item)
            if not inputs:
                result = self._jobs_response(p, [], False, compact=compact)
            else:
                result = self._enqueue(p, body, key, digest, profile, inputs, receipt_fields={'skipped': skipped})
            result['skipped'] = skipped
            return result

    def _compose_video_request(self, p, eid, episode_rows, row, request, profile=None):
        from .video_model_prompt import apply_queued_duty_visuals, apply_queued_speech_cadence
        from .video_tail_continuity import apply_opening_guidance, compatible_cut, continuous_scene, scene_cues

        assembly = request.get('prompt_assembly')
        if not assembly:
            return  # Pre-compiler retries retain the original prompt.
        index = next(i for i, part in enumerate(episode_rows) if part['segment_id'] == row['segment_id'])
        previous = episode_rows[index - 1]['_segment'] if index else {}
        current = row['_segment']
        scenes = p.get('relationships', {}).get('episodes', {}).get(eid, {}).get('scenes', [])
        apply_queued_speech_cadence(request)
        apply_opening_guidance(request, previous, current, scenes, p.get('assets', ()),
                               enclosures=row.get('_scene_enclosures'), cues=scene_cues(self.store.root, p['id']))
        apply_queued_duty_visuals(request, p, row)
        automatic = profile and (profile.get('mode'), profile.get('protocol')) == ('real', 'comfyui')
        assembly['tail_frame_pending'] = bool(automatic and previous and not request.get('continuity_first_frame')
            and continuous_scene(previous, current, scenes) and compatible_cut(previous, current, scenes=scenes))

    def _video_inputs(self,p,eid,rows,*,speaker_names=None,voice_cast=None,episode_rows=None,profile=None):
        inputs = []
        from .video_format import aspect, SIZES
        from .uniform_visual_rules import (
            asset_has_markable_prop, has_uniform_role, duty_shots, navy_vehicle_shots,
        )
        video_aspect=aspect(p);video_width,video_height=SIZES[video_aspect]
        from .video_voice_profiles import PROJECT_SPEAKER_ACCENTS, project_voice_accents, segment_accents
        if speaker_names is None:
            from .character_audio import speakers
            voice_cast = {}
            speaker_names = speakers(p, voice_cast=voice_cast)
        names = speaker_names
        by_id = assets.catalog(p)
        configured_accents = project_voice_accents(p)
        for row in rows:
            image_directory = []
            visible_binding_refs = {item.get('binding_ref') for shot in row['_segment'].get('shots', [])
                                    for item in shot.get('visible_characters', [])}
            visible_bindings = [b for b in row['_binding_directory'] if b.get('binding_ref') in visible_binding_refs]
            for number, reference in enumerate(row['references'], 1):
                asset = by_id[reference['asset_id']]
                definition=asset.get('definition') if isinstance(asset.get('definition'),dict) else {}
                group=definition.get('group_visual_policy') if isinstance(definition.get('group_visual_policy'),dict) else {}
                owner=by_id.get(asset.get('parent_asset_id')) or {}
                owner_def=owner.get('definition') if isinstance(owner.get('definition'),dict) else {}
                if not group:
                    group=owner_def.get('group_visual_policy') if isinstance(owner_def.get('group_visual_policy'),dict) else {}
                members=group.get('members') if isinstance(group.get('members'),list) else []
                cast={}
                if asset.get('asset_type')=='LOOK':
                    if len(members)>1:
                        cast={'cast_mode':'fixed','group_size':len(members)}
                    elif definition.get('crowd_reference') is True or owner_def.get('crowd_reference') is True:
                        cast={'cast_mode':'crowd'}
                    elif owner and not group and not any(d.get('entity_kind')=='FIXED_GROUP' for d in (owner_def,definition)):
                        cast={'cast_mode':'single'}
                descriptions=[]
                for binding in visible_bindings:
                    if binding.get('look_ref')!=asset['asset_id']:continue
                    matches=[member for member in members if isinstance(member,dict) and
                             (member.get('character_ref')==binding.get('person_ref') or
                              (member.get('member_key') and binding.get('person_ref')=='MEM_'+native.digest([asset.get('parent_asset_id'),member['member_key']])[:20]))]
                    if len(matches)!=1:continue
                    member=matches[0];pieces=[]
                    for field in ('source_constraints','appearance'):
                        value=member.get(field)
                        if isinstance(value,str) and value.strip():pieces.append(value.strip())
                        elif isinstance(value,list):pieces.extend(x.strip() for x in value if isinstance(x,str) and x.strip())
                    if pieces:descriptions.append({'binding_ref':binding['binding_ref'],'description':'; '.join(pieces)})
                image_directory.append({'picture_number': number, 'tag': '<Picture ' + str(number) + '>',
                    'asset_id': asset['asset_id'], 'asset_type': asset['asset_type'], 'name': asset.get('name', ''),
                    'parent_character_id': asset.get('parent_asset_id'), 'candidate_id': reference['candidate_id'],
                    'shared_group_image': isinstance(group.get('members'),list) and len(group['members'])>1,
                    'group_member_descriptions': descriptions, **cast,
                    'matching_binding_refs': [b['binding_ref'] for b in visible_bindings if b.get('look_ref') == asset['asset_id']]})
            speaker_ids = list(dict.fromkeys(d.get('_resolved_speaker_ref', d.get('speaker_ref'))
                                           for d in row['_dialogue'] if d.get('speaker_ref') and d.get('delivery')!='visual_only'))
            addressees=[d['addressee_ref'] for d in row['_dialogue'] if isinstance(d.get('addressee_ref'),str)]
            person_ids = list(dict.fromkeys(speaker_ids + addressees + row.get('_offscreen_people', []) + [b.get('person_ref') for b in row['_binding_directory'] if b.get('person_ref')]))
            roster_names={item.get('person_ref'):item.get('name') for item in row.get('_person_roster',[]) if isinstance(item,dict)}
            segment_text = json.dumps(row['_segment'], ensure_ascii=False)
            prop_ids = {aid for shot in row['_segment'].get('shots', []) for aid in shot.get('prop_refs') or ()}
            visible_people = {(b.get('person_ref'), b.get('look_ref')) for b in visible_bindings}
            visible_ids = {ref for pair in visible_people for ref in pair if ref}
            uniform_role_present = any(has_uniform_role(person.get('text_description')) for person in row.get('_text_people', [])
                       if (person.get('person_ref'), person.get('look_ref')) in visible_people)
            def person_aliases(aid):
                definition=by_id.get(aid, {}).get('definition')
                values=definition.get('aliases') if isinstance(definition,dict) else None
                return [v.strip() for v in values if isinstance(v,str) and v.strip()] if isinstance(values,list) else []
            from .speaker_voice_gender import for_submission
            active_looks = {}
            for binding in visible_bindings:
                active_looks.setdefault(binding.get('person_ref'),set()).add(binding.get('look_ref'))
            unambiguous = {ref:next(iter(keys)) for ref,keys in active_looks.items() if len(keys)==1}
            wire = {'segment': row['_segment'], **({'brisk_turns': row['_brisk_turns']} if row.get('_brisk_turns') else {}), 'dialogue': [{k:v for k,v in d.items() if k != '_voice_stage'} for d in row['_dialogue']], 'image_directory': image_directory,
                    'clip_speech_links':row.get('_clip_speech_links', {}),
                    'text_only_people': row.get('_text_people', []),
                    'screen_actions':row.get('_screen_actions',{}), 'source_actions':row.get('_source_actions',{}),
                    'audio_directory': [{'tag': 'Audio ' + str(i), 'speaker_ref': a['speaker_ref'], 'audio_id': a['id'],
                                         **({'stage_id': a['stage_id']} if 'stage_id' in a else {})} for i, a in enumerate(row['audio_references'], 1)],
                    'visual_binding_directory': row['_binding_directory'], 'visual_style': p.get('visual_style') or assets.DEFAULT_STYLE,
                    'asset_labels': {aid: asset.get('name', '') for aid, asset in by_id.items()
                                     if aid in segment_text and asset.get('name')},
                    **({'text_only_props':row['_text_props']} if row.get('_text_props') else {}),
                    'speaker_directory': [{'speaker_ref': aid, 'name': names.get(aid) or next((d.get('speaker') for d in row['_dialogue'] if d.get('speaker_ref') == aid and d.get('speaker')), None) or by_id.get(aid, {}).get('name', aid)} for aid in speaker_ids],
                    'person_directory': [{'person_ref': aid, 'name': roster_names.get(aid) or names.get(aid) or next((d.get('speaker') for d in row['_dialogue'] if d.get('speaker_ref') == aid and d.get('speaker')), None) or by_id.get(aid, {}).get('name', ''),
                        **({'aliases': person_aliases(aid)} if person_aliases(aid) else {})} for aid in person_ids],
                    'dialogue_voice_directory': for_submission(p, by_id, row['_dialogue'], row['_voice_details'], row['audio_references'],
                                                              episode_casting=row.get('_episode_casting'),
                                                              series_casting=voice_cast, look_refs=unambiguous),
                    'dialogue_language': p.get('source',{}).get('dialogue_language'),
                    'no_added_music': True, 'no_subtitles': True,
                    'execution_instructions': [
                        'Reference images arrive in image_directory order. Resolve every Picture tag and binding_ref through these exact directories; preserve each registered person and selected LOOK outfit without redesigning face, hair, body or clothes.',
                        'People listed in text_only_people remain visible and distinct; use their locked appearance descriptions rather than inventing a missing image. Preserve their actions and dialogue.',
                        'Execute this saved ten-second segment. Preserve exact dialogue text, speaker_ref, original voice_mode, delivery and order. Follow any supplied speech timestamps. For ordered dialogue without timestamps, choose natural onset and end within the assigned shots. Effective_voice_mode specifies the actual vocal presentation. For spoken with delivery off_screen, the original speaker speaks off-screen and listeners do not lip-sync. Internal, voice_over and off_screen speech never makes visible people lip-sync; ordinary spoken lip-sync belongs only to the visible speaking person. Image ordinals never change voice ownership; a voice never requires a person image.',
                        'Use the recording bound to the actual CHARACTER identity as the voice timbre reference for each audible line, including off-screen/internal speech. Separate adult, child and chibi identities use their own recordings. If this identity has no recording, generate a voice using its stated age and gender. Preserve the exact scripted words.',
                    ]}
            wire['wardrobe_scoped'] = True
            periods = {}
            workwear,role_styles = duty_shots(p, row['_segment'].get('shots', []), visible_bindings, by_id,
                                  row.get('_source_actions') or {}, episode_id=eid, period_labels=periods)
            if workwear:
                wire['navy_wardrobe_shots'] = workwear
            vehicles = navy_vehicle_shots(p, row['_segment'].get('shots', []), by_id, episode_id=eid)
            if vehicles:
                wire['navy_vehicle_shots'] = vehicles
            if role_styles:
                wire['local_attire_shots'] = role_styles
            if periods:
                wire['local_attire_periods'] = periods
            if uniform_role_present or workwear or role_styles:
                wire['uniform_role_present'] = True
            if any(asset_has_markable_prop(by_id.get(aid)) for aid in prop_ids):
                wire['marked_prop_reference'] = True
            speaker_accents = segment_accents(p, row['_dialogue'], configured_accents)
            if speaker_accents:
                wire['speaker_accents'] = speaker_accents
            if p['id'] in PROJECT_SPEAKER_ACCENTS:
                wire['voice_source_staging'] = True
            from . import visual_style
            from .video_six_fields import CONTRACT
            from .video_model_prompt import assemble, attach_costume_directions
            attach_costume_directions(wire, p, row['references'], visible_bindings,
                                      episode_id=eid, segment_id=row.get('segment_id'))
            from .video_prompt_language import POLICY as LANGUAGE_POLICY
            raw_wire=copy.deepcopy(wire)
            from .video_reference_binding import POLICY as REFERENCE_POLICY, restore_legacy_ordinals, validate_directory
            from .video_reference_binding import LEGACY_BUDGET_POLICY, require_shot_images
            require_shot_images(row['_segment'],row['references'],row['_binding_directory'],by_id,row['_dialogue'],
                                text_people=row.get('_text_people', []),text_props=row.get('_text_props',{}),
                                adaptive=row.get('_adaptive_budget',False),
                                policy=row.get('_reference_budget_policy',LEGACY_BUDGET_POLICY))
            validate_directory(row['references'],image_directory,row['_binding_directory'])
            raw_wire['segment']=restore_legacy_ordinals(raw_wire['segment'],row.get('_frozen_reference_wire'))
            from . import video_constraints
            final_wire=video_constraints.apply(raw_wire)
            staging = p.get('video_staging_en') or {}
            integrated_english=bool((final_wire.get('segment') or {}).get('video_prompt_fields',{}).get('english_action_input_sha256'))
            if eid in staging.get('episode_ids', ()) and not integrated_english:
                from .video_english_staging import apply as apply_english_staging
                apply_english_staging(final_wire,staging.get('translations'))
                from .video_english_metadata import apply as apply_metadata
                apply_metadata(final_wire, staging.get('translations'))
            override=row.get('_prompt_override')
            use_override=bool(override and override.get('base_input_sha256')==row.get('_base_input_sha256'))
            segment_style_project={**p, 'assets':[asset for asset in p.get('assets', []) if asset.get('asset_id') in visible_ids]}
            try:
                fields, final_prompt = assemble(final_wire, visual_style.video_style_prefix(segment_style_project),
                    video_aspect, len(row['references']), override['text'] if use_override else None)
            except ValueError as exc:
                raise FlowError('VIDEO_PROMPT_INVALID', str(exc), 422) from exc
            from .shot_audio_binding import manifest as audio_manifest
            audio_proof=audio_manifest(raw_wire,row['audio_references'],final_prompt) if row['audio_references'] else None
            request = {'kind': 'video', 'episode_id': eid, 'segment_id': row['segment_id'], 'segment': row['_segment'],
                       'speaker_accents':speaker_accents,
                       'prompt_assembly':{'source_job_id':p['storyboards'][eid].get('summary',{}).get('job_id'),'raw_prompt':json.dumps(raw_wire,ensure_ascii=False),'final_fields':copy.deepcopy(fields),'final_prompt':final_prompt,'final_prompt_sha256':hashlib.sha256(final_prompt.encode('utf-8')).hexdigest(),**({'shot_audio_binding':audio_proof} if audio_proof else {}),'compiler_version':CONTRACT,'speech_bridge_policy':'V1','model_language_policy':LANGUAGE_POLICY,'constraints_version':video_constraints.VERSION,'style_snapshot':visual_style.snapshot(p),'reference_binding_policy':REFERENCE_POLICY,
                                          **({'legacy_reference_wire':row['_frozen_reference_wire']} if row.get('_frozen_reference_wire') else {})},
                       'prompt': final_prompt, 'duration': 10, 'width': video_width, 'height': video_height, 'aspect': video_aspect,
                       'references': row['references'], 'audio_references': row['audio_references']}
            if episode_rows is not None:
                self._compose_video_request(p, eid, episode_rows, row, request, profile)
            inputs.append(({'episode_id': eid, 'segment_id': row['segment_id'], 'voice_binding_policy':'character_identity','reference_binding_policy':REFERENCE_POLICY}, request, row['input_sha256']))
        return inputs

    def _load_episode_source(self,p,eid):
        board=p.get('storyboards',{}).get(eid) or {};source=board.get('summary',{}).get('job_id') or board.get('source_job_id');seen=set()
        while source and source not in seen:
            seen.add(source)
            row=self.store.connection.execute("SELECT id,project_id,kind,json_extract(document,'$.episode_id') episode_id,json_extract(document,'$.provider_identity') identity,json_extract(document,'$.source_job_id') source_job_id FROM jobs WHERE id=?",(source,)).fetchone()
            if not row:break
            job={'id':row['id'],'project_id':row['project_id'],'kind':row['kind'],'episode_id':row['episode_id'],'provider_identity':json.loads(row['identity']) if row['identity'] else {},'source_job_id':row['source_job_id']}
            self.store.state['jobs'][source]=job
            readonly=getattr(self.store.lock.local,'readonly_job_ids',None)
            if readonly is not None:readonly.add(source)
            source=job.get('source_job_id') if job.get('kind') in ('storyboard_edit','storyboard_recovery') else None

    def video_prompt(self,pid,eid,sid,body=None):
        if getattr(self.store.lock.local,'depth',0):
            p = self.store.project(pid)
            profile = self._profile('video')
            result, previous = self._prepare_video_prompt(p, eid, sid, body, profile)
            if body is not None:
                self._save_video_prompt(p, eid, sid, body, profile, previous)
                result['project_version'] = p['version']
            return result
        with self._video_read(pid) as p:
            self._load_episode_source(p,eid)
            profile = self._profile('video')
            result, previous = self._prepare_video_prompt(p, eid, sid, body, profile)
        if body is not None:
            with self.store.project_write(pid):
                p = self.store.project(pid)
                self._save_video_prompt(p, eid, sid, body, profile, previous)
                result['project_version'] = p['version']
        return result

    def _save_video_prompt(self, p, eid, sid, body, profile, previous):
        require_writable(self.store.root)
        self.store.expected(p, body)
        if self._profile('video') != profile:
            raise FlowError('EXECUTION_MODE_CHANGED', '媒体配置已变化，请重新核对提示词。', 409)
        self.store.checkpoint(p,'video_prompt_edit:'+eid+':'+sid)
        p.setdefault('video_prompt_overrides',{}).setdefault(eid,{})[sid]=previous
        self.store.save()

    def _prepare_video_prompt(self, p, eid, sid, body, profile):
        if not any(e['id']==eid for e in p['episodes']):raise FlowError('EPISODE_NOT_FOUND','集数不存在。',404)
        mode=profile['mode'];rows,_=self._segments(p,eid,mode)
        row=next((r for r in rows if r['segment_id']==sid),None)
        if not row:raise FlowError('SEGMENT_NOT_FOUND','分镜段不存在。',404)
        issues=[i for i in row['missing'] if i.get('code')!='VIDEO_PROMPT_EDIT_STALE']
        if issues:raise FlowError('VIDEO_PROMPT_INPUT_INCOMPLETE','请先补齐本段分镜及参考资料，再查看最终提示词。',422,{'missing':issues})
        previous=row.get('_prompt_override');stale=bool(previous and previous.get('base_input_sha256')!=row['_base_input_sha256'])
        clean=copy.deepcopy(row);clean['_prompt_override']=None
        from .video_prompt_language import PromptLanguageError
        preview_issue = None
        effective = None
        try:
            effective = self._video_inputs(p,eid,[clean])[0][1]
            generated = effective['prompt']
        except FlowError as exc:
            if not isinstance(exc.__cause__, PromptLanguageError):
                raise
            generated = exc.__cause__.draft
            preview_issue = exc.message
        if body is not None:
            self.store.expected(p,body)
            if body.get('base_input_sha256')!=row['_base_input_sha256']:raise FlowError('VIDEO_PROMPT_INPUT_CHANGED','分镜或参考资料已变化，请刷新后重新核对。',409)
            text=body.get('text')
            if not isinstance(text,str) or not text.strip() or len(text)>100000:raise FlowError('VIDEO_PROMPT_INVALID','提示词不能为空且不能超过10万字符。',422)
            previous={'text':text.strip(),'base_input_sha256':row['_base_input_sha256'],'updated_at':time.time()}
            stale=False
        current=previous['text'] if previous and not stale else generated
        if previous and not stale:
            effective_row=copy.deepcopy(clean)
            effective_row['_prompt_override']=previous
            try:
                effective=self._video_inputs(p,eid,[effective_row])[0][1]
                preview_issue=None
            except FlowError as exc:
                if body is not None or not isinstance(exc.__cause__, PromptLanguageError):
                    raise
                effective=None
                preview_issue=exc.message
        if effective is not None:
            self._compose_video_request(p, eid, rows, row, effective, profile)
        result = {'project_version':p['version'],'episode_id':eid,'segment_id':sid,'base_input_sha256':row['_base_input_sha256'],
                            'generated_prompt':generated,'editable_prompt':current,'effective_prompt':effective['prompt'] if effective else preview_issue,
                            'tail_frame_pending':bool(effective and effective['prompt_assembly'].get('tail_frame_pending')),
                            'saved_prompt':previous.get('text') if previous else None,'stale':stale,'validation_issue':preview_issue}
        return result, previous

    def video_submission(self,pid,eid,sid,jid):
        with self.store.read_context():
            db=self.store.connection
            row=db.execute("""SELECT j.status,json_extract(j.document,'$.request') request,
                                     json_extract(j.document,'$.source_job_id') source_job_id,
                                     d.started_at,d.physical
                              FROM jobs j JOIN projects p ON p.id=j.project_id
                              LEFT JOIN dispatches d ON d.job_id=coalesce(json_extract(j.document,'$.source_job_id'),j.id)
                              WHERE j.id=? AND j.project_id=? AND j.kind IN ('media_video','media_poll')
                                AND json_extract(j.document,'$.episode_id')=?
                                AND json_extract(j.document,'$.segment_id')=?
                                AND json_extract(p.document,'$.deleted_at') IS NULL""",
                           (jid,pid,eid,sid)).fetchone()
            if not row or not row['request']:
                raise FlowError('NOT_FOUND','未找到该视频段的任务快照。',404)
        frozen=json.loads(row['request'])
        request=frozen.get('original_request',frozen)
        if request.get('kind')!='video':
            raise FlowError('NOT_FOUND','未找到该视频段的任务快照。',404)
        assembly=request.get('prompt_assembly') or {}
        raw=assembly.get('raw_prompt')
        try:
            wire=json.loads(raw) if isinstance(raw,str) else {}
        except (ValueError,AttributeError):
            wire={}
        directory=wire.get('image_directory',[])
        names={item.get('asset_id'):item.get('name') for item in directory if isinstance(item,dict)}
        from .video_voice_profiles import ACCENT_LABELS, audible_speakers
        accents = request.get('speaker_accents',wire.get('speaker_accents',{}))
        speaker_names = {entry.get('speaker_ref'):entry.get('name') for entry in wire.get('speaker_directory',[])}
        speaker_accents = [{'speaker_ref':speaker,'name':speaker_names.get(speaker) or speaker,
                            'accent':accents[speaker],'label':ACCENT_LABELS[accents[speaker]]}
                           for speaker in audible_speakers(wire.get('dialogue',[]))
                           if speaker in accents and accents[speaker] in ACCENT_LABELS]
        # Preview the same rule that will be applied on first dispatch. Never
        # re-render a receipt for a sent request or a poll of an earlier attempt.
        if (row['status']=='QUEUED' and row['started_at'] is None and not row['source_job_id']
                and assembly.get('model_language_policy')):
            from .video_model_prompt import apply_queued_duty_visuals, apply_queued_speech_cadence
            apply_queued_speech_cadence(request)
            apply_queued_duty_visuals(request,{}, {'_segment':wire.get('segment') or {}})
        prompt=request.get('prompt') or assembly.get('final_prompt')
        frame = request.get('continuity_first_frame') or {}
        return {'job_id':jid,'source_job_id':row['source_job_id'],'episode_id':eid,'segment_id':sid,'status':row['status'],
                'first_frame_source_segment':frame.get('source_segment_id'),
                'tail_frame_pending':bool(assembly.get('tail_frame_pending') and row['status'] in ('QUEUED', 'RUNNING') and row['started_at'] is None),
                'dispatch_started_at':row['started_at'],'physical_dispatch':bool(row['physical']),
                'compiler_version':assembly.get('compiler_version'),'constraints_version':assembly.get('constraints_version'),
                'prompt':prompt,'prompt_sha256':hashlib.sha256(prompt.encode('utf-8')).hexdigest() if isinstance(prompt,str) else None,
                'references':self._display_references(request.get('references',[]),names),
                'speaker_accents':speaker_accents,
                'audio_references':[{k:a[k] for k in ('speaker_ref','stage_id','id') if k in a} for a in request.get('audio_references',[])]}

    def _refresh_queued_accents(self, p, job, row):
        if not p.get('character_accents'):
            return
        from .video_voice_profiles import audible_speakers, segment_accents
        request = job['request']
        speakers = audible_speakers(row['_dialogue'])
        accents = segment_accents(p, row['_dialogue'])
        previous = request.get('speaker_accents')
        if previous is None:
            previous = json.loads(request.get('prompt_assembly', {}).get('raw_prompt','{}')).get('speaker_accents', {})
        if {speaker:previous[speaker] for speaker in speakers if speaker in previous} == accents:
            return
        _, compiled, _ = self._video_inputs(p, job['episode_id'], [row])[0]
        if any(request.get(key) != compiled.get(key) for key in
               ('references','audio_references','segment','duration','aspect','width','height')):
            raise FlowError('VIDEO_ACCENT_INPUT_CHANGED', '冻结的视频参考或分镜与当前输入不一致，请核对该片段。',409)
        if not (request.get('prompt_assembly') or {}).get('speech_bridge_policy'):
            compiled['prompt_assembly'].pop('speech_bridge_policy', None)
        request.update({key:compiled[key] for key in ('speaker_accents','prompt','prompt_assembly')})

    def _job_segments(self, project, job, **options):
        assembly = (job.get('request') or {}).get('prompt_assembly') or {}
        if assembly.get('compiler_version') and not assembly.get('speech_bridge_policy'):
            options['project_speech']=False
        return self._segments(project, job['episode_id'], job['media_mode'], **options)

    @staticmethod
    def _queued_image_change(job, row):
        if not row or job.get('retry_source_job_id') or job.get('recover_provider_result'):
            return False
        if any(issue.get('code')!='VIDEO_PROMPT_EDIT_STALE' for issue in row['missing']):
            return False
        previous=job['request'].get('references') or []
        current=row['references']
        old_ids=[ref.get('asset_id') for ref in previous]
        return (bool(old_ids) and old_ids==[ref.get('asset_id') for ref in current] and previous!=current
                and all(old==new or old.get('candidate_id')!=new.get('candidate_id')
                        for old,new in zip(previous,current)))

    def _refresh_queued_images(self, project, job, row):
        """Prove that the only replaced inputs are approved files for the same ordered assets."""
        if not self._queued_image_change(job,row):
            return None
        request=job['request']
        previous=request['references']
        current=row['references']
        assembly=request.get('prompt_assembly') or {}
        from .video_reference_binding import validate_directory
        try:
            wire=json.loads(assembly['raw_prompt'])
            validate_directory(previous,wire['image_directory'],wire['visual_binding_directory'])
        except (KeyError, TypeError, ValueError):
            return None
        # Rebuild the *current* locked plan using the former files only as a
        # fingerprint witness. They are neither read from disk nor submitted.
        historic_cache={ref['asset_id']:(ref,None) for ref in previous}
        historic,issues=self._job_segments(project,job,selected_cache=historic_cache)
        sid=job['segment_id']
        original=next((part for part in historic if part['segment_id']==sid),None)
        if issues or not self._video_matches(original,job):
            return None
        rebased_override=None
        revised_rows=None
        if not row['ready']:
            override=original.get('_prompt_override')
            if not override or not override.get('text'):
                return None
            revised=copy.copy(project)
            eid=job['episode_id']
            saved=project['video_prompt_overrides'][eid][sid]
            rebased_override={**saved,'base_input_sha256':row['_base_input_sha256']}
            revised['video_prompt_overrides']={**project['video_prompt_overrides'],
                eid:{**project['video_prompt_overrides'][eid],sid:rebased_override}}
            revised_rows,issues=self._job_segments(revised,job)
            row=next((part for part in revised_rows if part['segment_id']==sid),None)
            if issues or not row or not row['ready'] or row['references']!=current:
                return None
        for item, ref in zip(wire['image_directory'],current):
            item['candidate_id']=ref['candidate_id']
        validate_directory(current,wire['image_directory'],wire['visual_binding_directory'])
        request['references']=copy.deepcopy(current)
        assembly['raw_prompt']=json.dumps(wire,ensure_ascii=False)
        job['media_fingerprint']=row['input_sha256']
        job.setdefault('artifacts',{})['approved_image_refresh']=[
            {'asset_id':new['asset_id'],'from_candidate_id':old['candidate_id'],'candidate_id':new['candidate_id']}
            for old,new in zip(previous,current) if old!=new]
        return row,revised_rows,rebased_override

    def _current_job_input(self, p, job, *, check_continuity=False, automatic_frame=None,
                           refresh_accents=False, refresh_images=False):
        if self._target_kind(job) == 'media_image': return self._image_input(p, job['asset_id'], job['media_mode'])[0]
        if job['kind'] == 'media_export':
            result = self._export_input(p, job['episode_id'], job['media_mode'], verify_files=False)
            if not result['ready']: raise FlowError('EXPORT_PREFLIGHT_FAILED', '整集片段尚未完整或已过期。', 422)
            if job['request'].get('approved_only'):
                approved = self._project_media(p['id']).get('approved_videos', {})
                if any(jid not in approved for jid in result['selected'].values()):
                    raise FlowError('EXPORT_CHANGED', '本集视频批准状态已变化，请重新导出。', 409)
            return result['input_sha256']
        rows, _ = self._job_segments(p, job)
        row = next((r for r in rows if r['segment_id'] == job['segment_id']), None)
        refreshed=None
        override=None
        if refresh_images and not self._video_matches(row,job):
            refreshed=self._refresh_queued_images(p,job,row)
            if refreshed:
                row,revised_rows,override=refreshed
                if revised_rows is not None:
                    rows=revised_rows
        continuity = (job.get('request') or {}).get('continuity_first_frame') if check_continuity else None
        if (continuity or automatic_frame) and row:
            index = rows.index(row)
            previous_id = rows[index - 1]['segment_id'] if index else None
            jobs = self._tail_video_jobs(p['id'], job['episode_id'], previous_id) if previous_id else []
            if continuity:
                jobs = [candidate for candidate in jobs if candidate['id'] == continuity.get('source_job_id')]
                try:
                    source = self._tail_frame_source(p, job['episode_id'], rows, index, jobs,
                                                     automatic=bool(refresh_accents and job.get('automatic_tail_frame')))
                    if any(continuity.get(key) != value for key, value in source.items()):
                        raise FlowError('TAIL_FRAME_SOURCE_CHANGED', '排队后上一段尾帧来源已变化，未提交视频。', 409)
                except FlowError as exc:
                    old_marks = exc.code == 'TAIL_FRAME_DUTY_VEHICLE_CONFLICT'
                    if not old_marks and (not refreshed or exc.code not in {
                            'TAIL_FRAME_SOURCE_CHANGED','TAIL_FRAME_PREVIOUS_VIDEO_UNAVAILABLE'}):
                        raise
                    job['request'].pop('continuity_first_frame',None)
            elif self._video_matches(row, job):
                try:
                    source = self._tail_frame_source(p, job['episode_id'], rows, index, jobs, automatic=True,
                                                     batch_request_id=job.get('request_id'))
                except FlowError:
                    pass
                else:
                    if all(automatic_frame.get(key) == value for key, value in source.items()):
                        job['request']['continuity_first_frame'] = automatic_frame
        if self._video_matches(row, job):
            if refresh_accents:
                self._refresh_queued_accents(p,job,row)
                self._compose_video_request(p, job['episode_id'], rows, row, job['request'])
            if override:
                p['video_prompt_overrides'][job['episode_id']][job['segment_id']]=override
                self.store.advance_media_version(p)
            return job['media_fingerprint']
        if not row or not row['ready']: raise FlowError('VIDEO_PREFLIGHT_FAILED', '视频引用已失效。', 422)
        return row['input_sha256']

    @staticmethod
    def _target_kind(job):
        return job.get('media_target_kind', job['kind'])

    def run_job(self, job, owner_id):
        prepared = (self._prepare_automatic_tail_frame(job, owner_id)
                    if job.get('automatic_tail_frame') and not job.get('recover_provider_result') else None)
        try:
            return self._run_job(job, owner_id, prepared)
        finally:
            if prepared and prepared['created'] and not prepared.get('retained'):
                try:
                    self._safe_media_path(prepared['frame']['relative_path']).unlink(missing_ok=True)
                except (FlowError, OSError):
                    pass

    def _prepare_automatic_tail_frame(self, job, owner_id):
        from .storyboard_expansion import segment_rows
        from .video_tail_continuity import compatible_cut, continuous_scene, extract, verified_cached

        if (job.get('kind') != 'media_video' or job.get('request', {}).get('continuity_first_frame')
                or not hasattr(self.store, 'project_write') or getattr(self.store.lock.local, 'depth', 0)):
            return None
        pid, jid, eid = job['project_id'], job['id'], job['episode_id']
        with self.store.project_write(pid):
            self.store.load_scoped_jobs(ids=[jid])
            current = self.store.state['jobs'].get(jid)
            if (not current or current.get('owner_id') != owner_id or current.get('status') != 'RUNNING'
                    or not current.get('automatic_tail_frame') or current['request'].get('continuity_first_frame')):
                return None
            if self.store.connection.execute(
                    'SELECT job_id FROM dispatches WHERE job_id=? AND started_at IS NOT NULL UNION ALL SELECT job_id FROM provider_terminal WHERE job_id=?',
                    (jid, jid)).fetchone():
                return None
            p = self.store.project(pid)
            target = current['segment_id']
            board = p.get('storyboards', {}).get(eid, {})
            segments = segment_rows(board)
            index = next((i for i, (sid, _) in enumerate(segments) if sid == target), None)
            if not index:
                return None
            previous_id, previous = segments[index - 1]
            current_plan = segments[index][1]
            scenes = p.get('relationships', {}).get('episodes', {}).get(eid, {}).get('scenes', [])
            if not continuous_scene(previous, current_plan, scenes) or not compatible_cut(previous, current_plan, scenes=scenes):
                return None
            jobs = self._tail_video_jobs(pid, eid, previous_id)
            if not jobs:
                return None
            profile = self._profile('video')
            if ((profile.get('mode'), profile.get('protocol')) != ('real', 'comfyui')
                    or profile.get('configuration_sha256') != current['provider_identity'].get('configuration_sha256')):
                return None
            self._load_episode_source(p, eid)
            rows, issues = self._job_segments(p, current)
            index = next((i for i, row in enumerate(rows) if row['segment_id'] == target), None)
            if (not index or issues or not (self._video_matches(rows[index], current)
                                             or self._queued_image_change(current,rows[index]))):
                return None
            try:
                source = self._tail_frame_source(p, eid, rows, index, jobs, automatic=True,
                                                 batch_request_id=current.get('request_id'))
            except FlowError:
                return None
            cached = self._cached_tail_frame(source, target)
        # Neither network capability probes nor video verification/decoding
        # hold the writer transaction.
        try:
            if not self._supports_tail_frame(profile, fresh=True):
                return None
            frozen = verified_cached(self, source, cached)
            return {'frame': frozen, 'created': False} if frozen else {'frame': extract(self, source), 'created': True}
        except (FlowError, OSError):
            return None

    def _run_job(self, job, owner_id, prepared):
        from .media_providers import MediaProvider
        jid = job['id']; sink = lambda kind, payload: self.store.append_event(jid, owner_id, kind, payload)
        saved_result=None
        resume_export=False
        resume_original=False
        scoped=(self._target_kind(job) in ('media_image','media_video','media_export') and hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0))
        with (self.store.project_write(job['project_id']) if scoped else self.store.lock):
            if scoped:
                self.store.load_scoped_jobs(ids=[jid])
                p = self.store.project(job['project_id'])
                self._load_episode_source(p,job.get('episode_id'))
                if job.get('kind') == 'media_export':
                    self._load_export_jobs(p['id'], [job['episode_id']])
            current = self.store.state['jobs'].get(jid)
            if not current or current['status'] != 'RUNNING' or current.get('owner_id') != owner_id:
                raise FlowError('WORKER_OWNERSHIP_LOST', '媒体任务不属于当前后台。', 409)
            job = copy.deepcopy(current); terminal = self.store.journal_snapshot(jid)['terminal']
            sent = self.store.connection.execute('SELECT started_at,physical FROM dispatches WHERE job_id=?', (jid,)).fetchone()
            if terminal:
                saved_result=terminal['payload']
            elif sent and sent['started_at'] is not None:
                resume_export=job['kind']=='media_export' and not sent['physical']
                resume_original=bool(job.get('recover_provider_result') and job.get('provider_request_id'))
                if not (resume_export or resume_original):
                    saved_result={'status': 'UNKNOWN', 'error': '已发送任务结果未决，禁止自动重发。'}
            if saved_result is None and not resume_original:
                try:
                    profile = self._profile('video' if job['kind'] == 'media_export' else job['request'].get('media_kind', job['request']['kind']))
                    if profile.get('mode') != job['media_mode'] or (job['kind'] != 'media_export' and job['media_mode'] == 'real' and profile.get('configuration_sha256') != job['provider_identity'].get('configuration_sha256')):
                        raise FlowError('EXECUTION_MODE_CHANGED', '排队期间媒体模式或接口已变化，未发送。', 409)
                    if job['kind']=='media_image' and (not sent or sent['started_at'] is None):
                        self._upgrade_unsent_duty_image(self.store.project(job['project_id']),job['request'],profile)
                    continuity_check = {'check_continuity': True} if job['request'].get('continuity_first_frame') else {}
                    if job['kind'] == 'media_video' and (not sent or sent['started_at'] is None):
                        continuity_check['refresh_accents'] = True
                        continuity_check['refresh_images'] = True
                    if prepared and (not sent or sent['started_at'] is None) and not continuity_check.get('check_continuity'):
                        continuity_check['automatic_frame'] = prepared['frame']
                    if job['kind'] != 'media_poll' and self._current_job_input(
                            self.store.project(job['project_id']), job, **continuity_check) != job['media_fingerprint']:
                        raise FlowError('MEDIA_INPUT_CHANGED', '排队期间媒体输入已变化，未发送。', 409)
                except FlowError as exc:
                    saved_result={'status': 'FAILED', 'error': exc.message, 'error_code': exc.code}
            if saved_result is None and (not sent or sent['started_at'] is None):
                assembly = job['request'].get('prompt_assembly')
                if job.get('media_fingerprint') != current.get('media_fingerprint'):
                    # The request, its verified fingerprint and receipt must be
                    # durable together before claiming a provider dispatch.
                    job.setdefault('artifacts',{})['prompt_assembly']=assembly
                    current.update(request=job['request'],media_fingerprint=job['media_fingerprint'],artifacts=job['artifacts'])
                    self.store.save()
                elif assembly != current['request'].get('prompt_assembly'):
                    self.store.connection.execute(
                        """UPDATE jobs SET document=json_set(document,'$.request',json(?),'$.artifacts.prompt_assembly',json(?)) WHERE id=?""",
                        (json.dumps(job['request'],ensure_ascii=False),json.dumps(assembly,ensure_ascii=False),jid))
                    current['request'] = job['request']
                    current.setdefault('artifacts',{})['prompt_assembly'] = assembly
                elif prepared and job['request'].get('continuity_first_frame') is prepared['frame']:
                    frame = prepared['frame']
                    self.store.connection.execute(
                        "UPDATE jobs SET document=json_set(document,'$.request.continuity_first_frame',json(?)) WHERE id=?",
                        (json.dumps(frame, ensure_ascii=False), jid))
                    current['request']['continuity_first_frame'] = frame
                sink('dispatch_intent_refresh' if sent else 'dispatch_intent', {'provider_identity': job['provider_identity'], 'request_sha256': native.digest(job['request'])})
        if saved_result is None and prepared and (not sent or sent['started_at'] is None) and job['request'].get('continuity_first_frame') is prepared['frame']:
            prepared['retained'] = True
        if saved_result is not None:
            return self._finish(job, owner_id, saved_result)
        try:
            provider = MediaProvider(self._settings(), self.store.root)
            if resume_original:
                request = {**job['request'].get('original_request', job['request']),
                           'provider_request_id': job['provider_request_id']}
                resume_prepared = job.get('resume_prepared_h3')
                memory_resume = job.get('resume_h3_memory')
                if (resume_prepared == request['provider_request_id'] or memory_resume) and job['media_mode'] == 'real':
                    from .h3_staged.runner import run_staged_h3
                    config = provider.settings.load_configuration(job['provider_identity'])
                    if (not config.get('configured') or config.get('configuration_mismatch')
                            or config.get('protocol') != 'comfyui'):
                        output = {'status':'UNKNOWN','outputs':[], 'error':'原视频服务配置已变化，未继续采样。'}
                    else:
                        output = run_staged_h3(provider, request, provider._out(self.store.root / 'media' / jid),
                                               config, sink, resumed=True, prepare_id=resume_prepared,
                                               memory_resume=memory_resume,local_receipt=job.get('resume_local_receipt'))
                else:
                    output = provider.wait_for_result(request, self.store.root / 'media' / jid, event_sink=sink)
            elif job['kind'] == 'media_poll':
                sink('dispatch_started', {'physical': False, 'provider': 'manual_original_request_poll', 'method': 'GET', 'generation_posts': 0})
                request = copy.deepcopy(job['request']['original_request']); request['provider_request_id'] = job['request']['provider_request_id']
                output = provider.poll(request, self.store.root / 'media' / jid, event_sink=sink)
            elif job['kind'] == 'media_export':
                if not resume_export:
                    sink('dispatch_started', {'physical': False, 'provider': 'local_ffmpeg_export'})
                else:
                    sink('local_export_resume', {'provider': 'local_ffmpeg_export'})
                output = provider.concatenate(job['request']['ordered_files'], self.store.root / 'media' / jid)
            elif (job['request'].get('continuity_first_frame') and not (prepared and prepared.get('retained'))
                  and not self._supports_tail_frame(profile, fresh=True)):
                output = {'status': 'FAILED', 'outputs': [], 'error_code': 'TAIL_FRAME_H3_UNAVAILABLE',
                          'error': '专属本地 H3 的首帧引导不可用，未提交视频。'}
            else:
                output = provider.dispatch(job['request'], self.store.root / 'media' / jid, event_sink=sink)
            if isinstance(output, dict) and output.get('status') in ('WAITING_MEMORY','WAITING_LOCAL_SERVICE'):
                return self._defer_h3_memory(job, owner_id, output)
            if not isinstance(output, dict) or output.get('status') not in ('SUCCEEDED', 'FAILED', 'UNKNOWN'):
                raise ValueError('Invalid media provider result')
        except Exception as exc:
            if sqlite_busy(exc):
                raise
            output = {'status': 'FAILED' if job['kind']=='media_export' else 'UNKNOWN', 'error': '媒体执行异常，保留回执，未自动重试。'}
        return self._publish_media_result(job, owner_id, output)

    def _defer_h3_memory(self, job, owner_id, result):
        from .h3_staged.memory_queue import MEMORY_RETRY_COOLDOWN_SECONDS
        jid = job['id']
        with self.store.project_write(job['project_id']):
            self.store.load_scoped_jobs(ids=[jid])
            current = self.store.state['jobs'][jid]
            if current['status'] != 'RUNNING' or current.get('owner_id') != owner_id:
                raise FlowError('WORKER_OWNERSHIP_LOST', '媒体任务归属已变化。', 409)
            if result.get('status')=='WAITING_LOCAL_SERVICE':
                reference=result.get('provider_request_id')
                if reference:
                    row=self.store.connection.execute("SELECT payload,created_at FROM provider_events WHERE job_id=? AND kind IN ('provider_submitted','local_h3_submission_intent','local_h3_bundle_receipt') ORDER BY event_id DESC LIMIT 1",(jid,)).fetchone()
                    receipt=({**json.loads(row['payload']),'accepted_at':row['created_at']} if row else {})
                    if (receipt.get('protocol')!='comfyui_h3_two_stage' or receipt.get('provider_request_id')!=reference
                            or receipt.get('stage') not in ('prepare','sample','decode')):
                        raise FlowError('LOCAL_RECEIPT_CHANGED','上次生成回执不匹配，未继续。',409)
                    current.update(provider_request_id=reference,recover_provider_result=True,resume_local_receipt=receipt)
                    if receipt['stage']=='prepare':
                        current['resume_prepared_h3']=reference
                        current.pop('resume_h3_memory',None)
                    else:
                        current.pop('resume_prepared_h3',None)
                        current['resume_h3_memory']={'provider_request_id':reference,'from_checkpoint':True}
                self.store.append_event(jid,owner_id,'local_h3_waiting_service',
                                        {'provider_request_id':reference,'reason':result['error']})
                current.update(status='QUEUED',stage='waiting_local_runtime',error=None,owner_id=None,
                               lease_until=None,local_runtime_resume_after=time.time()+8)
                self.store.save()
                return self.engine._public_job(current)
            original = current.get('resume_h3_memory') or {}
            provider_id = result.get('provider_request_id') or original.get('provider_request_id')
            if provider_id:
                current.update(provider_request_id=provider_id, recover_provider_result=True,
                               resume_h3_memory={**original, 'provider_request_id':provider_id})
                current.pop('resume_prepared_h3', None)
                if result.get('decode_oom_id'):
                    current['resume_h3_memory']['decode_oom_id'] = result['decode_oom_id']
            self.store.append_event(jid, owner_id, 'local_h3_waiting_memory',
                                    {'provider_request_id':provider_id, 'reason':result['error']})
            current.update(status='QUEUED', stage='waiting_host_memory', error=None,
                           owner_id=None, lease_until=None,
                           host_memory_resume_after=time.time()+MEMORY_RETRY_COOLDOWN_SECONDS)
            self.store.save()
            return self.engine._public_job(current)

    def _publish_media_result(self, job, owner_id, result):
        try:
            if not self.store.journal_snapshot(job['id'])['terminal']:
                self.store.append_event(job['id'], owner_id,
                                        'terminal' if result['status']=='SUCCEEDED' else 'terminal_error', result)
            return self._finish(job, owner_id, result)
        except sqlite3.OperationalError as exc:
            if sqlite_busy(exc):
                exc.retained_media_result = result
            raise

    def _video_completion_proof(self, job, output):
        # File hashing and native episode projection must not hold the
        # shared writer; both have a short compare-before-commit below.
        stamp,digest=self._verified_file_stamp(output['relative_path'],output.get('sha256'),with_digest=True)
        with self.store.read_context():
            p=self.engine._read_project(job['project_id'])
            wb=json.loads(self.store.connection.execute(
                "SELECT value FROM meta WHERE key='workbench'").fetchone()[0])
            self.store.state['workbench']=wb
            self._load_episode_source(p,job.get('episode_id'))
            try:
                matches=self._current_job_input(p,job)==job['media_fingerprint']
            except FlowError:
                matches=False
            return {'stamp':stamp,'digest':digest,'version':p['version'],'matches':matches,
                    'mode':(wb.get('media_settings') or {}).get('mode'),
                    'inputs':self._approval_inputs(self._project_media(p['id']))}

    def _finish(self, job, owner_id, result):
        scoped=(self._target_kind(job) in ('media_image','media_video','media_export') and hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0))
        export_stamp=None
        video_proof=None
        if scoped and self._target_kind(job)=='media_video' and result.get('status')=='SUCCEEDED':
            try:
                video_proof=self._video_completion_proof(job,result['outputs'][0])
                from .duty_review import review
                evidence=review(job,self._file_exists(result['outputs'][0]['relative_path']))
                if evidence:
                    result={**result, 'duty_review':evidence}
                    if evidence['state']=='flagged':
                        first=evidence['evidence'][0]
                        mark={'red_tab':'红色胸标','grey_band':'灰色条带'}[first['code']]
                        result={**result,'status':'FAILED','error_code':'DUTY_WARDROBE_MARK',
                                'error':f"第{first['shot']}镜 {first['seconds'][0]:g} 秒起疑似{mark}，原回执和文件已保留，未替换选片。",
                                'review_outputs':result['outputs'],'outputs':[]}
            except (FlowError,ValueError,KeyError,TypeError,IndexError,OSError):
                result={**result,'status':'FAILED','outputs':[],
                        'error':'视频产物未通过本地完整性检查，已保留原回执。'}
        if scoped and job['kind']=='media_export' and result.get('status')=='SUCCEEDED':
            try:
                output=result['outputs'][0]
                export_stamp=self._verified_file_stamp(output['relative_path'],output['sha256'])
            except (FlowError,ValueError,KeyError,TypeError,IndexError,OSError):
                result={**result,'status':'FAILED','outputs':[],'error':'合并文件未通过完整性检查，未登记可下载结果。'}
        with (self.store.project_write(job['project_id']) if scoped else self.store.lock):
            if scoped:
                self.store.load_scoped_jobs(ids=[job['id']])
                p = self.store.project(job['project_id'])
                if self._target_kind(job)!='media_video':
                    self._load_episode_source(p,job.get('episode_id'))
                if job.get('kind') == 'media_export':
                    self._load_export_jobs(p['id'], [job['episode_id']])
            j = self.store.state['jobs'][job['id']]; p = self.store.project(j['project_id'])
            if j['status'] != 'RUNNING' or j.get('owner_id') != owner_id: raise FlowError('WORKER_OWNERSHIP_LOST', '媒体任务归属已变化。', 409)
            status = result.get('status', 'UNKNOWN'); outputs = copy.deepcopy(result.get('outputs', []))
            try:
                if status == 'SUCCEEDED':
                    if j['kind'] == 'media_export' and self._current_job_input(p, j) != j['media_fingerprint']:
                        raise FlowError('EXPORT_CHANGED', '合并期间选定视频已变化，请重新导出。', 409)
                    expected = j['request'].get('candidate_count', 1)
                    target_kind = self._target_kind(j)
                    if not isinstance(outputs, list) or not outputs: raise ValueError('Missing media outputs')
                    if target_kind != 'media_image' and len(outputs) != expected: raise ValueError('Output count mismatch')
                    for item in outputs:
                        stamp=video_proof['stamp'] if video_proof else export_stamp
                        if stamp is None:
                            path, digest = self._file(item['relative_path'], item.get('sha256'))
                        else:
                            path=self._file_exists(item['relative_path'])
                            current_stat=path.stat()
                            if stamp!=(current_stat.st_dev,current_stat.st_ino,current_stat.st_size,current_stat.st_mtime_ns):
                                if video_proof:
                                    raise FlowError('MEDIA_FILE_CHANGED','视频文件在检查后已变化，原回执保留。',409)
                                raise FlowError('EXPORT_CHANGED','合并文件在检查后已变化，请重新导出。',409)
                            digest=video_proof['digest'] if video_proof else item['sha256']
                        target_kind = self._target_kind(j)
                        if target_kind == 'media_image':
                            if (item.get('width'), item.get('height')) != (2048, 1152): raise ValueError('Output dimensions mismatch')
                        else:
                            from .video_format import checked, SIZES
                            w,h=item.get('width'),item.get('height')
                            declared=j['request'].get('aspect') or j['request'].get('original_request',{}).get('aspect')
                            if j['request'].get('kind')=='export':
                                first=(j['request'].get('ordered_files') or [{}])[0]
                                valid=(w,h)==(first.get('width'),first.get('height'))
                            elif declared:valid=(w,h)==SIZES[checked(declared)]
                            else:valid=type(w) is int and type(h) is int and w>0 and h>0 and w*9==h*16
                            if not valid:raise ValueError('视频尺寸与项目设置或原片规格不一致')
                        if target_kind in ('media_video', 'media_export') and abs(item.get('duration', -1) - j['request']['duration']) > .15: raise ValueError('Output duration mismatch')
                        if not item['relative_path'].startswith('media/' + j['id'] + '/'):
                            raise ValueError('Provider output does not belong to this job')
                        item['sha256'] = digest; item['url'] = self._url(item['relative_path'])
                        if target_kind == 'media_image':
                            from PIL import Image
                            with Image.open(path) as image:
                                if image.size != (2048, 1152): raise ValueError('Actual image dimensions mismatch')
                                preview = image.convert('RGB'); preview.thumbnail((512, 288))
                                thumbnail = path.with_name(path.stem + '.thumb.jpg')
                                if thumbnail.is_symlink(): raise ValueError('Thumbnail cannot be a link')
                                preview.save(thumbnail, 'JPEG', quality=85)
                            item['thumbnail_relative_path'] = thumbnail.relative_to(self.store.root).as_posix()
                            item['thumbnail_url'] = self._url(item['thumbnail_relative_path'])
                            if item.get('original_relative_path'): item['original_url'] = self._url(item['original_relative_path'])
                    if target_kind == 'media_image':
                        counts = {'requested_candidate_count': expected, 'received_candidate_count': len(outputs)}
                        result = {**result, **counts}
                        j.update(counts)
                        if len(outputs) != expected:
                            warning = {'code': 'CANDIDATE_COUNT_DIFFERENT',
                                       'message': f'请求{expected}张，实际返回{len(outputs)}张；已保留可审核图片，未自动补发。',
                                       'requested': expected, 'received': len(outputs)}
                            result = {**result, 'warning': warning}
                            j['warning'] = copy.deepcopy(warning)
                    current_video=False
                    if self._target_kind(j)=='media_video':
                        if video_proof is not None:
                            mode=(self.store.state['workbench'].get('media_settings') or {}).get('mode')
                            current_video=(video_proof['matches'] and video_proof['version']==p['version']
                                           and video_proof['mode']==mode and video_proof['inputs']==
                                           self._approval_inputs(self._project_media(p['id'])))
                        else:
                            try:current_video=self._current_job_input(p,j)==j['media_fingerprint']
                            except FlowError:pass
                    self.store.advance_media_version(p)
                    if self._target_kind(j) == 'media_image':
                        record = self._project_media(p['id'], True)['assets'].setdefault(j['asset_id'], {'candidates': [], 'selected_candidate_id': None})
                        for index, item in enumerate(outputs):
                            cid = j['id'] + '_' + str(index + 1)
                            if not any(c['id'] == cid for c in record['candidates']):
                                record['candidates'].append({**item, 'id': cid, 'candidate_id': cid, 'asset_id': j['asset_id'], 'job_id': j['id'],
                                    'provider_mode': j['media_mode'], 'fixture': j['media_mode'] == 'fixture', 'status': 'PENDING_REVIEW',
                                    'input_sha256': j['media_fingerprint'], 'source_job_id': j.get('source_job_id'), 'created_at': time.time()})
                    if current_video:
                        state = self._project_media(p['id'], True)
                        state.setdefault('selected_videos', {}).setdefault(j['episode_id'], {})[j['segment_id']] = j['id']
                    j['published'] = True
            except FlowError as exc:
                status = 'FAILED'; result = {**result, 'error': exc.message, 'error_code': exc.code}; outputs = []
            except (ValueError, KeyError, TypeError, OSError):
                status = 'FAILED'; result = {**result, 'error': '媒体产物未完整保存或技术元数据不匹配，未登记可用结果。'}; outputs = []
            j.update(status=status, stage='completed' if status == 'SUCCEEDED' else status.lower(), error=result.get('error'),
                     finished_at=time.time(), lease_until=None, provider_result=copy.deepcopy(result), media_outputs=outputs,
                     provider_request_id=result.get('provider_request_id') or j.get('provider_request_id') or j['request'].get('provider_request_id'), raw_available=True)
            if result.get('duty_review'):
                j['duty_review']=copy.deepcopy(result['duty_review'])
            j.pop('recover_provider_result', None)
            j.pop('resume_prepared_h3', None)
            j.pop('resume_h3_memory', None)
            j.pop('host_memory_resume_after', None)
            j.pop('resume_local_receipt', None)
            j.pop('local_runtime_resume_after', None)
            if j['kind']=='media_poll' and result.get('upstream_terminal'):
                j['original_request_resolved']=True
            self.store.save(); return self.engine._public_job(j)

    def _load_export_jobs(self, pid, episode_ids):
        if not episode_ids:
            return
        placeholders = ','.join('?' for _ in episode_ids)
        query = self.store.JOB_DETAIL_SUMMARY_SELECT + (
            " WHERE j.project_id=? AND ((j.kind IN ('media_video','media_poll') AND j.status='SUCCEEDED')"
            " OR j.kind='media_export') AND json_extract(j.document,'$.episode_id') IN (" + placeholders + ')')
        for row in self.store.connection.execute(query, (pid, *episode_ids)):
            if row['id'] not in self.store.state['jobs']:
                self.store.state['jobs'][row['id']] = self.store.decode_job(row)
                readonly=getattr(self.store.lock.local,'readonly_job_ids',None)
                if readonly is not None:readonly.add(row['id'])

    @staticmethod
    def _approval_jobs(db,pid,job_id=None):
        """Only immutable selection facts, never full request/response histories."""
        groups={}
        sql="""SELECT j.id,s.public_document FROM jobs j
            JOIN job_search_projection s ON s.job_id=j.id
            WHERE j.project_id=? AND j.kind IN ('media_video','media_poll')
              AND j.status='SUCCEEDED'"""
        for row in db.execute(sql+(' AND j.id=?' if job_id is not None else ''),
                              (pid,job_id) if job_id is not None else (pid,)):
            j=json.loads(row[1])
            if not j.get('published') or MediaService._target_kind(j)!='media_video':continue
            j={k:j.get(k) for k in ('id','kind','media_target_kind','episode_id','segment_id','created_at',
                'media_mode','media_fingerprint','reference_binding_policy','voice_binding_policy','media_outputs')}
            j['id']=row[0]
            groups.setdefault((j['episode_id'],j['segment_id']),{})[j['id']]=j
        return groups

    @staticmethod
    def _approval_inputs(pm):
        # Selected outputs/approvals can change while a second video is being
        # generated. Only actual image/voice/appearance inputs invalidate the
        # compiled snapshot; output changes are checked per segment below.
        return {k:v for k,v in pm.items() if k not in (
            'selected_videos','approved_videos','deferred_image_batches')}

    @staticmethod
    def _approval_pointer(pm,eid,sid):
        return pm.get('selected_videos',{}).get(eid,{}).get(sid)

    @staticmethod
    def _approval_receipt(db,wb,pid,body):
        from .store import RequestReceipts
        rid=body.get('request_id')
        if not isinstance(rid,str) or not rid.strip() or len(rid)>200:
            raise FlowError('REQUEST_ID_REQUIRED','需要唯一request_id。',422)
        key=pid+':'+rid
        # Response representation is not part of the mutation identity. Old
        # callers and the lightweight page may safely replay the same click.
        digest=native.digest({'action':'approve_all_videos',**{k:v for k,v in body.items()
            if k not in ('expected_version','request_id','compact_result')}})
        old=wb.get('media',{}).get('requests',{}).get(key)
        previous=native.digest({'action':'approve_all_videos',**{k:v for k,v in body.items()
            if k not in ('expected_version','request_id')}})
        if old and old['sha256'] not in (digest,previous):
            raise FlowError('REQUEST_ID_CONFLICT','request_id已用于不同媒体操作。',409)
        if not old and key in RequestReceipts(db,pid):
            raise FlowError('REQUEST_ID_CONFLICT','request_id已用于其他任务。',409)
        return key,digest,old

    def _prepare_video_approval(self,pid,body,job_id=None):
        """Read a consistent WAL snapshot, then hash new videos outside it."""
        require_writable(self.store.root)
        with self.store.read_context():
            db=self.store.connection
            row=db.execute('SELECT document FROM projects WHERE id=?',(pid,)).fetchone()
            if not row:raise FlowError('NOT_FOUND','项目不存在。',404)
            raw_project=row[0];p=json.loads(raw_project)
            if p.get('deleted_at'):raise FlowError('NOT_FOUND','项目不存在。',404)
            path='$.media.projects.'+json.dumps(pid,ensure_ascii=False)
            meta=db.execute("""SELECT json_extract(value,'$.media_settings'),json_extract(value,?)
                FROM meta WHERE key='workbench'""",(path,)).fetchone()
            settings=json.loads(meta[0]) if meta and meta[0] else {}
            pm=json.loads(meta[1]) if meta and meta[1] else {'assets':{}}
            wb={'media_settings':settings,'media':{'projects':{pid:pm},'requests':{}}}
            if job_id is None:
                receipt_path='$.media.requests.'+json.dumps(pid+':'+str(body.get('request_id')),ensure_ascii=False)
                r=db.execute("SELECT json_extract(value,?) FROM meta WHERE key='workbench'",(receipt_path,)).fetchone()
                if r and r[0]:wb['media']['requests'][pid+':'+str(body.get('request_id'))]=json.loads(r[0])
                _,_,old=self._approval_receipt(db,wb,pid,body)
                if old:return {'receipt':old,'version':p['version']}
            self.store.expected(p,body)
            state=self.store.state;state['projects'][pid]=p;state['workbench']=wb
            mode=self._profile('video')['mode']
            groups=self._approval_jobs(db,pid,job_id);records=pm.get('approved_videos',{})
            if job_id is not None:
                matching={k:{job_id:g[job_id]} for k,g in groups.items() if job_id in g}
                if not matching:
                    j=db.execute('SELECT kind FROM jobs WHERE id=? AND project_id=?',(job_id,pid)).fetchone()
                    if not j or j[0] not in ('media_video','media_poll'):
                        raise FlowError('NOT_FOUND','视频任务不存在。',404)
                    raise FlowError('VIDEO_NOT_READY','视频尚未完成。',409)
                targets=matching
            else:targets=groups
            rows_by_episode={};selected_cache={};shared=None;plans=[];skipped=[];existing=[]
            for (eid,sid),candidates in sorted(targets.items()):
                pointer=self._approval_pointer(pm,eid,sid)
                # Already-reviewed selected results need no new approval or
                # file read. Their current/stale status still comes from the
                # ordinary video view/export preflight.
                if job_id is None and pointer in candidates and pointer in records:
                    siblings=[k for k,v in records.items() if v.get('episode_id')==eid and v.get('segment_id')==sid]
                    if siblings==[pointer]:
                        existing.append(pointer);continue
                try:
                    if eid not in rows_by_episode:
                        self._load_episode_source(p,eid)
                        if shared is None:shared=native.storyboard_batch(p)
                        rows_by_episode[eid]={r['segment_id']:r for r in self._segments(p,eid,mode,selected_cache,shared=shared)[0]}
                    row=rows_by_episode[eid].get(sid)
                    valid=[j for j in candidates.values() if j['media_mode']==mode and self._video_matches(row,j)]
                    chosen=(valid[0] if job_id is not None and valid else
                        next((j for j in valid if j['id']==pointer),None) if pointer else
                        max(valid,key=lambda j:(j.get('created_at') or 0,j['id']),default=None))
                    if not chosen:raise FlowError('VIDEO_STALE','当前视频已失效，请重新生成后确认。',409)
                    plans.append({'job':chosen,'pointer':pointer,'candidates':groups[(eid,sid)]})
                except FlowError as exc:
                    if job_id is not None:raise
                    skipped.append({'episode_id':eid,'segment_id':sid,'reason':exc.message})
        checked=[]
        for plan in plans:
            j=plan['job'];output=(j.get('media_outputs') or [{}])[0]
            try:
                plan['stamp']=self._verified_file_stamp(output.get('relative_path'),output.get('sha256'))
                checked.append(plan)
            except (FlowError,OSError) as exc:
                if job_id is not None:
                    if isinstance(exc,FlowError):raise
                    raise FlowError('MEDIA_FILE_MISSING','媒体文件已丢失。',422) from exc
                skipped.append({'episode_id':j['episode_id'],'segment_id':j['segment_id'],
                    'reason':exc.message if isinstance(exc,FlowError) else '媒体文件已丢失。'})
        return {'version':p['version'],'raw_project':raw_project,'settings':settings,
                'inputs':self._approval_inputs(pm),'plans':checked,'skipped':skipped,'existing':existing}

    def _commit_video_approval(self,pid,body,snapshot,job_id=None):
        """No native recompilation, file hashing, or project rewriting under the writer lock."""
        from .store import encode
        with self.store._short_write() as db:
            require_writable(self.store.root)
            row=db.execute("SELECT version,document,json_extract(document,'$.deleted_at') FROM projects WHERE id=?",(pid,)).fetchone()
            if not row or row[2]:raise FlowError('NOT_FOUND','项目不存在。',404)
            version=row[0]
            wbrow=db.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()
            wb=json.loads(wbrow[0]) if wbrow else {}
            if job_id is None:
                key,digest,old=self._approval_receipt(db,wb,pid,body)
                if old:return {'version':version,'summary':copy.deepcopy(old['summary']),'replayed':True}
            if snapshot.get('receipt') or row[1]!=snapshot['raw_project'] or version!=snapshot['version']:
                raise FlowError('VERSION_CONFLICT','批准期间项目已变化，请刷新后重试。',409)
            media=wb.setdefault('media',{'projects':{},'requests':{}})
            pm=media['projects'].setdefault(pid,{'assets':{}})
            if wb.get('media_settings',{})!=snapshot['settings'] or self._approval_inputs(pm)!=snapshot['inputs']:
                raise FlowError('VIDEO_STALE','批准期间参考资料或媒体接口已变化，请刷新后重试。',409)
            records=pm.setdefault('approved_videos',{})
            groups=self._approval_jobs(db,pid,job_id) if snapshot['plans'] else {}
            approved=[];skipped=list(snapshot['skipped']);existing=list(snapshot['existing'])
            by_segment={}
            for jid,record in records.items():
                by_segment.setdefault((record.get('episode_id'),record.get('segment_id')),[]).append(jid)
            for plan in snapshot['plans']:
                j=plan['job'];eid,sid=j['episode_id'],j['segment_id'];jid=j['id']
                try:
                    current=groups.get((eid,sid),{})
                    if (current.get(jid)!=j or (job_id is None and
                        (self._approval_pointer(pm,eid,sid)!=plan['pointer'] or
                         (not plan['pointer'] and current!=plan['candidates'])))):
                        raise FlowError('VIDEO_STALE','当前成片已变化，请刷新后确认。',409)
                    output=(j.get('media_outputs') or [{}])[0]
                    stat=self._file_exists(output.get('relative_path')).stat()
                    if plan['stamp']!=(stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns):
                        raise FlowError('MEDIA_FILE_CHANGED','媒体文件内容已变化，请重新检查。',422)
                except (FlowError,OSError) as exc:
                    if job_id is not None:
                        if isinstance(exc,FlowError):raise
                        raise FlowError('MEDIA_FILE_MISSING','媒体文件已丢失。',422) from exc
                    skipped.append({'episode_id':eid,'segment_id':sid,
                        'reason':exc.message if isinstance(exc,FlowError) else '媒体文件已丢失。'});continue
                siblings=by_segment.get((eid,sid),[])
                for old_id in siblings:
                    if old_id!=jid:records.pop(old_id,None)
                if jid in records:
                    existing.append(jid)
                else:
                    records[jid]={'reviewed_at':time.time(),'episode_id':eid,'segment_id':sid};approved.append(jid)
            summary={'approved':approved,'already_approved':existing,'skipped':skipped}
            if job_id is None:
                media['requests'][key]={'sha256':digest,'review':True,'summary':copy.deepcopy(summary)}
            # Write just the media approval metadata; never rewrite the full
            # project or any queue/job/receipt document.
            db.execute("UPDATE meta SET value=? WHERE key='workbench'",(encode(wb),))
            if job_id is not None:
                j=snapshot['plans'][0]['job']
                return {'job_id':job_id,'episode_id':j['episode_id'],'segment_id':j['segment_id'],'approved':True,'version':version}
            return {'version':version,'summary':summary,'replayed':False}

    def approve_video(self,pid,job_id,body):
        snapshot=self._prepare_video_approval(pid,body,job_id)
        return self._commit_video_approval(pid,body,snapshot,job_id)

    def approve_all_videos(self,pid,body):
        snapshot=self._prepare_video_approval(pid,body)
        result=self._commit_video_approval(pid,body,snapshot)
        # Compatibility for external callers requiring the old project
        # detail. The production page requests only the compact result.
        result['project']=None if body.get('compact_result') is True else self.engine.detail(pid)
        return result

    def video_status(self, pid, eid):
        """Queue and saved-output counts without compiling or hashing any media."""
        with self.store.read_context():
            db=self.store.connection
            project=db.execute("""SELECT p.version,c.deleted_at,v.episode_totals FROM project_cards c
                JOIN projects p ON p.id=c.project_id JOIN project_video_counts v ON v.project_id=c.project_id
                WHERE c.project_id=?""",(pid,)).fetchone()
            if not project or project['deleted_at']:
                raise FlowError('NOT_FOUND','项目不存在。',404)
            episodes={episode_id:{'total':total or 0,'finished':0,'approved':0}
                      for episode_id,total in json.loads(project['episode_totals']).items()}
            path='$.media.projects.'+json.dumps(pid,ensure_ascii=False)
            meta=db.execute("""SELECT json_extract(value,?),json_extract(value,?),json_extract(value,'$.media_settings.mode')
                FROM meta WHERE key='workbench'""",(path+'.selected_videos',path+'.approved_videos')).fetchone()
            pointers=json.loads(meta[0]) if meta and meta[0] else {}
            approved=json.loads(meta[1]) if meta and meta[1] else {}
            mode=(meta[2] or 'fixture') if meta else 'fixture'
            from .production_policy import production
            if production(self.engine):mode='real'
            if getattr(self.engine.provider,'execution_policy','fixture')=='fixture':
                mode='fixture'
            chosen={};active=False;current=[];running=[];latest_video={}
            # Only a running job in the viewed episode needs its lease. Historical
            # jobs can have multi-megabyte documents on separate database pages.
            for row in db.execute("""SELECT j.id,j.kind,j.status,
                json_extract(s.public_document,'$.episode_id') eid,json_extract(s.public_document,'$.segment_id') sid,
                json_extract(s.public_document,'$.media_target_kind') target,
                json_extract(s.public_document,'$.media_mode') mode,json_extract(s.public_document,'$.created_at') created,
                json_extract(s.public_document,'$.media_outputs[0].url') url
                FROM jobs j INDEXED BY jobs_status_kind_project
                CROSS JOIN job_search_projection s INDEXED BY job_media_cards_v1 ON s.job_id=j.id
                WHERE j.status IN (SELECT DISTINCT status FROM jobs) AND j.project_id=?
                AND j.kind IN ('media_video','media_export','media_poll') ORDER BY j.id""",(pid,)):
                kind=row['target'] or row['kind']
                if kind not in ('media_video','media_export'):
                    continue
                pending=row['status'] in ('QUEUED','RUNNING')
                active=active or pending
                if kind=='media_video' and row['mode']==mode and row['eid'] in episodes and row['sid']:
                    key=(row['eid'],row['sid'])
                    if key not in latest_video or (row['created'] or 0,row['id']) > latest_video[key][0]:
                        latest_video[key]=((row['created'] or 0,row['id']),row['status'])
                if row['eid']==eid:
                    current.append((row['id'],row['status'],row['url'],row['id'] in approved))
                    if row['status']=='RUNNING':
                        running.append(row)
                if kind!='media_video' or row['status']!='SUCCEEDED' or row['mode']!=mode or not row['url']:
                    continue
                episode_id,segment_id=row['eid'],row['sid']
                pointer=pointers.get(episode_id,{}).get(segment_id)
                if pointer and pointer!=row['id']:
                    continue
                key=(episode_id,segment_id)
                if key not in chosen or (row['created'] or 0)>chosen[key][0]:
                    chosen[key]=(row['created'] or 0,row['id'])
            for (episode_id,_),(_,jid) in chosen.items():
                if episode_id in episodes:
                    episodes[episode_id]['finished']+=1
                    episodes[episode_id]['approved']+=int(jid in approved)
            progress={}
            for row in running:
                job=dict(db.execute("SELECT id,kind,status,lease_until,owner_id FROM jobs WHERE id=?",(row['id'],)).fetchone())
                public=self.engine._public_job(job)
                progress[row['id']]={'media_progress':public.get('media_progress'),'worker_disconnected':public.get('worker_disconnected',False)}
            control_row=db.execute("SELECT value FROM meta WHERE key='controls'").fetchone()
            controls=json.loads(control_row['value']) if control_row else {}
            queue_summary={name:sum(state==status for _,state in latest_video.values()) for name,status in
                           (('queued','QUEUED'),('running','RUNNING'),('failed','FAILED'),('unknown','UNKNOWN'))}
            from .queue_controls import execution_state
            health,lost=execution_state(db,pid)
            disconnected=sum(state=='RUNNING' and ident in lost for (_,ident),state in latest_video.values())
            queue_summary.update(disconnected=disconnected,worker_available=health['worker_available'],
                                 running=queue_summary['running']-disconnected)
            if queue_summary['unknown']:
                # Only latest unresolved IDs need a receipt lookup. Never read a full
                # project document or scan media files while refreshing progress.
                pending=[]
                for (episode, segment), ((_,job_id), state) in sorted(latest_video.items()):
                    if state!='UNKNOWN':continue
                    record=db.execute('''SELECT json_extract(j.document,'$.error'),
                        (SELECT json_extract(e.payload,'$.stage') FROM provider_events e
                         WHERE e.job_id=coalesce(json_extract(j.document,'$.source_job_id'), j.id)
                         AND e.kind='provider_submitted' ORDER BY event_id DESC LIMIT 1)
                        FROM jobs j WHERE j.id=?''',(job_id,)).fetchone()
                    error,stage=(record or ('',None))
                    label={'prepare':'素材准备','sample':'画面与声音采样','decode':'成片解码'}.get(stage,'生成')
                    problem=('查询超时' if re.search(r'timed? ?out|超时',error or '',re.I) else
                             '服务连接中断' if re.search(r'502|503|断开|断线|无法读取|连接中断',error or '') else '结果未确认')
                    pending.append({'episode_id':episode,'segment_id':segment,'reason':label+'阶段'+problem})
                    if len(pending)==5:break
                queue_summary['unknown_details']=pending
            queue_summary['paused']=bool(controls.get('_global',{}).get('paused') or controls.get(pid,{}).get('paused'))
            return {'version':project['version'],'mode':mode,'episodes':episodes,'active':active,'queue_summary':queue_summary,
                    'episode_token':native.digest(current),'progress':progress}

    def videos(self, pid, episode_id=None, compact=False, preflight_only=False):
        if not compact or not episode_id or getattr(self.store.lock.local, 'depth', 0):
            return self._preflight_locked(pid,episode_id) if preflight_only else self._videos_locked(pid,episode_id)
        from contextlib import nullcontext
        with self.store.read_context():
            db=self.store.connection
            board_path='$.storyboards.'+json.dumps(episode_id,ensure_ascii=False)
            row=db.execute("""SELECT json_set(json_remove(document,'$.source_history','$.draft_history',
                '$.draft_staging_history','$.planning_staging_history'),'$.storyboards',json_object(?,json_extract(document,?))) AS document
                FROM projects WHERE id=?""",(episode_id,board_path,pid)).fetchone()
            if not row:raise FlowError('NOT_FOUND','项目不存在。',404)
            p=json.loads(row['document'])
            if p.get('deleted_at'):raise FlowError('NOT_FOUND','项目不存在。',404)
            if not any(e['id']==episode_id for e in p.get('episodes',[])):raise FlowError('EPISODE_NOT_FOUND','集数不存在。',404)
            path='$.media.projects.'+json.dumps(pid,ensure_ascii=False)
            meta=db.execute("SELECT json_extract(value,'$.media_settings'),json_extract(value,?),json_extract(value,'$.revision') FROM meta WHERE key='workbench'",(path,)).fetchone()
            settings=json.loads(meta[0]) if meta and meta[0] else {'mode':'fixture','active':{'image':None,'video':None},'items':{}}
            pm=json.loads(meta[1]) if meta and meta[1] else {'assets':{}}
            state=self.store.state;state['projects'][pid]=p
            state['workbench']={'revision':meta[2] or 0 if meta else 0,'media_settings':settings,'media':{'projects':{pid:pm},'requests':{}}}
            jobs=[self.store.decode_job(r) for r in db.execute(self.store.JOB_WORKSPACE_SUMMARY_SELECT+
                """ WHERE j.rowid IN (
                    SELECT m.rowid FROM jobs m INDEXED BY jobs_status_kind_project
                    CROSS JOIN job_search_projection t INDEXED BY job_media_cards_v1 ON t.job_id=m.id
                    WHERE m.status IN (SELECT DISTINCT status FROM jobs) AND m.project_id=?
                    AND m.kind IN ('media_video','media_export','media_poll')
                    AND json_extract(t.public_document,'$.episode_id')=?)
                    ORDER BY json_extract(s0.public_document,'$.created_at') DESC,j.id DESC""",
                (pid,episode_id))]
            state['jobs'].update({j['id']:j for j in jobs})
            board=p.get('storyboards',{}).get(episode_id) or {};source=board.get('summary',{}).get('job_id') or board.get('source_job_id');seen=set()
            while source and source not in seen:
                seen.add(source)
                r=db.execute("SELECT id,project_id,kind,json_extract(document,'$.episode_id') episode_id,json_extract(document,'$.provider_identity') identity,json_extract(document,'$.source_job_id') source_job_id FROM jobs WHERE id=?",(source,)).fetchone()
                if not r:break
                j={'id':r['id'],'project_id':r['project_id'],'kind':r['kind'],'episode_id':r['episode_id'],'provider_identity':json.loads(r['identity']) if r['identity'] else {},'source_job_id':r['source_job_id']}
                state['jobs'][j['id']]=j;source=j.get('source_job_id') if j['kind'] in ('storyboard_edit','storyboard_recovery') else None
            profile=self._profile('video');public_jobs={j['id']:self.engine._public_job(j) for j in jobs}
        snapshot_store=SimpleNamespace(state=state,root=self.store.root,lock=nullcontext(),project=lambda key:p if key==pid else None)
        snapshot_engine=copy.copy(self.engine);snapshot_engine.store=snapshot_store;snapshot_engine._public_job=lambda j:public_jobs[j['id']]
        view=MediaService(snapshot_engine);view._profile=lambda kind:profile
        if preflight_only:
            return view._preflight_locked(pid,episode_id)
        from .library_file_cache import GalleryStamps
        view._listing_checks=GalleryStamps(self.store.root,pid)
        return view._videos_locked(pid,episode_id,compact=True)

    def _videos_locked(self, pid, episode_id=None, compact=False):
        with self.store.lock:
            p = self.store.project(pid); items = []; jobs = []; mode = self._profile('video')['mode']
            segment_cache={};export_cache={};selected_cache={}
            def segments(eid):
                if eid not in segment_cache:segment_cache[eid]=self._segments(p,eid,mode,selected_cache)
                return segment_cache[eid]
            def export_plan(eid):
                if eid not in export_cache:export_cache[eid]=self._export_input(p,eid,mode,verify_files=False,segment_data=segments(eid))
                return export_cache[eid]
            for job in self.store.state['jobs'].values():
                if job['project_id'] != pid or self._target_kind(job) != 'media_video' or (episode_id and job['episode_id'] != episode_id): continue
                try:
                    row=next((r for r in segments(job['episode_id'])[0] if r['segment_id']==job['segment_id']),None)
                    stale = job['media_mode'] != mode or not self._video_matches(row,job)
                except FlowError: stale = True
                output = copy.deepcopy((job.get('media_outputs') or [None])[0])
                items.append({'job_id': job['id'], 'episode_id': job['episode_id'], 'segment_id': job['segment_id'], 'status': job['status'], 'approved':job['id'] in self._project_media(pid).get('approved_videos',{}) and not stale,
                              'provider_mode': job['media_mode'], 'fixture': job['media_mode'] == 'fixture', 'stale': stale,
                              'output': output, 'url': output.get('url') if output else None, 'error': job.get('error')})
                jobs.append(self.engine._public_job(job))
            counts = {'total': len(items), **{s.lower(): sum(i['status'] == s for i in items) for s in ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'UNKNOWN')}}
            exports = []
            for job in self.store.state['jobs'].values():
                if job['project_id'] != pid or job['kind'] != 'media_export' or (episode_id and job['episode_id'] != episode_id): continue
                output = (job.get('media_outputs') or [{}])[0]
                try:
                    plan=export_plan(job['episode_id'])
                    stale = job['media_mode'] != mode or not plan['ready'] or plan['input_sha256'] != job['media_fingerprint']
                except FlowError: stale = True
                exports.append({'job_id': job['id'], 'episode_id': job['episode_id'], 'status': job['status'],
                                'url': output.get('url'), 'duration': output.get('duration'), 'error': job.get('error'),
                                'provider_mode': job['media_mode'], 'fixture': job['media_mode'] == 'fixture', 'stale': stale})
                jobs.append(self.engine._public_job(job))
            preflight = export_plan(episode_id) if episode_id else {'ready': False, 'missing': [problem('EPISODE_REQUIRED', '请选择集数。')], 'segments_total': 0}
            rows,issues=segments(episode_id) if episode_id else ([],[])
            missing=[{**m,'segment_id':row['segment_id']} for row in rows for m in row['missing']] or issues
            check={'project_id':pid,'version':p['version'],'episode_id':episode_id,'mode':mode,'ready':bool(rows) and not missing,
                   'segments_total':len(rows),'missing':missing,'segments':self._public_segments(p,rows)}
            token=native.digest(sorted((job['id'],job['status'],(job.get('media_outputs') or [{}])[0].get('url'),
                                        job['id'] in self._project_media(pid).get('approved_videos',{}))
                for job in self.store.state['jobs'].values() if job['project_id']==pid and job.get('episode_id')==episode_id
                and self._target_kind(job) in ('media_video','media_export')))
            return {'project_id': pid, 'version': p['version'], 'project': None if compact else self.engine._detail(p), 'mode': mode, 'preflight':check,
                    'items': items, 'counts': counts, 'jobs': jobs, 'exports': exports, 'episode_token':token,
                    'selected': preflight.get('selected', {}), 'export_preflight': {k: v for k, v in preflight.items() if k not in ('ordered_files', 'input_sha256')}}

    def _video_jobs_index(self,pid):
        index={}
        for job in self.store.state['jobs'].values():
            if job.get('project_id')==pid and self._target_kind(job)=='media_video':
                index.setdefault((job.get('episode_id'),job.get('segment_id')),[]).append(job)
        return index

    def _export_input(self, p, eid, mode, verify_files=True, segment_data=None, job_index=None):
        rows, issues = segment_data if segment_data is not None else self._segments(p, eid, mode)
        files = []; selected = {}; missing = copy.deepcopy(issues)
        pointers = self._project_media(p['id']).get('selected_videos', {}).get(eid, {})
        for row in rows:
            source=job_index.get((eid,row['segment_id']),[]) if job_index is not None else self.store.state['jobs'].values()
            candidates = [j for j in source if j['project_id'] == p['id'] and self._target_kind(j) == 'media_video'
                          and j['episode_id'] == eid and j['segment_id'] == row['segment_id'] and j['status'] == 'SUCCEEDED'
                          and j['media_mode'] == mode and self._video_matches(row,j)]
            chosen = next((j for j in candidates if j['id'] == pointers.get(row['segment_id'])), None)
            if not pointers.get(row['segment_id']) and candidates: chosen = max(candidates, key=lambda j: j['created_at'])
            if not chosen:
                missing.append(problem('CURRENT_SEGMENT_VIDEO_REQUIRED', '缺少本段当前输入和模式对应的完整视频。', segment_id=row['segment_id'])); continue
            output = copy.deepcopy((chosen.get('media_outputs') or [{}])[0])
            try:
                if verify_files:self._file(output.get('relative_path'), output.get('sha256'))
                else:self._file_exists(output.get('relative_path'))
            except FlowError as exc:
                missing.append(problem(exc.code, exc.message, segment_id=row['segment_id'])); continue
            selected[row['segment_id']] = chosen['id']; files.append(output)
        if not rows and not missing: missing.append(problem('STORYBOARD_REQUIRED', '本集尚无完整分镜。'))
        sizes={(item.get('width'),item.get('height')) for item in files}
        if len(sizes)>1:
            missing.append(problem('VIDEO_SIZE_MISMATCH','本集已选视频片段尺寸不一致，请统一尺寸后再导出。'))
        # An additive empty field must not invalidate exports from before optional audio binding.
        hash_rows = []
        for row in rows:
            # The rendering lookup uses tuple keys. Keep only the empty value
            # used by existing export fingerprints.
            normalized = {k: copy.deepcopy(v) for k, v in row.items() if not k.startswith(('_legacy_','_pre_reference_','_advisory_'))
                          and (k != '_scene_enclosures' or v == {})
                          and k not in ('_voice_details','reference_audit','_frozen_reference_wire','_person_roster') and (k != 'audio_references' or v)}
            if selected.get(row['segment_id']):
                old=self.store.state['jobs'].get(selected[row['segment_id']],{})
                if not old.get('reference_binding_policy') and old.get('media_fingerprint')==row.get('_pre_reference_input_sha256'):
                    normalized['input_sha256']=row['_pre_reference_input_sha256']
                    normalized['_base_input_sha256']=row['_pre_reference_base_input_sha256']
                    normalized['missing']=copy.deepcopy(row['_pre_reference_missing'])
                    normalized['ready']=not row['_pre_reference_missing']
                    if normalized.get('_prompt_override'):
                        normalized['_prompt_override']['base_input_sha256']=row['_pre_reference_base_input_sha256']
            if row.get('_legacy_input_sha256') and selected.get(row['segment_id']):
                jid = selected[row['segment_id']]
                job = self.store.state['jobs'].get(jid, {})
                if not job.get('voice_binding_policy') and job.get('media_fingerprint') == row['_legacy_input_sha256']:
                    normalized['input_sha256'] = row['_legacy_input_sha256']
                    normalized['_base_input_sha256'] = row['_legacy_base_input_sha256']
                    if normalized.get('_prompt_override') and not row['_legacy_missing']:
                        normalized['_prompt_override']['base_input_sha256'] = row['_legacy_base_input_sha256']
                    normalized['missing'] = row['_legacy_missing']
                    normalized['ready'] = not row['_legacy_missing']
                    if row['_legacy_audio_references']:
                        normalized['audio_references'] = row['_legacy_audio_references']
                    else:
                        normalized.pop('audio_references', None)
            selected_job=self.store.state['jobs'].get(selected.get(row['segment_id']),{})
            matched=self._matching_video_variant(row,selected_job)
            if matched and matched[0] is not row:
                variant,policy=matched
                # Recreate precisely the historical export row for this
                # board encoding, including the old legacy policy precedence.
                if not selected_job.get('voice_binding_policy') and selected_job.get('media_fingerprint')==variant.get('_legacy_input_sha256'):
                    policy='legacy'
                fp_field,base_field=(('input_sha256','_base_input_sha256') if policy=='current' else
                    ('_pre_reference_input_sha256','_pre_reference_base_input_sha256') if policy=='pre_reference' else
                    ('_legacy_input_sha256','_legacy_base_input_sha256'))
                normalized['input_sha256']=variant[fp_field]
                normalized['_base_input_sha256']=variant[base_field]
                if normalized.get('_prompt_override'):
                    normalized['_prompt_override']['base_input_sha256']=variant[base_field]
                if policy!='current':
                    normalized['missing']=copy.deepcopy(row['_pre_reference_missing' if policy=='pre_reference' else '_legacy_missing'])
                    normalized['ready']=not normalized['missing']
                if policy=='legacy':
                    if row['_legacy_audio_references']:normalized['audio_references']=row['_legacy_audio_references']
                    else:normalized.pop('audio_references',None)
            for line in normalized.get('_dialogue', []):
                line.pop('_voice_stage', None)
                line.pop('_resolved_speaker_ref', None)
            hash_rows.append(normalized)
        return {'ready': bool(rows) and not missing and len(files) == len(rows), 'missing': missing, 'segments_total': len(rows),
                'selected': selected, 'ordered_files': files, 'input_sha256': native.digest({'mode': mode, 'segments': hash_rows, 'selected': selected, 'files': files})}

    @staticmethod
    def _episode_filename(eid):
        match=re.fullmatch(r'EP0*(\d+)',eid or '')
        n=int(match.group(1)) if match else 0
        digits='零一二三四五六七八九'
        if 0<n<10:name=digits[n]
        elif 10<=n<20:name='十'+(digits[n%10] if n%10 else '')
        elif 20<=n<100:name=digits[n//10]+'十'+(digits[n%10] if n%10 else '')
        else:name=str(n) if n else '未知'
        return '第'+name+'集.mp4'

    def approved_export_status(self,pid,request_id=None):
        # Archive validation already has a consistent transaction.  The page
        # status endpoint must not acquire the full-state writer lock.
        if getattr(self.store.lock.local,'depth',0):
            receipt=self._approved_export_receipt(pid,request_id)
            return self._approved_export_status_locked(pid,receipt)
        from contextlib import nullcontext
        with self.store.read_context():
            db=self.store.connection
            receipt=self._approved_export_receipt(pid,request_id)
            row=db.execute("SELECT json_extract(document,'$.deleted_at') FROM projects WHERE id=?",(pid,)).fetchone()
            if not row or row[0]:raise FlowError('NOT_FOUND','项目不存在。',404)
            if receipt is not None:
                if not receipt:
                    return {'items':[],'ready':False,'pending':False}
                slots=','.join('?' for _ in receipt)
                batch_rows=db.execute("""SELECT id,status,json_extract(document,'$.episode_id') eid
                    FROM jobs WHERE project_id=? AND kind='media_export' AND id IN ("""+slots+')',(pid,*receipt)).fetchall()
                if len(batch_rows)!=len(receipt):
                    raise FlowError('EXPORT_CHANGED','本次导出的任务记录已变化。',409)
                if any(item['status'] in ('QUEUED','RUNNING') for item in batch_rows):
                    return {'items':[{'episode_id':item['eid'],'filename':self._episode_filename(item['eid']),
                                      'status':item['status'],'job_id':item['id']} for item in batch_rows],
                            'ready':False,'pending':True}
            path='$.media.projects.'+json.dumps(pid,ensure_ascii=False)
            meta=db.execute("SELECT json_extract(value,'$.media_settings'),json_extract(value,?),json_extract(value,'$.revision') FROM meta WHERE key='workbench'",(path,)).fetchone()
            pm=json.loads(meta[1]) if meta and meta[1] else {'assets':{}}
            approved=pm.get('approved_videos') or {}
            if not approved and receipt is None:return {'items':[],'ready':False,'pending':False}
            row=db.execute('SELECT document FROM projects WHERE id=?',(pid,)).fetchone();p=json.loads(row['document'])
            settings=json.loads(meta[0]) if meta and meta[0] else {'mode':'fixture','active':{'image':None,'video':None},'items':{}}
            state=self.store.state;state['projects'][pid]=p
            state['workbench']={'revision':meta[2] or 0 if meta else 0,'media_settings':settings,'media':{'projects':{pid:pm},'requests':{}}}
            jobs=[self.store.decode_job(r) for r in db.execute(self.store.JOB_DETAIL_SUMMARY_SELECT+" WHERE j.project_id=? AND ((j.kind IN ('media_video','media_poll') AND j.status='SUCCEEDED') OR j.kind='media_export')",(pid,))]
            state['jobs'].update({j['id']:j for j in jobs});profile=self._profile('video')
            eligible={j.get('episode_id') for j in jobs if
                (receipt is not None and j['id'] in receipt) or
                (receipt is None and j['id'] in approved and self._target_kind(j)=='media_video' and j.get('status')=='SUCCEEDED' and j.get('media_mode')==profile['mode'])}
            if not eligible:return {'items':[],'ready':False,'pending':False}
            for eid in eligible:
                board=p.get('storyboards',{}).get(eid) or {};source=board.get('summary',{}).get('job_id') or board.get('source_job_id');seen=set()
                while source and source not in seen:
                    seen.add(source)
                    r=db.execute("SELECT id,project_id,kind,json_extract(document,'$.episode_id') episode_id,json_extract(document,'$.provider_identity') identity,json_extract(document,'$.source_job_id') source_job_id FROM jobs WHERE id=?",(source,)).fetchone()
                    if not r:break
                    j={'id':r['id'],'project_id':r['project_id'],'kind':r['kind'],'episode_id':r['episode_id'],'provider_identity':json.loads(r['identity']) if r['identity'] else {},'source_job_id':r['source_job_id']}
                    state['jobs'][j['id']]=j;source=j.get('source_job_id') if j['kind'] in ('storyboard_edit','storyboard_recovery') else None
        snapshot_store=SimpleNamespace(state=state,root=self.store.root,lock=nullcontext(),project=lambda key:p if key==pid else None)
        snapshot_engine=copy.copy(self.engine);snapshot_engine.store=snapshot_store
        view=MediaService(snapshot_engine);view._profile=lambda kind:profile
        return view._approved_export_status_locked(pid,receipt)

    def _approved_export_receipt(self,pid,request_id):
        if request_id is None:
            return None
        path='$.media.requests.'+json.dumps(pid+':'+request_id,ensure_ascii=False)
        row=self.store.connection.execute("SELECT json_extract(value,?) FROM meta WHERE key='workbench'",(path,)).fetchone()
        receipt=json.loads(row[0]) if row and row[0] else {}
        if 'ready_job_ids' not in receipt:
            raise FlowError('EXPORT_NOT_FOUND','找不到本次批量导出的提交记录。',404)
        return set(receipt['job_ids']+receipt['ready_job_ids'])

    def _approved_export_status_locked(self,pid,receipt=None):
        with self.store.lock:
            p=self.store.project(pid);mode=self._profile('video')['mode'];approved=self._project_media(pid).get('approved_videos',{});items=[]
            job_index=self._video_jobs_index(pid);export_jobs={};selected_cache={}
            for j in self.store.state['jobs'].values():
                if j.get('project_id')==pid and j.get('kind')=='media_export':export_jobs.setdefault(j.get('episode_id'),[]).append(j)
            eligible={ep for (ep,_),rows in job_index.items() for j in rows if j.get('id') in approved and j.get('status')=='SUCCEEDED' and j.get('media_mode')==mode}
            if receipt is not None:
                eligible={eid for eid,jobs in export_jobs.items() if any(j['id'] in receipt for j in jobs)}
            for episode in p['episodes']:
                eid=episode['id']
                # A ready episode needs at least one currently approved video;
                # all detailed fingerprint and asset checks remain unchanged.
                if eid not in eligible:continue
                plan=self._export_input(p,eid,mode,verify_files=False,segment_data=self._segments(p,eid,mode,selected_cache),job_index=job_index)
                valid=plan['ready'] and all(jid in approved for jid in plan.get('selected',{}).values())
                if not valid and receipt is None:continue
                jobs=[j for j in export_jobs.get(eid,[]) if (receipt is None or j['id'] in receipt) and valid and j.get('media_mode')==mode and j.get('media_fingerprint')==plan['input_sha256']]
                jobs.sort(key=lambda j:(j.get('created_at',0),j['id']),reverse=True)
                complete=None
                for candidate in jobs:
                    if candidate['status']!='SUCCEEDED' or not candidate.get('published'):continue
                    output=(candidate.get('media_outputs') or [{}])[0]
                    try:self._file_exists(output.get('relative_path'))
                    except FlowError:continue
                    complete=candidate;break
                job=complete or (jobs[0] if jobs else None)
                status=job['status'] if job else 'STALE' if receipt is not None else 'MISSING';output=(job.get('media_outputs') or [{}])[0] if job else {}
                if status=='SUCCEEDED':
                    try:self._file_exists(output.get('relative_path'))
                    except FlowError:status='FAILED'
                items.append({'episode_id':eid,'filename':self._episode_filename(eid),'status':status,'job_id':job['id'] if job else None})
            return {'items':items,'ready':bool(items) and all(x['status']=='SUCCEEDED' for x in items),'pending':any(x['status'] in ('QUEUED','RUNNING') for x in items)}

    def _approved_export_plans(self, project, mode):
        approved = self._project_media(project['id']).get('approved_videos', {})
        eligible = {row.get('episode_id') for row in approved.values()}
        job_index = self._video_jobs_index(project['id'])
        selected_cache = {}
        plans, skipped = {}, []
        for episode in project['episodes']:
            eid = episode['id']
            if eid in eligible:
                segments = self._segments(project, eid, mode, selected_cache)
                plan = self._export_input(project, eid, mode, verify_files=False,
                                          segment_data=segments, job_index=job_index)
                if plan['ready'] and all(jid in approved for jid in plan['selected'].values()):
                    plans[eid] = plan
                    continue
            skipped.append({'episode_id':eid,'reason':'视频未全部完成并批准'})
        return plans, skipped

    def _approved_export_snapshot(self, pid, body):
        from contextlib import nullcontext

        with self.store.read_context():
            db = self.store.connection
            path = '$.media.projects.' + json.dumps(pid, ensure_ascii=False)
            meta = db.execute("SELECT json_extract(value,'$.media_settings'),json_extract(value,?) "
                              "FROM meta WHERE key='workbench'", (path,)).fetchone()
            project_media = json.loads(meta[1]) if meta and meta[1] else {'assets': {}}
            settings = json.loads(meta[0]) if meta and meta[0] else {}
            key = pid + ':' + str(body.get('request_id'))
            row = db.execute("SELECT json_extract(value,?) FROM meta WHERE key='workbench'",
                             ('$.media.requests.'+json.dumps(key,ensure_ascii=False),)).fetchone()
            receipt = json.loads(row[0]) if row and row[0] else None
            if receipt:
                return None
            row = db.execute('SELECT document FROM projects WHERE id=?', (pid,)).fetchone()
            if not row:
                raise FlowError('NOT_FOUND', '项目不存在。', 404)
            p = json.loads(row[0])
            if p.get('deleted_at'):
                raise FlowError('NOT_FOUND', '项目不存在。', 404)
            self.store.expected(p,body)
            state = self.store.state
            state['projects'][pid] = p
            state['workbench'] = {'media_settings': settings, 'media': {'projects': {pid:project_media}, 'requests':{}}}
            profile = self._profile('video')
            if body.get('expected_provider_mode') != profile['mode']:
                raise FlowError('EXECUTION_MODE_CHANGED','媒体模式已变化。',409)
            eligible = sorted({row['episode_id'] for row in project_media.get('approved_videos',{}).values()
                               if row.get('episode_id')})
            self._load_export_jobs(pid, eligible)
            for eid in eligible:
                self._load_episode_source(p, eid)
        # Native reference compilation and file existence checks run on this
        # detached snapshot, without a SQLite reader or writer reservation.
        snapshot_store = SimpleNamespace(state=state, root=self.store.root, lock=nullcontext())
        snapshot_engine = copy.copy(self.engine)
        snapshot_engine.store = snapshot_store
        plans, skipped = MediaService(snapshot_engine)._approved_export_plans(p, profile['mode'])
        return p['version'], project_media, profile['mode'], plans, skipped

    def start_approved_exports(self,pid,body):
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        require_writable(self.store.root)
        snapshot=self._approved_export_snapshot(pid,body) if scoped else None
        with (self.store.project_write(pid) if scoped else self.store.lock):
            require_writable(self.store.root);p=self.store.project(pid)
            key,digest,old=self._identity(pid,body,'approved_exports')
            compact=body.get('compact_result') is True
            if old:
                if scoped:
                    self.store.load_scoped_jobs(project_id=pid,ids=old['job_ids'])
                result=self._jobs_response(p,[self.store.state['jobs'][i] for i in old['job_ids']],True,compact=compact)
                result.update(ready_job_ids=old.get('ready_job_ids',[]),skipped=old.get('skipped',[]))
                return result
            self.store.expected(p,body);profile=self._profile('video')
            if body.get('expected_provider_mode')!=profile['mode']:raise FlowError('EXECUTION_MODE_CHANGED','媒体模式已变化。',409)
            if scoped:
                if not snapshot:
                    raise FlowError('EXPORT_CHANGED','本次导出记录已变化，请重试。',409)
                version, selection, mode, plans, skipped = snapshot
                if p['version'] != version or self._project_media(pid) != selection or profile['mode'] != mode:
                    raise FlowError('EXPORT_CHANGED','导出准备期间审批或选片已变化，请重试。',409)
                # An older merge can be picked up or cancelled without changing
                # the project version. Recheck those jobs for reuse here only.
                if plans:
                    slots = ','.join('?' for _ in plans)
                    for row in self.store.connection.execute(self.store.JOB_DETAIL_SUMMARY_SELECT +
                            " WHERE j.project_id=? AND j.kind='media_export' AND json_extract(j.document,'$.episode_id') IN ("+slots+")",
                            (pid,*plans)):
                        self.store.state['jobs'][row['id']]=self.store.decode_job(row)
                        self.store.lock.local.readonly_job_ids.add(row['id'])
            else:
                plans, skipped = self._approved_export_plans(p, profile['mode'])
            inputs=[];ready=[];pending=[];export_jobs={}
            for j in self.store.state['jobs'].values():
                if j.get('project_id')==pid and j.get('kind')=='media_export':export_jobs.setdefault(j.get('episode_id'),[]).append(j)
            for eid,plan in plans.items():
                prior=[j for j in export_jobs.get(eid,[]) if j.get('status')=='SUCCEEDED' and j.get('published') and j.get('media_mode')==profile['mode'] and j.get('media_fingerprint')==plan['input_sha256']]
                reusable=None
                for candidate in sorted(prior,key=lambda j:(j.get('created_at',0),j['id']),reverse=True):
                    output=(candidate.get('media_outputs') or [{}])[0]
                    try:self._file_exists(output.get('relative_path'))
                    except FlowError:continue
                    reusable=candidate;break
                if reusable:
                    ready.append(reusable['id']);continue
                active=self._active_export(export_jobs.get(eid,[]),eid,profile['mode'],plan['input_sha256'])
                if active:
                    pending.append(active);continue
                inputs.append(({'episode_id':eid},self._export_request(eid,plan,approved_only=True),plan['input_sha256']))
            if inputs:
                result=self._enqueue(p,body,key,digest,profile,inputs,attached=pending,receipt_fields={'ready_job_ids':ready,'skipped':skipped})
            else:
                self._state(True)['requests'][key]={'sha256':digest,'job_ids':[j['id'] for j in pending],'ready_job_ids':ready,'skipped':skipped}
                self.store.save()
                result=self._jobs_response(p,pending,False,compact=compact)
            result.update(ready_job_ids=ready,skipped=skipped)
            return result

    @staticmethod
    def _active_export(jobs, eid, mode, fingerprint):
        return next((j for j in jobs if j.get('kind')=='media_export' and j.get('episode_id')==eid
                     and j.get('status') in ('QUEUED','RUNNING') and j.get('media_mode')==mode
                     and j.get('media_fingerprint')==fingerprint),None)

    @staticmethod
    def _export_request(eid, plan, *, approved_only=False):
        files=plan['ordered_files']
        return {'kind':'export','episode_id':eid,'ordered_files':files,'selected_videos':plan['selected'],
                'duration':sum(item.get('duration',10) for item in files),'width':files[0]['width'],'height':files[0]['height'],
                **({'approved_only':True} if approved_only else {})}

    def start_export(self, pid, body):
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.project_write(pid) if scoped else self.store.lock):
            require_writable(self.store.root); p = self.store.project(pid)
            key, digest, old = self._identity(pid, body, 'export')
            compact=body.get('compact_result') is True
            if old:
                if scoped:self.store.load_scoped_jobs(project_id=pid,ids=old['job_ids'])
                return self._jobs_response(p,[self.store.state['jobs'][i] for i in old['job_ids']],True,compact=compact)
            self.store.expected(p, body); profile = self._profile('video')
            if body.get('expected_provider_mode') != profile['mode']: raise FlowError('EXECUTION_MODE_CHANGED', '媒体模式已变化。', 409)
            eid = body.get('episode_id')
            if not any(e['id'] == eid for e in p['episodes']): raise FlowError('EPISODE_NOT_FOUND', '集数不存在。', 404)
            if scoped:
                self._load_export_jobs(pid,[eid])
                self._load_episode_source(p,eid)
            plan = self._export_input(p, eid, profile['mode'],verify_files=False)
            if not plan['ready']: raise FlowError('EXPORT_PREFLIGHT_FAILED', '本集视频片段尚未齐全，未自动生成或收费。', 422, {'missing': plan['missing']})
            active=self._active_export((j for j in self.store.state['jobs'].values() if j['project_id']==pid),eid,profile['mode'],plan['input_sha256'])
            if active:
                self._state(True)['requests'][key]={'sha256':digest,'job_ids':[active['id']]}
                self.store.save()
                return self._jobs_response(p,[active],True,compact=compact)
            return self._enqueue(p, body, key, digest, profile, [({'episode_id': eid}, self._export_request(eid,plan), plan['input_sha256'])])

    def start_poll(self, pid, job_id, body):
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.project_write(pid) if scoped else self.store.lock):
            require_writable(self.store.root); p = self.store.project(pid)
            key, digest, old = self._identity(pid, {**body, 'source_job_id': job_id}, 'poll')
            compact=body.get('compact_result') is True
            if scoped:
                self.store.load_scoped_jobs(project_id=pid,ids=old['job_ids'] if old else [job_id])
            if old: return self._jobs_response(p, [self.store.state['jobs'][i] for i in old['job_ids']], True, compact=compact)
            source = self.store.state['jobs'].get(job_id)
            if not source or source['project_id'] != pid: raise FlowError('NOT_FOUND', '原媒体任务不存在。', 404)
            target = self._target_kind(source)
            if source['status'] != 'UNKNOWN' or target not in ('media_image', 'media_video') or not source.get('provider_request_id'):
                raise FlowError('MEDIA_POLL_UNAVAILABLE', '仅可手动查询有原供应商编号的未决媒体任务。', 422)
            self.store.expected(p, body)
            original_id = source.get('source_job_id') if source['kind']=='media_poll' else job_id
            duplicate = self.store.connection.execute(
                """SELECT 1 FROM jobs WHERE project_id=? AND kind='media_poll'
                   AND json_extract(document,'$.source_job_id')=?
                   AND (status IN ('QUEUED','RUNNING','SUCCEEDED') OR json_extract(document,'$.provider_result.upstream_terminal')=1)
                   LIMIT 1""", (pid, original_id)).fetchone()
            if duplicate:
                raise FlowError('MEDIA_POLL_ALREADY_HANDLED', '原任务已在查询中或已有明确结果。', 409)
            kind = target.removeprefix('media_'); profile = self._profile(kind)
            if profile['mode'] != body.get('expected_provider_mode') or profile['mode'] != source['media_mode'] or profile.get('configuration_sha256') != source['provider_identity'].get('configuration_sha256'):
                raise FlowError('EXECUTION_MODE_CHANGED', '查询原任务需要原模式及接口配置，不会改用新接口生成。', 409)
            original_request = source['request'].get('original_request', source['request'])
            request = {'kind': 'poll', 'media_kind': kind, 'original_request': copy.deepcopy(original_request),
                       'provider_request_id': source['provider_request_id'], 'duration': original_request.get('duration'),
                       'candidate_count': original_request.get('candidate_count', 1), 'generation_posts': 0}
            fields = {'kind': 'media_poll', 'media_target_kind': target, 'source_job_id': original_id,
                      **({'voice_binding_policy': source['voice_binding_policy']} if source.get('voice_binding_policy') else {}),
                      **{k: source.get(k) for k in ('asset_id', 'asset_ids', 'episode_id', 'segment_id')}}
            return self._enqueue(p, body, key, digest, profile, [(fields, request, source['media_fingerprint'])])
