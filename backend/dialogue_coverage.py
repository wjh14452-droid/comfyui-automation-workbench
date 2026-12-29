"""Recover source-declared dialogue that did not enter the local speech ledger."""
from bisect import bisect_right
import re

from . import native
from .source_draft import lines

_TRANSITION_LABELS = {'闪回', '回忆', '闪黑', '梦境'}


def _syntax(policy):
    from production_source_projection import CURRENT_POLICY, grammar
    return grammar(policy or CURRENT_POLICY)


def utterance_ranges(text, policy):
    return sorted((block['start'] + turn['start'], block['start'] + turn['end'])
                  for block in native.structure(text, policy)['blocks']
                  for turn in block.get('source_utterances', []))


def recovery_spans(source, text, lineage, refs, ranges, policy, cue_names):
    """Compare technical offsets only. An action without a declared ref is never promoted."""
    if not refs:
        return []
    syntax = _syntax(policy)
    source_by_id = {row['id']: row['text'].rstrip('\r\n') for row in lines(source)}
    starts = [a for a, _ in ranges]
    recovered = []
    for row in lineage:
        sid = row['source_line_id']
        if sid not in refs:
            continue
        start, end = row['start'], row['end']
        raw = text[start:end].rstrip('\r\n')
        if not raw.strip() or raw not in source_by_id.get(sid, ''):
            continue
        end = start + len(raw)
        last = bisect_right(starts, start) - 1
        if ((last >= 0 and ranges[last][1] > start) or
                (last + 1 < len(starts) and starts[last + 1] < end)):
            continue
        if '\n' in raw or '\r' in raw:
            raise ValueError(f'已登记对白 {sid} 的来源跨越多个行段，无法安全恢复。')
        cues = {cue for _, cue in refs[sid] if cue}
        if len(cues) > 1:
            raise ValueError(f'已登记对白 {sid} 有多个说话人引用，无法安全恢复。')
        cue_id = next(iter(cues), sid)
        cue_text = source_by_id.get(cue_id, '')
        explicit = cue_text.lstrip(' \t▲△')
        prefix = syntax.PREFIX.match(explicit)
        try:
            cue = syntax.parse_label(prefix[1].strip()) if prefix else None
        except ValueError:
            cue = None
        same_line = cue_id == sid
        # A plain Chinese action before a colon can resemble a speaker label.
        # Require a known name or an explicit annotation for same-line cues.
        known = bool(cue and cue['name'] not in _TRANSITION_LABELS and
                     (not same_line or cue['name'] in cue_names or cue['voice_mode']))
        label = prefix[1].strip() if known else ''
        source_prefix = ''
        stripped = raw.lstrip(' \t▲△')
        if known and same_line and stripped.startswith(label):
            actual = syntax.PREFIX.match(stripped)
            if actual and actual[1].strip() == label:
                source_prefix = raw[:len(raw) - len(stripped) + actual.start(2)]
        recovered.append({'start': start, 'end': end, 'source_line_ids': [sid],
                          'speaker': cue['name'] if known else '',
                          'recovery': {'source_line_id': sid, 'speaker_line_id': cue_id,
                                       'speaker_context': cue_text, 'expected_label': label,
                                       'source_prefix': source_prefix}})
    return recovered


def render_recovered(row, response, policy, language):
    """Render only a model-specified exact partition of an already-declared line."""
    evidence = row['recovery']
    sid = evidence['source_line_id']
    def invalid(message):
        raise ValueError(f'已登记对白 {sid}：{message}')

    if not isinstance(response, dict) or set(response) != {'speaker_label', 'parts'}:
        invalid('缺少精确说话人和原文分段。')
    label = response['speaker_label']
    context = evidence['speaker_context'] or row['original']
    if (not isinstance(label, str) or label != label.strip() or not label or
            '\n' in label or '\r' in label or label not in context or
            (evidence['expected_label'] and label != evidence['expected_label'])):
        invalid('说话人标签与原文证据不一致。')
    syntax = _syntax(policy)
    from asset_source_speaker_policy import _METADATA_HEADERS, _PHYSICAL_HEADERS
    try:
        cue = syntax.parse_label(label)
    except ValueError as error:
        invalid(str(error))
    if cue is None or cue['name'].casefold() in _TRANSITION_LABELS | _METADATA_HEADERS | _PHYSICAL_HEADERS:
        invalid('说话人标签无法被制作稿解析。')
    parts = response['parts']
    if not isinstance(parts, list) or not parts:
        invalid('没有分段。')
    source_parts, rendered, speech, spoken_original, spoken_expected = [], [], [], [], []
    source_prefix = evidence['source_prefix']
    # An uncommon speaker might be unknown until the exact response label
    # identifies it. Permit a cue only when the raw prefix matches literally.
    stripped = row['original'].lstrip(' \t▲△')
    prefix = syntax.PREFIX.match(stripped)
    possible_prefix = (row['original'][:len(row['original'])-len(stripped)+prefix.start(2)]
                       if prefix and prefix[1].strip()==label else '')
    expected_prefix = source_prefix or possible_prefix
    def flush_speech():
        if speech:
            translated = ''.join(speech)
            rendered.append(label + '：' + translated)
            spoken_expected.append(translated.strip())
            speech.clear()

    for index, item in enumerate(parts):
        if not isinstance(item, dict) or set(item) != {'original', 'kind', 'translation'}:
            invalid('原文分段字段无效。')
        original, kind, translated = item['original'], item['kind'], item['translation']
        if not isinstance(original, str) or not original or not isinstance(translated, str) or '\n' in translated or '\r' in translated:
            invalid('原文分段或译文无效。')
        source_parts.append(original)
        if index == 0 and expected_prefix and (kind != 'cue' or original != expected_prefix):
            invalid('原说话人前缀未单独保留。')
        if kind == 'cue':
            if index != 0 or original != expected_prefix or translated:
                invalid('原说话人前缀不匹配。')
        elif kind == 'direction':
            if translated:
                invalid('动作必须保留原文。')
            flush_speech()
            rendered.append(original if original.lstrip().startswith(('▲', '△')) else '▲' + original)
        elif kind == 'dialogue':
            if not translated.strip():
                invalid('译文不能为空。')
            if row['source_language'] == language and original != translated:
                invalid('已是目标语言的对白必须逐字保留。')
            speech.append(translated)
            spoken_original.append(original)
        else:
            invalid('未知分段类型。')
    flush_speech()
    if ''.join(source_parts) != row['original'] or not spoken_original:
        invalid('分段未逐字覆盖原文或没有恢复对白。')
    replacement = '\n'.join(rendered)
    ranges = utterance_ranges(replacement, policy)
    spoken = [replacement[start:end] for start, end in ranges]
    if not ranges or spoken != spoken_expected:
        invalid('处理后的对白未完整进入制作稿对白清单。')
    from .dialogue_translation import _matches_target_script
    words = ''.join(spoken)
    if not _matches_target_script(words, language) or (
            row['source_language'] in ('zh', 'en') and row['source_language'] != language
            and words == ''.join(spoken_original)):
        invalid('目标语言译文未生成。')
    return replacement
