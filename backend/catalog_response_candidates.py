"""Resolve repeated catalog documents without treating design differences as format noise."""
import json
import unicodedata

from .catalog_task_contract import CatalogValidationError
from .response_json import iter_response_objects


class CatalogCandidateReview(CatalogValidationError):
    def __init__(self, review):
        self.review = review
        valid = review['valid_indices']
        message = (f'{len(valid)} 份目录通过校验，{len(review["conflicts"])} 项需要确认，原回执可直接装配。'
                   if valid else '回执中的目录候选均未通过校验，请查看各候选原因。')
        super().__init__('catalog_candidate_conflict',
                         [{'code': 'CATALOG_CANDIDATES', 'message': message}], 'review_candidates')


def supported(job):
    request = job.get('request') or {}
    return (job.get('kind') == 'plan_catalog'
            and not request.get('catalog_review_contract')
            and ((request.get('catalog_task_contract') or {}).get('mode') in ('initial', 'delta')
                 or request.get('catalog_coverage_repair') and request.get('catalog_patch_protocol')))


def _comparable(value):
    if isinstance(value, str):
        return unicodedata.normalize('NFC', value).strip().translate(str.maketrans('，；：', ',;:'))
    if isinstance(value, dict):
        return {key: _comparable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_comparable(item) for item in value]
    return value


def _same(first, other):
    # JSON preserves the distinction between e.g. a boolean and an integer.
    def token(value):
        return json.dumps(_comparable(value), ensure_ascii=False, sort_keys=True)
    return token(first) == token(other)


def _difference_rows(catalogs):
    conflicts = []
    for aid in sorted(set().union(*catalogs.values())):
        rows = {index: catalog.get(aid) for index, catalog in catalogs.items()}
        first = next(iter(rows.values()))
        if all(_same(first, row) for row in rows.values()):
            continue
        keys = _changed_fields(rows.values())
        definitions = [(row or {}).get('definition') or {} for row in rows.values()]
        definition_fields = _changed_fields(definitions) if all(isinstance(d, dict) for d in definitions) else ()
        variants = []
        for (index, row), definition in zip(rows.items(), definitions):
            changes = {key: (row or {}).get(key) for key in keys}
            if definition_fields:
                changes['definition'] = {key: definition.get(key) for key in definition_fields}
            variants.append({'index': index, 'present': row is not None, 'changes': changes})
        conflicts.append({'asset_id': aid, 'name': next(row['name'] for row in rows.values() if row),
                          'variants': variants})
    return conflicts


def _changed_fields(rows):
    rows = [row or {} for row in rows]
    return sorted(key for key in set().union(*rows)
                  if any(not _same(rows[0].get(key), row.get(key)) for row in rows[1:]))


def _assemble(documents, selections, selected):
    fields=documents[selected]
    if any(set(doc)!=set(fields) for doc in documents.values()):
        raise ValueError('目录候选字段不同，请选用单份已通过的目录。')
    delta = {field: [] for field in fields}
    for field in delta:
        by_index = {}
        for index, doc in documents.items():
            by_id = {}
            for row in doc[field]:
                if not isinstance(row,dict) or not isinstance(row.get('asset_id'),str):
                    raise ValueError('目录候选未按资产编号记录，请选用单份已通过的目录。')
                by_id.setdefault(row['asset_id'], []).append(row)
            by_index[index] = by_id
        for aid in dict.fromkeys(aid for by_id in by_index.values() for aid in by_id):
            index = selections.get(aid, selected)
            delta[field].extend(by_index[index].get(aid, ()))
    return delta


def resolve(raw, parse, selection=None):
    """Validate each document with the normal catalog entry point and preserve the original receipt."""
    documents, results, catalogs = {}, {}, {}
    invalid = []
    count = 0
    for count, document in enumerate(iter_response_objects(raw), 1):
        try:
            result = parse(json.dumps(document, ensure_ascii=False))
        except (TypeError, ValueError, KeyError) as exc:
            invalid.append({'index': count, 'error': str(exc)[:480]})
            continue
        documents[count] = document
        results[count] = result
        catalogs[count] = {asset['asset_id']: asset for asset in result['frozen']['catalog']}
    conflicts = _difference_rows(catalogs) if len(catalogs) > 1 else []
    review = {'root_count': count, 'valid_indices': list(results), 'invalid': invalid, 'conflicts': conflicts}
    if not results:
        raise CatalogCandidateReview(review)
    first = next(iter(results))
    selected = first
    per_asset = None
    if type(selection) is int:
        if selection not in results:
            raise ValueError('选择的目录未通过校验。')
        selected = selection
    elif isinstance(selection, dict):
        expected_ids = {item['asset_id'] for item in conflicts}
        if set(selection) != expected_ids or any(type(index) is not int or index not in results for index in selection.values()):
            raise ValueError('请为每个有差异的资产选择一个已通过校验的版本。')
        per_asset = selection
    elif conflicts:
        raise CatalogCandidateReview(review)
    result = results[selected]
    if per_asset:
        assembled = _assemble(documents, per_asset, first)
        result = parse(json.dumps(assembled, ensure_ascii=False))
        actual = {asset['asset_id']: asset for asset in result['frozen']['catalog']}
        expected = {aid: catalogs[per_asset.get(aid, first)].get(aid)
                    for aid in set().union(*(c.keys() for c in catalogs.values()))}
        if not _same(actual, {key: row for key, row in expected.items() if row is not None}):
            raise ValueError('所选资产组合会改变其他目录引用，请核对归属和适用范围。')
    result['catalog_response_resolution'] = {
        'root_count': count, 'valid_indices': list(results),
        'selected_index': selected if not per_asset else None,
        'selected_assets': per_asset or {}, 'original_raw_preserved': True}
    return result
