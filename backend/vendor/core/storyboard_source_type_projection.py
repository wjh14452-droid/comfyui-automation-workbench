"""New frozen per-request source view and API-owned prose classification.

No source, confirmed draft, job, asset or production identity is rewritten.
The model chooses action/state/performance_note for exact untyped source spans
in its ordinary single response. The caller still requires exact range, order,
voice ownership and cursor evidence; a source allocation is not semantic PASS.
"""
from copy import deepcopy
import hashlib
import json

DERIVATION_KEY = 'storyboard_source_projection_derivation'
DERIVATION_POLICY = 'NEW_STORYBOARD_CONFIRMED_SOURCE_VIEW_V1'
UNTYPED_SCOPE = 'untyped_original_source'
UNTYPED_KINDS = frozenset(('narration', 'unknown', None, ''))
TYPE_STATUS = 'MODEL_CLASSIFICATION_REQUIRED_IN_THIS_RESPONSE'

RULE = (
    'UNCLASSIFIED ORIGINAL SOURCE, same response: entries with scope='
    'untyped_original_source retain the saved source_kind; it is not a local '
    'action label or permission to skip. Read their exact source_text and '
    'surrounding original story. In source_actions select entry_kind=state for '
    'environment/appearance/position facts, action for a physical event, or '
    'performance_note for a silent expressive direction. Preserve every '
    'consumed original span once, with source actor, possession, contact and '
    'sequence. State/performance can overlap actual action time; do not invent '
    'extra animation to turn a state into action. Do not recite prose or '
    'directions as dialogue, render it as editorial text, return a semantic '
    'PASS, or request a separate classification/review call. Existing exact '
    'speech and voice rules remain authoritative; never erase quoted words '
    'or change an explicit voice owner to satisfy this visual ledger.'
)


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_dump(value).encode('utf8')).hexdigest()


def _job_binding(job):
    return _digest({key: job.get(key) for key in ('job_id', 'job_type', 'project_id',
                                                 'target_id', 'payload', 'versions')})


def _verify_derived(view, job=None):
    receipt = view.get(DERIVATION_KEY)
    if receipt is None:
        return
    raw = {key: value for key, value in view.items() if key != DERIVATION_KEY}
    if (not isinstance(receipt, dict) or receipt.get('policy') != DERIVATION_POLICY
            or receipt.get('derivation_receipt_sha256') != _digest({
                key: value for key, value in receipt.items() if key != 'derivation_receipt_sha256'})
            or receipt.get('projected_structure_sha256') != _digest(raw)
            or not isinstance(receipt.get('original_structure_sha256'), str)
            or len(receipt['original_structure_sha256']) != 64
            or job is not None and receipt.get('job_binding_sha256') != _job_binding(job)):
        raise ValueError('New storyboard source view differs from its frozen derivation')


def derive_for_new_job(confirmed_structure, job):
    """Copy-only V3 source projection for a NEW frozen storyboard task.

    Existing confirmed rows and their production/locked versions remain
    unchanged. The original complete structure hash is retained in the view;
    only this task's request metadata is derived. An old task returns its
    original object, even when its saved source could be parsed more broadly.
    """
    from storyboard_first_response import check_job
    from production_source_authority import check_job as original_projection_job
    original_opt_in=original_projection_job(job)
    if not check_job(job):
        if original_opt_in:raise ValueError('Original source projection requires new first-response policy')
        return confirmed_structure
    from storyboard_source_action_ledger import enabled as action_enabled
    if not action_enabled(job):
        raise ValueError('Derived source view requires frozen exact action and speech policies')
    if not isinstance(confirmed_structure, dict):
        raise ValueError('Immutable confirmed source structure required')
    from production_source_projection import POLICY, SUPPORTED_POLICIES, PARSER_CONTRACT, project
    from source_numbered_speaker_compat import enabled_for_job as numbered_source_enabled
    numbered=numbered_source_enabled(job)
    if confirmed_structure.get('source_projection_contract') in SUPPORTED_POLICIES:
        _verify_derived(confirmed_structure, job)
        if not numbered or DERIVATION_KEY in confirmed_structure:return confirmed_structure
    if 'source_projection_contract' in confirmed_structure and confirmed_structure['source_projection_contract'] not in SUPPORTED_POLICIES:
        raise ValueError('Unsupported confirmed source projection contract')
    from production_source_authority import projection_authority
    authority=projection_authority(confirmed_structure)
    if authority is None or authority=='passthrough' and not original_opt_in:
        # Other historical production modes retain their own source authority.
        return confirmed_structure
    original_hash = _digest(confirmed_structure)
    view = deepcopy(confirmed_structure)
    selected_policy = confirmed_structure.get('source_projection_contract', POLICY)
    view['blocks'] = project(view['blocks'],numbered=numbered,policy=selected_policy)
    # Rebuild only readable syntax metadata, never source/confirmed versions.
    lines = [block['production'] for block in view['blocks']
             if block.get('kind') == 'dialogue' and isinstance(block.get('production'), dict)]
    people = {}
    for line in lines:
        name = line['speaker']
        people.setdefault(name, {'name': name, 'identity': name,
                                 'aliases': [line.get('source_speaker', name)]})
    if isinstance(view.get('production'), dict):
        view['production'].update(characters=list(people.values()), dialogue_count=len(lines),
            existing_english_count=sum(bool(line.get('english')) for line in lines),
            voiceover_count=sum(line.get('voice_mode') != 'onscreen' for line in lines),
            preview=deepcopy(lines[:12]))
    from production_source_projection import parser_contract
    view.update(source_projection_contract=selected_policy, parser_contract=parser_contract(selected_policy))
    # The original source hash/episode/cursors stay the same. This receipt is
    # request provenance, not a new production version or permission to retry.
    receipt = {'policy': DERIVATION_POLICY,
        'original_structure_sha256': original_hash,
        'original_confirmed_version': confirmed_structure.get('production_draft_confirmed_version',confirmed_structure.get('source_sha256')),
        'original_parser_contract': confirmed_structure.get('parser_contract','exact-passthrough-source-v1'),
        'projected_structure_sha256': _digest(view), 'job_binding_sha256': _job_binding(job)}
    receipt['derivation_receipt_sha256'] = _digest(receipt)
    view[DERIVATION_KEY] = receipt
    if [(b.get('id'), b.get('text'), b.get('start'), b.get('end')) for b in view['blocks']] != [
            (b.get('id'), b.get('text'), b.get('start'), b.get('end')) for b in confirmed_structure['blocks']]:
        raise ValueError('Derived source view changed original paragraph evidence')
    return view


def enabled(context, job=None):
    from storyboard_first_response import validate_marker, check_job
    if not validate_marker(context):
        return False
    if job is not None and not check_job(job, context):
        return False
    script = context.get('production_script')
    from production_source_projection import SUPPORTED_POLICIES
    if not isinstance(script, dict) or script.get('source_projection_contract') not in SUPPORTED_POLICIES:
        return False
    _verify_derived(script, job)
    return True


def pending_span_fields(block):
    return {'source_kind': block.get('kind'), 'source_type_status': TYPE_STATUS}
