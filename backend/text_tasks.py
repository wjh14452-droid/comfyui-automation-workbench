"""Text stage contracts shared by submission, receipt inspection, Agent and retry.

Eligibility to inspect a saved receipt never authorizes a new provider call.
"""
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class Task:
    label: str
    stages: tuple[str, ...]
    # Non-empty output names identify tasks handled by reassemble_plan.
    outputs: tuple[str, ...] = ()
    bounded_repair: bool = False


TASKS = MappingProxyType({
    'source_polish': Task('原稿整理', ('draft',)),
    'arrange': Task('制作稿', ('draft',), ('draft','draft_staging','episodes')),
    'dialogue_review': Task('对白核对', ('draft',)),
    'dialogue_repair': Task('对白修正', ('draft',)),
    'dialogue_translate': Task('对白翻译', ('draft','storyboard')),
    'plan': Task('资产规划', ('plan',), ('assets','relationships','relationship_binding'), True),
    'plan_catalog': Task('资产目录', ('plan',), ('planning_staging','assets'), True),
    'plan_rel_batch': Task('场次关系', ('plan',), ('planning_staging','relationships','relationship_binding'), True),
    'plan_props': Task('道具规划', ('plan',), ('assets','prop_selection','prop_evidence_staging','planning_staging','relationships'), True),
    'plan_prop_evidence': Task('道具检查', ('plan',), ('prop_selection','prop_evidence_staging')),
    'wardrobe_review': Task('造型核对', ('plan',)),
    'asset_prompts': Task('图片提示词', ('asset_prompts',), ('asset_prompts',), True),
    'storyboard': Task('分镜', ('storyboard',), bounded_repair=True),
    'restricted_rewrite': Task('指定段改写', ('storyboard',)),
    'video_prompts': Task('视频提示词', ('video_prompts',), bounded_repair=True),
})
TEXT_TASKS = frozenset(TASKS)
TEXT_STAGES = frozenset(s for task in TASKS.values() for s in task.stages)
STAGE_TASKS = MappingProxyType({
    stage: frozenset(k for k,t in TASKS.items() if stage in t.stages) for stage in TEXT_STAGES
})
REASSEMBLY = frozenset(k for k,t in TASKS.items() if t.outputs)
BOUNDED_REPAIR = frozenset(k for k,t in TASKS.items() if t.bounded_repair)
TERMINAL = ('SUCCEEDED','FAILED','UNKNOWN','NEEDS_USER_ACTION')


def recoverable_receipt(job):
    if job.get('kind') not in REASSEMBLY:
        return False
    status, stage = job.get('status'), job.get('stage')
    if status == 'UNKNOWN':
        return bool(job.get('raw'))
    if status == 'SUCCEEDED':
        return stage == 'retained_historical'
    if status != 'FAILED':
        return False
    if stage == 'response_format':
        return True
    if job['kind'] == 'arrange' and stage in ('failed','failed_before_dispatch'):
        diagnostic = (job.get('artifacts') or {}).get('diagnostic') or {}
        return (diagnostic.get('category') == 'output_truncated'
                or '上游输出被截断：length' in str(job.get('error','')))
    from .planning_followup import terminal_relationship_truncation
    return terminal_relationship_truncation(job)


def needs_receipt_detail(kind, status, stage):
    """Conservative prefilter. The raw response and diagnostics stay out of list projections."""
    if kind == 'storyboard':
        return status in TERMINAL
    return kind in REASSEMBLY and (
        status == 'UNKNOWN' or status == 'SUCCEEDED' and stage == 'retained_historical'
        or status == 'FAILED' and (stage == 'response_format' or kind in ('arrange','plan_rel_batch'))
    )


# Local edits/reassembly are never valid model-submission kinds.
_LOCAL_STAGE = {'plan_assembly':'plan', 'storyboard_edit':'storyboard', 'storyboard_recovery':'storyboard'}


def handler(kind):
    # Episode translation belongs to the storyboard scheduler, but the draft
    # processor still owns translation, normalization and publication.
    task = TASKS.get(kind)
    return task.stages[0] if task else _LOCAL_STAGE.get(kind)
