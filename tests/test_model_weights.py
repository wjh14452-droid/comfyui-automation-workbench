import hashlib
from io import BytesIO
from pathlib import Path
import json
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import model_weights as weights


def part(data, name):
    return {"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


class Reply(BytesIO):
    def __init__(self, data, offset=0):
        super().__init__(data[offset:])
        self.status = 206 if offset else 200
        self.headers = {"Content-Length": str(len(data) - offset),
                        "Content-Range": f"bytes {offset}-{len(data)-1}/{len(data)}"}

    def geturl(self):
        return "https://example.invalid/test"


class ModelWeights(unittest.TestCase):
    def test_exact_catalog(self):
        files = weights.CATALOG["files"]
        template_dir = weights.ROOT / 'addons/h3_tail'
        flows = json.loads((template_dir / '本地工作流.json').read_text('utf-8'))
        for flow in flows:
            expected = set(re.findall(r'[\w.-]+\.safetensors', json.dumps(flow)))
            actual = {Path(r['path']).name for r in files if r['group'] == flow['kind']}
            self.assertEqual(expected, actual)
        self.assertEqual(len(files), len({r['path'] for r in files}))
        for row in files:
            self.assertRegex(row['sha256'], r'^[a-f0-9]{64}$')
            if row.get('assets'):
                self.assertEqual(sum(i['size'] for i in row['assets']), row['size'])
                self.assertEqual(row['license'], 'Apache-2.0')
            if row.get('bundled'):
                self.assertTrue(weights.matches(weights.ROOT / row['bundled'], row))

    def test_resume_and_merge(self):
        a, b = b"first", b"second"
        row = dict(part(a+b, 'demo'), assets=[part(a,'a'), part(b,'b')])
        with TemporaryDirectory() as root:
            dst = Path(root) / 'demo'
            pending = dst.with_name(f".demo.{row['sha256'][:12]}.partial")
            pending.write_bytes(a+b[:2])
            with patch.object(weights.request, 'urlopen', return_value=Reply(b, 2)) as opened:
                weights.install(row, dst)
            opened.assert_called_once()
            req = opened.call_args.args[0]
            self.assertTrue(req.full_url.endswith('/b'))
            self.assertEqual(req.headers["Range"], "bytes=2-")
            self.assertEqual(dst.read_bytes(), a+b)
            self.assertFalse(pending.exists())

    def test_interrupted_response_resumes(self):
        data = b"complete"
        row = dict(part(data, "demo"), source="https://huggingface.co/example")
        interrupted = Reply(data[:4])
        interrupted.headers["Content-Length"] = str(len(data))
        with TemporaryDirectory() as root:
            path = Path(root) / "demo"
            with patch.object(weights.request, "urlopen", side_effect=[interrupted, Reply(data, 4)]) as opened:
                with patch.object(weights.time, "sleep"):
                    weights.install(row, path)
            self.assertEqual(opened.call_args.args[0].headers["Range"], "bytes=4-")
            self.assertEqual(path.read_bytes(), data)

    def test_unexpected_range_never_writes(self):
        data = b"complete"
        row = dict(part(data, "demo"), source="https://huggingface.co/example")
        with TemporaryDirectory() as root:
            path = Path(root) / "demo"
            with patch.object(weights.request, "urlopen", return_value=Reply(data, 2)):
                with self.assertRaises(ValueError):
                    weights.install(row, path)
            self.assertFalse(path.exists())

    def test_existing_file_is_untouched(self):
        with TemporaryDirectory() as root:
            path = Path(root) / 'demo'
            path.write_bytes(b"existing")
            with self.assertRaises(FileExistsError):
                weights.install(part(b"new", 'demo'), path)
            self.assertEqual(path.read_bytes(), b'existing')

    def test_corruption_blocks_publication(self):
        row = dict(part(b"real", 'demo'), source="https://huggingface.co/example")
        with TemporaryDirectory() as root:
            path = Path(root) / 'demo'
            with patch.object(weights.request,'urlopen',return_value=Reply(b'fake')):
                with self.assertRaises(ValueError):
                    weights.install(row, path)
            self.assertFalse(path.exists())

    def test_restricted_group_requires_authorization_for_download(self):
        with TemporaryDirectory() as root:
            (Path(root)/'main.py').touch()
            with patch.object(weights, 'install') as install:
                self.assertEqual(weights.main(['--comfy', root, '--group', 'image']), 1)
                self.assertEqual(install.call_count, 1)
                self.assertEqual(install.call_args.args[0]['license'], 'Apache-2.0')

    def test_check_is_read_only(self):
        with TemporaryDirectory() as root:
            (Path(root)/'main.py').touch()
            with patch.object(weights, 'install') as install:
                self.assertEqual(weights.main(['--comfy', root, '--group', 'image', '--check']), 1)
                install.assert_not_called()
            self.assertFalse((Path(root)/'models').exists())


if __name__ == '__main__':
    unittest.main()
