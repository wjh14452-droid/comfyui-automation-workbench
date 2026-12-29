"""Future-only Chinese asset display contract; execution prompts stay separate."""
import hashlib
import re

KEY = 'asset_chinese_display_policy'
HASH_KEY = 'asset_chinese_display_rule_sha256'
POLICY = 'CHINESE_ASSET_DISPLAY_V1'
RULE = '''CHINESE ASSET DISPLAY V1:
This newly frozen display-language requirement overrides earlier generic advice
that Chinese names are optional. It does not add a content-selection audit.
For every newly generated CHARACTER, LOOK, LOCATION and PROP asset, write name
and description in readable Chinese. Existing IDs, proper names, brands and
technical abbreviations may retain their original Latin letters (for example
Alice、iPhone手机、蓝色T恤); do not translate or renumber asset IDs. A source person's
approved original proper name may remain unchanged only if the CHARACTER also
returns display_name_zh with a meaningful Chinese alias, for example 爱丽丝（Alice）.
Keep LOOK.character_name and every parent ID bound to the approved canonical name.
The description must still
explain the asset visually in Chinese; do not use an English image prompt as
the display description. If face_description is supplied, write its visual
description in Chinese too. Keep original facts, approved identities, wardrobe
ownership, source citations and usage ranges intact. This is a display-language
requirement, not permission to invent facts or change the source. Image-generation
execution prompts are a later separate stage and remain in that stage's language.
Return only the requested schema, with the single conditional display_name_zh
field for an original Latin CHARACTER name. Do not add duplicate descriptions,
display_description fields, or a second image prompt to asset analysis output.
'''
RULE_HASH = hashlib.sha256(RULE.encode('utf-8')).hexdigest()
_HAN = re.compile(r'[\u3400-\u9fff\U00020000-\U0003134f]')
_LATIN = re.compile(r'[A-Za-z]')
_ASSET_IDS = re.compile(r'\b(?:CHR|LOOK|LOC|PROP|EP|SEG)_[A-Za-z0-9_]+\b')
_TECHNICAL = re.compile(r'(?<![A-Za-z0-9])(?:iPhone|iPad|iMac|Wi-Fi|USB|CPU|GPU|LED|LCD|DNA|RNA|GPS|AI|VR|AR|PVC|ABS|LV)(?![A-Za-z0-9])|[TB](?=[恤超])', re.I)


def readable_chinese(value, *, field, owner=''):
    """Conservative script check, not semantic translation or content proof.

    Owner/ID prefixes cannot disguise an otherwise English garment name or
    description. Mixed technical labels remain allowed within Chinese prose.
    """
    text = _ASSET_IDS.sub('', value)
    if owner:
        text = text.replace(owner, '')
    text = _TECHNICAL.sub('', text)
    han, latin = len(_HAN.findall(text)), len(_LATIN.findall(text))
    minimum = 1 if field == 'name' else 2
    return han >= minimum and han / max(1, han + latin) >= (0.5 if field == 'name' else 0.6)


def enabled(job):
    p, v = job.get('payload', {}), job.get('versions', {})
    if not any(key in part for part in (p, v) for key in (KEY, HASH_KEY)):
        return False
    if any(part.get(KEY) != POLICY or part.get(HASH_KEY) != RULE_HASH for part in (p, v)):
        raise ValueError('Chinese asset display policy differs from frozen task versions')
    from asset_rule_stage_scope import frozen
    if frozen(job) is None:
        raise ValueError('Chinese asset display requires an explicit frozen Asset Skill')
    return True


def freeze_new(payload, versions):
    from asset_rule_stage_scope import frozen
    if frozen({'payload': payload, 'versions': versions}) is None:
        return False
    for part in (payload, versions):
        part[KEY] = POLICY
        part[HASH_KEY] = RULE_HASH
    return True


def current_version(job, versions):
    if enabled(job):
        versions.update({KEY: POLICY, HASH_KEY: RULE_HASH})


def definition_schema(system, job, *, kind):
    """Change only the caller-owned template before its exact Skill boundary.

    The suffix contains the complete customer Skill and stays byte-for-byte.
    Never search/replace inside arbitrary Skill or source material.
    """
    if not enabled(job):
        return system
    head, boundary, tail = system.partition('Asset Skill:\n')
    templates = {
        'character': ('Define one AI-approved character identity',
            'description (English visual prompt)', 'description (Chinese visual display description)'),
        'world': ('Define exactly one reusable visual asset',
            '"description":"English concrete visual generation prompt"',
            '"description":"中文具体视觉展示说明"')}
    prefix, old, new = templates[kind]
    if not boundary or not head.startswith(prefix) or head.count(old) != 1:
        raise ValueError('Chinese asset display expected an owned definition schema boundary')
    return head.replace(old, new, 1) + boundary + tail


def stage_inputs(system, payload, job, stage):
    if not enabled(job):
        return system, payload
    if not isinstance(stage, str) or not (re.fullmatch(r'ASSET_V(?:6|10)_[A-Z0-9_]+', stage)
            or stage in ('ASSET_LOOK_REVIEW','ASSET_CATALOG_SEMANTIC_REVIEW')):
        raise ValueError('Chinese asset display rule belongs only to asset-analysis stages')
    return system + '\n' + RULE, {**payload, KEY: POLICY, HASH_KEY: RULE_HASH}


def field_issues(rows, job, *, approved_character_name=''):
    if not enabled(job):
        return []
    issues = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue  # Original schema owner reports malformed rows.
        for field in ('name', 'description', 'face_description'):
            value = row.get(field)
            if field == 'face_description' and value is None:
                continue
            if not isinstance(value, str) or not value.strip():
                continue  # Existing required-field checks remain authoritative.
            proper_name = (field == 'name' and row.get('asset_type') == 'CHARACTER'
                and value == approved_character_name and bool(value.strip())
                and not _HAN.search(value))
            if proper_name:
                alias = row.get('display_name_zh')
                if not isinstance(alias, str) or not readable_chinese(alias, field='name', owner=value):
                    issues.append({'row_index':index,'candidate_id':row.get('candidate_id'),
                        'field':'display_name_zh','code':'ASSET_CHINESE_DISPLAY_REQUIRED',
                        'requirement':'Keep approved canonical proper name; provide a meaningful Chinese display alias'})
                continue
            if (field == 'name' and row.get('asset_type') == 'CHARACTER'
                    and value == approved_character_name and _HAN.search(value)):
                continue  # A Chinese source person's own name is not a prefix-only disguise.
            if not proper_name and not readable_chinese(value, field=field,
                    owner=approved_character_name):
                issues.append({'row_index': index, 'candidate_id': row.get('candidate_id'),
                    'field': field, 'code': 'ASSET_CHINESE_DISPLAY_REQUIRED',
                    'requirement': 'Use readable Chinese display text; preserve IDs and proper-name letters; '
                        'keep English image execution prompts in their separate field/stage'})
    return issues
