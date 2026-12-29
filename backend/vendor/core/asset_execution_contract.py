"""Opt-in asset execution rules; never reinterpret an existing frozen job."""

ASSET_EXECUTION_CONTRACT_VERSION = 1
ASSET_EXECUTION_CONTRACT_KEY = 'asset_execution_contract'


class AssetExecutionContractError(ValueError):
    code = 'ASSET_EXECUTION_CONTRACT_MISMATCH'


def validate_asset_execution_contract(value):
    if type(value) is not int or value != ASSET_EXECUTION_CONTRACT_VERSION:
        raise AssetExecutionContractError('Unsupported asset execution contract')
    return value


def frozen_asset_execution_contract(job):
    """Both absent means legacy; either present requires matching exact versions."""
    payload, versions = job.get('payload', {}), job.get('versions', {})
    key = ASSET_EXECUTION_CONTRACT_KEY
    if key not in payload and key not in versions:
        return None
    if key not in payload or key not in versions:
        raise AssetExecutionContractError('Asset execution contract is not frozen on both task inputs')
    value = validate_asset_execution_contract(payload[key])
    if validate_asset_execution_contract(versions[key]) != value:
        raise AssetExecutionContractError('Asset execution contract does not match the frozen task')
    return value
