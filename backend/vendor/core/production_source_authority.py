"""Source-only projection authority, with no customer/licensing dependency."""
import hashlib

CONFIRMED_PROTOCOLS=('HUMAN_CONFIRMED_PRODUCTION_DRAFT_V1','HUMAN_CONFIRMED_PRODUCTION_DRAFT_V2')
PASSTHROUGH_MODES=('domestic_source_passthrough','original_source_passthrough')
KEY='storyboard_original_source_projection_policy'
POLICY='NEW_JOB_EXACT_PASSTHROUGH_VIEW_V1'


def validate_marker(value):
    if KEY in value and value[KEY]!=POLICY:raise ValueError('Unsupported original source projection policy')
    return value.get(KEY)==POLICY


def check_job(job):
    parts=(job.get('payload',{}),job.get('versions',{}))
    if not any(KEY in part for part in parts):return False
    if not all(validate_marker(part) for part in parts):
        raise ValueError('Original source projection requires paired frozen fields')
    return True


def projection_authority(script):
    if not isinstance(script,dict):return None
    mode=script.get('production_mode')
    if mode in CONFIRMED_PROTOCOLS:
        if (isinstance(script.get('production_draft_confirmed_version'),str)
                and script['production_draft_confirmed_version']
                and script.get('parser_contract') in ('production-draft-readable-v1','production-draft-readable-source-v2')):
            return 'confirmed'
        return None
    if mode not in PASSTHROUGH_MODES:return None
    blocks=script.get('blocks')
    if not isinstance(blocks,list):raise ValueError('原稿直通正文范围缺失')
    at=0;text=''
    for block in blocks:
        if (not isinstance(block,dict) or not isinstance(block.get('text'),str)
                or block.get('start')!=at or block.get('end')!=at+len(block['text'])):
            raise ValueError('原稿直通正文范围与原文不一致')
        at=block['end'];text+=block['text']
    if hashlib.sha256(text.encode('utf8')).hexdigest()!=script.get('source_sha256'):
        raise ValueError('原稿直通正文摘要与不可变原文不一致')
    return 'passthrough'
