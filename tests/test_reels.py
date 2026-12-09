import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("FB_PAGE_ID", "1")
os.environ.setdefault("FB_PAGE_TOKEN", "test")
os.environ.setdefault("FB_PAGE_ID_DEADIKACE", "2")
os.environ.setdefault("FB_PAGE_TOKEN_DEADIKACE", "test")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

import reel_agent as ra  # noqa: E402

ARTICLE = ("Deep Purple will release a new studio album in 2027, Ian Gillan said, "
           "and the 12 postponed shows are back on.")
GOOD = {"hook": "Deep Purple are making a new album",
        "line2": "Ian Gillan confirms a new studio record for 2027",
        "line3": "And the postponed shows are back on",
        "caption": "Deep Purple have more to say. Which album of theirs is your favorite?",
        "hashtags": "#DeepPurple #classicrock"}


class ScriptRules(unittest.TestCase):
    def test_good_script_passes(self):
        self.assertIsNone(ra.validate_script(GOOD, ARTICLE))

    def test_invented_number_is_rejected(self):
        bad = {**GOOD, "line2": "Ian Gillan confirms a new record for 2028"}
        self.assertIn("2028", ra.validate_script(bad, ARTICLE))

    def test_long_hook_is_rejected(self):
        bad = {**GOOD, "hook": "Deep Purple are finally making a brand new studio album next year"}
        self.assertIn("hook too long", ra.validate_script(bad, ARTICLE))

    def test_missing_line_is_rejected(self):
        self.assertIn("missing line3", ra.validate_script({**GOOD, "line3": ""}, ARTICLE))


class Hashtags(unittest.TestCase):
    def test_hashes_added_and_deduplicated(self):
        self.assertEqual("#PeteTownshend #TheWho #classicrock",
                         ra.clean_hashtags("PeteTownshend #TheWho #thewho"))


class HistoryBlock(unittest.TestCase):
    def test_finds_items_under_the_heading(self):
        html = """<section><h2>Latest News</h2><a href="https://deadikace.com/a/">
        A long enough latest news headline here</a></section>
        <section class="x"><h3>Today in Rock History</h3><ul>
        <li><a href="https://deadikace.com/history/zep-1971/">1971: Led Zeppelin release
        their fourth album</a></li>
        <li><a href="https://other.com/x">An outside link that is long enough</a></li>
        </ul></section>"""
        items = ra.homepage_history_items(html)
        self.assertEqual(["https://deadikace.com/history/zep-1971/"], [i["url"] for i in items])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class Rendering(unittest.TestCase):
    def test_renders_a_vertical_mp4(self):
        imgs = [Image.new("RGB", (1200, 800), (90, 30, 30)),
                Image.new("RGB", (800, 1200), (30, 90, 30))]
        imgs.append(imgs[0])
        with mock.patch.object(ra, "SCENE_SECONDS", 0.5), mock.patch.object(ra, "FPS", 10):
            out = os.path.join(tempfile.mkdtemp(), "t.mp4")
            ra.render_reel(imgs, GOOD, out)
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height", "-of", "csv=p=0", out],
            capture_output=True, text=True).stdout.strip()
        self.assertEqual("1080,1920", probe)


if __name__ == "__main__":
    unittest.main()
