"""One production language pass before planning. Never change imported source text."""
import json
import re

from . import native, dialogue_translation as translation

POLICY='R52_PRODUCTION_DIALOGUE_V1'
MARKER='production_dialogue_policy'


def _speakers(blocks):
    """Only an actual cast header or speaking role anchors quoted reading."""
    names=set()
    for block in blocks:
        names.update(v['speaker'] for v in block.get('source_utterances',()) if v.get('speaker'))
        if block.get('kind')=='context':
            matched=re.match(r'\s*(?:人物|角色|出场人物|Characters)\s*[:：]\s*([^\n]+)',block['text'],re.I)
            if matched:
                names.update(name.strip() for name in re.split('[,，、;；]',matched[1]) if name.strip())
    return [{'asset_type':'CHARACTER','name':name,'asset_id':'SOURCE_'+str(i)}
            for i,name in enumerate(sorted(names))]


def speech(project, episodes):
    """Same frozen source offsets, voice modes and screen exclusions as the director."""
    from storyboard_cursor import blocks_of
    from storyboard_source_speech import source_interval
    start=0
    for ep in episodes:
        script=json.loads(native._draft_row(ep['id'],native._row_spec(project,ep))['draft'])
        # Cursor positions count nonblank paragraphs. Keep the original block IDs
        # and absolute source spans, including skipped whitespace, for translation.
        blocks=blocks_of(script)
        if not blocks:
            start+=len(ep['text'])
            continue
        context={'production_script':script,'source_cursor':0,'global_asset_registry':_speakers(blocks),
                 'storyboard_source_direction_policy':'STRUCTURAL_SOURCE_DIRECTIONS_V1',
                 'storyboard_source_audio_policy':'NO_MUSIC_OR_SINGING_V1',
                 'storyboard_cast_image_plan_policy':'SOURCE_ACTOR_LOCKED_LOOK_SHOT_PLAN_V1'}
        facts=source_interval(context,len(blocks))
        by_id={b['id']:b for b in blocks}
        for turn in facts['utterances']:
            if turn.get('ambiguous_visual') and not turn.get('ambiguous_visual_mixed'):
                continue
            b=by_id[turn['paragraph_id']]
            offset=start+b['start']
            yield (ep['id'], b['id'], turn['speaker'], turn['voice_mode'],
                   offset+turn['start'], offset+turn['end'], turn['text'])
        start+=len(ep['text'])


def prepare(project):
    draft=project['draft']
    text=draft['text']
    target=project['source']['dialogue_language']
    projection=project.get('source_projection_policy')
    if ''.join(ep['text'] for ep in project['episodes'])!=text:
        raise ValueError('制作稿分集与确认稿不一致。')
    units=[]
    identity=[]
    for eid,pid,speaker,mode,start,end,spoken in speech(project,project['episodes']):
        identity.append((eid,pid,speaker,mode))
        if translation._matches_target_script(spoken,target):
            continue
        if spoken!=text[start:end] or (units and start<units[-1]['end']):
            raise ValueError('对白与原稿偏移不一致。')
        units.append(dict(id=f'TR{len(units)+1:06d}',start=start,end=end,original=spoken,
                          original_sha256=translation._hash(spoken),speaker=speaker,voice_mode=mode,
                          source_line_ids=[eid+':'+pid],source_language=translation._source_language(spoken,set(),target)))
    if not units:
        return None
    candidate={'draft_text':text,'production_text':text,'analysis_materials':draft.get('analysis_materials',''),
               'non_story_only':False}
    return {'policy':translation.POLICY, MARKER:POLICY, 'units':units, 'completed':{}, 'candidate':candidate,
            'target_language':target, 'projection_policy':projection, 'candidate_sha256':translation._hash(text),
            'source_sha256':translation._hash(project['source']['text']),
            'basis_sha256':translation._basis(project['source'],candidate,target,projection),
            'identity_sha256':native.digest(identity)}


def validate(project, state, candidate):
    text=candidate['draft_text']
    episodes=native.split_episodes(text)
    if [ep['id'] for ep in episodes]!=[ep['id'] for ep in project['episodes']]:
        raise ValueError('翻译更改了原集号。')
    identity=[]
    for eid,pid,speaker,mode,_,_,spoken in speech(project,episodes):
        identity.append((eid,pid,speaker,mode))
        if not translation._matches_target_script(spoken,state['target_language']):
            raise ValueError(f'{eid} {pid} 仍有不符合目标语言的对白。')
    if native.digest(identity)!=state['identity_sha256']:
        raise ValueError('翻译改变了对白归属、声源、段落或回合顺序。')


def active(flow,project):
    from .continuous_text import enabled
    return (enabled(flow) and project.get(MARKER)==POLICY and flow.get('stage')=='plan'
            and project.get('source',{}).get('dialogue_language') in ('zh','en'))


def schedule(auto,flow,project):
    if not active(flow,project) or flow.get('plan_phase') or project.get('planning_staging'):
        return False
    draft=project['draft']
    progress=flow.get('dialogue_localization') or {}
    if progress.get('confirmed_version')==draft.get('confirmed_version') and progress.get('complete'):
        return False
    staged=project.get('draft_staging') or {}
    state=staged.get('translation')
    if state is None:
        state=prepare(project)
        if state is None:
            flow['dialogue_localization']=dict(complete=True,total=0,completed=0,
                target=project['source']['dialogue_language'],confirmed_version=draft['confirmed_version'])
            return False
        project['draft_staging']={'source_sha256':native.digest(project['source']),'translation':state}
    elif (state.get(MARKER)!=POLICY or state['candidate_sha256']!=translation._hash(draft['text'])
          or staged.get('source_sha256')!=native.digest(project['source'])):
        raise ValueError('待译对白和当前制作稿版本不一致。')
    info=dict(target=state['target_language'],total=len(state['units']),completed=len(state['completed']),complete=False)
    flow['dialogue_localization']=info
    auto._submit(flow,dict(kind='dialogue_translate',expected_version=project['version'],
                           request_id=token(flow,state)))
    return True


def token(flow,state):
    return 'auto:'+flow['id']+':language:'+native.digest([state['basis_sha256'],sorted(state['completed']),state.get('batch_limit'),flow.get('retry_count')])[:24]


def permitted(workbench,project,rid):
    state=(project.get('draft_staging') or {}).get('translation') or {}
    if state.get(MARKER)!=POLICY or not rid.startswith('auto:'):
        return False
    flow=workbench.get('auto_flows',{}).get(rid.split(':',2)[1]) or {}
    return bool(active(flow,project) and flow.get('status')=='ACTIVE' and flow.get('project_id')==project['id']
                and not flow.get('job_id') and rid==token(flow,state))


def is_job(job):
    return job.get('kind')=='dialogue_translate' and (job.get('request') or {}).get(MARKER)==POLICY


def snapshot(project,request):
    """One compact receipt, without copying every completed line into every job."""
    state=project['draft_staging']['translation']
    chunk={k:state[k] for k in ('target_language','basis_sha256','candidate_sha256','projection_policy',MARKER)}
    chunk.update(candidate={'draft_text':state['candidate']['draft_text']},completed={},
                 units=[row for row in state['units'] if row['id'] in request['unit_hashes']])
    return {'draft_staging':{'translation':chunk}}


def published(flow,project):
    remaining=(project.get('draft_staging') or {}).get('translation')
    progress=flow['dialogue_localization']
    if remaining:
        progress['completed']=len(remaining['completed'])
    else:
        progress.update(complete=True,completed=progress['total'],confirmed_version=project['draft']['confirmed_version'])
