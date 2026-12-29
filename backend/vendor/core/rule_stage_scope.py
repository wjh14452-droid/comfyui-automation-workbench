"""Pure, opt-in rule-stage selection. Does not read storage or dispatch work.

Only callers with the new frozen policy may use this projection. Existing
task Skill snapshots must keep their original bytes and request identities.
"""
import hashlib
import json
import re

KEY = 'rule_stage_scope_policy'
POLICY = 'EXPLICIT_STAGE_SCOPE_V1'
STAGES = ('asset', 'asset_image', 'storyboard')

# Exact structural labels only. Content words and file names never imply stage.
_LABELS = {
    'asset': ('asset', 'asset analysis', 'asset analysis rules',
              '资产分析', '资产分析规则'),
    'asset_image': ('asset_image', 'asset image', 'asset image rules',
                    '资产生图', '资产生图规则', '资产生图提示词规则'),
    'storyboard': ('storyboard', 'storyboard rules', 'storyboard prompt rules',
                   '分镜', '分镜规则', '分镜提示词规则', '分镜与视频提示词规则'),
}
_LABEL_STAGE = {label: stage for stage, labels in _LABELS.items() for label in labels}
_HEADER = re.compile(r'^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*$')
_FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')
_OPEN = re.compile(r'^\s*<!-- WORKBENCH_RULE_STAGE:(asset|asset_image|storyboard) -->\s*$')
_CLOSE = re.compile(r'^\s*<!-- /WORKBENCH_RULE_STAGE -->\s*$')


def validate_marker(value):
    if KEY in value and value[KEY] != POLICY:
        raise ValueError('Unsupported frozen rule stage scope policy')
    return value.get(KEY) == POLICY


def freeze(payload, versions):
    payload[KEY] = versions[KEY] = POLICY


def _label(value):
    # Markdown closing hashes and whitespace are syntax, not semantic matching.
    value = re.sub(r'[ \t]+#+[ \t]*$', '', value).strip().casefold()
    return _LABEL_STAGE.get(value)


def _structural_lines(text):
    """Yield real Markdown structural lines, ignoring fenced code examples."""
    fence = None
    for n, line in enumerate(text.splitlines(keepends=True)):
        bare = line.rstrip('\r\n')
        found = _FENCE.match(bare)
        if fence:
            if found and found[1][0] == fence[0] and len(found[1]) >= fence[1] and not found[2].strip():
                fence = None
            continue
        if found:
            fence = (found[1][0], len(found[1]))
            continue
        yield n, bare


def read_sections(text):
    """Read explicitly labelled sections; all other prose is unscoped.

    Two explicit formats are accepted: exact Markdown stage headings, or paired
    WORKBENCH_RULE_STAGE comments. If actual comment markers occur, only paired
    comment blocks are authoritative. Malformed/nested tags reject the document
    projection, never fall back to whole-text or a permissive heading parser.
    Line ranges are one-based inclusive and selected text is byte-preserving.
    """
    if not isinstance(text, str):
        raise ValueError('Rule document content must be text')
    lines = text.splitlines(keepends=True)
    structures = list(_structural_lines(text))
    tagged = any('WORKBENCH_RULE_STAGE' in line for _, line in structures)
    if tagged:
        result, current = [], None
        for n, line in structures:
            opening, closing = _OPEN.fullmatch(line), _CLOSE.fullmatch(line)
            if opening:
                if current is not None:
                    raise ValueError('Nested rule-stage section tags are not allowed')
                current = (n, opening[1])
            elif closing:
                if current is None:
                    raise ValueError('Unmatched rule-stage closing tag')
                start, stage = current
                result.append({'stage': stage, 'start_line': start+2, 'end_line': n,
                               'text': ''.join(lines[start+1:n]), 'format': 'explicit_comments'})
                current = None
            elif 'WORKBENCH_RULE_STAGE' in line:
                raise ValueError('Unsupported rule-stage section tag')
        if current is not None:
            raise ValueError('Unclosed rule-stage section tag')
        return result
    # A heading of the same/higher level closes its previous section. A nested
    # explicit stage changes ownership only in that child; it cannot leak into
    # a later sibling. Unknown headings never create a stage implicitly.
    owners, line_owners = [], [None] * len(lines)
    events = dict(structures)
    for n, line in enumerate(lines):
        match = _HEADER.match(events.get(n, ''))
        if match:
            level = len(match[1])
            while owners and owners[-1][0] >= level:
                owners.pop()
            stage = _label(match[2])
            owners.append((level, stage))
        stage = next((s for _, s in reversed(owners) if s is not None), None)
        line_owners[n] = stage
    result, start = [], 0
    while start < len(lines):
        stage = line_owners[start]
        end = start+1
        while end < len(lines) and line_owners[end] == stage:
            end += 1
        if stage is not None:
            result.append({'stage': stage, 'start_line': start+1, 'end_line': end,
                           'text': ''.join(lines[start:end]), 'format': 'exact_markdown_heading'})
        start = end
    return result


def select_documents(documents, stage):
    """Project enabled caller-selected rows to one stage without truncation.

    Explicit stage rows retain compact_text exactly, even for custom syntax.
    Legacy both rows contribute only explicitly scoped sections. Diagnostics
    explain omitted unknown mixed material; native built-in stage rules remain
    the caller's responsibility. This result is never an instruction to execute,
    retry, mutate stored Skills, or upgrade an existing task.
    """
    if stage not in STAGES:
        raise ValueError('Unsupported rule selection stage')
    documents = list(documents)
    explicit = any(isinstance(row, dict) and row.get('stage') == stage for row in documents)
    selected, diagnostics, ambiguous = [], [], []
    for index, row in enumerate(documents):
        if not isinstance(row, dict):
            diagnostics.append({'index': index, 'code': 'RULE_DOCUMENT_INVALID',
                                'message': 'Rule row is not an object; use native stage rules.'})
            continue
        kind, text = row.get('stage'), row.get('compact_text')
        origin = {k: row[k] for k in ('id', 'name', 'sha256') if k in row}
        if kind not in (*STAGES, 'both'):
            diagnostics.append({**origin, 'code': 'RULE_STAGE_UNKNOWN',
                                'message': 'No explicit supported stage; use native stage rules.'})
            continue
        if kind != stage and kind != 'both':
            continue
        if kind == 'both' and explicit:
            diagnostics.append({**origin, 'code': 'LEGACY_BOTH_NOT_SELECTED',
                                'message': 'Explicit stage document is configured; legacy both is not selected.'})
            continue
        if not isinstance(text, str) or not text.strip():
            diagnostics.append({**origin, 'code': 'RULE_CONTENT_EMPTY_OR_INVALID',
                                'message': 'No usable rule text; use native stage rules.'})
            if kind == 'both':
                ambiguous.append({**origin, 'index': index})
            continue
        content_hash = hashlib.sha256(text.encode('utf8')).hexdigest()
        if kind == stage:
            selected.append({**origin, 'stage': stage, 'selection': 'explicit_document_stage',
                             'original_content_sha256': content_hash, 'text': text})
            continue
        try:
            sections = read_sections(text)
        except ValueError as exc:
            diagnostics.append({**origin, 'code': 'LEGACY_BOTH_STRUCTURE_INVALID',
                                'message': str(exc) + '; use native stage rules.'})
            ambiguous.append({**origin, 'index': index})
            continue
        found = [s for s in sections if s['stage'] == stage and s['text'].strip()]
        selected.extend({**origin, **s, 'selection': 'explicit_legacy_section',
                         'original_content_sha256': content_hash,
                         'section_sha256': hashlib.sha256(s['text'].encode('utf8')).hexdigest()}
                        for s in found)
        diagnostics.append({**origin,
                            'code': 'LEGACY_BOTH_EXPLICIT_SECTIONS_ONLY' if found else 'LEGACY_BOTH_NO_STAGE_SECTION',
                            'message': 'Only explicit stage sections are selected; unscoped mixed prose is excluded. Native stage rules remain active.',
                            'selected_section_count': len(found)})
        if not found:
            ambiguous.append({**origin, 'index': index})
    return {'stage': stage, KEY: POLICY, 'documents': selected,
            'content': '\n\n'.join(x['text'] for x in selected),
            'provenance': [{k: v for k, v in x.items() if k != 'text'} for x in selected],
            'diagnostics': diagnostics, 'fallback_to_builtin': not selected,
            'has_explicit_stage_documents': explicit,
            'ambiguous_legacy': ambiguous,
            'ambiguous_legacy_ids': [x.get('id', x.get('name', 'row:'+str(x['index']))) for x in ambiguous],
            'builtin_rules_required': True}


def fingerprint(value):
    """Content identity; expected identity must come from caller-frozen versions."""
    core = {k: v for k, v in value.items() if k != 'snapshot_sha256'}
    return hashlib.sha256(json.dumps(core, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode('utf8')).hexdigest()


def snapshot(selection):
    """Freeze selected effective text plus its provenance, without document text copies."""
    if not validate_marker(selection) or selection.get('stage') not in STAGES:
        raise ValueError('Unsupported rule-stage selection')
    if selection.get('ambiguous_legacy_ids'):
        raise ValueError('请按资产/分镜用途分别配置规则；旧通用规则没有可安全归属的明确阶段片段')
    result = {k: selection[k] for k in (KEY, 'stage', 'content', 'provenance',
              'diagnostics', 'fallback_to_builtin', 'builtin_rules_required')}
    result['content_sha256'] = hashlib.sha256(result['content'].encode('utf8')).hexdigest()
    result['snapshot_sha256'] = fingerprint(result)
    return result


def validate_snapshot(value, stage=None, expected_fingerprint=None):
    if not isinstance(value, dict) or not validate_marker(value):
        raise ValueError('Missing frozen rule-stage snapshot')
    if value.get('stage') not in STAGES or stage is not None and value.get('stage') != stage:
        raise ValueError('Frozen rule-stage snapshot stage mismatch')
    if not isinstance(value.get('content'), str):
        raise ValueError('Frozen rule-stage content must be text')
    if not isinstance(value.get('provenance'), list) or not isinstance(value.get('diagnostics'), list):
        raise ValueError('Frozen rule-stage provenance/diagnostics must be lists')
    if type(value.get('fallback_to_builtin')) is not bool or value.get('builtin_rules_required') is not True:
        raise ValueError('Frozen rule-stage built-in fallback metadata invalid')
    actual = fingerprint(value)
    if (value.get('snapshot_sha256') != actual or
            value.get('content_sha256') != hashlib.sha256(value['content'].encode('utf8')).hexdigest() or
            expected_fingerprint is not None and expected_fingerprint != actual):
        raise ValueError('Frozen rule-stage snapshot fingerprint mismatch')
    return True
