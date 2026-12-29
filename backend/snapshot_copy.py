"""Deep-copy JSON snapshots without dispatching every immutable scalar."""
from copy import deepcopy


def copy_data(value):
    return _copy(value, {})


def _copy(value, memo):
    kind = type(value)
    if kind is str or value is None or kind is bool or kind is int or kind is float:
        return value
    if kind is not dict and kind is not list:
        return deepcopy(value, memo)
    key = id(value)
    if key in memo:
        return memo[key]
    # Memoize before descending so aliases, cycles and custom __deepcopy__
    # implementations see the same containers as the standard library.
    if kind is dict:
        result = memo[key] = {}
        for name, item in value.items():
            result[name if type(name) is str else _copy(name, memo)] = _copy(item, memo)
    else:
        result = memo[key] = []
        for item in value:
            result.append(_copy(item, memo))
    return result
