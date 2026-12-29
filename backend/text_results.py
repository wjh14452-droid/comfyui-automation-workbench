"""Local storyboard revisions and recovery. This module never invokes a provider."""
import copy
import json
import time
import uuid
from . import native
from .job_capacity import known_episode, storyboard_busy, storyboard_save_conflict
from .store import FlowError

from .text_tasks import TERMINAL


class TextResults:
    def __init__(self, engine):
        self.engine = engine
        self.store = engine.store

    @staticmethod
    def fingerprint(board):
        return native.digest(board)

    @staticmethod
    def _same_episode_request(project, source):
        """Prove that changed sibling relationships only affect assets ineligible for this receipt."""
        from formal_scene_relationships import corrected_catalog
        from .storyboard_language import effective
        episode = source['episode_id']
        snapshot = source['input_snapshot']
        issued = source['request'].get('payload') or {}
        if issued.get('episode_id') != episode or source['request'].get('patch_contract'):
            return False
        try:
            # Other public changes (including voice and style settings) need a fresh receipt.
            local = {'version','storyboards','video_prompt_overrides','relationships',
                     '_new_storyboard_policy_episode','_new_storyboard_policy_version'}
            if any(snapshot.get(k) != project.get(k) for k in (snapshot.keys() | project.keys()) - local):
                return False
            if (effective(snapshot, episode) != effective(project, episode)
                    or native.visual_policy_for_episode(snapshot, episode) != native.visual_policy_for_episode(project, episode)):
                return False
            old, new = snapshot['relationships'], project['relationships']
            if set(old) != {'episodes'} or set(new) != {'episodes'} or old['episodes'].keys() != new['episodes'].keys():
                return False
            previous = f'EP{int(episode[2:])-1:03d}'
            following = f'EP{int(episode[2:])+1:03d}'
            if any(old['episodes'].get(eid) != new['episodes'].get(eid) for eid in (previous,episode,following)):
                return False
            def preceding_tail(p):
                board = p.get('storyboards', {}).get(previous) or {}
                return board.get('technical', {}).get('segments', [])[-1:]
            if preceding_tail(snapshot) != preceding_tail(project):
                return False
            rows = native.rows_for(snapshot)
            before = native.bound_table(snapshot, rows)
            archived = issued['formal_scene_relationships']
            receipt = before['sources'][episode]
            if (archived['policy'] != before['policy'] or archived['confirmed_source_sha256'] != receipt['locked_version']
                    or archived['confirmed_structure_sha256'] != receipt['draft_sha256']
                    or (archived['episode'] != before['episodes'][episode]
                        and archived['snapshot_sha256'] != before['snapshot_sha256'])):
                return False

            # corrected_catalog is the same cross-episode LOOK eligibility calculation used
            # at dispatch. Every issued binding and every LOOK with uncertain scope is compared.
            outside = {asset['asset_id'] for asset in issued['asset_roster'] if asset.get('asset_type') == 'LOOK'
                       and isinstance(ids := asset['definition']['usage_rules'].get('episode_ids'), list)
                       and ids and all(known_episode(eid) for eid in ids) and episode not in ids}
            outside.difference_update(binding['look_ref'] for binding in issued['visual_binding_directory'])
            outside.difference_update(look for scene in before['episodes'][episode]['scenes']
                                      for person in scene['people'] for look in person['look_refs'])
            relevant = [asset for asset in snapshot['assets'] if asset['asset_id'] not in outside]
            after = native.bound_table(project, rows)
            return corrected_catalog(relevant, before)[0] == corrected_catalog(relevant, after)[0]
        except (FlowError, KeyError, TypeError, ValueError, AttributeError, IndexError, StopIteration):
            return False

    def handling(self, job, *, inspect_recovery=True):
        status = job['status']
        category = ('unknown' if status == 'UNKNOWN' else 'configuration' if status == 'NEEDS_USER_ACTION'
                    else 'format' if job.get('stage') == 'response_format' else 'historical'
                    if status == 'SUCCEEDED' and not job.get('published') else status.lower())
        messages = {
            'unknown': '上游结果未决，可能已计费。原回执已保留；请查看自动流程的处理状态。',
            'configuration': '配置或输入需要处理。请核对设置与输入；本页不会重新发送请求。',
            'format': '响应技术格式未通过。原输出已保存，自动流程会先尝试恢复可用结果。',
            'historical': '生成期间项目已变化，结果仅存历史。请核对输入版本，不覆盖当前编辑。',
            'failed': '原任务失败，错误和已收到的输出已保留；自动流程可尝试恢复或补缺。',
            'cancelled': '任务已取消，未发送的任务不会继续执行。',
        }
        retry_scheduled=bool(job.get('service_retry_job_id'))
        remaining=(job.get('catalog_coverage') or {}).get('pending_count')
        if job.get('kind')=='plan_catalog' and status=='SUCCEEDED' and job.get('published') and isinstance(remaining,int) and remaining>0:
            messages[category]=f'目录候选已保存，仍有 {remaining} 项场次引用待核对；后续只接续未完成项。'
        if retry_scheduled:
            messages[category]='已按授权另建重试任务；原请求结果仍未决，可能重复计费。' if status=='UNKNOWN' else '已另建自动重试任务，原失败记录保留。'
        can_edit = inspect_recovery and job.get('kind') == 'storyboard' and status in TERMINAL
        project = self.store.state.get('projects', {}).get(job.get('project_id'))
        same = can_edit and bool(project and not project.get('deleted_at')) and self.engine._reassembly_matches(job)
        recoverable = False
        if same and job.get('raw'):
            try:
                can_reconcile_cast = self.engine._storyboard_publishable(project, job)
                self.engine._parse_result(copy.deepcopy(job), job['raw'], allow_cast_addition=can_reconcile_cast)
                recoverable = True
            except Exception:
                pass
        return {'category': category, 'message': messages.get(category, ''),
                'can_edit_storyboard': bool(same), 'can_recover_storyboard': recoverable,
                'input_current': bool(same), 'automatic_retry': retry_scheduled,
                'next_step': '先保存当前修改；输入或配置问题请回对应页面修正，再由你决定是否另建生成任务。'}

    def save(self, project_id, episode_id, body, recover=False, *, compact=False, reconcile_cast=True):
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        # Never read the full project's job history and validations while
        # holding SQLite's shared writer. Legacy API callers still get the
        # same project response, but only after the revision has committed.
        if scoped and not compact:
            result=self.save(project_id,episode_id,body,recover=recover,compact=True,reconcile_cast=reconcile_cast)
            result['project']=self.engine.detail(project_id)
            return result
        with (self.store.project_write(project_id) if scoped else self.store.lock):
            p = self.store.project(project_id)

            def project_result():
                if compact:
                    return {'id':p['id'], 'version':p['version']}
                return self.engine._detail_from_db(p) if scoped else self.engine._detail(p)

            rid = body.get('request_id')
            if not isinstance(rid, str) or not rid.strip() or len(rid) > 200:
                raise FlowError('REQUEST_ID_REQUIRED', '需要唯一的本地保存编号。', 422)
            sid = body.get('source_job_id')
            if scoped:
                previous=self.store.state['requests'].get(project_id+':'+rid)
                for row in self.store.connection.execute(self.store.JOB_SELECT+" WHERE (j.project_id=? AND j.status IN ('QUEUED','RUNNING')) OR j.id=? OR j.id=?",(project_id,sid if isinstance(sid,str) else None,previous)):
                    job=self.store.decode_job(row);self.store.state['jobs'][job['id']]=job;self.store.lock.local.readonly_job_ids.add(job['id'])
            source = self.store.state['jobs'].get(sid) if isinstance(sid, str) else None
            if not source or source['project_id'] != project_id or source['kind'] != 'storyboard' or source.get('episode_id') != episode_id:
                raise FlowError('STORYBOARD_SOURCE_REQUIRED', '请选择本项目、本集的原分镜任务。', 422)
            content = source.get('raw', '') if recover else body.get('content')
            if not isinstance(content, str) or not content.strip():
                raise FlowError('STORYBOARD_CONTENT_REQUIRED', '分镜内容不能为空，请填写完整的分镜 JSON。', 422)
            kind = 'storyboard_recovery' if recover else 'storyboard_edit'
            supplement = body.get('restore_source_dialogue', False)
            if type(supplement) is not bool or (supplement and recover):
                raise FlowError('DIALOGUE_SUPPLEMENT_SCOPE', '请使用分镜编辑保存已核对的对白。', 422)
            identity = project_id + ':' + rid
            payload_hash = native.digest({'kind': kind, 'source_job_id': sid, 'episode_id': episode_id, 'content': content,
                                          **({'restore_source_dialogue': True} if supplement else {})})
            previous = self.store.state['requests'].get(identity)
            if previous:
                old = self.store.state['jobs'][previous]
                if old.get('kind') != kind or old.get('request', {}).get('edit_sha256') != payload_hash:
                    raise FlowError('REQUEST_ID_CONFLICT', '此保存编号已用于其他内容。', 409)
                return {'project': project_result(), 'job': self.engine._public_job(old), 'replayed': True}
            self.store.expected(p, body)
            if source['status'] not in TERMINAL:
                raise FlowError('STORYBOARD_SOURCE_PENDING', '原任务尚未结束，不能采用部分输出。', 409)
            full_rerun = False
            if supplement:
                from . import dialogue_supplement
                try:
                    marker = dialogue_supplement.source_fingerprint(p, episode_id)
                except (ValueError, StopIteration) as exc:
                    raise FlowError('DIALOGUE_SUPPLEMENT_SCOPE', str(exc), 422) from None
                full_rerun = episode_id in dialogue_supplement.FULL_RERUN_SOURCE
                if full_rerun and (
                        source['status'] != 'FAILED' or source.get('stage') != 'response_format'
                        or source.get('dialogue_supplement_rerun') != marker
                        or not dialogue_supplement.active(source.get('input_snapshot', {}), episode_id)
                        or source.get('request', {}).get('patch_contract')
                        or not self.engine._storyboard_publishable(p, source)):
                    raise FlowError('DIALOGUE_SUPPLEMENT_SCOPE', '请使用同一制作稿及分镜版本的整集对白回补失败回执。', 422)
            else:
                marker = None
            for job in self.store.state['jobs'].values():
                if job['project_id'] != project_id or job['status'] not in ('QUEUED', 'RUNNING'):
                    continue
                if (supplement and not full_rerun and job.get('episode_id') == episode_id
                        and dialogue_supplement.unaffected_video(job, episode_id)):
                    continue
                if storyboard_save_conflict(project_id, episode_id, job):
                    raise storyboard_busy(job)
            # A grounded scene addition in a sibling episode leaves the
            # archived request's own facts intact. The publication guard
            # verifies that chain and also checks the same target board.
            same_input=self.engine._reassembly_matches(source)
            proven_sibling_change=(recover and not same_input and self.engine._storyboard_publishable(p,source))
            current = p.get('storyboards', {}).get(episode_id)
            if body.get('expected_result_sha256') != self.fingerprint(current):
                raise FlowError('STORYBOARD_VERSION_CONFLICT', '当前分镜已变化；编辑内容已保留，请刷新对照后再保存。', 409)
            # An edit explicitly names the current board, which may already be the published
            # output of this source job. All of the original shared inputs still have to match.
            comparable = p
            if not (same_input or proven_sibling_change):
                prior = (source.get('input_snapshot') or {}).get('relationships')
                if not prior or prior == p.get('relationships'):
                    raise FlowError('INPUT_CHANGED', '原任务的剧本、资产或关系已变化，请核对当前输入；原回执保留。', 409)
                comparable = {**p, 'relationships':prior}
            if (not self.engine._storyboard_publishable(comparable, source, expected_board_sha256=body['expected_result_sha256'])
                    or (comparable is not p and not self._same_episode_request(p, source))):
                raise FlowError('INPUT_CHANGED', '本集有效剧本、对白、场次或共享资产已变化，请核对当前版本。', 409)
            try:
                parse_source = {**source,'artifacts':copy.deepcopy(source.get('artifacts') or {})}
                if full_rerun:
                    parse_source = copy.deepcopy(source)
                elif supplement or episode_id in p.get('dialogue_supplements', {}):
                    from . import dialogue_supplement
                    candidate = copy.deepcopy(p)
                    if supplement:
                        candidate.setdefault('dialogue_supplements', {})[episode_id] = marker
                    if dialogue_supplement.active(candidate, episode_id):
                        parse_source = copy.deepcopy(source)
                        request = parse_source['request']
                        if request.get('patch_contract'):
                            raise ValueError('回补对白需要使用本集原始完整分镜任务。')
                        merged = native.storyboard_payload(candidate, episode_id)
                        known = {turn['turn_ref'] for turn in merged['required_dialogue']}
                        silent_refs = dialogue_supplement.SILENT_REFS.get(episode_id, set())
                        if any(turn['turn_ref'] not in known and turn['turn_ref'] not in silent_refs
                               for turn in request['payload']['required_dialogue']):
                            raise ValueError('分镜原任务的对白账本与当前制作稿不兼容。')
                        for name in ('required_dialogue', 'speaker_roster'):
                            if name in merged:
                                request['payload'][name] = merged[name]
                        request['response_format'] = dialogue_supplement.schema_with_turns(request['response_format'], merged)
                can_recover_local = recover and self.engine._storyboard_publishable(p, source)
                can_reconcile_cast = can_recover_local and reconcile_cast
                try:
                    parsed = self.engine._parse_result(parse_source, content, allow_cast_addition=can_reconcile_cast, rebalance_cuts=recover)
                except (ValueError, KeyError, TypeError):
                    if not can_recover_local:
                        raise
                    # A model patch may have usable groups/words even when its
                    # original response envelope cannot be published verbatim.
                    from .storyboard_repair import retained_candidate, rebase_candidate, local_dialogue_completion
                    original,retained=retained_candidate(source)
                    retained=rebase_candidate(original,retained,original)
                    parse_source={**source,'request':original,'artifacts':{}}
                    try:
                        parsed=self.engine._parse_result(parse_source,retained,allow_cast_addition=False,rebalance_cuts=True)
                    except (ValueError, KeyError, TypeError):
                        completed=local_dialogue_completion(original,json.loads(retained))
                        if completed is None:
                            raise
                        candidate,corrections=completed
                        retained=json.dumps(candidate,ensure_ascii=False,separators=(',',':'))
                        parsed=self.engine._parse_result(parse_source,retained,allow_cast_addition=False,rebalance_cuts=True)
                        parse_source.setdefault('artifacts',{})['recovered_exact_dialogue_ranges']=corrections
                    content=retained
                    can_reconcile_cast=False
                if supplement and not full_rerun:
                    dialogue_supplement.validate_segment_scope(episode_id, current, parsed)
            except Exception as exc:
                raise FlowError('STORYBOARD_TECHNICAL_FORMAT', '分镜技术格式未通过，编辑内容保留：' + str(exc), 422) from None
            # The original task, request, partial wire and billing outcome remain untouched.
            snapshot = copy.deepcopy(p)
            self.store.checkpoint(p, kind + ':' + sid)
            at = time.time()
            jid = 'JOB_' + uuid.uuid4().hex
            j = {'id': jid, 'project_id': project_id, 'kind': kind, 'episode_id': episode_id,
                 'source_job_id': sid, 'request_id': rid, 'status': 'SUCCEEDED', 'stage': 'completed',
                 'created_at': at, 'started_at': at, 'finished_at': at, 'base_version': p['version'],
                 'dispatch_count': 0, 'physical_dispatch_count': 0, 'fixture_dispatch_count': 0,
                 'usage': {}, 'error': None, 'published': True, 'raw_available': True,
                 'raw': content, 'technical': copy.deepcopy(parsed), 'input_snapshot': snapshot,
                 'request': {'edit_sha256': payload_hash, 'source_job_id': sid, 'api_calls': 0},
                 'artifacts': {'local_only': True, 'api_calls': 0, 'source_job_id': sid,
                               'source_raw_sha256': native.digest(source.get('raw', ''))}}
            if parse_source.get('assembled_raw'):
                j['assembled_raw']=parse_source['assembled_raw']
            for key in ('source_actions_by_shot','flashback_boundaries','action_continuations','director_reply_shape','redundant_action_markers','duplicate_dialogue_fragments_removed','dialogue_cut_adjustments',
                        'scene_time_inherited','timing_addressee_restorations','recovered_exact_dialogue_ranges',
                        'offscreen_notation_normalizations','anonymous_group_notation_normalizations'):
                if (parse_source.get('artifacts') or {}).get(key):
                    j['artifacts'][key]=copy.deepcopy(parse_source['artifacts'][key])
            additions = (parse_source.get('artifacts') or {}).get('scene_cast_additions') if can_reconcile_cast else None
            if additions:
                j['artifacts']['scene_cast_additions'] = copy.deepcopy(additions)
                self.engine._commit_storyboard_cast(p, j)
                if not j['artifacts'].get('scene_cast_additions_applied'):
                    raise FlowError('INPUT_CHANGED', '原稿补齐的场次名单已经变化。', 409)
            self.engine._publish(p, j, parsed)
            if marker is not None:
                p.setdefault('dialogue_supplements', {})[episode_id] = marker
            board = p['storyboards'][episode_id]
            if full_rerun:
                board.pop('prompt_expansion', None)
            board.update(origin='recovered' if recover else 'manual', source_job_id=sid,
                         local_revision_id=jid, updated_at=at,
                         quality_status='manual_technical_format_passed_no_semantic_audit')
            self.store.state['jobs'][jid] = j
            self.store.state['requests'][identity] = jid
            self.store.save()
            return {'project': project_result(), 'job': self.engine._public_job(j), 'replayed': False}


    def recover_restricted_source(self, project_id, episode_id, body):
        """Adopt an already returned, validated source variant; never resend it."""
        with self.store.project_write(project_id):
            from .maintenance import require_writable
            require_writable(self.store.root)
            p=self.store.project(project_id)
            sid=body.get('source_job_id')
            rid=body.get('request_id')
            if not isinstance(sid,str) or not isinstance(rid,str) or not rid.strip() or len(rid)>200:
                raise FlowError('REQUEST_ID_REQUIRED','需要原改写回执和本地保存编号。',422)
            identity=project_id+':'+rid
            current=(p.get('restricted_effective_episodes') or {}).get(episode_id) or {}
            if identity in self.store.state['requests']:
                jid=self.store.state['requests'][identity]
                self.store.load_scoped_jobs(project_id=project_id,ids=[jid])
                existing=self.store.state['jobs'].get(jid,{})
                if existing.get('source_job_id')==sid and existing.get('episode_id')==episode_id:
                    return {'job':self.engine._public_job(existing),'project':{'id':project_id,'version':p['version']},'replayed':True}
                raise FlowError('REQUEST_ID_CONFLICT','本地保存编号已用于其他回执。',409)
            self.store.expected(p,body)
            self.store.load_scoped_jobs(project_id=project_id,ids=[sid])
            self.store.load_text_jobs(project_id)
            source=self.store.state['jobs'].get(sid) or {}
            if (source.get('project_id')!=project_id or source.get('episode_id')!=episode_id
                    or source.get('kind')!='restricted_rewrite' or source.get('status')!='FAILED'
                    or source.get('stage')!='response_format' or not source.get('raw')
                    or current or episode_id in p.get('storyboards',{})
                    or not self.engine._storyboard_publishable(p,source)):
                raise FlowError('RESTRICTION_SOURCE_INVALID','原改写回执的集数、版本或状态不兼容。',422)
            for job in self.store.state['jobs'].values():
                if (job.get('project_id') == project_id and job.get('status') in ('QUEUED','RUNNING')
                        and storyboard_save_conflict(project_id, episode_id, job)):
                    raise storyboard_busy(job)
            try:
                parsed=self.engine._parse_result(copy.deepcopy(source),source['raw'])
            except (ValueError,KeyError,TypeError) as exc:
                raise FlowError('RESTRICTION_SOURCE_INVALID','旧回执仍未通过原稿和对白复核：'+str(exc),422) from None
            jid='JOB_'+uuid.uuid4().hex
            at=time.time()
            self.store.checkpoint(p,'restricted_rewrite_recovery:'+sid)
            job={'id':jid,'project_id':project_id,'kind':'restricted_rewrite','episode_id':episode_id,
                 'source_job_id':sid,'restriction_source_job_id':source.get('restriction_source_job_id'),
                 'request_id':rid,'status':'SUCCEEDED','stage':'completed','created_at':at,'started_at':at,'finished_at':at,
                 'base_version':p['version'],'dispatch_count':0,'physical_dispatch_count':0,'fixture_dispatch_count':0,
                 'usage':{},'error':None,'published':True,'raw_available':True,'raw':source['raw'],
                 'technical':copy.deepcopy(parsed),'input_snapshot':copy.deepcopy(p),
                 'request':{'source_job_id':sid,'api_calls':0},'artifacts':{'local_only':True,'api_calls':0}}
            self.engine._publish(p,job,parsed)
            self.store.state['jobs'][jid]=job
            self.store.state['requests'][identity]=jid
            self.store.save()
            return {'job':self.engine._public_job(job),'project':{'id':project_id,'version':p['version']},'replayed':False}
