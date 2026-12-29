"""Resolve only lossless spelling variants of explicitly issued relationships."""
from collections import defaultdict
import re

from .missing_look import definition, look_options
from .daily_wardrobe_stages import defaults, daily_stage, before_start


# Only the person-counter seam varies. Outfit/suffix, including numbered
# variants, must match verbatim. Never fold an arbitrary asset name.
_ID = re.compile(r"((?:LOOK_)?[A-Z]+)_?([0-9]{1,10})(_[A-Z0-9_]+)?")

def _key(value):
    m = _ID.fullmatch(value) if isinstance(value, str) else None
    if m:
        return m[1], int(m[2]), m[3]


class SceneReferences:
    def __init__(self, catalog, episodes):
        self.rows = {item['asset_id']: item for item in catalog}
        self.variants = defaultdict(set)
        for ref, row in self.rows.items():
            if (key := _key(ref)):
                self.variants[row['asset_type'], key].add(ref)
        self.by_person = look_options(catalog)
        self.defaults = defaults(catalog, sorted(episodes))

    def resolve(self, value, kind, eid, owner=None):
        if not isinstance(value, str) or value in self.rows:
            return value
        options = self.variants.get((kind, _key(value)), ())
        if len(options) != 1:
            return value
        ref = next(iter(options))
        # The spelling is unique, but it might have been issued only for a
        # different episode. Never extend a frozen asset's scope by spelling.
        row = self.rows[ref]
        rules = definition(row).get('usage_rules') or {}
        allowed = rules.get('episode_ids') if isinstance(rules, dict) else None
        if kind == 'LOOK':
            if ref not in self.by_person.get(owner, ()):
                return value
            default = self.defaults.get(eid, {}).get(owner)
            if not default and before_start(row, eid):
                return value
            if daily_stage(row) and default:
                return ref if ref == default else value
        if allowed and (not isinstance(allowed, list) or eid not in allowed):
            return value
        return ref

    def normalize_scene(self, eid, scene):
        audit = []
        def mapped(value, kind, owner=None):
            ref = self.resolve(value, kind, eid, owner)
            if ref != value:
                key = {'CHARACTER':'person_ref', 'LOOK':'look_ref',
                       'LOCATION':'location_ref', 'PROP':'prop_ref'}[kind]
                audit.append({'operation':'normalize_' + key[:-4] + '_id_spelling',
                              'episode_id':eid, 'scene_id':scene.get('scene_id'),
                              'original':value, key:ref})
            return ref

        def refs(obj, name, kind, owner=None):
            values = obj.get(name)
            if isinstance(values, list):
                obj[name] = [mapped(v, kind, owner) for v in values]

        refs(scene, 'location_refs', 'LOCATION')
        refs(scene, 'prop_refs', 'PROP')
        for loc in scene.get('location_evidence') or ():
            if isinstance(loc,dict) and 'location_ref' in loc:
                loc['location_ref'] = mapped(loc['location_ref'], 'LOCATION')
        for row in scene.get('people') or ():
            if not isinstance(row,dict) or not isinstance(row.get('person_ref'), str):
                continue
            row['person_ref'] = mapped(row['person_ref'], 'CHARACTER')
            refs(row, 'look_refs', 'LOOK', row['person_ref'])
            refs(row, 'location_refs', 'LOCATION')
        return audit

    def normalize_look_targets(self, eid, entry, writable):
        """Normalize the accompanying LOOK claim under the same visual permit.

        A gap's free-text name is never a person ID. Only a unique issued ID
        already visible in every cited, writable scene may be substituted.
        """
        from .planning_followup import scene_scope
        scenes = {s['scene_id']: s for s in entry['scenes']}
        proof = []
        for claim in entry.get('unresolved') or ():
            if not isinstance(claim, dict) or claim.get('kind') != 'MISSING_LOOK':
                continue
            original = claim.get('target_ref')
            owner = self.resolve(original, 'CHARACTER', eid)
            if owner == original or claim.get('target_person_ref') not in (None, '', original, owner):
                continue
            affected = scene_scope(eid, entry, [claim])
            if not affected or (writable is not None and not set(affected) <= writable):
                continue
            if not all(any(person.get('person_ref') == owner and person.get('presence_type') == 'visible'
                           for person in scenes[sid].get('people', ())) for sid in affected):
                continue
            claim['target_ref'] = owner
            if claim.get('target_person_ref') == original:
                claim['target_person_ref'] = owner
            proof.append({'operation':'normalize_missing_look_target', 'original':original,
                          'person_ref':owner, 'episode_id':eid, 'scene_ids':sorted(affected)})
        return proof
