"""Read the current project artifacts at the end of the Workbench text flow."""

from . import assets, native, storyboard_expansion, visual_style
from .prop_ranking_input import selection_current


_IMAGE_ISSUES = frozenset({
    'APPROVED_IMAGE_REQUIRED', 'IMAGE_ASSET_BINDING_MISMATCH', 'ASSET_IMAGE_STALE',
    'VIDEO_REFERENCE_REQUIRED', 'VIDEO_REQUIRED_IMAGE_CAPACITY', 'REQUIRED_SHOT_IMAGE_MISSING',
})
_AUDIO_ISSUES = frozenset({
    'AUDIO_LEGACY_STAGE_REQUIRED', 'AUDIO_CHOICE_REQUIRED', 'AUDIO_OWNER_MISMATCH',
    'BOUND_AUDIO_UNAVAILABLE', 'AUDIO_REFERENCE_LIMIT', 'AUDIO_PROVIDER_UNSUPPORTED',
})


def _has_text(value):
    return isinstance(value, str) and bool(value.strip())


def _storyboard_state(project, episode_id):
    board = (project.get('storyboards') or {}).get(episode_id)
    if not board:
        return 'missing', ()
    if not isinstance(board, dict):
        return 'partial', ()
    try:
        if not visual_style.storyboard_current(project, episode_id, board):
            return 'stale', ()
    except (AttributeError, KeyError, TypeError):
        return 'partial', ()
    technical = board.get('technical') or {}
    if not isinstance(technical, dict):
        return 'partial', ()
    segments = technical.get('segments')
    summary = board.get('summary')
    saved_count = summary.get('segments') if isinstance(summary, dict) else None
    if (not isinstance(segments, list) or not segments or technical.get('done', True) is not True
            or technical.get('episode_id', episode_id) != episode_id
            or (type(saved_count) is int and saved_count != len(segments))):
        return 'partial', ()
    if any(not isinstance(item, dict) for item in segments):
        return 'partial', ()
    rows = storyboard_expansion.segment_rows(board)
    split = board.get('contract') == storyboard_expansion.PLAN_CONTRACT
    if any(not isinstance(sid, str) or not isinstance(segment, dict)
           or not isinstance(segment.get('shots'), list) or not segment['shots']
           or any(not isinstance(shot, dict) or (split and not _has_text(shot.get('director_plan')))
                  for shot in segment['shots'])
           for sid, segment in rows) or len({sid for sid, _ in rows}) != len(rows):
        return 'partial', ()
    return 'current', rows


def storyboard_status(project, episode_id):
    """Use the same saved-board evidence for an individual episode."""
    return _storyboard_state(project, episode_id)[0]


def _saved_prompt_missing(board, rows):
    if board.get('contract') != storyboard_expansion.PLAN_CONTRACT:
        # Earlier boards saved the English execution directly in each shot.
        return {sid for sid, segment in rows
                if not all(storyboard_expansion.has_direction(shot.get('video_direction')) for shot in segment['shots'])}
    saved = board.get('prompt_expansion') or {}
    return {sid for sid, segment in rows
            if not storyboard_expansion.saved_directions_current(saved.get(sid), sid, segment)}


def needs_board(project, eid):
    state, rows = _storyboard_state(project, eid)
    if state != 'current':
        return True
    board = project['storyboards'][eid]
    # A missing direction on a pre-split board can only be repaired at its
    # original stage. The expansion scheduler cannot consume such a board.
    return board.get('contract') != storyboard_expansion.PLAN_CONTRACT and bool(_saved_prompt_missing(board, rows))


def _media_progress(media_issues, episode_id):
    images, audio = [], []
    for issue in media_issues or ():
        if episode_id is not None and issue.get('episode_id') not in (None, episode_id):
            continue
        code = issue.get('code')
        if code in _IMAGE_ISSUES or (issue.get('asset_id') and code in {
                'MEDIA_MODE_MISMATCH', 'MEDIA_FILE_MISSING', 'MEDIA_FILE_CHANGED'}):
            images.append(dict(issue))
        elif code in _AUDIO_ISSUES:
            audio.append(dict(issue))
    return {'checked': media_issues is not None, 'images': images, 'audio': audio}


def progress(project, engine, *, episode_id=None, validation=None, prompt_rows=None,
             expansion_missing=None, media_issues=None):
    """Summarize existing text products from a full project snapshot.

    Episode scope applies to relationships, boards and video prompts. The draft,
    asset catalog and drawable prompts remain project-wide. Callers may pass
    existing validation, asset prompt rows and the scheduler's episode-to-missing
    segment map from the same snapshot. Media issues come from an existing media
    check, when available.
    """
    episodes = [row['id'] for row in project.get('episodes', ())]
    selected = episodes if episode_id is None else [eid for eid in episodes if eid == episode_id]
    selected_ids = set(selected)
    draft = project.get('draft') or {}
    draft_current = bool(draft.get('confirmed') and draft.get('confirmed_version')
                         and not draft.get('source_stale') and episodes)

    if validation is None:
        validation = engine.validation(project) if episode_id is None else engine.validation(project, episode_id)
    catalog_errors, scene_errors = [], []
    for issue in validation['issues']:
        if issue['severity'] != 'error' or (issue.get('episode_id') is not None
                                          and issue['episode_id'] not in selected_ids):
            continue
        path = issue['path']
        if path == 'assets' or path.startswith(('assets.', 'assets[')):
            catalog_errors.append(dict(issue))
        elif issue['code'] != 'DRAFT_UNCONFIRMED':
            scene_errors.append(dict(issue))

    catalog = project.get('assets') or []
    props_current = not any(isinstance(asset, dict) and asset.get('asset_type') == 'PROP' for asset in catalog)
    if not props_current and not catalog_errors and draft_current:
        props_current = selection_current(project, catalog)
    catalog_current = bool(catalog and not catalog_errors and props_current)
    scene_global_error = any(issue.get('episode_id') is None for issue in scene_errors)
    scene_error_episodes = {issue.get('episode_id') for issue in scene_errors}
    missing_scenes = [eid for eid in selected if scene_global_error or eid in scene_error_episodes]
    scenes_current = bool(selected and not scene_errors)

    if prompt_rows is None:
        prompt_rows = assets.prompt_rows(project)
    drawable = {aid: row for aid, row in prompt_rows.items() if row['available']}
    missing_assets = [aid for aid, row in drawable.items() if row['status'] != 'current']
    stale_assets = [aid for aid in missing_assets if drawable[aid]['status'] == 'stale']

    board_status, missing_boards, missing_prompts, unverified = {}, [], {}, []
    prompt_total = prompt_current = 0
    shared = None
    shared_failed = False
    boards = project.get('storyboards') or {}
    for eid in selected:
        status, rows = _storyboard_state(project, eid)
        board_status[eid] = status
        if status != 'current':
            missing_boards.append(eid)
            continue
        board = boards[eid]
        missing = _saved_prompt_missing(board, rows)
        if board.get('contract') == storyboard_expansion.PLAN_CONTRACT and len(missing) != len(rows):
            if expansion_missing is not None:
                missing.update(expansion_missing.get(eid, ()))
            else:
                try:
                    if shared is None and not shared_failed:
                        shared = native.storyboard_batch(project)
                except (KeyError, TypeError, ValueError, AttributeError):
                    shared_failed = True
                if shared_failed:
                    unverified.append(eid)
                else:
                    try:
                        missing.update(storyboard_expansion.missing_segments(project, eid, shared=shared))
                    except (KeyError, TypeError, ValueError, AttributeError):
                        unverified.append(eid)
        ordered_missing = [sid for sid, _ in rows if sid in missing]
        if ordered_missing:
            missing_prompts[eid] = ordered_missing
        prompt_total += len(rows)
        if not unverified or unverified[-1] != eid:
            prompt_current += len(rows) - len(ordered_missing)

    boards_current = bool(selected and not missing_boards)
    prompts_current = bool(boards_current and not missing_prompts and not unverified)
    stages = (
        ('draft', draft_current),
        ('plan', catalog_current and scenes_current),
        ('asset_prompts', not missing_assets),
        ('storyboard', boards_current),
        ('video_prompts', prompts_current),
    )
    next_stage = next((stage for stage, ready in stages if not ready), None) if selected or episode_id is None else None
    complete = bool(selected and next_stage is None)
    return {
        'complete': complete,
        'status': 'complete' if complete else 'episode_not_found' if episode_id is not None and not selected else 'incomplete',
        'next_stage': next_stage,
        'episode_ids': selected,
        'draft': {'current': draft_current, 'stale': bool(draft.get('source_stale'))},
        'catalog': {'current': catalog_current, 'count': len(catalog),
                    'props_current': props_current, 'issues': catalog_errors},
        'relationships': {'current': scenes_current, 'ready': len(selected) - len(missing_scenes),
                          'total': len(selected), 'missing_episode_ids': missing_scenes, 'issues': scene_errors},
        'asset_prompts': {'current': len(drawable) - len(missing_assets), 'total': len(drawable),
                          'missing_asset_ids': missing_assets, 'stale_asset_ids': stale_assets},
        'storyboards': {'current': len(selected) - len(missing_boards), 'total': len(selected),
                        'episode_status': board_status, 'missing_episode_ids': missing_boards},
        'video_prompts': {'complete': prompts_current, 'current': prompt_current, 'total': prompt_total,
                          'missing_segment_ids': missing_prompts, 'unverified_episode_ids': unverified},
        'media': _media_progress(media_issues, episode_id),
    }

def handoff(project, engine, flow, *, expansion_missing=None):
    """Single terminal decision, made on the same project snapshot as the scheduler.

    The result contains only counts, never text or provider output. This is not
    a media preflight. Pending image approvals and voice files do not own or
    hold the text route. Returns True if the transition is terminal or blocked.
    """
    result = progress(project, engine, expansion_missing=expansion_missing)
    flow.pop('completed_scope', None)
    flow.pop('completed_draft_version', None)
    flow.pop('text_totals', None)
    if result['complete']:
        episodes = result['episode_ids']
        scenes = project['relationships']['episodes']
        totals = {
            'episodes': len(episodes),
            'assets': result['catalog']['count'],
            'scenes': sum(len(scenes[eid]['scenes']) for eid in episodes),
            'asset_prompts': result['asset_prompts']['current'],
            'storyboards': result['storyboards']['current'],
            'video_prompts': result['video_prompts']['current'],
        }
        flow.update(status='COMPLETED', stage='images', completed_scope='text', text_totals=totals,
                    completed_draft_version=project['draft']['confirmed_version'],
                    index=len(episodes), error=None, batch=0, job_id=None, job_ids=[], version=project['version'])
        for k in ('expansion_deferred', 'expansion_retry_limits', 'storyboard_input_sha256'):
            flow.pop(k, None)
        return True

    stage = result['next_stage']
    if stage == 'plan' and project.get('assets') and project.get('relationship_binding') == engine._binding(project):
        # The normal planning route would see an unchanged binding and skip
        # this stage. Never spin, or replace a full saved catalog in that case.
        issues = result['catalog']['issues'] + result['relationships']['issues']
        if issues:
            issue = issues[0]
            flow.update(status='PAUSED', error=' '.join(str(v) for v in
                        (issue.get('episode_id'), issue.get('message') or issue['code']) if v))
            return True
    if stage == 'video_prompts':
        gaps = result['video_prompts']['missing_segment_ids']
        if any(project['storyboards'][eid].get('contract') != storyboard_expansion.PLAN_CONTRACT for eid in gaps):
            stage = 'storyboard'
        elif result['video_prompts']['unverified_episode_ids'] or expansion_missing == {}:
            episodes = result['video_prompts']['unverified_episode_ids'] or list(gaps)
            flow.update(status='PAUSED', error='无法核对已保存的分段提示词，请检查 ' + '、'.join(episodes))
            return True
    if not stage:
        flow.update(status='PAUSED', error='制作稿未识别到集数。')
        return True
    flow.update(stage=stage, index=0, batch=0, job_id=None, job_ids=[], version=project['version'],
                accepted_results=0, status='ACTIVE', error=None)
    flow.pop('plan_phase', None)
    flow.pop('storyboard_input_sha256', None)
    return False
