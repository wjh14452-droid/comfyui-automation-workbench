"""Structured per-scene presence with narrowly scoped legacy compatibility."""
VALID = frozenset(("visible", "offscreen", "mentioned"))
HISTORICAL_OFFSCREEN = "仅在入户门外画外说话，本段不出镜；不将其放入客厅画面。"

def presence_type(person):
    value = person.get("presence_type")
    if value is not None:
        return value if isinstance(value,str) and value in VALID else None
    rule = person.get("presence_rule")
    if rule in ("offscreen", HISTORICAL_OFFSCREEN):
        return "offscreen"
    if rule == "mentioned":
        return "mentioned"
    if rule == "visible":
        return "visible"
    return None

def normalize_relationships(relationships):
    import copy
    result=copy.deepcopy(relationships)
    for entry in result.get("episodes", {}).values():
        if not isinstance(entry,dict): continue
        for scene in entry.get("scenes", []):
            if not isinstance(scene,dict): continue
            for person in scene.get("people", []):
                if isinstance(person,dict) and "presence_type" not in person:
                    value=presence_type(person)
                    if value in ("offscreen", "mentioned"): person["presence_type"]=value
                if isinstance(person,dict) and presence_type(person)=="mentioned":
                    person["look_refs"]=[]
                    person["location_refs"]=[]
    return result
