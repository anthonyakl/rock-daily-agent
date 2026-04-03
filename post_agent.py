"""
Rock Daily - Automatic Facebook Post Agent v8
- Scrapes Loudwire + Rolling Stone for real current rock news + article images
- Gemini 2.5 Flash for post generation
- April Fools filter, 150-word cap, clean headlines
- Falls back to quote card only if no image found in article
- Posts to Facebook with image
"""

import os, json, re, requests, textwrap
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
"Big news is shaking the rock world today!"

Hard rules:
- Max 150 words for the POST. Count carefully. End on a complete sentence.
- 40-70 words for community questions.
- End every post with a direct question to fans.
- No hashtags, no URLs, no other platform mentions.
- Only state facts you are confident are true.
- Classic rock (60s-90s) priority. Modern rock only when genuinely big news.
- English only. 1-3 emojis max (🎸 🤘 🔥 only).
- NEVER use information from April 1st articles — those are April Fools jokes.

Output format — return EXACTLY this, nothing before POST: or after ARTICLE_URL::

POST:
<complete Facebook post, max 150 words, must end on a complete sentence>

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
    """
    Scrape Loudwire and Rolling Stone news pages.
    Returns list of dicts: {title, url, source}
    """
    if not BS4_AVAILABLE:
        return []

    sources = [
        {
            "name": "Loudwire",
            "url": "https://loudwire.com/category/news/",
            "article_selector": "article a, .article-title a, h2 a, h3 a",
            "base": "https://loudwire.com",
        },
        {
            "name": "Rolling Stone",
            "url": "https://www.rollingstone.com/music/music-news/",
            "article_selector": "h2 a, h3 a, .c-card__title a, article a",
            "base": "https://www.rollingstone.com",
        },
    ]

    articles = []
    today = datetime.now()
    near_april_fools = today.month == 4 and today.day <= 3

    for source in sources:
        try:
            print(f"[scraper] Fetching {source['name']} news page...")
            r = requests.get(source["url"], headers=SCRAPE_HEADERS, timeout=12)
            if r.status_code != 200:
                print(f"[scraper] {source['name']} HTTP {r.status_code}")
                continue

            soup = BeautifulSoup(r.text, "html.parser")
            seen_urls = set()

            for a in soup.select(source["article_selector"])[:30]:
                title = a.get_text(strip=True)
                href  = a.get("href", "")

                if not title or len(title) < 20:
                    continue
                if not href:
                    continue
                if not href.startswith("http"):
                    href = source["base"] + href
                if href in seen_urls:
                    continue
                seen_urls.add(href)

                # Skip April Fools jokes
                if near_april_fools and is_april_fools(title):
                    print(f"[scraper] Skipping April Fools: {title[:60]}")
                    continue

                articles.append({
                    "title": title,
                    "url": href,
                    "source": source["name"],
                })

            print(f"[scraper] {source['name']}: {len([a for a in articles if a['source']==source['name']])} articles found")

        except Exception as e:
            print(f"[scraper] {source['name']} failed: {e}")

    return articles[:25]


# ── Fetch image from article page ──────────────────────────────────────────
def fetch_article_image(url: str) -> bytes:
    """Extract the main image from an article page."""
    if not url or url == "NONE" or not BS4_AVAILABLE:
        return None
    try:
        print(f"[image] Fetching article image from: {url[:80]}")
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=12)
        if r.status_code != 200:
            return None

        soup = BeautifulSoup(r.text, "html.parser")

        # Priority 1: og:image meta tag (best quality, always the hero image)
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            img_url = og["content"]
            print(f"[image] Found og:image: {img_url[:80]}")
            return download_image(img_url)

        # Priority 2: twitter:image
        tw = soup.find("meta", attrs={"name": "twitter:image"})
        if tw and tw.get("content"):
            img_url = tw["content"]
            print(f"[image] Found twitter:image: {img_url[:80]}")
            return download_image(img_url)

        # Priority 3: first large <img> in article body
        for img in soup.select("article img, .entry-content img, .article-body img"):
            src = img.get("src") or img.get("data-src", "")
            if src and not src.endswith(".svg") and "logo" not in src.lower():
                print(f"[image] Found article img: {src[:80]}")
                return download_image(src)

    except Exception as e:
        print(f"[image] Article image fetch failed: {e}")
    return None


def download_image(url: str) -> bytes:
    """Download image bytes, ensure it's large enough to be a real photo."""
    try:
        if not url.startswith("http"):
            return None
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=12)
        if r.status_code == 200 and len(r.content) > 15000:
            # Validate it's actually an image
            buf = BytesIO(r.content)
            Image.open(buf).verify()
            return r.content
    except Exception:
        pass
    return None


# ── classicbands.com scraper ───────────────────────────────────────────────
def fetch_rock_history() -> str:
    if not BS4_AVAILABLE:
        return "(no history data available)"
    today = datetime.now()
    month_day = today.strftime("%B %d").replace(" 0", " ")
    snippets = []
    for url in ["https://www.classicbands.com/history.html",
                "https://www.classicbands.com/trivia.html"]:
        try:
            r = requests.get(url, headers=SCRAPE_HEADERS, timeout=10)
            if r.status_code != 200:
                continue
            lines = BeautifulSoup(r.text, "html.parser").get_text("\n").splitlines()
            for i, line in enumerate(lines):
                if month_day.lower() in line.lower():
                    snippets.append(" ".join(lines[max(0, i-1):i+4]).strip())
        except Exception:
            continue
    return "\n".join(snippets[:6]) if snippets else "(no history data found)"


# ── Build prompt ───────────────────────────────────────────────────────────
def build_prompt(category: str, articles: list) -> str:
    today_str = datetime.now().strftime("%A, %d %B %Y")
    date_from = (datetime.now() - timedelta(days=7)).strftime("%d %B %Y")
    base = f"Today is {today_str}.\n\n"

    if category in ("latest_news", "album_or_tour"):
        if articles:
            headlines = "\n".join(
                f"- [{a['source']}] {a['title']} | URL: {a['url']}"
                for a in articles
            )
        else:
            headlines = "(no articles scraped — use your own knowledge)"

        task = (
            "Pick ONE story from the headlines below that is the most interesting and recent.\n"
            "For 'latest_news': pick breaking news, artist announcements, or notable events.\n"
            "For 'album_or_tour': pick album releases, tour announcements, or reissues.\n\n"
            f"Headlines scraped from Loudwire and Rolling Stone:\n{headlines}\n\n"
            f"SKIP anything published on April 1st or that looks like a joke.\n"
            f"SKIP anything older than {date_from}.\n"
            "Write a complete Facebook post (max 150 words) about the chosen story.\n"
            "In the ARTICLE_URL field, return the exact URL of the article you chose."
        )
        return base + task

    elif category == "community_question":
        return base + (
            "Write a rock fan debate question. Specific and controversial enough to spark comments.\n"
            "Good angles: best debut album, most underrated guitarist of a specific decade,\n"
            "rank these 3 bands, worst band break-up, most iconic riff, best live band ever.\n"
            "Under 70 words. Sound like a real fan. Set ARTICLE_URL: NONE"
        )

    elif category == "birthday_or_death":
        return base + (
            f"Find a famous rock musician whose birthday is today OR who died on this exact date any year.\n"
            "Prioritise classic rock legends (60s-90s).\n"
            "Birthday: state exact age, name most iconic album or song, ask a fan question.\n"
            "Death: state year they died and age at death, name greatest contribution, invite fans to share a memory.\n"
            "Be specific. Max 150 words. Set ARTICLE_URL: NONE"
        )

    elif category == "in_memoriam":
        history = fetch_rock_history()
        return base + (
            "Pick whichever is stronger:\n"
            "A) A rock legend who died on this date any year — tribute their legacy.\n"
            "B) A fascinating 'on this day in rock history' fact — make it nostalgic.\n\n"
            f"Rock history context from classicbands.com:\n{history}\n\n"
            "Be specific: name albums, years, venues. Max 150 words. Set ARTICLE_URL: NONE"
        )

    return base


# ── Gemini call ────────────────────────────────────────────────────────────
def enforce_word_limit(text: str, limit: int = 150) -> str:
    words = text.split()
    if len(words) <= limit:
        return text
    truncated = " ".join(words[:limit])
    for punct in ["?", "!", "."]:
        last = truncated.rfind(punct)
        if last > len(truncated) // 2:
            return truncated[:last + 1]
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

    print(f"[agent] Calling Gemini — {category}")
    r = requests.post(GEMINI_URL,
                      headers={"Content-Type": "application/json"},
                      data=json.dumps(payload), timeout=60)
    r.raise_for_status()
    data = r.json()

    try:
        raw = "".join(
            p.get("text", "")
            for p in data["candidates"][0]["content"]["parts"]
        ).strip()
    except (KeyError, IndexError):
        raise ValueError(f"Bad Gemini response: {data}")

    print(f"[agent] Raw output:\n{raw}\n")

    # Parse all 4 sections
    post_m    = re.search(r"POST:\s*(.*?)(?=\n\s*HEADLINE:|\n\s*ARTIST:|\n\s*ARTICLE_URL:|$)", raw, re.DOTALL | re.IGNORECASE)
    head_m    = re.search(r"HEADLINE:\s*(.*?)(?=\n\s*ARTIST:|\n\s*ARTICLE_URL:|$)", raw, re.DOTALL | re.IGNORECASE)
    art_m     = re.search(r"ARTIST:\s*(.*?)(?=\n\s*ARTICLE_URL:|$)", raw, re.DOTALL | re.IGNORECASE)
    url_m     = re.search(r"ARTICLE_URL:\s*(.+)", raw, re.IGNORECASE)

    post_text   = post_m.group(1).strip() if post_m else ""
    headline    = head_m.group(1).strip() if head_m else ""
    artist      = art_m.group(1).strip()  if art_m  else "NONE"
    article_url = url_m.group(1).strip()  if url_m  else "NONE"

    # Fallbacks
    if not post_text:
        post_text = re.split(r"HEADLINE:|ARTIST:|ARTICLE_URL:", raw, flags=re.IGNORECASE)[0]
        post_text = re.sub(r"^POST:\s*", "", post_text, flags=re.IGNORECASE).strip()
    if not headline:
        headline = re.split(r"[.!?]", post_text)[0][:60].strip()

    # Clean up
    post_text   = re.sub(r"^POST:\s*", "", post_text, flags=re.IGNORECASE).strip()
    headline    = clean_headline(re.sub(r"^HEADLINE:\s*", "", headline, flags=re.IGNORECASE))
    artist      = re.sub(r"^ARTIST:\s*", "", artist, flags=re.IGNORECASE).strip()
    article_url = re.sub(r"^ARTICLE_URL:\s*", "", article_url, flags=re.IGNORECASE).strip()

    # Sanitise article_url
    if not article_url.startswith("http"):
        article_url = "NONE"

    post_text = enforce_word_limit(post_text, 150)

    if len(post_text) < 20:
        raise ValueError(f"Gemini returned unusable content:\n{raw}")

    print(f"[agent] Post ({len(post_text.split())} words): {post_text[:100]}...")
    print(f"[agent] Headline: '{headline}' | Artist: {artist}")
    print(f"[agent] Article URL: {article_url}")
    return post_text, headline, artist, article_url


# ── Quote card fallback ────────────────────────────────────────────────────
def create_quote_card(headline: str, is_community: bool = False) -> bytes:
    W, H = 1200, 630
    img  = Image.new("RGB", (W, H), (10, 10, 10))
    draw = ImageDraw.Draw(img)
    for i in range(0, W + H, 18):
        draw.line([(i, 0), (0, i)], fill=(18, 18, 18), width=1)
    draw.rectangle([(0, 0), (10, H)], fill=(200, 0, 0))
    try:
        font_xl = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 68)
        font_md = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 28)
        font_sm = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 22)
    except Exception:
        font_xl = font_md = font_sm = ImageFont.load_default()
    wrapped = textwrap.fill(headline, width=22)
    lines   = wrapped.split("\n")
    line_h  = 82
    y_start = (H - len(lines) * line_h) // 2 - 40
    for i, line in enumerate(lines):
        draw.text((70, y_start + i * line_h), line, font=font_xl, fill=(255, 255, 255))
    draw.rectangle([(0, H - 80), (W, H)], fill=(20, 0, 0))
    label = "DROP YOUR ANSWER BELOW" if is_community else "ROCK DAILY"
    draw.text((70, H - 52), label, font=font_md, fill=(200, 0, 0))
    draw.text((W - 240, H - 48), datetime.now().strftime("%B %d, %Y"),
              font=font_sm, fill=(90, 90, 90))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=93)
    return buf.getvalue()


# ── Image selector ─────────────────────────────────────────────────────────
def get_image(article_url: str, headline: str, is_community: bool) -> bytes:
    # Community questions always use quote card
    if is_community:
        print("[image] Community question — using quote card")
        return create_quote_card(headline, is_community=True)

    # Try to get image from the article
    if article_url and article_url != "NONE":
        img = fetch_article_image(article_url)
        if img:
            print("[image] Using article image ✓")
            return img

    print("[image] No article image found — using quote card")
    return create_quote_card(headline)


# ── Facebook ───────────────────────────────────────────────────────────────
def post_to_facebook(text: str, image_bytes: bytes) -> str:
    url   = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"
    files = {"source": ("image.jpg", BytesIO(image_bytes), "image/jpeg")}
    data  = {"message": text, "access_token": FB_PAGE_TOKEN}
    r     = requests.post(url, files=files, data=data, timeout=30)
    res   = r.json()
    if "id" in res:
        print(f"[facebook] Posted! ID: {res['id']}")
        return res["id"]
    raise RuntimeError(f"Facebook failed: {res.get('error', {}).get('message', str(res))}")


# ── Main ───────────────────────────────────────────────────────────────────
def main():
    print(f"[agent] Starting — {datetime.now().strftime('%Y-%m-%d %H:%M UTC')}")
    day_of_year = datetime.now().timetuple().tm_yday
    category    = CATEGORIES[day_of_year % len(CATEGORIES)]
    print(f"[agent] Category: {category}")

    # Scrape articles upfront for news categories
    articles = []
    if category in ("latest_news", "album_or_tour"):
        articles = scrape_articles()

    post_text, headline, artist, article_url = generate_post(category, articles)

    print("\n── FINAL POST ─────────────────────────────────────")
    print(post_text)
    print(f"\nWord count  : {len(post_text.split())}")
    print(f"Headline    : {headline}")
    print(f"Artist      : {artist}")
    print(f"Article URL : {article_url}")
    print("───────────────────────────────────────────────────\n")

    is_community = (category == "community_question")
    image_bytes  = get_image(article_url, headline, is_community)
    post_to_facebook(post_text, image_bytes)
    print("[agent] Done ✓")


if __name__ == "__main__":
    main()
