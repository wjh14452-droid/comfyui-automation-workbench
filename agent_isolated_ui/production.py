"""Continue a signed text workflow through the project media worker and local export."""
import base64
import hashlib
import json
import re
import subprocess
import tempfile
import time
import unicodedata
from contextlib import closing
from pathlib import Path


def requested(text):
    return bool(re.fullmatch(r'(?:请|请帮我)?(?:把(?:这部剧|全剧|整剧))?从剧本(?:开始)?(?:一直)?做到成片[，,、 ]*(?:并)?导出[。！!]?', text))


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS production_steps(
        run_id TEXT, step TEXT, receipt TEXT NOT NULL, PRIMARY KEY(run_id,step))''')
    db.execute('''CREATE TABLE IF NOT EXISTS agent_video_reviews(
        project_id TEXT, episode_id TEXT, segment_id TEXT, sha256 TEXT, state TEXT NOT NULL, reason TEXT NOT NULL,
        PRIMARY KEY(project_id,episode_id,segment_id,sha256))''')


class ReviewConflict(ValueError):
    """The stated facts contradict the positive verdict."""


class ReviewUnconfirmed(ValueError):
    """Missing evidence can be re-examined on the same file."""


def verify_observations(model, shots, lines, bindings, notes, fix):
    if fix:
        raise ReviewConflict('审片写着通过，却还要求改片。已停下复核。')
    # A separate text-only reading does not see the first reviewer's verdict. The
    # host checks the described performers against the locked dialogue itself.
    result=decision(model,
        '独立核对每镜的观察说明与锁定分镜。只把 observations 中实际观察到的内容作为证据，不得把原定动作当作所见。'
        '返回 shots 数组，顺序和数量与输入一致。每项有 status（supported/conflict/uncertain）和 lines。'
        '动作、出入场、对白时点不符为 conflict，描述含糊或无法核对为 uncertain。'
        'lines 按本镜台词顺序逐句列出从观察中提取的 speaker（实际发声者的人物编号）、mouths'
        '（实际为这句对口型的人物编号数组，明确无人时为空数组）、quote（从该镜观察中逐字引用支持判定的文字）。'
        '人物编号用输入中的 person_ref。提取不出时标 uncertain。无对白的镜头用空 lines。',
        json.dumps(dict(shots=shots,dialogue=lines,cast=bindings,observations=notes),ensure_ascii=False))
    checked=result.get('shots')
    if not isinstance(checked,list) or len(checked)!=len(shots):
        raise ReviewUnconfirmed('逐镜说明没有核对完整。已停下复核。')
    offscreen={'off_screen','offscreen','internal','voice_over','voiceover'}
    for index,(row,note) in enumerate(zip(checked,notes),1):
        expected=[entry for entry in lines if entry['shot']==index]
        reason=f'第 {index} 镜的审片说明不能支持“通过”。已停下复核。'
        if isinstance(row,dict) and row.get('status')=='conflict':
            raise ReviewConflict(reason)
        if not isinstance(row,dict) or row.get('status')!='supported':
            raise ReviewUnconfirmed(reason)
        heard=row.get('lines')
        if not isinstance(heard,list) or len(heard)!=len(expected):
            raise ReviewUnconfirmed(reason)
        for actual,locked in zip(heard,expected):
            if not isinstance(actual,dict):
                raise ReviewUnconfirmed(reason)
            quote=actual.get('quote')
            owner=locked['speaker']
            if (not isinstance(quote,str) or not quote.strip() or quote not in note or not owner
                    or not isinstance(actual.get('speaker'),str) or not actual['speaker'].strip()):
                raise ReviewUnconfirmed(reason)
            if actual['speaker']!=owner:
                raise ReviewConflict(reason)
            mouths=actual.get('mouths')
            silent=locked.get('voice_mode') in offscreen or locked.get('delivery') in offscreen
            if not isinstance(mouths,list) or not all(isinstance(m,str) and m.strip() for m in mouths):
                raise ReviewUnconfirmed(reason)
            if mouths!=([] if silent else [owner]):
                raise ReviewConflict(f'第 {index} 镜的口型说明与分镜不符。已停下复核。')
    return checked


def text_signature(project):
    fields=('source','episodes','assets','relationships','storyboards','agent_stage_receipts','visual_style','video_aspect')
    data={k:project.get(k) for k in fields}
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def words(text):
    return re.findall(r"[^\W_]+", unicodedata.normalize('NFKC',text).casefold().replace('’',"'"), re.UNICODE)


def decision(model, instruction, parts):
    try:
        reply = model.invoke([('system',instruction+' 只返回一个 JSON 对象。无法判断时报告 uncertain。'),('human',parts)])
    except Exception as exc:
        if getattr(exc,'status_code',None) in (400,413,415,422):
            raise ValueError('所选接口未接受这次输入，请核对模型的图片、完整视频和音频支持。') from exc
        raise
    raw = reply.text.strip()
    if raw.startswith('```') and raw.endswith('```'):
        raw = re.sub(r'^```(?:json)?\s*|\s*```$', '', raw)
    try:
        data = json.loads(raw)
    except ValueError:
        raise ValueError('审查接口没有返回可核对的结果。') from None
    if not isinstance(data,dict):
        raise ValueError('审查接口返回格式错误。')
    return data


def uri(path, mime):
    if not 0 < path.stat().st_size <= 24 * 1024**2:
        raise ValueError('单段媒体超过接口输入范围。')
    return 'data:'+mime+';base64,'+base64.b64encode(path.read_bytes()).decode('ascii')


def media_path(root, record):
    path = (root / record['relative_path']).resolve()
    if not path.is_relative_to((root/'media').resolve()) or not path.is_file():
        raise ValueError('找不到该项目的媒体文件。')
    if hashlib.sha256(path.read_bytes()).hexdigest() != record['sha256']:
        raise ValueError('媒体文件和工作台回执不一致。')
    return path


def command(args):
    proc = subprocess.run(args,capture_output=True,timeout=90,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if proc.returncode:
        raise ValueError('无法完整读取本段媒体。')
    return proc.stdout


def review_video(path, binary, model, segment, turns, bindings):
    """Read the entire file, transcribe without giving the model the line, then review motion."""
    probe = json.loads(command([binary.with_name('ffprobe.exe'),'-v','error','-show_streams','-show_format','-of','json',path]))
    tracks = {s['codec_type'] for s in probe['streams']}
    duration = float(probe['format']['duration'])
    if 'video' not in tracks or abs(duration-float(segment['duration'])) > .15:
        return {'fix':'Render the entire locked segment at its specified duration.','problem':'视频时长不符'}
    lines = []
    for index,shot in enumerate(segment['shots'],1):
        for ref in shot.get('dialogue',[]):
            turn = turns[ref['turn_ref']]
            line = turn.get('text',turn.get('spoken_text',''))
            lines.append({**ref,'shot':index,'speaker':ref.get('speaker_choice') or ref.get('speaker_ref') or turn.get('speaker_ref'),
                          'voice_mode':turn.get('voice_mode'),'words':line[ref.get('part_start',0):ref.get('part_end',len(line))]})
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        if 'audio' in tracks:
            wav = tmp/'sound.wav'
            command([binary,'-nostdin','-v','error','-i',path,'-map','0:a:0','-ac','1','-ar','16000',wav])
            aud = decision(model,'逐字听写完整录音。返回 status=heard 或 uncertain，以及 transcript 字符串。没有人声用空串。',
                           [{'type':'input_audio','input_audio':{'format':'wav','data':uri(wav,'audio/wav').split(',',1)[1]}}])
            if aud.get('status') != 'heard' or not isinstance(aud.get('transcript'),str):
                raise ValueError('当前接口不能确认本段录音。')
            transcript = aud['transcript']
        else:
            transcript = ''
        if words(transcript) != words(' '.join(x['words'] for x in lines)):
            return {'fix':'Use the exact locked dialogue in order with its assigned speaker and timing.',
                    'problem':'对白与原稿不符','transcript':transcript}
        # Transcode the entire clip at its original frame cadence, retaining its audio track.
        sample = tmp/'clip.mp4'
        command([binary,'-nostdin','-v','error','-i',path,'-map','0:v:0','-map','0:a:0?','-vf',
                 'scale=trunc(min(960\\,iw)/2)*2:-2','-c:v','libx264','-threads','2','-preset','veryfast',
                 '-c:a','aac','-movflags','+faststart',sample])
        observed = decision(model,
            '观看完整视频并听声音。逐镜核对动作、人物进出、说话者、听者口型及对白时点。'
            '返回 status=pass/fail/uncertain、按镜序给出 observations 字符串列表，每镜描述实际所见，'
            '每句说明实际听到谁、实际看到谁对这句做口型，明确区分实际与原定。'
            '以及 fix（失败时给仅针对此段的英文纠正指令，通过时留空）。看不到或听不清就用 uncertain。',
            [{'type':'text','text':json.dumps({'shots':segment['shots'],'dialogue':lines,'cast':bindings},ensure_ascii=False)},
             {'type':'video_url','video_url':{'url':uri(sample,'video/mp4')}}])
    notes = observed.get('observations')
    if (not isinstance(notes,list) or len(notes)!=len(segment['shots'])
            or not all(isinstance(note,str) and note.strip() for note in notes)):
        raise ValueError('没有收到逐镜审片记录。')
    if observed.get('status')=='pass':
        proof=verify_observations(model,segment['shots'],lines,bindings,notes,observed.get('fix'))
        return {'passed':True,'duration':duration,'transcript':transcript,'observations':notes,'verified_shots':proof}
    fix = observed.get('fix')
    if observed.get('status')=='fail' and isinstance(fix,str) and 0<len(fix.strip())<=1200:
        return {'fix':fix.strip(),'observations':notes,'transcript':transcript,'problem':'表演与分镜不符'}
    raise ValueError('当前接口无法判断本段的动作或说话人。')


def guarded_review(connect,pid,video,review):
    identity=(pid,video['episode_id'],video['segment_id'],video['output']['sha256'])
    with closing(connect()) as db:
        held=db.execute("""SELECT reason FROM agent_video_reviews WHERE project_id=? AND episode_id=?
            AND segment_id=? AND sha256=? AND state='hold'""",identity).fetchone()
    if held:
        raise ReviewConflict(held[0])
    try:
        result=review()
    except (ReviewConflict,ReviewUnconfirmed) as exc:
        state='hold' if isinstance(exc,ReviewConflict) else 'pending'
        with closing(connect()) as db,db:
            db.execute("""INSERT INTO agent_video_reviews VALUES(?,?,?,?,?,?) ON CONFLICT DO UPDATE SET
                state=excluded.state,reason=excluded.reason WHERE agent_video_reviews.state!='hold'""",(*identity,state,str(exc)))
        raise
    if result.get('passed'):
        with closing(connect()) as db,db:
            db.execute("""INSERT INTO agent_video_reviews VALUES(?,?,?,?,?,?) ON CONFLICT DO UPDATE SET
                state='pass',reason='' WHERE agent_video_reviews.state='pending'""",(*identity,'pass',''))
    return result


def review_holds(connect,pid):
    """For a disputed segment only a separately checked replacement can be used."""
    with closing(connect()) as db:
        rows=db.execute("""SELECT r.episode_id,r.segment_id,r.sha256,r.state FROM agent_video_reviews r
            WHERE r.project_id=? AND EXISTS (SELECT 1 FROM agent_video_reviews h WHERE
            (h.project_id,h.episode_id,h.segment_id)=(r.project_id,r.episode_id,r.segment_id) AND h.state!='pass')""",(pid,)).fetchall()
    groups={}
    for eid,sid,sha,state in rows:
        groups.setdefault((eid,sid),{})[sha]=state
    return groups


def allow_selected(groups,video):
    records=groups.get((video['episode_id'],video['segment_id']))
    if records and records.get((video.get('output') or {}).get('sha256'))!='pass':
        raise ReviewConflict('这段的审片说明有矛盾，请先核对修正后的视频。')


def check_media_selection(groups,videos,episode='',bulk_approval=False):
    for eid in {eid for eid,_ in groups if not episode or eid==episode}:
        listing=videos(eid)
        items=[v for v in listing['items'] if not v['stale'] and v['status']=='SUCCEEDED']
        if bulk_approval:
            for item in items:
                allow_selected(groups,item)
        else:
            by_id={item['job_id']:item for item in items}
            for episode_id,sid in groups:
                if episode_id==eid:
                    item=by_id.get(listing.get('selected',{}).get(sid))
                    if not item:
                        raise ReviewConflict('待复核的段落还没有选定修正版。')
                    allow_selected(groups,item)


class Production:
    def __init__(self, host, pid, rid, model):
        self.host, self.pid, self.rid, self.model = host,pid,rid,model
        self.media = '/api/workbench/media/projects/'+host.safe_id(pid)
        self.root = host.PROJECT_DATA
        self.api = host.api

    def cached(self,key,action):
        with closing(self.host.connect()) as db:
            row=db.execute('SELECT receipt FROM production_steps WHERE run_id=? AND step=?',(self.rid,key)).fetchone()
            if row:
                return json.loads(row[0])
        result=action()
        with closing(self.host.connect()) as db, db:
            db.execute('INSERT INTO production_steps VALUES(?,?,?)',(self.rid,key,json.dumps(result,ensure_ascii=False)))
        return result

    def note(self,key,body):
        with closing(self.host.connect()) as db, db:
            new=db.execute('INSERT OR IGNORE INTO production_steps VALUES(?,?,?)',(self.rid,key,json.dumps(body))).rowcount
            if new:
                db.execute("""INSERT INTO messages(project_id,role,content,chat_id)
                              SELECT project_id,'assistant',?,chat_id FROM runs WHERE id=? AND project_id=?""",
                           (body,self.rid,self.pid))

    def post(self, key, path, fields, *, version=None):
        request_id = 'production:'+self.rid+':'+hashlib.sha256(key.encode()).hexdigest()[:24]
        if version is None:
            version=self.host.project(self.pid)['version']
        return self.api(self.media+path,'POST',{**fields,'expected_version':version,'request_id':request_id})

    def await_job(self, job):
        jid=self.host.safe_id(job['id'])
        for _ in range(7200):
            record=self.api('/api/workbench/jobs/'+jid+'?summary=true')
            record=record.get('job',record)
            if record.get('project_id')!=self.pid:
                raise ValueError('任务所属项目不符。')
            if record['status']=='SUCCEEDED':
                return jid
            if record['status'] not in ('QUEUED','RUNNING','RETRY_WAIT'):
                raise ValueError(f"任务 {jid} 停在 {record['status']}。"+str(record.get('error') or '请核对原单。')[:180])
            time.sleep(2)
        raise ValueError('媒体任务仍在等待，请稍后继续查询原单。')

    def image_asset(self,aid):
        library=self.api(self.media+'/library?compact=true')
        return next(a for a in library['assets'] if a['asset_id']==aid),library['version']

    def produce_asset_image(self,aid,mode):
        """Journal the original candidate and at most one targeted redraw."""
        from backend.assets import fingerprint
        key='image/'+aid
        def candidate(attempt):
            row,_=self.image_asset(aid)
            existing=[c for c in row['candidates'] if c['current'] and c['status']=='PENDING_REVIEW']
            if not attempt and existing:
                return existing[-1]['id']
            receipt=self.post(key if not attempt else key+'/redraw','/images',
                              {'asset_ids':[aid],'candidate_count':1,'expected_provider_mode':mode,'compact_result':True})
            jid=self.await_job(receipt['job'])
            row,_=self.image_asset(aid)
            images=[c for c in row['candidates'] if c.get('job_id')==jid and c['current']]
            if len(images)!=1:
                raise ValueError(aid+' 的新图回执与候选图不符。')
            return images[0]['id']

        def inspect(image,asset):
            path=media_path(self.root,image)
            source={k:asset.get(k) for k in ('name','description','definition')}
            verdict=decision(self.model,'只用资产定义核对图片。返回 status=pass/fail/uncertain、observation（实际所见）。'
                '明确不符时给出 evidence（从资产定义逐字引用要求）和 correction（只纠正该差异的英文绘图指令）。'
                '看不清或没有原文依据时用 uncertain。通过时 correction 留空。',
                [{'type':'text','text':json.dumps(source,ensure_ascii=False)},
                 {'type':'image_url','image_url':{'url':uri(path,image.get('mime_type') or 'image/png')}}])
            status=verdict.get('status')
            observation=verdict.get('observation')
            if not isinstance(observation,str) or not observation.strip() or status not in ('pass','fail'):
                raise ValueError(asset['name']+' 看不清楚，已停下复核。')
            correction=verdict.get('correction')
            if status=='pass' and correction:
                raise ValueError(asset['name']+' 的核对结果有矛盾。')
            if status=='fail':
                evidence=verdict.get('evidence')
                if (not isinstance(correction,str) or not 0<len(correction.strip())<=1200
                        or not isinstance(evidence,str) or not evidence.strip()
                        or not any(evidence in str(v) for v in source.values() if v)):
                    raise ValueError(asset['name']+' 的差异缺少依据，已停下复核。')
            return verdict

        bad_sha=None
        requirement=''
        for attempt in range(2):
            phase=f'{key}/{attempt}'
            cid=self.cached(phase+'/candidate',lambda:candidate(attempt))
            asset,version=self.image_asset(aid)
            image=next((c for c in asset['candidates'] if c['id']==cid),None)
            if not image:
                raise ValueError(aid+' 的候选图已变化。')
            def examine():
                if not image['current'] or image['status']!='PENDING_REVIEW':
                    raise ValueError(aid+' 的候选图已过期，请重新核对。')
                current=self.host.project(self.pid)
                if current['version']!=version:
                    raise ValueError(asset['name']+' 在审图前有更新，请重新核对。')
                return {'verdict':inspect(image,asset),'before':current['asset_prompts'][aid]['text'],
                        'fingerprint':fingerprint(current,aid),'sha256':image['sha256']}
            report=self.cached(phase+'/inspection',examine)
            verdict=report['verdict']
            if report['sha256']!=image['sha256']:
                raise ValueError(aid+' 的候选图内容已变化。')
            route='/assets/'+aid+'/candidates/'+self.host.safe_id(cid)+'/review'
            if verdict['status']=='pass' and image['sha256']!=bad_sha:
                if not image['current'] or image['status']=='REJECTED':
                    raise ValueError(asset['name']+' 已被退回或过期。')
                media_path(self.root,image)
                self.post(phase+'/approve',route,{'action':'approve','compact_result':True},version=version)
                saved,_=self.image_asset(aid)
                selected=next((c for c in saved['candidates'] if c['id']==cid),None)
                if (saved['selected_candidate_id']!=cid or not selected or not selected['current']
                        or selected['status']!='APPROVED' or selected['sha256']!=image['sha256']):
                    raise ValueError(aid+' 的选图回执未通过。')
                media_path(self.root,selected)
                if attempt:
                    self.note(phase+'/notice',f"{asset['name']}已重画，按“{requirement}”核对后已选用。")
                return
            if image['status']=='APPROVED':
                raise ValueError(asset['name']+' 的选图记录已经变化，请重新核对。')
            if image['status']!='REJECTED':
                self.post(phase+'/reject',route,{'action':'reject','compact_result':True},version=version)
            if attempt:
                raise ValueError(asset['name']+' 重画后仍未通过，已停止使用这张图。')
            bad_sha=report['sha256']
            requirement=verdict['evidence']
            current=self.host.project(self.pid)
            before=report['before']
            corrected=before.rstrip()+'\n'+verdict['correction'].strip()
            stored=current['asset_prompts'][aid]['text']
            if fingerprint(current,aid)!=report['fingerprint'] or stored not in (before,corrected):
                raise ValueError(asset['name']+' 的要求或提示词已变化，请重新核对。')
            if stored!=corrected:
                self.api('/api/flow/projects/'+self.pid,'PATCH',{'expected_version':current['version'],
                    'asset_prompts':{aid:{'text':corrected,'expected_input_sha256':report['fingerprint']}}})
            if self.host.project(self.pid)['asset_prompts'][aid]['text']!=corrected:
                raise ValueError(asset['name']+' 的返工提示词未保存。')

    def assets(self,mode,needed):
        from backend.assets import fingerprint
        def ensure(aid,ancestors):
            asset,_=self.image_asset(aid)
            if asset['image_status']=='APPROVED':
                return
            if aid in ancestors:
                raise ValueError('资产图的参考关系存在循环。')
            if asset['prompt_status']!='current':
                current=self.host.project(self.pid)
                description=next(a for a in current['assets'] if a['asset_id']==aid)
                prompt=decision(self.model,'根据资产定义写单张制作参考图的英文说明，返回 prompt。',json.dumps(description,ensure_ascii=False)).get('prompt')
                if not isinstance(prompt,str) or not prompt.strip():
                    raise ValueError('资产图说明为空。')
                self.api('/api/flow/projects/'+self.pid,'PATCH',{'expected_version':current['version'],
                    'asset_prompts':{aid:{'text':prompt,'expected_input_sha256':fingerprint(current,aid)}}})
                asset,_=self.image_asset(aid)
            if asset.get('missing') and asset.get('parent_asset_id'):
                # The native local-image provider can require a previous outfit of this character.
                for row in self.host.project(self.pid)['assets']:
                    if row['asset_id']==aid: break
                    if row.get('parent_asset_id')==asset['parent_asset_id'] and row.get('asset_type')=='LOOK':
                        ensure(row['asset_id'],ancestors|{aid})
            self.produce_asset_image(aid,mode)
        for aid in needed: ensure(aid,set())

    def segment(self,eid,sid,segment,turns,bindings,mode):
        endpoint='/videos/'+eid+'/segments/'+sid+'/prompt'
        def candidates():
            return [v for v in self.api(self.media+'/videos?episode_id='+eid+'&compact=true')['items']
                    if v['segment_id']==sid and not v['stale']]
        key=f'{eid}/{sid}'
        repair_reason=''
        for attempt in range(2):
            phase=f'{key}/{attempt}'
            with closing(self.host.connect()) as db:
                intent=db.execute('SELECT receipt FROM production_steps WHERE run_id=? AND step=?',
                                  (self.rid,phase+'/edit-plan')).fetchone()
            if intent:
                planned=json.loads(intent[0])
                repair_reason=planned['problem']
                self.correct(phase,endpoint,planned)
                continue
            def candidate():
                current=candidates()
                if not attempt and current:
                    row=next((r for r in current if r['approved']),current[0])
                    return {'id':row['job_id']}
                return self.post(phase,'/videos',{'episode_id':eid,'segment_ids':[sid],
                    'expected_provider_mode':mode,'compact_result':True})['job']
            jid=self.await_job(self.cached(phase+'/job',candidate))
            current=candidates()
            video=next((v for v in current if v['job_id']==jid),None)
            records=review_holds(self.host.connect,self.pid).get((eid,sid),{})
            if records and (not video or records.get(video['output']['sha256'])=='hold'):
                choices=[v for v in current if v['status']=='SUCCEEDED' and v.get('output')
                         and records.get(v['output']['sha256'])!='hold']
                if len(choices)==1:
                    video=choices[0]
                    jid=video['job_id']
                elif len(choices)>1:
                    approved=[v for v in choices if v['approved'] and records.get(v['output']['sha256'])=='pass']
                    if len(approved)!=1:
                        raise ReviewConflict('有多版待选成片，请先核对并选定修正的版本。')
                    video=approved[0]
                    jid=video['job_id']
            if not video: raise ValueError(key+' 原稿或参考图已变化，请重新核对。')
            path=media_path(self.root,video['output'])
            check=guarded_review(self.host.connect,self.pid,video,lambda:self.cached(
                phase+'/verified-review/'+video['output']['sha256'],
                lambda:review_video(path,self.host.media_review_ffmpeg(),self.model,segment,turns,bindings)))
            if check.get('passed'):
                allow_selected(review_holds(self.host.connect,self.pid),video)
                if not video['approved']:
                    self.post(phase+'/approve','/videos/'+jid+'/approve',{})
                if not any(v['job_id']==jid and v['approved'] for v in candidates()):
                    raise ValueError(key+' 选片回执未通过。')
                if attempt:
                    self.note(phase+'/notice',f"第 {int(eid[2:])} 集第 {int(sid[3:])} 段已重做。原先{repair_reason}，现在已经核对通过。")
                return
            if attempt: raise ValueError(key+' 返工后仍未通过。'+check['fix'])
            def plan():
                current=self.api(self.media+endpoint)
                return {'base':current['base_input_sha256'],'before':current['editable_prompt'],'fix':check['fix'],'problem':check['problem']}
            planned=self.cached(phase+'/edit-plan',plan)
            repair_reason=planned['problem']
            self.correct(phase,endpoint,planned)

    def correct(self,phase,endpoint,plan):
        def apply():
            current=self.api(self.media+endpoint)
            target=plan['before']+'\n'+plan['fix']
            if current['base_input_sha256']!=plan['base'] or current['editable_prompt'] not in (plan['before'],target):
                raise ValueError('分镜或参考资料已变化，请重新核对。')
            if current['editable_prompt']!=target:
                self.api(self.media+endpoint,'PUT',{'base_input_sha256':plan['base'],
                    'expected_version':current['project_version'],'text':target})
            if self.api(self.media+endpoint)['editable_prompt']!=target:
                raise ValueError('返工说明未保存。')
            return True
        self.cached(phase+'/correct',apply)

    def run(self):
        from backend import native
        p=self.host.project(self.pid)
        mode=self.cached('mode',lambda:self.api('/api/workbench/media/settings')['effective_mode'])
        episodes=[e['id'] for e in p['episodes']]
        if not episodes: raise ValueError('项目没有可制作的集。')
        for eid in episodes:
            eid=self.host.safe_id(eid)
            pre=self.api(self.media+'/videos?episode_id='+eid+'&compact=true')['preflight']
            self.assets(mode,dict.fromkeys(r['asset_id'] for r in pre['missing'] if r.get('asset_id')))
            pre=self.api(self.media+'/videos?episode_id='+eid+'&compact=true')['preflight']
            if pre['missing']: raise ValueError(eid+' '+pre['missing'][0]['message'])
            board=p['storyboards'][eid]
            payload=native.storyboard_payload(p,eid)
            turns={t['turn_ref']:t for t in payload['required_dialogue']}
            for i,row in enumerate(board['technical']['segments'],1):
                sid=self.host.safe_id(row.get('segment_id') or f'SEG{i:04}')
                try:
                    self.segment(eid,sid,row.get('segment',row),turns,payload.get('visual_binding_directory',[]),mode)
                except ValueError as exc:
                    raise ValueError(f'第 {int(eid[2:])} 集第 {int(sid[3:])} 段：{exc}') from exc
        check_media_selection(review_holds(self.host.connect,self.pid),
                              lambda eid:self.api(self.media+'/videos?episode_id='+eid+'&compact=true'))
        export=self.post('export','/exports/approved',{'expected_provider_mode':mode,'compact_result':True})
        if export['skipped'] or not (export['jobs'] or export['ready_job_ids']):
            raise ValueError('还有集未通过导出核对。')
        request_id='production:'+self.rid+':'+hashlib.sha256(b'export').hexdigest()[:24]
        export=self.api(self.media+'/exports/approved/local','POST',{'request_id':request_id})
        if export['request_id']!=request_id:
            raise ValueError('本项目还有另一批成片正在导出。')
        token=self.host.safe_id(export['id'])
        for _ in range(7200):
            export=self.api(self.media+'/exports/approved/local/'+token)
            if export['state']=='READY': break
            if export['state'] not in ('RUNNING','QUEUED'): raise ValueError('导出停止。'+str(export.get('error') or ''))
            time.sleep(2)
        if export['state']!='READY' or sorted(x['episode_id'] for x in export['files'])!=sorted(episodes):
            raise ValueError('全剧导出文件尚未齐全。')
        product='离线样片' if mode=='fixture' else '成片'
        return f"全剧 {len(episodes)} 集{product}做好了，已经逐段核对。保存位置是 {export['directory']}。"
