"""
Rock Daily - Automatic Facebook Post Agent v9
Fixes:
- Prevent HEADLINE / ARTICLE_URL leaking into caption
- Adds CTA question at end
- Forces hashtag formatting
- Extra sanitation of AI output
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


SCRAPE_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept-Language": "en-US,en;q=0.9",
}


# ---------------------------------------------------
# ARTICLE SCRAPER
# ---------------------------------------------------

def scrape_articles():

    if not BS4_AVAILABLE:
        return []

    sources = [
        {
            "name": "Loudwire",
            "url": "https://loudwire.com/category/news/",
            "selector": "article a, h2 a, h3 a",
            "base": "https://loudwire.com",
        },
        {
            "name": "Rolling Stone",
            "url": "https://www.rollingstone.com/music/music-news/",
            "selector": "h2 a, h3 a, article a",
            "base": "https://www.rollingstone.com",
        },
    ]

    articles = []

    for source in sources:

        try:

            r = requests.get(source["url"], headers=SCRAPE_HEADERS, timeout=15)
            soup = BeautifulSoup(r.text, "html.parser")

            seen=set()

            for a in soup.select(source["selector"])[:30]:

                title = a.get_text(strip=True)
                href = a.get("href","")

                if not title or len(title)<20:
                    continue

                if not href.startswith("http"):
                    href = source["base"] + href

                if href in seen:
                    continue

                seen.add(href)

                articles.append({
                    "title":title,
                    "url":href,
                    "source":source["name"]
                })

        except Exception as e:
            print("scrape failed:",e)

    return articles[:25]


# ---------------------------------------------------
# IMAGE EXTRACTION
# ---------------------------------------------------

def fetch_article_image(url):

    if not url or url=="NONE":
        return None

    try:

        r=requests.get(url,headers=SCRAPE_HEADERS,timeout=15)
        soup=BeautifulSoup(r.text,"html.parser")

        og=soup.find("meta",property="og:image")

        if og and og.get("content"):
            return download_image(og["content"])

        tw=soup.find("meta",attrs={"name":"twitter:image"})

        if tw and tw.get("content"):
            return download_image(tw["content"])

        for img in soup.select("article img"):

            src=img.get("src") or img.get("data-src")

            if src and "logo" not in src.lower():
                return download_image(src)

    except:
        pass

    return None


def download_image(url):

    try:

        r=requests.get(url,headers=SCRAPE_HEADERS,timeout=15)

        if r.status_code==200 and len(r.content)>15000:

            buf=BytesIO(r.content)
            Image.open(buf).verify()

            return r.content

    except:
        pass

    return None


# ---------------------------------------------------
# CLEAN AI OUTPUT
# ---------------------------------------------------

def clean_post_text(text):

    # remove leaked sections
    text=re.sub(r"HEADLINE:.*","",text,flags=re.I|re.S)
    text=re.sub(r"ARTICLE_URL:.*","",text,flags=re.I|re.S)
    text=re.sub(r"ARTIST:.*","",text,flags=re.I|re.S)

    # remove URLs
    text=re.sub(r"https?://\S+","",text)

    # fix whitespace
    text=text.strip()

    # enforce CTA
    if "?" not in text[-40:]:
        text += "\n\nWhat do you think about this story?"

    text += "\n\nFollow @rockmusicworld.2 for more rock music news."

    return text.strip()


# ---------------------------------------------------
# GEMINI
# ---------------------------------------------------

SYSTEM_PROMPT="""
You write engaging rock music Facebook posts.

Rules:
- Maximum 150 words
- End with a question
- No URLs
- No hashtags
- English
"""


def generate_post(articles):

    headlines="\n".join(
        f"{a['title']} | {a['url']}" for a in articles
    )

    prompt=f"""
Pick ONE interesting rock news story from these headlines.

{headlines}

Return format:

POST:
<facebook caption>

HEADLINE:
<short headline>

ARTICLE_URL:
<article link>
"""

    payload={
        "system_instruction":{"parts":[{"text":SYSTEM_PROMPT}]},
        "contents":[{"parts":[{"text":prompt}]}]
    }

    r=requests.post(
        GEMINI_URL,
        headers={"Content-Type":"application/json"},
        data=json.dumps(payload),
        timeout=60
    )

    data=r.json()

    raw="".join(
        p.get("text","")
        for p in data["candidates"][0]["content"]["parts"]
    )

    post=re.search(r"POST:\s*(.*)",raw,re.S)

    caption=post.group(1).strip() if post else raw

    caption=clean_post_text(caption)

    url_match=re.search(r"ARTICLE_URL:\s*(\S+)",raw)

    article_url=url_match.group(1) if url_match else "NONE"

    return caption,article_url


# ---------------------------------------------------
# QUOTE CARD
# ---------------------------------------------------

def create_quote_card(text):

    W,H=1200,630

    img=Image.new("RGB",(W,H),(20,20,20))
    draw=ImageDraw.Draw(img)

    try:
        font=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",64)
    except:
        font=ImageFont.load_default()

    wrapped=textwrap.fill(text,20)

    draw.text((80,200),wrapped,font=font,fill=(255,255,255))

    buf=BytesIO()

    img.save(buf,format="JPEG")

    return buf.getvalue()


# ---------------------------------------------------
# IMAGE SELECTOR
# ---------------------------------------------------

def get_image(article_url,headline):

    img=fetch_article_image(article_url)

    if img:
        return img

    return create_quote_card(headline)


# ---------------------------------------------------
# FACEBOOK POST
# ---------------------------------------------------

def post_to_facebook(text,image_bytes):

    url=f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"

    files={"source":("image.jpg",BytesIO(image_bytes),"image/jpeg")}

    data={
        "message":text,
        "access_token":FB_PAGE_TOKEN
    }

    r=requests.post(url,files=files,data=data)

    print(r.json())


# ---------------------------------------------------
# MAIN
# ---------------------------------------------------

def main():

    articles=scrape_articles()

    caption,article_url=generate_post(articles)

    headline=caption.split(".")[0]

    image=get_image(article_url,headline)

    post_to_facebook(caption,image)


if __name__=="__main__":
    main()
