"""
Rock Daily - Automatic Facebook Post Agent v11
- Scrapes Loudwire + Rolling Stone for real current rock news + article images
- Gemini 2.5 Flash for post generation
- April Fools filter, 150-word cap, clean headlines
- Falls back to quote card only if no image found in article
- Posts to Facebook with image
- Adds CTA comment
- Tracks previously posted URLs to avoid repeats
- Fixes caption formatting
"""

import os, json, re, requests, textwrap, pickle
from datetime import datetime, timedelta
from io import BytesIO

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    raise SystemExit("Pillow not installed.")

try:
    from bs4 import BeautifulSoup
    BS4_AVAILABLE = True
except ImportError:
    BS4_AVAILABLE = False

# ── Secrets ────────────────────────────────────────────────────────────────
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID     = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN  = os.environ["FB_PAGE_TOKEN"]

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent?key=" + GEMINI_API_KEY
)

# ── Article memory ─────────────────────────────────────────────────────────
POSTED_FILE = "posted_articles.pkl"
if os.path.exists(POSTED_FILE):
    with open(POSTED_FILE, "rb") as f:
        POSTED_URLS = pickle.load(f)
else:
    POSTED_URLS = set()


# ── 7-day rotation ─────────────────────────────────────────────────────────
CATEGORIES = [
    "latest_news",
    "community_question",
    "latest_news",
    "birthday_or_death",
    "album_or_tour",
    "community_question",
    "in_memoriam",
]

# ── System prompt ──────────────────────────────────────────────────────────
SYSTEM_INSTRUCTION = """\
You manage a rock music Facebook page. Write like a passionate, knowledgeable rock fan.
Never write vague hype. Be specific: name the artist, album, year, fact.

GOOD examples:
"Mick Jagger turns 82 today. Over 60 years fronting the Stones, recorded 'Exile on Main St.' \
at 28, and somehow still performs like he's 30. What's your favourite Stones album? 🎸"

"AC/DC just confirmed they're back in the studio with Brian Johnson and Angus Young. \
After 'Power Up' in 2020 and everything they've been through — Malcolm's passing, \
Brian's hearing — this is genuinely exciting. Are you ready for another AC/DC record? 🤘"

"Is there a better debut album than Van Halen's first record? \
Eddie's tone, David Lee Roth's energy, 'Eruption' — all on a debut. Change my mind. 🎸"

BAD examples (never write like this):
"Hold onto your hats, rockers! Whispers have turned into full-blown roars!"
"Today we celebrate a legend who gave us so much amazing music!"

Hard rules:
- Max 150 words for the POST. Count carefully. End on a complete sentence.
- 40-70 words for community questions.
- End every post with a direct question to fans.
- No hashtags, no URLs, no other platform mentions in caption.
- Only state facts you are confident are true.
- Classic rock (60s-90s) priority. Modern rock only when genuinely big news.
- English only. 1-3 emojis max (🎸 🤘 🔥 only).
- NEVER use information from April 1st articles — these are April Fools jokes.

Output format — return EXACTLY this, nothing before POST: or after ARTICLE_URL::

POST:
<complete Facebook post, max 200 words, must end on a complete sentence>

HEADLINE:
<bold 4-7 word image card headline — no trailing comma or punctuation>

ARTIST:
<main artist/band name, or NONE for community questions>

ARTICLE_URL:
<the exact URL of the article you based this post on, or NONE>
"""

# ── Headers for scraping ───────────────────────────────────────────────────
SCRAPE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

APRIL_FOOLS_WORDS = [
    "april fool", "april 1", "joke", "prank", "fake news",
    "satire", "parody", "hoax", "not real", "breaking: just kidding",
]

def is_april_fools(text: str) -> bool:
    tl = text.lower()
    return any(w in tl for w in APRIL_FOOLS_WORDS)


# ── Scrape news index pages ────────────────────────────────────────────────
def scrape_articles() -> list:
    """Scrape Loudwire and Rolling Stone news pages."""
    if not BS4_AVAILABLE:
        return []

    sources = [
        {"name": "Loudwire", "url": "https://loudwire.com/category/news/", "article_selector": "article a, .article-title a, h2 a, h3 a", "base": "https://loudwire.com"},
        {"name": "Rolling Stone", "url": "https://www.rollingstone.com/music/music-news/", "article_selector": "h2 a, h3 a, .c-card__title a, article a", "base": "https://www.rollingstone.com"},
    ]

    articles = []
    today = datetime.now()
    near_april_fools = today.month == 4 and today.day <= 3

    for source in sources:
        try:
            print(f"[scraper] fetching {source['name']} news page...")
            r = requests.get(source["url"], headers=SCRAPE_HEADERS, timeout=12)
            if r.status_code != 200:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            seen_urls = set()
            for a in soup.select(source["article_selector"])[:30]:
                title = a.get_text(strip=True)
                href = a.get("href", "")
                if not title or len(title) < 20 or not href:
                    continue
                if not href.startswith("http"):
                    href = source["base"] + href
                if href in seen_urls or href in POSTED_URLS:
                    continue
                seen_urls.add(href)
                if near_april_fools and is_april_fools(title):
                    continue
                articles.append({"title": title, "url": href, "source": source["name"]})
        except Exception as e:
            print(f"[scraper] {source['name']} failed: {e}")

    print(f"[scraper] total articles: {len(articles)}")
    return articles[:25]


# ── Fetch image from article page ──────────────────────────────────────────
def fetch_article_image(url: str) -> bytes:
    """Extract the main image from an article page."""
    if not url or url == "NONE" or not BS4_AVAILABLE:
        return None
    try:
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=12)
        if r.status_code != 200:
            return None
        soup = BeautifulSoup(r.text, "html.parser")
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            return download_image(og["content"])
        tw = soup.find("meta", attrs={"name": "twitter:image"})
        if tw and tw.get("content"):
            return download_image(tw["content"])
        for img in soup.select("article img, .entry-content img, .article-body img"):
            src = img.get("src") or img.get("data-src", "")
            if src and not src.endswith(".svg") and "logo" not in src.lower():
                return download_image(src)
    except Exception as e:
        print(f"[image] fetch failed: {e}")
    return None

def download_image(url: str) -> bytes:
    try:
        if not url.startswith("http"):
            return None
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=12)
        if r.status_code == 200 and len(r.content) > 15000:
            buf = BytesIO(r.content)
            Image.open(buf).verify()
            return r.content
    except Exception:
        pass
    return None


# ── Generate post via Gemini ──────────────────────────────────────────────
def build_prompt(category: str, articles: list) -> str:
    today_str = datetime.now().strftime("%A, %d %B %Y")
    date_from = (datetime.now() - timedelta(days=7)).strftime("%d %B %Y")
    base = f"Today is {today_str}.\n\n"
    if category in ("latest_news", "album_or_tour"):
        if articles:
            headlines = "\n".join(f"- [{a['source']}] {a['title']} | URL: {a['url']}" for a in articles)
        else:
            headlines = "(no articles scraped — use your own knowledge)"
        task = (
            "Pick ONE story from the headlines below that is the most interesting and recent.\n"
            f"Headlines:\n{headlines}\n"
            f"Skip anything April Fools or older than {date_from}.\n"
            "Write a complete Facebook post (max 150 words) about the chosen story.\n"
            "Do NOT include the article URL in the caption; set ARTICLE_URL field correctly."
        )
        return base + task
    elif category == "community_question":
        return base + "Write a rock fan debate question. Specific, controversial. Under 70 words. ARTICLE_URL: NONE"
    elif category == "birthday_or_death":
        return base + "Find a rock musician whose birthday/death is today. Max 150 words. ARTICLE_URL: NONE"
    elif category == "in_memoriam":
        return base + "Pick a rock history event for today. Max 150 words. ARTICLE_URL: NONE"
    return base

def enforce_word_limit(text: str, limit: int = 150) -> str:
    words = text.split()
    if len(words) <= limit:
        return text
    truncated = " ".join(words[:limit])
    for punct in ["?", "!", "."]:
        last = truncated.rfind(punct)
        if last > len(truncated)//2:
            return truncated[:last+1]
    return truncated

def clean_headline(h: str) -> str:
    return re.sub(r"[,.:;!?]+$", "", h.strip())

def generate_post(category: str, articles: list) -> tuple:
    prompt = build_prompt(category, articles)
    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"maxOutputTokens": 900, "temperature": 0.8},
    }
    r = requests.post(GEMINI_URL, headers={"Content-Type": "application/json"}, data=json.dumps(payload), timeout=60)
    r.raise_for_status()
    data = r.json()
    raw = "".join(p.get("text","") for p in data["candidates"][0]["content"]["parts"]).strip()
    post_m = re.search(r"POST:\s*(.*?)(?=\n\s*HEADLINE:|\n\s*ARTIST:|\n\s*ARTICLE_URL:|$)", raw, re.DOTALL | re.IGNORECASE)
    head_m = re.search(r"HEADLINE:\s*(.*?)(?=\n\s*ARTIST:|\n\s*ARTICLE_URL:|$)", raw, re.DOTALL | re.IGNORECASE)
    art_m  = re.search(r"ARTIST:\s*(.*?)(?=\n\s*ARTICLE_URL:|$)", raw, re.DOTALL | re.IGNORECASE)
    url_m  = re.search(r"ARTICLE_URL:\s*(.+)", raw, re.IGNORECASE)

    post_text   = enforce_word_limit(post_m.group(1).strip() if post_m else raw, 150)
    headline    = clean_headline(head_m.group(1).strip() if head_m else post_text[:60])
    artist      = art_m.group(1).strip() if art_m else "NONE"
    article_url = url_m.group(1).strip() if url_m else "NONE"
    return post_text, headline, artist, article_url


# ── Quote card fallback ───────────────────────────────────────────────────
def create_quote_card(headline: str) -> bytes:
    W, H = 1200, 630
    img  = Image.new("RGB", (W,H), (10,10,10))
    draw = ImageDraw.Draw(img)
    try:
        font_xl = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 68)
    except:
        font_xl = ImageFont.load_default()
    wrapped = textwrap.fill(headline, width=22)
    lines = wrapped.split("\n")
    line_h = 82
    y_start = (H - len(lines)*line_h)//2 - 40
    for i, line in enumerate(lines):
        draw.text((70, y_start + i*line_h), line, font=font_xl, fill=(255,255,255))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=93)
    return buf.getvalue()


# ── Image selector ─────────────────────────────────────────────────────────
def get_image(article_url: str, headline: str) -> bytes:
    if article_url != "NONE":
        img = fetch_article_image(article_url)
        if img:
            return img
    return create_quote_card(headline)


# ── Facebook ───────────────────────────────────────────────────────────────
def post_to_facebook(text: str, image_bytes: bytes, comment_text: str) -> str:
    url = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"
    files = {"source": ("image.jpg", BytesIO(image_bytes), "image/jpeg")}
    data  = {"message": text, "access_token": FB_PAGE_TOKEN}
    r = requests.post(url, files=files, data=data, timeout=30)
    res = r.json()
    if "id" in res:
        post_id = res["id"]
        # Add comment
        c_url = f"https://graph.facebook.com/v19.0/{post_id}/comments"
        requests.post(c_url, data={"message": comment_text, "access_token": FB_PAGE_TOKEN})
        return post_id
    raise RuntimeError(f"Facebook failed: {res.get('error', {}).get('message', str(res))}")


# ── Main ───────────────────────────────────────────────────────────────────
def main():
    print(f"[agent] Starting {datetime.now().strftime('%Y-%m-%d %H:%M UTC')}")
    day_of_year = datetime.now().timetuple().tm_yday
    category = CATEGORIES[day_of_year % len(CATEGORIES)]
    print(f"[agent] Category: {category}")
    articles = scrape_articles() if category in ("latest_news","album_or_tour") else []
    if not articles and category in ("latest_news","album_or_tour"):
        print("[agent] No fresh articles available.")
    post_text, headline, artist, article_url = generate_post(category, articles)
    print(f"[agent] Post preview: {post_text[:100]}...")
    image_bytes = get_image(article_url, headline)
    hashtags = "\n\n#RockNews #RockDaily #MusicUpdates"
    comment_text = "Subscribe for more rock news. What do you think about this? Drop your thoughts below!"
    post_id = post_to_facebook(post_text + hashtags, image_bytes, comment_text)
    print(f"[facebook] Posted successfully! ID: {post_id}")
    # Save posted URL to prevent repeats
    if article_url != "NONE":
        POSTED_URLS.add(article_url)
        with open(POSTED_FILE, "wb") as f:
            pickle.dump(POSTED_URLS, f)
    print("[agent] Done ✓")

if __name__ == "__main__":
    main()
