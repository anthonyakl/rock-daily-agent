import os
import re
import sys
import types
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("FB_PAGE_ID", "1")
os.environ.setdefault("FB_PAGE_TOKEN", "test")
os.environ.setdefault("FB_PAGE_ID_DEADIKACE", "2")
os.environ.setdefault("FB_PAGE_TOKEN_DEADIKACE", "test")

import post_agent as agent  # noqa: E402
import birthday_agent as bday  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
NOV5 = date(2026, 11, 5)


def profile(slug):
    html = (FIX / f"artist_{slug.replace('-', '_')}.html").read_text()
    return bday.parse_artist_profile(html, f"https://deadikace.com/artists/{slug}/")


class WidgetAndProfileParsing(unittest.TestCase):
    def test_widget_lists_both_pages_of_birthdays(self):
        entries = bday.parse_birthday_widget((FIX / "home_birthdays.html").read_text())
        names = [e["name"] for e in entries]
        self.assertEqual(8, len(entries))
        self.assertIn("Art Garfunkel", names)
        self.assertIn("Bryan Adams", names)  # second widget page
        ike = entries[names.index("Ike Turner")]
        self.assertEqual((1931, 2007, None), (ike["born_year"], ike["died_year"], ike["age"]))
        art = entries[names.index("Art Garfunkel")]
        self.assertEqual(85, art["age"])

    def test_dead_artist_profile_has_full_dates_genres_and_gallery(self):
        p = profile("gram-parsons")
        self.assertEqual("Gram Parsons", p["name"])
        self.assertFalse(p["alive"])
        self.assertEqual(date(1946, 11, 5), p["born"])
        self.assertEqual(date(1973, 9, 19), p["died"])
        self.assertIn("Country Rock", p["genres"])
        self.assertIn("The Byrds", p["bands"])
        self.assertTrue(p["gallery"])
        self.assertTrue(bday.is_birthday_on(p, NOV5))
        self.assertEqual(80, bday.age_on(p, NOV5))
        self.assertEqual("NOV 5, 1946 - SEPT 19, 1973", bday.format_life_dates(p))

    def test_alive_artist_profile(self):
        p = profile("art-garfunkel")
        self.assertTrue(p["alive"])
        self.assertEqual(85, bday.age_on(p, NOV5))
        self.assertEqual([], p["bands"])  # "—" placeholder is not a band
        self.assertIn("Simon & Garfunkel", p["bio"])


class Openers(unittest.TestCase):
    def test_alive_openers(self):
        p = profile("art-garfunkel")
        self.assertEqual("Happy 85th birthday to Art Garfunkel!",
                         bday.build_opener("happy_birthday", p, NOV5))
        self.assertEqual("Art Garfunkel turns 85 today!", bday.build_opener("turns_today", p, NOV5))
        self.assertEqual("The legendary Simon & Garfunkel singer turns 85 today!",
                         bday.build_opener("legendary_turns", p, NOV5,
                                           descriptor="Simon & Garfunkel singer"))

    def test_tribute_openers(self):
        p = profile("gram-parsons")
        self.assertEqual("Remembering Gram Parsons on what would have been his 80th birthday.",
                         bday.build_opener("would_have_been", p, NOV5, pronoun="his"))
        self.assertEqual("Gram Parsons was born on this day in 1946.",
                         bday.build_opener("born_this_day", p, NOV5))

    def test_ordinals(self):
        self.assertEqual(["1st", "2nd", "3rd", "11th", "12th", "13th", "21st", "82nd", "113th"],
                         [bday.ordinal(n) for n in (1, 2, 3, 11, 12, 13, 21, 82, 113)])

    def test_descriptor_must_come_from_profile(self):
        p = profile("art-garfunkel")
        self.assertTrue(bday.descriptor_is_grounded("Simon & Garfunkel singer", p))
        self.assertFalse(bday.descriptor_is_grounded("Beatles singer", p))
        self.assertFalse(bday.descriptor_is_grounded("Simon & Garfunkel", p))  # no role word

    def test_hashtags(self):
        self.assertEqual("#ArtGarfunkel", bday.hashtag_for("Art Garfunkel"))
        self.assertEqual("#GunsNRoses", bday.hashtag_for("Guns N' Roses"))


class BirthdayCaptionValidation(unittest.TestCase):
    def setUp(self):
        self.p = profile("art-garfunkel")

    def test_good_body_passes(self):
        body = ("Art Garfunkel gave Simon & Garfunkel its soaring, angelic voice on classics like "
                "\"The Sound of Silence\", \"Mrs. Robinson\" and \"Bridge over Troubled Water\".\n\n"
                "Eight Grammy Awards and a place in the Rock and Roll Hall of Fame later, that "
                "voice still gives people chills. A true treasure of American music.")
        self.assertIsNone(bday.validate_birthday_body(body, self.p, NOV5))

    def test_invented_quote_or_number_is_rejected(self):
        body = ("Art Garfunkel once said \"music is the only thing that ever made sense to me\" and "
                "he meant it. His voice carried Simon & Garfunkel through the sixties and beyond, "
                "and it still moves fans all over the world today. A true treasure.")
        self.assertIn("quote", bday.validate_birthday_body(body, self.p, NOV5))
        body2 = ("Art Garfunkel sold 300 million records with Simon & Garfunkel and his voice still "
                 "moves fans all over the world today. From The Boxer to Scarborough Fair, those "
                 "harmonies defined an era. A true treasure of American music.")
        self.assertIn("number", bday.validate_birthday_body(body2, self.p, NOV5))


class ProfileComment(unittest.TestCase):
    def test_alive_artist_on_tour_gets_next_show(self):
        p = profile("art-garfunkel")
        p["shows"] = [{"date": date(2026, 11, 6), "city": "Morristown", "us": True}]
        p["sections"] = {"listen free", "discography"}
        text = bday.build_profile_comment(p, NOV5)
        self.assertTrue(text.startswith("🎟️ Art Garfunkel is still on the road! Next show: Nov 6 in Morristown."))
        self.assertTrue(text.endswith("\nhttps://deadikace.com/artists/art-garfunkel/"))

    def test_tribute_comment_uses_real_bands_and_sections(self):
        p = profile("gram-parsons")
        p["sections"] = {"career timeline", "listen free"}
        text = bday.build_profile_comment(p, NOV5)
        self.assertEqual("🕯️ From The Byrds to The Flying Burrito Brothers, relive Gram Parsons' whole "
                         "story, with the career timeline and the essential songs to stream for free 👇\n"
                         "https://deadikace.com/artists/gram-parsons/", text)

    def test_past_shows_are_ignored(self):
        p = profile("art-garfunkel")
        p["shows"] = [{"date": date(2026, 1, 1), "city": "Austin"}]
        p["sections"] = set()
        self.assertTrue(bday.build_profile_comment(p, NOV5).startswith("🎸 Explore Art Garfunkel's whole story"))


class ImageRules(unittest.TestCase):
    def test_crop_floor(self):
        self.assertEqual(1067, bday.max_crop_height(1600, 1067))      # horizontal: full height
        self.assertEqual(2000, bday.max_crop_height(1600, 2000))      # exact 4:5
        # Big enough photos get the 4:5 portrait crop.
        self.assertAlmostEqual(0.8, bday.output_plan(1600, 2000))
        self.assertAlmostEqual(0.8, bday.output_plan(682, 768))     # LaVern Baker profile photo
        # Smaller/landscape photos keep their own shape instead of being rejected.
        self.assertAlmostEqual(960 / 638, bday.output_plan(960, 638))  # Susan Tedeschi
        self.assertAlmostEqual(1.91, bday.output_plan(1024, 500))      # Glenn Buxton
        # Genuinely tiny photos are still rejected.
        self.assertIsNone(bday.output_plan(409, 500))
        self.assertIsNone(bday.output_plan(188, 260))

    def test_search_results_need_positive_identification(self):
        img = Image.new("RGB", (1600, 2000))
        verdict = {"is_real_photograph": True, "person_is_main_subject": True, "people_count": 1,
                   "only_objects_or_scenery": False, "same_person_as_reference": "unsure",
                   "consistent_with_description": "yes", "quality": 9}
        with mock.patch.object(bday, "verify_image", return_value=verdict):
            ok, *_ = bday.assess_candidate({"trust": "gallery"}, img, profile("art-garfunkel"), None)
            self.assertTrue(ok)
            ok, *_ = bday.assess_candidate({"trust": "search"}, img, profile("art-garfunkel"), None)
            self.assertFalse(ok)

    def test_objects_wrong_person_and_crowds_are_rejected(self):
        img = Image.new("RGB", (1600, 2000))
        base = {"is_real_photograph": True, "person_is_main_subject": True, "people_count": 1,
                "only_objects_or_scenery": False, "same_person_as_reference": "yes",
                "consistent_with_description": "yes", "quality": 9}
        for change in ({"only_objects_or_scenery": True, "person_is_main_subject": False},
                       {"same_person_as_reference": "no"},
                       {"people_count": 5},
                       {"is_real_photograph": False},
                       {"quality": 4},
                       {"framing": "distant"},
                       {"framing": "full_body"},
                       {"face_clearly_visible": False}):
            with self.subTest(change=change), mock.patch.object(
                    bday, "verify_image", return_value={**base, **change}):
                ok, *_ = bday.assess_candidate({"trust": "gallery"}, img, profile("art-garfunkel"), None)
                self.assertFalse(ok)

    def test_owner_supplied_square_image_is_not_cropped(self):
        import io
        p = profile("gram-parsons")
        square = Image.new("RGB", (1200, 1200), (40, 40, 40))
        out = Image.open(io.BytesIO(bday.render_birthday_visual(square, p, {}, keep_format=True)))
        self.assertEqual((1080, 1080), out.size)
        bottom = out.crop((0, 900, 1080, 1080)).convert("L")
        self.assertGreater(bottom.getextrema()[1], 200)  # name/dates still drawn

    def test_pages_get_different_photos_when_possible(self):
        p = profile("ike-turner") if (FIX / "artist_ike_turner.html").exists() else profile("gram-parsons")
        p["gallery"] = [{"url": "u1", "title": "one"}, {"url": "u2", "title": "two"}]
        p["portrait"] = None
        imgs = {"u1": Image.new("RGB", (1600, 2000), (10, 10, 10)),
                "u2": Image.new("RGB", (1600, 2000), (200, 200, 200))}
        verdict = {"is_real_photograph": True, "person_is_main_subject": True, "people_count": 1,
                   "only_objects_or_scenery": False, "same_person_as_reference": "yes",
                   "consistent_with_description": "yes"}

        def fake_verify(img, profile, reference_img=None):
            return {**verdict, "quality": 9 if img.getpixel((0, 0))[0] == 10 else 8}

        with mock.patch.object(bday, "_download", side_effect=lambda u, *a, **k: imgs.get(u)), \
                mock.patch.object(bday, "verify_image", side_effect=fake_verify):
            _, deadikace = bday.choose_birthday_image(p)
            _, rmn = bday.choose_birthday_image(p, prefer_second=True)
            _, rmn_after = bday.choose_birthday_image(p, avoid_urls=["u1"])
        self.assertEqual("u1", deadikace["url"])
        self.assertEqual("u2", rmn["url"])
        self.assertEqual("u2", rmn_after["url"])

    def test_only_photo_is_shared_rather_than_skipping(self):
        p = profile("gram-parsons")
        p["gallery"] = [{"url": "u1", "title": "one"}]
        p["portrait"] = None
        img = Image.new("RGB", (1600, 2000))
        verdict = {"is_real_photograph": True, "person_is_main_subject": True, "people_count": 1,
                   "only_objects_or_scenery": False, "same_person_as_reference": "yes",
                   "consistent_with_description": "yes", "quality": 9}
        with mock.patch.object(bday, "_download", return_value=img), \
                mock.patch.object(bday, "verify_image", return_value=verdict):
            _, info = bday.choose_birthday_image(p, prefer_second=True, avoid_urls=["u1"])
        self.assertEqual("u1", info["url"])

    def test_landscape_photo_keeps_landscape_shape(self):
        import io
        out = Image.open(io.BytesIO(bday.render_birthday_visual(
            Image.new("RGB", (1024, 500), (60, 60, 60)), profile("gram-parsons"), {})))
        self.assertEqual(1080, out.size[0])
        self.assertEqual(round(1080 / 1.91), out.size[1])

    def test_dead_artist_visual_gets_name_and_dates(self):
        p = profile("gram-parsons")
        img = Image.new("RGB", (1600, 2000), (40, 40, 40))
        out = bday.render_birthday_visual(img, p, {"face_box": [100, 300, 400, 700]})
        rendered = Image.open(__import__("io").BytesIO(out))
        self.assertEqual((1080, 1350), rendered.size)
        bottom = rendered.crop((0, 1150, 1080, 1350)).convert("L")
        self.assertGreater(bottom.getextrema()[1], 200)  # white text drawn at the bottom


class ScheduleTests(unittest.TestCase):
    def workflow_crons(self, name):
        text = (ROOT / ".github" / "workflows" / name).read_text()
        return re.findall(r'cron:\s*"([^"]+)"', text), text

    def test_news_workflows_match_slot_table(self):
        for page, wf in ((agent.PAGE_A, "daily_post.yml"), (agent.PAGE_DEADIKACE, "deadikace-manual.yml")):
            crons, text = self.workflow_crons(wf)
            expected = [c for t, k in agent.SCHEDULE_SLOTS[page] if k == "news" for c in agent.slot_crons(t)]
            self.assertEqual(expected, crons)
            self.assertEqual(12, len(crons))
            self.assertNotIn("timezone:", text)  # GitHub's timezone key never fired

    def test_birthday_workflow_matches_slot_table_and_is_switched_off_by_default(self):
        crons, text = self.workflow_crons("birthday_posts.yml")
        expected = [c for t, k in agent.SCHEDULE_SLOTS[agent.PAGE_A] if k == "birthday"
                    for c in agent.slot_crons(t)]
        self.assertEqual(expected, crons)
        self.assertEqual(2, text.count("if: vars.BIRTHDAY_AUTOPOST == 'true'"))
        self.assertNotIn("timezone:", text)

    def test_page_owner_schedule_in_french_time(self):
        self.assertEqual("Europe/Paris", agent.SCHEDULE_TIMEZONE)
        expected = [("13:00", "birthday"), ("15:00", "news"), ("16:00", "birthday"),
                    ("17:00", "news"), ("18:30", "birthday"), ("20:00", "news")]
        for page in (agent.PAGE_A, agent.PAGE_DEADIKACE):
            self.assertEqual(expected, list(agent.SCHEDULE_SLOTS[page][:6]))
            kinds = [k for _, k in agent.SCHEDULE_SLOTS[page]]
            self.assertTrue(all(a != b for a, b in zip(kinds[:-1], kinds[1:-1])))  # alternating
            self.assertEqual(("04:00", "news"), agent.SCHEDULE_SLOTS[page][-1])

    def test_utc_crons_for_winter_and_summer(self):
        self.assertEqual(["57 11 * 1-3,10-12 *", "57 10 * 3-10 *"], agent.slot_crons("13:00"))
        self.assertEqual(["27 23 * 1-3,10-12 *", "27 22 * 3-10 *"], agent.slot_crons("00:30"))
        self.assertEqual(["57 0 * 1-3,10-12 *", "57 23 * 3-10 *"], agent.slot_crons("02:00"))

    def test_owner_can_nudge_a_cron_minute(self):
        from datetime import timezone as tz
        nov = datetime(2026, 11, 5, 12, 0, tzinfo=tz.utc)
        self.assertEqual("birthday", agent.slot_kind_for_cron(agent.PAGE_A, "56 11 * 1-3,10-12 *", nov))
        self.assertEqual("news", agent.slot_kind_for_cron(agent.PAGE_A, "50 13 * 1-3,10-12 *", nov))
        self.assertIsNone(agent.slot_kind_for_cron(agent.PAGE_A, "30 13 * 1-3,10-12 *", nov))

    def test_close_up_beats_distant_stage_shot(self):
        img = Image.new("RGB", (1600, 2000))
        base = {"is_real_photograph": True, "person_is_main_subject": True, "people_count": 1,
                "only_objects_or_scenery": False, "same_person_as_reference": "yes",
                "consistent_with_description": "yes", "quality": 8, "face_clearly_visible": True}
        with mock.patch.object(bday, "verify_image", return_value={**base, "framing": "close_up"}):
            ok1, s1, *_ = bday.assess_candidate({"trust": "gallery"}, img, profile("art-garfunkel"), None)
        with mock.patch.object(bday, "verify_image", return_value={**base, "framing": "medium"}):
            ok2, s2, *_ = bday.assess_candidate({"trust": "gallery"}, img, profile("art-garfunkel"), None)
        self.assertTrue(ok1 and ok2)
        self.assertGreater(s1, s2)

    def test_cron_maps_back_to_slot_kind_in_each_season(self):
        from datetime import timezone as tz
        nov = datetime(2026, 11, 5, 12, 0, tzinfo=tz.utc)
        july = datetime(2026, 7, 5, 11, 0, tzinfo=tz.utc)
        self.assertEqual("birthday", agent.slot_kind_for_cron(agent.PAGE_A, "57 11 * 1-3,10-12 *", nov))
        self.assertEqual("birthday", agent.slot_kind_for_cron(agent.PAGE_A, "57 10 * 3-10 *", july))
        self.assertEqual("news", agent.slot_kind_for_cron(agent.PAGE_DEADIKACE, "57 13 * 1-3,10-12 *", nov))
        self.assertIsNone(agent.slot_kind_for_cron(agent.PAGE_A, "0 11 * * *", nov))

    def test_out_of_season_duplicate_exits(self):
        from datetime import timezone as tz
        # 2026-03-10: France still on winter time, so the summer entry is an hour early.
        march_winter = datetime(2026, 3, 10, 11, 0, tzinfo=tz.utc)
        self.assertIsNone(agent.slot_kind_for_cron(agent.PAGE_A, "57 10 * 3-10 *", march_winter))
        self.assertEqual("birthday", agent.slot_kind_for_cron(agent.PAGE_A, "57 11 * 1-3,10-12 *", march_winter))
        # 2026-10-10: France on summer time, the winter entry is the duplicate.
        october_summer = datetime(2026, 10, 10, 12, 0, tzinfo=tz.utc)
        self.assertIsNone(agent.slot_kind_for_cron(agent.PAGE_A, "57 11 * 1-3,10-12 *", october_summer))
        self.assertEqual("birthday", agent.slot_kind_for_cron(agent.PAGE_A, "57 10 * 3-10 *", october_summer))

    def test_post_waits_for_round_time_but_late_runs_post_immediately(self):
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Europe/Paris")
        slept = []
        cron = "57 13 * 1-3,10-12 *"  # 15:00 French time in winter
        early = datetime(2026, 11, 5, 14, 58, 30, tzinfo=tz)
        self.assertEqual(90, agent.wait_for_slot_time(cron, early, slept.append, agent.PAGE_A))
        late = datetime(2026, 11, 5, 15, 6, tzinfo=tz)
        self.assertEqual(0, agent.wait_for_slot_time(cron, late, slept.append, agent.PAGE_A))
        before_midnight_slot = datetime(2026, 11, 6, 0, 28, tzinfo=tz)
        self.assertEqual(120, agent.wait_for_slot_time("27 23 * 1-3,10-12 *", before_midnight_slot,
                                                      slept.append, agent.PAGE_A))
        self.assertEqual(0, agent.wait_for_slot_time("", early, slept.append, agent.PAGE_A))

    def test_worker_slots_match_agent_schedule(self):
        js = (ROOT / "cloudflare" / "slot-trigger-worker.js").read_text()
        worker = dict(re.findall(r'"(\d\d:\d\d)": "(news|birthday)"', js))
        self.assertEqual(dict(agent.SCHEDULE_SLOTS[agent.PAGE_A]), worker)
        self.assertEqual(agent.SCHEDULE_SLOTS[agent.PAGE_A], agent.SCHEDULE_SLOTS[agent.PAGE_DEADIKACE])

    def test_slot_input_sets_kind(self):
        with mock.patch.dict(os.environ, {"SCHEDULE_SLOT": "15:00", "SCHEDULE_CRON": ""}):
            self.assertEqual(("15:00", "news"), agent.current_slot(agent.PAGE_A))
        with mock.patch.dict(os.environ, {"SCHEDULE_SLOT": "13:00", "SCHEDULE_CRON": ""}):
            self.assertEqual(("13:00", "birthday"), agent.current_slot(agent.PAGE_DEADIKACE))

    def test_late_runs_are_skipped_not_posted_at_wrong_time(self):
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Europe/Paris")
        with mock.patch.dict(os.environ, {"SCHEDULE_SLOT": "", "SCHEDULE_CRON": "57 0 * 1-3,10-12 *"}):
            # The 02:00 slot started by GitHub at 08:26 (what happened on 2026-11-06).
            ok, _ = agent.slot_guard([{}], datetime(2026, 11, 6, 8, 26, tzinfo=tz))
            self.assertFalse(ok)
            ok, key = agent.slot_guard([{}], datetime(2026, 11, 6, 1, 58, tzinfo=tz))
            self.assertTrue(ok)
            self.assertEqual("2026-11-06 02:00", key)

    def test_each_slot_posts_once(self):
        from zoneinfo import ZoneInfo
        now = datetime(2026, 11, 6, 14, 58, tzinfo=ZoneInfo("Europe/Paris"))
        history = {"u": {"posted_at": "x", "slot": "2026-11-06 15:00"}}
        with mock.patch.dict(os.environ, {"SCHEDULE_SLOT": "15:00", "SCHEDULE_CRON": ""}):
            self.assertEqual((False, None), agent.slot_guard([history], now))
            self.assertTrue(agent.slot_guard([{}], now)[0])

    def test_slot_just_after_midnight_belongs_to_the_right_night(self):
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Europe/Paris")
        self.assertEqual("2026-11-07 00:30", agent.slot_key("00:30", datetime(2026, 11, 7, 0, 27, tzinfo=tz)))
        self.assertEqual("2026-11-06 23:00", agent.slot_key("23:00", datetime(2026, 11, 7, 0, 10, tzinfo=tz)))

    def test_gap_guard_waits_only_when_posts_would_bunch(self):
        now = datetime(2026, 11, 5, 16, 0)
        slept = []
        self.assertEqual(0, agent.wait_for_post_gap(now - timedelta(minutes=45), now, slept.append))
        waited = agent.wait_for_post_gap(now - timedelta(minutes=20), now, slept.append)
        self.assertEqual(10, round(waited))
        waited = agent.wait_for_post_gap(now - timedelta(minutes=2), now, slept.append)
        self.assertEqual(agent.MAX_GAP_WAIT_MINUTES, round(waited))

    def test_link_comment_is_queued_for_one_hour_later(self):
        import tempfile
        from datetime import timezone as tz
        with tempfile.TemporaryDirectory() as d:
            cwd = os.getcwd()
            os.chdir(d)
            try:
                t0 = datetime(2026, 11, 12, 14, 0, tzinfo=tz.utc)
                agent.queue_link_comment("A", "p1", "Read more here: x", now=t0)
                posted = []
                poster = lambda pid, msg: posted.append(pid) or True
                # 30 minutes later: not due yet.
                self.assertFalse(agent.post_due_comments("A", t0 + timedelta(minutes=30), poster))
                self.assertEqual([], posted)
                # 61 minutes later: posted and removed from the queue.
                self.assertTrue(agent.post_due_comments("A", t0 + timedelta(minutes=61), poster))
                self.assertEqual(["p1"], posted)
                self.assertEqual([], agent.load_pending_comments("A"))
                # Pages have separate queues.
                self.assertEqual([], agent.load_pending_comments("DEADIKACE"))
            finally:
                os.chdir(cwd)

    def test_failed_comment_is_retried_then_dropped(self):
        import tempfile
        from datetime import timezone as tz
        with tempfile.TemporaryDirectory() as d:
            cwd = os.getcwd()
            os.chdir(d)
            try:
                t0 = datetime(2026, 11, 12, 14, 0, tzinfo=tz.utc)
                agent.queue_link_comment("DEADIKACE", "p2", "x", now=t0)
                fail = lambda pid, msg: False
                for i in range(agent.PENDING_COMMENT_MAX_ATTEMPTS - 1):
                    agent.post_due_comments("DEADIKACE", t0 + timedelta(minutes=61 + i), fail)
                    self.assertEqual(1, len(agent.load_pending_comments("DEADIKACE")))
                agent.post_due_comments("DEADIKACE", t0 + timedelta(minutes=70), fail)
                self.assertEqual([], agent.load_pending_comments("DEADIKACE"))
            finally:
                os.chdir(cwd)

    def test_worker_starts_comment_run_61_minutes_after_each_slot(self):
        js = (ROOT / "cloudflare" / "slot-trigger-worker.js").read_text()
        self.assertIn("COMMENT_DELAY_MINUTES = 61", js)
        self.assertIn("comments.yml", js)
        self.assertTrue((ROOT / ".github" / "workflows" / "comments.yml").exists())


class NewsSelectionTests(unittest.TestCase):
    def test_rock_music_news_uses_deadikace_only(self):
        self.assertEqual(["Deadikace"], [name for name, _, _ in agent.SOURCES])

    def test_weak_topics_are_skipped_and_fresh_strong_news_wins(self):
        now = datetime.now()
        arts = [
            {"title": "PETA bids for Paul McCartney childhood home", "url": "u1", "source": "Deadikace",
             "_age_days": 0.2, "_published_at": now, "_engagement": 4, "_main_artist": "PETA"},
            {"title": "Glenn Hughes home after heart surgery", "url": "u2", "source": "Deadikace",
             "_age_days": 1.5, "_published_at": now - timedelta(days=1.5), "_engagement": 9,
             "_main_artist": "Glenn Hughes"},
            {"title": "Pink Floyd archive release", "url": "u3", "source": "Deadikace",
             "_age_days": 0.1, "_published_at": now, "_engagement": 9, "_main_artist": "Pink Floyd"},
        ]
        ranked = agent.rank_by_engagement(arts, {}, agent.PAGE_A, scored=True)
        self.assertEqual(["u3", "u2"], [a["url"] for a in ranked])

    def test_same_artist_is_not_posted_back_to_back(self):
        now = datetime.now()
        posted = {"x": {"posted_at": (now - timedelta(hours=2)).isoformat(), "title": "t",
                        "artist": "Pete Townshend"}}
        arts = [
            {"title": "Pete Townshend story two", "url": "a", "source": "Deadikace", "_age_days": 0.1,
             "_published_at": now, "_engagement": 8, "_main_artist": "Pete Townshend"},
            {"title": "Steven Tyler story", "url": "b", "source": "Deadikace", "_age_days": 0.3,
             "_published_at": now, "_engagement": 7, "_main_artist": "Steven Tyler"},
        ]
        ranked = agent.rank_by_engagement(arts, posted, agent.PAGE_A, scored=True)
        self.assertEqual("b", ranked[0]["url"])

    def test_history_keeps_artist_field(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, agent.DATA_FILE_A)
            with open(path, "w") as f:
                json.dump({"u": {"posted_at": "2026-11-05T10:00:00", "title": "t", "artist": "Queen"}}, f)
            cwd = os.getcwd()
            os.chdir(d)
            try:
                self.assertEqual("Queen", agent.load_posted("A")["u"]["artist"])
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()


class DeadikacePerformanceRules(unittest.TestCase):
    """Rules taken from the page's Jul-Nov 2026 Facebook results."""

    def test_deadikace_scoring_bar_and_rubric(self):
        self.assertEqual(6, agent.ENGAGEMENT_MIN_SCORE[agent.PAGE_DEADIKACE])
        self.assertEqual(5, agent.ENGAGEMENT_MIN_SCORE[agent.PAGE_A])
        for phrase in ("reissues", "ZZ Top", "already passed"):
            self.assertIn(phrase, agent.DEADIKACE_RUBRIC_EXTRA + agent.ENGAGEMENT_RUBRIC)

    def test_rubric_is_page_specific_and_dated(self):
        seen = {}

        def fake(prompt, system=None, temperature=None):
            seen["prompt"], seen["system"] = prompt, system
            return [{"id": 0, "score": 8, "main_artist": "ZZ Top", "reason": "x"}]

        arts = [{"title": "Billy Gibbons defends ZZ Top", "excerpt": ""}]
        with mock.patch.object(agent, "gemini_json", fake):
            agent.score_articles_for_engagement(arts, target_page=agent.PAGE_DEADIKACE)
            self.assertIn("THIS PAGE IS DEADIKACE", seen["system"])
            self.assertIn("TODAY is", seen["prompt"])
            agent.score_articles_for_engagement(arts, target_page=agent.PAGE_A)
            self.assertNotIn("THIS PAGE IS DEADIKACE", seen["system"])

    def test_short_deadikace_birthday_body_limits(self):
        p = profile("art-garfunkel")
        short_ok = ("Art Garfunkel gave us the voice of The Sound of Silence and "
                    "Bridge Over Troubled Water.")
        self.assertIsNone(bday.validate_birthday_body(short_ok, p, NOV5, short=True))
        self.assertIn("too short", bday.validate_birthday_body(short_ok, p, NOV5))
        long_body = " ".join(["Art Garfunkel sang."] * 20)
        self.assertIn("too long", bday.validate_birthday_body(long_body, p, NOV5, short=True))
        bio = "Art Garfunkel is an American singer best known for Simon & Garfunkel hits."
        self.assertIn("biography", bday.validate_birthday_body(bio, p, NOV5, short=True))

    def test_favourite_song_question(self):
        p = profile("art-garfunkel")
        self.assertEqual("What's your favorite Simon & Garfunkel song?",
                         bday.favourite_song_question(p, "Simon & Garfunkel singer"))
        self.assertEqual("What's your favorite Art Garfunkel song?",
                         bday.favourite_song_question(p, ""))

    def test_birthday_rules_exclude_weak_deadikace_tributes(self):
        for name in ("Hank Ballard", "Ike Turner", "Kirk Hammett", "Duane Allman"):
            self.assertIn(name, bday.BIRTHDAY_RULES)


class EarlyRunGuard(unittest.TestCase):
    def test_run_hours_early_for_its_slot_is_skipped(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now = datetime(2026, 12, 10, 15, 56, tzinfo=ZoneInfo("Europe/Paris"))
        with mock.patch.dict(os.environ, {"SCHEDULE_SLOT": "02:00"}):
            proceed, key = agent.slot_guard([{}], now=now)
        self.assertFalse(proceed)

    def test_run_a_few_minutes_early_still_proceeds(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now = datetime(2026, 12, 10, 14, 57, tzinfo=ZoneInfo("Europe/Paris"))
        with mock.patch.dict(os.environ, {"SCHEDULE_SLOT": "15:00"}):
            proceed, key = agent.slot_guard([{}], now=now)
        self.assertTrue(proceed)


class LegendaryOpener(unittest.TestCase):
    def test_band_names_starting_with_the(self):
        import datetime as dt
        p = {"name": "Meg White", "born": dt.date(1974, 12, 10)}
        d = dt.date(2026, 12, 10)
        self.assertEqual("The White Stripes' legendary drummer turns 52 today!",
                         bday.build_opener("legendary_turns", p, d, descriptor="The White Stripes drummer"))
        self.assertEqual("The Who's legendary guitarist turns 52 today!",
                         bday.build_opener("legendary_turns", p, d, descriptor="The Who guitarist"))
        self.assertEqual("The legendary Deep Purple bassist turns 52 today!",
                         bday.build_opener("legendary_turns", p, d, descriptor="Deep Purple bassist"))


def test_news_link_comment_waits_three_minutes(monkeypatch):
    import post_agent as pa
    waited, sent = [], []
    monkeypatch.setattr(pa, "post_comment", lambda pid, msg, page=None: sent.append((pid, msg)) or True)
    assert pa.post_news_link_comment("p9", "Read more here: x", sleep=waited.append)
    assert waited == [180] and sent == [("p9", "Read more here: x")]


def test_identity_check_catches_merged_namesakes(monkeypatch):
    import datetime
    import birthday_agent as ba
    monkeypatch.setattr(ba, "_wikidata_musicians_named", lambda n: [
        {"id": "Q1", "description": "English guitarist, Foreigner"},
        {"id": "Q2", "description": "English guitarist, The Clash"}])
    monkeypatch.setattr(ba, "_wikidata_birth_dates", lambda q: {"Q1": {(1944, 12, 27)}, "Q2": {(1955, 6, 26)}})
    monkeypatch.setattr(ba, "_wikidata_memberships", lambda q: {"Q1": {"foreigner"}, "Q2": {"the clash", "big audio dynamite"}})
    merged = {"name": "Mick Jones", "born": datetime.date(1947, 12, 27), "bands": ["Foreigner", "The Clash"]}
    assert ba.identity_problem(merged)
    mixed = {"name": "Mick Jones", "born": datetime.date(1944, 12, 27), "bands": ["Foreigner", "The Clash"]}
    assert "mixes two people" in ba.identity_problem(mixed)
    clean = {"name": "Mick Jones", "born": datetime.date(1944, 12, 27), "bands": ["Foreigner"]}
    assert ba.identity_problem(clean) is None
