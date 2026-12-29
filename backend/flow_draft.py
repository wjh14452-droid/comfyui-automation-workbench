"""Draft, source review and target-language dialogue. Scheduling stays with Engine."""
import copy
import json
from . import native
from .store import FlowError
from .input_budget import input_budget, request_cost


def _independent_review_enabled(source):
    from .source_draft import AUDITED_CONTRACT
    if source.get('span_contract')!=AUDITED_CONTRACT:return False
    return source.get('independent_dialogue_review',source.get('dialogue_language') in ('zh','en')) is True


def request(engine, p, kind):
    if kind=='source_polish':
        from .source_polish import request as polish_request
        staging=p.get('polish_staging') or {};source=staging.get('source') or {'text':p['source']['text'],'original_text':p['source']['text']}
        if staging and staging.get('input_sha256')!=native.digest(p['source']['text']):raise FlowError('INPUT_CHANGED','待润色原稿已变化。',409)
        capacity = engine._input_capacity()
        result=polish_request(source,capacity,staging.get('cursor',0))
        if result is None:raise FlowError('POLISH_COMPLETE','原稿润色已完成。',409)
        return result
    if kind=='dialogue_translate':
        from .dialogue_translation import request as translation_request
        state=p.get('_storyboard_dialogue_translation') or (p.get('draft_staging') or {}).get('translation')
        if not state:raise FlowError('TRANSLATION_NOT_REQUIRED','当前没有待翻译的对白。',422)
        capacity = engine._input_capacity()
        request=translation_request(state,capacity)
        if request is None:raise FlowError('TRANSLATION_NOT_REQUIRED','待翻译对白已处理。',422)
        return request
    if kind in ('dialogue_review','dialogue_repair'):
        from .source_review import review_request_ranges,repair_request,repair_issues,without_blank_dialogue_issues,REPAIR_POLICY_VERSION
        from .dialogue_rounds import input_binding,consume_ranges
        from .source_draft import lines
        staging=p.get('draft_staging') or {};review=staging.get('independent_review') or {}
        source_sha = native.digest(p['source']) if review else None
        if not review or staging.get('source_sha256')!=source_sha:
            raise FlowError('REVIEW_INPUT_CHANGED','原稿或待复核制作稿已变化。',409)
        capacity = engine._input_capacity()
        source=p['source']['text'];spans=review['candidate']['source_span_prefix'];language=p['source']['dialogue_language'];contract=p['source']['span_contract']
        round_state=review.get('round_control') or {}
        if round_state.get('source_sha')==source_sha and round_state.get('blocked'):
            raise FlowError('DIALOGUE_NO_PROGRESS',round_state['blocked']['reason'],422)
        if kind=='dialogue_review':
            cursor=review.get('cursor',0);stop=len(lines(source));limit=review.get('batch_limit')
            scope=review.get('review_scope_queue') if review.get('scope_policy')=='affected_episodes_v1' else None
            ranges=copy.deepcopy(scope) if scope else [[cursor,stop]]
            if type(limit) is int and limit>0:
                limited=[];left=limit
                for a,b in ranges:
                    if not left:break
                    amount=min(left,b-a);limited.append([a,a+amount]);left-=amount
                ranges=limited
            previous=review.get('repair_decisions') or {}
            pending=review.get('pending_verification_issues') or []
            context_ids=review.get('context_verification_ids') or []
            request,consumed=review_request_ranges(source,spans,ranges,language,capacity,contract,
                prior_repairs=previous,verification_issues=pending,unverified_context_ids=context_ids,source_binding=source_sha)
            request['review_input_binding']=input_binding(p['source'],spans,contract)
            if scope:
                request['review_scope_start']=scope[0][0]
                request['review_scope_complete']=not consume_ranges(scope,consumed)
            request['bilingual_assembly_policy']=p['source'].get('bilingual_assembly_policy')
            return request
        recorded_issues=review.get('issues') or []
        issues=without_blank_dialogue_issues(source,recorded_issues) or recorded_issues
        if not issues:raise FlowError('REPAIR_SCOPE_INVALID','没有可定位的对白复核问题。',422)
        if review.get('review_scope_queue') or review.get('cursor')!=len(lines(source)):
            raise FlowError('REPAIR_REVIEW_INCOMPLETE','本轮复核范围尚未收齐，已保留问题并继续复核。',422)
        adjudication=round_state.get('pending_adjudication') if round_state.get('source_sha')==source_sha else None
        attempts=review.get('repair_attempts',{}) if review.get('repair_policy_version')==REPAIR_POLICY_VERSION else {}
        legacy_exhausted=([issue for issue in issues if attempts.get(native.digest(issue)[:24],0)>=2]
                          if not round_state and not adjudication else [])
        eligible=[issue for issue in issues if issue not in legacy_exhausted]
        if not eligible:raise FlowError('REPAIR_LIMIT','既有修正次数已用尽，请先集中复核冲突问题。',422)
        history=copy.deepcopy(review.get('repair_decisions') or {})
        # Prefer one complete judgment. Split only if the configured input
        # budget genuinely cannot hold the full request, never by row count.
        request=None
        try:request=repair_request(source,spans,eligible,language,capacity,contract,prior_repairs=history,source_binding=source_sha)
        except ValueError as exc:
            if '超过已配置输入容量' not in str(exc):raise
        if request is None and not adjudication:
            lo=0;hi=len(eligible)-1
            while lo<hi:
                mid=(lo+hi+1)//2
                try:candidate=repair_request(source,spans,eligible[:mid],language,capacity,contract,prior_repairs=history,source_binding=source_sha)
                except ValueError as exc:
                    if '超过已配置输入容量' not in str(exc):raise
                    hi=mid-1
                else:lo=mid;request=candidate
        if not request:raise FlowError('REPAIR_INPUT_CAPACITY','对白修正范围超过已配置输入容量，原稿和已有结果已保留。',422)
        staged=review.get('repair_continuation')
        if (staged and staged.get('scope_ids')==request['repair_allowed_ids'] and not adjudication
                and staged.get('candidate_sha')==native.digest(spans) and staged.get('source_sha')==source_sha
                and staged.get('issues_sha')==native.digest(recorded_issues)):
            request=repair_request(source,spans,repair_issues(request),language,capacity,contract,
                                   prior_repairs=history,source_binding=source_sha,pending_ids=staged['pending_ids'])
            request['repair_continuation']=copy.deepcopy(staged)
            request['system']+='\n本次仅核对尚未确定的 allowed_ids。只读上下文中已暂存的决定由工作台合并，不再返回这些行。'
        request['repair_input_binding']=input_binding(p['source'],spans,contract)
        if legacy_exhausted:request['legacy_exhausted_issues']=copy.deepcopy(legacy_exhausted)
        if adjudication:
            request['conflict_adjudication']=adjudication['signature']
            request['payload']['conflict_adjudication']={'reason':adjudication['reason'],'attempt':1}
            request['system']+='\n本次是一次集中冲突裁决：结合全部原文、当前候选和绑定的历史决定独立判断全部问题。此前反馈存在矛盾或修改无实际变化，不能重复提交相同无效补丁；真实问题给出完整有效修正，误报逐项列入unchanged_ids。不可默认漏答不变，不可为结束任务放宽原文规则。'
        feedback=review.get('repair_scope_feedback')
        if feedback and feedback.get('allowed_ids')==request['repair_allowed_ids'] and feedback.get('candidate_sha')==native.digest(spans) and feedback.get('source_sha')==source_sha:
            request['payload']['previous_scope_errors']=copy.deepcopy(feedback['diagnostic'])
            request['system']+='\n上次结果未通过范围校验，previous_scope_errors 仅为纠错反馈；请重新完整回答全部 allowed_ids，不要沿用越界修改或把漏答自动视为不变。'
        if request_cost(request,capacity)>input_budget(capacity):
            raise FlowError('REPAIR_INPUT_CAPACITY','对白修正及纠错反馈超过已配置输入容量，原稿和已有结果已保留。',422)
        request['bilingual_assembly_policy']=p['source'].get('bilingual_assembly_policy')
        return request
    if kind=='arrange':
        from .text_rules import arrange_instruction
        from .source_draft import CONTRACT, PAIRED_CONTRACTS, AUDITED_CONTRACT, lines, valid_prefix, pack, continuation_references, source_episode_boundaries
        contract=p['source'].get('span_contract',CONTRACT);language=p['source'].get('dialogue_language')
        units=lines(p['source']['text']);staging=p.get('draft_staging') or {};prefix=staging.get('source_span_prefix',[])
        if staging and staging.get('source_sha256')!=native.digest(p['source']):raise FlowError('INPUT_CHANGED','原稿已变化，之前的整理批次已保留但不能自动应用。',409)
        checked,cursor=valid_prefix(p['source']['text'],prefix,contract=contract,language=language)
        if checked!=prefix or cursor>=len(units):raise FlowError('SOURCE_RANGE_INVALID','已保存的原文范围不完整或已结束。',422)
        capacity = engine._input_capacity()
        from .text_stage_schema import arrange_format
        paired, audited = contract in PAIRED_CONTRACTS, contract == AUDITED_CONTRACT
        system = arrange_instruction(language, paired=paired, audited=audited, for_request=True)
        from production_source_projection import MARKED_POLICIES, VISUAL_ROLES_POLICY
        if p.get('source_projection_policy') == VISUAL_ROLES_POLICY:
            system+='\n系统面板上的显示内容保留为画内原字，不读成对白。系统播报与机械音保留独立声源。明确的Q版发言与原型分开，保留原稿中的发声方式。'
        if p.get('source_projection_policy') in MARKED_POLICIES:
            system+='\n行首的▲、△、◆可以是排版符号。按第一个有效的中英文冒号识别说话人标签，人物名后的OS、VO或明确发声括注用于识别声音方式。像“▲埃尔（OS）：……”仍是埃尔的对白，登记原行及说话人，保留台词中的后续冒号。人物表、地点、时间和动作中的冒号按原用途保留。'
        if p['source'].get('translation_policy'):
            system+='\n本项目正式制作稿只保留目标语言对白。整理阶段先准确登记现有对白、语言和对应关系；没有目标译文的独有对白须保留原行，不可丢弃或伪造对应。后台将在复核完成后单独调用API翻译这些缺失译文，完成后才确认制作稿；本阶段只做原文引用，不能直接重写台词。'
        if p['source'].get('bilingual_selection_only'):
            system+='\n本次只从已有的中英文原文中选用同一回合的目标语言版本。逐字沿用原对白，不翻译，不润色。只有确定互译的两句才建立对应；口语切换、独有剧情及无法确认的对白都原样保留。'
        schema_factory=lambda payload:arrange_format(paired=paired,audited=audited,cross_batch=bool(payload.get('prior_unpaired_dialogue')))
        batch,prior=pack(units,cursor,system,p['source']['filename'],capacity,contract=contract,prefix=prefix,schema_factory=schema_factory)
        request={'system':system,'payload':{'task':'arrange','source_contract':contract,'source_lines':batch,
            'source_filename':p['source']['filename'],'prior_context':prior,'source_episode_boundaries':source_episode_boundaries(batch)},'response_format':{'type':'json_object'},
            'source_span_prefix':copy.deepcopy(prefix),'source_batch_end_id':batch[-1]['id']}
        if contract==AUDITED_CONTRACT:request['payload'].update(continuation_references(prefix,batch,units))
        request['response_format']=schema_factory(request['payload'])
        request['bilingual_assembly_policy']=p['source'].get('bilingual_assembly_policy')
        if p['source'].get('bilingual_selection_only'):
            request['bilingual_selection_only']=True
        return request


def parse(engine, j, obj):
    if j['kind']=='source_polish':
        from .source_polish import response_result
        p=j['input_snapshot'];staging=p.get('polish_staging') or {}
        source=staging.get('source') or {'text':p['source']['text'],'original_text':p['source']['text']}
        prior=[{k:v for k,v in row.items() if k!='job_id'} for row in staging.get('records',[])]
        return response_result(obj,j['request'],source,prior)
    if j['kind']=='dialogue_translate':
        from .dialogue_translation import response_result
        snapshot = j['input_snapshot']
        state=(snapshot['_storyboard_dialogue_translation'] if j.get('storyboard_after_translation')
               else snapshot['draft_staging']['translation'])
        issues={}
        translations=response_result(obj,j['request'],state,issues=issues)
        return {'translations':translations,'translation_issues':issues,'translation_records':[
            {'original':unit['original'],'translation':translations[unit['id']],'speaker':unit['speaker'],'source_line_ids':unit['source_line_ids']}
            for unit in state['units'] if unit['id'] in translations]}
    if j['kind']=='dialogue_review':
        from .source_review import validate_review
        source=j['input_snapshot']['source']['text']
        return {'issues':validate_review(obj,j['request'],source),'review_end_index':j['request']['review_end_index']}
    if j['kind']=='dialogue_repair':
        from .source_review import validate_repair
        p=j['input_snapshot'];candidate=p['draft_staging']['independent_review']['candidate']
        return validate_repair(p['source']['text'],candidate['source_span_prefix'],obj,j['request'],
                               p['source']['dialogue_language'],p['source']['span_contract'])
    if j['kind']=='arrange':
        from production_draft_format import validate_draft_result
        from .source_draft import SUPPORTED_CONTRACTS, AUDITED_CONTRACT, assemble, lines, valid_prefix, normalize_batch_references
        payload=j.get('request',{}).get('payload',{})
        contract=payload.get('source_contract');language=j['input_snapshot']['source'].get('dialogue_language')
        if contract in SUPPORTED_CONTRACTS:
            source_text=j['input_snapshot']['source']['text'];all_lines=lines(source_text)
            prefix=j.get('request',{}).get('source_span_prefix',[])
            checked,cursor=valid_prefix(source_text,prefix,contract=contract,language=language)
            batch=payload.get('source_lines');end=cursor+len(batch) if isinstance(batch,list) else cursor
            if checked!=prefix or not batch or batch!=all_lines[cursor:end] or j['request'].get('source_batch_end_id')!=batch[-1]['id']:
                raise ValueError('制作稿批次范围与冻结原稿不一致。')
            if contract.endswith('_V3') and payload.get('prior_unpaired_dialogue'):
                candidates=obj.get('prior_pair_candidates') if isinstance(obj,dict) else None
                if not isinstance(candidates,list):raise ValueError('跨批对白复核缺少 prior_pair_candidates 数组。')
                from .source_draft import _episode_index
                prior={row['source_line_id'] for row in payload['prior_unpaired_dialogue']}
                current={row['id'] for row in batch};lookup={row['id']:i for i,row in enumerate(all_lines)}
                episode_index=_episode_index(all_lines)
                declared=set()
                for span in obj.get('source_spans',[]):
                    if not isinstance(span,dict):continue
                    for ref in span.get('dialogue_refs',[]):
                        if isinstance(ref,list) and len(ref) in (5,7):
                            if isinstance(ref[0],str):declared.add(ref[0])
                            if len(ref)==7 and ref[1]=='pair' and isinstance(ref[3],str):declared.add(ref[3])
                seen=set();seen_prior=set();seen_current=set()
                for pair in candidates:
                    if (not isinstance(pair,list) or len(pair)!=2 or not all(isinstance(x,str) for x in pair)
                            or pair[0] not in prior or pair[1] not in current or pair[1] not in declared
                            or pair[0] in seen_prior or pair[1] in seen_current or tuple(pair) in seen
                            or episode_index.get(pair[0]) is None or episode_index.get(pair[0])!=episode_index.get(pair[1])):
                        raise ValueError('跨批对白复核引用无效。')
                    seen.add(tuple(pair));seen_prior.add(pair[0]);seen_current.add(pair[1])
                if candidates:
                    j['draft_cross_batch_start']=min((pair[0] for pair in candidates),key=lookup.get)
                    j['draft_cross_batch_pairs']=copy.deepcopy(candidates)
                    raise ValueError('模型发现跨批对白对应，需从受影响原文范围重新整理。')
            if isinstance(obj,dict) and isinstance(obj.get('source_spans'),list):
                batch_spans=obj['source_spans'];repairs=[]
                if contract==AUDITED_CONTRACT:batch_spans,repairs=normalize_batch_references(source_text,batch_spans,cursor,end)
                if repairs:j.setdefault('artifacts',{})['source_reference_repairs']=repairs
                combined={'source_spans':prefix+batch_spans}
            else:combined=obj
            accepted,finished=valid_prefix(source_text,combined.get('source_spans',[]) if isinstance(combined,dict) else [],contract=contract,language=language)
            if isinstance(combined,dict) and accepted==combined.get('source_spans') and finished<end:
                last=all_lines[finished-1]['id'] if finished else None
                j.setdefault('artifacts',{}).setdefault('diagnostic',{}).update(category='source_coverage_incomplete',
                    expected_end_id=batch[-1]['id'],received_end_id=last,remaining_source_lines=end-finished)
                raise ValueError('制作稿范围未返回完整：要求处理到 '+batch[-1]['id']+'，实际只到 '+str(last)+'，仍缺 '+str(end-finished)+' 行；原文和已返回记录已保留。')
            if not isinstance(combined,dict) or accepted!=combined.get('source_spans') or finished!=end:
                line=all_lines[finished]['id'] if 0<=finished<len(all_lines) else j['request'].get('source_batch_end_id','未知')
                detail=('；问题范围起点 '+line+'，请核对对白清单、备用内容对应、语言标记及集号') if contract.endswith(('_V2','_V3')) else ''
                raise ValueError('本次原文范围缺失、重复或超出批次'+detail+'。')
            if j['request'].get('controlled_base_spans') is not None:
                from .source_review import check_unchanged
                check_unchanged(source_text,j['request']['controlled_base_spans'],accepted,
                                j['request'].get('controlled_allowed_ids'),contract)
            if prefix and contract==AUDITED_CONTRACT and not any(span.get('dialogue_refs') for span in batch_spans):
                from script_adapter import local_labels
                from .source_review import _projection
                records=_projection(source_text,accepted,contract)
                explicit=local_labels(batch,production_draft=True,cast_roster=True)
                paired={ref[3] for span in prefix for ref in span.get('dialogue_refs',[])
                        if len(ref)==7 and ref[1]=='pair'}
                missing=[sid for sid,label in explicit.items() if label['kind']=='dialogue'
                         and records[sid]['section']=='story' and sid not in paired]
                if missing:
                    j['draft_missing_dialogue_manifest']=True
                    raise ValueError('制作稿覆盖了原文行号，但本批对白引用全部为空，含明示对白行 '+missing[0]+'。')
            parsed=assemble(source_text,all_lines,combined,allow_incomplete=end<len(all_lines),
                infer_numbered_scenes='dialogue_language' in j['input_snapshot']['source'],contract=contract,language=language,
                bilingual_policy=j['request'].get('bilingual_assembly_policy'),
                keep_unpaired=j['request'].get('bilingual_selection_only',False))
            if parsed['source_complete']:
                validate_draft_result(parsed)
                if not parsed['non_story_only'] and not _independent_review_enabled(j['input_snapshot']['source']):
                    from .episode_headers import headings
                    if headings(source_text):
                        source_ids={episode['id'] for episode in native.split_episodes(source_text)}
                        result_ids={episode['id'] for episode in native.split_episodes(parsed['production_text'])} if headings(parsed['production_text']) else set()
                        missing=sorted(source_ids-result_ids)
                        if missing:raise ValueError('制作稿缺少原文集标题：'+','.join(missing))
                    engine._confirmable(parsed['production_text'])
            return {**parsed,'draft_text':parsed['production_text'],'source_contract':contract,'source_span_prefix':copy.deepcopy(accepted)}
        # Native three-field protocol; draft_text remains backward-compatible for old offline fixtures.
        if 'production_text' not in obj and isinstance(obj.get('draft_text'),str):
            obj={'production_text':obj['draft_text'],'analysis_materials':'','non_story_only':False}
        parsed=validate_draft_result(obj)
        if not parsed['non_story_only']:engine._confirmable(parsed['production_text'])
        return {**parsed,'draft_text':parsed['production_text']}


def publish(engine, p, j, result):
    if j['kind']=='source_polish':
        staging=p.get('polish_staging') or {'source':{'text':p['source']['text'],'original_text':p['source']['text']},'input_sha256':native.digest(p['source']['text']),'unresolved':[]}
        if staging['input_sha256']!=native.digest(p['source']['text']):raise ValueError('待润色原稿已变化。')
        records=copy.deepcopy(staging.get('records') or [])
        records.extend({**copy.deepcopy(row),'job_id':j['id']} for row in result['batch_records'])
        staging.update(records=records,cursor=result['next_cursor'],unresolved=staging.get('unresolved',[])+copy.deepcopy(result['unresolved']))
        if result['complete']:
            p['source']['text']=result['source_text']
            p['source']['polish_complete_sha256']=native.digest(result['source_text'])
            p['source']['source_polish']={'policy':result['policy'],'input_sha256':result['source_sha256'],'records':records,'unresolved':staging['unresolved']}
            p.pop('polish_staging',None)
        else:p['polish_staging']=staging
        j['draft_coverage']={'complete':False,'awaiting_polish':not result['complete']}
    elif j['kind']=='dialogue_translate':
        from .dialogue_translation import apply
        if j.get('storyboard_after_translation'):
            from .storyboard_language import publish
            state=copy.deepcopy(j['input_snapshot']['_storyboard_dialogue_translation'])
        else:
            state=copy.deepcopy(p['draft_staging']['translation'])
        issues=result.get('translation_issues',{})
        pending={sid:reason for sid,reason in state.get('repair_issues',{}).items()
                 if sid not in result['translations']}
        if issues or pending:
            state['repair_issues']={**pending,**issues}
        else:
            state.pop('repair_issues',None)
        if j.get('storyboard_after_translation'):
            complete=publish(p,j['episode_id'],state,result['translations'],j['id'])
        else:
            candidate=apply(state,result['translations'],j['id'])
            p['draft_staging']['translation']=state
            if candidate is not None:
                from . import production_localization as language_run
                if language_run.is_job(j):
                    language_run.validate(p,state,candidate)
                engine._publish(p,{'kind':'arrange','request':{'_review_finalized':True,'_translation_finalized':True}},candidate)
            complete=candidate is not None
        j['draft_coverage']={'complete':complete,'awaiting_translation':not complete}
        if issues:j['draft_coverage']['translation_issues']=copy.deepcopy(issues)
    elif j['kind']=='arrange':
        before=copy.deepcopy(p)
        if result.get('source_contract') and not result.get('source_complete'):
            p['draft_staging']={'source_sha256':native.digest(p['source']),'source_span_prefix':copy.deepcopy(result['source_span_prefix'])}
            j['draft_coverage']={'source_cursor':result['source_cursor'],'complete':False}
            return
        if (result.get('source_contract') and _independent_review_enabled(p['source'])
                and not j.get('request',{}).get('_review_finalized')):
            p['draft_staging']={'source_sha256':native.digest(p['source']),'source_span_prefix':[],
                'independent_review':{'candidate':copy.deepcopy(result),'cursor':0,'issues':[],'repair_round':0,'scope_policy':'affected_episodes_v1','full_review_complete':False}}
            j['draft_coverage']={'source_cursor':result['source_cursor'],'complete':False,'awaiting_independent_review':True}
            return
        if p['source'].get('translation_policy') and not j.get('request',{}).get('_translation_finalized'):
            from .dialogue_translation import prepare
            state=prepare(p['source'],result,p['source']['dialogue_language'],p.get('source_projection_policy'))
            if state:
                p['draft_staging']={'source_sha256':native.digest(p['source']),'translation':state}
                j['draft_coverage']={'complete':False,'awaiting_translation':True,'translation_units':len(state['units'])}
                return
        p.pop('draft_staging',None)
        from .prop_ranking_input import retain_legacy_key
        old_catalog=((p.get('planning_staging') or {}).get('frozen') or {}).get('catalog',p.get('assets',[]))
        retain_legacy_key(p,old_catalog)
        p['draft']={'text':result['draft_text'],'analysis_materials':result.get('analysis_materials',''),
            'non_story_only':result.get('non_story_only',False),'confirmed':False,'confirmed_version':None}
        if result.get('bilingual_merge'):p['draft']['bilingual_merge']=copy.deepcopy(result['bilingual_merge'])
        if result.get('dialogue_translation'):p['draft']['dialogue_translation']=copy.deepcopy(result['dialogue_translation'])
        if result.get('production_lineage'):p['draft']['production_lineage']=copy.deepcopy(result['production_lineage'])
        if result.get('source_contract'):
            p['draft']['source_contract']=result['source_contract'];p['draft']['source_span_projection']=copy.deepcopy(result['source_span_projection'])
            if result.get('inferred_episode_headers'):p['draft']['inferred_episode_headers']=copy.deepcopy(result['inferred_episode_headers'])
        if not p['draft']['non_story_only']:engine._confirm(p,previous=before)
        else:p['episodes']=[]
        p['relationship_binding']=before.get('relationship_binding') if before.get('draft',{}).get('confirmed_version')==p['draft'].get('confirmed_version') else None
        engine._mark_storyboard_changes(before,p)
        if p['draft'].get('confirmed'):
            compatible=p.setdefault('storyboard_compatible_versions',{})
            for eid,board in p.get('storyboards',{}).items():
                if not board.get('input_stale'):compatible[eid]=p['draft']['confirmed_version']
    elif j['kind']=='dialogue_review':
        from .source_draft import lines
        from .source_review import merge_review_issues, _projection
        from .dialogue_rounds import input_binding,consume_ranges,observe_review
        review=p['draft_staging']['independent_review']
        bound=j['request'].get('review_input_binding')
        if bound and bound!=input_binding(p['source'],review['candidate']['source_span_prefix'],p['source']['span_contract']):
            raise ValueError('对白复核原稿或候选版本已变化。')
        scoped='review_scope_complete' in j['request']
        start=j['request']['review_scope_start'] if scoped else review['cursor']
        if result['review_end_index']<=start:raise ValueError('对白复核进度没有前进。')
        consumed=j['request'].get('review_scope_ranges') or [[start,result['review_end_index']]]
        initial_total=(sum(b-a for a,b in review.get('review_scope_queue',[])) if scoped else len(lines(p['source']['text'])))
        if scoped:
            queue=review.get('review_scope_queue') or []
            queue=consume_ranges(queue,consumed)
            if bool(not queue)!=j['request']['review_scope_complete']:raise ValueError('对白复核范围完成状态不一致。')
            review['review_scope_queue']=queue
        elif consumed!=[[start,result['review_end_index']]]:
            raise ValueError('完整对白复核不能跳过中间原文。')
        counts=review.setdefault('round_progress',{})
        counts['total_lines']=counts.get('total_lines',initial_total)
        counts['checked_lines']=counts.get('checked_lines',start if not scoped else 0)+sum(b-a for a,b in consumed)
        # Retire only hints whose actual source rows were checked. Context
        # merely included as read-only input does not discharge a hint.
        checked={row['id'] for a,b in consumed for row in lines(p['source']['text'])[a:b]}
        hints=[sid for sid in review.get('context_verification_ids',[]) if sid not in checked]
        if hints:review['context_verification_ids']=hints
        else:review.pop('context_verification_ids',None)
        complete=j['request']['review_scope_complete'] if scoped else result['review_end_index']==len(lines(p['source']['text']))
        if complete and not scoped and review.get('scope_policy')=='affected_episodes_v1':review['full_review_complete']=True
        combined_issues=merge_review_issues(review['issues'],result['issues'])
        if complete:
            review['last_reviewed_candidate_sha']=native.digest(_projection(p['source']['text'],review['candidate']['source_span_prefix'],p['source']['span_contract']))
            observe_review(review,p['source'],review['candidate']['source_span_prefix'],p['source']['span_contract'],combined_issues)
            if combined_issues and review.pop('legacy_exhausted_verification',False):
                from .dialogue_rounds import conflict
                conflict(review,p['source'],review['candidate']['source_span_prefix'],p['source']['span_contract'],combined_issues,'既有修正预算用尽后，独立复核仍报告冲突问题')
            if review.get('pending_verification_issues'):
                j.setdefault('artifacts',{})['previously_unresolved_review']={'issues':copy.deepcopy(review.pop('pending_verification_issues')),
                    'remaining_issue_count':len(combined_issues)}
        if complete and not combined_issues:
            candidate=copy.deepcopy(review['candidate'])
            if hints:
                from .source_review import affected_episode_ranges
                queue=affected_episode_ranges(p['source']['text'],hints) or [[0,len(lines(p['source']['text']))]]
                review.update(review_scope_queue=queue,cursor=queue[0][0],issues=[])
                counts.update(checked_lines=0,total_lines=sum(b-a for a,b in queue))
            else:engine._finalize_review_candidate(p,j,candidate)
        else:
            review['cursor']=len(lines(p['source']['text'])) if complete else (review['review_scope_queue'][0][0] if scoped else result['review_end_index']);review['issues']=combined_issues
    elif j['kind']=='dialogue_repair':
        from .source_review import REPAIR_POLICY_VERSION, merge_repair_decisions,repair_issues,affected_episode_ranges,without_blank_dialogue_issues
        from .dialogue_rounds import input_binding,effective_changes,decisions,mark_adjudicated,conflict
        review=p['draft_staging']['independent_review']
        source=p['source'];contract=source['span_contract'];before=review['candidate']['source_span_prefix']
        binding=input_binding(source,before,contract)
        if j['request'].get('repair_input_binding') and j['request']['repair_input_binding']!=binding:
            raise ValueError('对白修正原稿或候选版本已变化。')
        repaired=repair_issues(j['request'])
        changed,linked=effective_changes(source['text'],before,result['source_span_prefix'],contract)
        completed=result.pop('completed_repair_response',None)
        repair_raw=json.dumps(completed,ensure_ascii=False) if completed is not None else j.get('raw','')
        repair_ids=(j['request'].get('repair_continuation') or {}).get('scope_ids',j['request'].get('repair_allowed_ids') or [])
        claimed,unchanged=decisions(repair_raw,repair_ids)
        review.pop('repair_continuation',None)
        mark_adjudicated(review,source,j['request'])
        new_repair_round='active_repair_round' not in review
        round_data=review.setdefault('active_repair_round',{'candidate_sha':binding['candidate_sha'],
            'issues':copy.deepcopy(review.get('issues') or []),'changed_ids':[],'linked_ids':[],'claimed_ids':[]})
        legacy_pending=review.pop('repair_round_allowed_ids',None)
        if legacy_pending:
            # Older partial rounds recorded only a pending verification
            # scope. Preserve it once; it is not evidence of actual edits.
            round_data['linked_ids']=sorted(set(round_data['linked_ids'])|set(legacy_pending))
            review['legacy_pending_scope_migration']={'policy':'retain_pre_v75_pending_scope_once','line_count':len(legacy_pending)}
        for key,values in (('changed_ids',changed),('linked_ids',linked),('claimed_ids',claimed)):
            round_data[key]=sorted(set(round_data.get(key,[]))|set(values))
        counts=review.setdefault('round_progress',{})
        counts['changed_ids']=sorted(set(counts.get('changed_ids',[]))|set(changed))
        counts['unchanged_ids']=sorted((set(counts.get('unchanged_ids',[]))|set(unchanged))-set(counts['changed_ids']))
        if j['request'].get('repair_policy_version')==REPAIR_POLICY_VERSION and review.get('repair_policy_version')!=REPAIR_POLICY_VERSION:
            old=copy.deepcopy(review.get('repair_attempts') or {})
            if old:review.setdefault('repair_attempts_history',[]).append({'policy':review.get('repair_policy_version') or 'previous','attempts':old})
            review['repair_attempts']={};review['repair_policy_version']=REPAIR_POLICY_VERSION
        # The first request may consult the immediately preceding bound
        # decisions, but accepted results retain only this repair round.
        history={} if new_repair_round else copy.deepcopy(review.get('repair_decisions') or {})
        history=merge_repair_decisions(history,repair_raw,repair_ids,
            source_text=source['text'],spans=result['source_span_prefix'],contract=contract,source_binding=native.digest(source))
        if history:review['repair_decisions']=history
        attempts=review.setdefault('repair_attempts',{})
        for issue in repaired:
            issue_key=native.digest(issue)[:24];attempts[issue_key]=attempts.get(issue_key,0)+1
        repaired_keys={native.digest(issue) for issue in repaired}
        remaining=without_blank_dialogue_issues(source['text'],[issue for issue in review.get('issues',[]) if native.digest(issue) not in repaired_keys])
        exhausted=j['request'].get('legacy_exhausted_issues') or []
        if remaining and exhausted and all(issue in exhausted for issue in remaining):
            review['pending_verification_issues']=copy.deepcopy(remaining)
            review['legacy_exhausted_verification']=True
            round_data['linked_ids']=sorted(set(round_data['linked_ids'])|{sid for issue in remaining for sid in (issue.get('source_line_id'),issue.get('related_line_id')) if isinstance(sid,str)})
            remaining=[]
        from .source_draft import lines
        review.update(candidate=copy.deepcopy(result),cursor=len(lines(source['text'])),issues=remaining)
        if not remaining:
            review['repair_round']=review.get('repair_round',0)+1
            review.pop('active_repair_round',None);review.pop('repair_round_allowed_ids',None)
            after=input_binding(source,result['source_span_prefix'],contract)
            if round_data['claimed_ids'] and round_data['candidate_sha']==after['candidate_sha']:
                review['issues']=copy.deepcopy(round_data['issues'])
                conflict(review,source,result['source_span_prefix'],contract,review['issues'],'模型提交了修改但候选结果没有有效变化')
            else:
                ids=round_data['linked_ids']+(review.get('context_verification_ids') or [])
                queue=(affected_episode_ranges(source['text'],ids) if ids else [])
                if (ids and not queue) or not review.get('full_review_complete'):
                    queue=[[0,len(lines(source['text']))]]
                if queue:
                    review.update(review_scope_queue=queue,cursor=queue[0][0])
                    counts.update(checked_lines=0,total_lines=sum(b-a for a,b in queue))
                else:
                    review.pop('review_scope_queue',None)
                    engine._finalize_review_candidate(p,j,copy.deepcopy(result))
