"""Exact same-unit quote representation projection; no plot/identity inference.

Provider JSON is never edited. A proven quote-only representation is projected
to the complete exact original unit, with an immutable-reconstructible proof.
"""
import hashlib
import json
import re

POLICY = 'SAME_UNIT_PAIRED_QUOTE_EVIDENCE_V1'
PAIRS = {'“': '”', '‘': '’', '「': '」', '『': '』', '"': '"'}
QUOTES = frozenset((*PAIRS, *PAIRS.values()))
# These markers can only REFUSE this optional representation repair. They never
# delete source or classify presence. Apostrophes and every other edit stay out.
NEGATION = frozenset('不没未无非勿莫甭休别')
ENGLISH_NEGATION = re.compile(r'(?i)(?<![A-Za-z])(?:not|no|never|none|neither|cannot|without)(?![A-Za-z])')


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def text_hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


FINGERPRINT = digest({'policy': POLICY, 'pairs': PAIRS,
    'excluded_ascii_apostrophe': True, 'nonquote_characters_unchanged': True,
    'same_bound_unit_only': True, 'unique_normalized_match': True,
    'canonical_evidence': 'COMPLETE_EXACT_ORIGINAL_UNIT',
    'uncovered_negative_markers_refuse': sorted(NEGATION),
    'uncovered_english_negative_pattern': ENGLISH_NEGATION.pattern})


def _unquote(text):
    stack = []; clean = []; offsets = []; edits = []
    for index, char in enumerate(text):
        if char not in QUOTES:
            clean.append(char); offsets.append(index)
            continue
        if char == '"':
            if stack and stack[-1] == '"': stack.pop()
            else: stack.append('"')
        elif char in PAIRS:
            stack.append(PAIRS[char])
        elif not stack or stack.pop() != char:
            raise ValueError('CAST_QUOTE_EVIDENCE_UNPAIRED')
        edits.append({'offset': index, 'codepoint': ord(char)})
    if stack:
        raise ValueError('CAST_QUOTE_EVIDENCE_UNPAIRED')
    return ''.join(clean), offsets, edits


def project(evidence, unit):
    """Return exact evidence and optional proof; input dictionaries stay intact."""
    text = unit.get('text'); unit_id = unit.get('unit_id')
    if not isinstance(text, str) or not isinstance(unit_id, str) or not unit_id:
        raise ValueError('CAST_QUOTE_EVIDENCE_UNIT_INVALID')
    if not isinstance(evidence, str) or not evidence:
        raise ValueError('CAST_QUOTE_EVIDENCE_TEXT_INVALID')
    if evidence in text:
        return evidence, None  # Existing exact evidence is unchanged.
    source, offsets, source_quotes = _unquote(text)
    needle, _, evidence_quotes = _unquote(evidence)
    if not needle or not (source_quotes or evidence_quotes):
        raise ValueError('CAST_QUOTE_EVIDENCE_NOT_QUOTE_ONLY')
    matches = [i for i in range(len(source)) if source.startswith(needle, i)]
    if len(matches) != 1:
        raise ValueError('CAST_QUOTE_EVIDENCE_NOT_UNIQUE_IN_BOUND_UNIT')
    start = matches[0]; end = start + len(needle)
    lo, hi = offsets[start], offsets[end - 1] + 1
    # Refuse a shortened quote fragment when an unrepresented explicit negative
    # marker elsewhere in this unit could change whether the action occurred.
    if any(char in NEGATION and not lo <= i < hi for i, char in enumerate(text)):
        raise ValueError('CAST_QUOTE_EVIDENCE_UNCOVERED_NEGATION')
    if any(not (lo <= match.start() and match.end() <= hi) for match in ENGLISH_NEGATION.finditer(text)):
        raise ValueError('CAST_QUOTE_EVIDENCE_UNCOVERED_NEGATION')
    proof = {'policy': POLICY, 'algorithm_sha256': FINGERPRINT, 'unit_id': unit_id,
        'source_unit_sha256': text_hash(text),
        'original_evidence_text_sha256': text_hash(evidence),
        'canonical_evidence_text_sha256': text_hash(text),
        'normalized_evidence_sha256': text_hash(needle),
        'normalized_source_range': [start, end], 'matched_original_source_range': [lo, hi],
        'canonical_original_source_range': [0, len(text)], 'match_count': 1,
        'source_quote_edits': source_quotes, 'evidence_quote_edits': evidence_quotes}
    proof['proof_sha256'] = digest(proof)
    return text, proof
