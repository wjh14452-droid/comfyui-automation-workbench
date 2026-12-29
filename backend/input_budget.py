"""Planning estimates only; never infer a provider's maximum output capacity."""
import json


def active_capacity(store):
    registry = store.state.get('workbench', {}).get('text_interfaces', {}) if store else {}
    return registry.get('items', {}).get(registry.get('active_id'), {}).get('capacity') or {}


def known_input(capacity):
    return any(type(capacity.get(k)) is int and capacity[k] > 0
               for k in ('input_tokens', 'context_tokens'))


def input_budget(capacity):
    """An explicit input budget is already usable, so do not discount it again."""
    limits = []
    context = capacity.get('context_tokens')
    explicit = capacity.get('input_tokens')
    output = capacity.get('output_tokens')
    if type(explicit) is int and explicit > 0:
        limits.append(explicit)
    if type(context) is int and context > 0:
        limits.append(max(0, context - output) if type(output) is int and output > 0
                      else context * 9 // 10)
    return min(limits) if limits else 65536


def input_cost(value, capacity):
    text = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    if not known_input(capacity):
        return len(text.encode('utf-8'))
    # Same coarse estimator used by asset_request_capacity: ASCII 3 chars/token,
    # non-ASCII 2 tokens/character (4 for supplementary Unicode), plus framing.
    # This is not the intermediary's tokenizer and not an exact token count.
    # Each non-ASCII BMP character accounts for two UTF-16 bytes, others four.
    if text.isascii():
        return (len(text) + 2) // 3 + 64
    ascii_count = len(text.encode('ascii', 'ignore'))
    non_ascii = len(text.encode('utf-16-le', 'surrogatepass')) - 2 * ascii_count
    return (ascii_count + 2) // 3 + non_ascii + 64


def request_cost(request, capacity):
    """Measure the provider fields only. Job metadata stays local."""
    return input_cost({k: request[k] for k in ('system', 'payload', 'response_format')}, capacity)


def prefix_end(start, end, fits):
    """Largest contiguous prefix for a monotone cost. Start is the known lower bound."""
    while start < end:
        mid = (start + end + 1) // 2
        if fits(mid):
            start = mid
        else:
            end = mid - 1
    return start


def fit_request(make, start, end, capacity, error, *, try_full=True):
    """Return the accepted request without ever reconstructing the same candidate."""
    budget = input_budget(capacity)
    accepted = None

    def fits(stop):
        nonlocal accepted
        request = make(stop)
        if request_cost(request, capacity) > budget:
            return False
        accepted = request
        return True

    if try_full and start < end and fits(end):
        return accepted
    prefix_end(start, end - 1, fits)
    if accepted is None:
        raise ValueError(error)
    return accepted
