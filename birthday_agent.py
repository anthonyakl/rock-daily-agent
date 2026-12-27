"""
Birthday / tribute posts for the Deadikace and Rock Music News Facebook pages.

Flow for a scheduled birthday slot (one post per run at most):
  1. On the first birthday slot of the day, read the homepage "Rock Birthdays
     Today" widget on deadikace.com, open every artist profile, and ask Gemini
     which artists deserve a post on THIS page (fame + genre rules supplied by
     the page owner). The ordered plan is saved in posted_birthdays_<page>.json
     so every later slot that day works from the same decision.
  2. Take the next planned artist not yet posted, pick a verified photo of
     them, render the visual (page logo top-left; name + birth-death dates for
     artists who have died), write the caption, post it, and add the profile
     link as a comment.
  3. If no usable photo exists, open a GitHub issue / send an email so the page
     owner can post it by hand, and move on to the next planned artist.

Manual runs (workflow "Birthday — Manual Test / Post") supply an artist profile
URL, optionally an image URL, and default to PREVIEW mode: the caption and the
finished image are produced and saved, but nothing is posted to Facebook.
"""

import json
import os
import random
import re
import smtplib
import sys
from datetime import date, datetime
from email.message import EmailMessage
from io import BytesIO
from urllib.parse import urlparse, quote

import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageStat

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


def _agent():
    """The running post_agent module (also when post_agent runs as __main__)."""
    main = sys.modules.get("__main__")
    if main is not None and hasattr(main, "post_to_facebook") and hasattr(main, "SCHEDULE_SLOTS"):
        return main
    import post_agent
    return post_agent


ROOT = os.path.dirname(os.path.abspath(__file__))
DEADIKACE_HOME_URL = "https://deadikace.com/"
BIRTHDAY_HISTORY_FILES = {
    "A": "posted_birthdays_A.json",
    "DEADIKACE": "posted_birthdays_DEADIKACE.json",
}
PAGE_LABELS = {"A": "Rock Music News", "DEADIKACE": "Deadikace"}
OVERRIDE_DIR = os.path.join(ROOT, "assets", "birthday_overrides")
FONT_BOLD = os.path.join(ROOT, "assets", "fonts", "OpenSans-Bold.ttf")
FONT_EXTRABOLD = os.path.join(ROOT, "assets", "fonts", "OpenSans-ExtraBold.ttf")
PREVIEW_DIR = os.path.join(ROOT, "preview_out")

CANVAS_W, CANVAS_H = 1080, 1350          # 4:5 portrait, like the reference posts
MIN_SOURCE_CROP_HEIGHT = 750             # 4:5 portrait crop needs at least this many px tall
MIN_SOURCE_WIDTH = 600                   # otherwise keep the photo's own shape if this wide
MAX_LANDSCAPE_RATIO = 1.91               # widest image Facebook shows without cropping
MIN_IMAGE_QUALITY = 6                    # Gemini 1-10 photo quality floor
MAX_VISION_CHECKS = 8
NEW_YORK = "America/New_York"
COMMONS_UA = "DeadikaceRockDailyAgent/1.0 (https://deadikace.com; facebook post automation)"

# Where missing-photo alerts are emailed: the NOTIFY_EMAIL secret, or the
# SMTP account itself. No address is kept in the code.
NOTIFY_EMAIL = os.environ.get("NOTIFY_EMAIL") or os.environ.get("SMTP_USERNAME", "")

MONTH_ABBR = {
    1: "JAN", 2: "FEB", 3: "MARCH", 4: "APRIL", 5: "MAY", 6: "JUNE",
    7: "JULY", 8: "AUG", 9: "SEPT", 10: "OCT", 11: "NOV", 12: "DEC",
}


# ── Small helpers ────────────────────────────────────────────────────────────
def today_new_york():
    if ZoneInfo is None:
        return date.today()
    return datetime.now(ZoneInfo(NEW_YORK)).date()


def ordinal(n):
    n = int(n)
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def parse_long_date(text):
    """'November 5, 1941' -> date; '1973' -> None."""
    text = (text or "").strip()
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def slug_from_url(url):
    path = urlparse(url or "").path.strip("/")
    return path.split("/")[-1] if path else ""


def normalise_artist_url(url):
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in ("deadikace.com", "www.deadikace.com"):
        raise RuntimeError("Artist URL must be a https://deadikace.com/artists/... profile URL.")
    if not parsed.path.startswith("/artists/"):
        raise RuntimeError("Artist URL must point to a /artists/ profile page.")
    path = parsed.path if parsed.path.endswith("/") else parsed.path + "/"
    return f"https://deadikace.com{path}"


def hashtag_for(name):
    folded = _agent()._ascii_fold(name or "")
    words = re.findall(r"[A-Za-z0-9]+", folded.replace("&", " and "))
    return "#" + "".join(w[:1].upper() + w[1:] for w in words)


def _norm(text):
    text = _agent()._ascii_fold(text or "").lower()
    text = text.replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]+", " ", text)).strip()


def fetch_html(url, label=None):
    pa = _agent()
    html, error = pa._fetch_source_html(label or url, url)
    if html is None:
        raise RuntimeError(f"Could not fetch {url}: {error}")
    return html


# ── Deadikace parsing ────────────────────────────────────────────────────────
def parse_birthday_widget(html):
    """Every artist in the homepage 'Rock Birthdays Today' widget (all pages)."""
    soup = BeautifulSoup(html, "html.parser")
    panel = soup.select_one("section.dk-birthdays") or soup
    out = []
    seen = set()
    for a in panel.select("a.dk-birthday"):
        url = (a.get("href") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        name_el = a.select_one(".dk-birthday__name")
        note_el = a.select_one(".dk-birthday__note")
        born_el = a.select_one(".dk-birthday__born")
        age_el = a.select_one(".dk-birthday__age")
        born_txt = born_el.get_text(" ", strip=True) if born_el else ""
        age_txt = age_el.get_text(" ", strip=True) if age_el else ""
        born_year = re.search(r"(\d{4})", born_txt)
        died_year = re.search(r"D\.\s*(\d{4})", age_txt, re.I)
        age = re.search(r"(\d{1,3})\s*YRS", age_txt, re.I)
        out.append({
            "name": name_el.get_text(" ", strip=True) if name_el else "",
            "url": url,
            "slug": slug_from_url(url),
            "note": note_el.get_text(" ", strip=True) if note_el else "",
            "born_year": int(born_year.group(1)) if born_year else None,
            "died_year": int(died_year.group(1)) if died_year else None,
            "age": int(age.group(1)) if age else None,
        })
    return out


def _parse_pilot_data(html):
    marker = "var DKFPilotData="
    i = html.find(marker)
    if i < 0:
        return {}
    txt = html[i + len(marker):]
    # LiteSpeed minifies true/false to !0 / !1.
    txt = re.sub(r"(?<=[:,\[])!0(?=[,}\]])", "true", txt)
    txt = re.sub(r"(?<=[:,\[])!1(?=[,}\]])", "false", txt)
    try:
        return json.JSONDecoder().raw_decode(txt)[0]
    except ValueError:
        return {}


def parse_artist_profile(html, url):
    soup = BeautifulSoup(html, "html.parser")
    pilot = _parse_pilot_data(html)

    facts = {}
    for fact in soup.select(".dk-fact"):
        k = fact.select_one(".dk-fact__k")
        v = fact.select_one(".dk-fact__v")
        if k and v:
            facts[k.get_text(" ", strip=True).upper()] = v.get_text(" ", strip=True)

    name_el = soup.select_one(".dk-artist__name") or soup.find("h1")
    name = (pilot.get("name") or (name_el.get_text(" ", strip=True) if name_el else "")).strip()

    life = pilot.get("life") or {}
    born = parse_long_date(life.get("born")) or parse_long_date(facts.get("BORN"))
    died_raw = (life.get("died") or facts.get("DIED") or "").strip()
    died = parse_long_date(died_raw)
    died_year = died.year if died else (int(re.search(r"\d{4}", died_raw).group(0))
                                         if re.search(r"\d{4}", died_raw) else None)
    kicker = soup.select_one(".dk-artist__kicker")
    in_memoriam = bool(kicker and "memoriam" in kicker.get_text(" ", strip=True).lower())
    alive = not (died_year or in_memoriam)

    chips = [c.get_text(" ", strip=True) for c in soup.select(".dk-artist__chips .dk-chip")]
    genres = chips or [g.strip() for g in facts.get("GENRES", "").split(",") if g.strip()]
    bands = [b.strip() for b in facts.get("BANDS", "").split(",")
             if b.strip() and b.strip() not in ("—", "-", "–", "None")]
    role_el = soup.select_one(".dk-artist__role")
    prose = soup.select_one(".dk-prose")
    bio = prose.get_text(" ", strip=True) if prose else ""
    bio = re.sub(r"\s+", " ", bio)
    timeline = [
        re.sub(r"\s+", " ", row.get_text(" ", strip=True))
        for row in soup.select(".dk-timeline__row")
    ]

    portrait = None
    img = soup.select_one(".dk-artist__portrait img")
    if img is not None:
        portrait = img.get("data-src") or img.get("src")
        if portrait and portrait.startswith("data:"):
            portrait = None
    if not portrait:
        og = soup.find("meta", property="og:image")
        portrait = og.get("content") if og else None

    gallery = []
    for item in pilot.get("gallery") or []:
        if isinstance(item, dict) and item.get("image"):
            gallery.append({
                "url": item["image"],
                "title": item.get("title", ""),
                "source": item.get("source", ""),
                "license": item.get("license", ""),
                "creator": item.get("creator", ""),
            })

    sections = {h.get_text(" ", strip=True).lower() for h in soup.select(".dk-panel__head")}
    shows = []
    for row in soup.select(".dk-shows__row"):
        when = parse_long_date((row.select_one(".dk-shows__date") or row).get_text(" ", strip=True))
        loc = row.select_one(".dk-shows__venue-loc")
        loc_text = loc.get_text(" ", strip=True) if loc else ""
        city = loc_text.split(",")[0].strip()
        if when:
            shows.append({"date": when, "city": city,
                          "us": "united states" in loc_text.lower()})

    return {
        "name": name,
        "url": url,
        "slug": slug_from_url(url),
        "sections": sections,
        "shows": shows,
        "tracks_count": len(pilot.get("tracks") or []),
        "born": born,
        "died": died,
        "died_year": died_year,
        "alive": alive,
        "genres": genres,
        "bands": bands,
        "role": role_el.get_text(" ", strip=True) if role_el else facts.get("ROLE", ""),
        "occupations": facts.get("OCCUPATIONS", ""),
        "country": facts.get("COUNTRY", ""),
        "years_active": facts.get("YEARS ACTIVE", ""),
        "bio": bio[:3500],
        "timeline": timeline[:14],
        "portrait": portrait,
        "gallery": gallery,
    }


def fetch_profile(url):
    url = normalise_artist_url(url)
    return parse_artist_profile(fetch_html(url, f"profile {slug_from_url(url)}"), url)


def is_birthday_on(profile, day):
    born = profile.get("born")
    return bool(born and born.month == day.month and born.day == day.day)


def age_on(profile, day):
    born = profile.get("born")
    if not born:
        return None
    return day.year - born.year - ((day.month, day.day) < (born.month, born.day))


def profile_text(profile):
    parts = [profile.get("name", ""), profile.get("role", ""), profile.get("occupations", ""),
             ", ".join(profile.get("genres") or []), ", ".join(profile.get("bands") or []),
             profile.get("country", ""), profile.get("years_active", ""), profile.get("bio", ""),
             " ".join(profile.get("timeline") or [])]
    return " ".join(p for p in parts if p)


def profile_summary_for_prompt(profile, day):
    born = profile.get("born")
    died = profile.get("died")
    lines = [
        f"NAME: {profile['name']}",
        f"STATUS: {'alive' if profile['alive'] else 'deceased'}",
        f"BORN: {born.strftime('%B %d, %Y') if born else 'unknown'}",
    ]
    if not profile["alive"]:
        lines.append(f"DIED: {died.strftime('%B %d, %Y') if died else profile.get('died_year') or 'unknown'}")
    age = age_on(profile, day)
    if age is not None:
        lines.append(("AGE TODAY: " if profile["alive"] else "WOULD HAVE TURNED: ") + str(age))
    lines += [
        f"GENRES: {', '.join(profile.get('genres') or []) or 'unknown'}",
        f"BANDS: {', '.join(profile.get('bands') or []) or 'none listed'}",
        f"ROLE: {profile.get('role') or ''}",
        f"OCCUPATIONS: {profile.get('occupations') or ''}",
        f"COUNTRY: {profile.get('country') or ''}",
    ]
    return "\n".join(lines)


# ── Birthday history ─────────────────────────────────────────────────────────
def _history_path(page):
    return os.path.join(ROOT, BIRTHDAY_HISTORY_FILES["A" if page == "A" else "DEADIKACE"])


def load_birthday_history(page):
    path = _history_path(page)
    if not os.path.exists(path):
        return {"days": {}, "log": {}}
    with open(path) as f:
        data = json.load(f)
    data.setdefault("days", {})
    data.setdefault("log", {})
    return data


def save_birthday_history(page, history, keep_days=21):
    history.pop("_current_slot", None)
    days = sorted(history.get("days", {}))
    for old in days[:-keep_days]:
        history["days"].pop(old, None)
    with open(_history_path(page), "w") as f:
        json.dump(history, f, indent=2, sort_keys=True)


def commit_birthday_history(page, message):
    pa = _agent()
    files = [BIRTHDAY_HISTORY_FILES["A" if page == "A" else "DEADIKACE"]]
    if os.path.exists(os.path.join(ROOT, pa.pending_comments_file(page))):
        files.append(pa.pending_comments_file(page))
    pa.commit_files(files, message)


def max_birthdays_per_day(page):
    pa = _agent()
    key = pa.PAGE_A if page == pa.PAGE_A else pa.PAGE_DEADIKACE
    return sum(1 for _, kind in pa.SCHEDULE_SLOTS[key] if kind == "birthday")


# ── Who deserves a post (Gemini, page owner's rules) ─────────────────────────
BIRTHDAY_RULES = """\
You decide which of today's artist birthdays deserve a Facebook post on two
rock pages whose audience is mostly American and aged roughly 35-70.

FAME (1-5) means how widely the artist is recognised by the general public
today, especially in the USA:
 5 household name / legend (Bob Dylan, Art Garfunkel, Grace Slick, Tina Turner)
 4 famous, instantly recognised by classic-rock fans or guitar players
   (Alvin Lee, Rory Gallagher, Gram Parsons, Roy Buchanan, Bryan Adams)
 3 known for hits or a famous band, moderately recognised (Peter Noone)
 2 known mainly to dedicated fans, side members of bands (Dennis Provisor of the
   Grass Roots, David Moyse of Air Supply)
 1 obscure

DEADIKACE page (strict, based on six months of its own Facebook results):
- LIVING artists: needs fame >= 4 AND a career at the heart of 60s-80s classic
  rock, blues rock, folk rock, Americana / country rock, southern rock,
  progressive rock or hard rock (Eagles, E Street Band, Simon & Garfunkel, Led
  Zeppelin, Dire Straits, Rolling Stones, Black Sabbath, Deep Purple, ZZ Top,
  The Who, Santana, Buddy Guy...). Their best birthday posts: Buddy Guy's 90th,
  Mark Knopfler, Don Felder, Art Garfunkel's 85th, Roy Wood's 80th, Steve Van
  Zandt.
  Also allowed (owner, Dec 23): core members of classic 70s-80s heavy metal
  bands with fame >= 4 (Iron Maiden, Judas Priest, Black Sabbath, Motorhead,
  Scorpions: Dave Murray, Bruce Dickinson, Rob Halford, Lemmy), and fame 5
  icons of 90s rock (Eddie Vedder, Chris Cornell, Kurt Cobain, Dave Grohl).
- DEAD artists (tribute): fame 5 icons whose name alone stops any
  classic-rock fan (Jimi Hendrix, Janis Joplin, Jim Morrison, John Lennon,
  George Harrison, Freddie Mercury, David Bowie, Tom Petty, Jerry Garcia,
  Elvis, Chuck Berry, Johnny Cash...), AND fame 4 players or frontmen of
  60s-70s classic, blues or hard rock who are revered in the guitarist and
  classic-rock community (Alvin Lee, Rory Gallagher, Peter Green, Johnny
  Winter, Mick Ronson, Leslie West, Paul Kossoff, Duane Allman, Gregg Allman,
  Ronnie Van Zant, Bon Scott, Phil Lynott, John Bonham, Keith Moon).
  Count fame among guitar players and classic-rock fans, not only the
  general public. Still close to zero on this page: 1950s R&B pioneers
  (Hank Ballard, Clyde McPhatter, LaVern Baker) and soul singers (Percy Sledge).
- NEVER on Deadikace: 1950s doo-wop / R&B / soul pioneers; artists remembered
  as much for abuse or violence as for music (Ike Turner); extreme, nu or
  modern metal (Slipknot, Korn, death or black metal); early or brief members (Pete Best);
  sidemen of famous bands (Martin Barre of Jethro Tull, Buck Dharma of Blue
  Oyster Cult); regional or cult names; pop-rock / arena-rock stars like Bryan
  Adams; 60s pop acts like Peter Noone; pop/R&B stars (Whitney Houston).
- Fewer, stronger posts: it is fine to post nobody on Deadikace on a given day.

ROCK MUSIC NEWS page (looser):
- Needs fame >= 3 and any rock or rock-variant genre (including pop rock,
  arena rock, heartland rock, British Invasion pop-rock, hard rock, metal).

NEVER on either page: new wave, synth-pop or post-punk acts (e.g. Mike Score of
A Flock of Seagulls), classical, electronic, hip-hop, pure pop or anyone whose
genres on their profile are not rock-related. Also never, on either page
(owner, Dec 26): artists remembered as much for violence, abuse or crimes as
for their music (Phil Spector, Ike Turner, Gary Glitter, Sid Vicious).

Calibration: Art Garfunkel (Deadikace yes, RMN yes), Gram Parsons (no, yes),
Ike Turner (no, no), Phil Spector (no, no), Hank Ballard (no, yes), Peter Noone (no, yes), Bryan
Adams (no, yes), Kirk Hammett (no, yes), Dennis Provisor (no, no), David Moyse
(no, no), Mike Score (no, no).

PRIORITY: 1 = post first. Order by fame, then alive before dead at equal fame,
then how central the genre is to the page.

Judge only from the profile data given plus your general knowledge of how
famous the artist is. Do not invent anything.
"""


# Hard block on both pages, whatever the model says (owner, Dec 26).
IDENTITY_RULE = (
    "Set identity_conflict to true when a profile's bands, dates or facts seem to "
    "belong to two different people who share the name (e.g. a 'Mick Jones' "
    "listing both Foreigner and The Clash)."
)
NEVER_POST_SLUGS = {"phil-spector", "ike-turner", "gary-glitter", "sid-vicious"}


def plan_birthdays(page, profiles, day):
    """Ordered list of profile slugs this page should post today."""
    pa = _agent()
    if not profiles:
        return [], {}
    blocks = []
    for p in profiles:
        blocks.append(profile_summary_for_prompt(p, day) + f"\nSLUG: {p['slug']}\n"
                      f"BIO START: {p.get('bio', '')[:450]}")
    prompt = (
        "Today's birthdays:\n\n" + "\n\n---\n\n".join(blocks) +
        '\n\nReturn JSON: [{"slug": "<slug>", "fame": <1-5>, "deadikace": <true|false>, '
        '"rmn": <true|false>, "identity_conflict": <true|false>, "priority": <int>, "reason": "<max 15 words>"}] '
        "with one entry per artist. " + IDENTITY_RULE
    )
    data = pa.gemini_json(prompt, system=BIRTHDAY_RULES, temperature=0.1)
    flag = "rmn" if page == pa.PAGE_A else "deadikace"
    decisions = {}
    for item in data:
        if not isinstance(item, dict) or not item.get("slug"):
            continue
        decisions[item["slug"]] = item
    by_slug = {p["slug"]: p for p in profiles}
    chosen = [s for s, d in decisions.items()
              if d.get(flag) is True and s in by_slug and s not in NEVER_POST_SLUGS
              and not d.get("identity_conflict")]
    chosen.sort(key=lambda s: (int(decisions[s].get("priority") or 99),
                               -int(decisions[s].get("fame") or 0),
                               0 if by_slug[s]["alive"] else 1))
    for slug, d in decisions.items():
        print(f"[birthday] {'POST' if slug in chosen else 'skip'} {slug}: fame "
              f"{d.get('fame')}, deadikace={d.get('deadikace')}, rmn={d.get('rmn')} — {d.get('reason')}")
    return chosen[:max_birthdays_per_day(page)], decisions


def collect_todays_profiles(day):
    html = fetch_html(DEADIKACE_HOME_URL, "Deadikace homepage (birthdays)")
    entries = parse_birthday_widget(html)
    print(f"[birthday] Widget lists {len(entries)} artist(s): "
          f"{', '.join(e['name'] for e in entries)}")
    profiles = []
    for entry in entries:
        try:
            profile = fetch_profile(entry["url"])
        except Exception as e:
            print(f"[birthday] Could not read profile {entry['url']}: {e}")
            continue
        if not is_birthday_on(profile, day):
            print(f"[birthday] skip {profile['slug']}: profile birth date "
                  f"{profile.get('born')} is not {day:%B %d} (widget/profile mismatch)")
            continue
        problem = identity_problem(profile)
        if problem:
            print(f"[birthday] skip {profile['slug']}: IDENTITY CHECK FAILED — {problem}. "
                  f"Fix the artist profile on the site before it can be posted.")
            continue
        if entry.get("born_year") and profile["born"].year != entry["born_year"]:
            # The profile has the full date and matches today, so it wins.
            print(f"[birthday] note {profile['slug']}: widget says born {entry['born_year']} but "
                  f"the profile says {profile['born']:%B %d, %Y} — using the profile date")
        profiles.append(profile)
    return profiles


# ── Captions ─────────────────────────────────────────────────────────────────
BIRTHDAY_CAPTION_SYSTEM = """\
You write birthday and tribute posts for a classic-rock Facebook page. The
first line of the post (the opener) is written for you; you write what comes
after it.

Write 2 or 3 short paragraphs (each 1-2 sentences), about 45-90 words in total,
celebrating the artist: who they are, their signature songs, bands, records or
achievements, and what made them special. Warm, admiring, punchy, the way a
passionate rock fan page writes. You may end with one short emotional closing
line (e.g. "Fearless, rebellious and unapologetically themselves.").

HARD RULES
- Every fact (songs, albums, bands, awards, dates, numbers, places) must come
  from the profile data provided. Never invent or guess anything.
- The first sentence must contain the artist's name EXACTLY as given in NAME
  (their stage name). Never use their full birth/legal name (no "Arthur Ira
  Garfunkel", no "Izear Luster Turner Jr.").
- Name their famous band or act explicitly when they had one (e.g. "Herman's
  Hermits"), never "the band" without naming it first.
- Do not say happy birthday, remembering, born on this day or the age again:
  the opener already does. Do not repeat the descriptor.
- The closing line, if any, must be your own words about their music. Never
  reuse wording from the reference posts below (no "force of nature", no
  "unapologetically", no "they simply don't make them like") and never claim
  personality traits the profile does not describe.
- Quotes: only quote words that appear word-for-word in the profile data.
  Otherwise use no quotation marks except around song titles.
- No hashtags, no links, no emoji, no questions to the reader, no
  call-to-action, no mention of a website.
- Do not repeat the opener or the age.

Reference posts written by the page owner (style only, never reuse facts):

Happy 87th Birthday, Grace Slick, the voice behind some of the most iconic
sounds of the psychedelic era.
With her fierce attitude, razor-sharp lyrics and unmistakable vocals, Grace was
never just another rock singer... she was a force of nature.
From the hypnotic spell of White Rabbit to the raw energy of Somebody to Love,
she helped give a generation its voice and challenged the conventions of her
time.
Fearless, rebellious and unapologetically herself. They simply don't make them
like Grace anymore.

Remembering the legendary Roy Buchanan on his birthday today!
Often referred to as "The World's Greatest Unknown Guitarist," Roy Buchanan was
a visionary Telecaster player whose influence far surpassed his commercial
success. He was not only a master of expressive bends but also excelled in
advanced techniques such as muting, pinch harmonics, and tone swells.
"""

ALIVE_OPENERS = ("happy_birthday", "turns_today", "legendary_turns")
DEAD_OPENERS = ("remembering", "would_have_been", "born_this_day")
PRONOUNS = {"his", "her", "their"}


def build_opener(kind, profile, day, pronoun=None, descriptor=None):
    name = profile["name"]
    age = age_on(profile, day)
    born = profile.get("born")
    if kind == "happy_birthday":
        return f"Happy {ordinal(age)} birthday to {name}!"
    if kind == "turns_today":
        return f"{name} turns {age} today!"
    if kind == "legendary_turns":
        # "The legendary The White Stripes drummer" -> "The White Stripes' legendary drummer"
        if re.match(r"(?i)the\s", descriptor or ""):
            role = next((r for r in sorted(DESCRIPTOR_ROLES, key=len, reverse=True)
                         if descriptor.lower().endswith(" " + r)), "")
            band = descriptor[: len(descriptor) - len(role)].strip() if role else descriptor
            if role:
                return f"{band}' legendary {role} turns {age} today!" if band.endswith("s") \
                    else f"{band}'s legendary {role} turns {age} today!"
        return f"The legendary {descriptor} turns {age} today!"
    if kind == "remembering":
        return f"Remembering {name} on {pronoun} birthday today."
    if kind == "would_have_been":
        return f"Remembering {name} on what would have been {pronoun} {ordinal(age)} birthday."
    if kind == "born_this_day":
        return f"{name} was born on this day in {born.year}."
    raise ValueError(kind)


DESCRIPTOR_ROLES = {
    "singer", "vocalist", "frontman", "frontwoman", "guitarist", "bassist",
    "drummer", "keyboardist", "pianist", "songwriter", "singer-songwriter",
    "organist", "saxophonist", "co-founder", "founder", "harmonica player",
}
NATIONALITIES = {
    "american", "british", "english", "canadian", "irish", "scottish", "welsh",
    "australian", "german", "french", "swedish", "dutch", "italian", "jamaican",
}


def descriptor_is_grounded(descriptor, profile):
    """
    '<famous band or act> <role>', e.g. 'Simon & Garfunkel singer' or
    'Deep Purple bassist' — the page owner's "The legendary [band] guitarist"
    template. The act must appear in the profile and not be the artist's own
    name or a nationality.
    """
    descriptor = (descriptor or "").strip()
    if not descriptor or len(descriptor.split()) > 6:
        return False
    low = descriptor.lower()
    role = next((r for r in sorted(DESCRIPTOR_ROLES, key=len, reverse=True)
                 if low.endswith(" " + r)), None)
    if not role:
        return False
    act = descriptor[: -len(role)].strip()
    if not act or act.lower() in NATIONALITIES or any(w in NATIONALITIES for w in act.lower().split()):
        return False
    if _norm(act) == _norm(profile["name"]) or " and " in act.lower() and "&" not in act:
        return False
    return _norm(act) in _norm(profile_text(profile))


def validate_birthday_body(body, profile, day, short=False):
    if not body:
        return "empty"
    words = body.split()
    low_limit, high_limit = (10, 40) if short else (30, 115)
    if len(words) < low_limit:
        return f"too short ({len(words)} words)"
    if len(words) > high_limit:
        return f"too long ({len(words)} words)"
    if re.match(r"^\S+(\s+\S+){0,4}\s+(was|is)\s+an?\s+(american|british|english|canadian)",
                body.strip(), re.I):
        return "opens with a biography line instead of their songs or achievement"
    if re.search(r"https?://|www\.|#\w|@\w", body):
        return "contains a link, hashtag or mention"
    if "?" in body:
        return "contains a question"
    first = re.split(r"(?<=[.!?])\s+", body.strip())[0]
    if profile["name"].lower() not in first.lower():
        return f"first sentence does not use the name exactly as '{profile['name']}'"
    low = body.lower()
    for phrase in ("birthday", "remembering", "born on this day", "force of nature",
                   "unapologetically", "don't make them like", "do not make them like"):
        if phrase in low:
            return f"repeats the opener or reuses reference wording ('{phrase}')"
    source = _norm(profile_text(profile))
    for quoted in re.findall(r"[\"“]([^\"”]{3,})[\"”]", body):
        if _norm(quoted).strip(" ,.") not in source:
            return f"quote not found in profile: {quoted[:40]!r}"
    allowed_numbers = set(re.findall(r"\d+", profile_text(profile)))
    age = age_on(profile, day)
    if age is not None:
        allowed_numbers.add(str(age))
    for n in re.findall(r"\d+", body):
        if n not in allowed_numbers:
            return f"number {n} is not in the profile data"
    return None


def opener_used_on_other_page(page, profile, day):
    """The opener the other Facebook page used for this artist this year, if any."""
    other = "DEADIKACE" if page == "A" else "A"
    try:
        entry = load_birthday_history(other).get("log", {}).get(f"{profile['slug']}:{day.year}")
    except Exception:
        entry = None
    return (entry or {}).get("opener")


SHORT_CAPTION_SYSTEM = """\
You write the line that follows the opener of a birthday or tribute post on a
classic-rock Facebook page. On this page, SHORT birthday posts perform best
(a one-line "Happy 90th birthday to blues legend Buddy Guy!" got 4,000
reactions; long biographies get a fraction of that): the photo does the work.

Write ONE or TWO short sentences, 12-35 words in total, that make a fan feel
something: their signature songs, the band they defined, or one striking fact.
Start with their most famous songs or achievement, never with a biography
line such as "X was an American singer".

HARD RULES
- Every fact (songs, albums, bands, awards, numbers) must come from the profile
  data provided. Never invent anything.
- The first sentence must contain the artist's name EXACTLY as given in NAME.
- Do not say happy birthday, remembering, born on this day or the age again.
- No hashtags, links, emoji, questions or calls to action.
"""


def favourite_song_question(profile, descriptor=None):
    act = ""
    if descriptor and descriptor_is_grounded(descriptor, profile):
        role = next((r for r in sorted(DESCRIPTOR_ROLES, key=len, reverse=True)
                     if descriptor.lower().endswith(" " + r)), "")
        act = descriptor[: len(descriptor) - len(role)].strip() if role else ""
    act = re.sub(r"^the\s+", "", act or profile["name"], flags=re.I)
    return f"What's your favorite {act} song?"


def generate_birthday_caption(profile, page, day, opener_kind=None, last_opener=None):
    """Returns (caption, opener_kind)."""
    pa = _agent()
    short = page != pa.PAGE_A        # Deadikace: short caption + favourite-song question
    alive = profile["alive"]
    options = list(ALIVE_OPENERS if alive else DEAD_OPENERS)
    if opener_kind is None:
        # Never repeat this page's previous opener, and never open the same way
        # as the other page did for the same artist.
        avoid = {last_opener, opener_used_on_other_page(page, profile, day)}
        choices = [o for o in options if o not in avoid] or options
        opener_kind = random.choice(choices)

    facts = profile_summary_for_prompt(profile, day)
    prompt = (
        f"{facts}\n\nBIO:\n{profile.get('bio', '')}\n\nTIMELINE:\n" +
        "\n".join(profile.get("timeline") or []) +
        "\n\nThis is a " + ("BIRTHDAY post (the artist is alive)." if alive else
                             "TRIBUTE post (the artist has died); keep the tone respectful.") +
        "\nReturn JSON: {\"pronoun\": \"his|her|their\", "
        "\"descriptor\": \"<their most famous band or act followed by ONE role word, "
        "e.g. 'Simon & Garfunkel singer', 'Deep Purple bassist', 'Herman's Hermits frontman'; "
        "the act must be named in the profile; empty string if they were only a solo artist>\", \"body\": \"<the paragraphs, separated by \\n\\n>\"}"
    )
    corrective = ""
    last_reason = None
    for _ in range(3):
        data = pa.gemini_json(prompt + corrective,
                              system=SHORT_CAPTION_SYSTEM if short else BIRTHDAY_CAPTION_SYSTEM,
                              temperature=0.8)
        if not isinstance(data, dict):
            last_reason = "not a JSON object"
            continue
        body = (data.get("body") or "").strip()
        body = re.sub(r"\n{3,}", "\n\n", body)
        reason = validate_birthday_body(body, profile, day, short=short)
        if reason:
            last_reason = reason
            print(f"[birthday] Caption rejected ({reason}) — retrying")
            corrective = f"\n\nIMPORTANT: your previous answer was rejected because: {reason}."
            continue
        pronoun = (data.get("pronoun") or "").strip().lower()
        descriptor = re.sub(r"^(the\s+)?(legendary\s+)", "", (data.get("descriptor") or "").strip(),
                            flags=re.I).strip(" .")
        kind = opener_kind
        if kind == "legendary_turns" and not descriptor_is_grounded(descriptor, profile):
            print(f"[birthday] Descriptor {descriptor!r} not grounded in profile — using another opener")
            avoid = {last_opener, opener_used_on_other_page(page, profile, day)}
            kind = next((k for k in ("turns_today", "happy_birthday") if k not in avoid), "turns_today")
        if kind in ("remembering", "would_have_been") and pronoun not in PRONOUNS:
            kind = "born_this_day"
        opener = build_opener(kind, profile, day, pronoun=pronoun, descriptor=descriptor)
        tags = f"{hashtag_for(profile['name'])} #rocknroll"
        if short:
            question = favourite_song_question(profile, descriptor)
            return f"{opener}\n\n{body}\n\n{question}\n\n{tags}", kind
        return f"{opener}\n\n{body}\n\n{tags}", kind
    raise RuntimeError(f"Birthday caption generation failed: {last_reason}")


# ── Images ───────────────────────────────────────────────────────────────────
def _download(url, headers=None):
    try:
        r = requests.get(url, headers=headers or {**_agent().SCRAPE_HEADERS, "User-Agent": COMMONS_UA},
                         timeout=(15, 60), allow_redirects=True)
        if r.status_code != 200 or len(r.content) < 15000:
            return None
        img = Image.open(BytesIO(r.content))
        img.load()
        return ImageOps.exif_transpose(img).convert("RGB")
    except Exception as e:
        print(f"[image] download failed {url[:90]}: {e}")
        return None


def output_plan(w, h):
    """
    How a photo will be framed, or None if it is too small.
    Prefer the 4:5 portrait crop (most feed space). Older artists often only
    have smaller or landscape photos: those keep their own shape (clamped
    between 4:5 and 1.91:1) instead of being rejected, as long as they are at
    least MIN_SOURCE_WIDTH wide (at most ~1.8x enlargement).
    """
    if max_crop_height(w, h) >= MIN_SOURCE_CROP_HEIGHT:
        return CANVAS_W / CANVAS_H
    ratio = min(max(w / h, CANVAS_W / CANVAS_H), MAX_LANDSCAPE_RATIO)
    usable_w = min(w, h * ratio)
    return ratio if usable_w >= MIN_SOURCE_WIDTH else None


def max_crop_height(w, h, ratio=CANVAS_W / CANVAS_H):
    """Height of the largest 4:5 crop that fits inside a w x h image."""
    return h if w / h >= ratio else w / ratio


def _wikidata_birth_dates(qids):
    try:
        r = requests.get("https://www.wikidata.org/w/api.php", params={
            "action": "wbgetentities", "ids": "|".join(qids), "props": "claims", "format": "json",
        }, headers={"User-Agent": COMMONS_UA}, timeout=20)
        r.raise_for_status()
        out = {}
        for qid, ent in (r.json().get("entities") or {}).items():
            for claim in (ent.get("claims") or {}).get("P569") or []:
                value = (((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {})
                match = re.match(r"\+?(\d{4})-(\d{2})-(\d{2})", value.get("time", ""))
                if match:
                    out.setdefault(qid, set()).add(tuple(int(x) for x in match.groups()))
        return out
    except Exception as e:
        print(f"[image] Wikidata birth-date lookup failed: {e}")
        return {}


def wikidata_qid(name, born=None):
    """
    The Wikidata item for this musician. When the birth date is known it must
    match: a name search alone once returned 'La Bolduc' (Mary Travers
    Bolduc, a Quebec singer) for Mary Travers of Peter, Paul and Mary.
    """
    try:
        r = requests.get("https://www.wikidata.org/w/api.php", params={
            "action": "wbsearchentities", "search": name, "language": "en",
            "type": "item", "limit": 10, "format": "json",
        }, headers={"User-Agent": COMMONS_UA}, timeout=20)
        r.raise_for_status()
        music = re.compile(r"musician|singer|guitarist|bassist|drummer|keyboard|songwriter|"
                           r"rock|band|vocalist|composer|pianist|record producer", re.I)
        hits = [h["id"] for h in r.json().get("search", [])
                if music.search(h.get("description", "") or "")]
        if not hits:
            return None
        if born is None:
            return hits[0]
        dates = _wikidata_birth_dates(hits)
        for qid in hits:
            if (born.year, born.month, born.day) in dates.get(qid, set()):
                return qid
        print(f"[image] Wikidata: no musician named {name} born {born} — skipping Commons")
    except Exception as e:
        print(f"[image] Wikidata lookup failed: {e}")
    return None


def _wikidata_musicians_named(name):
    """Musician items whose label or alias matches `name` exactly (case-insensitive)."""
    r = requests.get("https://www.wikidata.org/w/api.php", params={
        "action": "wbsearchentities", "search": name, "language": "en",
        "type": "item", "limit": 20, "format": "json",
    }, headers={"User-Agent": COMMONS_UA}, timeout=20)
    r.raise_for_status()
    music = re.compile(r"musician|singer|guitarist|bassist|drummer|keyboard|songwriter|"
                       r"rock|band|vocalist|composer|pianist|record producer", re.I)
    want = name.strip().lower()
    hits = []
    for h in r.json().get("search", []):
        label = (h.get("label") or "").strip().lower()
        alias = ((h.get("match") or {}).get("text") or "").strip().lower()
        if want in (label, alias) and music.search(h.get("description", "") or ""):
            hits.append({"id": h["id"], "description": h.get("description", "")})
    return hits


def _wikidata_memberships(qids):
    """{qid: set of lower-case band names} from 'member of' (P463)."""
    r = requests.get("https://www.wikidata.org/w/api.php", params={
        "action": "wbgetentities", "ids": "|".join(qids), "props": "claims", "format": "json",
    }, headers={"User-Agent": COMMONS_UA}, timeout=20)
    r.raise_for_status()
    member_of, band_ids = {}, set()
    for qid, ent in (r.json().get("entities") or {}).items():
        for claim in (ent.get("claims") or {}).get("P463") or []:
            value = (((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {})
            if value.get("id"):
                member_of.setdefault(qid, set()).add(value["id"])
                band_ids.add(value["id"])
    labels = {}
    ids = sorted(band_ids)
    for i in range(0, len(ids), 50):
        r = requests.get("https://www.wikidata.org/w/api.php", params={
            "action": "wbgetentities", "ids": "|".join(ids[i:i + 50]), "props": "labels",
            "languages": "en", "format": "json",
        }, headers={"User-Agent": COMMONS_UA}, timeout=20)
        r.raise_for_status()
        for bid, ent in (r.json().get("entities") or {}).items():
            labels[bid] = (((ent.get("labels") or {}).get("en") or {}).get("value") or "").lower()
    return {q: {labels.get(b, "") for b in bs} - {""} for q, bs in member_of.items()}


def _band_key(name):
    return re.sub(r"^the\s+", "", (name or "").lower()).strip()


def identity_problem(profile):
    """
    Dec 27: the 'Mick Jones' profile merged Foreigner's Mick Jones (born
    27 Dec 1944) with The Clash's (born 26 Jun 1955): bands from both, a
    wrong year, Clash photos. Before any birthday post we check Wikidata for
    musicians with the same name. With namesakes, the profile's full birth
    date must match exactly one of them, and its bands must not belong to
    another namesake. Returns a reason to skip, or None.
    """
    name, born = profile.get("name") or "", profile.get("born")
    if not name or not born:
        return None
    try:
        hits = _wikidata_musicians_named(name)
        if not hits:
            return None
        dates = _wikidata_birth_dates([h["id"] for h in hits])
        full = (born.year, born.month, born.day)
        exact = [h["id"] for h in hits if full in dates.get(h["id"], set())]
        same_day = [h["id"] for h in hits
                    if any((m, d) == (born.month, born.day) for _, m, d in dates.get(h["id"], set()))]
        if len(hits) == 1:
            if dates.get(hits[0]["id"]) and not exact and same_day:
                return (f"profile says born {born:%Y} but Wikidata says "
                        f"{min(dates[hits[0]['id']])[0]} — profile data looks wrong")
            return None
        # Namesakes exist.
        if len(exact) != 1:
            who = "; ".join(f"{h['description']} ({', '.join(str(y) for y, _, _ in sorted(dates.get(h['id'], set()))) or '?'})"
                            for h in hits[:4])
            return f"{len(hits)} musicians are named {name} ({who}) and the profile's birth date {born} matches {'none' if not exact else 'several'} of them"
        me = exact[0]
        bands = {_band_key(b) for b in profile.get("bands") or []} - {""}
        if bands:
            memberships = _wikidata_memberships([h["id"] for h in hits])
            mine = {_band_key(b) for b in memberships.get(me, set())}
            for other, theirs in memberships.items():
                if other == me:
                    continue
                stolen = (bands & {_band_key(b) for b in theirs}) - mine
                if stolen:
                    return (f"the profile lists {', '.join(sorted(stolen))}, which belongs to "
                            f"another musician named {name} — the profile mixes two people")
        return None
    except Exception as e:
        print(f"[birthday] Identity check unavailable for {name}: {e}")
        return None


def commons_depicting(qid, limit=8):
    """Commons files whose structured data says they depict this person."""
    try:
        r = requests.get("https://commons.wikimedia.org/w/api.php", params={
            "action": "query", "generator": "search", "gsrsearch": f"haswbstatement:P180={qid}",
            "gsrnamespace": 6, "gsrlimit": limit, "prop": "imageinfo",
            "iiprop": "url|size|mime", "iiurlwidth": 1600, "format": "json",
        }, headers={"User-Agent": COMMONS_UA}, timeout=25)
        r.raise_for_status()
        pages = (r.json().get("query") or {}).get("pages") or {}
        out = []
        for page in pages.values():
            info = (page.get("imageinfo") or [{}])[0]
            if info.get("mime") not in ("image/jpeg", "image/png"):
                continue
            out.append({
                "url": info.get("thumburl") or info.get("url"),
                "title": page.get("title", ""),
                "source": info.get("descriptionurl", ""),
                "width": info.get("width"), "height": info.get("height"),
            })
        return out
    except Exception as e:
        print(f"[image] Commons search failed: {e}")
        return []


def commons_category_files(qid, limit=20):
    """Files in the artist's own Wikimedia Commons category (Wikidata P373)."""
    try:
        r = requests.get("https://www.wikidata.org/w/api.php", params={
            "action": "wbgetclaims", "entity": qid, "property": "P373", "format": "json",
        }, headers={"User-Agent": COMMONS_UA}, timeout=20)
        r.raise_for_status()
        claims = r.json().get("claims", {}).get("P373") or []
        if not claims:
            return []
        category = claims[0]["mainsnak"]["datavalue"]["value"]
        r = requests.get("https://commons.wikimedia.org/w/api.php", params={
            "action": "query", "generator": "categorymembers", "gcmtitle": f"Category:{category}",
            "gcmtype": "file", "gcmlimit": limit, "prop": "imageinfo",
            "iiprop": "url|size|mime", "iiurlwidth": 1600, "format": "json",
        }, headers={"User-Agent": COMMONS_UA}, timeout=25)
        r.raise_for_status()
        pages = (r.json().get("query") or {}).get("pages") or {}
        out = []
        for page in pages.values():
            info = (page.get("imageinfo") or [{}])[0]
            if info.get("mime") not in ("image/jpeg", "image/png"):
                continue
            if output_plan(info.get("width") or 1, info.get("height") or 1) is None:
                continue
            out.append({"url": info.get("thumburl") or info.get("url"), "title": page.get("title", ""),
                        "source": info.get("descriptionurl", ""),
                        "width": info.get("width"), "height": info.get("height")})
        out.sort(key=lambda f: -max_crop_height(f["width"], f["height"]))
        return out
    except Exception as e:
        print(f"[image] Commons category lookup failed: {e}")
        return []


def override_image_path(slug):
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        path = os.path.join(OVERRIDE_DIR, slug + ext)
        if os.path.exists(path):
            return path
    return None


VISION_PROMPT = """\
You are checking whether a photo can be used for a Facebook birthday/tribute
post about a specific musician. Be strict: a wrong person, a guitar, an empty
stage, a poster, an album cover or a crowd shot must be rejected. The page
wants CLOSE-UP photos where the artist's face is large, sharp, well lit and
shows emotion; a dark, far-away concert shot is a poor choice.

THE MUSICIAN: {description}
{reference_note}
Look at the CANDIDATE image and answer in JSON:
{{
 "is_real_photograph": true/false,      // not a drawing, poster, album/single cover, text graphic, screenshot or collage
 "person_is_main_subject": true/false,  // one person clearly the focus, face visible
 "people_count": <int>,                 // people clearly visible
 "only_objects_or_scenery": true/false, // instrument, stage, building, crowd with no clear subject
 "same_person_as_reference": "yes"|"no"|"unsure"|"no_reference",
 "consistent_with_description": "yes"|"no"|"unsure", // gender, era/age, style plausible for this musician
 "framing": "close_up"|"medium"|"full_body"|"distant", // close_up = head and shoulders fill the frame; distant = small figure on a stage or far away
 "face_clearly_visible": true/false,    // face large, sharp, well lit, expression readable
 "quality": <1-10>,                     // sharp, well lit, face clearly visible, emotional, flattering, attractive for a tribute; a dark or far-away stage shot is 4 or less
 "subject_box": [ymin, xmin, ymax, xmax], // main person, 0-1000 scale
 "face_box": [ymin, xmin, ymax, xmax],    // their face, 0-1000 scale
 "problems": "<short>"
}}
"""


def _image_part(img, max_side=768):
    small = img.copy()
    small.thumbnail((max_side, max_side))
    buf = BytesIO()
    small.save(buf, format="JPEG", quality=85)
    import base64
    return {"inline_data": {"mime_type": "image/jpeg",
                            "data": base64.b64encode(buf.getvalue()).decode("ascii")}}


def verify_image(img, profile, reference_img=None):
    pa = _agent()
    born = profile.get("born")
    description = (
        f"{profile['name']} — {profile.get('occupations') or profile.get('role') or 'musician'}"
        f"; {', '.join(profile.get('bands') or []) or 'solo artist'}; genres "
        f"{', '.join(profile.get('genres') or [])}; born {born.year if born else '?'}"
        + ("" if profile["alive"] else f", died {profile.get('died_year') or '?'}")
        + f"; active {profile.get('years_active') or '?'}. Bio: {profile.get('bio', '')[:300]}"
    )
    parts = []
    if reference_img is not None:
        note = ("The first image is a REFERENCE photo of this musician taken from their official "
                "profile. The second image is the CANDIDATE.")
        parts.append({"text": VISION_PROMPT.format(description=description, reference_note=note)})
        parts.append(_image_part(reference_img, 512))
        parts.append(_image_part(img))
    else:
        parts.append({"text": VISION_PROMPT.format(description=description,
                                                   reference_note="No reference photo is available.")})
        parts.append(_image_part(img))
    return pa.gemini_json(parts, temperature=0.0, max_output_tokens=1024)


def _box(value):
    try:
        box = [float(v) for v in value]
        if len(box) == 4 and box[2] > box[0] and box[3] > box[1]:
            return box
    except (TypeError, ValueError):
        pass
    return None


def assess_candidate(candidate, img, profile, reference_img):
    """Returns (accepted, score, verdict_dict, reason)."""
    w, h = img.size
    crop_h = max_crop_height(w, h)
    if output_plan(w, h) is None:
        return False, 0, {}, f"too small ({w}x{h})"
    try:
        verdict = verify_image(img, profile, reference_img)
    except Exception as e:
        return False, 0, {}, f"vision check failed: {e}"
    if not isinstance(verdict, dict):
        return False, 0, {}, "vision check returned no verdict"
    same = str(verdict.get("same_person_as_reference", "unsure")).lower()
    consistent = str(verdict.get("consistent_with_description", "unsure")).lower()
    quality = int(verdict.get("quality") or 0)
    people = int(verdict.get("people_count") or 0)
    problems = []
    if not verdict.get("is_real_photograph"):
        problems.append("not a real photograph")
    if verdict.get("only_objects_or_scenery"):
        problems.append("shows objects/scenery, not the artist")
    if not verdict.get("person_is_main_subject"):
        problems.append("no single person is the main subject")
    if people < 1 or people > 2:
        problems.append(f"{people} people visible")
    if same == "no":
        problems.append("does not look like the reference photo")
    if consistent == "no":
        problems.append("inconsistent with the artist's description")
    if candidate["trust"] == "search" and same != "yes":
        problems.append("search result not confirmed as the artist")
    if quality < MIN_IMAGE_QUALITY:
        problems.append(f"quality {quality}/10")
    framing = str(verdict.get("framing", "")).lower()
    if framing in ("full_body", "distant"):
        problems.append(f"not a close-up ({framing.replace('_', ' ')})")
    if verdict.get("face_clearly_visible") is False:
        problems.append("face not clearly visible")
    subject = _box(verdict.get("subject_box"))
    face = _box(verdict.get("face_box"))
    if subject and (subject[2] - subject[0]) * (subject[3] - subject[1]) < 0.12 * 1_000_000:
        problems.append("the artist is too small in the frame")
    elif face and (face[2] - face[0]) < 120:
        problems.append("the artist's face is too small in the frame")
    if problems:
        return False, 0, verdict, "; ".join(problems)

    orientation = w / h
    score = quality * 10
    score += {"close_up": 30, "medium": 12}.get(framing, 0)
    if face:
        score += min(20, (face[2] - face[0]) / 15)      # bigger face = better
    score += 15 if orientation < 0.9 else (8 if orientation <= 1.15 else 0)
    score += min(crop_h, 2000) / 200
    score -= 12 if people == 2 else 0
    score += {"gallery": 6, "portrait": 4, "search": 0}.get(candidate["trust"], 0)
    return True, score, verdict, "ok"


def gather_candidates(profile):
    cands = []
    for item in profile.get("gallery") or []:
        cands.append({**item, "trust": "gallery", "label": f"Deadikace gallery: {item.get('title')}"})
    if profile.get("portrait"):
        cands.append({"url": profile["portrait"], "trust": "portrait", "label": "Deadikace profile photo"})
    return cands


def choose_birthday_image(profile, prefer_second=False, avoid_urls=()):
    """
    Returns (PIL image, info dict) or (None, {"reasons": [...]}).
    Order: manual override file -> Deadikace gallery -> Deadikace profile photo
    -> Wikimedia Commons files tagged as depicting the artist. Every automatic
    candidate is checked by Gemini vision before it can be used.

    The two pages use DIFFERENT photos of the same artist when possible:
    Deadikace takes the best verified photo, Rock Music News the second best
    (prefer_second), and a photo the other page already used (avoid_urls) is
    only reused when it is the only good one.
    """
    override = override_image_path(profile["slug"])
    if override:
        img = ImageOps.exif_transpose(Image.open(override)).convert("RGB")
        print(f"[image] Using page owner's override image {os.path.relpath(override, ROOT)}")
        return img, {"source": "override", "label": os.path.relpath(override, ROOT), "verdict": {}}

    reasons = []
    reference_img = _download(profile["portrait"]) if profile.get("portrait") else None
    avoid_urls = set(u for u in avoid_urls if u)
    candidates = gather_candidates(profile)
    candidates.sort(key=lambda c: c["url"] in avoid_urls)   # already-used photos last
    needed = 2 if prefer_second else 1
    checked = 0
    accepted = []

    def excellent_count():
        return sum(1 for a in accepted if a[3] and a[2]["url"] not in avoid_urls)

    def consider(cands):
        nonlocal checked
        for cand in cands:
            if checked >= MAX_VISION_CHECKS or excellent_count() >= needed:
                return
            img = _download(cand["url"])
            if img is None:
                reasons.append(f"{cand['label']}: download failed")
                continue
            ref = None if cand["trust"] == "portrait" else reference_img
            checked += 1
            ok, score, verdict, why = assess_candidate(cand, img, profile, ref)
            print(f"[image] {'ACCEPT' if ok else 'reject'} {cand['label'][:70]} "
                  f"({img.width}x{img.height}) — {why}")
            if not ok:
                reasons.append(f"{cand['label']}: {why}")
                continue
            # An excellent, vertical, curated photo is good enough: stop early
            # once we have as many as this page needs, to save Gemini quota.
            excellent = (int(verdict.get("quality") or 0) >= 8 and img.width / img.height < 0.9
                         and str(verdict.get("framing", "")).lower() == "close_up"
                         and cand["trust"] in ("gallery", "portrait"))
            accepted.append((score, img, {"source": cand["trust"], "label": cand["label"],
                                          "url": cand["url"], "verdict": verdict}, excellent))

    consider(candidates)
    if not accepted:
        qid = wikidata_qid(profile["name"], profile.get("born"))
        if qid:
            seen_urls = {c["url"] for c in candidates}
            found = [f for f in commons_depicting(qid) if f["url"] not in seen_urls]
            print(f"[image] Wikimedia Commons: {len(found)} file(s) tagged as depicting {qid}")
            consider([{**f, "trust": "search", "label": f"Commons: {f['title']}"} for f in found
                      if output_plan(f.get("width") or 1, f.get("height") or 1) is not None])
            if not accepted:
                seen_urls |= {f["url"] for f in found}
                surname = _norm(profile["name"].split()[-1])
                category = [f for f in commons_category_files(qid)
                            if f["url"] not in seen_urls and surname in _norm(f["title"])][:4]
                print(f"[image] Wikimedia Commons category: {len(category)} large file(s)")
                consider([{**f, "trust": "search", "label": f"Commons category: {f['title']}"}
                          for f in category])
        else:
            reasons.append("Wikidata: no musician entry found for a Commons search")
    if not accepted:
        return None, {"reasons": reasons or ["no candidate images at all"]}

    fresh = [a for a in accepted if a[2]["url"] not in avoid_urls] or accepted
    fresh.sort(key=lambda a: a[0], reverse=True)
    pick = fresh[1] if prefer_second and len(fresh) >= 2 else fresh[0]
    if len(fresh) < len(accepted) or (prefer_second and len(fresh) >= 2):
        print("[image] Using a different photo from the other page")
    return pick[1], pick[2]


# ── Rendering ────────────────────────────────────────────────────────────────
def crop_to_canvas(img, verdict=None):
    """
    Crop centred on the artist's face/subject: 4:5 portrait (1080x1350) when the
    photo is big enough, otherwise the photo's own shape clamped between 4:5
    and 1.91:1, always 1080 px wide.
    """
    w, h = img.size
    ratio = output_plan(w, h) or (CANVAS_W / CANVAS_H)
    out_w, out_h = CANVAS_W, round(CANVAS_W / ratio)
    face = _box((verdict or {}).get("face_box"))
    subject = _box((verdict or {}).get("subject_box"))
    focus = face or subject
    if w / h >= ratio:
        cw, ch = round(h * ratio), h
        cx = ((focus[1] + focus[3]) / 2000 * w) if focus else w / 2
        left = int(min(max(0, cx - cw / 2), w - cw))
        box = (left, 0, left + cw, ch)
    else:
        cw, ch = w, round(w / ratio)
        if face:
            cy = (face[0] + face[2]) / 2000 * h
            top = cy - 0.33 * ch
        elif subject:
            top = subject[0] / 1000 * h - 0.06 * ch
        else:
            top = (h - ch) * 0.25
        top = int(min(max(0, top), h - ch))
        box = (0, top, cw, top + ch)
    cropped = img.crop(box).resize((out_w, out_h), Image.LANCZOS)
    if box[2] - box[0] < out_w:      # enlarged: a light sharpen keeps it crisp
        cropped = cropped.filter(ImageFilter.UnsharpMask(radius=1.2, percent=60, threshold=2))

    def remap(b):
        if not b:
            return None
        y0, x0, y1, x1 = (b[0] / 1000 * h, b[1] / 1000 * w, b[2] / 1000 * h, b[3] / 1000 * w)
        sx, sy = out_w / (box[2] - box[0]), out_h / (box[3] - box[1])
        return ((x0 - box[0]) * sx, (y0 - box[1]) * sy, (x1 - box[0]) * sx, (y1 - box[1]) * sy)

    return cropped, remap(face), remap(subject)


def format_life_dates(profile):
    born, died = profile.get("born"), profile.get("died")

    def fmt(d):
        return f"{MONTH_ABBR[d.month]} {d.day}, {d.year}"
    if born and died:
        return f"{fmt(born)} - {fmt(died)}"
    if born and profile.get("died_year"):
        return f"{born.year} - {profile['died_year']}"
    return ""


def _overlap(a, b):
    if not a or not b:
        return 0.0
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    return (x1 - x0) * (y1 - y0) / max(1.0, (a[2] - a[0]) * (a[3] - a[1]))


def _font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default()


def add_name_and_dates(canvas, profile, face_box=None, subject_box=None):
    """Two-line white caption (NAME / dates) placed where it covers the least."""
    name = profile["name"].upper()
    dates = format_life_dates(profile)
    margin = 40
    cw, ch = canvas.size
    max_w = cw - 2 * margin
    name_size = min(92, int(ch * 0.068))     # 92px on the 1350px portrait canvas
    date_size = int(name_size * 0.7)
    draw = ImageDraw.Draw(canvas)
    while True:
        f_name, f_date = _font(FONT_BOLD, name_size), _font(FONT_BOLD, date_size)
        nb = draw.textbbox((0, 0), name, font=f_name)
        db = draw.textbbox((0, 0), dates, font=f_date) if dates else (0, 0, 0, 0)
        block_w = max(nb[2] - nb[0], db[2] - db[0])
        if block_w <= max_w or name_size <= 40:
            break
        name_size -= 4
        date_size = max(30, int(name_size * 0.7))
    gap = int(name_size * 0.12)
    name_h, date_h = nb[3] - nb[1], (db[3] - db[1]) if dates else 0
    block_h = name_h + (gap + date_h if dates else 0)

    gray = canvas.convert("L")
    options = []
    for anchor in ("bottom_right", "bottom_left", "bottom_center", "top_right"):
        x_right = {"bottom_right": cw - margin, "top_right": cw - margin,
                   "bottom_left": margin + block_w, "bottom_center": (cw + block_w) / 2}[anchor]
        y_top = margin + 20 if anchor == "top_right" else ch - margin - block_h - 10
        rect = (x_right - block_w, y_top, x_right, y_top + block_h)
        region = gray.crop(tuple(int(v) for v in rect))
        busy = ImageStat.Stat(region).stddev[0]
        cost = 120 * _overlap(rect, face_box) + 25 * _overlap(rect, subject_box) + busy / 4
        cost += {"bottom_right": 0, "bottom_left": 1, "bottom_center": 2, "top_right": 6}[anchor]
        options.append((cost, anchor, rect))
    _, anchor, rect = min(options)
    align = {"bottom_right": "right", "top_right": "right", "bottom_left": "left",
             "bottom_center": "center"}[anchor]

    def line_x(width):
        if align == "right":
            return rect[2] - width
        if align == "left":
            return rect[0]
        return rect[0] + (block_w - width) / 2

    lines = [(name, f_name, nb, rect[1] - nb[1])]
    if dates:
        lines.append((dates, f_date, db, rect[1] + name_h + gap - db[1]))

    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    for text, font, bb, y in lines:
        sd.text((line_x(bb[2] - bb[0]) - bb[0] + 3, y + 4), text, font=font, fill=(0, 0, 0, 230))
    shadow = shadow.filter(ImageFilter.GaussianBlur(7))
    out = Image.alpha_composite(canvas.convert("RGBA"), shadow)
    od = ImageDraw.Draw(out)
    for text, font, bb, y in lines:
        od.text((line_x(bb[2] - bb[0]) - bb[0], y), text, font=font, fill=(255, 255, 255, 255),
                stroke_width=2, stroke_fill=(0, 0, 0, 160))
    print(f"[image] Name/dates placed {anchor.replace('_', ' ')}")
    return out.convert("RGB")


def keep_original_format(img, verdict=None):
    """
    Page owner's own image (manual image URL or override file): keep its
    original shape (square stays square), only resized to 1080 px wide.
    """
    w, h = img.size
    canvas = img.resize((CANVAS_W, max(1, round(h * CANVAS_W / w))), Image.LANCZOS)
    cw, ch = canvas.size

    def to_px(b):
        b = _box(b)
        return (b[1] / 1000 * cw, b[0] / 1000 * ch, b[3] / 1000 * cw, b[2] / 1000 * ch) if b else None

    return canvas, to_px((verdict or {}).get("face_box")), to_px((verdict or {}).get("subject_box"))


def render_birthday_visual(img, profile, verdict=None, keep_format=False):
    pa = _agent()
    if keep_format:
        canvas, face, subject = keep_original_format(img, verdict)
    else:
        canvas, face, subject = crop_to_canvas(img, verdict)
    if not profile["alive"]:
        canvas = add_name_and_dates(canvas, profile, face, subject)
    if pa.is_deadikace_target():
        canvas = pa._add_deadikace_corner_logo(canvas)
    else:
        canvas = pa._add_watermark_logo(canvas)
    return pa._save_jpeg(canvas, quality=93)


# ── Notifications & preview ──────────────────────────────────────────────────
def notify_page_owner(subject, body):
    sent = False
    user, password = os.environ.get("SMTP_USERNAME"), os.environ.get("SMTP_PASSWORD")
    if user and password:
        try:
            msg = EmailMessage()
            msg["Subject"], msg["From"], msg["To"] = subject, user, NOTIFY_EMAIL
            msg.set_content(body)
            with smtplib.SMTP_SSL(os.environ.get("SMTP_HOST", "smtp.gmail.com"),
                                  int(os.environ.get("SMTP_PORT", "465")), timeout=30) as smtp:
                smtp.login(user, password)
                smtp.send_message(msg)
            print("[notify] Alert email sent")
            sent = True
        except Exception as e:
            print(f"[notify] Email failed: {e}")
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if token and repo:
        try:
            r = requests.post(f"https://api.github.com/repos/{repo}/issues",
                              headers={"Authorization": f"Bearer {token}",
                                       "Accept": "application/vnd.github+json"},
                              json={"title": subject, "body": body, "labels": []}, timeout=20)
            r.raise_for_status()
            print(f"[notify] GitHub issue opened: {r.json().get('html_url')}")
            sent = True
        except Exception as e:
            print(f"[notify] GitHub issue failed: {e}")
    if not sent:
        print(f"[notify] NOT DELIVERED — {subject}\n{body}")
    return sent


def notify_missing_image(page, profile, reasons, day):
    label = PAGE_LABELS["A" if page == "A" else "DEADIKACE"]
    kind = "birthday" if profile["alive"] else "tribute"
    subject = f"[{label}] {kind.title()} post NOT published: {profile['name']} — no usable photo"
    body = (
        f"The agent could not publish today's {kind} post for {profile['name']} on {label} "
        f"({day:%B %d, %Y}) because it found no sharp, verified photo of the artist.\n\n"
        f"Profile: {profile['url']}\n\nWhat was checked:\n" +
        "\n".join(f"- {r}" for r in reasons[:20]) +
        "\n\nTo publish it yourself, post it manually — or run the 'Birthday — Manual Test / Post' "
        "workflow with this profile URL and an image URL of your choice."
    )
    return notify_page_owner(subject, body)


def write_preview(page, profile, caption, image_bytes, info):
    os.makedirs(PREVIEW_DIR, exist_ok=True)
    base = f"{'RMN' if page == 'A' else 'DEADIKACE'}-{profile['slug']}"
    with open(os.path.join(PREVIEW_DIR, base + ".jpg"), "wb") as f:
        f.write(image_bytes)
    with open(os.path.join(PREVIEW_DIR, base + ".txt"), "w") as f:
        f.write(caption + "\n\n---\nImage source: " + info.get("label", "") + "\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(f"## Preview — {PAGE_LABELS['A' if page == 'A' else 'DEADIKACE']}: "
                    f"{profile['name']}\n\n**Image source:** {info.get('label', '')}\n\n"
                    "**Caption:**\n\n```\n" + caption + "\n```\n\n"
                    "Download the image from the *birthday-preview* artifact below, or open it "
                    "on the `birthday-previews` branch.\n\n")
    print(f"[preview] Saved {base}.jpg and {base}.txt in preview_out/")


# ── Profile-link comment ─────────────────────────────────────────────────────
def _possessive(name):
    return f"{name}'" if name.endswith("s") else f"{name}'s"


def _join(items):
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def build_profile_comment(profile, day):
    """
    The first comment, with the profile link. Instead of a generic "discover
    more", it promises what is really on that profile page (tour dates, career
    timeline, discography, free listening), so the click feels worth it.
    """
    name, url = profile["name"], profile["url"]
    sections = profile.get("sections") or set()
    listen = "listen free" in sections and profile.get("tracks_count", 1) > 0
    upcoming = [sh for sh in profile.get("shows") or [] if sh["date"] >= day]

    if profile["alive"] and upcoming:
        # The audience is mostly American: name the next US date when there is one.
        nxt = next((sh for sh in upcoming if sh.get("us")), upcoming[0])
        where = f" in {nxt['city']}" if nxt.get("city") else ""
        offer = ("All upcoming tour dates, the full story and the greatest songs to stream for free"
                 if listen else "All upcoming tour dates and the full story")
        return (f"🎟️ {name} is still on the road! Next show: {nxt['date']:%b} {nxt['date'].day}{where}. "
                f"{offer} here 👇\n{url}")

    goodies = []
    if "career timeline" in sections and profile.get("timeline"):
        goodies.append("the career timeline")
    if "discography" in sections:
        goodies.append("the full discography")
    if listen:
        goodies.append("the essential songs to stream for free")

    bands = profile.get("bands") or []
    if not profile["alive"]:
        if len(bands) >= 2:
            lead = f"🕯️ From {bands[0]} to {bands[-1]}, relive {_possessive(name)} whole story"
        elif bands:
            lead = f"🕯️ Relive {_possessive(name)} story with {bands[0]} and beyond"
        else:
            lead = f"🕯️ Relive {_possessive(name)} whole story"
    else:
        lead = f"🎸 Explore {_possessive(name)} whole story"
    if goodies:
        lead += ", with " + _join(goodies)
    return f"{lead} 👇\n{url}"


# ── Posting ──────────────────────────────────────────────────────────────────
def publish(page, profile, caption, image_bytes, history, day, opener_kind, image_url=None):
    pa = _agent()
    pa.wait_for_post_gap(pa.last_post_time(pa.load_posted(page), history.get("log", {})))
    pa.wait_for_slot_time()
    post_id = pa.post_to_facebook(caption, image_bytes)
    pa.queue_link_comment(page, post_id, build_profile_comment(profile, day))
    now = datetime.now().isoformat()
    history["log"][f"{profile['slug']}:{day.year}"] = {
        "posted_at": now, "artist": profile["name"], "opener": opener_kind, "post_id": post_id,
        "image_url": image_url,
        "slot": history.pop("_current_slot", None),
    }
    day_state = history["days"].setdefault(day.isoformat(), {"plan": [], "posted": [], "failed": []})
    if profile["slug"] not in day_state["posted"]:
        day_state["posted"].append(profile["slug"])
    history["last_opener"] = opener_kind
    return post_id


def _last_opener(history):
    return history.get("last_opener")


def make_post(page, profile, day, history, manual_image_url=None):
    """Returns (caption, image_bytes, info, opener_kind) or raises / returns None image."""
    if manual_image_url:
        img = _download(manual_image_url)
        if img is None:
            raise RuntimeError(f"Could not download the supplied image: {manual_image_url}")
        info = {"source": "manual", "label": f"supplied image {manual_image_url}", "verdict": {}}
    else:
        other = "DEADIKACE" if page == "A" else "A"
        try:
            other_entry = load_birthday_history(other).get("log", {}).get(
                f"{profile['slug']}:{day.year}") or {}
        except Exception:
            other_entry = {}
        img, info = choose_birthday_image(profile, prefer_second=(page == "A"),
                                          avoid_urls=[other_entry.get("image_url")])
        if img is None:
            return None, None, info, None
    verdict = info.get("verdict") or {}
    if info.get("source") in ("override", "manual") and not verdict.get("face_box"):
        # Ask Gemini only where the face is, to centre the crop and keep the
        # name/dates away from it. The page owner's own choice is not judged.
        try:
            verdict = verify_image(img, profile)
        except Exception as e:
            print(f"[image] Face location unavailable ({e}); using a centred crop")
            verdict = {}
    # The page owner's own image keeps its original format (no 4:5 crop);
    # photos the agent picks itself are cropped to the 4:5 portrait canvas.
    keep_format = info.get("source") in ("override", "manual")
    crop_x = os.environ.get("BIRTHDAY_CROP_X", "").strip()
    if keep_format and crop_x and img.width / img.height > 0.8:
        # Owner asked for a vertical 4:5 cut of a horizontal photo, centred at
        # crop_x (fraction of the width, 0 = left edge, 1 = right edge).
        cx = min(max(float(crop_x), 0.0), 1.0) * img.width
        w = round(img.height * 4 / 5)
        x0 = int(min(max(0, cx - w / 2), img.width - w))
        img = img.crop((x0, 0, x0 + w, img.height))
        verdict = {}
        print(f"[image] Vertical 4:5 crop at x={crop_x} -> {img.width}x{img.height}")
    if keep_format:
        print(f"[image] Keeping the supplied image's original format ({img.width}x{img.height})")
    image_bytes = render_birthday_visual(img, profile, verdict, keep_format=keep_format)
    caption, opener_kind = generate_birthday_caption(profile, page, day,
                                                     last_opener=_last_opener(history))
    return caption, image_bytes, info, opener_kind


def run_manual(page, artist_url, image_url, preview):
    pa = _agent()
    pa.resolve_gemini_endpoint()
    day = today_new_york()
    profile = fetch_profile(artist_url)
    print(f"[birthday] Manual {'PREVIEW' if preview else 'POST'} for {profile['name']} "
          f"({'alive' if profile['alive'] else 'deceased'}), born {profile.get('born')}")
    if not profile.get("born"):
        raise RuntimeError("The profile has no full birth date; cannot write an age.")
    if not is_birthday_on(profile, day):
        msg = (f"{profile['name']}'s birthday is {profile['born']:%B %d}, not today "
               f"({day:%B %d} in New York).")
        if not preview:
            raise RuntimeError(msg + " Live posting refused; use preview mode to test.")
        print(f"[birthday] WARNING: {msg} The preview caption is written as if it were today.")
        day = date(day.year if (profile["born"].month, profile["born"].day) >= (day.month, day.day)
                   else day.year + 1, profile["born"].month, profile["born"].day)

    history = load_birthday_history(page)
    key = f"{profile['slug']}:{day.year}"
    if not preview and key in history["log"]:
        raise RuntimeError(f"{profile['name']} was already posted on this page for {day.year}.")

    caption, image_bytes, info, opener_kind = make_post(page, profile, day, history, image_url or None)
    if image_bytes is None:
        reasons = info.get("reasons", [])
        print("[birthday] No usable image:\n  " + "\n  ".join(reasons))
        raise RuntimeError("No usable image found — supply image_url to post this artist.")

    print("\n── BIRTHDAY CAPTION ───────────────────────────────")
    print(caption)
    print("── FIRST COMMENT (posted 1 hour after the post) ──")
    print(build_profile_comment(profile, day))
    print("───────────────────────────────────────────────────\n")
    write_preview(page, profile, caption + "\n\n[First comment]\n" + build_profile_comment(profile, day),
                  image_bytes, info)
    if preview:
        print("[birthday] PREVIEW ONLY — nothing was posted to Facebook.")
        return
    publish(page, profile, caption, image_bytes, history, day, opener_kind, info.get("url"))
    save_birthday_history(page, history)
    commit_birthday_history(page, f"chore: birthday post {profile['slug']} [{page}]")
    print("[birthday] Done ✓")


def run_scheduled(page):
    pa = _agent()
    day = today_new_york()
    history = load_birthday_history(page)
    proceed, key = pa.slot_guard([history.get("log", {})])
    if not proceed:
        return
    if key:
        history["_current_slot"] = key
    state = history["days"].setdefault(day.isoformat(), {"plan": [], "posted": [], "failed": []})
    state.setdefault("posted", [])
    state.setdefault("failed", [])
    dirty = False

    if "planned_at" not in state:
        pa.resolve_gemini_endpoint()
        profiles = collect_todays_profiles(day)
        plan, decisions = plan_birthdays(page, profiles, day)
        state["plan"] = plan
        state["planned_at"] = datetime.now().isoformat()
        state["decisions"] = {s: {k: d.get(k) for k in ("fame", "deadikace", "rmn", "reason")}
                              for s, d in decisions.items()}
        dirty = True
        print(f"[birthday] Today's plan for {PAGE_LABELS['A' if page == 'A' else 'DEADIKACE']}: "
              f"{plan or 'nothing'}")

    pending = [s for s in state["plan"] if s not in state["posted"] and s not in state["failed"]]
    posted_today = len(state["posted"])
    if not pending or posted_today >= max_birthdays_per_day(page):
        print("[birthday] Nothing left to post in this slot.")
        if dirty:
            save_birthday_history(page, history)
            commit_birthday_history(page, f"chore: birthday plan {day} [{page}]")
        return

    pa.resolve_gemini_endpoint()
    for slug in pending:
        if f"{slug}:{day.year}" in history["log"]:
            state["posted"].append(slug)
            dirty = True
            continue
        profile = fetch_profile(f"https://deadikace.com/artists/{slug}/")
        try:
            caption, image_bytes, info, opener_kind = make_post(page, profile, day, history)
        except Exception as e:
            print(f"[birthday] Could not prepare {slug} ({e}); will retry in the next slot.")
            break
        if image_bytes is None:
            print(f"[birthday] No usable photo for {profile['name']} — notifying the page owner")
            notify_missing_image(page, profile, info.get("reasons", []), day)
            state["failed"].append(slug)
            dirty = True
            continue
        print("\n── BIRTHDAY CAPTION ───────────────────────────────")
        print(caption)
        print("───────────────────────────────────────────────────\n")
        publish(page, profile, caption, image_bytes, history, day, opener_kind, info.get("url"))
        dirty = True
        break

    if dirty:
        save_birthday_history(page, history)
        commit_birthday_history(page, f"chore: update birthday history [{page}]")


def run():
    pa = _agent()
    page = pa.TARGET_PAGE
    artist_url = os.environ.get("BIRTHDAY_ARTIST_URL", "").strip()
    image_url = os.environ.get("BIRTHDAY_IMAGE_URL", "").strip()
    preview = os.environ.get("PREVIEW_ONLY", "").strip().lower() in ("1", "true", "yes")
    if artist_url:
        run_manual(page, artist_url, image_url, preview)
    else:
        if preview:
            raise RuntimeError("Preview mode needs an artist profile URL.")
        run_scheduled(page)
