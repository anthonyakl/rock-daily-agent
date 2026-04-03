"""
Rock Daily - Automatic Facebook Post Agent v10 (fixed)

Fixes:
- Clickbait-style hook as first line of every post
- Strips <caption>, ARTICLE_URL: and other artifacts from output
- Removes @mention from caption
- Posts "Subscribe to our page for more Rock Music News." as a comment
- Story ranking + duplicate protection preserved
"""

import os, json, re, requests
from datetime import datetime
from io import BytesIO
from bs4 import BeautifulSoup
from PIL import Image

GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID     = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN  = os.environ["FB_PAGE_TOKEN"]

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent?key=" + GEMINI_API_KEY
)

SCRAPE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

SOURCES = [
    ("Loudwire",      "https://loudwire.com/category/news/"),
    ("RollingStone",  "https://www.rollingstone.com/music/music-news/"),
    ("Blabbermouth",  "https://blabbermouth.net/news"),
    ("NME",           "https://www.nme.com/news/music"),
]

DATA_FILE = "posted_articles.json"


# ── Duplicate protection ───────────────────────────────────────────────────
def load_posted():
    if not os.path.exists(DATA_FILE):
        return set()
    with open(DATA_FILE, "r") as f:
        return set(json.load(f))


def save_posted(posted):
    with open(DATA_FILE, "w") as f:
        json.dump(list(posted), f)


# ── Scraper ────────────────────────────────────────────────────────────────
def scrape_articles():
    articles = []
    today = datetime.now()
    near_april_fools = today.month == 4 and today.day <= 3

    for name, url in SOURCES:
        try:
            r = requests.get(url, headers=SCRAPE_HEADERS, timeout=15)
            soup = BeautifulSoup(r.text, "html.parser")
            seen = set()

            for a in soup.select("h2 a, h3 a, article a")[:30]:
                title = a.get_text(strip=True)
                link  = a.get("href", "")

                if len(title) < 20:
                    continue
                if not link.startswith("http"):
                    continue
                if link in seen:
                    continue
                seen.add(link)

                # Skip April Fools jokes
                if near_april_fools:
                    tl = title.lower()
                    if any(w in tl for w in ["april fool", "joke", "prank", "satire", "parody"]):
                        print(f"[scraper] Skipping April Fools: {title[:60]}")
                        continue

                articles.append({"title": title, "url": link, "source": name})

        except Exception as e:
            print(f"[scraper] {name} error: {e}")

    return articles


# ── Story scoring ──────────────────────────────────────────────────────────
KEYWORDS = {
    "death": 5, "died": 5, "dead": 5,
    "charged": 4, "arrested": 4, "lawsuit": 4,
    "reunion": 3, "tour": 3, "new album": 3,
    "announces": 2, "exclusive": 2, "first time": 2,
}


def score_story(title):
    score = 0
    t = title.lower()
    for k, v in KEYWORDS.items():
        if k in t:
            score += v
    score += len(title) / 100
    return score


def rank_articles(articles):
    for a in articles:
        a["score"] = score_story(a["title"])
    articles.sort(key=lambda x: x["score"], reverse=True)
    return articles[:10]


# ── Gemini ─────────────────────────────────────────────────────────────────
SYSTEM_PROMPT = """\
You write Facebook posts for a rock music page. You are a passionate rock fan, not a journalist.

CRITICAL — post structure:
Line 1: A punchy clickbait hook that names the artist/band and the key fact immediately.
         The reader must understand the story from the first line alone.
         Examples of good hooks:
         "AC/DC just confirmed a new album is in the works. 🤘"
         "Ozzy Osbourne turns 76 today — and he's still standing. 🎸"
         "The guitarist from [Band] was just arrested. Here's what happened."
         "Metallica just announced their biggest European tour in 10 years."
         Bad hook example: "Alright rock fam, let's talk about something heavy that just dropped."

Rest of post: 2-3 sentences of context, written fan-to-fan. Specific facts, no vague hype.

Last line: A direct question to fans that invites them to comment.

Hard rules:
- Max 150 words total
- No URLs anywhere in the post
- No @mentions or platform references
- No hashtags
- 1-3 emojis max (🎸 🤘 🔥 only)
- English only
- Only verified facts

Return ONLY this format, nothing else:

POST:
<post text here>

ARTICLE_URL:
<exact URL of the article you based this on>
"""


def generate_caption(articles, posted):
    # Filter out already-posted articles
    fresh = [a for a in articles if a["url"] not in posted]
    if not fresh:
        fresh = articles  # fallback if all were posted

    headlines = "\n".join(
        f"- [{a['source']}] {a['title']} | {a['url']}"
        for a in fresh
    )

    prompt = f"""\
Today is {datetime.now().strftime("%A, %d %B %Y")}.

Pick the single most interesting and recent story from these headlines.
Prefer stories about classic rock legends or genuinely big news.
Skip anything that looks like a joke or April Fools article.

Headlines:
{headlines}

Write the Facebook post and return the article URL.
"""

    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"maxOutputTokens": 600, "temperature": 0.8},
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

    # Parse POST section
    post_m = re.search(
        r"POST:\s*(.*?)(?=\n\s*ARTICLE_URL:|$)", raw, re.DOTALL | re.IGNORECASE
    )
    url_m = re.search(r"ARTICLE_URL:\s*(\S+)", raw, re.IGNORECASE)

    caption     = post_m.group(1).strip() if post_m else raw.strip()
    article_url = url_m.group(1).strip()  if url_m  else None

    caption = clean_caption(caption)

    # Validate article_url
    if article_url and not article_url.startswith("http"):
        article_url = None

    return caption, article_url


# ── Caption cleaning ───────────────────────────────────────────────────────
def clean_caption(text: str) -> str:
    # Remove any leftover format labels
    text = re.sub(r"^<caption>", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"</caption>$", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"^POST:\s*", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"\nARTICLE_URL:.*$", "", text, flags=re.IGNORECASE | re.MULTILINE).strip()

    # Remove any URLs that slipped through
    text = re.sub(r"https?://\S+", "", text).strip()

    # Remove any @mentions
    text = re.sub(r"@\w+", "", text).strip()

    # Remove any follow/subscribe lines (we post those as a comment instead)
    text = re.sub(r"follow\s+@?\w.*$", "", text, flags=re.IGNORECASE | re.MULTILINE).strip()
    text = re.sub(r"subscribe.*$", "", text, flags=re.IGNORECASE | re.MULTILINE).strip()

    # Enforce word limit at last complete sentence
    words = text.split()
    if len(words) > 150:
        truncated = " ".join(words[:150])
        for punct in ["?", "!", "."]:
            last = truncated.rfind(punct)
            if last > len(truncated) // 2:
                text = truncated[:last + 1]
                break

    # Ensure post ends with a question
    if "?" not in text[-80:]:
        text += "\n\nWhat do you think? Drop your reaction in the comments 👇"

    return text.strip()


# ── Image ──────────────────────────────────────────────────────────────────
def fetch_image(article_url: str):
    if not article_url:
        return None
    try:
        r = requests.get(article_url, headers=SCRAPE_HEADERS, timeout=12)
        soup = BeautifulSoup(r.text, "html.parser")

        # og:image is always the hero photo
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            img_url = og["content"]
            img_r = requests.get(img_url, headers=SCRAPE_HEADERS, timeout=12)
            if img_r.status_code == 200 and len(img_r.content) > 10000:
                # Validate it's a real image
                Image.open(BytesIO(img_r.content)).verify()
                print(f"[image] Got og:image ✓")
                return img_r.content

        # Fallback: twitter:image
        tw = soup.find("meta", attrs={"name": "twitter:image"})
        if tw and tw.get("content"):
            img_r = requests.get(tw["content"], headers=SCRAPE_HEADERS, timeout=12)
            if img_r.status_code == 200 and len(img_r.content) > 10000:
                print(f"[image] Got twitter:image ✓")
                return img_r.content

    except Exception as e:
        print(f"[image] Failed to fetch article image: {e}")
    return None


# ── Facebook ───────────────────────────────────────────────────────────────
def post_to_facebook(text: str, image: bytes) -> str:
    url   = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"
    files = {"source": ("img.jpg", BytesIO(image), "image/jpeg")}
    data  = {"message": text, "access_token": FB_PAGE_TOKEN}
    r     = requests.post(url, files=files, data=data, timeout=30)
    res   = r.json()
    post_id = res.get("post_id") or res.get("id")
    if not post_id:
        raise RuntimeError(f"Facebook post failed: {res}")
    print(f"[facebook] Posted! ID: {post_id}")
    return post_id


def post_comment(post_id: str, message: str):
    """Post a comment on the published post."""
    # post_id from photos endpoint is "pageId_photoId" — use it directly
    url  = f"https://graph.facebook.com/v19.0/{post_id}/comments"
    data = {"message": message, "access_token": FB_PAGE_TOKEN}
    r    = requests.post(url, data=data, timeout=15)
    res  = r.json()
    if "id" in res:
        print(f"[facebook] Comment posted ✓")
    else:
        print(f"[facebook] Comment failed: {res}")


# ── Main ───────────────────────────────────────────────────────────────────
def main():
    print(f"[agent] Starting — {datetime.now().strftime('%Y-%m-%d %H:%M UTC')}")

    posted   = load_posted()
    articles = scrape_articles()
    articles = rank_articles(articles)

    print(f"[agent] {len(articles)} ranked articles")

    caption, article_url = generate_caption(articles, posted)

    print("\n── FINAL CAPTION ──────────────────────────────────")
    print(caption)
    print(f"\nArticle URL: {article_url}")
    print("───────────────────────────────────────────────────\n")

    image = fetch_image(article_url)
    if not image:
        print("[agent] No image found — cannot post without image")
        # Create a minimal placeholder so the post still goes out
        img = Image.new("RGB", (1200, 630), (10, 10, 10))
        buf = BytesIO()
        img.save(buf, format="JPEG")
        image = buf.getvalue()

    post_id = post_to_facebook(caption, image)

    # Post subscribe comment
    post_comment(post_id, "Subscribe to our page for more Rock Music News. 🎸")

    # Post article link as second comment if available
    if article_url:
        post_comment(post_id, f"Full story 👉 {article_url}")

    # Save to duplicate protection
    if article_url:
        posted.add(article_url)
        save_posted(posted)

    print("[agent] Done ✓")


if __name__ == "__main__":
    main()
