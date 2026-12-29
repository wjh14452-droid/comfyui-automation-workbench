"""Optional character voice references; never substitute missing uploaded audio."""
import base64
import copy
import hashlib
import json
import re
from pathlib import Path
import subprocess
import time
import uuid

from . import assets
from .maintenance import require_writable
from .store import FlowError

MAX_BYTES = 15 * 1024 * 1024
MAX_SEGMENT_REFERENCES = 3
MAX_SEGMENT_REFERENCE_SECONDS = 15

STAGE_LABELS = {'unknown': '年龄未明确', 'infant': '婴幼儿', 'child': '儿童', 'teen': '青少年', 'adult': '成年', 'elder': '老年'}

def definition(asset):
    value = asset.get('definition') or {}
    if isinstance(value, str):
        try: value = json.loads(value)
        except ValueError: value = {}
    return value if isinstance(value, dict) else {}

def stage_of(asset):
    d = definition(asset); form = d.get('age_form_reference') or {}
    own_age = d.get('visual_stage') if d.get('identity_reference_mode') == 'own_age_form' else None
    if own_age in (None,'') and d.get('identity_reference_mode') == 'own_age_form':own_age=d.get('visual_age')
    if own_age == 0: own_age = '0'
    values = (form.get('visual_form') if isinstance(form,dict) else None, own_age, d.get('visual_form'),
              d.get('age_group'), d.get('age_stage'), d.get('age'), asset.get('age_group'), asset.get('age'))
    for value in values:
        stage = _age_stage(value)
        if stage != 'unknown':return stage
    return 'unknown'

def _age_stage(value):
    if not isinstance(value, (str, int)): return 'unknown'
    v = str(value).strip().lower()
    for stage, aliases in {'infant': ('infant','baby','婴儿','婴幼儿'), 'child': ('child','儿童','童年','少年','幼年'), 'teen': ('teen','teenager','adolescent','青少年','青春期'), 'adult': ('adult','成年','成人','青年','中年'), 'elder': ('elder','elderly','老年','老人')}.items():
        if v in aliases: return stage
    years = re.fullmatch(r'(\d{1,3})\s*(?:岁|歲|years? old|years?|yo)?', v)
    if years:
        n = int(years[1]); return 'infant' if n < 3 else 'child' if n < 13 else 'teen' if n < 18 else 'adult' if n < 60 else 'elder'
    return 'unknown'

def stage_catalog(p, speaker):
    catalog = assets.catalog(p); member = None
    from storyboard_group_visual_refs import directory
    from storyboard_v4_wire import digest
    for group in directory(list(catalog.values())):
        for m in group['members']:
            if 'MEM_' + digest([group['character_id'], m['member_key']])[:20] == speaker: member = m
    stages = ({stage_of({'definition': member})} if member is not None else
              {stage_of(a) for a in catalog.values() if a.get('asset_type') == 'LOOK' and a.get('parent_asset_id') == speaker})
    # Even when the catalog has no typed age, the user can explicitly assign
    # an age stage. Inference at playback remains source-bound and conservative.
    return [{'stage_id': k, 'label': STAGE_LABELS[k], 'source_known': k in stages} for k in STAGE_LABELS]

def line_voice(p, line, binding=None):
    catalog = assets.catalog(p); speaker = line.get('speaker_ref')
    member = {}; bound_member = None
    if str(speaker).startswith('MEM_'):
        from storyboard_group_visual_refs import directory
        from storyboard_v4_wire import digest
        for group in directory(list(catalog.values())):
            for candidate in group['members']:
                if 'MEM_' + digest([group['character_id'], candidate['member_key']])[:20] == speaker:
                    if not member: member = candidate
                    if binding and binding.get('person_ref') == speaker and binding.get('look_ref') == group['look_id']:
                        bound_member = candidate
    info = line.get('voice_identity') or {}
    info = info if isinstance(info, dict) and info.get('evidence') in ('source', 'api') else {}
    stage = stage_of({'definition': {'age_group': info.get('age_group')}})
    # Compact saved model receipts carry an issued evidence reference.  Older
    # receipts have neither field and continue through conservative fallback.
    if line.get('voice_stage') in STAGE_LABELS and line.get('voice_stage') != 'unknown' and line.get('voice_evidence_ref'):
        stage = line['voice_stage']
    if stage == 'unknown' and bound_member: stage = stage_of({'definition': bound_member})
    # Shared group LOOK describes a composite image, not any member's age.
    look = catalog.get(binding.get('look_ref')) if binding and binding.get('person_ref') == speaker and not str(speaker).startswith('MEM_') else None
    if stage == 'unknown' and look: stage = stage_of(look)
    character = catalog.get(speaker, {})
    if stage == 'unknown' and character: stage = stage_of(character)
    genders = {'男':'male','男性':'male','男孩':'male','male':'male','女':'female','女性':'female','女孩':'female','female':'female'}
    # A known identity takes priority over a model's conflicting guess on a shot.
    gender = next((genders[str(v).strip().lower()] for v in
                   (definition(character).get('gender'),character.get('gender'),(bound_member or member).get('gender'),
                    line.get('voice_gender') if line.get('voice_evidence_ref') else None,info.get('gender'))
                   if str(v).strip().lower() in genders),'unknown')
    identity_stage = stage_of({'definition':bound_member or member}) if member else stage_of(character)
    if identity_stage != 'unknown' and (not look or stage_of(look) in ('unknown',identity_stage)):
        stage = identity_stage
    return {'speaker_ref': speaker, 'stage_id': stage, 'gender': gender,
            'evidence_ref': line.get('voice_evidence_ref') or ''}


def speakers(p, *, voice_cast=None):
    from storyboard_group_visual_refs import directory
    from storyboard_v4_wire import digest
    catalog = assets.catalog(p)
    groups = directory(list(catalog.values()))
    owners = {g['character_id'] for g in groups}
    result = {a['asset_id']: a.get('name', a['asset_id']) for a in catalog.values()
              if a.get('asset_type') == 'CHARACTER' and a['asset_id'] not in owners
              and definition(a).get('crowd_reference') is not True}
    for group in groups:
        for member in group['members']:
            linked=member.get('character_ref')
            if (p.get('speaker_resolution_policy')=='scene_scoped_v1' and isinstance(linked,str)
                    and linked in result and linked!=group['character_id']):continue
            result['MEM_' + digest([group['character_id'], member['member_key']])[:20]] = member['source_labels'][0]
    # Source voices with no CHARACTER (for example narration) use the same
    # stable SPK key as storyboard_v4_wire; names are never invented.
    from . import native
    try: shared=native.storyboard_batch(p)
    except (KeyError,ValueError,TypeError): shared=None
    for episode in p.get('episodes', []):
        try:
            request = native.storyboard_request(p, episode['id'],shared=shared,payload_only=True)
            payload = request['payload']
            for turn in payload.get('required_dialogue', []):
                ref, name = turn.get('speaker_ref'), turn.get('speaker')
                if ref and name: result.setdefault(ref, name)
            if voice_cast is not None:
                from . import visual_style
                from .speaker_voice_gender import collect_cast
                board = p.get('storyboards',{}).get(episode['id'])
                if visual_style.storyboard_current(p, episode['id'], board):
                    collect_cast(voice_cast, board, payload, catalog)
        except (KeyError, ValueError, TypeError):
            continue
    return result


def bindable_speakers(p):
    """An individually identified character can own a recording, at any role tier."""
    result={}
    for aid,asset in assets.catalog(p).items():
        if asset.get('asset_type')!='CHARACTER':continue
        d=definition(asset)
        if d.get('crowd_reference') is True or d.get('entity_kind')=='FIXED_GROUP' or d.get('fixed_group') or d.get('group_visual_policy'):continue
        result[aid]=asset.get('name') or aid
    return result


def binding_owner(p,speaker,eligible=None):
    """A linked member may reuse the important person's explicitly bound voice."""
    eligible=eligible if eligible is not None else bindable_speakers(p)
    if speaker in eligible:return speaker
    if not isinstance(speaker,str) or not speaker.startswith('MEM_'):return None
    from storyboard_group_visual_refs import directory
    from storyboard_v4_wire import digest
    for group in directory(list(assets.catalog(p).values())):
        for member in group['members']:
            if 'MEM_'+digest([group['character_id'],member['member_key']])[:20] != speaker:continue
            ref=member.get('character_ref')
            return ref if isinstance(ref,str) and ref in eligible else None
    return None


def visible_source_speaker(line, bindings, catalog):
    """Restore a historical temporary ID only when the locked shot proves it."""
    from .chibi_identity import is_chibi
    from storyboard_actor_binding import _names
    speaker = line.get('speaker_ref')
    if (not isinstance(speaker, str) or not speaker.startswith('SPK_') or speaker.startswith('SPK_MEDIA_')
            or line.get('ambiguous_visual') or line.get('speaker_choice') is not None
            or line.get('delivery') in ('off_screen', 'offscreen', 'visual_only', 'visual_and_audio')):
        return speaker
    candidate = line.get('voice_evidence_ref')
    person = catalog.get(candidate) or {}
    source_name = line.get('speaker')
    if person.get('asset_type') != 'CHARACTER' or not source_name:
        return speaker
    visible_people = {binding.get('person_ref') for binding in bindings if binding}
    eligible_names = {ref for ref in visible_people if catalog.get(ref, {}).get('asset_type') == 'CHARACTER'
                      and source_name in _names(catalog[ref])}
    if eligible_names == {candidate}:
        return candidate
    if is_chibi(person) and candidate in visible_people and not eligible_names:
        parent = definition(person).get('source_character_ref')
        if parent and source_name in _names(catalog.get(parent, {})):
            related = {ref for ref in visible_people if is_chibi(catalog.get(ref))
                       and definition(catalog[ref]).get('source_character_ref') == parent}
            if related == {candidate}:
                return candidate
    return speaker


def inspect_audio(path):
    # Technical media validation only; no speech recognition or content review.
    from .media_providers import tools
    _, probe = tools()
    result = subprocess.run([str(probe), '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path)],
                            capture_output=True, timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        facts = json.loads(result.stdout)
        duration = float(facts['format']['duration'])
        if result.returncode or not any(s.get('codec_type') == 'audio' for s in facts['streams']): raise ValueError()
        if not 2 <= duration <= 15: raise ValueError()
    except (KeyError, ValueError, TypeError):
        raise FlowError('AUDIO_FILE_INVALID', '请选择可播放的2～15秒 WAV 或 MP3 参考音频。', 422)
    return duration


class CharacterAudio:
    def __init__(self, media):
        self.media = media
        self.store = media.store

    def _bindings(self, pid):
        return self.media._project_media(pid).get('character_audio', {})

    @staticmethod
    def _identity_record(media, speaker):
        identities = media.get('character_audio_by_identity', {})
        if speaker in identities:
            return identities[speaker], []
        previous = media.get('character_audio', {}).get(speaker)
        stages = media.get('character_audio_stages', {}).get(speaker, {})
        unique = {}
        for label, row in [('原角色录音', previous), *((STAGE_LABELS.get(key, key), rec)
                                                       for key, rec in stages.items())]:
            if isinstance(row, dict):
                unique.setdefault(row.get('sha256') or row['id'], {**row, 'label': label})
        records = list(unique.values())
        if len(records) == 1:
            return records[0], []
        return None, records

    def listing(self, pid):
        scoped=hasattr(self.store,'read_context') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.read_context() if scoped else self.store.lock):
            if scoped:
                db=self.store.connection
                row=db.execute('SELECT document FROM projects WHERE id=?',(pid,)).fetchone()
                if row:self.store.state['projects'][pid]=json.loads(row['document'])
                path='$.media.projects.'+json.dumps(pid,ensure_ascii=False)
                row=db.execute("SELECT json_extract(value,?) FROM meta WHERE key='workbench'",(path,)).fetchone()
                pm=json.loads(row[0]) if row and row[0] else {'assets':{}}
                self.store.state['workbench']={'media':{'projects':{pid:pm},'requests':{}}}
            p = self.store.project(pid)
            pm = self.media._project_media(pid)
            from .video_voice_profiles import ACCENT_LABELS, project_voice_accents
            accents = project_voice_accents(p)
            options = [{'id': key, 'label': label} for key, label in ACCENT_LABELS.items()]
            if p.get('source', {}).get('dialogue_language') == 'en':
                options = []
            rows = []
            for aid, name in bindable_speakers(p).items():
                record, choices = self._identity_record(pm, aid)
                rows.append({'speaker_ref': aid, 'name': name, 'accent': accents.get(aid,'reference'),
                             'audio': copy.deepcopy(record), 'audio_choices': copy.deepcopy(choices)})
            return {'project_id': pid, 'version': p['version'], 'characters': rows, 'accent_options': options}

    def save(self, pid, speaker, body):
        action = body.get('action', 'upload')
        if action == 'set_accent':
            return self._save_accent(pid, speaker, body)
        if action not in ('upload', 'remove', 'select', 'assign_legacy'): raise FlowError('AUDIO_ACTION_INVALID', '音频操作无效。', 422)
        raw = b''; suffix = ''
        if action == 'upload':
            suffix = Path(str(body.get('filename', ''))).suffix.lower()
            encoded = body.get('data_base64')
            if suffix not in ('.wav', '.mp3') or not isinstance(encoded, str) or len(encoded) > (MAX_BYTES + 2) // 3 * 4:
                raise FlowError('AUDIO_FILE_INVALID', '请选择不超过15MB的 WAV 或 MP3。', 422)
            try: raw = base64.b64decode(encoded, validate=True)
            except ValueError: raise FlowError('AUDIO_FILE_INVALID', '音频上传数据不完整。', 422)
            if not raw or len(raw) > MAX_BYTES: raise FlowError('AUDIO_FILE_INVALID', '音频文件为空或超过15MB。', 422)
            if not ((suffix == '.wav' and raw[:4] == b'RIFF' and raw[8:12] == b'WAVE') or
                    (suffix == '.mp3' and (raw[:3] == b'ID3' or (raw[0] == 255 and len(raw) > 1 and raw[1] & 224 == 224)))):
                raise FlowError('AUDIO_FILE_INVALID', '文件内容与音频格式不一致。', 422)
        checksum = hashlib.sha256(raw).hexdigest()
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.project_write(pid) if scoped else self.store.lock):
            require_writable(self.store.root); p = self.store.project(pid)
            if speaker not in bindable_speakers(p):
                raise FlowError('AUDIO_CHARACTER_INVALID', '请选择可独立发声的人物身份绑定参考音频。', 422)
            stage = body.get('stage_id')
            if action == 'select' and stage is not None:
                raise FlowError('AUDIO_ACTION_INVALID', '请直接为人物选择录音。', 422)
            if stage is not None and stage not in {x['stage_id'] for x in stage_catalog(p, speaker)}:
                raise FlowError('AUDIO_STAGE_INVALID', '请选择人物已有的年龄阶段。', 422)
            identity = {k: v for k, v in body.items() if k != 'data_base64'}
            identity.update(speaker_ref=speaker, sha256=checksum)
            key, digest, old = self.media._identity(pid, identity, 'character_audio')
            if old: return {'project': self.media.engine._detail_from_db(p) if scoped else self.media.engine._detail(p), 'replayed': True}
            if action == 'assign_legacy' and (stage is None or not self._bindings(pid).get(speaker)):
                raise FlowError('AUDIO_LEGACY_INVALID', '没有可指定的历史音频或年龄阶段。', 422)
            if action == 'assign_legacy' and self.media._project_media(pid).get('character_audio_stages', {}).get(speaker, {}).get(stage):
                raise FlowError('AUDIO_STAGE_OCCUPIED', '该年龄阶段已有音频，请先移除后再指定历史音频。', 422)
            self.store.expected(p, body)
            record = None
            if action == 'select':
                _, choices = self._identity_record(self.media._project_media(pid), speaker)
                record = next((row for row in choices if row['id'] == body.get('audio_id')), None)
                if not record:
                    raise FlowError('AUDIO_CHOICE_NOT_FOUND', '该人物的待选录音已变化，请刷新后重选。', 409)
                self.media._file(record['relative_path'], record['sha256'])
                record = {k: v for k, v in record.items() if k not in ('stage_id', 'label')}
            if action == 'upload':
                relative = 'media/audio/' + pid + '/' + uuid.uuid4().hex + suffix
                path = self.store.root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
                try: duration = inspect_audio(path)
                except Exception:
                    path.unlink(missing_ok=True)
                    raise
                record = {'id': 'AUD_' + uuid.uuid4().hex, 'speaker_ref': speaker,
                          'filename': Path(str(body['filename'])).name, 'relative_path': relative,
                          'url': self.media._url(relative), 'sha256': checksum, 'duration': duration,
                          'mime_type': 'audio/wav' if suffix == '.wav' else 'audio/mpeg', 'created_at': time.time()}
            if action == 'assign_legacy': record = copy.deepcopy(self._bindings(pid)[speaker])
            if record is not None and stage is not None: record['stage_id'] = stage
            self.store.checkpoint(p, 'character_audio:' + action)
            # Historical files remain available to frozen tasks; the active binding changes only here.
            if stage is None:
                self.media._project_media(pid, True).setdefault('character_audio_by_identity', {})[speaker] = record
            else:
                self.media._project_media(pid, True).setdefault('character_audio_stages', {}).setdefault(speaker, {})[stage] = record
                if action == 'assign_legacy': self.media._project_media(pid, True).setdefault('character_audio', {})[speaker] = None
            self.media._state(True)['requests'][key] = {'sha256': digest, 'audio': True}
            self.store.save()
            return {'project': self.media.engine._detail_from_db(p) if scoped else self.media.engine._detail(p), 'audio': copy.deepcopy(record), 'replayed': False}

    def _save_accent(self, pid, speaker, body):
        from .video_voice_profiles import ACCENT_LABELS, project_voice_accents
        accent = body.get('accent')
        if not isinstance(accent, str) or accent not in ACCENT_LABELS:
            raise FlowError('VOICE_ACCENT_INVALID', '请选择已有的口音选项。', 422)
        with self.store.project_write(pid):
            require_writable(self.store.root)
            p = self.store.project(pid)
            if p.get('source', {}).get('dialogue_language') == 'en':
                raise FlowError('VOICE_ACCENT_LANGUAGE', '角色口音选项用于中文对白。', 422)
            if speaker not in bindable_speakers(p):
                raise FlowError('AUDIO_CHARACTER_INVALID', '请选择一个独立人物来设置口音。', 422)
            key, digest, old = self.media._identity(pid, {**body,'speaker_ref':speaker}, 'character_accent')
            if not old:
                self.store.expected(p, body)
                if project_voice_accents(p).get(speaker, 'reference') != accent:
                    self.store.checkpoint(p, 'character_voice_accent')
                    p.setdefault('character_accents', {})[speaker] = accent
                self.media._state(True)['requests'][key] = {'sha256':digest,'accent':True}
                self.store.save()
            return {'version':p['version'], 'accent':project_voice_accents(p).get(speaker,'reference'), 'replayed':bool(old)}

    def references(self, p, dialogue, *, legacy=False):
        result = []
        issues = []
        candidates = []
        eligible = bindable_speakers(p)
        pm = self.media._project_media(p['id'])
        keys = dict.fromkeys((d.get('speaker_ref'), d.get('_voice_stage', 'unknown') if legacy else None)
                             for d in dialogue if d.get('text') and d.get('delivery') != 'visual_only')
        for speaker, stage in keys:
            owner=binding_owner(p,speaker,eligible)
            if owner is None:continue
            if legacy:
                record = pm.get('character_audio_stages', {}).get(owner, {}).get(stage)
                if not record and self._bindings(p['id']).get(owner):
                    issues.append({'code': 'AUDIO_LEGACY_STAGE_REQUIRED', 'message': '历史任务的参考录音缺少年龄阶段。', 'speaker_ref': speaker})
            else:
                record, choices = self._identity_record(pm, owner)
                if choices:
                    issues.append({'code': 'AUDIO_CHOICE_REQUIRED', 'message': '该角色有多份录音，请在角色声音中选定一份。', 'speaker_ref': owner})
            if record:
                candidates.append((speaker, owner, record))
        if not legacy:
            candidates = self._prioritize_refs(p, candidates)
        for speaker, owner, record in candidates:
            if record.get('speaker_ref') not in (None,owner):
                issues.append({'code':'AUDIO_OWNER_MISMATCH','speaker_ref':speaker,
                               'message':'录音记录的所属人物与绑定人物不同，已保留原记录。'})
                continue
            try: self.media._file(record['relative_path'], record['sha256'])
            except FlowError:
                issues.append({'code': 'BOUND_AUDIO_UNAVAILABLE', 'message': '已绑定的角色音频不可用，请重新上传；未改用模型声音。', 'speaker_ref': speaker})
                continue
            record=copy.deepcopy(record)
            if not legacy:
                record.pop('label', None)
                record.pop('stage_id', None)
            record['speaker_ref']=speaker
            result.append(record)
        if legacy and (len(result) > MAX_SEGMENT_REFERENCES or
                       sum(r['duration'] for r in result) > MAX_SEGMENT_REFERENCE_SECONDS):
            issues.append({'code': 'AUDIO_REFERENCE_LIMIT', 'message': '本段已绑定音频超过3条或总计15秒，请调整分段或参考音频；未丢弃声音绑定。'})
        return result, issues

    @staticmethod
    def _prioritize_refs(p, candidates):
        if (len(candidates) <= MAX_SEGMENT_REFERENCES and
                sum(record['duration'] for _, _, record in candidates) <= MAX_SEGMENT_REFERENCE_SECONDS):
            return candidates

        catalog = assets.catalog(p)
        def role(owner):
            asset = catalog.get(owner, {})
            d = definition(asset)
            if (d.get('lead_role') or asset.get('lead_role')) in ('male_lead', 'female_lead'):
                return 0
            return 1 if (d.get('role_tier') or asset.get('role_tier')) == 'LEAD' else 2

        # Stable ordering keeps audio numbers reproducible. Give one speaking
        # supporting character the remaining slot when the references overflow.
        selected = set()
        seconds_left = MAX_SEGMENT_REFERENCE_SECONDS
        supporting_selected = False
        for index in sorted(range(len(candidates)), key=lambda i: role(candidates[i][1])):
            if len(selected) >= MAX_SEGMENT_REFERENCES:
                break
            _, owner, record = candidates[index]
            supporting = role(owner) == 2
            if record['duration'] > seconds_left or (supporting and supporting_selected):
                continue
            selected.add(index)
            seconds_left -= record['duration']
            supporting_selected |= supporting
        return [candidate for index, candidate in enumerate(candidates) if index in selected]
