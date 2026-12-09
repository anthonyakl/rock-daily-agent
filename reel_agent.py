"""
Deadikace Reel agent.

Once a day it makes vertical Reel videos for the Deadikace Facebook page:
  - news: the strongest fresh Deadikace news story
  - flashback: a "Today in Rock History" moment or an evergreen Deadikace story

Each video is 1080x1920, about 12 seconds, silent (the page owner adds music
in the Facebook app), with the article's photos slowly zooming, the hook as
large on-screen text, two short follow-up lines and the Deadikace logo.
The agent never publishes: it emails each video with a ready caption and the
article link, and keeps a copy as a downloadable file on the GitHub run.

Environment (GitHub Actions):
  REEL_KINDS        "news,flashback" (default) or one of them
  REEL_ARTICLE_URL  optional deadikace.com URL to turn into a reel
  REEL_SEND_EMAIL   "false" to skip the email (preview only)
  SMTP_USERNAME / SMTP_PASSWORD / NOTIFY_EMAIL   as for birthday alerts
"""

import json
import os
import re
import shutil
import smtplib
import subprocess
import sys
from datetime import datetime, timedelta
from email.message import EmailMessage
from io import BytesIO

import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont, ImageFilter

os.environ.setdefault("TARGET_PAGE", "DEADIKACE")
import post_agent as pa  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(ROOT, "reels_out")
HISTORY_FILE = os.path.join(ROOT, "reels_made.json")
FONT_EXTRABOLD = os.path.join(ROOT, "assets", "fonts", "OpenSans-ExtraBold.ttf")
FONT_BOLD = os.path.join(ROOT, "assets", "fonts", "OpenSans-Bold.ttf")
LOGO_PATH = os.path.join(ROOT, "brand_logo.png")

W, H = 1080, 1920
FPS = 30
SCENE_SECONDS = 4.0
CROSSFADE_SECONDS = 0.4
TEXT_FADE_SECONDS = 0.35
ZOOM_END = 1.10
# Reels UI covers the top ~12%, the bottom ~22% (caption, buttons) and the
# right edge (like/comment/share icons): text stays inside this box.
SAFE_LEFT, SAFE_RIGHT = 70, W - 170
TEXT_BOTTOM = int(H * 0.70)

NEWS_MAX_AGE_DAYS = 2.0
NEWS_MIN_SCORE = 6
FLASHBACK_MIN_AGE_DAYS = 30

NOTIFY_EMAIL = os.environ.get("NOTIFY_EMAIL") or os.environ.get("SMTP_USERNAME", "")
RED = (197, 31, 43, 255)        # Deadikace red
CREAM = (244, 239, 231, 255)    # Deadikace cream


# ── History ──────────────────────────────────────────────────────────────────
def load_history():
    try:
        with open(HISTORY_FILE) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_history(history, keep_days=120):
    cutoff = datetime.now() - timedelta(days=keep_days)
    kept = {}
    for key, entry in history.items():
        try:
            if datetime.fromisoformat(entry.get("made_at", "")[:19]) < cutoff:
                continue
        except ValueError:
            pass
        kept[key] = entry
    with open(HISTORY_FILE, "w") as f:
        json.dump(kept, f, indent=2)


# ── Article text ─────────────────────────────────────────────────────────────
def article_text(url, max_chars=3500):
    """Headline, publish date and body text of a deadikace.com article."""
    pub_date, excerpt, title = pa.fetch_article_details(url, max_chars=max_chars)
    return {
        "url": url,
        "title": pa.clean_title(title or ""),
        "published": pub_date,
        "age_days": pa._article_age_days(pub_date),
        "text": excerpt or "",
    }


# ── Picking the stories ──────────────────────────────────────────────────────
def pick_news(history):
    """Best Deadikace-eligible news story from the last two days, not reeled yet."""
    articles, _ = pa.scrape_articles()
    candidates = []
    for art in articles:
        if art["url"] in history:
            continue
        details = article_text(art["url"], max_chars=1500)
        age = details["age_days"]
        if age is None or age > NEWS_MAX_AGE_DAYS:
            continue
        title = details["title"] or art["title"]
        if not pa.is_deadikace_article_eligible(title, details["text"]):
            continue
        candidates.append({**art, "title": title, "excerpt": details["text"][:600],
                           "_age_days": age})
    print(f"[reel] {len(candidates)} fresh Deadikace-eligible news candidate(s)")
    if not candidates:
        return None
    scored = pa.score_articles_for_engagement(candidates, pa.PAGE_DEADIKACE)
    if not scored:
        return None
    best = max(candidates, key=lambda a: (a.get("_engagement") or 0) - (a["_age_days"] or 0))
    print(f"[reel] Best news: {best.get('_engagement')}/10 '{best['title'][:80]}'")
    if (best.get("_engagement") or 0) < NEWS_MIN_SCORE:
        print(f"[reel] Below {NEWS_MIN_SCORE}/10 — no news reel today")
        return None
    return best


HISTORY_SECTION_WORDS = ("today in rock", "this day in rock", "on this day", "rock history")


def homepage_history_items(html):
    """
    Items of the homepage 'Today in Rock History' block: [{text, url}].
    Finds the block by its heading text, so it survives class-name changes.
    """
    soup = BeautifulSoup(html, "html.parser")
    items = []
    for heading in soup.find_all(["h1", "h2", "h3", "h4", "span", "div", "p"]):
        own = heading.get_text(" ", strip=True).lower()
        if len(own) > 60 or not any(w in own for w in HISTORY_SECTION_WORDS):
            continue
        section = heading.find_parent(["section", "aside"]) or heading.parent
        for a in section.find_all("a", href=True):
            text = a.get_text(" ", strip=True)
            url = a["href"].strip()
            if "deadikace.com" not in url or len(text) < 25:
                continue
            if any(i["url"] == url for i in items):
                continue
            items.append({"text": text, "url": url})
        if items:
            print(f"[reel] History block found under '{own[:50]}': {len(items)} item(s)")
            return items
    print("[reel] No 'Today in Rock History' block found on the homepage")
    return items


def older_evergreen_candidates(limit=40):
    """Deadikace stories 30-400 days old, read through the public REST API."""
    before = (datetime.utcnow() - timedelta(days=FLASHBACK_MIN_AGE_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    after = (datetime.utcnow() - timedelta(days=400)).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        r = requests.get(
            f"{pa.DEADIKACE_PUBLIC_API_BASE_URL}/wp-json/wp/v2/posts",
            params={"per_page": limit, "before": before, "after": after,
                    "orderby": "date", "_fields": "link,title,date,excerpt"},
            headers={**pa.SCRAPE_HEADERS, "Accept": "application/json"},
            timeout=(12, 30),
        )
        r.raise_for_status()
        posts = r.json()
    except Exception as e:
        print(f"[reel] Older stories unavailable: {e}")
        return []
    out = []
    for post in posts if isinstance(posts, list) else []:
        title = BeautifulSoup((post.get("title") or {}).get("rendered", ""),
                              "html.parser").get_text(" ", strip=True)
        excerpt = BeautifulSoup((post.get("excerpt") or {}).get("rendered", ""),
                                "html.parser").get_text(" ", strip=True)
        if post.get("link") and len(title) > 20:
            out.append({"title": pa.clean_title(title), "url": post["link"],
                        "excerpt": excerpt[:400]})
    print(f"[reel] {len(out)} older Deadikace stories to judge as evergreen")
    return out


FLASHBACK_SYSTEM = """\
You choose ONE story for a 12-second "flashback" Reel on Deadikace, a
classic-rock Facebook page whose audience is mostly 55+ Americans. They love:
the stories behind famous 60s-80s songs and albums, legendary concerts,
band feuds and break-ups, first meetings, record-breaking moments, and
surprising facts about the biggest names (Led Zeppelin, the Stones, The Who,
Black Sabbath, Deep Purple, ZZ Top, the Eagles, Hendrix, Joplin, the Doors,
Pink Floyd, Queen, Dylan, Springsteen, Clapton, Fleetwood Mac, Rush...).

Rules:
- Pick a story that is still interesting today, not one tied to a date that
  has passed (no "this week", tour dates, ticket sales, award shows).
- No partisan politics, no metal/modern/younger acts, no box-set or reissue
  announcements, no charity or tribute-band stories.
- Prefer items listed as TODAY IN ROCK HISTORY when one is strong.

Return JSON: {"choice": <number of the item>, "score": 1-10, "reason": "..."}.
Score 1-4 if none of the items would stop a classic-rock fan scrolling.
"""


def pick_flashback(history):
    html, err = pa._fetch_source_html("Deadikace homepage", pa.DEADIKACE_PUBLIC_HOME_URL)
    items = []
    if html:
        for item in homepage_history_items(html):
            items.append({"title": item["text"], "url": item["url"], "excerpt": "",
                          "kind": "TODAY IN ROCK HISTORY"})
    else:
        print(f"[reel] Homepage unavailable: {err}")
    for art in older_evergreen_candidates():
        items.append({**art, "kind": "OLDER DEADIKACE STORY"})
    items = [i for i in items if i["url"] not in history]
    if not items:
        print("[reel] No flashback candidates")
        return None
    lines = [f"{n}. [{i['kind']}] {i['title']}\n   {i['excerpt'][:300]}"
             for n, i in enumerate(items[:45])]
    data = pa.gemini_json("Items:\n\n" + "\n\n".join(lines), system=FLASHBACK_SYSTEM,
                          temperature=0.3)
    try:
        choice, score = int(data["choice"]), int(data.get("score", 0))
        chosen = items[choice]
    except Exception:
        print(f"[reel] Flashback choice unusable: {data!r}")
        return None
    print(f"[reel] Flashback pick {score}/10: '{chosen['title'][:80]}' — {data.get('reason', '')}")
    if score < 6:
        print("[reel] Flashback below 6/10 — no flashback reel today")
        return None
    return chosen


# ── On-screen script ─────────────────────────────────────────────────────────
SCRIPT_SYSTEM = """\
You write the on-screen text and the caption for a 12-second vertical Reel
on Deadikace, a classic-rock Facebook page (audience mostly 55+ Americans).
The video has three shots (stock concert footage, a photo of the artist,
more footage), one line of text on each.

Return JSON:
{
 "hook":   "3-8 words, the line that stops the scroll: lead with the biggest
            name and the most surprising part of the story",
 "line2":  "6-14 words: the key detail that makes them want more",
 "line3":  "5-12 words: a tease that pushes them to read the full story,
            without giving the ending away",
 "caption":"1-2 short sentences (max 35 words) for the Facebook caption,
            ending with a question to fans; no link",
 "hashtags":"3-5 hashtags, the artist and #classicrock",
 "footage": ["2 short stock-footage searches (2-4 words each) for real video
            clips that fit the story's mood, e.g. 'rock concert crowd',
            'electric guitar solo stage', 'vinyl record player', 'drummer
            stage lights', 'tour bus highway'. Generic scenes only: never an
            artist's name"]
}

HARD RULES
- Every fact, name, number and quote must come from the ARTICLE given. Never
  invent anything; never change a number or a year.
- Spell names exactly as in the article.
- Plain words, no emoji, no clickbait words like SHOCKING or "You won't believe".
- The hook must make sense on its own to someone who never saw the article.
"""

MAX_WORDS = {"hook": 9, "line2": 15, "line3": 13}


def _numbers(text):
    return set(re.findall(r"\d[\d,.]*", text or ""))


def validate_script(script, source_text):
    if not isinstance(script, dict):
        return "not a JSON object"
    for key, limit in MAX_WORDS.items():
        value = (script.get(key) or "").strip()
        if not value:
            return f"missing {key}"
        if len(value.split()) > limit:
            return f"{key} too long ({len(value.split())} words)"
    if not (script.get("caption") or "").strip():
        return "missing caption"
    allowed = _numbers(source_text)
    for key in ("hook", "line2", "line3", "caption"):
        for num in _numbers(script.get(key)):
            if num.rstrip(".,") not in {a.rstrip(".,") for a in allowed}:
                return f"{key} has a number not in the article: {num}"
    if re.search(r"[\U0001F300-\U0001FAFF]", " ".join(str(v) for v in script.values())):
        return "contains emoji"
    return None


DEFAULT_FOOTAGE = ["rock concert crowd", "electric guitar stage"]


def footage_queries(script):
    out = []
    for q in script.get("footage") or []:
        q = re.sub(r"[^a-z0-9 ]", "", str(q).lower()).strip()
        if q and len(q.split()) <= 5 and q not in out:
            out.append(q)
    for q in DEFAULT_FOOTAGE:
        if len(out) >= 2:
            break
        if q not in out:
            out.append(q)
    return out[:2]


def write_script(story, retries=3):
    source = f"HEADLINE: {story['title']}\n\nARTICLE:\n{story['text']}"
    corrective = ""
    for attempt in range(retries):
        data = pa.gemini_json(source + corrective, system=SCRIPT_SYSTEM, temperature=0.7)
        reason = validate_script(data, story["title"] + " " + story["text"])
        if not reason:
            clean = {k: re.sub(r"\s+", " ", str(v)).strip() for k, v in data.items()
                     if k != "footage"}
            clean["footage"] = footage_queries(data)
            return clean
        print(f"[reel] Script rejected ({reason}) — retrying")
        corrective = f"\n\nYour previous answer was rejected: {reason}. Fix it."
    return None


# ── Images ───────────────────────────────────────────────────────────────────
def _open_image(data):
    try:
        im = Image.open(BytesIO(data)).convert("RGB")
    except Exception:
        return None
    return im if im.width >= 400 and im.height >= 300 else None


def artist_profile_urls(article_url, limit=2):
    """Artist profiles the article links to (the clickable names in its intro)."""
    try:
        html = requests.get(article_url, headers=pa.SCRAPE_HEADERS, timeout=20).text
    except Exception:
        return []
    soup = BeautifulSoup(html, "html.parser")
    body = soup.select_one(".entry-content") or soup.select_one("article") or soup
    urls = []
    for a in body.select('a[href*="/artists/"]'):
        url = a["href"].split("#")[0].split("?")[0]
        if "deadikace.com/artists/" in url and url not in urls:
            urls.append(url)
        if len(urls) >= limit:
            break
    return urls


def artist_photos(article_url, need):
    """Portrait + gallery photos from the artists' Deadikace profiles."""
    import birthday_agent as bday
    out = []
    for url in artist_profile_urls(article_url):
        try:
            profile = bday.fetch_profile(url)
        except Exception as e:
            print(f"[reel] Profile {url} unavailable: {e}")
            continue
        sources = [profile.get("portrait")] + [g["url"] for g in profile.get("gallery") or []]
        for src in sources:
            if not src or len(out) >= need:
                continue
            im = _open_image(pa.download_image(src) or b"")
            if im is not None:
                out.append(im)
        print(f"[reel] {len(out)} photo(s) so far from artist profiles ({profile.get('name')})")
        if len(out) >= need:
            break
    return out


def reel_images(url, want=3):
    """
    Up to `want` different photos: the article's own first, then the linked
    artists' Deadikace profile photos. Repeats only when nothing else exists.
    """
    imgs = []
    for cand in pa.collect_article_images(url, max_candidates=8):
        im = _open_image(cand["bytes"])
        if im is not None:
            imgs.append(im)
    if len(imgs) < want:
        imgs += artist_photos(url, want - len(imgs))
    if not imgs:
        return []
    while len(imgs) < want:
        imgs.append(imgs[len(imgs) % max(1, len(imgs))])
    return imgs[:want]


# ── Stock footage (Pexels: free, commercial use allowed) ─────────────────────
PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", "")
PEXELS_SEARCH_URL = "https://api.pexels.com/v1/videos/search"
MAX_CLIP_BYTES = 80_000_000


def used_pexels_ids(history):
    ids = set()
    for entry in history.values():
        if isinstance(entry, dict):
            ids.update(entry.get("pexels_ids") or [])
    return ids


def _best_file(video):
    """The portrait MP4 closest to 1920 px tall (at least 960)."""
    files = [f for f in video.get("video_files") or []
             if (f.get("file_type") or "").endswith("mp4") and f.get("height") and f.get("width")
             and f["height"] > f["width"] and f["height"] >= 960]
    if not files:
        return None
    return min(files, key=lambda f: abs(f["height"] - 1920))


def find_footage(query, avoid_ids, min_seconds=5):
    """Downloads one fitting portrait clip for `query`; returns {path, id, credit} or None."""
    if not PEXELS_API_KEY:
        return None
    try:
        r = requests.get(PEXELS_SEARCH_URL, headers={"Authorization": PEXELS_API_KEY},
                         params={"query": query, "orientation": "portrait", "size": "medium",
                                 "per_page": 20}, timeout=20)
        r.raise_for_status()
        videos = r.json().get("videos") or []
    except Exception as e:
        print(f"[reel] Pexels search '{query}' failed: {e}")
        return None
    for video in videos:
        if video.get("id") in avoid_ids or (video.get("duration") or 0) < min_seconds:
            continue
        best = _best_file(video)
        if not best:
            continue
        path = os.path.join(OUT_DIR, "footage", f"pexels-{video['id']}.mp4")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            with requests.get(best["link"], stream=True, timeout=60) as resp:
                resp.raise_for_status()
                size = 0
                with open(path, "wb") as f:
                    for chunk in resp.iter_content(1 << 20):
                        size += len(chunk)
                        if size > MAX_CLIP_BYTES:
                            raise RuntimeError("clip too large")
                        f.write(chunk)
        except Exception as e:
            print(f"[reel] Clip {video.get('id')} download failed: {e}")
            continue
        credit = (video.get("user") or {}).get("name", "")
        print(f"[reel] Footage for '{query}': Pexels {video['id']} by {credit} "
              f"({best['width']}x{best['height']}, {video.get('duration')}s)")
        return {"path": path, "id": video["id"], "credit": credit, "query": query}
    print(f"[reel] No usable footage for '{query}'")
    return None


def gather_footage(queries, history):
    print(f"[reel] Footage searches: {queries}")
    avoid = used_pexels_ids(history)
    clips = []
    for q in queries:
        clip = find_footage(q, avoid)
        if clip:
            avoid.add(clip["id"])
            clips.append(clip)
    if not PEXELS_API_KEY:
        print("[reel] PEXELS_API_KEY not set — photos only")
    return clips


# ── Rendering ────────────────────────────────────────────────────────────────
def _font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default()


def _wrap(draw, text, font, max_width):
    words, lines, line = text.split(), [], ""
    for word in words:
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=font) <= max_width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def fit_text(text, max_width, start_size, min_size=46, max_lines=4, bold=True):
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    size = start_size
    while True:
        font = _font(FONT_EXTRABOLD if bold else FONT_BOLD, size)
        lines = _wrap(probe, text, font, max_width)
        if len(lines) <= max_lines or size <= min_size:
            return font, lines
        size -= 4


def background_layer(img, zoom_end=ZOOM_END, upward=True):
    """
    The photo covering a slightly oversized canvas, ready for a slow zoom.
    Wide photos sit on a blurred, darkened copy of themselves so faces are
    not cut off by a hard 9:16 crop.
    """
    big_w, big_h = int(W * zoom_end) + 2, int(H * zoom_end) + 2
    ratio = img.width / img.height
    if ratio > 0.8:   # landscape or square: blurred backdrop + full photo
        back = pa._cover_fit(img, big_w, big_h).filter(ImageFilter.GaussianBlur(40))
        back = Image.blend(back, Image.new("RGB", back.size, (0, 0, 0)), 0.45)
        fg_w = big_w
        fg_h = int(fg_w / ratio)
        fg = img.resize((fg_w, fg_h), Image.LANCZOS)
        top = int(big_h * 0.30) - fg_h // 2 if upward else (big_h - fg_h) // 2
        back.paste(fg, (0, max(0, top)))
        return back
    return pa._cover_fit(img, big_w, big_h)


def text_overlay(lines_spec):
    """RGBA layer: bottom gradient + text block + logo; drawn once per scene."""
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    grad = Image.new("L", (1, H), 0)
    for y in range(H):
        t = (y - H * 0.38) / (H * 0.40)
        grad.putpixel((0, y), int(215 * max(0.0, min(1.0, t))))
    layer.paste(Image.new("RGBA", (W, H), (0, 0, 0, 255)), (0, 0), grad.resize((W, H)))
    draw = ImageDraw.Draw(layer)
    max_w = SAFE_RIGHT - SAFE_LEFT
    blocks = []
    for text, size, colour, bold in lines_spec:
        font, lines = fit_text(text, max_w, size, bold=bold)
        blocks.append((font, lines, colour))
    total = sum(len(lines) * int(font.size * 1.18) for font, lines, _ in blocks) + 28 * (len(blocks) - 1)
    y = TEXT_BOTTOM - total
    draw.rectangle((SAFE_LEFT, y - 46, SAFE_LEFT + 110, y - 34), fill=RED)
    for font, lines, colour in blocks:
        for line in lines:
            draw.text((SAFE_LEFT + 3, y + 4), line, font=font, fill=(0, 0, 0, 170))
            draw.text((SAFE_LEFT, y), line, font=font, fill=colour)
            y += int(font.size * 1.18)
        y += 28
    try:
        logo = Image.open(LOGO_PATH).convert("RGBA")
        logo = logo.crop(logo.getbbox() or (0, 0, logo.width, logo.height))
        lh = 150
        logo = logo.resize((max(1, round(logo.width * lh / logo.height)), lh), Image.LANCZOS)
        layer.paste(logo, (SAFE_LEFT, int(H * 0.125)), logo)
    except OSError:
        pass
    return layer


def scene_specs(script):
    return [
        [(script["hook"], 104, CREAM, True)],
        [(script["line2"], 76, CREAM, True)],
        [(script["line3"], 76, CREAM, True),
         ("FULL STORY IN THE COMMENTS", 44, RED, True)],
    ]


class PhotoShot:
    """A still photo with a slow zoom (in on even scenes, out on odd ones)."""

    def __init__(self, img, zoom_in=True):
        self.back = background_layer(img)
        self.zoom_in = zoom_in

    def frames(self, n):
        for i in range(n):
            t = i / max(1, n - 1)
            if not self.zoom_in:
                t = 1 - t
            zoom = 1.0 + (ZOOM_END - 1.0) * t
            cw, ch = int(W * ZOOM_END / zoom), int(H * ZOOM_END / zoom)
            left, top = (self.back.width - cw) // 2, (self.back.height - ch) // 2
            yield self.back.crop((left, top, left + cw, top + ch)).resize((W, H), Image.BILINEAR)


class VideoShot:
    """A stock clip, cropped to fill 9:16, decoded frame by frame by ffmpeg."""

    def __init__(self, path, start=0.5):
        self.path, self.start = path, start

    def frames(self, n):
        vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},"
              "eq=brightness=-0.04:saturation=1.05")
        cmd = ["ffmpeg", "-loglevel", "error", "-ss", str(self.start), "-i", self.path,
               "-t", f"{n / FPS + 0.5:.2f}", "-vf", vf, "-an",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        size, last = W * H * 3, None
        try:
            for _ in range(n):
                raw = proc.stdout.read(size)
                if len(raw) == size:
                    last = Image.frombytes("RGB", (W, H), raw)
                if last is None:
                    last = Image.new("RGB", (W, H))
                yield last
        finally:
            proc.stdout.close()
            proc.kill()
            proc.wait()


def plan_shots(images, clips):
    """
    Footage - artist photo - footage when there are clips; photos otherwise.
    The real artist photo always sits in the middle so viewers know who the
    story is about.
    """
    photos = [PhotoShot(img, zoom_in=(n % 2 == 0)) for n, img in enumerate(images)]
    videos = [VideoShot(c["path"]) for c in clips]
    if len(videos) >= 2 and photos:
        return [videos[0], photos[0], videos[1]]
    if len(videos) == 1 and photos:
        return [videos[0], photos[0], photos[1 % len(photos)]]
    return photos[:3]


def render_reel(images, script, out_path, clips=()):
    """Writes a silent 1080x1920 H.264 MP4 and returns its path."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is not installed")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    specs = scene_specs(script)
    shots = plan_shots(images, list(clips))
    overlays = [text_overlay(spec) for spec in specs]
    n_scene = int(SCENE_SECONDS * FPS)
    n_fade = int(CROSSFADE_SECONDS * FPS)
    n_text_fade = int(TEXT_FADE_SECONDS * FPS)

    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
           "-shortest", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
           "-movflags", "+faststart", out_path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)

    def with_text(img, scene, i):
        ov = overlays[scene]
        if i < n_text_fade:
            ov = ov.copy()
            ov.putalpha(overlays[scene].getchannel("A").point(lambda a: int(a * i / n_text_fade)))
        return Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")

    # Each scene runs n_fade frames longer and its tail is blended into the
    # start of the next scene, so cuts are short crossfades with both moving.
    try:
        carry = []
        for scene in range(len(specs)):
            last = scene == len(specs) - 1
            count = n_scene + (0 if last else n_fade)
            carry_next = []
            for i, img in enumerate(shots[scene].frames(count)):
                img = with_text(img, scene, i)
                if i < len(carry):
                    img = Image.blend(carry[i], img, (i + 1) / (len(carry) + 1))
                if not last and i >= n_scene:
                    carry_next.append(img)
                    continue
                proc.stdin.write(img.tobytes())
            carry = [] if last else carry_next
        proc.stdin.close()
    except BrokenPipeError:
        pass
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg failed to encode the reel")
    size_mb = os.path.getsize(out_path) / 1e6
    print(f"[reel] Rendered {out_path} ({size_mb:.1f} MB)")
    return out_path


# ── Delivery ─────────────────────────────────────────────────────────────────
def clean_hashtags(text):
    tags = []
    for word in re.split(r"[\s,]+", text or ""):
        word = re.sub(r"[^\w]", "", word.lstrip("#"))
        if word and f"#{word}".lower() not in {t.lower() for t in tags}:
            tags.append(f"#{word}")
    if "#classicrock" not in {t.lower() for t in tags}:
        tags.append("#classicrock")
    return " ".join(tags[:6])


def caption_text(script, url):
    return f"{script['caption']}\n\n{clean_hashtags(script.get('hashtags'))}"


def email_reels(made):
    user, password = os.environ.get("SMTP_USERNAME"), os.environ.get("SMTP_PASSWORD")
    if not (user and password and NOTIFY_EMAIL):
        print("[reel] SMTP_USERNAME / SMTP_PASSWORD not set — sending a GitHub issue instead")
        return False
    msg = EmailMessage()
    msg["Subject"] = f"Deadikace Reels ready ({len(made)}) — {datetime.now():%b %d}"
    msg["From"], msg["To"] = user, NOTIFY_EMAIL
    parts = []
    for n, reel in enumerate(made, 1):
        parts.append(
            f"REEL {n} — {reel['kind'].upper()}\n{reel['title']}\n\n"
            f"Caption to paste:\n{reel['caption']}\n\n"
            f"First comment (add it about 1 hour after posting):\nFull story: {reel['url']}\n"
            + (f"Footage: {', '.join(reel['credits'])}\n" if reel.get("credits") else "")
        )
    msg.set_content(
        "Today's Reels for the Deadikace page are attached. They are silent: add a "
        "song in the Facebook app (Reels > your video > Music), paste the caption, "
        "and publish.\n\n" + "\n" + ("\n" + "-" * 40 + "\n\n").join(parts)
    )
    for reel in made:
        with open(reel["path"], "rb") as f:
            msg.add_attachment(f.read(), maintype="video", subtype="mp4",
                               filename=os.path.basename(reel["path"]))
    try:
        with smtplib.SMTP_SSL(os.environ.get("SMTP_HOST", "smtp.gmail.com"),
                              int(os.environ.get("SMTP_PORT", "465")), timeout=60) as smtp:
            smtp.login(user, password)
            smtp.send_message(msg)
        print(f"[reel] Emailed {len(made)} reel(s)")
        return True
    except Exception as e:
        print(f"[reel] Email failed: {e}")
        return False


def preview_link(path):
    repo = os.environ.get("GITHUB_REPOSITORY", "anthonyakl/rock-daily-agent")
    return f"https://github.com/{repo}/blob/reel-previews/reels/{os.path.basename(path)}"


def open_reels_issue(made):
    """No email set up: a GitHub issue (GitHub emails the repo owner about it)."""
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (token and repo):
        return False
    parts = []
    for reel in made:
        parts.append(
            f"### {reel['kind'].title()}: {reel['title']}\n\n"
            f"**Video:** {preview_link(reel['path'])} (open it, then the download button)\n\n"
            f"**Caption to paste:**\n```\n{reel['caption']}\n```\n"
            f"**First comment, about 1 hour after posting:** Full story: {reel['url']}\n"
            + (f"\nFootage: {', '.join(reel['credits'])}\n" if reel.get("credits") else "")
        )
    body = ("Today's Reels for the Deadikace page. They are silent: add a song in the "
            "Facebook app, paste the caption and publish. Close this issue once posted.\n\n"
            + "\n---\n\n".join(parts))
    try:
        r = requests.post(f"https://api.github.com/repos/{repo}/issues",
                          headers={"Authorization": f"Bearer {token}",
                                   "Accept": "application/vnd.github+json"},
                          json={"title": f"Deadikace Reels ready ({len(made)}) — {datetime.now():%b %d}",
                                "body": body}, timeout=20)
        r.raise_for_status()
        print(f"[reel] GitHub issue opened: {r.json().get('html_url')}")
        return True
    except Exception as e:
        print(f"[reel] GitHub issue failed: {e}")
        return False


def write_summary(made):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    lines = ["# Deadikace Reels", ""]
    for reel in made:
        lines += [f"## {reel['kind'].title()}: {reel['title']}", "",
                  "Caption:", "", "```", reel["caption"], "```", "",
                  f"Link for the first comment: {reel['url']}", ""]
    if not made:
        lines.append("No reel today (no story strong enough).")
    text = "\n".join(lines)
    with open(os.path.join(OUT_DIR, "captions.md"), "w") as f:
        f.write(text)
    if path:
        with open(path, "a") as f:
            f.write(text + "\n")


# ── Main ─────────────────────────────────────────────────────────────────────
def make_reel(kind, pick, history=None):
    story = article_text(pick["url"])
    story["title"] = story["title"] or pick["title"]
    if len(story["text"]) < 200:
        print(f"[reel] Article text too short for '{story['title'][:60]}' — skipped")
        return None
    script = write_script(story)
    if not script:
        print("[reel] No valid script — skipped")
        return None
    images = reel_images(story["url"])
    if not images:
        print("[reel] No usable photos in the article — skipped")
        return None
    slug = re.sub(r"[^a-z0-9]+", "-", story["title"].lower()).strip("-")[:60]
    path = os.path.join(OUT_DIR, f"{datetime.now():%Y%m%d}-{kind}-{slug}.mp4")
    clips = gather_footage(script.get("footage") or DEFAULT_FOOTAGE, history or {})
    render_reel(images, script, path, clips)
    return {"kind": kind, "title": story["title"], "url": story["url"], "path": path,
            "caption": caption_text(script, story["url"]), "script": script,
            "pexels_ids": [c["id"] for c in clips],
            "credits": [f"{c['credit']} on Pexels" for c in clips if c.get("credit")]}


def run():
    pa.resolve_gemini_endpoint()
    os.makedirs(OUT_DIR, exist_ok=True)
    history = load_history()
    kinds = [k.strip() for k in os.environ.get("REEL_KINDS", "news,flashback").split(",") if k.strip()]
    manual_url = os.environ.get("REEL_ARTICLE_URL", "").strip()
    made = []
    if manual_url:
        reel = make_reel("news", {"url": manual_url, "title": ""}, history)
        if reel:
            made.append(reel)
    else:
        for kind in kinds:
            pick = pick_news(history) if kind == "news" else pick_flashback(history)
            if not pick:
                continue
            reel = make_reel(kind, pick, history)
            if reel:
                made.append(reel)
    write_summary(made)
    if not made:
        print("[reel] No reel made this run")
        return made
    deliver = os.environ.get("REEL_SEND_EMAIL", "true").lower() != "false"
    sent = deliver and (email_reels(made) or open_reels_issue(made))
    for reel in made:
        history[reel["url"]] = {"made_at": datetime.now().isoformat(timespec="seconds"),
                                "kind": reel["kind"], "title": reel["title"],
                                "pexels_ids": reel.get("pexels_ids", []),
                                "emailed": bool(sent)}
    if not manual_url and os.environ.get("REEL_SEND_EMAIL", "true").lower() != "false":
        save_history(history)
        if os.environ.get("GITHUB_ACTIONS"):
            pa.commit_files([os.path.basename(HISTORY_FILE)], "chore: update reels history")
    return made


if __name__ == "__main__":
    run()
