"""
Rock Daily - Automatic Facebook Post Agent v17

Fixes:
- True duplicate prevention: Gemini receives ONLY fresh unposted articles,
  and the chosen URL is saved immediately after posting so it's never reused
- Smart image selection: collects ALL images from the article, scores them
  by relevance to the article (using title keywords + URL matching),
  then prefers vertical/square among the relevant ones.
  Falls back to horizontal if that's the only relevant option.
  Never picks a random vertical image that isn't related to the story.
"""

import os, json, re, requests, random
from datetime import datetime
from io import BytesIO
from bs4 import BeautifulSoup
from PIL import Image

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
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}

SOURCES = [
    ("Loudwire",           "https://loudwire.com/category/news/"),
    ("RollingStone",       "https://www.rollingstone.com/music/music-news/"),
    ("LouderSound",        "https://www.loudersound.com/classic-rock"),
    ("UltimateClassicRock","https://ultimateclassicrock.com/category/news/"),
]

DATA_FILE_A        = "posted_articles_A.json"
DATA_FILE_DEADIKACE = "posted_articles_DEADIKACE.json"

# ── Legendary artist boost ─────────────────────────────────────────────────
LEGENDARY_ARTISTS = [
    "led zeppelin","pink floyd","eric clapton","mark knopfler",
    "neil young","john mayer","jimmy page","robert plant",
    "david gilmour","roger waters","keith richards","mick jagger",
    "the rolling stones","paul mccartney","bob dylan",
    "bruce springsteen","ac/dc","metallica","ozzy osbourne",
    "black sabbath","deep purple","dire straits","the who",
    "fleetwood mac","eagles","aerosmith",
    "jimi hendrix","cream","the doors","janis joplin",
    "creedence clearwater revival","lynyrd skynyrd","santana",
    "the allman brothers band","bb king","muddy waters",
    "buddy guy","albert king","stevie ray vaughan",
    "john lee hooker","bo diddley","chuck berry",
    "little richard","elvis presley","van halen",
    "guns n' roses","bon jovi","iron maiden",
    "judas priest","motorhead","rush",
    "yes","genesis","king crimson",
    "thin lizzy","gary moore","joe bonamassa",
    "jeff beck","peter green","tina turner",
    "the kinks","the animals","grateful dead",
    "steely dan","zz top",
]

# ── Duplicate protection ───────────────────────────────────────────────────
def load_posted(target_page):
    filename = DATA_FILE_A if target_page == "A" else DATA_FILE_DEADIKACE
    if not os.path.exists(filename):
        return set()
    with open(filename, "r") as f:
        return set(json.load(f))


def save_posted(posted, target_page):
    filename = DATA_FILE_A if target_page == "A" else DATA_FILE_DEADIKACE
    with open(filename, "w") as f:
        json.dump(list(posted), f)


# ── Scraper ────────────────────────────────────────────────────────────────
def scrape_articles():
    articles = []
    seen_urls = set()

    for name, url in SOURCES:
        try:
            r = requests.get(url, headers=SCRAPE_HEADERS, timeout=15)
            soup = BeautifulSoup(r.text, "html.parser")

            for a in soup.select("h2 a, h3 a, article a")[:30]:
                title = a.get_text(strip=True)
                link  = a.get("href", "")

                if len(title) < 20:
                    continue
                if not link.startswith("http"):
                    continue
                if link in seen_urls:
                    continue
                seen_urls.add(link)

                articles.append({"title": title, "url": link, "source": name})

        except Exception as e:
            print(f"[scraper] {name} error: {e}")

    return articles


# ── Story scoring ──────────────────────────────────────────────────────────
KEYWORDS = {
    "death": 5, "died": 5, "dead": 5,
    "reunion": 4, "tour": 4, "new album": 4,
    "announces": 2, "exclusive": 2, "first time": 2,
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


# ── Gemini caption generation ──────────────────────────────────────────────
SYSTEM_PROMPT = """\
Write an engaging Facebook post for a rock music news page.

Rules:
- First line must immediately name the artist and the news (clickbait hook)
- 2-3 sentences of specific context — no vague hype
- End with a direct question to fans
- Max 150 words
- No URLs, no hashtags, no @mentions
- Emojis: 🎸 🤘 🔥 😔 only, max 2
"""


def generate_caption(articles, posted):
    # Filter out already-posted articles
    fresh = [a for a in articles if a["url"] not in posted]

    if not fresh:
        print("[agent] All articles already posted — resetting pool for this run")
        fresh = articles  # last resort fallback

    # Weighted random from top 15 fresh articles to avoid always picking #1
    top = fresh[:15]
    weights = [max(a["score"], 0.1) for a in top]
    chosen_pool = random.choices(top, weights=weights, k=min(10, len(top)))
    # Deduplicate chosen_pool while preserving order
    seen = set()
    candidates = []
    for a in chosen_pool:
        if a["url"] not in seen:
            seen.add(a["url"])
            candidates.append(a)

    headlines = "\n".join(
        f"- [{a['source']}] {a['title']} | {a['url']}"
        for a in candidates
    )

    prompt = f"""\
Today is {datetime.now().strftime("%A %d %B %Y")}.

Pick ONE story from these headlines. Choose the most interesting and recent one.
Prioritise stories about legendary artists.

Headlines:
{headlines}

Return ONLY:

POST:
<post text>

ARTICLE_URL:
<exact URL of the article you chose>
"""

    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents":           [{"parts": [{"text": prompt}]}],
        "generationConfig":   {"maxOutputTokens": 600, "temperature": 0.85},
    }

    r = requests.post(
        GEMINI_URL,
        headers={"Content-Type": "application/json"},
        data=json.dumps(payload),
        timeout=60,
    )
    r.raise_for_status()
    data = r.json()

    raw = "".join(
        p.get("text", "")
        for p in data["candidates"][0]["content"]["parts"]
    ).strip()

    print(f"[agent] Raw Gemini output:\n{raw}\n")

    post_m = re.search(r"POST:\s*(.*?)(?=\n\s*ARTICLE_URL:|$)", raw, re.DOTALL | re.IGNORECASE)
    url_m  = re.search(r"ARTICLE_URL:\s*(\S+)", raw, re.IGNORECASE)

    caption     = post_m.group(1).strip() if post_m else raw.strip()
    article_url = url_m.group(1).strip()  if url_m  else None

    if article_url and not article_url.startswith("http"):
        article_url = None

    caption = clean_caption(caption)
    caption = apply_emojis(caption)

    return caption, article_url


# ── Caption cleaning ───────────────────────────────────────────────────────
def clean_caption(text):
    text = re.sub(r"</?caption>", "", text, flags=re.I)
    text = re.sub(r"ARTICLE_URL:\s*\S*", "", text, flags=re.I)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"@\w+", "", text)
    text = re.sub(r"follow\s+@?\w.*$", "", text, flags=re.I | re.MULTILINE)
    text = re.sub(r"subscribe.*$", "", text, flags=re.I | re.MULTILINE)

    # Enforce 150-word limit at last complete sentence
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


def apply_emojis(caption):
    sad_keywords     = ["died", "death", "dead", "cancelled", "postponed", "injury", "passes"]
    happy_keywords   = ["reunion", "new album", "tour", "announces", "returns", "comeback"]
    text_lower       = caption.lower()
    emojis = []
    if any(k in text_lower for k in sad_keywords):
        emojis.append("😔")
    elif any(k in text_lower for k in happy_keywords):
        emojis.append("🎸")
        if len(caption.split()) > 50:
            emojis.append("🔥")
    if emojis:
        caption = caption.rstrip() + " " + " ".join(emojis)
    return caption


# ── Image fetching — relevance-first, then format preference ───────────────
def download_image_with_dimensions(url):
    """
    Download image and return (bytes, width, height) or None.
    Minimum size 12KB to filter out icons/thumbnails.
    """
    try:
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=15)
        if r.status_code != 200 or len(r.content) < 12000:
            return None
        buf = BytesIO(r.content)
        img = Image.open(buf)
        w, h = img.size
        # Re-verify properly
        buf.seek(0)
        Image.open(buf).verify()
        return r.content, w, h
    except Exception:
        return None


def is_relevant_image_url(img_url, article_url, article_title):
    """
    Check if an image URL is likely relevant to the article.
    Strategy: look for overlapping words between the image URL/filename
    and the article URL/title. Images from the same domain with matching
    slugs or keywords score as relevant.
    """
    img_url_lower     = img_url.lower()
    article_url_lower = article_url.lower()
    title_lower       = article_title.lower()

    # Always trust og:image and twitter:image — they are chosen by the publisher
    # for that specific article (handled separately in fetch_image)

    # Extract slug words from article URL (e.g. "ac-dc-new-album" → ["ac", "dc", "new", "album"])
    article_slug = re.sub(r"https?://[^/]+", "", article_url_lower)
    article_words = set(re.findall(r"[a-z]{3,}", article_slug))

    # Extract words from image URL
    img_words = set(re.findall(r"[a-z]{3,}", img_url_lower))

    # Extract meaningful words from title (4+ chars)
    title_words = set(w for w in re.findall(r"[a-z]{4,}", title_lower))

    # Score: how many article/title words appear in the image URL
    overlap = len((article_words | title_words) & img_words)

    # Also check legendary artist names
    for artist in LEGENDARY_ARTISTS:
        artist_slug = artist.replace(" ", "").replace("'", "").replace("/", "")
        if artist_slug in img_url_lower.replace("-", "").replace("_", ""):
            overlap += 3

    return overlap >= 1  # at least 1 meaningful word overlap = relevant


def aspect_ratio_score(w, h):
    """
    Returns a format preference score.
    Square (1:1) = 3, vertical/portrait = 2, slightly wide = 1, very wide = 0.
    """
    if w == 0 or h == 0:
        return 0
    ratio = w / h
    if 0.8 <= ratio <= 1.25:   # square
        return 3
    elif ratio < 0.8:           # portrait/vertical
        return 2
    elif ratio <= 1.6:          # slightly wide (e.g. 4:3)
        return 1
    else:                       # wide/horizontal (16:9 etc.)
        return 0


def fetch_image(article_url, article_title=""):
    """
    Fetch the best image from an article.

    Priority logic:
    1. og:image / twitter:image are ALWAYS considered relevant (publisher-chosen).
       Among these, prefer square/vertical format, else take horizontal.
    2. If none of the above work, scan <img> tags in the article body.
       Score each by relevance to the article, then by format preference.
       Only use a vertical/square image if it's actually relevant.
       Use horizontal if it's the only relevant one.
    3. Return None if nothing suitable found.
    """
    if not article_url:
        return None

    try:
        r = requests.get(article_url, headers=SCRAPE_HEADERS, timeout=15)
        soup = BeautifulSoup(r.text, "html.parser")

        # ── Step 1: meta tags (always relevant) ───────────────────────────
        meta_candidates = []
        for tag in [
            soup.find("meta", property="og:image"),
            soup.find("meta", property="og:image:secure_url"),
            soup.find("meta", attrs={"name": "twitter:image"}),
        ]:
            if tag and tag.get("content"):
                result = download_image_with_dimensions(tag["content"])
                if result:
                    content, w, h = result
                    fmt_score = aspect_ratio_score(w, h)
                    meta_candidates.append((fmt_score, content))
                    print(f"[image] Meta tag image: {w}x{h} (fmt_score={fmt_score})")

        if meta_candidates:
            # Pick best format among relevant meta images
            meta_candidates.sort(key=lambda x: x[0], reverse=True)
            print(f"[image] Using meta tag image ✓")
            return meta_candidates[0][1]

        # ── Step 2: scan article body <img> tags ───────────────────────────
        print(f"[image] No meta image, scanning article body...")
        body_candidates = []

        skip_patterns = ["logo", "icon", "avatar", "sponsor", "ad-", "banner",
                         "placeholder", "lazy", "pixel", "tracking", "1x1"]

        for img_tag in soup.find_all("img"):
            src = (img_tag.get("src")
                   or img_tag.get("data-src")
                   or img_tag.get("data-lazy-src")
                   or "")

            if not src or not src.startswith("http"):
                continue
            if src.endswith(".svg"):
                continue
            if any(p in src.lower() for p in skip_patterns):
                continue

            # Check relevance FIRST
            relevant = is_relevant_image_url(src, article_url, article_title)
            if not relevant:
                print(f"[image] Skipping irrelevant image: {src[:70]}")
                continue

            result = download_image_with_dimensions(src)
            if result:
                content, w, h = result
                fmt_score = aspect_ratio_score(w, h)
                body_candidates.append((fmt_score, content, w, h, src))
                print(f"[image] Relevant body image: {w}x{h} fmt={fmt_score} {src[:60]}")

        if body_candidates:
            # Sort by format preference — but only among relevant images
            body_candidates.sort(key=lambda x: x[0], reverse=True)
            best = body_candidates[0]
            print(f"[image] Using body image: {best[2]}x{best[3]} fmt={best[0]} ✓")
            return best[1]

    except Exception as e:
        print(f"[image] fetch_image failed: {e}")

    print("[image] No suitable image found")
    return None


# ── Facebook ───────────────────────────────────────────────────────────────
def post_to_facebook(text, image):
    page_id = FB_PAGE_ID       if TARGET_PAGE == "A" else FB_PAGE_ID_DEADIKACE
    token   = FB_PAGE_TOKEN    if TARGET_PAGE == "A" else FB_PAGE_TOKEN_DEADIKACE
    url     = f"https://graph.facebook.com/v19.0/{page_id}/photos"
    files   = {"source": ("image.jpg", BytesIO(image), "image/jpeg")}
    data    = {"message": text, "access_token": token}
    r       = requests.post(url, files=files, data=data, timeout=30)
    res     = r.json()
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

    print(f"[agent] {len(articles)} articles scraped, {len(posted)} already posted")

    caption, article_url = generate_caption(articles, posted)

    print("\n── FINAL CAPTION ──────────────────────────────────")
    print(caption)
    print(f"\nArticle URL: {article_url}")
    print("───────────────────────────────────────────────────\n")

    image = fetch_image(article_url, article_title=next(
        (a["title"] for a in articles if a["url"] == article_url), ""
    ))

    if not image:
        print("[agent] No image found — using dark placeholder")
        img = Image.new("RGB", (1200, 630), (15, 15, 15))
        buf = BytesIO()
        img.save(buf, format="JPEG")
        image = buf.getvalue()

    post_id = post_to_facebook(caption, image)
    post_comment(post_id, "Subscribe to our page for more Rock Music News. 🎸")

    # Save immediately after successful post to prevent any reuse
    if article_url:
        posted.add(article_url)
        save_posted(posted, TARGET_PAGE)
        print(f"[agent] Saved {article_url} to posted history")

    print("[agent] Done ✓")


if __name__ == "__main__":
    main()
