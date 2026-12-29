"""Present provider-reported moderation evidence without copying provider prose."""
import json
import re

_CATEGORIES = {
    'sexual': '性内容', 'violence': '暴力', 'hate': '仇恨', 'self_harm': '自伤',
    'jailbreak': '越狱攻击', 'protected_material_text': '受保护的文本',
    'protected_material_code': '受保护的代码', 'profanity': '粗俗用语',
}
_LEVELS = {'low': '低风险', 'medium': '中风险', 'high': '高风险'}
_STAGES = {'input': '输入审核', 'output': '输出审核', 'unknown': '内容审核'}
_POSITIVE = re.compile(r'"filtered"\s*:\s*true\b')
_OLD_ERRORS = ('模型表示不能按原文处理，', '模型表示不能按原文处理；')


def _events(wire):
    if not isinstance(wire, str) or not wire:
        return
    if wire.lstrip().startswith('{'):
        try:
            yield json.loads(wire)
        except (ValueError, RecursionError):
            pass
        return
    for line in wire.splitlines():
        if line.startswith('data:') and _POSITIVE.search(line):
            try:
                yield json.loads(line[5:])
            except (ValueError, RecursionError):
                continue


def _rows(value):
    if isinstance(value, dict):
        yield value
    elif isinstance(value, list):
        yield from (v for v in value if isinstance(v, dict))


def _reports(event):
    if not isinstance(event, dict):
        return
    for key in ('prompt_filter_results', 'prompt_annotations'):
        for row in _rows(event.get(key)):
            yield 'input', row.get('content_filter_results')
    for row in _rows(event.get('choices')):
        yield 'output', row.get('content_filter_results')
    # HTTP and in-stream errors may not specify whether the prompt was blocked.
    for err in _rows(event.get('error')):
        param = err.get('param')
        stage = 'input' if param in ('messages', 'prompt', 'input') else 'unknown'
        for src in (err, err.get('innererror'), err.get('inner_error')):
            if isinstance(src, dict):
                yield stage, src.get('content_filter_result') or src.get('content_filter_results')


def filter_hits(wire):
    """Parse only blocked receipts. A safe prompt, detected flag or severity alone is not a hit."""
    hits = {}
    ranks = {'unknown': 0, 'low': 1, 'medium': 2, 'high': 3}
    for event in _events(wire):
        for stage, report in _reports(event):
            if not isinstance(report, dict):
                continue
            for tag, rule in report.items():
                if not isinstance(rule, dict) or rule.get('filtered') is not True:
                    continue
                key = stage, tag if tag in _CATEGORIES else 'other'
                level = rule.get('severity')
                if not isinstance(level, str) or level not in _LEVELS:
                    level = 'unknown'
                if key not in hits or ranks[level] > ranks[hits[key]]:
                    hits[key] = level
    return [{'stage': s, 'category': c, 'severity': level} for (s, c), level in hits.items()]


def notice(diagnostic, wire=None):
    if not isinstance(diagnostic, dict) or diagnostic.get('category') != 'content_restriction':
        return None
    hits = diagnostic.get('filter_hits')
    if not isinstance(hits, list):
        hits = filter_hits(wire)
    groups = {}
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        stage = _STAGES.get(str(hit.get('stage')), '内容审核')
        label = _CATEGORIES.get(str(hit.get('category')), '未列明类别')
        level = _LEVELS.get(str(hit.get('severity')))
        groups.setdefault(stage, []).append(label + ('（'+level+'）' if level else ''))
    if not groups:
        if diagnostic.get('refusal') and diagnostic.get('finish_reason') != 'content_filter':
            return '上游拒绝生成，未提供具体审核类别。'
        return '上游因内容审核中止生成，未提供具体命中类别。'
    return '上游'+'，'.join(stage+'命中'+'、'.join(items) for stage, items in groups.items())+'，已中止生成。'


def job_notice(job, load_full=None):
    if not job or job.get('status') != 'FAILED':
        return None
    # The list projection omits the transport. Only legacy generic errors
    # need an indexed lookup. New jobs already carry the specific message.
    if 'artifacts' not in job:
        if not load_full or not job.get('id') or not str(job.get('error') or '').startswith(_OLD_ERRORS):
            return None
        job = load_full(job['id'])
    artifacts = job.get('artifacts') or {}
    return notice(artifacts.get('diagnostic'), artifacts.get('transport_raw'))
