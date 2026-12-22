import os
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("FB_PAGE_ID", "1")
os.environ.setdefault("FB_PAGE_TOKEN", "test")
os.environ.setdefault("FB_PAGE_ID_DEADIKACE", "2")
os.environ.setdefault("FB_PAGE_TOKEN_DEADIKACE", "test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fb_engage as fe  # noqa: E402


class Voice(unittest.TestCase):
    def test_ai_phrases_links_and_dashes_are_refused(self):
        self.assertEqual("", fe.clean_reply("Great question! They tour in May."))
        self.assertEqual("", fe.clean_reply("See https://deadikace.com/x"))
        self.assertEqual("", fe.clean_reply("Legend — no doubt"))

    def test_only_one_of_the_three_emojis(self):
        self.assertEqual("What a night that must have been 🤘",
                         fe.clean_reply("What a night that must have been 🤘"))
        self.assertEqual("Love it", fe.clean_reply("Love it 😍😍"))

    def test_ranking_and_favourite_claims_are_refused(self):
        for bad in ("He's the best", "They're simply the greatest band ever",
                    "Best drummer of all time", "Nobody plays it better than him",
                    "GOAT 🤘", "Still the king of rock", "So underrated",
                    "No one comes close", "the best there ever was"):
            self.assertEqual("", fe.clean_reply(bad), bad)

    def test_neutral_replies_still_pass(self):
        for ok in ("Happy birthday to him, all the best",
                   "The best part is the live version is coming out in May",
                   "He played that tour with a broken wrist, wild"):
            self.assertEqual(ok, fe.clean_reply(ok), ok)


class Approval(unittest.TestCase):
    def test_round_trip_with_edit(self):
        state = {"pending": {
            "1": {"comment_id": "c1", "comment": "Saw them in 78", "category": "memory",
                  "action": "reply", "reply": "Lucky you", "post_title": "Deep Purple", "at": "x"},
            "2": {"comment_id": "c2", "comment": "buy crypto", "category": "spam",
                  "action": "hide", "reply": "", "post_title": "Deep Purple", "at": "x"},
            "3": {"comment_id": "c3", "comment": "Wrong year", "category": "mistake_report",
                  "action": "reply", "reply": "Fair", "post_title": "Rush", "at": "x"}}}
        body = fe.render_issue(state)
        self.assertIn("needs your eye", body)
        body = body.replace("- [ ] **#1", "- [x] **#1").replace("Reply: Lucky you", "Reply: Lucky you man")
        body = body.replace("- [ ] **#2", "- [x] **#2")
        self.assertEqual({"1": "Lucky you man", "2": None}, fe.parse_approvals(body))

    def test_review_period(self):
        self.assertTrue(fe.in_review_period(date(2026, 12, 10)))
        self.assertFalse(fe.in_review_period(date(2026, 12, 11)))


class Policy(unittest.TestCase):
    def _run(self, review, verdicts, comments, state=None):
        actions = {"like": [], "reply": [], "hide": []}
        state = state or {"seen": {}, "pending": {}, "next_id": 1}
        pa = mock.MagicMock()
        pa.gemini_json.return_value = verdicts
        with mock.patch.dict(sys.modules, {"post_agent": pa}), \
                mock.patch.object(fe, "load_state", return_value=state), \
                mock.patch.object(fe, "save_state"), mock.patch.object(fe, "sync_issue"), \
                mock.patch.object(fe, "in_review_period", return_value=review), \
                mock.patch.object(fe, "recent_posts", return_value=[{"id": "p1", "message": "Deep Purple news"}]), \
                mock.patch.object(fe, "post_comments", return_value=comments), \
                mock.patch.object(fe, "post_context", return_value={"caption": "x", "url": None, "article": ""}), \
                mock.patch.object(fe, "like", side_effect=lambda cid, t: actions["like"].append(cid)), \
                mock.patch.object(fe, "reply", side_effect=lambda cid, t, x: actions["reply"].append(cid)), \
                mock.patch.object(fe, "hide", side_effect=lambda cid, t: actions["hide"].append(cid)):
            fe.run("DEADIKACE")
        return actions, state

    COMMENTS = [
        {"id": "c1", "message": "Saw them in 78 at the Forum!", "can_like": True, "can_hide": True},
        {"id": "c2", "message": "This page is clickbait garbage", "can_like": True, "can_hide": True},
        {"id": "c3", "message": "Earn $500/day click my profile", "can_like": True, "can_hide": True},
        {"id": "c4", "message": "Vote for X, the other side is evil", "can_like": True, "can_hide": True},
    ]
    VERDICTS = [
        {"i": 0, "category": "memory", "positive": True, "hide": False, "reply_priority": 5, "reply": "Lucky you, what a lineup"},
        {"i": 1, "category": "negative_about_page", "positive": False, "hide": False, "reply_priority": 3, "reply": "Fair enough, we'll keep digging"},
        {"i": 2, "category": "spam", "positive": False, "hide": True, "reply_priority": 1, "reply": ""},
        {"i": 3, "category": "political", "positive": True, "hide": False, "reply_priority": 2, "reply": "Ha"},
    ]

    def test_review_week_likes_but_queues_everything_else(self):
        actions, state = self._run(True, self.VERDICTS, self.COMMENTS)
        self.assertEqual(["c1"], actions["like"])
        self.assertEqual([], actions["reply"])
        self.assertEqual([], actions["hide"])
        queued = {v["comment_id"]: v["action"] for v in state["pending"].values()}
        self.assertEqual({"c1": "reply", "c3": "hide"}, queued)     # c2 (attack on the page) is left alone

    def test_after_review_week_sensitive_still_waits(self):
        actions, state = self._run(False, self.VERDICTS, self.COMMENTS)
        self.assertEqual(["c1"], actions["reply"])
        self.assertEqual(["c3"], actions["hide"])
        self.assertEqual(set(), {v["comment_id"] for v in state["pending"].values()})

    def test_mistake_reports_wait_for_the_owner(self):
        comments = [{"id": "m1", "message": "He joined in 1969, not 1968", "can_like": True, "can_hide": True}]
        verdicts = [{"i": 0, "category": "mistake_report", "positive": False, "hide": False,
                     "reply_priority": 4, "reply": "Good catch, checking that"}]
        actions, state = self._run(False, verdicts, comments)
        self.assertEqual([], actions["reply"])
        self.assertEqual({"m1"}, {v["comment_id"] for v in state["pending"].values()})


class DailyCaps(Policy):
    def test_nothing_more_once_the_daily_caps_are_reached(self):
        from datetime import datetime, timezone
        today = datetime.now(timezone.utc).date().isoformat()
        state = {"seen": {}, "pending": {}, "next_id": 1,
                 "daily": {today: dict(fe.DAILY_CAPS)}}
        actions, _ = self._run(False, self.VERDICTS, self.COMMENTS, state)
        self.assertEqual({"like": [], "reply": [], "hide": []}, actions)


if __name__ == "__main__":
    unittest.main()


def test_ranking_claims_blocked():
    import fb_engage as fe
    bad = ["He's the best.", "Best drummer ever.", "One of the finest voices in rock.",
           "A true legend.", "Guitar god for sure.", "My favourite band.", "Nobody better.",
           "Better than Page if you ask me.", "Second to none.", "The greatest of them all.",
           "Still the GOAT 🤘", "Unmatched tone.", "One of my all time picks.",
           "Il est le meilleur."]
    for t in bad:
        assert fe.clean_reply(t) == "", t


def test_neutral_replies_pass():
    import fb_engage as fe
    good = ["Double Live Gonzo proved he could play pretty well live back then.",
            "Journey to the Center of the Mind is still a great psych rock tune.",
            "Which album did you hear first?", "Seeing them in 78 must have been loud."]
    for t in good:
        assert fe.clean_reply(t) == t, t


def test_stock_lines_blocked():
    import fb_engage as fe
    for t in ("Glad you enjoyed it", "That one still holds up for a lot of people",
              "Must have been something else seeing him live", "Hard to beat that one."):
        assert fe.clean_reply(t) == "", t


def test_repeat_detection():
    import fb_engage as fe
    prev = ["Going Home at Woodstock put them on the map in America.",
            "Seeing them in Liverpool in 1970 must have been loud."]
    assert fe.too_similar("Going Home at Woodstock is the one most people know.", prev)
    assert fe.too_similar("Seeing them in Liverpool back in 1970 must have been loud", prev)
    assert not fe.too_similar("A Space in Time came out in 1971 and had their only US top 40 single.", prev)


def test_greetings_never_get_replies():
    import fb_engage as fe
    for t in ("Happy Birthday Frank ❤️ !", "RIP", "Rest in peace Deen", "HBD Alvin 🎸",
              "Joyeux anniversaire !", "Gone too soon"):
        assert fe.is_greeting(t), t
    assert not fe.is_greeting("I saw him in 1978 at the Palladium, he played Peaches en Regalia for twenty minutes and it was his birthday that night")
    assert fe.clean_reply("You'll have to share how you crossed paths with him.") == ""
