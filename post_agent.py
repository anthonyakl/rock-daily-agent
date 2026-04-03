"""
Rock Daily - Automatic Facebook Post Agent v12
- Scrapes Loudwire + Rolling Stone for current rock news + hero images
- Gemini 2.5 Flash for post generation
- April Fools filter, 150-word cap, clean headlines
- Posts to Facebook with image or quote card fallback
- Hashtags added at end, comment contains question first then CTA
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

CATEGORIES = [
    "latest_news",
    "community_question",
    "latest_news",
    "birthday_or_death",
    "album_or_tour",
    "community_question",
    "in_memoriam",
]

SYSTEM_INSTRUCTION = """\
You manage a rock music Facebook page. Write like a passionate, knowledgeable rock fan.
Never write vague hype. Be specific: name the artist, album, year, fact.
Max 150 words per post. End on a complete sentence.
Include hashtags (max 3) at the end on a new line.
"""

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

# ── Scrape news ─────────────────────────────────────────────────────────────
def scrape_articles() -> list:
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
            r = requests.get(source["url"], headers=SCRAPE_HEADERS, timeout=12)
            if r.status_code != 200:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            seen_urls = set()
            for a in soup.select(source["article_selector"])[:30]:
                title = a.get_text(strip=True)
                href  = a.get("href", "")
                if not title or len(title) < 20: continue
                if not href: continue
                if not href.startswith("http"): href = source["base"] + href
                if href in seen_urls: continue
                seen_urls.add(href)
                if near_april_fools and is_april_fools(title): continue
                articles.append({"title": title, "url": href, "source": source["name"]})
        except Exception: continue
    return articles[:25]

# ── Fetch hero image ─────────────────────────────────────────────────────────
def fetch_article_image(url: str) -> bytes:
    if not url or url == "NONE" or not BS4_AVAILABLE: return None
    try:
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=12)
        if r.status_code != 200: return None
        soup = BeautifulSoup(r.text, "html.parser")
        # 1. og:image
        og = soup.find("meta", property="og:image")
        if og and og.get("content"): return download_image(og["content"])
        # 2. twitter:image
        tw = soup.find("meta", attrs={"name": "twitter:image"})
        if tw and tw.get("content"): return download_image(tw["content"])
        # 3. picture/srcset
        for pic in soup.select("picture img, article img, .entry-content img, .article-body img"):
            src = pic.get("src") or pic.get("data-src") or ""
            if src and not src.endswith(".svg") and "logo" not in src.lower(): return download_image(src)
    except Exception: return None
    return None

def download_image(url: str) -> bytes:
    try:
        if not url.startswith("http"): return None
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=12)
        if r.status_code == 200 and len(r.content) > 15000:
            buf = BytesIO(r.content)
            Image.open(buf).verify()
            return r.content
    except Exception: return None
    return None

# ── Gemini post generation ──────────────────────────────────────────────────
def enforce_word_limit(text: str, limit: int = 150) -> str:
    words = text.split()
    if len(words) <= limit: return text
    truncated = " ".join(words[:limit])
    last_period = truncated.rfind(".")
    if last_period > len(truncated) // 2: return truncated[:last_period+1]
    return truncated

def generate_post(category: str, articles: list) -> tuple:
    prompt = f"Write a rock news Facebook post (max 150 words) for category {category}. Headlines:\n"
    if articles: prompt += "\n".join(f"- {a['title']} | {a['url']}" for a in articles)
    payload = {"system_instruction": {"parts":[{"text": SYSTEM_INSTRUCTION}]}, "contents":[{"parts":[{"text":prompt}]}], "generationConfig":{"maxOutputTokens":900,"temperature":0.8}}
    r = requests.post(GEMINI_URL, headers={"Content-Type":"application/json"}, data=json.dumps(payload), timeout=60)
    r.raise_for_status()
    data = r.json()
    raw = "".join(p.get("text","") for p in data["candidates"][0]["content"]["parts"]).strip()
    # Extract post text only
    post_text = re.sub(r"^POST:\s*", "", raw, flags=re.IGNORECASE).strip()
    post_text = enforce_word_limit(post_text, 150)
    # Fix unclosed quotes
    if post_text.count("“") > post_text.count("”"): post_text += "”"
    if post_text.count("‘") > post_text.count("’"): post_text += "’"
    return post_text

# ── Quote card fallback ───────────────────────────────────────────────────
def create_quote_card(headline: str) -> bytes:
    W,H = 1200,630
    img = Image.new("RGB",(W,H),(10,10,10))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 48)
    except Exception: font = ImageFont.load_default()
    wrapped = textwrap.fill(headline, width=30)
    draw.text((40,H//3), wrapped, font=font, fill=(255,255,255))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=93)
    return buf.getvalue()

def get_image(article_url: str, headline: str) -> bytes:
    img = fetch_article_image(article_url)
    if img: return img
    return create_quote_card(headline)

# ── Facebook ───────────────────────────────────────────────────────────────
def post_to_facebook(text: str, image_bytes: bytes, comment_text: str) -> str:
    # Post main image
    url   = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"
    files = {"source": ("image.jpg", BytesIO(image_bytes), "image/jpeg")}
    data  = {"message": text, "access_token": FB_PAGE_TOKEN}
    r     = requests.post(url, files=files, data=data, timeout=30)
    res   = r.json()
    if "id" in res:
        post_id = res["id"]
        # Post comment with question first, CTA after
        comment_url = f"https://graph.facebook.com/v19.0/{post_id}/comments"
        requests.post(comment_url, data={"message": comment_text, "access_token": FB_PAGE_TOKEN})
        return post_id
    raise RuntimeError(f"Facebook failed: {res.get('error', {}).get('message', str(res))}")

# ── Main ───────────────────────────────────────────────────────────────────
def main():
    print("[agent] Starting...")
    day_of_year = datetime.now().timetuple().tm_yday
    category    = CATEGORIES[day_of_year % len(CATEGORIES)]
    print(f"[agent] Category: {category}")

    articles = scrape_articles() if category in ("latest_news","album_or_tour") else []
    post_text = generate_post(category, articles)
    post_text += "\n\n#RockNews #ClassicRock #MusicUpdates"

    # Example: question + CTA comment
    comment_text = "What do you think about this news? Drop your thoughts below!\nSubscribe for more rock news."

    headline = articles[0]['title'] if articles else post_text[:50]
    image_bytes = get_image(articles[0]['url'] if articles else "NONE", headline)
    post_id = post_to_facebook(post_text, image_bytes, comment_text)
    print(f"[agent] Posted successfully! Facebook ID: {post_id}")

if __name__ == "__main__":
    main()
