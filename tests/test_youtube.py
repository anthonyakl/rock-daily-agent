import os
import sys
import unittest
from datetime import datetime
from pathlib import Path

os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("FB_PAGE_ID", "1")
os.environ.setdefault("FB_PAGE_TOKEN", "test")
os.environ.setdefault("FB_PAGE_ID_DEADIKACE", "2")
os.environ.setdefault("FB_PAGE_TOKEN_DEADIKACE", "test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import youtube_agent as yt  # noqa: E402


class Pack(unittest.TestCase):
    def test_upcoming_slots_skip_ones_too_close(self):
        now = datetime(2026, 12, 10, 14, 30, tzinfo=yt.PARIS)
        slots = yt.upcoming_slots(now)
        first = slots[0]
        self.assertEqual("16:00", first[0].strftime("%H:%M"))   # 15:00 is only 30 min away
        self.assertEqual("birthday", first[1])
        self.assertIn(("02:00", "news"), [(w.strftime("%H:%M"), k) for w, k in slots])

    def test_link_cta(self):
        self.assertEqual("Big news.\n\nMore details here: https://deadikace.com/x/",
                         yt.with_link("Big news.  ", "https://deadikace.com/x/"))
        self.assertEqual("Big news.\n\nMore details here: u",
                         yt.with_link("Big news.\n\nRead the full story in the comments below 👇", "u"))


if __name__ == "__main__":
    unittest.main()
