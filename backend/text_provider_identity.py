"""Routing/credential identity, distinct from mutable text-interface metadata."""
import copy
import hashlib
import json


def _digest(fields):
    return hashlib.sha256(json.dumps(fields,sort_keys=True).encode()).hexdigest()


def _binding(profile):
    # The credential reference identifies an immutable DPAPI file. No key
    # material is read or hashed when advertising/comparing identity.
    return _digest({'contract':'r52-text-provider-identity-v2',
        'profile_id':profile['id'],'endpoint':profile.get('base_url',''),
        'model':profile.get('model',''),'config_revision':profile.get('config_revision',0),
        'credential_ref':profile.get('credential_ref'),
        'api_key_configured':bool(profile.get('api_key_configured'))})


def output_policy(profile):
    tokens=(profile.get('capacity') or {}).get('output_tokens')
    return {'tokens':tokens if type(tokens) is int and tokens>0 else None,
        'source':copy.deepcopy((profile.get('capacity_source') or {}).get('output_tokens','unknown'))}


def advertised(profile,configured):
    return {'mode':'real','configured':configured,'profile_id':profile['id'],
        'configuration_sha256':_binding(profile),'config_revision':profile.get('config_revision',0),
        'model':profile.get('model',''),'endpoint':profile.get('base_url',''),
        'transport_output_limit':output_policy(profile)}


def from_legacy_settings(settings):
    return {**settings,'id':f"r52-{settings.get('config_revision',0)}",'legacy_identity':True}


def legacy_alias(profile):
    if 'legacy_queued_identity' in profile:return profile['legacy_queued_identity']
    # Before this release the profile document itself is the only evidence
    # for matching queued hashes. We can attest to this exact snapshot, never
    # reconstruct older edits from profile ID/model/URL alone.
    fields={k:profile.get(k,'') for k in ('name','base_url','model')}
    if not profile.get('legacy_identity'):
        fields.update(config_revision=profile.get('config_revision',0),
            capacity=profile.get('capacity',{}),credential_ref=profile.get('credential_ref'))
    return {'configuration_sha256':_digest(fields),'binding_sha256':_binding(profile),
        'output_policy':output_policy(profile)}


def freeze_legacy_alias(profile):
    if 'legacy_queued_identity' not in profile:
        profile['legacy_queued_identity']=legacy_alias(profile)


def matching_version(profile,frozen):
    if not isinstance(frozen,dict) or frozen.get('mode','real')!='real':return None
    if any(frozen.get(k)!=value for k,value in (('profile_id',profile['id']),
            ('model',profile.get('model','')),('endpoint',profile.get('base_url','')))):
        return None
    revision=profile.get('config_revision',0)
    if 'config_revision' in frozen and frozen['config_revision']!=revision:return None
    current=_binding(profile);expected=frozen.get('configuration_sha256')
    if expected==current:return 'current'
    alias=legacy_alias(profile)
    if (isinstance(alias,dict) and alias.get('binding_sha256')==current and expected
            and alias.get('configuration_sha256')==expected and isinstance(alias.get('output_policy'),dict)):
        return 'legacy'
    return None


def execution_identity(profile,current,frozen,version):
    if version!='legacy':return current
    # RealProvider independently checks the exact frozen hash. Echo it only
    # after validating the alias against the current routing/credential binding.
    return {**current,'configuration_sha256':frozen['configuration_sha256'],
        'transport_output_limit':copy.deepcopy(legacy_alias(profile)['output_policy'])}
