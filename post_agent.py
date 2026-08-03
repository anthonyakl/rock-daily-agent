"""
Rock Daily - Automatic Facebook Post Agent v18

Changes from v17:
- Added a hard 8-day recency rule (MAX_ARTICLE_AGE_DAYS): the agent now
  fetches each candidate's real publish date and will not post an
  article older than that, unless nothing recent exists anywhere (in
  which case it falls back rather than posting nothing). Combined with
  the existing score (Deadikace priority + legendary-artist bonus),
  this means: recent Deadikace articles about a listed artist are
  preferred first, then recent Deadikace articles generally, then
  recent articles from other sources about a listed artist, then other
  recent articles — only relaxing the recency rule as a last resort.
- The lightning-bolt template's logo bar + red accent line are now only
  added when the single-horizontal template path is used. The
  vertical/square-fill and two-image collage paths fill the entire
  canvas with no logo/accent branding.
- Gemini retry logic now recognizes 429 (rate limit) responses
  specifically, honors a Retry-After header when present, and backs off
  longer between attempts.
- The emergency fallback caption (used only if every Gemini attempt
  fails) now builds a real short summary from the article's own fetched
  excerpt instead of just repeating the bare headline, so a Gemini
  outage no longer results in a near-empty post.
- Article date + body excerpt are now fetched together in a single
  request per candidate (fetch_article_details) instead of two separate
  fetches, to avoid doubling network requests.
"""

import os, json, re, requests, random, subprocess, math
from datetime import datetime, timedelta
from io import BytesIO
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFilter

GEMINI_API_KEY          = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID               = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN            = os.environ["FB_PAGE_TOKEN"]
FB_PAGE_ID_DEADIKACE     = os.environ["FB_PAGE_ID_DEADIKACE"]
FB_PAGE_TOKEN_DEADIKACE  = os.environ["FB_PAGE_TOKEN_DEADIKACE"]
TARGET_PAGE              = os.environ.get("TARGET_PAGE", "A")

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent?key=" + GEMINI_API_KEY
)

SCRAPE_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept-Language": "en-US,en;q=0.9",
}

# Each source has its own CSS selector since sites differ in structure.
# Deadikace is listed first and carries a large priority bonus (see
# SOURCE_PRIORITY below) so its articles are always preferred whenever
# one is eligible.
SOURCES = [
    ("Deadikace", "https://deadikace.com/", "h1.wp-block-post-title a, h2.wp-block-post-title a, h3.wp-block-post-title a"),
    ("Loudwire", "https://loudwire.com/category/news/", "em a, article a[href*='loudwire.com']"),
    ("RollingStone", "https://www.rollingstone.com/music/music-news/", "h2 a, h3 a, article a"),
    ("LouderSound", "https://www.loudersound.com/classic-rock", "h2 a, h3 a, article a"),
    ("UltimateClassicRock", "https://ultimateclassicrock.com/category/news/", "em a, article a[href*='ultimateclassicrock.com']"),
]

# Priority bonus added on top of the normal content score so that,
# whenever an eligible Deadikace article exists, it always ranks above
# articles from every other source.
SOURCE_PRIORITY = {
    "Deadikace": 1000,
}

DATA_FILE_A = "posted_articles_A.json"
DATA_FILE_DEADIKACE = "posted_articles_DEADIKACE.json"

# Minimum number of days that must pass before an article can be
# re-selected. This is a HARD exclusion, not just a tiebreaker.
COOLDOWN_DAYS = 4

# Articles older than this are never selected, unless literally nothing
# scraped from any source is within this window (checked in publish-date
# order of priority: Deadikace + listed artist, then Deadikace, then
# other sources + listed artist, then other sources).
MAX_ARTICLE_AGE_DAYS = 8

# Target vertical canvas for Facebook feed images (3:4 portrait)
IMG_TARGET_W = 1080
IMG_TARGET_H = 1440

# Branding for the image template — matched to the logo's own colors
BRAND_BG_COLOR = (8, 8, 8)        # near-black, matches logo background
ACCENT_COLOR = (200, 30, 34)      # red accent (matches logo's red band)
CORE_COLOR = (255, 140, 120)      # hot bright core of the lightning bolt
LOGO_PATH = os.environ.get("LOGO_PATH", "assets/logo.png")
LOGO_BAR_HEIGHT = 220             # bottom bar reserved for the logo (template only)
ACCENT_LINE_THICKNESS = 2         # thin straight accent line, fades at edges (template only)
ZOOM_CROP_FRACTION = 0.18         # fraction of photo width trimmed to shrink black bars
LIGHTNING_SEED = 11               # fixed seed keeps the bolt shape consistent across posts

_logo_cache = None


def _get_logo():
    global _logo_cache
    if _logo_cache is None:
        _logo_cache = Image.open(LOGO_PATH).convert("RGBA")
    return _logo_cache


def _fractal_path(x0, y0, x1, y1, disp, depth, rnd):
    """Midpoint-displacement fractal path for a jagged lightning look."""
    if depth == 0:
        return [(x0, y0), (x1, y1)]
    mx, my = (x0 + x1) / 2, (y0 + y1) / 2
    dx, dy = x1 - x0, y1 - y0
    length = max((dx ** 2 + dy ** 2) ** 0.5, 1)
    nx, ny = -dy / length, dx / length
    offset = rnd.uniform(-disp, disp)
    mx += nx * offset
    my += ny * offset
    left = _fractal_path(x0, y0, mx, my, disp * 0.55, depth - 1, rnd)
    right = _fractal_path(mx, my, x1, y1, disp * 0.55, depth - 1, rnd)
    return left[:-1] + right


def _draw_bolt(draw_glow, draw_core, x0, y0, x1, y1, rnd, main_width=9, branch=True):
    path = _fractal_path(x0, y0, x1, y1, disp=max(abs(x1 - x0), abs(y1 - y0)) * 0.18, depth=5, rnd=rnd)

    draw_glow.line(path, fill=ACCENT_COLOR + (255,), width=main_width, joint="curve")
    for px, py in path:
        draw_glow.ellipse(
            [px - main_width / 2, py - main_width / 2, px + main_width / 2, py + main_width / 2],
            fill=ACCENT_COLOR + (255,),
        )

    core_w = max(2, main_width // 3)
    draw_core.line(path, fill=CORE_COLOR + (255,), width=core_w, joint="curve")

    if branch:
        n_branches = rnd.randint(1, 3)
        for _ in range(n_branches):
            idx = rnd.randint(1, len(path) - 2)
            bx, by = path[idx]
            angle_len = rnd.uniform(0.15, 0.4) * ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
            angle = rnd.uniform(-1.1, 1.1)
            main_dx, main_dy = x1 - x0, y1 - y0
            main_len = max((main_dx ** 2 + main_dy ** 2) ** 0.5, 1)
            ux, uy = main_dx / main_len, main_dy / main_len
            rx = ux * math.cos(angle) - uy * math.sin(angle)
            ry = ux * math.sin(angle) + uy * math.cos(angle)
            ex, ey = bx + rx * angle_len, by + ry * angle_len
            branch_path = _fractal_path(bx, by, ex, ey, disp=angle_len * 0.2, depth=3, rnd=rnd)
            bw = max(2, main_width // 2)
            draw_glow.line(branch_path, fill=ACCENT_COLOR + (255,), width=bw, joint="curve")
            draw_core.line(branch_path, fill=CORE_COLOR + (255,), width=max(1, bw // 3), joint="curve")


def make_lightning_bg(w, h, seed=LIGHTNING_SEED):
    """
    Dramatic, asymmetric red lightning bolt(s) with a glowing core on a
    near-black background, used to fill whatever letterboxed space
    remains above/below the zoom-cropped photo.
    """
    rnd = random.Random(seed)
    base = Image.new("RGBA", (w, h), BRAND_BG_COLOR + (255,))

    glow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    core_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    dg = ImageDraw.Draw(glow_layer)
    dc = ImageDraw.Draw(core_layer)

    # One dominant diagonal bolt, asymmetric start/end (not centered, not mirrored)
    x0, y0 = w * 0.12, -h * 0.05
    x1, y1 = w * 0.62, h * 1.05
    _draw_bolt(dg, dc, x0, y0, x1, y1, rnd, main_width=11, branch=True)

    # A second, smaller secondary bolt off to the side for asymmetry
    x0b, y0b = w * 0.78, h * 0.15
    x1b, y1b = w * 0.95, h * 0.85
    _draw_bolt(dg, dc, x0b, y0b, x1b, y1b, rnd, main_width=6, branch=True)

    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(10))
    combined = Image.alpha_composite(base, glow_layer)
    tight_glow = glow_layer.filter(ImageFilter.GaussianBlur(2))
    combined = Image.alpha_composite(combined, tight_glow)
    combined = Image.alpha_composite(combined, core_layer)

    return combined.convert("RGB")


LEGENDARY_ARTISTS = [
    "led zeppelin", "pink floyd", "eric clapton", "mark knopfler",
    "neil young", "jimmy page", "robert plant", "david gilmour",
    "roger waters", "keith richards", "mick jagger", "the rolling stones",
    "paul mccartney", "bob dylan", "bruce springsteen", "ac/dc", "metallica",
    "ozzy osbourne", "black sabbath", "deep purple", "dire straits", "the who",
    "fleetwood mac", "eagles", "aerosmith", "jimi hendrix", "cream", "the doors",
    "janis joplin", "lynyrd skynyrd", "santana", "stevie ray vaughan",
    "chuck berry", "elvis presley", "van halen", "guns n' roses", "bon jovi",
    "iron maiden", "judas priest", "motorhead", "rush", "yes", "genesis",
    "thin lizzy", "gary moore", "joe bonamassa", "jeff beck", "tina turner",
    "the kinks", "the animals", "grateful dead", "steely dan", "zz top",
]


# ── Title cleaning ─────────────────────────────────────────────────────────
def clean_title(title):
    title = re.sub(r"By\s+[A-Za-z\s]+published.*", "", title, flags=re.I)
    title = re.sub(r"\d{1,2}\s+[A-Za-z]+\s+\d{2,4}", "", title)
    title = re.sub(r"([a-z])([A-Z])", r"\1 \2", title)
    title = re.sub(r"\s+", " ", title)
    return title.strip()


# ── Post history ───────────────────────────────────────────────────────────
def load_posted(target_page):
    """Returns dict {url: date_posted_iso}. Handles legacy list-format files too."""
    filename = DATA_FILE_A if target_page == "A" else DATA_FILE_DEADIKACE
    if not os.path.exists(filename):
        print(f"[history] No history file found — starting fresh")
        return {}
    with open(filename, "r") as f:
        raw = json.load(f)
    if isinstance(raw, list):
        # Legacy format: convert to dict with today's date as fallback
        today_iso = datetime.now().isoformat()
        data = {url: today_iso for url in raw}
    else:
        data = raw
    print(f"[history] Loaded {len(data)} previously posted URLs")
    return data


def save_posted(posted, target_page):
    filename = DATA_FILE_A if target_page == "A" else DATA_FILE_DEADIKACE
    with open(filename, "w") as f:
        json.dump(posted, f, indent=2)
    print(f"[history] Saved {len(posted)} URLs to {filename}")


def commit_posted_history(target_page):
    """Commit history file back to repo so it persists between runs.

    IMPORTANT: this now raises on failure instead of silently continuing.
    A failed push here is the #1 cause of duplicate posts, because the
    next run has no idea today's article was already used.
    """
    filename = DATA_FILE_A if target_page == "A" else DATA_FILE_DEADIKACE
    try:
        subprocess.run(["git", "config", "user.email", "actions@github.com"], check=True)
        subprocess.run(["git", "config", "user.name", "GitHub Actions"], check=True)

        # Pull any changes made by a concurrent/previous run before pushing,
        # to avoid non-fast-forward rejections.
        subprocess.run(["git", "pull", "--rebase"], check=False)

        subprocess.run(["git", "add", filename], check=True)
        result = subprocess.run(["git", "diff", "--cached", "--quiet"], capture_output=True)
        if result.returncode != 0:
            subprocess.run(["git", "commit", "-m", f"chore: update posted history [{target_page}]"], check=True)
            push = subprocess.run(["git", "push"], capture_output=True, text=True)
            if push.returncode != 0:
                print("=" * 70)
                print("[history] !!! GIT PUSH FAILED — HISTORY WAS NOT SAVED !!!")
                print(f"[history] stdout: {push.stdout}")
                print(f"[history] stderr: {push.stderr}")
                print("[history] The next run WILL repost today's article unless this is fixed.")
                print("[history] Check workflow 'permissions: contents: write' and token scope.")
                print("=" * 70)
                raise RuntimeError("git push failed — see log above")
            print(f"[history] Committed and pushed {filename} ✓")
        else:
            print(f"[history] No changes to commit")
    except subprocess.CalledProcessError as e:
        print("=" * 70)
        print(f"[history] !!! GIT COMMIT FAILED — HISTORY WAS NOT SAVED !!! {e}")
        print("=" * 70)
        raise

# ── Scraper ────────────────────────────────────────────────────────────────
def scrape_articles():
    articles = []
    seen_urls = set()
    for name, url, selector in SOURCES:
        try:
            print(f"[scraper] Fetching {name}...")
            r = requests.get(url, headers=SCRAPE_HEADERS, timeout=15)
            soup = BeautifulSoup(r.text, "html.parser")
            count = 0
            for a in soup.select(selector)[:30]:
                title = a.get_text(strip=True)
                link = a.get("href", "")
                if len(title) < 20 or not link.startswith("http"):
                    continue
                if link in seen_urls:
                    continue
                seen_urls.add(link)
                title = clean_title(title)
                articles.append({"title": title, "url": link, "source": name})
                count += 1
            print(f"[scraper] {name}: {count} articles found")
        except Exception as e:
            print(f"[scraper] {name} error: {e}")
    print(f"[scraper] Total: {len(articles)} articles")
    return articles


def fetch_article_details(url, max_chars=1500):
    """
    Single fetch per article that returns both its real publish date (as
    a datetime, or None if it can't be determined) and a plain-text
    excerpt of its body (for the Gemini prompt / fallback caption).
    Doing both from one request avoids fetching the same page twice.
    """
    pub_date = None
    excerpt = ""
    try:
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=15)
        soup = BeautifulSoup(r.text, "html.parser")

        date_candidates = []
        for prop in ["article:published_time", "og:published_time", "article:modified_time"]:
            tag = soup.find("meta", property=prop) or soup.find("meta", attrs={"name": prop})
            if tag and tag.get("content"):
                date_candidates.append(tag["content"])
        time_tag = soup.find("time", attrs={"datetime": True})
        if time_tag and time_tag.get("datetime"):
            date_candidates.append(time_tag["datetime"])
        ld_match = re.search(r'"datePublished"\s*:\s*"([^"]+)"', r.text)
        if ld_match:
            date_candidates.append(ld_match.group(1))

        for raw in date_candidates:
            try:
                pub_date = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                break
            except ValueError:
                continue

        container = (
            soup.select_one(".entry-content")
            or soup.select_one("article")
            or soup.select_one(".post-content")
            or soup.select_one("main")
        )
        if container:
            paragraphs = [p.get_text(" ", strip=True) for p in container.find_all("p")]
            excerpt = " ".join(p for p in paragraphs if p)
        else:
            excerpt = soup.get_text(" ", strip=True)
        excerpt = re.sub(r"\s+", " ", excerpt).strip()[:max_chars]
    except Exception as e:
        print(f"[scraper] Could not fetch article details ({url[:60]}...): {e}")

    return pub_date, excerpt


def _article_age_days(pub_date):
    if not pub_date:
        return None
    now = datetime.now(pub_date.tzinfo) if pub_date.tzinfo else datetime.now()
    return (now - pub_date).total_seconds() / 86400


# ── Story scoring ──────────────────────────────────────────────────────────
KEYWORDS = {
    "death": 5, "died": 5, "dead": 5,
    "reunion": 4, "tour": 4, "new album": 4,
    "announces": 2,
}


def score_story(title):
    score = 0
    t = title.lower()
    for k, v in KEYWORDS.items():
        if k in t:
            score += v
    for artist in LEGENDARY_ARTISTS:
        if artist in t:
            score += 8
    score += len(title) / 100
    return score


def rank_articles(articles):
    for a in articles:
        a["score"] = score_story(a["title"]) + SOURCE_PRIORITY.get(a["source"], 0)
    articles.sort(key=lambda x: x["score"], reverse=True)
    return articles


def select_recent_top_candidates(candidates, need=6, scan_limit=20, max_days=MAX_ARTICLE_AGE_DAYS):
    """
    Walks the score-sorted candidate list (Deadikace priority + legendary-
    artist bonus already baked into the score, so this scan naturally
    checks Deadikace + listed-artist candidates first, then Deadikace
    generally, then other sources with a listed artist, then everything
    else).

    For each candidate (in that order) it fetches the real article page
    once to get both its publish date and body excerpt, and keeps it
    only if it was published within max_days. Stops once need recent
    candidates are found or scan_limit articles have been checked, to
    avoid hammering every source with requests.

    If nothing recent turns up anywhere after the scan, the recency rule
    is relaxed so the agent can still post something rather than fail.
    """
    recent = []
    checked = 0
    for a in candidates:
        if checked >= scan_limit or len(recent) >= need:
            break
        pub_date, excerpt = fetch_article_details(a["url"])
        checked += 1
        a["excerpt"] = excerpt
        a["_age_days"] = _article_age_days(pub_date)
        if a["_age_days"] is not None and a["_age_days"] <= max_days:
            recent.append(a)

    if recent:
        print(f"[agent] {len(recent)} candidate(s) within {max_days}-day recency window "
              f"(checked {checked} articles, highest priority first)")
        return recent

    print(f"[agent] WARNING: no article within {max_days} days after checking {checked} — "
          f"relaxing the recency rule for this run so a post can still go out")
    fallback = candidates[:need]
    for a in fallback:
        if "excerpt" not in a:
            _, a["excerpt"] = fetch_article_details(a["url"])
    return fallback


# ── Gemini ─────────────────────────────────────────────────────────────────
SYSTEM_PROMPT = """\
Write an engaging, detailed Facebook post for a rock music news page, based
on the article excerpt you are given.
Rules:
- First line: hook the reader by naming the artist and what happened
- Then write 4-6 sentences that summarize the real main ideas, facts, and
  details found in the article excerpt — not just a rephrased headline or
  the first sentence. Cover more than one key point from the story.
- Still leave something out so readers feel they need to click through to
  the full article to get the complete picture — don't give away every
  single detail.
- End with exactly ONE closing question that is specific to the details of
  THIS story (mention the artist, album, event, or theme directly). Never
  use a generic, one-size-fits-all question, and never repeat the same
  closing question style across posts — vary the phrasing every time.
- Max 220 words
- No hashtags, no URLs, no @mentions
- Emojis: 🎸 🤘 🔥 😔 only, max 2
"""

FALLBACK_CTAS = [
    "What's your take on this one? Drop a comment below 👇",
    "Where does this rank for you? Let us know in the comments!",
    "Agree or disagree? Sound off below 🤘",
    "How do you feel about this news? Tell us in the comments!",
    "What's your reaction? We want to hear from you 👇",
    "Does this change your view? Share your thoughts below!",
]


def days_since(iso_str):
    if not iso_str:
        return float("inf")  # never posted
    try:
        return (datetime.now() - datetime.fromisoformat(iso_str)).total_seconds() / 86400
    except ValueError:
        return float("inf")


def select_candidate_pool(articles, posted):
    """
    Returns a list of candidate articles to send to Gemini, respecting a
    HARD cooldown: anything posted within COOLDOWN_DAYS is excluded
    entirely (never re-sorted back into contention), unless the pool
    would otherwise be completely empty.
    """
    never_posted = [a for a in articles if a["url"] not in posted]
    outside_cooldown = [
        a for a in articles
        if a["url"] in posted and days_since(posted[a["url"]]) >= COOLDOWN_DAYS
    ]

    candidates = never_posted + outside_cooldown
    if candidates:
        print(f"[agent] {len(never_posted)} never-posted + {len(outside_cooldown)} "
              f"outside {COOLDOWN_DAYS}-day cooldown = {len(candidates)} candidates")
        return candidates, False

    # Truly nothing eligible (e.g. tiny site, long dry spell). Last resort:
    # pick whatever was posted longest ago, even if inside cooldown.
    print(f"[agent] WARNING: no candidates outside {COOLDOWN_DAYS}-day cooldown — "
          f"forced to consider a recent repeat")
    for a in articles:
        a["_last_posted"] = posted.get(a["url"], "")
    articles_sorted = sorted(articles, key=lambda a: a["_last_posted"])
    return articles_sorted[:5], True


def build_fallback_caption(article):
    """
    Used only when every Gemini attempt fails. Builds a real short
    summary directly from the article's own fetched excerpt instead of
    just repeating the bare headline, so a Gemini outage doesn't result
    in a near-empty post.
    """
    title = article["title"]
    excerpt = article.get("excerpt", "") or ""
    sentences = re.split(r"(?<=[.!?])\s+", excerpt)
    summary = " ".join(s for s in sentences[:4] if s).strip()
    if summary and summary.lower() not in title.lower():
        body = f"{title}.\n\n{summary}"
    else:
        body = f"{title}."
    words = body.split()
    if len(words) > 220:
        body = " ".join(words[:220])
    return f"{body}\n\n{random.choice(FALLBACK_CTAS)}"


def generate_caption(articles, posted):
    fresh, is_forced_repeat = select_candidate_pool(articles, posted)

    fresh.sort(key=lambda x: x["score"], reverse=True)
    top = select_recent_top_candidates(fresh)

    headline_blocks = []
    for a in top:
        excerpt = a["excerpt"] if a.get("excerpt") else "(excerpt unavailable — use title only)"
        headline_blocks.append(
            f"[{a['source']}] {a['title']}\nURL: {a['url']}\nExcerpt: {excerpt}"
        )
    headlines = "\n\n".join(headline_blocks)

    prompt = f"""\
Today is {datetime.now().strftime("%A %d %B %Y")}.

Pick ONE rock news story from these candidates. Prefer stories from
Deadikace when one is available, then prefer legendary classic rock
artists.

Candidates:
{headlines}

Use the excerpt content to write a detailed post covering the story's main
ideas. Return ONLY:

POST:
<post text>

ARTICLE_URL:
<exact URL>
"""

    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"maxOutputTokens": 700, "temperature": 0.85},
    }

    url_to_source = {a["url"]: a["source"] for a in top}
    max_attempts = 4

    for attempt in range(max_attempts):
        try:
            if attempt > 0:
                wait = 20 * (2 ** (attempt - 1))  # 20s, 40s, 80s
                print(f"[gemini] Waiting {wait}s before retry...")
                import time; time.sleep(wait)
            print(f"[gemini] Attempt {attempt + 1}/{max_attempts}...")
            r = requests.post(
                GEMINI_URL,
                headers={"Content-Type": "application/json"},
                data=json.dumps(payload),
                timeout=60,
            )

            if r.status_code == 429:
                retry_after = r.headers.get("Retry-After")
                print(f"[gemini] Rate limited (429). Retry-After header: {retry_after}")
                if retry_after:
                    try:
                        import time; time.sleep(min(float(retry_after), 90))
                    except ValueError:
                        pass
                continue

            r.raise_for_status()
            data = r.json()

            if "candidates" not in data:
                print(f"[gemini] Bad response: {data}")
                continue

            raw = "".join(
                p.get("text", "")
                for p in data["candidates"][0]["content"]["parts"]
            ).strip()

            print(f"[gemini] Raw output:\n{raw}\n")

            post_m = re.search(r"POST:\s*(.*?)(?=\n\s*ARTICLE_URL:|$)", raw, re.DOTALL | re.IGNORECASE)
            url_m = re.search(r"ARTICLE_URL:\s*(\S+)", raw, re.IGNORECASE)

            caption = post_m.group(1).strip() if post_m else ""
            article_url = url_m.group(1).strip() if url_m else None

            if not caption or len(caption) < 20:
                print(f"[gemini] Caption too short, retrying...")
                continue

            if article_url and not article_url.startswith("http"):
                article_url = None

            # Guard: if Gemini picked a URL outside our candidate pool
            # somehow, or picked something inside cooldown when it
            # shouldn't have, fall back to our top candidate instead.
            candidate_urls = {a["url"] for a in top}
            if article_url not in candidate_urls:
                print(f"[gemini] Returned URL not in candidate pool — using top candidate instead")
                article_url = top[0]["url"]

            caption = clean_caption(caption)
            source_name = url_to_source.get(article_url)
            print(f"[gemini] Caption ({len(caption.split())} words): {caption[:80]}...")
            print(f"[gemini] Article URL: {article_url} (source: {source_name})")
            return caption, article_url, source_name

        except Exception as e:
            print(f"[gemini] Error on attempt {attempt + 1}: {e}")

    # Fallback: build a real (if shorter) summary from the scraped excerpt
    # instead of just the bare headline, since Gemini is unavailable.
    print("[gemini] All attempts failed — using excerpt-based fallback caption")
    best = top[0]
    caption = build_fallback_caption(best)
    return caption, best["url"], best["source"]


def clean_caption(text):
    text = re.sub(r"</?caption>", "", text, flags=re.I)
    text = re.sub(r"ARTICLE_URL:\s*\S*", "", text, flags=re.I)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"@\w+", "", text)
    words = text.split()
    if len(words) > 220:
        truncated = " ".join(words[:220])
        for punct in ["?", "!", "."]:
            last = truncated.rfind(punct)
            if last > len(truncated) // 2:
                text = truncated[:last + 1]
                break
        else:
            text = truncated
    text = text.strip()
    if "?" not in text[-100:]:
        text += "\n\n" + random.choice(FALLBACK_CTAS)
    return text


# ── Image fetch + layout selection ──────────────────────────────────────────
def download_image(url):
    try:
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=15)
        if r.status_code != 200 or len(r.content) < 12000:
            return None
        Image.open(BytesIO(r.content)).verify()
        return r.content
    except Exception:
        return None


def classify_orientation(w, h):
    """Classifies an image as horizontal (~16:9-ish), vertical, or square."""
    if not h:
        return "square"
    ratio = w / h
    if ratio > 1.15:
        return "horizontal"
    if ratio < 0.85:
        return "vertical"
    return "square"


def _looks_like_content_image(src):
    if not src:
        return False
    low = src.lower()
    bad_markers = ["logo", "icon", "avatar", "sprite", "pixel", "spacer", "gravatar"]
    return not any(m in low for m in bad_markers)



UNRELATED_BLOCK_MARKERS = [
    "related", "latest-grid", "also-like", "also-read", "recommend",
    "trending", "more-from", "you-might", "widget", "sidebar",
    "read-next", "up-next", "yarpp", "jp-relatedposts", "post-list",
]

def _in_unrelated_block(img_tag, container):
    """
    Walks up from an <img> tag (stopping at the article container) and
    returns True if any ancestor's class looks like a related-articles /
    latest-posts / recommended-reading widget embedded inside the
    article body, rather than the article's own content. Images inside
    such widgets belong to OTHER articles and must never be used.
    """
    el = img_tag
    while el is not None and el is not container:
        classes = " ".join(el.get("class", []) or []).lower()
        if any(marker in classes for marker in UNRELATED_BLOCK_MARKERS):
            return True
        el = el.parent
    return False

def collect_article_images(article_url, max_candidates=6):
    """
    Gathers candidate image URLs from the article page (the og:image tag
    plus images embedded in the article's OWN body content, in document
    order), downloads them, and classifies each by orientation so
    select_post_image can decide which layout rule to apply.

    Images that live inside "related articles" / "latest posts" widgets
    embedded within the article body are skipped -- those belong to
    other articles and must never end up in this article's post image.
    """
    candidates = []
    try:
        r = requests.get(article_url, headers=SCRAPE_HEADERS, timeout=15)
        soup = BeautifulSoup(r.text, "html.parser")

        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            candidates.append(og["content"])

        container = (
            soup.select_one(".entry-content")
            or soup.select_one("article")
            or soup.select_one(".post-content")
            or soup
        )
        for img in container.find_all("img"):
            if _in_unrelated_block(img, container):
                continue
            src = img.get("src") or img.get("data-src")
            if src and _looks_like_content_image(src) and src not in candidates:
                candidates.append(src)
            if len(candidates) >= max_candidates:
                break
    except Exception as e:
        print(f"[image] Could not read article page for images: {e}")
        return []

    results = []
    for src in candidates:
        img_bytes = download_image(src)
        if not img_bytes:
            continue
        try:
            with Image.open(BytesIO(img_bytes)) as im:
                w, h = im.size
        except Exception:
            continue
        results.append({
            "bytes": img_bytes,
            "width": w,
            "height": h,
            "orientation": classify_orientation(w, h),
        })
        if len(results) >= max_candidates:
            break
    return results


def _cover_fit(img, w, h):
    """Resize + center-crop img to exactly fill (w, h) with no letterboxing."""
    src_ratio = img.width / img.height
    target_ratio = w / h
    if src_ratio > target_ratio:
        new_h = h
        new_w = max(1, int(h * src_ratio))
    else:
        new_w = w
        new_h = max(1, int(w / src_ratio))
    resized = img.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - w) // 2
    top = (new_h - h) // 2
    return resized.crop((left, top, left + w, top + h))


def _compose_template_canvas(photo_layer_rgb):
    """
    Used ONLY by the single-horizontal template (make_vertical). Takes a
    (IMG_TARGET_W x photo_area_h) RGB image already containing the
    zoom-crop + lightning-bolt layer and adds the logo bar + accent line
    at the bottom. The vertical/square-fill and collage layouts do NOT
    use this — they fill the full canvas with no logo/accent branding.
    """
    target_w, target_h = IMG_TARGET_W, IMG_TARGET_H
    photo_area_h = target_h - LOGO_BAR_HEIGHT

    canvas = Image.new("RGB", (target_w, target_h), BRAND_BG_COLOR)
    canvas.paste(photo_layer_rgb, (0, 0))

    # Thin straight accent line, fading out toward both edges instead of
    # running solid edge-to-edge
    overlay = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    line_mask = Image.new("L", (target_w, 1), 0)
    lpx = line_mask.load()
    cx = target_w / 2
    for x in range(target_w):
        d = abs(x - cx) / cx
        alpha = int(255 * max(0, 1 - d ** 1.3))
        lpx[x, 0] = alpha
    line_mask = line_mask.resize((target_w, ACCENT_LINE_THICKNESS))
    color_line = Image.new("RGBA", (target_w, ACCENT_LINE_THICKNESS), ACCENT_COLOR + (255,))
    color_line.putalpha(line_mask)
    line_y = photo_area_h - ACCENT_LINE_THICKNESS // 2
    overlay.paste(color_line, (0, line_y), color_line)
    canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")

    # Logo, centered in the bottom bar
    logo = _get_logo()
    logo_size = LOGO_BAR_HEIGHT - 50
    logo_resized = logo.resize((logo_size, logo_size), Image.LANCZOS)
    logo_x = (target_w - logo_size) // 2
    logo_y = photo_area_h + (LOGO_BAR_HEIGHT - logo_size) // 2
    canvas.paste(logo_resized, (logo_x, logo_y), logo_resized)

    buf = BytesIO()
    canvas.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def make_vertical(image_bytes, target_w=IMG_TARGET_W, target_h=IMG_TARGET_H):
    """
    The original template: used only when the article has exactly one
    usable image and it's horizontal. Zoom-crops the source photo and
    fills the remaining letterboxed space with a dramatic red lightning
    bolt design, then adds the logo bar + accent line.
    """
    img = Image.open(BytesIO(image_bytes)).convert("RGB")
    photo_area_h = target_h - LOGO_BAR_HEIGHT

    layer = Image.new("RGB", (target_w, photo_area_h), BRAND_BG_COLOR)
    lightning_bg = make_lightning_bg(target_w, photo_area_h)
    layer.paste(lightning_bg, (0, 0))

    # Zoom-crop the photo to shrink the black bars
    w, h = img.size
    crop_px = int(w * ZOOM_CROP_FRACTION / 2)
    img_cropped = img.crop((crop_px, 0, w - crop_px, h))

    fg_ratio = img_cropped.width / img_cropped.height
    area_ratio = target_w / photo_area_h
    if fg_ratio > area_ratio:
        new_w = target_w
        new_h = int(target_w / fg_ratio)
    else:
        new_h = photo_area_h
        new_w = int(photo_area_h * fg_ratio)
    fg = img_cropped.resize((new_w, new_h), Image.LANCZOS)

    paste_x = (target_w - new_w) // 2
    paste_y = (photo_area_h - new_h) // 2
    layer.paste(fg, (paste_x, paste_y))

    return _compose_template_canvas(layer)

# Small corner watermark logo used on layouts that fill the entire
# canvas with photo content and therefore have no dedicated logo bar
# (vertical/square fill + 2-image collage). Sized as a small badge in
# the top-left corner, matching the reference example -- NOT the
# larger logo used in the single-horizontal template's bottom bar.
WATERMARK_LOGO_SIZE = int(IMG_TARGET_W * 0.14)
WATERMARK_MARGIN = int(IMG_TARGET_W * 0.03)

def _add_watermark_logo(canvas_rgb):
    """
    Pastes the brand logo as a small badge in the top-left corner of an
    already-composed RGB canvas. Used only by make_vertical_fill and
    make_vertical_collage, which fill the whole canvas with photo
    content and so have no dedicated logo bar. make_vertical (the
    single-horizontal template) already adds its own, larger logo via
    _compose_template_canvas and must NOT also get this watermark.
    """
    logo = _get_logo()
    logo_resized = logo.resize((WATERMARK_LOGO_SIZE, WATERMARK_LOGO_SIZE), Image.LANCZOS)
    canvas = canvas_rgb.convert("RGBA")
    canvas.paste(logo_resized, (WATERMARK_MARGIN, WATERMARK_MARGIN), logo_resized)
    return canvas.convert("RGB")



def make_vertical_fill(image_bytes, target_w=IMG_TARGET_W, target_h=IMG_TARGET_H):
    """
    Used when the article has a usable vertical or square image: fills
    the ENTIRE canvas with that single image (cover-fit crop), then adds
    the small top-left watermark logo. No full logo bar or accent line
    -- those are reserved for the single-horizontal template only.
    """
    img = Image.open(BytesIO(image_bytes)).convert("RGB")
    canvas = _cover_fit(img, target_w, target_h)
    canvas = _add_watermark_logo(canvas)
    buf = BytesIO()
    canvas.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def make_vertical_collage(image_bytes_1, image_bytes_2, target_w=IMG_TARGET_W, target_h=IMG_TARGET_H):
    """
    Used when the article has two usable horizontal images and no
    vertical/square one: stacks both images (top / bottom) to fill the
    ENTIRE canvas as a collage, then adds the small top-left watermark
    logo. No full logo bar or accent line -- those are reserved for the
    single-horizontal template only. A thin divider line between the
    two halves is kept purely as a collage seam.
    """
    half_h = target_h // 2
    img1 = Image.open(BytesIO(image_bytes_1)).convert("RGB")
    img2 = Image.open(BytesIO(image_bytes_2)).convert("RGB")
    top = _cover_fit(img1, target_w, half_h)
    bottom = _cover_fit(img2, target_w, target_h - half_h)

    canvas = Image.new("RGB", (target_w, target_h), BRAND_BG_COLOR)
    canvas.paste(top, (0, 0))
    canvas.paste(bottom, (0, half_h))

    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, half_h - 1, target_w, half_h + 1], fill=ACCENT_COLOR)

    canvas = _add_watermark_logo(canvas)

    buf = BytesIO()
    canvas.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def select_post_image(article_url):
    """
    Decides how to build the Facebook post image based on what images the
    article actually has:
      - Any vertical or square image available -> use the FIRST such
      image (in article order) as-is, cropped to fill the canvas. Adds
      the small top-left watermark logo (no full logo bar/accent line).
      - No vertical/square image, but 2+ horizontal images -> build a
      top/bottom collage from the first two horizontal images. Adds
      the small top-left watermark logo (no full logo bar/accent line).
      - No vertical/square image, exactly 1 horizontal image -> use the
        original zoom-crop + lightning-bolt template, WITH the logo bar
        + accent line.
      - No usable images at all -> caller falls back to a placeholder.
    """
    if not article_url:
        return None
    print(f"[image] Scanning article for images: {article_url[:80]}")
    images = collect_article_images(article_url)
    if not images:
        print("[image] No usable images found")
        return None

    vertical_or_square = [im for im in images if im["orientation"] in ("vertical", "square")]
    horizontals = [im for im in images if im["orientation"] == "horizontal"]

    if vertical_or_square:
        chosen = vertical_or_square[0]
        print(f"[image] Using {chosen['orientation']} image as-is "
              f"({chosen['width']}x{chosen['height']}) — no template, no logo bar")
        return make_vertical_fill(chosen["bytes"])

    if len(horizontals) >= 2:
        print(f"[image] {len(horizontals)} horizontal images found — building collage, no logo bar")
        return make_vertical_collage(horizontals[0]["bytes"], horizontals[1]["bytes"])

    if len(horizontals) == 1:
        print(f"[image] Single horizontal image — using lightning template with logo bar")
        return make_vertical(horizontals[0]["bytes"])

    print("[image] No usable images found")
    return None


# ── Facebook ───────────────────────────────────────────────────────────────
def post_to_facebook(text, image):
    page_id = FB_PAGE_ID if TARGET_PAGE == "A" else FB_PAGE_ID_DEADIKACE
    token = FB_PAGE_TOKEN if TARGET_PAGE == "A" else FB_PAGE_TOKEN_DEADIKACE
    print(f"[facebook] Posting to page {page_id}...")
    url = f"https://graph.facebook.com/v19.0/{page_id}/photos"
    files = {"source": ("image.jpg", BytesIO(image), "image/jpeg")}
    data = {"message": text, "access_token": token}
    r = requests.post(url, files=files, data=data, timeout=30)
    res = r.json()
    print(f"[facebook] Response: {res}")
    post_id = res.get("post_id") or res.get("id")
    if not post_id:
        raise RuntimeError(f"Facebook post failed: {res}")
    print(f"[facebook] Posted! ID: {post_id}")
    return post_id


def post_comment(post_id, message):
    token = FB_PAGE_TOKEN if TARGET_PAGE == "A" else FB_PAGE_TOKEN_DEADIKACE
    url = f"https://graph.facebook.com/v19.0/{post_id}/comments"
    data = {"message": message, "access_token": token}
    r = requests.post(url, data=data, timeout=15)
    res = r.json()
    if "id" in res:
        print("[facebook] Comment posted ✓")
    else:
        print(f"[facebook] Comment failed: {res}")


# ── Main ───────────────────────────────────────────────────────────────────
def main():
    print(f"[agent] Starting — {datetime.now().strftime('%Y-%m-%d %H:%M UTC')}")
    print(f"[agent] Target page: {TARGET_PAGE}")

    posted = load_posted(TARGET_PAGE)
    articles = scrape_articles()
    articles = rank_articles(articles)

    caption, article_url, source_name = generate_caption(articles, posted)

    print(f"\n── CAPTION ────────────────────────────────────────")
    print(caption)
    print(f"Article URL: {article_url}")
    print(f"Source: {source_name}")
    print(f"──────────────────────────────────────────────────\n")

    image = select_post_image(article_url)
    if not image:
        print("[agent] No article image found — using branded placeholder")
        img = Image.new("RGB", (IMG_TARGET_W, IMG_TARGET_H), BRAND_BG_COLOR)
        buf = BytesIO()
        img.save(buf, format="JPEG")
        image = make_vertical(buf.getvalue())

    post_id = post_to_facebook(caption, image)

    if source_name == "Deadikace" and article_url:
        comment_text = f"Read more here: {article_url}"
    else:
        comment_text = "Subscribe to our page for more Rock Music News. 🎸"
    post_comment(post_id, comment_text)

    if article_url:
        posted[article_url] = datetime.now().isoformat()
        save_posted(posted, TARGET_PAGE)
        commit_posted_history(TARGET_PAGE)  # now raises loudly on failure

    print("[agent] Done ✓")


if __name__ == "__main__":
    main()
