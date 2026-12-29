"""Explicit frozen visible-identity declarations; never infer people from names.

The runtime verifies immutable Skill and job birth evidence before using this
module. Output markers are validation metadata, never activation authority.
Legacy callers need not use this projection or emit the new declarations.
"""
from __future__ import annotations

import copy
import json

VERSION = 1
TOKEN = 'H3_VISIBLE_IDENTITY_CONTRACT_V1'
STATE_KEY = '_visible_identity_contract'
SOURCE_FIELDS = ('source_name', 'aliases', 'evidence', 'identity_key',
                 'form_identity', 'visual_form')

RULE = '''CALLER-FROZEN VISIBLE IDENTITY CONTRACT v1 applies to each person in
shots[].visible_characters, including silent people and source-supported groups.
Use the supplied locked LOOK character_source, source text and source references
to decide identity. character_source preserves its locked CHARACTER's source
name, aliases, evidence and available identity/form facts; it does not declare
that similarly named people or groups are the same person.
Each entry must include name, look_id, registration_status, identity_reason and
source_paragraph_ids. registration_status is exactly REGISTERED, UNREGISTERED
or UNRESOLVED. identity_reason is a nonempty source-grounded explanation of your
decision. source_paragraph_ids is a nonempty list of exact source reference IDs
provided for this request, not fabricated references or copied unrelated IDs.
REGISTERED means the person has an actual supplied locked LOOK: choose that
exact LOOK and include it in this shot's visible_asset_ids. Omit character_id:
the caller derives it from the chosen LOOK's exact locked CHARACTER parent.
Any explicitly supplied character_id must equal that locked parent ID, never
a display name; explicit null is invalid with a chosen LOOK.
UNREGISTERED means your source-grounded decision is that no supplied registered
person/LOOK applies. look_id must be null and character_id must be absent or null.
Do not declare a registered person unregistered merely because its source name
differs from its display name. Do not give distinct guards or a crowd the same
LOOK to manufacture copies of one person. Do not invent IDs or new identities.
UNRESOLVED explicitly reports a decision you cannot establish from the supplied
source and catalog. Explain the exact ambiguity; it requires a real repair or
user action and cannot become a ready segment by defaulting to UNREGISTERED.
The contract version in end_state is caller metadata. Do not set it to activate
rules or infer a semantic PASS. Preserve every other frozen storyboard rule.
'''


def enabled(context):
    """Only the complete loaded Skill content can opt in, never an output flag."""
    if not isinstance(context, dict):
        return False
    skill = context.get('storyboard_skill', context.get('skill'))
    if isinstance(skill, dict):
        skill = skill.get('content')
    return isinstance(skill, str) and TOKEN in skill


def _locked(row, kind):
    return (isinstance(row, dict) and row.get('asset_type') == kind
            and row.get('definition_status') == 'LOCKED')


def project_registry(assets, legacy_rows):
    """Copy exact locked parent facts onto LOOKs; keep order and all legacy fields.

    This is an explicitly requested projection, not an automatic legacy upgrade.
    The caller invokes it only after the new frozen contract has been verified.
    Missing source fields stay absent; explicit null/empty values stay exact.
    """
    if not isinstance(legacy_rows, list):
        raise ValueError('Visible identity catalog projection must be a list')
    by_id = {}
    for asset in assets:
        if not isinstance(asset, dict):
            raise ValueError('Visible identity assets must be objects')
        aid = asset.get('asset_id')
        if not isinstance(aid, str) or not aid or aid in by_id:
            raise ValueError('Visible identity asset IDs must be unique nonempty text')
        by_id[aid] = asset
    result = copy.deepcopy(legacy_rows)
    for row in result:
        if not isinstance(row, dict):
            raise ValueError('Visible identity catalog rows must be objects')
        if row.get('asset_type') != 'LOOK':
            continue
        aid = row.get('asset_id')
        look = by_id.get(aid) if isinstance(aid, str) else None
        if not _locked(look, 'LOOK'):
            raise ValueError(f'Visible identity projection requires locked LOOK {aid!r}')
        cid = look.get('parent_asset_id')
        parent = by_id.get(cid) if isinstance(cid, str) else None
        if not _locked(parent, 'CHARACTER'):
            raise ValueError(f'Visible identity LOOK {aid!r} requires its locked CHARACTER parent')
        definition = parent.get('definition')
        if definition is None:
            definition = {}
        elif isinstance(definition, str):
            try:
                definition = json.loads(definition)
            except (TypeError, ValueError) as exc:
                raise ValueError(f'Visible identity parent {cid!r} has invalid definition JSON') from exc
        if not isinstance(definition, dict):
            raise ValueError(f'Visible identity parent {cid!r} definition must be an object')
        source = {'character_id': cid}
        for key in SOURCE_FIELDS:
            if key in definition:
                source[key] = copy.deepcopy(definition[key])
        row['character_source'] = source
    return result


def scope_issues(segment, source_ids):
    """Check literal source-reference membership without deciding identity meaning."""
    errors = []
    state = segment.get('end_state') if isinstance(segment, dict) else None
    if not isinstance(state, dict) or STATE_KEY not in state:
        return errors
    shots = segment.get('shots')
    if not isinstance(shots, list):
        return errors
    for i, shot in enumerate(shots):
        if not isinstance(shot, dict) or not isinstance(shot.get('visible_characters'), list):
            continue
        for j, person in enumerate(shot['visible_characters']):
            refs = person.get('source_paragraph_ids') if isinstance(person, dict) else None
            if isinstance(refs, list) and any(not isinstance(ref, str) or ref not in source_ids for ref in refs):
                errors.append({'code': 'VISIBLE_IDENTITY_SOURCE_SCOPE',
                    'path': f'shots[{i}].visible_characters[{j}].source_paragraph_ids',
                    'message': 'Identity evidence must reference the exact consumed source paragraphs'})
    return errors


