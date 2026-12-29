"""Transactional writeback of reviewed Agent candidates to the isolated R52 store."""
import copy
import hashlib
import json
import math
import sys
from functools import lru_cache
from pathlib import Path

if __package__:
    from .isolated_paths import ROOT, PROJECT_DATA, INTEGRATED
    from . import board_review, duplicate_assets
else:
    from isolated_paths import ROOT, PROJECT_DATA, INTEGRATED
    import board_review
    import duplicate_assets
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from backend import native, storyboard_expansion as expansion, visual_style
from backend.engine import Engine


@lru_cache(maxsize=1)
def _engine():
    return Engine(PROJECT_DATA, seed=False)


def _rows(value, name, *, empty=False):
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value) or (not value and not empty):
        raise ValueError(name + ' 需要对象列表')
    return value


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(name + ' 需要非空文本')
    return value


def _index(rows, key):
    result = {}
    for row in rows:
        identity = _text(row.get(key), key)
        if identity in result:
            raise ValueError('重复编号 ' + identity)
        result[identity] = row
    return result


def _reference(value, catalog, kind):
    if not isinstance(value, str) or catalog.get(value, {}).get('asset_type') != kind:
        raise ValueError('资产引用不存在或类型不符 ' + str(value))


def _analysis(project, eid, payload):
    content = _text(payload.get('analysis_materials'), 'analysis_materials')
    draft = project['draft']
    if 'agent_analysis_episodes' not in draft:
        draft['agent_analysis_preface'] = draft.get('analysis_materials', '')
        draft['agent_analysis_episodes'] = {}
    entries = draft['agent_analysis_episodes']
    entries[eid] = content
    pieces = [draft['agent_analysis_preface']]
    pieces.extend(f"[{e['id']}]\n{entries[e['id']]}" for e in project['episodes'] if e['id'] in entries)
    draft['analysis_materials'] = '\n\n'.join(piece for piece in pieces if piece)


def _assets(engine, project, payload):
    current = _index(project['assets'], 'asset_id')
    updates = _index(_rows(payload.get('assets'), 'assets', empty=True), 'asset_id')
    duplicate_assets.guard_ids(project,updates)
    for aid, candidate in updates.items():
        row = {**current.get(aid, {}), **candidate}
        if aid in current and isinstance(candidate.get('definition'), dict):
            previous = current[aid].get('definition') or {}
            if isinstance(previous, str):
                previous = json.loads(previous)
            definition = {**previous, **candidate['definition']}
            if isinstance(definition.get('usage_rules'), dict) and isinstance(previous.get('usage_rules'), dict):
                definition['usage_rules'] = {**previous['usage_rules'], **definition['usage_rules']}
            row['definition'] = definition
        _text(row.get('name'), 'name')
        _text(row.get('asset_type'), 'asset_type')
        if aid in current and row['asset_type'] != current[aid]['asset_type']:
            raise ValueError('已有资产类型不一致 ' + aid)
        current[aid] = row
    for asset in current.values():
        parent = asset.get('parent_asset_id')
        if parent and parent not in current:
            raise ValueError('资产父编号不存在 ' + str(parent))
    engine._apply_fields(project, {'assets':list(current.values())})


def _relationships(engine, project, eid, payload):
    catalog = _index(project['assets'], 'asset_id')
    scenes = _index(_rows(payload.get('scenes'), 'scenes'), 'scene_id')
    for scene in scenes.values():
        for aid in scene.get('location_refs', []):
            _reference(aid, catalog, 'LOCATION')
        for aid in scene.get('prop_refs', []):
            _reference(aid, catalog, 'PROP')
        for person in _rows(scene.get('people', []), 'people', empty=True):
            _reference(person.get('person_ref'), catalog, 'CHARACTER')
            for aid in person.get('look_refs', []):
                _reference(aid, catalog, 'LOOK')
            for aid in person.get('location_refs', []):
                if aid not in scene.get('location_refs', []):
                    raise ValueError('人物场次地点不存在 ' + str(aid))
    rel = copy.deepcopy(project.get('relationships') or {})
    entries = rel.setdefault('episodes', {})
    entries[eid] = {**entries.get(eid, {}), **payload}
    entries[eid].setdefault('unresolved', [])
    # R52 derives original, ordered paragraph spans from the Agent's endpoints.
    from backend.planning import expand_source_spans
    episode = next(row for row in project['episodes'] if row['id'] == eid)
    scoped = {**project, 'episodes':[episode]}
    sources = native.rows_for(scoped)
    decoded = [{**row, 'draft':json.loads(row['draft'])} for row in sources]
    scoped['relationships'], _ = expand_source_spans({'episodes':{eid:entries[eid]}}, decoded)
    if __package__:
        from .series_review import mention_only_cast_gaps
    else:
        from series_review import mention_only_cast_gaps
    new_entry=scoped['relationships']['episodes'][eid]
    mention_only=mention_only_cast_gaps(new_entry,eid,decoded[0]['draft']['blocks'])
    if mention_only:
        new_entry['unresolved']=[finding for finding in new_entry['unresolved'] if finding not in mention_only]
    native.bound_table(scoped, sources)
    entries[eid] = scoped['relationships']['episodes'][eid]
    engine._apply_fields(project, {'relationships': rel})


def _board(project, eid, payload, run_id):
    plan = dict(payload.get('plan', payload))
    if plan.setdefault('episode_id', eid) != eid or plan.setdefault('done', True) is not True:
        raise ValueError('分镜集号或完成标识无效')
    if not project['draft'].get('confirmed_version'):
        raise ValueError('需要已确认制作稿')
    _rows(plan.setdefault('appearance_candidates', []), 'appearance_candidates', empty=True)
    rows = _rows(plan.get('segments'), 'segments')
    context = native.storyboard_payload(project, eid)
    bindings = {row['binding_ref'] for row in context.get('visual_binding_directory', [])}
    turns = {row['turn_ref'] for row in context.get('required_dialogue', [])}
    catalog = _index(project['assets'], 'asset_id')
    segment_ids = set()
    for sid, segment in expansion.segment_rows({'technical':plan}):
        if not isinstance(sid, str) or sid in segment_ids:
            raise ValueError('分镜段编号无效或重复')
        segment_ids.add(sid)
        cursor = 0
        for shot in _rows(segment.get('shots'), 'shots'):
            start, end = shot.get('start'), shot.get('end')
            if any(type(n) not in (float,int) or not math.isfinite(n) for n in (start, end)) or start != cursor or end <= start:
                raise ValueError('分镜时间范围无效 ' + sid)
            cursor = end
            if shot.get('scene_ref'):
                _reference(shot['scene_ref'], catalog, 'LOCATION')
            for prop in shot.get('prop_refs', []):
                _reference(prop, catalog, 'PROP')
            for person in _rows(shot.get('visible_characters', []), 'visible_characters', empty=True):
                if person.get('binding_ref') not in bindings:
                    raise ValueError('分镜人物绑定无效 ' + str(person.get('binding_ref')))
            for line in _rows(shot.get('dialogue', []), 'dialogue', empty=True):
                if line.get('turn_ref') not in turns:
                    raise ValueError('分镜对白绑定无效 ' + str(line.get('turn_ref')))
        if cursor != segment.get('duration') or cursor != 10:
            raise ValueError('分镜段时长与镜头范围不一致 ' + sid)
    previous=project.get('storyboards', {}).get(eid, {})
    issues=board_review.problems(plan,context,previous=previous.get('technical'))
    if issues:
        raise ValueError("分镜还要改："+"；".join(issues))
    boards = project.setdefault('storyboards', {})
    board = {key:previous[key] for key in ('source_visual_label_policy','source_projection_policy','source_dialogue_translation_sha256','prompt_expansion') if key in previous}
    board.update(raw=json.dumps(plan, ensure_ascii=False), technical=plan, contract=expansion.PLAN_CONTRACT,
                 confirmed_version=project['draft']['confirmed_version'], style_snapshot=visual_style.snapshot(project),
                 origin='agent', quality_status='agent_reviewed', summary={'segments':len(rows),'seconds':10*len(rows),'job_id':None},
                 agent_run_id=run_id)
    boards[eid] = board
    project.setdefault('storyboard_compatible_versions', {}).pop(eid, None)


def _prompts(project, eid, payload, run_id):
    if not expansion.plan_current(project, eid):
        raise ValueError('需要当前版本分镜')
    board = project['storyboards'][eid]
    receipt=project.get('agent_stage_receipts',{}).get(board.get('agent_run_id'),{})
    if board_review.on_hold((receipt.get('workflow_checkpoint') or {}).get('review')):
        raise ValueError('请先修好分镜中待处理的问题，再制作提示词。')
    plans = dict(expansion.segment_rows(board))
    rows = _index(_rows(payload.get('segments'), 'segments'), 'segment_id')
    context = native.storyboard_payload(project, eid)
    for sid, candidate in rows.items():
        if sid not in plans:
            raise ValueError('未知段 ' + sid)
        row = dict(candidate)
        contract = row.setdefault('response_contract', expansion.TRANSLATED_RESPONSE_CONTRACT)
        if contract not in (expansion.TRANSLATED_RESPONSE_CONTRACT, expansion.RESPONSE_CONTRACT, expansion.LEGACY_RESPONSE_CONTRACT):
            raise ValueError('未知视频提示词契约')
        row['shots'] = expansion._ordered_shots(row.get('shots'), len(plans[sid]['shots']), contract)
        if row['shots'] is None:
            raise ValueError('提示词镜头数量或编号不匹配 ' + sid)
        if contract == expansion.TRANSLATED_RESPONSE_CONTRACT:
            for translated, planned in zip(row['shots'], plans[sid]['shots']):
                problems = expansion.validate_translation(translated['video_direction'], planned)
                if problems:
                    raise ValueError(f"{sid} 第{translated['shot_index']}镜的英文说明与锁定分镜不符："+'、'.join(problems))
        for field in ('summary','overall_soundscape'):
            _text(row.get(field), field)
        fingerprint = expansion.segment_fingerprint(project, eid, sid, context)
        board.setdefault('prompt_expansion', {})[sid] = {'result':row,'input_sha256':fingerprint,'source_job_id':None,'agent_run_id':run_id}
        # The native editor takes precedence over expansion. Clear the superseded
        # override only for a segment explicitly included in this reviewed write.
        project.get('video_prompt_overrides', {}).get(eid, {}).pop(sid, None)


def write_stage(project_id, stage, episode_id, expected_version, payload, *, run_id, workflow_checkpoint=None,
                board_verdict=None):
    """Commit one reviewed candidate. Repeat the same run ID and payload to recover its receipt."""
    _text(run_id, 'run_id')
    if not isinstance(payload, dict) or payload.get('episode_id', episode_id) != episode_id:
        raise ValueError('阶段内容必须为指定集的对象')
    if stage=='storyboard':
        verdict=workflow_checkpoint or board_verdict or {}
        board_review.check_verdict(verdict.get('review'),verdict.get('remaining_issues'))
    digest = native.digest([stage, episode_id, payload])
    engine = _engine()
    store = engine.store
    with store.project_write(project_id):
        if INTEGRATED:
            from backend.maintenance import require_writable
            from backend.project_text_route import require
            require_writable(PROJECT_DATA)
            require(store.connection,project_id,'agent')
        project = store.project(project_id)
        episode = next((row for row in project['episodes'] if row['id'] == episode_id), None)
        if episode is None:
            raise ValueError('项目中没有指定集')
        if workflow_checkpoint is not None:
            source_hash = hashlib.sha256(episode['text'].encode()).hexdigest()
            if workflow_checkpoint['source_hash'] != source_hash:
                raise ValueError('原稿已变更，请重新读取并复核')
        receipts = project.get('agent_stage_receipts', {})
        if run_id in receipts:
            previous = receipts[run_id]
            if previous['digest'] != digest or previous.get('workflow_checkpoint') != workflow_checkpoint:
                raise ValueError('此写入编号已用于不同内容')
            return dict(previous)
        store.expected(project, {'expected_version':expected_version})
        store.checkpoint(project, 'agent:' + stage)
        if stage == 'analysis':
            _analysis(project, episode_id, payload)
        elif stage == 'assets':
            _assets(engine, project, payload)
        elif stage == 'relationships':
            _relationships(engine, project, episode_id, payload)
        elif stage == 'storyboard':
            _board(project, episode_id, payload, run_id)
        elif stage == 'video_prompts':
            _prompts(project, episode_id, payload, run_id)
        else:
            raise ValueError('未知阶段')
        receipt = {'project_id':project_id,'episode_id':episode_id,'stage':stage,'run_id':run_id,'version':project['version'],'digest':digest}
        if stage == 'storyboard':
            receipt['technical_sha256'] = native.digest(project['storyboards'][episode_id]['technical'])
        if stage == 'video_prompts' and len(payload['segments']) == 1:
            sid = payload['segments'][0]['segment_id']
            receipt['result_sha256'] = native.digest(project['storyboards'][episode_id]['prompt_expansion'][sid]['result'])
        if workflow_checkpoint is not None:
            receipt['workflow_checkpoint'] = workflow_checkpoint
        project.setdefault('agent_stage_receipts', {})[run_id] = receipt
        store.save()
        return dict(receipt)


def skill_shot_view(project, change, target, *, historical=None, workbench=False):
    """Sign the original content and its exact committed inputs, including the current rule revision."""
    eid, sid, index = (target[k] for k in ('episode_id','segment_id','shot_index'))
    board = project['storyboards'][eid]
    if not expansion.plan_current(project, eid) or board.get('input_stale'):
        raise ValueError('分镜输入已变化，须先恢复当前分镜')
    if project.get('video_prompt_overrides', {}).get(eid, {}).get(sid):
        raise ValueError('该段已有独立手工编辑的提示词，须先核对并保留手工内容')
    episode = next(e for e in project['episodes'] if e['id'] == eid)
    source_hash = hashlib.sha256(episode['text'].encode()).hexdigest()
    segment = dict(expansion.segment_rows(board))[sid]
    if type(index) is not int or not 1 <= index <= len(segment['shots']):
        raise ValueError('镜号不在当前段内')
    journal = project.get('agent_stage_receipts', {})
    def provenance(stage, key):
        row = journal.get(key) or {}
        checkpoint = row.get('workflow_checkpoint') or {}
        if not checkpoint:
            witness = (historical or {}).get(key) or {}
            if witness.get('receipt') == row:
                checkpoint = witness
        scope = sid if stage == 'video_prompts' else ''
        if ((row.get('project_id'),row.get('episode_id'),row.get('stage'),row.get('run_id')) !=
                (project['id'],eid,stage,key) or checkpoint.get('source_hash') != source_hash or
                checkpoint.get('segment_ids') != ([scope] if scope else []) or not checkpoint.get('review')):
            raise ValueError('缺少与当前原稿匹配的原生复核回执 '+stage)
        return row
    board_id = board.get('agent_run_id')
    native_receipt = workbench and change.get('origin')=='shot_request' and not board_id
    technical_hash = native.digest(board['technical'])
    if native_receipt:
        board_id = (board.get('summary') or {}).get('job_id')
        if not board_id:
            raise ValueError('工作台分镜缺少原始保存回执。')
    else:
        board_receipt = provenance('storyboard',board_id)
        if board_review.on_hold((board_receipt.get('workflow_checkpoint') or {}).get('review')):
            raise ValueError('请先完成分镜返修，再继续处理这份分镜。')
        if board_receipt.get('technical_sha256') != technical_hash:
            raise ValueError('分镜与已有复核回执不同')
    saved = board.get('prompt_expansion', {}).get(sid)
    direction = None
    prompt_id = None
    if saved:
        if not expansion.expansion_matches(project, eid, sid):
            raise ValueError('已存提示词与分镜输入不同')
        if native_receipt:
            prompt_id = saved.get('source_job_id')
            if not prompt_id:
                raise ValueError('工作台提示词缺少原始保存回执。')
        else:
            prompt_id = saved.get('agent_run_id')
            prompt_receipt = provenance('video_prompts',prompt_id)
            if prompt_receipt.get('result_sha256', native.digest(saved['result'])) != native.digest(saved['result']):
                raise ValueError('提示词与已有复核回执不同')
        direction = next(s['video_direction'] for s in saved['result']['shots'] if s['shot_index'] == index)
    shot = segment['shots'][index-1]
    content_hash = native.digest([target,shot,direction])
    sign = native.digest([project['id'],project['version'],change['change_id'],change['revision'],source_hash,
                          board_id,technical_hash,native.digest(saved),content_hash])
    paragraphs = set(shot.get('source_paragraph_ids', []))
    blocks = native.structure(episode['text'],project.get('source_projection_policy'))['blocks']
    return {**target,'shot_count':len(segment['shots']),'shot':copy.deepcopy(shot),'video_direction':direction,
            'source_excerpt':[b['text'] for b in blocks if b['id'] in paragraphs],
            'source_sha256':source_hash,'inspection_hash':sign,'content_sha256':content_hash,'project_version':project['version'],
            'board_receipt_id':board_id,'prompt_receipt_id':prompt_id,'native_receipt':native_receipt}


def review_skill_shot(pid, run_id, change, target, inspection_hash, edits, review, *, historical=None):
    """Patch a signed shot and its derived English direction in one native transaction."""
    if change['project_id'] != pid or change['stage'] not in ('storyboard','video_prompts'):
        raise ValueError('规则不属于本项目的镜头阶段')
    direct = change.get('origin') == 'shot_request'
    edits = dict(edits)
    times = edits.pop('dialogue_times', None) if direct else None
    allowed = {'video_direction'} if change['stage'] == 'video_prompts' else {'video_direction','director_plan','description'}
    if set(edits) - allowed or any(not isinstance(v,str) or not v.strip() for v in edits.values()):
        raise ValueError('修改字段超出本次规则阶段或内容为空')
    eid, sid, index = (target[k] for k in ('episode_id','segment_id','shot_index'))
    operation = native.digest([pid, change['change_id'], target])
    store = _engine().store
    with store.project_write(pid):
        p = store.project(pid)
        before = skill_shot_view(p, change, target, historical=historical)
        if times is not None:
            lines = copy.deepcopy(before['shot'].get('dialogue', []))
            if not isinstance(times,list) or not lines or len(times)!=len(lines):
                raise ValueError('对白条数变了，请重新核对这一镜。')
            for line, pair in zip(lines,times):
                if not isinstance(pair,dict) or set(pair)!={'start','end'} or any(type(v) not in (float,int) or not math.isfinite(v) for v in pair.values()):
                    raise ValueError('每句对白需要有效的开始和结束秒数。')
                line.update(pair)
            from backend import storyboard_repair
            turns = native.storyboard_payload(p,eid)['required_dialogue']
            shot = {**before['shot'], 'dialogue':lines}
            issues = storyboard_repair.dialogue_timing_issues({'segments':[{'shots':[shot]}]}, turns)
            if issues:
                raise ValueError(issues[0]['detail'])
            sources = {t['turn_ref']:t['text'] for t in turns}
            for line in lines:
                spoken = sources[line['turn_ref']][line['part_start']:line['part_end']]
                if line.get('delivery')!='visual_only' and board_review.speaking_time(spoken)[1] > line['end']-line['start']+1e-9:
                    raise ValueError('这句台词还是说不完，请重新安排时间。')
            edits['dialogue'] = lines
        archived = p.get('agent_skill_repairs', {}).get(operation)
        if archived and before['content_sha256'] == archived['proof']['after_sha256']:
            if edits and edits != archived['edits']:
                raise ValueError('该目标已提交不同修改，请按当前回读核对')
            return archived['proof'], archived['checkpoints']
        if before['inspection_hash'] != inspection_hash:
            raise ValueError('原稿、规则或目标回执已变化，请重新读取镜头')
        board = p['storyboards'][eid]
        shot = dict(expansion.segment_rows(board))[sid]['shots'][index-1]
        board_edits = {k:v for k,v in edits.items() if k != 'video_direction' and v != shot.get(k)}
        prompt_changed = 'video_direction' in edits and edits['video_direction'] != before['video_direction']
        saved = board.get('prompt_expansion', {}).get(sid)
        if prompt_changed and not saved:
            raise ValueError('指定段尚无完整的提示词成果，请在逐段生成步骤填写')
        proof = {**target,'change_id':change['change_id'],'skill_revision':change['revision'],
                 'before_sha256':before['content_sha256'],'before_board_receipt':before['board_receipt_id'],
                 'before_prompt_receipt':before['prompt_receipt_id'],'review':review}
        if not board_edits and not prompt_changed:
            return {**proof,'action':'verified','after_sha256':before['content_sha256'],
                    'board_receipt':before['board_receipt_id'],'prompt_receipt':before['prompt_receipt_id']}, []
        store.checkpoint(p, 'agent:shot_request' if direct else 'agent:skill:'+change['stage'])
        scope = {'change_id':change['change_id'],'stage':change['stage'],'revision':change['revision'],
                 'content_sha256':hashlib.sha256(change['content'].encode()).hexdigest(),'target':target}
        binding = {k:scope[k] for k in ('revision','content_sha256')}
        checkpoints = []
        source_hash = before['source_sha256']
        def receipt(stage, segment, result, parent):
            ids = [segment] if segment else []
            key = native.digest([operation, stage, inspection_hash, native.digest(result)])
            origin = p['agent_stage_receipts'][parent].get('workflow_checkpoint') or {}
            checkpoint = {'run_id':run_id,'scope_stage':stage,'scope_segment_id':segment,'source_hash':source_hash,
                          'segment_ids':ids,'review':review}
            checkpoint['shot_request' if direct else 'skill_change'] = scope
            if not direct and change['stage'] == stage:
                checkpoint['skill'] = binding
            elif 'skill' in origin:
                checkpoint['skill'] = origin['skill']
            rec = {'project_id':pid,'episode_id':eid,'stage':stage,'run_id':key,'version':p['version'],
                   'digest':native.digest(result),'workflow_checkpoint':checkpoint,'parent_receipt':parent}
            rec['technical_sha256' if stage == 'storyboard' else 'result_sha256'] = native.digest(result)
            p['agent_stage_receipts'][key] = rec
            checkpoints.append({'saved':True,'stage':stage,'episode_id':eid,'segment_ids':ids,'receipt':rec,'review':review})
            return key
        if board_edits:
            shot.update(board_edits)
            board['raw'] = json.dumps(board['technical'], ensure_ascii=False)
            board['agent_run_id'] = receipt('storyboard','',board['technical'],board['agent_run_id'])
        if saved:
            if prompt_changed:
                item = next(s for s in saved['result']['shots'] if s['shot_index'] == index)
                item['video_direction'] = edits['video_direction']
            saved['input_sha256'] = expansion.segment_fingerprint(p,eid,sid)
            saved['agent_run_id'] = receipt('video_prompts',sid,saved['result'],saved['agent_run_id'])
        after = skill_shot_view(p, change, target, historical=historical)
        proof.update(action='repaired',after_sha256=after['content_sha256'],board_receipt=after['board_receipt_id'],
                     prompt_receipt=after['prompt_receipt_id'],modified_fields=sorted(board_edits)+(['video_direction'] if prompt_changed else []))
        p.setdefault('agent_skill_repairs', {})[operation] = {'proof':proof,'checkpoints':checkpoints,'edits':edits}
        store.save()
        return proof, checkpoints

