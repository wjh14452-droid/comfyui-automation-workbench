"""Remaining work established by a published text receipt."""


def remaining(job):
    if not job.get('published'):
        return {}
    technical = job.get('technical') or {}
    artifacts = job.get('artifacts') or {}
    missing = {}
    for coverage_key, missing_key in (
        ('prompt_coverage', 'missing_asset_ids'),
        ('evidence_coverage', 'missing_asset_ids'),
        ('relationship_coverage', 'missing_episode_ids'),
        ('expansion_coverage', 'missing_segment_ids'),
    ):
        coverage = (job.get(coverage_key) or technical.get(coverage_key)
                    or artifacts.get(coverage_key) or {})
        ids = coverage.get(missing_key)
        if ids:
            missing[missing_key] = list(ids)
    preserved = (technical.get('prompt_coverage') or job.get('prompt_coverage') or {}).get('preserved_asset_ids')
    if preserved:
        missing['preserved_asset_ids'] = list(preserved)
    catalog_pending = (job.get('catalog_coverage') or {}).get('pending_count')
    if catalog_pending:
        missing['pending_catalog_count'] = catalog_pending
    if (job.get('draft_coverage') or {}).get('complete') is False:
        missing['draft_incomplete'] = True
    validation = technical.get('validation') or {}
    if job.get('unresolved_validation') or validation.get('ready') is False:
        missing['planning_validation_incomplete'] = True
    return missing
