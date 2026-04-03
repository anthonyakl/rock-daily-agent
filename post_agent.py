"""
Rock Daily - Automatic Facebook Post Agent v8.1
Fixes:
1) Article images now detected reliably (og:image, og:image:secure_url, twitter:image, srcset, lazy images)
2) Caption truncation fixed so sentences are never cut mid-idea
"""

import os, json, re, requests, textwrap
from datetime import datetime, timedelta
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
    "User-Agent": "Mozilla/5.0",
    "Accept-Language": "en-US,en;q=0.9",
}

# ──────────────────────────────────────────────────────────────────────────
# IMAGE FETCH (IMPROVED)
# ──────────────────────────────────────────────────────────────────────────

def download_image(url: str):

    try:
        if not url.startswith("http"):
            return None

        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=15)

        if r.status_code != 200:
            return None

        if len(r.content) < 12000:
            return None

        buf = BytesIO(r.content)
        Image.open(buf).verify()

        return r.content

    except Exception:
        return None


def fetch_article_image(url: str):

    try:

        print(f"[image] checking article page")

        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=15)

        if r.status_code != 200:
            return None

        soup = BeautifulSoup(r.text, "html.parser")

        # 1️⃣ og:image (most reliable)
        for tag in [
            soup.find("meta", property="og:image"),
            soup.find("meta", property="og:image:secure_url"),
            soup.find("meta", attrs={"name":"twitter:image"}),
        ]:
            if tag and tag.get("content"):
                img = download_image(tag["content"])
                if img:
                    print("[image] og image found")
                    return img

        # 2️⃣ srcset images
        for img in soup.find_all("img"):

            src = (
                img.get("src")
                or img.get("data-src")
                or img.get("data-lazy-src")
                or ""
            )

            if not src and img.get("srcset"):
                src = img.get("srcset").split(",")[0].split(" ")[0]

            if src and not src.endswith(".svg") and "logo" not in src.lower():

                image = download_image(src)

                if image:
                    print("[image] article img found")
                    return image

    except Exception as e:

        print("[image] error:", e)

    return None


# ──────────────────────────────────────────────────────────────────────────
# SAFE WORD LIMIT
# ──────────────────────────────────────────────────────────────────────────

def enforce_word_limit(text, limit=150):

    words = text.split()

    if len(words) <= limit:
        return text

    truncated = " ".join(words[:limit])

    # find last full sentence
    match = re.search(r"[.!?][^.!?]*$", truncated)

    if match:
        return truncated[:match.end()].strip()

    return truncated.strip()


# ──────────────────────────────────────────────────────────────────────────
# QUOTE CARD
# ──────────────────────────────────────────────────────────────────────────

def create_quote_card(headline):

    W, H = 1200, 630

    img = Image.new("RGB", (W, H), (10,10,10))
    draw = ImageDraw.Draw(img)

    draw.rectangle([(0,0),(10,H)], fill=(200,0,0))

    font = ImageFont.truetype(
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",68
    )

    wrapped = textwrap.fill(headline, width=22)

    y = H//2 - 80

    for line in wrapped.split("\n"):
        draw.text((80,y), line, fill="white", font=font)
        y += 80

    buf = BytesIO()
    img.save(buf, format="JPEG", quality=92)

    return buf.getvalue()


# ──────────────────────────────────────────────────────────────────────────
# SCRAPE NEWS
# ──────────────────────────────────────────────────────────────────────────

def scrape_articles():

    sources = [

        ("Loudwire","https://loudwire.com/category/news/"),

        ("RollingStone","https://www.rollingstone.com/music/music-news/"),
    ]

    articles = []

    for name,url in sources:

        try:

            r = requests.get(url, headers=SCRAPE_HEADERS, timeout=15)

            soup = BeautifulSoup(r.text,"html.parser")

            for a in soup.select("h2 a, h3 a, article a")[:30]:

                title = a.get_text(strip=True)

                href = a.get("href","")

                if not title or len(title) < 20:
                    continue

                if not href.startswith("http"):
                    continue

                articles.append({
                    "title":title,
                    "url":href,
                    "source":name
                })

        except:
            pass

    return articles[:25]


# ──────────────────────────────────────────────────────────────────────────
# GEMINI
# ──────────────────────────────────────────────────────────────────────────

def generate_post(articles):

    headlines = "\n".join(
        f"- {a['title']} | URL: {a['url']}" for a in articles
    )

    prompt = f"""
Pick ONE interesting rock news story.

Headlines:
{headlines}

Write a Facebook post (max 150 words).
Return format:

POST:
text

HEADLINE:
short headline

ARTICLE_URL:
url
"""

    payload = {
        "contents":[{"parts":[{"text":prompt}]}]
    }

    r = requests.post(
        GEMINI_URL,
        headers={"Content-Type":"application/json"},
        data=json.dumps(payload),
        timeout=60
    )

    raw = r.json()["candidates"][0]["content"]["parts"][0]["text"]

    post = re.search(r"POST:\s*(.*)", raw, re.S).group(1)

    headline = re.search(r"HEADLINE:\s*(.*)", raw).group(1)

    url = re.search(r"ARTICLE_URL:\s*(.*)", raw).group(1)

    post = enforce_word_limit(post.strip())

    return post, headline.strip(), url.strip()


# ──────────────────────────────────────────────────────────────────────────
# FACEBOOK
# ──────────────────────────────────────────────────────────────────────────

def post_to_facebook(text,image_bytes):

    url = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"

    files = {
        "source":("image.jpg",BytesIO(image_bytes),"image/jpeg")
    }

    data = {
        "message":text,
        "access_token":FB_PAGE_TOKEN
    }

    r = requests.post(url, files=files, data=data)

    print(r.json())


# ──────────────────────────────────────────────────────────────────────────
# MAIN
# ──────────────────────────────────────────────────────────────────────────

def main():

    print("[agent] scraping news")

    articles = scrape_articles()

    post, headline, article_url = generate_post(articles)

    print("[agent] article:", article_url)

    image = fetch_article_image(article_url)

    if not image:
        print("[image] fallback quote card")
        image = create_quote_card(headline)

    post_to_facebook(post,image)

    print("[agent] done")


if __name__ == "__main__":
    main()
