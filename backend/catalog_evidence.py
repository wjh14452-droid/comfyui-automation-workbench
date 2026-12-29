"""Canonicalize structured source references without changing source text or identity."""
import re
from .snapshot_copy import copy_data

_PARAGRAPH = re.compile(r'P([0-9]+)')


def resolve_reference(ref, blocks):
    if not isinstance(ref, str) or ':' not in ref:
        return None
    episode, paragraph = ref.split(':', 1)
    rows = blocks.get(episode, {})
    if paragraph in rows:
        return ref
    match = _PARAGRAPH.fullmatch(paragraph)
    if not match:
        return None
    number = int(match[1])
    matches = [pid for pid in rows if _PARAGRAPH.fullmatch(pid) and int(pid[1:]) == number]
    return episode + ':' + matches[0] if len(matches) == 1 else None


def is_reference(ref):
    return isinstance(ref, str) and ref.startswith('EP') and ':' in ref


def evidence_lists(value, path=()):
    """Yield the path and value of each structured evidence list."""
    if isinstance(value, dict):
        for key, child in value.items():
            if key in ('evidence', 'evidence_paragraph_ids', 'source_evidence_ids') and isinstance(child, list):
                yield path + (key,), child
            elif isinstance(child, (dict, list)):
                yield from evidence_lists(child, path + (key,))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            if isinstance(child, (dict, list)):
                yield from evidence_lists(child, path + (index,))


def _install_declared_scope(asset, episodes):
    """Move typed scope fields from a decoded extension into their canonical home."""
    outer = asset.get('usage_rules')
    if not isinstance(outer, dict) or not isinstance(asset.get('definition'), dict):
        return []
    design = asset['definition']
    inner = design.get('usage_rules')
    if inner is None:
        inner = {}
    if not isinstance(inner, dict):
        raise ValueError(f"{asset.get('asset_id')} 的 definition.usage_rules 格式冲突。")
    from .catalog_contract import USAGE
    fields = []
    for key, value in list(outer.items()):
        spec = USAGE['properties'].get(key)
        if not spec or key.startswith('_'):
            continue
        types = {option.get('type') for option in spec.get('anyOf', [spec])}
        is_list = 'array' in types
        valid = (isinstance(value, list) and all(isinstance(item, str) for item in value)
                 if is_list else isinstance(value, str))
        if value is None and 'null' in types:
            del outer[key]
            fields.append(key)
            continue
        if not valid:
            raise ValueError(f"{asset.get('asset_id')} 的 usage_rules.{key} 类型错误。")
        prior = inner.get(key)
        identical = prior == value or (is_list and isinstance(prior, list)
                    and all(isinstance(x, str) for x in prior) and set(prior) == set(value))
        if prior is not None and not identical:
            raise ValueError(f"{asset.get('asset_id')} 的内外层 usage_rules.{key} 不一致。")
        if key == 'episode_ids' and episodes and set(value) - episodes and not identical:
            raise ValueError(f"{asset.get('asset_id')} 的外层适用集数超出本批原稿。")
        if prior is None:
            inner[key] = value
        del outer[key]
        fields.append(key)
    if fields:
        design['usage_rules'] = inner
        if not outer:
            del asset['usage_rules']
    return fields


def normalize_catalog_evidence(candidate, sources):
    """Normalize evidence IDs and the placement of explicitly declared scope."""
    from .missing_look import _source_blocks
    blocks = _source_blocks(sources)
    result = copy_data(candidate)
    audit, unresolved = [], []
    for path, refs in evidence_lists(result):
        location = 'catalog' + ''.join(f'[{part}]' if isinstance(part, int) else '.' + part for part in path)
        for index, ref in enumerate(refs):
            if not is_reference(ref):
                continue
            canonical = resolve_reference(ref, blocks)
            entry = {'path': f'{location}[{index}]', 'original': ref}
            if canonical is None:
                unresolved.append(entry)
            elif canonical != ref:
                refs[index] = canonical
                audit.append({'code': 'catalog_evidence_id_normalized', **entry, 'canonical': canonical})
    episodes = set(blocks)
    for asset in result.get('new_assets', []) if isinstance(result, dict) else ():
        if isinstance(asset, dict):
            moved = _install_declared_scope(asset, episodes)
            if moved:
                audit.append({'code': 'asset_usage_scope_normalized', 'asset_id': asset.get('asset_id'),
                              'fields': moved})
    return result, audit, unresolved


def reference_issues(unresolved, project_sources):
    """Group all locations of each invalid reference, then classify against the full draft."""
    from .missing_look import _source_blocks
    blocks = _source_blocks(project_sources)
    issues = {}
    for row in unresolved:
        ref = row['original']
        canonical = resolve_reference(ref, blocks)
        key = canonical or ref
        if key not in issues:
            code, message = (
                ('EVIDENCE_OUTSIDE_BATCH', '证据编号超出本批范围')
                if canonical else ('EVIDENCE_NOT_FOUND', '证据编号在确认稿中不存在')
            )
            issues[key] = {'code': code, 'original': key, 'paths': [],
                           'message': message + '：' + key}
        issues[key]['paths'].append(row['path'])
    return list(issues.values())


def assert_repair_progress(previous, current):
    """Do not charge for the same unresolved obligations with unchanged source scope."""
    if not previous.get('catalog_coverage_repair') or not current.get('catalog_coverage_repair'):
        return
    # A corrected source projection is a material change; permit the first request
    # built with it, but never repeatedly send that same unresolved projection.
    def source_refs(request):
        return {eid+':'+pid for eid,ids in request['catalog_coverage_repair'].get('source_ids',{}).items() for pid in ids}
    if source_refs(current)-source_refs(previous):
        return

    def obligations(request):
        rows = request['payload'].get('technical_issues', [])
        return {(row.get('code'), row.get('asset_id'), tuple(sorted(row.get('episode_ids') or [])),
                 tuple(sorted(row.get('source_evidence_ids') or []))) for row in rows}

    old, new = obligations(previous), obligations(current)
    if old and old <= new:
        raise ValueError('目录补缺无进展：同一证据范围内的缺项未减少，已阻止重复发送；请检查候选和缺项证据。')
    if not old and previous.get('candidate_before_patch') == current.get('candidate_before_patch'):
        raise ValueError('目录补缺无进展：候选及证据范围未变化，已阻止重复发送。')
