"""
Rock Daily - Facebook Agent v9.1 (STABLE DEBUG VERSION)
"""

import os, json, re, requests, textwrap
from datetime import datetime
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont
from bs4 import BeautifulSoup


GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID     = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN  = os.environ["FB_PAGE_TOKEN"]

GEMINI_URL = (
"https://generativelanguage.googleapis.com/v1beta/models/"
"gemini-2.5-flash:generateContent?key=" + GEMINI_API_KEY
)

SCRAPE_HEADERS = {
"User-Agent":"Mozilla/5.0"
}


# ---------------------------------------------------
# SCRAPE ARTICLES
# ---------------------------------------------------

def scrape_articles():

    sources = [
        "https://loudwire.com/category/news/",
        "https://www.rollingstone.com/music/music-news/"
    ]

    articles=[]

    for url in sources:

        print(f"[scraper] fetching {url}")

        try:

            r=requests.get(url,headers=SCRAPE_HEADERS,timeout=15)

            soup=BeautifulSoup(r.text,"html.parser")

            for a in soup.select("h2 a, h3 a, article a")[:20]:

                title=a.get_text(strip=True)
                link=a.get("href","")

                if len(title)<20:
                    continue

                if not link.startswith("http"):
                    continue

                articles.append((title,link))

        except Exception as e:

            print("[scraper error]",e)

    print("[scraper] total articles:",len(articles))

    return articles[:15]


# ---------------------------------------------------
# GEMINI
# ---------------------------------------------------

def generate_caption(articles):

    headlines="\n".join(
        f"{t} | {u}" for t,u in articles
    )

    prompt=f"""
Choose ONE interesting rock news story.

{headlines}

Return format:

POST:
<caption>

ARTICLE_URL:
<link>
"""

    payload={
        "contents":[{"parts":[{"text":prompt}]}]
    }

    print("[gemini] requesting caption")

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

    print("[gemini raw]\n",raw)

    post=re.search(r"POST:\s*(.*)",raw,re.S)

    caption = post.group(1).strip() if post else raw

    caption=re.sub(r"https?://\S+","",caption)

    url_match=re.search(r"ARTICLE_URL:\s*(\S+)",raw)

    article_url=url_match.group(1) if url_match else None

    if "?" not in caption[-50:]:
        caption+="\n\nWhat do you think?"

    caption+="\n\nFollow @rockmusicworld.2 for more rock news."

    print("[caption]",caption[:200])

    return caption,article_url


# ---------------------------------------------------
# IMAGE
# ---------------------------------------------------

def fetch_image(article_url):

    print("[image] fetching article image")

    try:

        r=requests.get(article_url,headers=SCRAPE_HEADERS)

        soup=BeautifulSoup(r.text,"html.parser")

        og=soup.find("meta",property="og:image")

        if og:

            img_url=og["content"]

            print("[image] found",img_url)

            r=requests.get(img_url)

            return r.content

    except Exception as e:

        print("[image error]",e)

    return create_fallback_image()


# ---------------------------------------------------
# FALLBACK IMAGE
# ---------------------------------------------------

def create_fallback_image():

    print("[image] using fallback")

    W,H=1200,630

    img=Image.new("RGB",(W,H),(20,20,20))

    draw=ImageDraw.Draw(img)

    try:
        font=ImageFont.truetype(
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",60)
    except:
        font=ImageFont.load_default()

    draw.text((80,250),"Rock Daily",font=font,fill=(255,255,255))

    buf=BytesIO()

    img.save(buf,format="JPEG")

    return buf.getvalue()


# ---------------------------------------------------
# FACEBOOK
# ---------------------------------------------------

def post_to_facebook(text,image):

    print("[facebook] posting")

    url=f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"

    files={"source":("image.jpg",BytesIO(image),"image/jpeg")}

    data={
        "message":text,
        "access_token":FB_PAGE_TOKEN
    }

    r=requests.post(url,files=files,data=data)

    print("[facebook response]",r.text)


# ---------------------------------------------------
# MAIN
# ---------------------------------------------------

def main():

    print("\n=== ROCK BOT START ===")

    articles=scrape_articles()

    caption,article_url=generate_caption(articles)

    image=fetch_image(article_url)

    post_to_facebook(caption,image)

    print("=== DONE ===")


if __name__=="__main__":
    main()
