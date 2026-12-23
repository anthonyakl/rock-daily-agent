import os
import sys
import types
import unittest
from datetime import datetime, timedelta
from io import BytesIO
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

# The tests exercise pure selection/image helpers; CI installs the real
# network dependencies before running the agent, so lightweight import stubs
# keep this local unit suite offline.
if "requests" not in sys.modules:
    sys.modules["requests"] = types.ModuleType("requests")
if "bs4" not in sys.modules:
    bs4_stub = types.ModuleType("bs4")
    bs4_stub.BeautifulSoup = mock.Mock()
    sys.modules["bs4"] = bs4_stub

import post_agent as agent


def _offline_gemini(*args, **kwargs):
    raise RuntimeError("Gemini is not called in the offline unit tests")


# Engagement scoring falls back to newest-first ordering when Gemini is
# unavailable, which is exactly the behaviour these selection tests pin down.
agent.gemini_json = _offline_gemini


def article(title, age, url, source="Deadikace"):
    return {
        "title": title,
        "url": url,
        "source": source,
        "excerpt": "Clean story context.",
        "_age_days": age,
        "_published_at": datetime.now() - timedelta(days=age),
    }


class DeadikaceSelectionTests(unittest.TestCase):
    def test_added_artists_are_eligible(self):
        for artist_name in (
            "Eric Gales",
            "Jerry Garcia",
            "Bob Weir",
            "Guthrie Govan",
            "Andy Timmons",
            "Derek Trucks",
            "John Mayer",
            "Steve Vai",
            "Guns N' Roses",
            "Paul Simon",
        ):
            with self.subTest(artist_name=artist_name):
                self.assertTrue(
                    agent.matches_deadikace_artist(
                        f"{artist_name} announces a special performance"
                    )
                )

    def test_artist_matching_uses_word_boundaries(self):
        self.assertFalse(
            agent.matches_deadikace_artist(
                "Major awards announced for this year's modern rock releases"
            )
        )

    def test_allowlisted_band_relationship_can_come_from_article_context(self):
        self.assertTrue(
            agent.matches_deadikace_artist(
                "When Keith Emerson Tried to Get a Free Moog Synth",
                "Keith Emerson was forming Emerson, Lake and Palmer in 1970.",
            )
        )

    def test_generic_one_word_artist_name_does_not_match_article_context(self):
        self.assertFalse(
            agent.matches_deadikace_artist(
                "Festival organizers announce a ticket giveaway",
                "Fans can enter for free tickets before the band returns.",
            )
        )

    def test_last_two_days_are_newest_first(self):
        candidates = [
            article("Bob Dylan announces an archival release", 1.5, "https://d/older"),
            article("Unlisted New Artist announces an album", 0.1, "https://d/unlisted"),
            article("Eric Gales announces a new live album", 0.4, "https://d/newer"),
            article("David Gilmour shares studio update", 2.4, "https://d/third"),
        ]
        selected, forced = agent.choose_deadikace_page_article(candidates, {}, {})
        self.assertEqual("https://d/newer", selected["url"])
        self.assertFalse(forced)

    def test_deadikace_does_not_use_page_a_history_for_exclusion(self):
        candidates = [
            article("Jerry Garcia archive announces rare release", 1.0, "https://d/used"),
            article("Bob Weir announces a special concert", 2.6, "https://d/fallback"),
        ]
        rmn_history = {
            "https://d/used": {
                "posted_at": datetime.now().isoformat(),
                "title": "Jerry Garcia archive announces rare release",
            }
        }
        selected, _ = agent.choose_deadikace_page_article(
            candidates, {}, rmn_history
        )
        self.assertEqual("https://d/used", selected["url"])

    def test_deadikace_still_respects_its_own_history(self):
        candidates = [
            article("Jerry Garcia archive announces rare release", 1.0, "https://d/used"),
            article("Bob Weir announces a special concert", 2.6, "https://d/fallback"),
        ]
        deadikace_history = {
            "https://d/used": {
                "posted_at": datetime.now().isoformat(),
                "title": "Jerry Garcia archive announces rare release",
            }
        }
        selected, _ = agent.choose_deadikace_page_article(
            candidates, deadikace_history
        )
        self.assertEqual("https://d/fallback", selected["url"])

    def test_third_day_band_member_story_uses_article_context(self):
        candidate = article(
            "When Keith Emerson Tried to Get a Free Moog Synth",
            2.45,
            "https://d/keith-emerson",
        )
        candidate["excerpt"] = (
            "Keith Emerson was forming Emerson, Lake and Palmer in 1970."
        )
        selected, _ = agent.choose_deadikace_page_article([candidate], {}, {})
        self.assertEqual("https://d/keith-emerson", selected["url"])

    def test_external_sources_and_articles_older_than_five_days_are_rejected(self):
        candidates = [
            article(
                "Eric Gales announces a new tour",
                0.2,
                "https://external/story",
                source="Loudwire",
            ),
            article("Bob Weir announces a special concert", 5.1, "https://d/old"),
        ]
        selected, _ = agent.choose_deadikace_page_article(candidates, {}, {})
        self.assertIsNone(selected)

    def test_unlisted_deadikace_artist_is_never_eligible(self):
        candidates = [
            article("Unlisted Artist shares a studio update", 4.8, "https://d/older"),
            article("Another New Artist announces a record", 3.4, "https://d/newer"),
        ]
        selected, _ = agent.choose_deadikace_page_article(candidates, {}, {})
        self.assertIsNone(selected)

    def test_blacklisted_artists_and_genres_are_rejected(self):
        candidates = [
            article("Oasis hints at a comeback", 0.1, "https://d/oasis"),
            article("Yeah Yeah Yeahs announce a new show", 0.2, "https://d/yyy"),
            article("The Beatles return in a punk rock documentary", 0.4, "https://d/punk"),
            article("Eric Clapton announces a new archive", 0.5, "https://d/allowed"),
        ]
        selected, _ = agent.choose_deadikace_page_article(candidates, {}, {})
        self.assertEqual("https://d/allowed", selected["url"])

    def test_scorpions_are_eligible_on_deadikace(self):
        self.assertTrue(agent.is_deadikace_article_eligible("Scorpions postpone their tour"))
        self.assertTrue(agent.is_deadikace_article_eligible(
            "Scorpions announce a farewell heavy metal show"))

    def test_named_heavy_metal_exceptions_remain_eligible(self):
        self.assertTrue(
            agent.is_deadikace_article_eligible(
                "Metallica announces a heavy metal archive"
            )
        )
        self.assertFalse(
            agent.is_deadikace_article_eligible(
                "Eric Clapton joins an alternative rock project"
            )
        )

    def test_allowlisted_article_older_than_five_days_is_rejected(self):
        candidate = article(
            "David Gilmour shares a studio update", 5.01, "https://d/old-allowed"
        )
        selected, _ = agent.choose_deadikace_page_article([candidate], {}, {})
        self.assertIsNone(selected)


class DeadikaceDryRunTests(unittest.TestCase):
    def test_no_eligible_article_finishes_without_failing_or_posting(self):
        articles = [{
            "title": "Latest News article that is not on the priority list",
            "url": "https://d/unlisted",
            "source": "Deadikace",
        }]
        with (
            mock.patch.object(agent, "TARGET_PAGE", "DEADIKACE"),
            mock.patch.object(agent, "resolve_gemini_endpoint"),
            mock.patch.object(agent, "load_posted", return_value={}) as load_posted,
            mock.patch.object(
                agent,
                "scrape_articles",
                return_value=(articles, {
                    "Deadikace": {"reachable": True, "count": 1, "error": None}
                }),
            ),
            mock.patch.object(agent, "rank_articles", return_value=articles),
            mock.patch.object(
                agent, "choose_deadikace_page_article", return_value=(None, False)
            ),
            mock.patch.object(agent, "generate_caption") as generate_caption,
            mock.patch.object(agent, "post_to_facebook") as post_to_facebook,
        ):
            agent.main()

        load_posted.assert_called_once_with("DEADIKACE")
        generate_caption.assert_not_called()
        post_to_facebook.assert_not_called()


class CaptionValidationTests(unittest.TestCase):
    shared_run = (
        "David Gilmour surprised listeners when the band revealed these carefully "
        "preserved recordings"
    )
    caption = (
        f"{shared_run} during a quiet studio presentation today. "
        "The collection adds several alternate performances and candid moments, "
        "giving longtime followers a clearer view of how the sessions developed "
        "without changing the familiar character of the music. "
        "Further details explain the careful restoration process, the musicians "
        "involved, and why this material is finally ready to reach listeners after "
        "remaining unheard for so long."
    )

    def test_single_incidental_twelve_word_run_is_allowed(self):
        article_data = {
            "title": "David Gilmour opens a rare studio archive",
            "excerpt": self.shared_run,
        }
        self.assertIsNone(agent._validate_caption(self.caption, article_data))

    def test_two_overlapping_twelve_word_runs_are_rejected(self):
        article_data = {
            "title": "David Gilmour opens a rare studio archive",
            "excerpt": f"{self.shared_run} during",
        }
        reason = agent._validate_caption(self.caption, article_data)
        self.assertIn("2 verbatim 12-word run", reason)

    def test_full_name_is_enough_for_title_case_headline_subject(self):
        caption = (
            "Guitar virtuoso Joe Satriani recalled a chaotic festival appearance "
            "where armed police escorted him offstage in Malaysia. The incident "
            "happened while he shared a concert lineup with progressive rock "
            "pioneers Jethro Tull, a band he had admired since childhood. Satriani "
            "has continued to draw inspiration from classic progressive rock and "
            "still listens to those records while touring. His influence remains "
            "visible in modern guitar music and live performance."
        )
        article_data = {
            "title": "Joe Satriani Recalls Being Escorted Offstage by Armed Police",
            "excerpt": "The incident happened during a festival appearance in Malaysia.",
        }
        self.assertIsNone(agent._validate_caption(caption, article_data))

    def test_known_artist_is_not_outvoted_by_generic_title_case_words(self):
        caption = (
            "Aerosmith hit rock bottom in the early 1980s as severe substance "
            "abuse and internal conflict rapidly tore the group apart. At a "
            "concert in Maine, frontman Steven Tyler pretended to have a seizure "
            "on stage to escape performing while intoxicated after running out of "
            "cocaine, forcing the group to scrap a week of live performances. "
            "Guitarist Joe Perry had already walked away during the sessions for "
            "their previous record, while Perry struggled on the road with his "
            "solo project and severe substance abuse."
        )
        article_data = {
            "title": "Inside Aerosmith's Brutal Early '80s Collapse and Drug Era",
            "excerpt": "A retrospective on Aerosmith's difficult early 1980s period.",
        }
        self.assertIsNone(agent._validate_caption(caption, article_data))

    def test_headline_member_can_anchor_caption_when_band_is_also_named(self):
        caption = (
            "Billy Gibbons is defending ZZ Top's decision to continue with a new "
            "lineup after the deaths of Dusty Hill and Frank Beard. The guitarist "
            "said the band has become a hybrid act while keeping its musical legacy "
            "alive on the road. He also explained that the former members helped "
            "choose the musicians who would eventually replace them, helping the "
            "band continue its long-running touring legacy."
        )
        article_data = {
            "title": "Billy Gibbons Defends ZZ Top's New Lineup After Losses",
            "excerpt": "Billy Gibbons discussed ZZ Top's current touring lineup.",
        }
        self.assertIsNone(agent._validate_caption(caption, article_data))


class GeminiResilienceTests(unittest.TestCase):
    def test_transient_primary_switches_to_cached_failover_model(self):
        article_data = {
            "title": "David Gilmour announces a new album",
            "excerpt": "David Gilmour discussed the new album and its recording sessions.",
        }
        caption = (
            "David Gilmour has announced a new album after returning to the studio. "
            "The project grew from recording sessions focused on guitar, melody, and "
            "the atmosphere that has defined his work for decades. Further details "
            "about the release and the musicians involved are expected as the album "
            "moves toward its public launch later this year, with more announcements "
            "expected soon for longtime listeners around the world."
        )
        throttled = mock.Mock(status_code=429, headers={})
        success = mock.Mock(status_code=200, headers={})
        success.json.return_value = {
            "candidates": [{
                "finishReason": "STOP",
                "content": {"parts": [{"text": caption}]},
            }]
        }
        with (
            mock.patch.object(
                agent,
                "resolve_gemini_endpoint",
                return_value=("v1beta", "gemini-flash-latest", "primary-url"),
            ),
            mock.patch.object(
                agent,
                "_gemini_failover_endpoint_cache",
                [("v1beta", "gemini-flash-lite-latest", "failover-url")],
            ),
            mock.patch.object(
                agent.requests,
                "post",
                side_effect=[throttled, success],
                create=True,
            ),
            mock.patch.object(agent.time, "sleep"),
        ):
            result = agent.generate_caption(article_data)

        self.assertEqual(caption, result)


class ImageRuleTests(unittest.TestCase):
    def test_supplied_deadikace_logo_has_real_transparency(self):
        logo = Image.open(ROOT / "brand_logo.png")
        self.assertEqual("RGBA", logo.mode)
        self.assertEqual((0, 255), logo.getchannel("A").getextrema())

    def test_deadikace_logo_loader_trims_transparent_export_canvas(self):
        padded_logo = Image.new("RGBA", (200, 300), (0, 0, 0, 0))
        padded_logo.paste((200, 0, 0, 255), (50, 40, 122, 150))

        with (
            mock.patch.object(agent, "TARGET_PAGE", "DEADIKACE"),
            mock.patch.object(agent, "_logo_cache", None),
            mock.patch.object(agent.Image, "open", return_value=padded_logo),
        ):
            loaded = agent._get_logo()

        self.assertEqual((72, 110), loaded.size)

    def test_deadikace_logo_keeps_its_aspect_ratio_and_reference_position(self):
        canvas = Image.new("RGB", (1080, 1350), (10, 20, 30))
        logo = Image.new("RGBA", (72, 110), (200, 0, 0, 255))

        with mock.patch.object(agent, "_get_logo", return_value=logo):
            rendered = agent._add_deadikace_corner_logo(canvas)

        changed = Image.new("1", rendered.size)
        changed_pixels = changed.load()
        rendered_pixels = rendered.load()
        for y in range(rendered.height):
            for x in range(rendered.width):
                changed_pixels[x, y] = rendered_pixels[x, y] != (10, 20, 30)

        self.assertEqual((31, 23, 103, 133), changed.getbbox())

    def test_deadikace_watermark_does_not_change_page_a_renderer(self):
        canvas = Image.new("RGB", (1080, 1440), (10, 20, 30))
        logo = Image.new("RGBA", (72, 110), (200, 0, 0, 255))

        with (
            mock.patch.object(agent, "TARGET_PAGE", "A"),
            mock.patch.object(agent, "_get_logo", return_value=logo),
        ):
            rendered = agent._add_watermark_logo(canvas)

        # Page A deliberately keeps its existing 151 x 151 square watermark.
        self.assertEqual((200, 0, 0), rendered.getpixel((32, 32)))
        self.assertEqual((200, 0, 0), rendered.getpixel((182, 182)))
        self.assertEqual((10, 20, 30), rendered.getpixel((183, 183)))

    def test_page_a_layout_rules_remain_unchanged(self):
        cases = (
            (
                [{"orientation": "vertical"}, {"orientation": "square"}],
                "vertical_fill",
            ),
            (
                [{"orientation": "vertical"}, {"orientation": "horizontal"}],
                "mixed_collage",
            ),
            (
                [{"orientation": "horizontal"}, {"orientation": "horizontal"}],
                "horizontal_collage",
            ),
            ([{"orientation": "square"}], "vertical_fill"),
        )
        for images, expected in cases:
            with self.subTest(expected=expected):
                layout, _ = agent.choose_image_layout(images, target_page="A")
                self.assertEqual(expected, layout)

    def test_deadikace_template_layout_rules(self):
        cases = (
            (
                [{"orientation": "vertical"}, {"orientation": "square"}],
                "deadikace_template_c",
            ),
            (
                [{"orientation": "vertical"}, {"orientation": "horizontal"}],
                "deadikace_template_c",
            ),
            (
                [{"orientation": "horizontal"}, {"orientation": "horizontal"}],
                "deadikace_template_c",
            ),
            ([{"orientation": "square"}], "deadikace_template_b"),
            ([{"orientation": "vertical"}], "deadikace_template_c"),
        )
        for images, expected in cases:
            with self.subTest(expected=expected):
                layout, _ = agent.choose_image_layout(images, target_page="DEADIKACE")
                self.assertEqual(expected, layout)

    def test_deadikace_template_a_is_tall_and_other_boxes_are_unchanged(self):
        self.assertEqual((0, 280, 1122, 1122), agent.DEADIKACE_TEMPLATE_A_BOX)
        self.assertEqual((184, 324, 938, 1078), agent.DEADIKACE_TEMPLATE_B_BOX)
        self.assertEqual((128, 180, 994, 1322), agent.DEADIKACE_TEMPLATE_C_BOX)

    def test_page_a_single_horizontal_rule_is_unchanged(self):
        images = [{"orientation": "horizontal", "bytes": b"x"}]
        layout, _ = agent.choose_image_layout(images, target_page="A")
        self.assertEqual("template", layout)

    def test_deadikace_single_horizontal_skips_template(self):
        images = [{"orientation": "horizontal", "bytes": b"x"}]
        layout, _ = agent.choose_image_layout(images, target_page="DEADIKACE")
        self.assertEqual("deadikace_template_a", layout)

    def test_large_deadikace_horizontal_is_1080_by_566(self):
        source = Image.new("RGB", (1600, 900), (20, 30, 40))
        source_bytes = BytesIO()
        source.save(source_bytes, format="JPEG")
        logo = Image.new("RGBA", (100, 100), (220, 0, 0, 255))

        with mock.patch.object(agent, "_get_logo", return_value=logo):
            result = agent.make_deadikace_horizontal(source_bytes.getvalue())

        rendered = Image.open(BytesIO(result))
        self.assertEqual((1080, 566), rendered.size)

    def test_small_deadikace_horizontal_is_not_upscaled(self):
        source = Image.new("RGB", (800, 400), (20, 30, 40))
        source_bytes = BytesIO()
        source.save(source_bytes, format="JPEG")
        logo = Image.new("RGBA", (100, 100), (220, 0, 0, 255))

        with mock.patch.object(agent, "_get_logo", return_value=logo):
            result = agent.make_deadikace_horizontal(source_bytes.getvalue())

        rendered = Image.open(BytesIO(result))
        self.assertEqual((800, 400), rendered.size)

    def test_deadikace_template_renderers_use_supplied_frame_size(self):
        def jpeg(width, height, color):
            image = Image.new("RGB", (width, height), color)
            buf = BytesIO()
            image.save(buf, format="JPEG")
            return buf.getvalue()

        blank_frame = Image.new("RGB", agent.DEADIKACE_TEMPLATE_SIZE, (8, 8, 8))
        with mock.patch.object(agent, "_load_deadikace_template", return_value=blank_frame):
            outputs = (
                agent.make_deadikace_template_a(jpeg(1600, 900, (80, 20, 20))),
                agent.make_deadikace_template_b(jpeg(900, 900, (20, 80, 20))),
                agent.make_deadikace_template_c_from_vertical(
                    jpeg(900, 1600, (20, 20, 80))
                ),
                agent.make_deadikace_template_c_from_horizontal_collage(
                    jpeg(1600, 900, (80, 80, 20)),
                    jpeg(1600, 900, (20, 80, 80)),
                ),
                agent.make_deadikace_template_c_from_mixed_collage(
                    jpeg(900, 1600, (80, 20, 80)),
                    jpeg(1600, 900, (20, 80, 80)),
                ),
            )

        for output in outputs:
            with self.subTest(output=output[:8]):
                self.assertEqual(
                    agent.DEADIKACE_TEMPLATE_SIZE,
                    Image.open(BytesIO(output)).size,
                )


class ScheduleGuardTests(unittest.TestCase):
    def test_delayed_scheduled_runner_is_tolerated(self):
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}):
            agent.enforce_scheduled_post_time(datetime(2026, 9, 3, 22, 1))

    def test_exact_scheduled_slot_is_allowed(self):
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}):
            agent.enforce_scheduled_post_time(datetime(2026, 8, 29, 16, 0))

    def test_manual_workflow_is_not_time_gated(self):
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}):
            agent.enforce_scheduled_post_time(datetime(2026, 8, 29, 2, 38))


class DeadikaceSourceRecoveryTests(unittest.TestCase):
    def test_category_timeout_uses_homepage_latest_news_recovery(self):
        news_card = mock.Mock()
        news_card.get_text.return_value = (
            "A sufficiently long Latest News headline for testing"
        )
        news_card.get.side_effect = lambda key, default="": {
            "href": "https://deadikace.com/latest-story/"
        }.get(key, default)
        soup = mock.Mock()
        soup.select.return_value = [news_card]
        with (
            mock.patch.object(agent, "SOURCES", [
                (
                    "Deadikace",
                    "https://deadikace.com/category/rock-music-trends/",
                    agent.DEADIKACE_LATEST_NEWS_SELECTOR,
                ),
            ]),
            mock.patch.object(
                agent,
                "_fetch_source_html",
                side_effect=[
                    (None, RuntimeError("category connect timeout")),
                    ("homepage html", None),
                ],
            ),
            mock.patch.object(agent, "_fetch_deadikace_posts",
                              return_value=([{"title": "An older REST-only Latest News story",
                                              "url": "https://deadikace.com/older-story/",
                                              "source": "Deadikace"}], None)) as fetch_rest,
            mock.patch.object(agent, "BeautifulSoup", return_value=soup),
        ):
            articles, status = agent.scrape_articles()

        self.assertEqual("https://deadikace.com/latest-story/", articles[0]["url"])
        # The 9 homepage cards are topped up from the same-site REST list.
        self.assertEqual("https://deadikace.com/older-story/", articles[1]["url"])
        self.assertEqual(2, status["Deadikace"]["count"])
        fetch_rest.assert_called_once_with(public=True)

    def test_unreachable_html_uses_same_site_rest_recovery(self):
        recovered = [{
            "title": "Deadikace recovered article headline",
            "url": "https://deadikace.com/recovered-story/",
            "source": "Deadikace",
        }]
        with (
            mock.patch.object(agent, "SOURCES", [
                ("Deadikace", "https://deadikace.com/", "a.dk-news__card"),
            ]),
            mock.patch.object(
                agent,
                "_fetch_source_html",
                return_value=(None, RuntimeError("connect timeout")),
            ),
            mock.patch.object(
                agent,
                "_fetch_deadikace_posts",
                return_value=(recovered, None),
            ) as fetch_rest,
        ):
            articles, status = agent.scrape_articles()

        fetch_rest.assert_called_once_with(public=True)
        self.assertEqual(recovered, articles)
        self.assertEqual(
            {"reachable": True, "count": 1, "error": None},
            status["Deadikace"],
        )
        self.assertTrue(all(item["source"] == "Deadikace" for item in articles))

    def test_latest_news_selector_excludes_homepage_hero_slides(self):
        self.assertEqual("a.dk-news__card", agent.DEADIKACE_LATEST_NEWS_SELECTOR)
        self.assertNotIn("dk-hero__slide", agent.DEADIKACE_LATEST_NEWS_SELECTOR)


class DeadikaceCategoryTests(unittest.TestCase):
    def test_source_uses_latest_news_category(self):
        deadikace_source = next(
            source for source in agent.SOURCES if source[0] == agent.PRIORITY_SOURCE
        )
        self.assertEqual(
            "https://deadikace.com/category/rock-music-trends/",
            deadikace_source[1],
        )
        self.assertTrue(deadikace_source[2].startswith(agent.DEADIKACE_LATEST_NEWS_SELECTOR))
        self.assertNotIn("dk-feature", deadikace_source[2])

    def test_rest_category_lookup_uses_latest_news_slug(self):
        response = mock.Mock()
        response.json.return_value = [{"id": 42}]
        with mock.patch.object(agent.requests, "get", return_value=response, create=True) as get:
            category_id = agent._fetch_deadikace_category_id(
                "https://deadikace.com",
                {"Accept": "application/json"},
            )

        response.raise_for_status.assert_called_once_with()
        self.assertEqual(42, category_id)
        self.assertEqual(
            "rock-music-trends",
            get.call_args.kwargs["params"]["slug"],
        )


if __name__ == "__main__":
    unittest.main()


class DeadikaceCatchUp(unittest.TestCase):
    def test_top_performers_are_eligible(self):
        for title in ("Deep Purple Confirm New 2027 Album and Rescheduled Tour Dates",
                      "Ann Wilson Shares Positive Surgery Update After Breaking Femur",
                      "Steve Lukather Details Alex Van Halen's New Archival Project"):
            self.assertTrue(agent.is_deadikace_article_eligible(title), title)
        self.assertFalse(agent.is_deadikace_article_eligible(
            "Goo Goo Dolls Release Covers Album Borrowed"))

    def test_hours_since_last_post(self):
        now = agent.datetime.now()
        posted = {"u1": {"posted_at": (now - agent.timedelta(hours=30)).isoformat()},
                  "u2": {"posted_at": (now - agent.timedelta(hours=3)).isoformat()}}
        self.assertAlmostEqual(3, agent.hours_since_last_post(posted), delta=0.1)
        self.assertIsNone(agent.hours_since_last_post({}))

    def test_priority_queue_skips_posted_and_old(self):
        import json, tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(["https://deadikace.com/a/", "https://deadikace.com/b/",
                       "https://deadikace.com/c/"], f)
        ages = {"https://deadikace.com/b/": 9.0, "https://deadikace.com/c/": 1.0}

        def fake_manual(url, posted):
            return {"title": "T " + url, "url": url, "_age_days": ages[url]}, False

        with mock.patch.object(agent, "choose_manual_deadikace_article", fake_manual):
            art = agent.choose_priority_queue_article({"https://deadikace.com/a/": {}}, f.name)
        self.assertEqual("https://deadikace.com/c/", art["url"])

    def test_queue_file_is_valid(self):
        import json
        queue = json.load(open(ROOT / "priority_queue_DEADIKACE.json"))
        self.assertTrue(all(u.startswith("https://deadikace.com/") for u in queue))


class ScoreCache(unittest.TestCase):
    def test_score_is_kept_between_slots(self):
        import tempfile
        calls = []

        def fake(prompt, system=None, temperature=None):
            calls.append(prompt)
            return [{"id": 0, "score": 7 if len(calls) == 1 else 3, "main_artist": "Journey", "reason": "x"}]

        old = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
                        mock.patch.object(agent, "gemini_json", fake), \
                        mock.patch.object(agent, "commit_files"):
                    a1 = [{"title": "Journey Adds New 2027 Dates", "url": "https://deadikace.com/j/"}]
                    agent.score_articles_for_engagement(a1, agent.PAGE_DEADIKACE)
                    a2 = [{"title": "Journey Adds New 2027 Dates", "url": "https://deadikace.com/j/"}]
                    agent.score_articles_for_engagement(a2, agent.PAGE_DEADIKACE)
            finally:
                os.chdir(old)
        self.assertEqual(1, len(calls))
        self.assertEqual(7, a2[0]["_engagement"])


class Evergreen(unittest.TestCase):
    POOL = [
        {"title": "Deep Purple Smoke on the Water story behind the fire", "url": "https://deadikace.com/a/",
         "excerpt": "", "source": "Deadikace"},
        {"title": "Black Sabbath announce 2026 tour dates", "url": "https://deadikace.com/b/",
         "excerpt": "", "source": "Deadikace"},
    ]

    def _choose(self, posted, scores):
        def fake(prompt, system=None, temperature=None):
            return [{"id": i, "score": s} for i, s in enumerate(scores)]
        with mock.patch.object(agent, "gemini_json", fake), \
                mock.patch.object(agent, "fetch_article_details", return_value=("", "Full text", "")):
            return agent.choose_evergreen_article(posted, candidates=[dict(c) for c in self.POOL])

    def test_quiet_page_gets_the_best_story(self):
        old = (agent.datetime.now() - agent.timedelta(hours=30)).isoformat()
        art = self._choose({"x": {"posted_at": old}}, [8, 2])
        self.assertEqual("https://deadikace.com/a/", art["url"])
        self.assertTrue(art["_evergreen"])

    def test_not_when_page_posted_recently_or_story_weak(self):
        recent = (agent.datetime.now() - agent.timedelta(hours=3)).isoformat()
        self.assertIsNone(self._choose({"x": {"posted_at": recent}}, [9, 2]))
        old = (agent.datetime.now() - agent.timedelta(hours=30)).isoformat()
        self.assertIsNone(self._choose({"x": {"posted_at": old}}, [6, 5]))

    def test_once_a_day_and_never_a_story_already_posted(self):
        old = (agent.datetime.now() - agent.timedelta(hours=30)).isoformat()
        today = agent.datetime.now().date().isoformat()
        with mock.patch.object(agent, "hours_since_last_post", return_value=25):
            self.assertIsNone(self._choose({"y": {"posted_at": today + "T00:01:00", "kind": "evergreen"}}, [9, 2]))
        self.assertIsNone(self._choose({"https://deadikace.com/a/": {"posted_at": old}}, [2]))

    def test_caption_prompt_marks_archive_story(self):
        self.assertIn("ARCHIVE STORY", agent.EVERGREEN_CAPTION_NOTE)


def test_death_is_never_same_story_as_older_news():
    import post_agent as pa
    assert not pa.same_story("Journey Drummer Deen Castronovo Dead at 62",
                             "Journey Drummer Deen Castronovo Officially Leaves Band")
    assert not pa.same_story("Ozzy Osbourne Hospitalized After Fall",
                             "Ozzy Osbourne Announces Final Show Details")
    assert pa.same_story("Journey Drummer Deen Castronovo Dead at 62",
                         "Journey Drummer Deen Castronovo Dies at 62")
    assert pa.same_story("Journey Drummer Deen Castronovo Officially Leaves Band",
                         "Deen Castronovo Officially Leaves Journey")


def test_fresh_article_age_not_negative():
    from datetime import datetime, timedelta, timezone
    import post_agent as pa
    soon = datetime.now(timezone.utc) + timedelta(hours=1)
    assert pa._article_age_days(soon) == 0.0


def test_title_case_headline_needs_only_the_band_name():
    import post_agent as pa
    cap = ("Rush say their 2026 reunion tour felt like a miracle after years of doubt about ever playing again. 🤘\n\n"
           "Geddy Lee and Alex Lifeson admitted they were unsure the band could return without Neil Peart. "
           "The run ended up selling out arenas across North America.\n\nRead the full story in the comments below 👇")
    art = {"title": "Rush Call 2026 Reunion Tour A Miracle After Doubt", "excerpt": ""}
    assert pa._validate_caption(cap, art) is None
