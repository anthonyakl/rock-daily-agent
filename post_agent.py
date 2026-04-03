"""
Rock Daily - Automatic Facebook Post Agent v15
- Combines v14 features + v8.1 image handling
- Safe Gemini parsing
- Full captions, hashtags, CTA comment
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

HASHTAGS = "#RockNews #RockDaily #MusicIndustry"

# ── IMAGE HANDLING ──────────────────────────────────────────────────────────
def download_image(url: str):
    try:
        if not url.startswith("http"):
            return None
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=15)
        if r.status_code != 200 or len(r.content) < 12000:
            return None
        buf = BytesIO(r.content)
        Image.open(buf).verify()
        return r.content
    except:
        return None

def fetch_article_image(url: str):
    try:
        print(f"[image] checking article page: {url}")
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=15)
        if r.status_code != 200:
            return None
        soup = BeautifulSoup(r.text, "html.parser")
        # og:image or twitter:image
        for tag in [soup.find("meta", property="og:image"),
                    soup.find("meta", property="og:image:secure_url"),
                    soup.find("meta", attrs={"name":"twitter:image"})]:
            if tag and tag.get("content"):
                img = download_image(tag["content"])
                if img:
                    print("[image] og/twitter image found")
                    return img
        # fallback src/srcset
        for img_tag in soup.find_all("img"):
            src = img_tag.get("src") or img_tag.get("data-src") or img_tag.get("data-lazy-src") or ""
            if not src and img_tag.get("srcset"):
                src = img_tag.get("srcset").split(",")[0].split(" ")[0]
            if src and not src.endswith(".svg") and "logo" not in src.lower():
                img = download_image(src)
                if img:
                    print("[image] article img found")
                    return img
    except Exception as e:
        print("[image] error:", e)
    return None

def create_quote_card(headline: str):
    W, H = 1200, 630
    img = Image.new("RGB", (W, H), (10,10,10))
    draw = ImageDraw.Draw(img)
    draw.rectangle([(0,0),(10,H)], fill=(200,0,0))
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",68)
    except:
        font = ImageFont.load_default()
    wrapped = textwrap.fill(headline, width=22)
    y = H//2 - 80
    for line in wrapped.split("\n"):
        draw.text((80,y), line, fill="white", font=font)
        y += 80
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()

# ── SAFE WORD LIMIT ─────────────────────────────────────────────────────────
def enforce_word_limit(text, limit=150):
    words = text.split()
    if len(words) <= limit:
        return text
    truncated = " ".join(words[:limit])
    match = re.search(r"[.!?][^.!?]*$", truncated)
    if match:
        return truncated[:match.end()].strip()
    return truncated.strip()

# ── SCRAPE NEWS ────────────────────────────────────────────────────────────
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
                if not title or len(title)<20 or not href.startswith("http"):
                    continue
                articles.append({"title":title,"url":href,"source":name})
        except:
            continue
    return articles[:25]

# ── GEMINI ────────────────────────────────────────────────────────────────
def generate_post(articles):
    headlines = "\n".join(f"- {a['title']} | URL: {a['url']}" for a in articles)
    prompt = f"""Pick ONE interesting rock news story.

Headlines:
{headlines}

Write a Facebook post (max 150 words) about it.
Return format:

POST:
text

HEADLINE:
short headline

ARTICLE_URL:
url
"""
    payload = {"contents":[{"parts":[{"text":prompt}]}]}
    r = requests.post(GEMINI_URL, headers={"Content-Type":"application/json"}, data=json.dumps(payload), timeout=60)

    try:
        resp = r.json()
    except Exception as e:
        print("[gemini] failed to parse JSON:", e)
        return "Error generating post","Error",""

    candidates = resp.get("candidates")
    if not candidates or len(candidates)==0:
        print("[gemini] no candidates returned")
        return "Error generating post","Error",""
    content = candidates[0].get("content")
    if not content or len(content)==0:
        print("[gemini] no content returned in candidate")
        return "Error generating post","Error",""
    text = content[0].get("text","")
    if not text:
        print("[gemini] empty text in content")
        return "Error generating post","Error",""

    # Safe parsing
    post_match = re.search(r"POST:\s*(.*?)(?=\nHEADLINE:|\nARTICLE_URL:|$)", text, re.S)
    headline_match = re.search(r"HEADLINE:\s*(.*?)(?=\nARTICLE_URL:|$)", text, re.S)
    url_match = re.search(r"ARTICLE_URL:\s*(.*)", text, re.S)

    post = enforce_word_limit(post_match.group(1).strip()) if post_match else "Error generating post"
    headline = headline_match.group(1).strip() if headline_match else "Error"
    article_url = url_match.group(1).strip() if url_match else ""

    return post, headline, article_url

# ── FACEBOOK ──────────────────────────────────────────────────────────────
def post_to_facebook(text,image_bytes,comment=None):
    url = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"
    files = {"source":("image.jpg",BytesIO(image_bytes),"image/jpeg")}
    data = {"message":text,"access_token":FB_PAGE_TOKEN}
    r = requests.post(url, files=files, data=data)
    res = r.json()
    print("[facebook]", res)
    if comment and "id" in res:
        comment_url = f"https://graph.facebook.com/v19.0/{res['id']}/comments"
        requests.post(comment_url, data={"message":comment,"access_token":FB_PAGE_TOKEN})

# ── MAIN ──────────────────────────────────────────────────────────────────
def main():
    print("[agent] scraping news")
    articles = scrape_articles()
    post,headline,article_url = generate_post(articles)
    print("[agent] article:", article_url)
    image = fetch_article_image(article_url)
    if not image:
        print("[image] fallback quote card")
        image = create_quote_card(headline)

    # add hashtags at end after empty line
    post += "\n\n" + HASHTAGS

    # comment with question first, then CTA
    comment_text = "What do you think about this? Drop your thoughts below!\nSubscribe for more rock news."

    post_to_facebook(post,image,comment=comment_text)
    print("[agent] done")

if __name__ == "__main__":
    main()
