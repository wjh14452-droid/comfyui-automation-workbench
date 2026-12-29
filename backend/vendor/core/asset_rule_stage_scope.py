"""Frozen asset-only rule snapshot. Historical tasks retain their old reader.

No user prose guessing, source filtering, shared callback mutation or requests.
"""
from copy import copy, deepcopy
from rule_stage_scope import KEY, POLICY, snapshot, validate_snapshot, validate_marker

SNAPSHOT_KEY='asset_rule_stage_snapshot'
HASH_KEY='asset_rule_stage_snapshot_sha256'


def frozen(job):
    payload=job.get('payload',{});versions=job.get('versions',{})
    present=any(k in value for value in (payload,versions) for k in (KEY,SNAPSHOT_KEY,HASH_KEY))
    if not present:return None
    if not validate_marker(payload) or not validate_marker(versions):
        raise ValueError('Asset rule scope differs from frozen task versions')
    value=payload.get(SNAPSHOT_KEY)
    expected=payload.get(HASH_KEY)
    if not isinstance(expected,str) or versions.get(HASH_KEY)!=expected:
        raise ValueError('Asset rule snapshot fingerprint differs from frozen task versions')
    validate_snapshot(value,stage='asset',expected_fingerprint=expected)
    if versions.get('skill')!=value['content_sha256']:
        raise ValueError('Asset Skill differs from frozen complete rule text')
    return deepcopy(value)


def isolated_ai(ai,job):
    value=frozen(job)
    if value is None:return ai
    result=copy(ai)
    text=value['content']
    result.skill_context=lambda stage: text if stage=='asset' else ''
    return result


def attach_complete_skill(system,job):
    value=frozen(job)
    if value is None or not value['content'].strip():return system
    text=value['content']
    # Known caller-created wrappers are structure, never inferred from words
    # in a customer's prose. Keep an existing complete explicit block in place.
    positions=set()
    for label in ('Current Asset Skill:\n','Asset Skill:\n','FROZEN ASSET SKILL:\n'):
        token=label+text;start=0
        while True:
            found=system.find(token,start)
            if found<0:break
            positions.add(found+len(label));start=found+len(token)
    if len(positions)>1:
        raise ValueError('Complete frozen Asset Skill was attached more than once')
    if positions:return system
    return system+'\nFROZEN ASSET SKILL:\n'+text


def isolated_pipeline(pipeline,job):
    """Keep the optional candidate adapter's callback immutable per task too."""
    if frozen(job) is None:return pipeline
    result=copy(pipeline)
    result.ai=isolated_ai(pipeline.ai,job)
    return result
