"""Explicit source-bound age forms; absent markers retain legacy behavior.

The formal catalog receipt authorizes native alias/inactive states. An infant
LOOK owns its pictured face and reference key and never inherits adult WAVs.
"""
import json

CONTRACT_KEY = 'identity_age_form_contract'
INACTIVE_STATUSES = frozenset({'IDENTITY_ALIAS', 'RETAINED_DESIGN'})
INFANT_FORMS = frozenset({'infant', 'newborn', 'baby', '婴儿期', '婴儿', '新生儿'})

def definition(asset):
    value = (asset or {}).get('definition', asset or {})
    if isinstance(value, str):
        value = json.loads(value)
    return value if isinstance(value, dict) else {}

def infant_form_reference(asset):
    value = definition(asset).get('age_form_reference')
    if value is None:
        return None
    if not isinstance(value, dict) or type(value.get('contract')) is not int or value['contract'] != 1:
        raise ValueError('Unsupported age form reference contract')
    if (value.get('visual_form') != 'infant' or value.get('voice_mode') != 'NON_SPEECH'
            or value.get('reference_policy') != 'LOOK_OWN_FORM'
            or not isinstance(value.get('own_face_description'), str) or not value['own_face_description'].strip()
            or not isinstance(value.get('canonical_candidate_id'), str) or not value['canonical_candidate_id']
            or not isinstance(value.get('evidence'), list) or not value['evidence']
            or not all(isinstance(ref, str) and ref for ref in value['evidence'])):
        raise ValueError('Infant form must retain its own source face and non-speech policy')
    if (asset or {}).get('asset_type', definition(asset).get('asset_type')) != 'LOOK':
        raise ValueError('Own infant reference requires a LOOK')
    return value

def is_inactive_definition(asset):
    return (asset or {}).get('definition_status') in INACTIVE_STATUSES

def form_reference_key(asset):
    return (asset or {}).get('asset_id') if infant_form_reference(asset) else (asset or {}).get('parent_asset_id')

def active_definitions(rows):
    return [definition(row) for row in rows if not is_inactive_definition(row)]

def verify_retained_states(rows, receipt, *, locked=False):
    expected = (receipt or {}).get('retained_definition_states', {})
    actual = {row['asset_id']: row['definition_status'] for row in rows if is_inactive_definition(row)}
    if actual != expected:
        raise ValueError('Inactive definitions require the exact immutable review receipt')
    allowed = {'LOCKED'} if locked else {'CANDIDATE'}
    if any(row['definition_status'] not in allowed | INACTIVE_STATUSES for row in rows):
        raise ValueError('Unexpected native definition status')
    if expected and (type((receipt or {}).get(CONTRACT_KEY)) is not int or receipt[CONTRACT_KEY] != 1):
        raise ValueError('Inactive states require identity age form contract')
    return actual
