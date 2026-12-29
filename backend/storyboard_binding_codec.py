"""Per-request short binding labels; persisted source and project IDs remain canonical."""
from .snapshot_copy import copy_data
import json
import re

_SOURCE_TEXT_KEYS = {'text', 'original_text', 'confirmed_text', 'source_text'}


def mapping(request):
    is_plan = request.get('plan_contract') == 'R52_LOCKED_STORYBOARD_PLAN_V1'
    is_expansion = request.get('response_contract') == 'R52_VIDEO_PROMPT_RESPONSE_V3'
    if not (is_plan or is_expansion):
        return {}
    refs=set()
    def collect(value):
        if isinstance(value,dict):
            ref=value.get('binding_ref')
            if isinstance(ref,str) and ref.startswith('BIND_'):refs.add(ref)
            for item in value.values():collect(item)
        elif isinstance(value,list):
            for item in value:collect(item)
    collect(request.get('payload',{}))
    refs=sorted(refs)
    if not refs:
        return {}
    serialized = json.dumps(request,ensure_ascii=False,sort_keys=True)
    # One scan reserves short labels even inside literal dialogue or retained receipts.
    used = set(re.findall(r'(?<![A-Za-z0-9_])BIND_[QWZXK][0-9]+(?![A-Za-z0-9_])',serialized)) if 'BIND_Q' in serialized else set()
    for prefix in ('BIND_Q','BIND_W','BIND_Z','BIND_X','BIND_K'):
        aliases=[prefix+str(i+1) for i in range(len(refs))]
        if used.isdisjoint(aliases):
            return dict(zip(refs, aliases))
    # Very unusual collisions fall back to the existing canonical protocol.
    return {}


def _translator(labels):
    pattern = re.compile(r'(?<![A-Za-z0-9_])(?:' + '|'.join(
        re.escape(k) for k in sorted(labels, key=len, reverse=True)) + r')(?![A-Za-z0-9_])')

    def translate(text):
        if type(text) is not str or 'BIND_' not in text:
            return text
        return labels[text] if text in labels else pattern.sub(lambda m: labels[m[0]], text)
    return translate


def _walk(value, translate):
    if isinstance(value, dict):
        return {k: copy_data(v) if k in _SOURCE_TEXT_KEYS else _walk(v, translate) for k,v in value.items()}
    if isinstance(value, list):
        return [_walk(item, translate) for item in value]
    return translate(value)


def outgoing(request):
    labels = mapping(request)
    if not labels:
        return request
    translate = _translator(labels)
    # The two translated trees already own their data. Clone only untouched metadata.
    result = copy_data({k:v for k,v in request.items() if k not in ('payload','system','response_format')})
    result['system'] = translate(request.get('system',''))
    result['payload'] = _walk(request.get('payload',{}), translate)
    if 'response_format' in request:
        result['response_format'] = _walk(request['response_format'], translate)
    return result


def restore(request, value):
    """Idempotently restore complete IDs in completed or retained partial text."""
    labels = mapping(request)
    if not labels:
        return value
    return _translator({short:original for original,short in labels.items()})(value)
