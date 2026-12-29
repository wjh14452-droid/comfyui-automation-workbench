"""Restore exact dialogue from the confirmed source without rekeying old turns."""
import copy
import re

# Only explicitly configured corrections are eligible.
PROJECT_ID = None
SOURCE = {}
FULL_RERUN_SOURCE = {}
TRAILING_DIRECTION = {}
SILENT_REFS = {}
CHANGED = {}
SEGMENT_ID = re.compile(r'SEG([0-9]{4})\Z')
START_DIRECTION = re.compile(r'^(?:\s*[（(][^()（）\r\n]+[）)])+\s*')


def source_fingerprint(project, episode_id):
    from .native import digest
    if project.get('id') != PROJECT_ID or episode_id not in SOURCE:
        raise ValueError('该项目或集数没有已核对的对白回补范围。')
    episode = next(row for row in project['episodes'] if row['id'] == episode_id)
    actual = digest(episode['text'])
    if episode_id in FULL_RERUN_SOURCE and FULL_RERUN_SOURCE[episode_id] != actual:
        raise ValueError('制作稿已变化，请重新核对对白。')
    return actual


def active(project, episode_id):
    marker = project.get('dialogue_supplements', {}).get(episode_id)
    if marker is None:
        return False
    if episode_id in FULL_RERUN_SOURCE:
        if marker != FULL_RERUN_SOURCE[episode_id]:
            return False
        try:
            return marker == source_fingerprint(project, episode_id)
        except (ValueError, StopIteration):
            return False
    return marker == source_fingerprint(project, episode_id)


def unaffected_video(job, episode_id):
    if job.get('kind') != 'media_video' or not isinstance(job.get('episode_id'), str):
        return False
    if job['episode_id'] != episode_id:
        return True
    segment_id = job.get('segment_id')
    match = SEGMENT_ID.fullmatch(segment_id) if isinstance(segment_id, str) else None
    return bool(episode_id in CHANGED and match and int(match[1]) > 0
                and int(match[1]) not in CHANGED[episode_id])


def apply(project, episode_id, payload):
    if not active(project, episode_id):
        return
    from .native import digest
    from .dialogue_boundaries import prepare
    manifest = SOURCE[episode_id]
    units = payload['source_units']
    paragraphs = {unit['paragraph_id']: index for index, unit in enumerate(units)}
    original = payload['required_dialogue']
    registered = {row['asset_id'] for row in project['assets'] if row['asset_type'] == 'CHARACTER'}
    supplements = []
    for unit in units:
        paragraph = unit['paragraph_id']
        if paragraph not in manifest:
            continue
        label, speaker_ref, direction = manifest[paragraph]
        offscreen = speaker_ref == 'CHR_POOL_GUEST_A'
        cue = label + ('（OS）' if offscreen else '')
        prefix = re.match(re.escape(cue) + r'\s*[：:]\s*', unit['text'].strip())
        if not prefix or unit.get('kind') != 'dialogue' or speaker_ref not in registered:
            raise ValueError('制作稿对白或身份与已核对记录不符：' + paragraph)
        if any(row['source_paragraph_id'] == paragraph for row in original):
            raise ValueError('回补段落已经有发行的对白记录：' + paragraph)
        body = START_DIRECTION.sub('', unit['text'].strip()[prefix.end():]).strip()
        trailing = TRAILING_DIRECTION.get((episode_id, paragraph))
        if trailing:
            if not body.endswith(trailing):
                raise ValueError('制作稿尾括注与已核对记录不符：' + paragraph)
            body = body.removesuffix(trailing).rstrip()
        parts = body.split(direction) if direction else [body]
        if direction and len(parts) != 2:
            raise ValueError('制作稿括注与已核对记录不符：' + paragraph)
        for part in parts:
            words = part.strip()
            if not words or re.search(r'[\u3400-\u9fff]', words):
                raise ValueError('回补对白含有未核对的动作说明：' + paragraph)
            row = {
                'source_paragraph_id': paragraph, 'speaker': label, 'speaker_ref': speaker_ref,
                'text': words, 'voice_mode': 'internal' if offscreen else 'spoken',
                'turn_ref': 'TURN_' + digest([project['id'], episode_id, paragraph, speaker_ref, words])[:24],
                'source_turn_index': len(original) + len(supplements) + 1,
                'char_length': len(words), 'offset_unit': 'UNICODE_CODEPOINT_IN_THIS_EXACT_TEXT',
                'whole_part': {'part_start': 0, 'part_end': len(words)}, 'allowed_delivery': ['source', 'off_screen'],
            }
            if offscreen:
                row['ambiguous_os'] = True
            supplements.append(row)
    if {row['source_paragraph_id'] for row in supplements} != manifest.keys():
        raise ValueError('未找到全部已核对的回补段落。')
    prepare({'required_dialogue': supplements})
    payload['required_dialogue'] = sorted(original + supplements, key=lambda row: paragraphs[row['source_paragraph_id']])
    if episode_id in SILENT_REFS:
        silent = [row for row in original if row['turn_ref'] in SILENT_REFS[episode_id]]
        if (len(silent) != 1 or silent[0]['source_paragraph_id'] != 'P000018'
                or silent[0]['speaker_ref'] != 'CHR_PETE' or silent[0]['text'] != 'Wait one minute.'
                or units[paragraphs['P000018']]['text'].strip() != '皮特：（无声）Wait one minute.'):
            raise ValueError('制作稿无声表演与已核对记录不符。')
        payload['required_dialogue'] = [row for row in payload['required_dialogue']
                                        if row['turn_ref'] not in SILENT_REFS[episode_id]]
    if 'speaker_roster' in payload:
        prior = {row['speaker_ref'] for row in payload['speaker_roster']}
        for label, speaker_ref, _ in manifest.values():
            if speaker_ref not in prior:
                payload['speaker_roster'].append({'speaker_ref': speaker_ref, 'name': label, 'character_id': speaker_ref})
                prior.add(speaker_ref)


def schema_with_turns(response_format, payload):
    result = copy.deepcopy(response_format)
    turns = payload['required_dialogue']
    turn_refs = [turn['turn_ref'] for turn in turns]
    max_length = max(turn['char_length'] for turn in turns)

    def walk(node):
        if isinstance(node, dict):
            props = node.get('properties', {})
            if 'turn_ref' in props and 'part_start' in props and 'part_end' in props:
                if 'enum' in props['turn_ref']:
                    props['turn_ref']['enum'] = turn_refs
                for key in ('part_start', 'part_end'):
                    if 'maximum' in props[key]:
                        props[key]['maximum'] = max(max_length, props[key]['maximum'])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(result)
    return result


def update_reference_snapshot(snapshot, payload):
    from storyboard_v47_turns import digest
    ledger = snapshot['turn_ledger']
    turns = copy.deepcopy(payload['required_dialogue'])
    ledger['turns'] = turns
    ledger['by_ref'] = {row['turn_ref']: copy.deepcopy(row) for row in turns}
    ledger['ledger_sha256'] = digest({key: value for key, value in ledger.items()
                                      if key not in ('ledger_sha256', 'by_ref')})
    for row in payload['speaker_roster']:
        snapshot['speakers'].setdefault(row['speaker_ref'], copy.deepcopy(row))


def validate_segment_scope(episode_id, old, new):
    if episode_id in FULL_RERUN_SOURCE:
        raise ValueError('本集对白回补需要重新生成整集分镜。')
    original = old['technical']['segments']
    revised = new['segments']
    if len(revised) != len(original) + (episode_id == 'EP015'):
        raise ValueError('本次回补的分镜段数与已核对的范围不符。')
    targets = CHANGED[episode_id]
    if any(row != revised[index] for index, row in enumerate(original) if index + 1 not in targets):
        raise ValueError('非回补分镜段发生变化，未保存。')
