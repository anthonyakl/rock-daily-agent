"""
Rock Daily - Automatic Facebook Post Agent v14
Improvements:
- Gemini retry if response malformed
- Clean article titles before fallback
- Better fallback captions
- Prevent messy metadata text
"""

import os, json, re, requests, random
from datetime import datetime
from io import BytesIO
from bs4 import BeautifulSoup
from PIL import Image


GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID     = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN  = os.environ["FB_PAGE_TOKEN"]
FB_PAGE_ID_DEADIKACE = os.environ["FB_PAGE_ID_DEADIKACE"]
FB_PAGE_TOKEN_DEADIKACE = os.environ["FB_PAGE_TOKEN_DEADIKACE"]
TARGET_PAGE = os.environ.get("TARGET_PAGE","A")


GEMINI_URL = (
"https://generativelanguage.googleapis.com/v1beta/models/"
"gemini-2.5-flash:generateContent?key=" + GEMINI_API_KEY
)


SCRAPE_HEADERS={
"User-Agent":"Mozilla/5.0",
"Accept-Language":"en-US,en;q=0.9"
}


SOURCES=[
("Loudwire","https://loudwire.com/category/news/"),
("RollingStone","https://www.rollingstone.com/music/music-news/"),
("LouderSound","https://www.loudersound.com/classic-rock"),
("UltimateClassicRock","https://ultimateclassicrock.com/category/news/")
]


DATA_FILE_A="posted_articles_A.json"
DATA_FILE_DEADIKACE="posted_articles_DEADIKACE.json"


# ------------------------------------------------
# TITLE CLEANING
# ------------------------------------------------

def clean_title(title):

    title=re.sub(r"By\s+[A-Za-z\s]+published.*","",title,flags=re.I)
    title=re.sub(r"\d{1,2}\s+[A-Za-z]+\s+\d{2,4}","",title)

    # fix merged words
    title=re.sub(r"([a-z])([A-Z])", r"\1 \2", title)

    title=re.sub(r"\s+"," ",title)

    return title.strip()


# ------------------------------------------------
# POST HISTORY
# ------------------------------------------------

def load_posted(target_page):

    filename = DATA_FILE_A if target_page=="A" else DATA_FILE_DEADIKACE

    if not os.path.exists(filename):
        return set()

    with open(filename,"r") as f:
        return set(json.load(f))


def save_posted(posted,target_page):

    filename = DATA_FILE_A if target_page=="A" else DATA_FILE_DEADIKACE

    with open(filename,"w") as f:
        json.dump(list(posted),f)


# ------------------------------------------------
# SCRAPER
# ------------------------------------------------

def scrape_articles():

    articles=[]

    for name,url in SOURCES:

        try:

            r=requests.get(url,headers=SCRAPE_HEADERS,timeout=15)

            soup=BeautifulSoup(r.text,"html.parser")

            for a in soup.select("h2 a, h3 a, article a")[:30]:

                title=a.get_text(strip=True)

                link=a.get("href","")

                if len(title)<20 or not link.startswith("http"):
                    continue

                title=clean_title(title)

                articles.append({
                    "title":title,
                    "url":link,
                    "source":name
                })

        except Exception as e:
            print("scrape error",name,e)

    return articles


# ------------------------------------------------
# STORY SCORING
# ------------------------------------------------

KEYWORDS={
"death":5,"died":5,"dead":5,
"reunion":4,"tour":4,"new album":4,
"announces":2
}


def score_story(title):

    score=0

    t=title.lower()

    for k,v in KEYWORDS.items():

        if k in t:
            score+=v

    score+=len(title)/100

    return score


def rank_articles(articles):

    for a in articles:
        a["score"]=score_story(a["title"])

    articles.sort(key=lambda x:x["score"],reverse=True)

    return articles[:20]


# ------------------------------------------------
# GEMINI
# ------------------------------------------------

SYSTEM_PROMPT="""
Write a short engaging Facebook post for a rock news page.

Rules:
- Hook must explain the story immediately
- 2 short sentences max
- End with a fan question
- No hashtags
- No URLs
"""


def fallback_caption(article):

    title=article["title"]

    caption=f"""{title}.

Rock fans have been talking about this story today.

What do you think about it?"""

    return caption


def generate_caption(articles,posted):

    fresh=[a for a in articles if a["url"] not in posted]

    if not fresh:
        fresh=articles

    fresh.sort(key=lambda x:x["score"],reverse=True)

    chosen=fresh[0]

    headlines="\n".join(f"{a['title']} | {a['url']}" for a in fresh[:20])

    prompt=f"""
Pick ONE rock news story.

Headlines:
{headlines}

Return format:

POST:
text

ARTICLE_URL:
url
"""

    payload={
    "system_instruction":{"parts":[{"text":SYSTEM_PROMPT}]},
    "contents":[{"parts":[{"text":prompt}]}]
    }


    # retry logic
    for attempt in range(2):

        try:

            r=requests.post(
            GEMINI_URL,
            headers={"Content-Type":"application/json"},
            data=json.dumps(payload),
            timeout=60
            )

            data=r.json()

            if "candidates" not in data:
                print("Gemini bad response",data)
                continue

            raw="".join(
            p.get("text","")
            for p in data["candidates"][0]["content"]["parts"]
            )

            post=re.search(r"POST:\s*(.*?)(?:ARTICLE_URL:|$)",raw,re.S)

            caption=post.group(1).strip()

            url=re.search(r"ARTICLE_URL:\s*(\S+)",raw)

            article_url=url.group(1)

            return caption,article_url

        except Exception as e:

            print("Gemini error",e)


    # fallback
    return fallback_caption(chosen),chosen["url"]


# ------------------------------------------------
# IMAGE FETCH
# ------------------------------------------------

def download_image(url):

    try:

        r=requests.get(url,headers=SCRAPE_HEADERS,timeout=15)

        if r.status_code!=200 or len(r.content)<12000:
            return None

        Image.open(BytesIO(r.content)).verify()

        return r.content

    except:
        return None


def fetch_image(article_url):

    try:

        r=requests.get(article_url,headers=SCRAPE_HEADERS,timeout=15)

        soup=BeautifulSoup(r.text,"html.parser")

        for tag in [
        soup.find("meta",property="og:image"),
        soup.find("meta",property="og:image:secure_url"),
        soup.find("meta",attrs={"name":"twitter:image"})
        ]:

            if tag and tag.get("content"):

                img=download_image(tag["content"])

                if img:
                    return img

    except:
        pass

    return None


# ------------------------------------------------
# FACEBOOK
# ------------------------------------------------

def post_to_facebook(text,image):

    page_id = FB_PAGE_ID if TARGET_PAGE=="A" else FB_PAGE_ID_DEADIKACE
    token   = FB_PAGE_TOKEN if TARGET_PAGE=="A" else FB_PAGE_TOKEN_DEADIKACE

    url=f"https://graph.facebook.com/v19.0/{page_id}/photos"

    files={"source":("image.jpg",BytesIO(image),"image/jpeg")}

    data={"message":text,"access_token":token}

    r=requests.post(url,files=files,data=data)

    res=r.json()

    return res.get("post_id") or res.get("id")


def comment(post_id,message):

    token = FB_PAGE_TOKEN if TARGET_PAGE=="A" else FB_PAGE_TOKEN_DEADIKACE

    url=f"https://graph.facebook.com/v19.0/{post_id}/comments"

    data={"message":message,"access_token":token}

    requests.post(url,data=data)


# ------------------------------------------------
# MAIN
# ------------------------------------------------

def main():

    posted=load_posted(TARGET_PAGE)

    articles=scrape_articles()

    articles=rank_articles(articles)

    caption,article_url=generate_caption(articles,posted)

    image=fetch_image(article_url)

    if not image:

        img=Image.new("RGB",(1200,630),(15,15,15))

        buf=BytesIO()

        img.save(buf,format="JPEG")

        image=buf.getvalue()

    post_id=post_to_facebook(caption,image)

    comment(post_id,"Subscribe to our page for more Rock Music News. 🎸")

    if article_url:

        posted.add(article_url)

        save_posted(posted,TARGET_PAGE)


if __name__=="__main__":
    main()
