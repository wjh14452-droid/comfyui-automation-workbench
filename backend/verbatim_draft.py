"""Build a production draft from the source without a model-authored rewrite."""

import hashlib
import re

from .source_draft import lines

LEGACY_DRAFT_JOBS = frozenset(
    ('arrange', 'source_polish', 'dialogue_review', 'dialogue_repair', 'dialogue_translate')
)
_ANALYSIS = re.compile(r'【分析资料】|\[分析资料\]|分析资料')
_STORY = re.compile(r'【正式剧情】|\[正式剧情\]|正式剧情')


def current_original(source):
    """Undo only recorded automatic polishing when the unchanged result is verifiable."""
    text = source['text']
    receipt = source.get('source_polish') or {}
    records = receipt.get('records') or []
    if not records:
        return text
    by_id = {row['source_line_id']: row for row in records}
    if len(by_id) != len(records):
        raise ValueError('旧润色记录有重复行。请重新导入未润色的原稿。')
    restored = []
    for row in lines(text):
        edit = by_id.pop(row['id'], None)
        if edit and row['text'] != edit['replacement']:
            raise ValueError('旧润色记录与当前原稿不同。请重新导入未润色的原稿。')
        restored.append(edit['original'] if edit else row['text'])
    original = ''.join(restored)
    if by_id or hashlib.sha256(original.encode('utf-8')).hexdigest() != receipt.get('input_sha256'):
        raise ValueError('无法用旧记录完整恢复原对白。请重新导入未润色的原稿。')
    return original


_QUOTED_TURN = re.compile(
    r'^(?P<indent>[^\S\r\n]*)(?P<name>[\u3400-\u9fffA-Za-z·]{1,24}?)'
    r'(?P<verb>回答道|回答|答道|问道|说道|说|喊道|喊|问|答)'
    r'\s*[：:]?\s*(?P<open>[“「『"])(?P<words>.+?)(?P<close>[”」』"])(?P<tail>[^\r\n]*)$')
_QUOTES = {'“':'”', '「':'」', '『':'』', '"':'"'}

def _format_raw_turns(text):
    """Normalize only explicit quotations and unambiguous uppercase screenplay cues."""
    original = text.splitlines(keepends=True)
    result = []
    i = 0
    cue = re.compile(r'^[ \t]*([A-Z][A-Z\'’.-]*(?:[ \t]+[A-Z][A-Z\'’.-]*){0,2})[ \t]*$')
    reserved = {'INT', 'EXT', 'INT.', 'EXT.', 'FADE', 'CUT', 'CONTINUED', 'DAY', 'NIGHT', 'THE END'}
    while i < len(original):
        line = original[i]; body = line.rstrip('\r\n'); ending = line[len(body):]
        match = _QUOTED_TURN.fullmatch(body)
        if match and _QUOTES[match['open']] == match['close'] and not any(
                delimiter in match['words'] for delimiter in (match['open'], match['close'])):
            tail = match['tail']
            line = match['indent'] + match['name'] + '：' + match['words']
            if tail.strip():
                rest=tail.strip()
                # Another explicit speech turn is not a stage direction.
                if _QUOTED_TURN.fullmatch(rest):
                    rest=_format_raw_turns(rest).rstrip('\r\n')
                elif not re.match(r'^[\u3400-\u9fffA-Za-z·]{1,24}(?:（[^）]+）|\([^)]*\))?[：:]',rest):
                    rest='▲'+rest
                line += (ending or '\n') + rest
            line += ending
            result.append(line); i += 1; continue
        found = cue.fullmatch(body)
        if (found and found.group(1) not in reserved and not re.match(r'^(?:INT|EXT|FADE|CUT|DISSOLVE|SMASH|SUPER|TITLE|SCENE)(?:\b|\.)', found.group(1))
                and ending and i + 1 < len(original)):
            next_line = original[i+1]; speech = next_line.rstrip('\r\n'); end2 = next_line[len(speech):]
            # Explicit cue followed by a sentence, never a heading, cue or colon line.
            if (speech.strip() and re.search(r'[a-z]', speech) and re.search(r'[.!?]["”\']?\s*$', speech)
                    and not re.search(r'[:：]', speech) and not cue.fullmatch(speech)):
                result.append(found.group(1) + ': ' + speech.strip() + ending + end2)
                i += 2; continue
        result.append(line); i += 1
    return ''.join(result)

def prepare(source):
    """Separate explicit leading metadata; otherwise retain the entire received text."""
    from production_draft_format import validate_draft_result
    original = current_original(source)
    raw_lines = original.splitlines(keepends=True)
    first_content = next((i for i, line in enumerate(raw_lines) if line.strip()), None)
    analysis = ''
    body = original
    start = next((i for i, line in enumerate(raw_lines) if _STORY.fullmatch(line.strip())), None)
    if start is not None and first_content is not None and first_content <= start:
        if first_content == start or _ANALYSIS.fullmatch(raw_lines[first_content].strip()):
            analysis = ''.join(raw_lines[first_content + 1:start])
            body = ''.join(raw_lines[start + 1:])
    if source.get('source_kind', 'raw') == 'raw':
        body = _format_raw_turns(body)
    result = validate_draft_result({
        'production_text': body, 'analysis_materials': analysis, 'non_story_only': False,
    })
    return original, {**result, 'draft_text': result['production_text']}

_HAN = re.compile(r'[㐀-鿿]')
_LATIN = re.compile(r'[a-zA-ZÀ-ž]')


def bilingual_dialogue(text, projection_policy):
    """Detect Chinese and English dialogue without counting scene notes as speech."""
    from .native import structure
    from .dialogue_translation import _matches_target_script
    blocks=structure(text,projection_policy)['blocks']
    languages=set()
    for block in blocks:
        utterances=block.get('source_utterances') or ()
        if utterances:
            spoken=''.join(item.get('spoken_text','') for item in utterances)
            if _HAN.search(spoken) and not _LATIN.search(spoken):
                languages.add('zh')
            elif _LATIN.search(spoken) and _matches_target_script(spoken,'en'):
                languages.add('en')
        if {'zh','en'}<=languages:
            return True
    return False
