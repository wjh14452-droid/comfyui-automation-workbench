"""English rendering names and source-owned language exceptions for video prompts."""
import re
from .dialogue_binding import owner as voice_owner, speaker_numbers
import unicodedata

from . import shot_text_literals

POLICY = 'R52_VIDEO_MODEL_LANGUAGE_V1'
OFF_CAMERA_SPEAKER = 'an off-camera speaker. Its voice delivers only its assigned dialogue.'
OFF_CAMERA_LISTENER = 'identified only as the addressee; this does not require the character to appear on screen.'
OFF_CAMERA_MENTION = 'an off-camera identity only, not an additional visible person or image reference. This definition authorizes no speech.'
_SHOT = re.compile(r'^\[Shot ([1-9]\d*)\](?:\s|$)', re.M)
_FIELD = re.compile(r'^(?:subject_definitions|summary|retention_analysis|detailed_description|overall_soundscape|non_diegetic_music):\s*$', re.M)
_SPEECH = re.compile(r'<d>\[(Chinese|English)\] (.*?)</d>', re.S)
# Only role names, never IDs. Unknown names keep their identity via a local ordinal.
_ROLES = {'瞭望哨':'the lookout', '传旨太监':'the imperial herald eunuch', '岛民们':'the islanders',
          '众人':'the group', '众人齐声':'the group', '旁白':'the narrator', '系统':'the system voice',
          '广播员':'the announcer', '新闻播报员':'the newsreader', '保安':'the security guard',
          '侍卫':'the palace guard', '护卫':'the guard', '警察':'the police officer'}


class PromptLanguageError(ValueError):
    def __init__(self, message, draft):
        super().__init__(message)
        self.draft = draft


def non_english_letter(value):
    """Find a non-Latin letter. Latin proper names, punctuation and timing tags are valid."""
    if value.isascii():return None
    return next((ch for ch in value if ch.isalpha() and not ch.isascii()
                 and 'LATIN' not in unicodedata.name(ch, '')), None)


def identity_labels(refs, names):
    labels = {}
    for number, ref in enumerate(refs, 1):
        name = names.get(ref) or ''
        if name and not non_english_letter(name) and name != ref:
            label = name
        else:
            role = re.sub(r'^EP\d+[\s_-]*', '', name, flags=re.I)
            label = _ROLES.get(role)
            if not label:
                collective = re.search(r'们|群体|人群|群像|全体|众人|众$', role)
                label = ('group ' if collective else 'character ') + str(number)
        labels[ref] = label
    duplicates = {name for name in labels.values() if list(labels.values()).count(name) > 1}
    return {ref: (label + f' (person {i})' if label in duplicates else label)
            for i, (ref, label) in enumerate(labels.items(), 1)}


def manual_labels(prompt, fields, wire):
    """Migrate only renderer-owned labels in saved manual copies before speech reassembly."""
    names = {row['person_ref']: row.get('name') for row in wire.get('person_directory', []) if row.get('person_ref')}
    for row in wire.get('speaker_directory', []):
        if row.get('speaker_ref') and not names.get(row['speaker_ref']):
            names[row['speaker_ref']] = row.get('name')
    refs = list(dict.fromkeys([*names, *(b['person_ref'] for b in wire.get('visual_binding_directory', []) if b.get('person_ref'))]))
    labels = identity_labels(refs, names)
    old_labels = {ref: (f'{names[ref]} (person {i})' if list(names.values()).count(names.get(ref)) > 1 else names.get(ref))
                  for i, ref in enumerate(refs, 1) if names.get(ref)}
    definitions = fields.get('subject_definitions', '')
    subjects = {line.partition(' is the source character ')[0]: line
                for line in fields.get('subject_definitions', '').splitlines() if ' is the source character ' in line}
    speakers = speaker_numbers(wire.get('dialogue', []))
    result = []
    for row in prompt.splitlines():
        if row == 'Project visual style: 真人摄影写实 / photorealistic live-action photography.':
            row = 'Project visual style: photorealistic live-action photography.'
        subject, sep, _ = row.partition(' is the source character ')
        current = subjects.get(subject) if sep else None
        if current and current.endswith(', ' + OFF_CAMERA_SPEAKER):
            # Old generated definitions used the same wording for a silent target and a person who speaks.
            for legacy in (OFF_CAMERA_LISTENER, OFF_CAMERA_MENTION):
                if row.endswith(', ' + legacy):
                    row = row[:-len(legacy)] + OFF_CAMERA_SPEAKER
                    break
        if sep and current and row != current:
            # Comparing the whole old and new definition prevents replacing independent manual directions.
            for identity, old in old_labels.items():
                if old and non_english_letter(old) and row.replace(sep + old + ',', sep + labels[identity] + ',', 1) == current:
                    row = current
                    break
        if current and row != current:
            raise ValueError('手工提示词改变了锁定的画外人物或受话人，请保留原绑定。')
        # Convert only a shared-image member label tied to the same issued Subject/Picture.
        # Source dialogue and exact physical lettering never go through this mapper.
        protected = re.split(r'(<d>.*?</d>|“[^”]*”|「[^」]*」|"[^"\n]*")', row)
        for ref, old in old_labels.items():
            if not non_english_letter(old):
                continue
            label = labels[ref]
            for i in range(0, len(protected), 2):
                def member(match):
                    candidate = match[1] + label + (match[2] or '')
                    return candidate if candidate in definitions else match[0]
                protected[i] = re.sub(r'(<Subject \d+> — )'+re.escape(old)+r'()(?=[.,:\s]|$)', member, protected[i])
                protected[i] = re.sub(r'(<Subject \d+> is )'+re.escape(old)+r'( in <Picture \d+>\.)', member, protected[i])
        row = ''.join(protected)
        for i, ref in enumerate(speakers, 1):
            name = old_labels.get(ref)
            if name and non_english_letter(name):
                pat = r'^((?:At [\d.:–-]+, )?)'+re.escape(name)+r'(?= \(S'+str(i)+r'\) (?:says\b|is heard\b|stays audible\b))'
                row = re.sub(pat, lambda m: m[1]+labels[ref], row, count=1)
        result.append(row)
    return '\n'.join(result)


def _shot_parts(prompt):
    markers = sorted([(m.start(), int(m[1])) for m in _SHOT.finditer(prompt)] +
                     [(m.start(), 0) for m in _FIELD.finditer(prompt)])
    position, shot = 0, 0
    for offset, new_shot in markers:
        yield shot, prompt[position:offset]
        position, shot = offset, new_shot
    yield shot, prompt[position:]


def validate_prompt(prompt, wire):
    """Check final shot order and speech verbatim; exempt only exact, shot-owned visual writing."""
    segment = wire.get('segment') or {}
    shots = segment.get('shots') or []
    authored = segment.get('video_prompt_fields') or {}
    if [int(shot[1]) for shot in _SHOT.finditer(prompt)] != list(range(1, len(shots) + 1)):
        raise ValueError('最终提示词的镜头编号、顺序或数量与锁定分镜不符。')
    directory = authored.get('shot_text_directory') or {}
    ledger = iter(wire.get('dialogue') or [])
    expected = []
    numbers = speaker_numbers(wire.get('dialogue') or [])
    visual_only = {}
    for n, shot in enumerate(shots, 1):
        for _ in shot.get('dialogue') or []:
            line = next(ledger, None)
            if line is None:
                raise ValueError('最终提示词缺少锁定对白记录。')
            if line.get('delivery') == 'visual_only':
                visual_only.setdefault(n, []).append(line['text'])
            else:
                lang = wire.get('dialogue_language')
                chinese = lang == 'zh' or (lang != 'en' and re.search(r'[\u3400-\u9fff]', line['text']))
                number = numbers.get(voice_owner(line))
                expected.append((n, number, 'Chinese' if chinese else 'English', line['text']))
    if next(ledger, None) is not None:
        raise ValueError('最终提示词存在没有镜头归属的锁定对白。')
    actual = []
    seen_shots = set()
    for n, part in _shot_parts(prompt):
        seen_shots.add(n)
        def speech(match):
            prefix = part[part.rfind('\n', 0, match.start()) + 1:match.start()]
            owners = re.findall(r'\(S([1-9]\d*)\)', prefix)
            if len(owners) != 1:
                raise ValueError('最终对白缺少唯一说话人声音标记。')
            actual.append((n, int(owners[0]), match[1], match[2]))
            return ''
        rest = _SPEECH.sub(speech, part)
        if re.search(r'<\s*/?\s*d\b', rest, re.I):
            raise ValueError('最终提示词包含未锁定或格式不完整的对白。')
        for row in directory.get(str(n), []):
            literal, carrier = row['text'], row['carrier']
            if carrier not in {c for c, _ in shot_text_literals.CARRIERS}:
                raise ValueError('画面原字缺少本镜有效的物理载体。')
            inline = '“'+literal+'” (visible only on the physical '+carrier+')'
            standalone = 'On the physical '+carrier+' only, display the exact original lettering “'+literal+'”.'
            if not any(token in rest for token in (inline, standalone)):
                raise PromptLanguageError(f'第 {n} 镜缺少已锁定的画面原字或其载体。', prompt)
            rest = rest.replace(inline, '').replace(standalone, '')
        for text in visual_only.get(n, ()):
            marker = 'Source-required in-scene device or recorded visual content, not spoken: '+text
            if marker not in rest:
                raise PromptLanguageError(f'第 {n} 镜缺少锁定的画面文字。', prompt)
            rest = rest.replace(marker, '')
        if non_english_letter(rest):
            line = next(line for line in rest.splitlines() if non_english_letter(line))
            where = f'第 {n} 镜' if n else '分段说明'
            raise PromptLanguageError(f'视频提示词{where}需要英文描述，请更新本段英文提示词。涉及内容：{line.strip()[:180]}', prompt)
    if (set(map(int, directory)) | set(visual_only)) - seen_shots:
        raise PromptLanguageError('已锁定的画面原字没有对应镜头。', prompt)
    if actual != expected:
        raise ValueError('最终提示词的锁定对白、语言、顺序或所属镜头与原稿不符。')


def verify_request(request):
    # Frozen requests already in the queue predate this contract. The resume
    # and polling paths continue to operate on their original request.
    assembly = request.get('prompt_assembly') or {}
    if 'model_language_policy' not in assembly:
        return
    import hashlib
    import json
    prompt = request['prompt']
    if (assembly['model_language_policy'] != POLICY or prompt != assembly.get('final_prompt')
            or hashlib.sha256(prompt.encode('utf-8')).hexdigest() != assembly.get('final_prompt_sha256')):
        raise ValueError('视频实际提交提示词与已核准版本不一致。')
    validate_prompt(prompt, json.loads(assembly['raw_prompt']))
