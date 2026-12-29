"""Versioned six-field presentation; never invent story or reference bindings."""
from __future__ import annotations

import re
from collections.abc import Mapping

PROMPT_ENVELOPE_VERSION = 1
PROMPT_FIELDS = (
    'subject_definitions', 'summary', 'retention_analysis',
    'detailed_description', 'overall_soundscape', 'non_diegetic_music',
)
_HEADINGS = re.compile(r'^([a-z][a-z_]+):[ \t]*$', re.MULTILINE)
_DISPLAY_HEADINGS = re.compile(r'^(subject[ _]definitions|summary|retention[ _]analysis|detailed[ _]description|overall[ _]soundscape|non[ _-]diegetic[ _]music):[ \t]*',re.MULTILINE|re.IGNORECASE)


def _heading_name(value):
    return re.sub(r'[ _-]+','_',value.casefold())


def parse_envelope(prompt: str) -> dict[str, str] | None:
    """Plain historical directions remain valid; explicit envelopes are strict."""
    if not isinstance(prompt, str):
        raise ValueError('Video prompt must be text')
    text = prompt.strip()
    headings = list(_HEADINGS.finditer(text))
    display=list(_DISPLAY_HEADINGS.finditer(text))
    # Accept presentation spelling only when all six actual fields exist.
    # Historical plain prompts and canonical prompt bytes retain their meaning.
    if set(_heading_name(m.group(1)) for m in display)==set(PROMPT_FIELDS):
        positions={m.start():m for m in display}
        for m in headings:
            if m.group(1) not in PROMPT_FIELDS:positions[m.start()]=m
        headings=[positions[k] for k in sorted(positions)]
    if not headings or not any(_heading_name(m.group(1)) in PROMPT_FIELDS for m in headings):
        return None
    names = tuple(_heading_name(m.group(1)) for m in headings)
    if names != PROMPT_FIELDS or text[:headings[0].start()].strip():
        raise ValueError('视频提示词必须按顺序包含且仅包含六个字段：' + ', '.join(PROMPT_FIELDS))
    result = {}
    for i, match in enumerate(headings):
        stop = headings[i + 1].start() if i + 1 < len(headings) else len(text)
        value = text[match.end():stop].strip()
        if not value:
            raise ValueError('视频提示词字段不能为空：' + match.group(1))
        result[_heading_name(match.group(1))] = value
    return result


def format_envelope(fields: Mapping[str, str]) -> str:
    if set(fields) != set(PROMPT_FIELDS):
        raise ValueError('Video prompt requires exactly six fields')
    text = '\n\n'.join(name + ':\n' + fields[name].strip() for name in PROMPT_FIELDS)
    parse_envelope(text)
    return text


def append_to_field(prompt: str, field: str, content: str) -> str:
    fields = parse_envelope(prompt)
    if fields is None or field not in PROMPT_FIELDS:
        raise ValueError('Six-field video prompt required')
    if content.strip() and content.strip() not in fields[field]:
        fields[field] += '\n' + content.strip()
    return format_envelope(fields)


def validate_envelope_version(version: int | None) -> int | None:
    if version is not None and (type(version) is not int or version != PROMPT_ENVELOPE_VERSION):
        raise ValueError('Unsupported video prompt_envelope_version')
    return version


def remap_subjects(fields: dict[str, str], resolved: list[dict]) -> dict[str, str]:
    """Map explicit asset-linked manual subjects to actual supplied image order.

    Unreferenced subjects get their own non-picture IDs. Ambiguous explicit
    bindings fail instead of borrowing another person's image.
    """
    positions = {item['asset_id']: i for i, item in enumerate(resolved, 1)}
    definitions = fields['subject_definitions']
    declared = list(re.finditer(r'(?m)^<Subject (\d+)>[^\n]*', definitions))
    mapping: dict[str, str] = {}
    inline = len(resolved)
    for definition in declared:
        key = definition.group(1)
        if key in mapping:
            raise ValueError('Duplicate manual Subject definition')
        ids = re.findall(r'\b(?:LOOK|CHR|LOC|PROP|VEH)_\d+\b', definition.group())
        referenced = {positions[asset] for asset in ids if asset in positions}
        if len(referenced) > 1:
            raise ValueError('A manual Subject cannot bind multiple reference assets')
        pictures = re.findall(r'<Picture (\d+)>', definition.group())
        if pictures:
            picture_ids = {int(p) for p in pictures}
            if len(picture_ids) != 1 or not all(1 <= p <= len(resolved) for p in picture_ids):
                raise ValueError('Manual Picture binding does not match supplied references')
            picture = next(iter(picture_ids))
            if referenced and referenced != {picture}:
                raise ValueError('Manual Picture/asset binding conflict')
            referenced = {picture}
        if referenced:
            number = next(iter(referenced))
        else:
            inline += 1
            number = inline
        mapping[key] = str(number)
    if len(set(mapping.values())) != len(mapping):
        raise ValueError('Multiple manual subjects cannot share one reference identity')
    pattern = re.compile(r'<Subject (\d+)>')
    def replace(match):
        number = match.group(1)
        if number not in mapping:
            raise ValueError('Manual prompt uses an undefined Subject')
        return '<Subject ' + mapping[number] + '>'
    return {name: pattern.sub(replace, value) for name, value in fields.items()}
