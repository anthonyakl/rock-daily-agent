"""
Rock Daily - Automatic Facebook Post Agent v13
- Scrapes Loudwire + Rolling Stone for current rock news + article images
- Gemini 2.5 Flash for post generation
- Max 150 words per post, truncate at full sentence
- Hashtags at the end, CTA comment
- Always fetch hero image from the exact article Gemini used
- Posts to Facebook
"""

import os, json, re, requests, textwrap
from datetime import datetime
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont
from bs4 import BeautifulSoup

# ── Secrets ────────────────────────────────────────────────────────────────
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID     = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN  = os.environ["FB_PAGE_TOKEN"]

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent?key=" + GEMINI_API_KEY
)

SCRAPE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

HASHTAGS = ["#RockNews", "#MusicIndustry", "#TrueRock"]


# ── Scrape articles ─────────────────────────────────────────────────────────
def scrape_articles():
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
    for source in sources:
        try:
            r = requests.get(source["url"], headers=SCRAPE_HEADERS, timeout=12)
            if r.status_code != 200: continue
            soup = BeautifulSoup(r.text, "html.parser")
            seen = set()
            for a in soup.select(source["article_selector"])[:30]:
                title = a.get_text(strip=True)
                href = a.get("href", "")
                if not title or not href or title in seen: continue
                seen.add(title)
                if not href.startswith("http"):
                    href = source["base"] + href
                articles.append({"title": title, "url": href, "source": source["name"]})
        except Exception as e:
            print(f"[scraper] {source['name']} failed: {e}")
    return articles[:25]


# ── Fetch hero image ────────────────────────────────────────────────────────
def fetch_article_image(url: str) -> bytes:
    try:
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=12)
        if r.status_code != 200: return None
        soup = BeautifulSoup(r.text, "html.parser")
        # og:image > twitter:image > first large img
        for prop in ["og:image", "twitter:image"]:
            meta = soup.find("meta", property=prop) or soup.find("meta", attrs={"name": prop})
            if meta and meta.get("content"):
                return download_image(meta["content"])
        for img in soup.select("article img, .entry-content img, .article-body img"):
            src = img.get("src") or img.get("data-src")
            if src and not src.endswith(".svg") and "logo" not in src.lower():
                return download_image(src)
    except Exception as e:
        print(f"[image] fetch failed: {e}")
    return None


def download_image(url: str) -> bytes:
    try:
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=12)
        if r.status_code == 200 and len(r.content) > 15000:
            buf = BytesIO(r.content)
            Image.open(buf).verify()
            return r.content
    except Exception:
        pass
    return None


# ── Gemini post generation ──────────────────────────────────────────────────
SYSTEM_INSTRUCTION = """You manage a rock music Facebook page. Write like a passionate rock fan.
- Max 150 words
- Specific: name artist, album, year, fact
- End on full sentence
- Return ARTICLE_URL exactly
- No hashtags or URLs at the end
- English only
- Return format: POST, HEADLINE, ARTIST, ARTICLE_URL"""

def generate_post(articles):
    prompt = "Pick one interesting news article and write a complete Facebook post.\n\n"
    prompt += "Articles:\n" + "\n".join(f"- [{a['source']}] {a['title']} | {a['url']}" for a in articles)
    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"maxOutputTokens": 900, "temperature": 0.8},
    }
    r = requests.post(GEMINI_URL, headers={"Content-Type": "application/json"}, data=json.dumps(payload), timeout=60)
    r.raise_for_status()
    data = r.json()
    raw = "".join(p.get("text","") for p in data["candidates"][0]["content"]["parts"]).strip()

    # Parse fields
    post_m = re.search(r"POST:\s*(.*?)(?=\n\s*ARTICLE_URL:|$)", raw, re.DOTALL | re.IGNORECASE)
    url_m  = re.search(r"ARTICLE_URL:\s*(.+)", raw, re.IGNORECASE)

    post_text = post_m.group(1).strip() if post_m else raw
    article_url = url_m.group(1).strip() if url_m else "NONE"

    # Truncate at last full sentence under 150 words
    words = post_text.split()
    if len(words) > 150:
        truncated = " ".join(words[:150])
        last_dot = max(truncated.rfind(p) for p in [".","!","?"])
        if last_dot > len(truncated)//2:
            post_text = truncated[:last_dot+1]
        else:
            post_text = truncated
    return post_text.strip(), article_url.strip()


# ── Quote card fallback ────────────────────────────────────────────────────
def create_quote_card(headline: str) -> bytes:
    W,H = 1200,630
    img = Image.new("RGB", (W,H), (10,10,10))
    draw = ImageDraw.Draw(img)
    font_xl = ImageFont.load_default()
    wrapped = textwrap.fill(headline, width=22)
    y_start = (H - len(wrapped.splitlines())*20)//2
    draw.text((70,y_start), wrapped, font=font_xl, fill=(255,255,255))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=93)
    return buf.getvalue()


# ── Facebook posting ───────────────────────────────────────────────────────
def post_to_facebook(text: str, image_bytes: bytes, comment: str = "") -> str:
    url = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"
    files = {"source": ("image.jpg", BytesIO(image_bytes), "image/jpeg")}
    data = {"message": text, "access_token": FB_PAGE_TOKEN}
    r = requests.post(url, files=files, data=data, timeout=30)
    res = r.json()
    if "id" in res:
        print(f"[facebook] Posted! ID: {res['id']}")
        if comment:
            comment_url = f"https://graph.facebook.com/v19.0/{res['id']}/comments"
            requests.post(comment_url, data={"message": comment,"access_token":FB_PAGE_TOKEN})
        return res["id"]
    raise RuntimeError(f"Facebook failed: {res.get('error', {}).get('message', str(res))}")


# ── Main ───────────────────────────────────────────────────────────────────
def main():
    print(f"[agent] Starting {datetime.now()}")
    articles = scrape_articles()
    post_text, article_url = generate_post(articles)
    image_bytes = fetch_article_image(article_url) or create_quote_card("Rock Daily")
    # Append hashtags at end after empty line
    post_text += "\n\n" + " ".join(HASHTAGS)
    # Comment CTA
    comment = "What do you think about this? Drop your thoughts below!\nSubscribe for more rock news."
    post_to_facebook(post_text, image_bytes, comment)
    print("[agent] Done ✓")


if __name__ == "__main__":
    main()
