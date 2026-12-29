"""Canonical input to the ranking stage; reference bookkeeping is not evidence text."""
import copy
import json
import re


def _strip_bookkeeping(value):
    if isinstance(value,list):
        return [_strip_bookkeeping(row) for row in value]
    if not isinstance(value,dict):return value
    excluded={'evidence_paragraph_ids','source_evidence_ids','episode_ids','phases',
              'independent_image_required'}
    result={}
    for key,item in value.items():
        if key in excluded:continue
        if key=='evidence':
            # Preserve actual plot facts if supplied in the catalog; discard
            # IDs pointing to source text that ranking already receives.
            values=item if isinstance(item,list) else [item]
            facts=[r for r in values if not (isinstance(r,str) and re.fullmatch(r'(?:EP[0-9]+:)?P[0-9]+(?:-P[0-9]+)?',r))]
            if facts:result[key]=facts
            continue
        clean=_strip_bookkeeping(item)
        if key=='usage_rules' and not clean:continue
        result[key]=clean
    return result


def candidates(catalog):
    result=[]
    for row in catalog:
        if row.get('asset_type')!='PROP':continue
        item=copy.deepcopy(row)
        definition=item.get('definition')
        if isinstance(definition,str):
            try:item['definition']=json.loads(definition)
            except ValueError:pass
        result.append(_strip_bookkeeping(item))
    return sorted(result,key=lambda row:row['asset_id'])


def _legacy_ranking_key(catalog, episodes):
    from .planning_batches import digest
    return digest(['prop-ranking-input-v2', candidates(catalog),
                   [(e['id'],e['text']) for e in episodes]])


def _v3_ranking_key(catalog, episodes):
    from .catalog_evidence import evidence_lists
    from .missing_look import definition
    from .native import structure
    from .planning_batches import digest

    refs=set()
    names=set()
    for asset in catalog:
        if asset.get('asset_type')!='PROP':continue
        fields=definition(asset)
        aliases=fields.get('aliases')
        labels=[asset.get('name'),fields.get('source_name'),*(aliases if isinstance(aliases,list) else [])]
        names.update(name.strip().casefold() for name in labels if isinstance(name,str) and len(name.strip())>=2)
        refs.update(ref for _, values in evidence_lists(asset) for ref in values if ':' in ref)
    relevant=[]
    ref_episodes={ref.split(':',1)[0] for ref in refs}
    for episode in episodes:
        eid=episode['id']
        text=episode['text']
        folded=text.casefold()
        if eid not in ref_episodes and not any(name in folded for name in names):
            continue
        by_paragraph=structure(text)['blocks']
        for block in by_paragraph:
            fact=block.get('text','').strip()
            if fact and (eid+':'+block['id'] in refs or any(name in fact.casefold() for name in names)):
                relevant.append((eid,fact))
    return digest(['prop-ranking-input-v3',candidates(catalog),relevant])


# Explicit source links only: not a semantic guess based on a shared place.
_CONTINUATION=re.compile(r'接续上集|承接上集|接上集|续上集|上集接续|接上一集|continues? (?:from )?(?:the )?(?:last|previous) episode',re.I)
_CARRY_WORD=re.compile(r'(?:它|这[一把件个封枚份张本条块]|那[一把件个封枚份张本条块]|该物|此物|其上|其内|\bit\b|\bthis item\b|\bthat item\b|\bthe object\b)',re.I)
_ACTION_KINDS={'action','context','narration','unknown'}


def ranking_key(catalog, episodes):
    """Hash named/issued evidence plus source-bound action continuity.

    An unrelated earlier dialogue or an unconnected episode does not
    invalidate a selection. At an evidence anchor, following actions in
    that same source scene carry context until a scene break or an unrelated
    dialogue. A catalog-issued episode scope without precise paragraphs is
    itself a source association; retain that episode's action facts.
    """
    from .catalog_evidence import evidence_lists
    from .missing_look import definition
    from .native import structure
    from .planning_batches import digest
    names=set();refs=set();scope=set()
    for asset in catalog:
        if asset.get('asset_type')!='PROP':continue
        fields=definition(asset);aliases=fields.get('aliases')
        names.update(name.strip().casefold() for name in [
            asset.get('name'),fields.get('source_name'),*(aliases if isinstance(aliases,list) else [])
            ] if isinstance(name,str) and len(name.strip())>=2)
        refs.update(ref for _,values in evidence_lists(asset) for ref in values if ':' in ref)
        usage=fields.get('usage_rules') or {}
        if isinstance(usage,dict):
            scope.update(eid for eid in usage.get('episode_ids',[]) if isinstance(eid,str))
    relevant=[];carry=False
    ref_episodes={ref.split(':',1)[0] for ref in refs}
    for episode in episodes:
        eid=episode['id'];text=episode['text']
        if (eid not in scope and eid not in ref_episodes and
            not any(name in text.casefold() for name in names) and
            not (carry and _CONTINUATION.search(text))):
            carry=False
            continue
        rows=structure(text)['blocks']
        def direct(b):
            return eid+':'+b['id'] in refs or any(name in b.get('text','').casefold() for name in names)
        has_direct=any(direct(b) for b in rows)
        fallback=eid in scope and not has_direct
        forward=carry and any(b.get('same_scene_as_previous_episode') is True or
               _CONTINUATION.search(str(b.get('text') or '')) for b in rows[:3])
        carry=False;started=False
        for block in rows:
            kind=block.get('kind');fact=block.get('text','').strip()
            if not fact:continue
            linked=direct(block)
            explicit_continuation=bool(block.get('same_scene_as_previous_episode') is True or _CONTINUATION.search(fact))
            if kind=='episode':continue
            if kind=='scene':
                if linked or (forward and not started and explicit_continuation):
                    carry=True
                    relevant.append((eid,fact))
                else:
                    carry=False
                started=True
                continue
            if forward and not started:
                carry=True
            started=True
            if linked:
                relevant.append((eid,fact));carry=True
            elif fallback and kind in _ACTION_KINDS:
                relevant.append((eid,fact));carry=True
            elif carry and (kind in _ACTION_KINDS or _CARRY_WORD.search(fact)):
                relevant.append((eid,fact))
            elif kind=='dialogue':
                carry=False
    return digest(['prop-ranking-input-v4',candidates(catalog),relevant])


def compatible_ranking_key(key,catalog,episodes):
    """Past completed/staged results have no extra historical context hash.
    Keep compatible v2/v3 only until an actual edit with both inputs available.
    """
    return (key==ranking_key(catalog,episodes) or key==_legacy_ranking_key(catalog,episodes)
            or key==_v3_ranking_key(catalog,episodes))


def selection_current(project,catalog):
    selection=project.get('prop_selection') or {}
    if selection.get('ranking_input_key'):
        return compatible_ranking_key(selection['ranking_input_key'],catalog,project['episodes'])
    from .auto_workflow import prop_catalog_fingerprint
    return selection.get('catalog_fingerprint')==prop_catalog_fingerprint(catalog)


def retain_legacy_key(project,before):
    selection=project.get('prop_selection')
    episodes=project.get('episodes') or []
    if selection and selection_current(project,before):
        # Record the richer previous input before replacing the catalog, so
        # actual relevant continuation/ownership scope changes invalidate it.
        selection['ranking_input_key']=ranking_key(before,episodes)
    staged=project.get('prop_evidence_staging')
    if staged and compatible_ranking_key(staged.get('input_key'),before,episodes):
        staged['input_key']=ranking_key(before,episodes)


def migrate_evidence_stage(project,catalog):
    stage=project.get('prop_evidence_staging')
    if stage and compatible_ranking_key(stage.get('input_key'),catalog,project['episodes']):
        stage['input_key']=ranking_key(catalog,project['episodes'])
    return stage


SPARSE_FACTS = 'R52_PROP_POSITIVE_EVIDENCE_V1'
_EMPTY_FACT = re.compile(r'本批无证据[。.!！]?\Z')


def identity_cards(items):
    """Scan every identity against the full text. Image design stays in the catalog."""
    result = []
    for item in items:
        fields = item.get('definition')
        fields = fields if isinstance(fields, dict) else {}
        name = item.get('name') or fields.get('source_name') or ''
        card = {'asset_id': item['asset_id'], 'name': name}
        names = []
        for value in (fields.get('source_name'), fields.get('aliases'), item.get('aliases')):
            for label in value if isinstance(value, list) else [value]:
                if isinstance(label, str) and label.strip() and label not in names and label != name:
                    names.append(label)
        if names:
            card['aliases'] = names
        desc = item.get('description') or fields.get('description')
        if desc and desc != name:
            card['description'] = desc
        if item.get('parent_asset_id'):
            card['parent_asset_id'] = item['parent_asset_id']
        result.append(card)
    return result


def sparse_reply(obj, payload, episode_ids):
    """The compact wire result may omit negatives only with explicit scope confirmation."""
    expected = payload['batch_episode_ids']
    if (not isinstance(obj, dict) or obj.get('checked_episode_ids') != expected
            or list(episode_ids) != expected or not expected or len(set(expected)) != len(expected)
            or obj.get('no_other_evidence') is not True):
        raise ValueError('道具事实回执未确认本批全部集数或剩余候选，不能作为完整结果。')
    facts = obj.get('facts')
    if not isinstance(facts, list):
        raise ValueError('缺少本批道具事实列表。')
    ids = [card['asset_id'] for card in payload['candidates']]
    index = {}
    for row in facts:
        aid = row.get('asset_id') if isinstance(row,dict) else None
        if not isinstance(aid,str) or aid not in ids or aid in index:
            raise ValueError('道具事实编号重复或不在本批候选范围内。')
        text = row.get('facts')
        if not isinstance(text,str) or not text.strip():
            raise ValueError('道具事实为空。')
        index[aid] = text
    # Expand the model's explicit group negative on the local side only. The
    # existing publication and receipt-recovery checks still require every ID.
    return [{'asset_id':aid,'facts':index.get(aid,'本批无证据')} for aid in ids]


def ranking_evidence(batches):
    """A bare negative has no rank signal. Keep qualifications, even negative ones."""
    return [{'episode_ids':b['episode_ids'],
             'facts':[x for x in b['facts'] if not _EMPTY_FACT.fullmatch(x['facts'].strip())]}
            for b in batches]


def missing_source_quotes(project, catalog, evidence):
    """Cross-check omitted IDs with their primary catalog citations, by original ID.

    Do not infer physical presence from a reference or a mention. The ranker sees
    the exact cited text. Never quote design/setting metadata as source action.
    """
    by_episode = {}
    for group in evidence:
        positives = {x['asset_id'] for x in group['facts']}
        for eid in group['episode_ids']:
            by_episode[eid] = positives
    wanted = {}
    for item in catalog:
        if item.get('asset_type') != 'PROP':
            continue
        aid = item['asset_id']
        refs = item.get('evidence')
        if not isinstance(refs, list):
            continue
        for ref in refs:
            if not isinstance(ref, str) or ':' not in ref:
                continue
            eid, para = ref.split(':', 1)
            if eid in by_episode and aid not in by_episode[eid]:
                wanted.setdefault(eid, {}).setdefault(para, set()).add(aid)
    quotes = []
    if wanted:
        from . import native
        for ep in project['episodes']:
            eid = ep['id']
            if eid not in wanted:
                continue
            script = json.loads(native._draft_row(eid, native._row_spec(project, ep))['draft'])
            for block in script['blocks']:
                owners = wanted[eid].get(block['id'])
                if owners and block['text'].strip():
                    quotes.append([eid+':'+block['id'], sorted(owners), block['text'].strip()])
    return quotes
