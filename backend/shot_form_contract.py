"""Shared visual exceptions for the exact action that changes a form.

The timeline stays single-valued for dialogue. A shot on a transition may
include its outgoing visual identity only together with the incoming one.
"""
RULE = ('形态按本镜原文段号选择。form_transitions 列出实际变化的动作段，'
        '该段可只拍变化后的形态，连续拍变化时才同时绑定前后形态，表现同一人，'
        '不增加第二个人或第二个声源。其他段落严格按 look_paragraphs。')


def transitions(payload):
    from .missing_look import definition
    from . import scene_timeline
    witnessed_changes=scene_timeline.witnessed_changes
    _form_vocabulary=getattr(scene_timeline,'_form_vocabulary',scene_timeline._forms)
    scenes = ((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('scenes') or ()
    if not any(s.get('source_form_windows') for s in scenes):
        return {}
    actions = {r.get('paragraph_id'):r.get('text') or '' for r in payload.get('source_units',())
               if r.get('kind')=='action' and not r.get('analysis_only') and not r.get('uncertain')}
    assets = {r.get('asset_id'):r for r in payload.get('asset_roster',()) if isinstance(r,dict)}
    result = {}
    preceding = {}
    for scene in scenes:
        anchor=preceding.get(scene.get('return_to'))
        preceding[scene.get('scene_id')]=scene
        evidence=list(scene.get('people',()))
        if (anchor and anchor.get('time_layer')==scene.get('time_layer')=='PRESENT'
                and len(scene.get('location_refs') or ())==1
                and anchor.get('location_refs')==scene['location_refs']):
            evidence.extend(anchor.get('people',()))
        groups = {}
        for row in scene.get('source_form_windows') or ():
            ref=row['person_ref']
            d=definition(assets.get(ref,{}))
            if d.get('form_identity') and d.get('source_name') and d.get('visual_form'):
                groups.setdefault((d['form_identity'],d['source_name']),{})[ref]=set(row['source_paragraph_ids'])
        for (_,label),spans in groups.items():
            if len(spans)!=2:continue
            vocab={ref:_form_vocabulary(assets[ref]) for ref in spans}
            previous=None
            for pid in scene.get('source_paragraph_ids',()):
                active=[ref for ref,span in spans.items() if pid in span]
                current=active[0] if len(active)==1 else None
                if previous and current and previous!=current and pid in actions:
                    # A transition must agree with both the numbered intervals
                    # and a witnessed change in the original action.
                    if witnessed_changes(actions[pid],label,vocab,(),pid,evidence)=={current}:
                        result[scene['scene_id'],pid,previous]=current
                previous=current
    return result


def cast_permits(edges, scene_ids, paragraph_ids, eligible):
    return [dict(paragraph_id=pid,from_ref=old,to_ref=new)
            for (scene,pid,old),new in sorted(edges.items())
            if scene in scene_ids and pid in paragraph_ids and {old,new}<=eligible]
