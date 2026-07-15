"""
Rock Daily - Automatic Facebook Post Agent v16

Changes from v15:
- COOLDOWN_DAYS hard-excludes recently posted articles from selection
  (previously the fallback re-sorted by score and could re-pick the
  same article that was posted the day before)
- Git push failures are now loud (clearly flagged) and the script
  attempts a rebase-pull before pushing to avoid non-fast-forward
  failures when runs overlap
- Images are now auto-converted to a vertical 3:4 canvas using a
  blurred/zoomed background fill, so horizontal source images no
  longer get posted letterboxed or oddly cropped by Facebook
- Placeholder image is now generated at the same vertical dimensions
"""

import os, json, re, requests, random, subprocess
from datetime import datetime, timedelta
from io import BytesIO
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw

GEMINI_API_KEY          = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID              = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN           = os.environ["FB_PAGE_TOKEN"]
FB_PAGE_ID_DEADIKACE    = os.environ["FB_PAGE_ID_DEADIKACE"]
FB_PAGE_TOKEN_DEADIKACE = os.environ["FB_PAGE_TOKEN_DEADIKACE"]
TARGET_PAGE             = os.environ.get("TARGET_PAGE", "A")

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent?key=" + GEMINI_API_KEY
)

SCRAPE_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept-Language": "en-US,en;q=0.9",
}

# Each source has its own CSS selector since sites differ in structure
SOURCES = [
    ("Loudwire",            "https://loudwire.com/category/news/",           "em a, article a[href*='loudwire.com']"),
    ("RollingStone",        "https://www.rollingstone.com/music/music-news/","h2 a, h3 a, article a"),
    ("LouderSound",         "https://www.loudersound.com/classic-rock",      "h2 a, h3 a, article a"),
    ("UltimateClassicRock", "https://ultimateclassicrock.com/category/news/","em a, article a[href*='ultimateclassicrock.com']"),
]

DATA_FILE_A         = "posted_articles_A.json"
DATA_FILE_DEADIKACE = "posted_articles_DEADIKACE.json"

# Minimum number of days that must pass before an article can be
# re-selected. This is a HARD exclusion, not just a tiebreaker.
COOLDOWN_DAYS = 4

# Target vertical canvas for Facebook feed images (3:4 portrait)
IMG_TARGET_W = 1080
IMG_TARGET_H = 1440

# Branding for the image template — matched to the logo's own colors
BRAND_BG_COLOR       = (12, 12, 12)   # solid black, matches logo background
ACCENT_COLOR         = (200, 30, 34)  # red accent (matches logo's red band)
LOGO_PATH            = os.environ.get("LOGO_PATH", "assets/logo.png")
LOGO_BAR_HEIGHT      = 220            # bottom bar reserved for the logo
ACCENT_LINE_THICKNESS = 2             # thin straight accent line, fades at edges

_logo_cache = None


def _get_logo():
    global _logo_cache
    if _logo_cache is None:
        _logo_cache = Image.open(LOGO_PATH).convert("RGBA")
    return _logo_cache

LEGENDARY_ARTISTS = [
    "led zeppelin","pink floyd","eric clapton","mark knopfler",
    "neil young","jimmy page","robert plant","david gilmour",
    "roger waters","keith richards","mick jagger","the rolling stones",
    "paul mccartney","bob dylan","bruce springsteen","ac/dc","metallica",
    "ozzy osbourne","black sabbath","deep purple","dire straits","the who",
    "fleetwood mac","eagles","aerosmith","jimi hendrix","cream","the doors",
    "janis joplin","lynyrd skynyrd","santana","stevie ray vaughan",
    "chuck berry","elvis presley","van halen","guns n' roses","bon jovi",
    "iron maiden","judas priest","motorhead","rush","yes","genesis",
    "thin lizzy","gary moore","joe bonamassa","jeff beck","tina turner",
    "the kinks","the animals","grateful dead","steely dan","zz top",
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
                print("="*70)
                print("[history] !!! GIT PUSH FAILED — HISTORY WAS NOT SAVED !!!")
                print(f"[history] stdout: {push.stdout}")
                print(f"[history] stderr: {push.stderr}")
                print("[history] The next run WILL repost today's article unless this is fixed.")
                print("[history] Check workflow 'permissions: contents: write' and token scope.")
                print("="*70)
                raise RuntimeError("git push failed — see log above")
            print(f"[history] Committed and pushed {filename} ✓")
        else:
            print(f"[history] No changes to commit")
    except subprocess.CalledProcessError as e:
        print("="*70)
        print(f"[history] !!! GIT COMMIT FAILED — HISTORY WAS NOT SAVED !!! {e}")
        print("="*70)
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
                link  = a.get("href", "")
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
        a["score"] = score_story(a["title"])
    articles.sort(key=lambda x: x["score"], reverse=True)
    return articles


# ── Gemini ─────────────────────────────────────────────────────────────────
SYSTEM_PROMPT = """\
Write a short engaging Facebook post for a rock music news page.
Rules:
- First line: immediately name the artist and what happened
- 2-3 sentences of context
- End with a fan question
- Max 150 words
- No hashtags, no URLs, no @mentions
- Emojis: 🎸 🤘 🔥 😔 only, max 2
"""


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


def generate_caption(articles, posted):
    fresh, is_forced_repeat = select_candidate_pool(articles, posted)

    fresh.sort(key=lambda x: x["score"], reverse=True)
    top = fresh[:20]

    headlines = "\n".join(
        f"- [{a['source']}] {a['title']} | {a['url']}"
        for a in top
    )

    prompt = f"""\
Today is {datetime.now().strftime("%A %d %B %Y")}.

Pick ONE rock news story from these headlines.
Prefer stories about legendary classic rock artists.

Headlines:
{headlines}

Return ONLY:

POST:
<post text>

ARTICLE_URL:
<exact URL>
"""

    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents":           [{"parts": [{"text": prompt}]}],
        "generationConfig":   {"maxOutputTokens": 600, "temperature": 0.85},
    }

    for attempt in range(3):
        try:
            if attempt > 0:
                wait = 30 * attempt
                print(f"[gemini] Waiting {wait}s before retry...")
                import time; time.sleep(wait)
            print(f"[gemini] Attempt {attempt + 1}...")
            r = requests.post(
                GEMINI_URL,
                headers={"Content-Type": "application/json"},
                data=json.dumps(payload),
                timeout=60,
            )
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
            url_m  = re.search(r"ARTICLE_URL:\s*(\S+)", raw, re.IGNORECASE)

            caption     = post_m.group(1).strip() if post_m else ""
            article_url = url_m.group(1).strip()  if url_m  else None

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
            print(f"[gemini] Caption ({len(caption.split())} words): {caption[:80]}...")
            print(f"[gemini] Article URL: {article_url}")
            return caption, article_url

        except Exception as e:
            print(f"[gemini] Error on attempt {attempt + 1}: {e}")

    # Fallback to top candidate
    print("[gemini] All attempts failed — using fallback caption")
    best = top[0]
    caption = f"{best['title']}.\n\nWhat do you think about this? Drop your reaction below 👇"
    return caption, best["url"]


def clean_caption(text):
    text = re.sub(r"</?caption>", "", text, flags=re.I)
    text = re.sub(r"ARTICLE_URL:\s*\S*", "", text, flags=re.I)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"@\w+", "", text)
    words = text.split()
    if len(words) > 150:
        truncated = " ".join(words[:150])
        for punct in ["?", "!", "."]:
            last = truncated.rfind(punct)
            if last > len(truncated) // 2:
                text = truncated[:last + 1]
                break
        else:
            text = truncated
    text = text.strip()
    if "?" not in text[-80:]:
        text += "\n\nWhat do you think? Drop your reaction in the comments 👇"
    return text


# ── Image fetch + vertical conversion ───────────────────────────────────────
def download_image(url):
    try:
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=15)
        if r.status_code != 200 or len(r.content) < 12000:
            return None
        Image.open(BytesIO(r.content)).verify()
        return r.content
    except Exception:
        return None


def make_vertical(image_bytes, target_w=IMG_TARGET_W, target_h=IMG_TARGET_H):
    """
    Places the full, uncropped source image on a solid brand-color canvas
    (matched to the logo's own black background). A soft gradient fade
    blends the photo into the black bar, topped with a thin straight
    accent line that fades out toward both edges (rather than running
    hard edge-to-edge), and the logo centered in the bottom bar. Nothing
    in the original photo gets cropped or cut off.
    """
    img = Image.open(BytesIO(image_bytes)).convert("RGB")
    canvas = Image.new("RGB", (target_w, target_h), BRAND_BG_COLOR)

    # Area available for the photo itself (everything above the logo bar)
    photo_area_h = target_h - LOGO_BAR_HEIGHT

    fg_ratio = img.width / img.height
    area_ratio = target_w / photo_area_h
    if fg_ratio > area_ratio:
        new_w = target_w
        new_h = int(target_w / fg_ratio)
    else:
        new_h = photo_area_h
        new_w = int(photo_area_h * fg_ratio)
    fg = img.resize((new_w, new_h), Image.LANCZOS)

    paste_x = (target_w - new_w) // 2
    paste_y = (photo_area_h - new_h) // 2
    canvas.paste(fg, (paste_x, paste_y))

    # Soft gradient fade at the bottom of the photo zone, blending into
    # the black bar rather than cutting off abruptly with a hard edge
    fade_h = 90
    fade = Image.new("L", (target_w, fade_h), 0)
    fpx = fade.load()
    for y in range(fade_h):
        alpha = int(255 * (y / fade_h) ** 1.6)
        for x in range(target_w):
            fpx[x, y] = alpha
    black_block = Image.new("RGB", (target_w, fade_h), BRAND_BG_COLOR)
    canvas.paste(black_block, (0, photo_area_h - fade_h), fade)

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


def fetch_image(article_url):
    if not article_url:
        return None
    print(f"[image] Fetching image from: {article_url[:80]}")
    try:
        r    = requests.get(article_url, headers=SCRAPE_HEADERS, timeout=15)
        soup = BeautifulSoup(r.text, "html.parser")
        for tag in [
            soup.find("meta", property="og:image"),
            soup.find("meta", property="og:image:secure_url"),
            soup.find("meta", attrs={"name": "twitter:image"}),
        ]:
            if tag and tag.get("content"):
                img = download_image(tag["content"])
                if img:
                    print(f"[image] Got image ✓ ({len(img)//1024}KB) — converting to vertical")
                    return make_vertical(img)
    except Exception as e:
        print(f"[image] Error: {e}")
    print("[image] No image found")
    return None


# ── Facebook ───────────────────────────────────────────────────────────────
def post_to_facebook(text, image):
    page_id = FB_PAGE_ID    if TARGET_PAGE == "A" else FB_PAGE_ID_DEADIKACE
    token   = FB_PAGE_TOKEN if TARGET_PAGE == "A" else FB_PAGE_TOKEN_DEADIKACE
    print(f"[facebook] Posting to page {page_id}...")
    url   = f"https://graph.facebook.com/v19.0/{page_id}/photos"
    files = {"source": ("image.jpg", BytesIO(image), "image/jpeg")}
    data  = {"message": text, "access_token": token}
    r     = requests.post(url, files=files, data=data, timeout=30)
    res   = r.json()
    print(f"[facebook] Response: {res}")
    post_id = res.get("post_id") or res.get("id")
    if not post_id:
        raise RuntimeError(f"Facebook post failed: {res}")
    print(f"[facebook] Posted! ID: {post_id}")
    return post_id


def post_comment(post_id, message):
    token = FB_PAGE_TOKEN if TARGET_PAGE == "A" else FB_PAGE_TOKEN_DEADIKACE
    url   = f"https://graph.facebook.com/v19.0/{post_id}/comments"
    data  = {"message": message, "access_token": token}
    r     = requests.post(url, data=data, timeout=15)
    res   = r.json()
    if "id" in res:
        print("[facebook] Comment posted ✓")
    else:
        print(f"[facebook] Comment failed: {res}")


# ── Main ───────────────────────────────────────────────────────────────────
def main():
    print(f"[agent] Starting — {datetime.now().strftime('%Y-%m-%d %H:%M UTC')}")
    print(f"[agent] Target page: {TARGET_PAGE}")

    posted   = load_posted(TARGET_PAGE)
    articles = scrape_articles()
    articles = rank_articles(articles)

    caption, article_url = generate_caption(articles, posted)

    print(f"\n── CAPTION ────────────────────────────────────────")
    print(caption)
    print(f"Article URL: {article_url}")
    print(f"──────────────────────────────────────────────────\n")

    image = fetch_image(article_url)
    if not image:
        print("[agent] No article image found — using branded placeholder")
        img = Image.new("RGB", (IMG_TARGET_W, IMG_TARGET_H), BRAND_BG_COLOR)
        buf = BytesIO()
        img.save(buf, format="JPEG")
        image = make_vertical(buf.getvalue())

    post_id = post_to_facebook(caption, image)
    post_comment(post_id, "Subscribe to our page for more Rock Music News. 🎸")

    if article_url:
        posted[article_url] = datetime.now().isoformat()
        save_posted(posted, TARGET_PAGE)
        commit_posted_history(TARGET_PAGE)  # now raises loudly on failure

    print("[agent] Done ✓")


if __name__ == "__main__":
    main()
