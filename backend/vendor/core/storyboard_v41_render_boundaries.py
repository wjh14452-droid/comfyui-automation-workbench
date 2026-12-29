"""Pure source-speech facts for R41 rendering, never a receipt or permission.

The caller first rebuilds the exact native parent/child normalization. This
helper checks the resulting character spans and adds no audible words, image
selection, voice upload, timing, translation or story design.
"""
from copy import deepcopy
import hashlib
import json

REVISION = 'R41_FIELD_ROLES_DETERMINISTIC_APPEARANCE_V1'
KEY = 'r41_source_speech_render_facts'


def _sha(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def build(segment, *, required_dialogue, speakers, assets):
    """Map exact native line spans to clip/shot boundaries and stable owners.

    S numbers deliberately do not appear in the frozen master: they belong to
    each target video's actual vocal-event order, not the whole episode.
    """
    meta = segment['end_state']['_storyboard_v4']
    if meta.get('rules_revision') != REVISION:
        raise ValueError('R41 source speech facts require the exact new normalization')
    caller = meta.get('caller_metadata') or {}
    source = caller.get('source_line_bindings') or {}
    bindings = source.get('line_bindings')
    if (source.get('segment_index') != meta.get('segment_index') or not isinstance(bindings, list)
            or not isinstance(required_dialogue, list) or not isinstance(speakers, dict)):
        raise ValueError('Native source speech line mapping required')
    actual = [(si, li, line) for si, shot in enumerate(segment['shots'])
              for li, line in enumerate(shot.get('dialogue') or [])]
    if len(actual) != len(bindings):
        raise ValueError('Native source speech mapping count differs from actual dialogue')
    checked = []
    for (si, li, line), binding in zip(actual, bindings):
        if (binding.get('shot_index') != si or binding.get('line_index') != li
                or binding.get('raw_text_sha256') != _sha(line['text'])
                or binding.get('source_paragraph_id') != line.get('source_paragraph_id')
                or binding.get('speaker_ref') != line.get('speaker_ref')
                or binding.get('voice_mode') != line.get('voice_mode')):
            raise ValueError('Native source speech mapping differs from actual line')
        pieces = binding.get('source_pieces')
        if not isinstance(pieces, list) or not pieces:
            raise ValueError('Every audible line requires original character spans')
        for piece in pieces:
            turn = piece.get('source_turn')
            if type(turn) is not int or not 0 <= turn < len(required_dialogue):
                raise ValueError('Unknown original source speech turn')
            required = required_dialogue[turn]
            lo, hi = piece.get('utterance_start'), piece.get('utterance_end')
            a, b = piece.get('line_start'), piece.get('line_end')
            text = required.get('text')
            if (not isinstance(text, str) or type(lo) is not int or type(hi) is not int
                    or type(a) is not int or type(b) is not int
                    or not 0 <= lo < hi <= len(text) or not 0 <= a < b <= len(line['text'])
                    or required.get('source_paragraph_id') != piece.get('paragraph_id')
                    or required.get('speaker_ref') != piece.get('expected_speaker_ref')
                    or line.get('speaker_ref') != piece.get('actual_speaker_ref')
                    or text[lo:hi] != line['text'][a:b]):
                raise ValueError('Original speech character binding changed')
        checked.append({'shot_index': si, 'line_index': li, 'pieces': deepcopy(pieces)})

    rows = []
    for index, row in enumerate(checked):
        first, last = row['pieces'][0], row['pieces'][-1]
        previous = checked[index - 1] if index else None
        following = checked[index + 1] if index + 1 < len(checked) else None
        same_before = bool(previous and previous['pieces'][-1]['source_turn'] == first['source_turn'])
        same_after = bool(following and following['pieces'][0]['source_turn'] == last['source_turn'])
        rows.append({'shot_index': row['shot_index'], 'line_index': row['line_index'],
            'from_previous_clip': first['utterance_start'] > 0 and not same_before,
            'to_next_clip': last['utterance_end'] < len(required_dialogue[last['source_turn']]['text']) and not same_after,
            'across_cut_before': same_before and previous['shot_index'] != row['shot_index'],
            'across_cut_after': same_after and following['shot_index'] != row['shot_index']})

    # Source identity is stable across clips; no invented age/sex/pitch/accent,
    # no fixed cross-clip S number, and no implied <Audio N> asset.
    master = []
    for ref, speaker in sorted(speakers.items()):
        if not isinstance(speaker, dict) or not isinstance(speaker.get('name'), str):
            raise ValueError('Frozen source speaker identity required')
        owner = speaker.get('character_id', speaker.get('speaker_asset_id'))
        asset = assets.get(owner, {})
        definition = asset.get('definition') or {}
        if isinstance(definition, str):
            definition = json.loads(definition)
        descriptions = {key: definition[key] for key in ('voice_description', 'voice_style')
                        if isinstance(definition, dict) and isinstance(definition.get(key), str)
                        and definition[key].strip()}
        master.append({'speaker_ref': ref, 'source_name': speaker['name'], 'character_id': owner,
                       'source_voice_descriptions': descriptions})
    result = {'rules_revision': REVISION, 'source_ledger_sha256': caller.get('speech_ledger_sha256'),
              'required_dialogue_sha256': _sha(required_dialogue), 'lines': rows, 'voice_master': master}
    result['facts_sha256'] = _sha(result)
    return result


def line_note(facts, shot_index, line_index):
    matches = [row for row in facts['lines']
               if row['shot_index'] == shot_index and row['line_index'] == line_index]
    if len(matches) != 1:
        raise ValueError('Exact R41 audible line boundary mapping required')
    row = matches[0]
    before, after = [], []
    if row['from_previous_clip']:
        before.append('This clip begins with the exact continuation of an utterance from the preceding clip; do not repeat its earlier words or add an opening phrase.')
    if row['across_cut_before']:
        before.append('<scenetrans> The same utterance carries over from the previous shot; keep the supplied timing and pauses.')
    if row['across_cut_after']:
        after.append('<scenetrans> The same utterance continues into the following shot; keep the supplied timing and pauses.')
    if row['to_next_clip']:
        after.append('<cutoff> Speech is truncated at the end of this target clip and continues in the next clip. End on exactly the supplied spoken text; do not complete the sentence, repeat words, or add filler.')
    return ' '.join(before), ' '.join(after)
