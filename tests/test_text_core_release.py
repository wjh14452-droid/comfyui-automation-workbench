"""The standalone R52 bundle must not search for R47 source or worker code."""
import hashlib
import importlib
import json
import unittest
from pathlib import Path

from backend import native, asset_prompt_rules


class StandaloneTextCore(unittest.TestCase):
    def test_every_packaged_text_module_imports_from_the_local_bundle(self):
        core = native.CORE.resolve()
        manifest = json.loads((core.parent / 'core-manifest.json').read_bytes())
        paths = {p.name:p for p in core.glob('*.py')}
        self.assertEqual(manifest['count'], len(paths))
        self.assertEqual(set(manifest['deployed_sha256']), set(paths))
        for name, path in paths.items():
            with self.subTest(module=name):
                module = importlib.import_module(path.stem)
                self.assertEqual(Path(module.__file__).resolve(), path)
                self.assertEqual(manifest['deployed_sha256'][name], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_override_list_is_consistent_with_deployed_core(self):
        root = native.CORE.parent
        manifest = json.loads((root / 'core-manifest.json').read_bytes())
        overrides = json.loads((root / 'current-core-overrides.json').read_bytes())
        self.assertEqual(set(overrides), set(manifest['isolated_overrides']))
        for name, entry in overrides.items():
            with self.subTest(module=name):
                self.assertEqual(entry['baseline_sha256'], manifest['modules'][name])
                self.assertEqual(entry['current_sha256'], manifest['deployed_sha256'][name])
                self.assertEqual(entry['reason'], manifest['isolated_overrides'][name])

    def test_image_contract_matches_frozen_v302_rules(self):
        encoded = json.dumps(asset_prompt_rules.rules(),ensure_ascii=False,separators=(',',':'),sort_keys=True).encode()
        self.assertEqual(hashlib.sha256(encoded).hexdigest(),
                         'b12d671ec8ef569d23933f963f488c24f604ab7f2dee91d6ac0e044a4050a283')

    def test_frozen_context_and_explicit_job_precedence(self):
        from format_usable_policy import KEY, POLICY, enabled
        context={KEY:POLICY}
        self.assertTrue(enabled(context=context))
        self.assertFalse(enabled())
        self.assertFalse(enabled({'payload':context, 'versions':{}},context))
        self.assertTrue(enabled({'payload':context,'versions':context}))
