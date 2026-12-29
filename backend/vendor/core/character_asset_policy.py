"""Role-specific image requirements for V2 CHARACTER and LOOK assets.

Legacy definitions without role_tier keep the existing face-reference path.
"""
import json


def role_tier(asset):
    if not asset:
        return ""
    definition = asset.get("definition") or {}
    if isinstance(definition, str):
        try:
            definition = json.loads(definition)
        except (TypeError, ValueError):
            return ""
    if not isinstance(definition, dict):
        return ""
    return str(definition.get("role_tier") or "").upper()


def prompt_only_character(asset):
    return bool(asset and asset.get("asset_type") == "CHARACTER"
                and role_tier(asset) == "ORDINARY")


def prompt_only_look(look, parent):
    from identity_age_form_policy import infant_form_reference
    if look and infant_form_reference(look):
        # One person may have several source ages. This LOOK supplies its own
        # pictured infant identity; the canonical adult face is not a base.
        return True
    return bool(look and look.get("asset_type") == "LOOK"
                and prompt_only_character(parent)
                and look.get("parent_asset_id") == parent.get("asset_id"))
