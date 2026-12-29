import tempfile
import unittest
from pathlib import Path

from backend.data_home import initialize_home
from backend.engine import Engine
from backend.video_format import SIZES, aspect


class PortraitProjectsTest(unittest.TestCase):
    def test_all_new_projects_use_portrait_including_older_clients(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            initialize_home(root)
            engine = Engine(root, seed=False)
            draft = {'name': '测试项目', 'source_text': '第1集\n1-1 日 内 客厅\n甲：你好。'}
            for body in (draft, {**draft, 'video_aspect': '16:9'}):
                project = engine.create(body)
                self.assertEqual(aspect(project), '9:16')
                self.assertEqual(SIZES[aspect(project)], (736, 1280))

    def test_preexisting_landscape_projects_keep_their_saved_format(self):
        self.assertEqual(aspect({'video_aspect': '16:9'}), '16:9')
        self.assertEqual(aspect({}), '16:9')
