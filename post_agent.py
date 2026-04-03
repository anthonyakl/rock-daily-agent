"""
Rock Daily - Automatic Facebook Post Agent v10

New features
- Story ranking algorithm
- Loudwire + RollingStone + Blabbermouth + NME scraping
- Duplicate article protection
- Facebook-safe caption cleaning
- Auto comment with article link
- Engagement CTA enforcement
"""

import os, json, re, requests, hashlib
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

SCRAPE_HEADERS = {"User-Agent":"Mozilla/5.0"}

SOURCES = [
("Loudwire","https://loudwire.com/category/news/"),
("RollingStone","https://www.rollingstone.com/music/music-news/"),
("Blabbermouth","https://blabbermouth.net/news"),
("NME","https://www.nme.com/news/music"),
]

DATA_FILE="posted_articles.json"

# -----------------------------------
# DUPLICATE PROTECTION
# -----------------------------------

def load_posted():

    if not os.path.exists(DATA_FILE):
        return set()

    with open(DATA_FILE,"r") as f:
        return set(json.load(f))


def save_posted(posted):

    with open(DATA_FILE,"w") as f:
        json.dump(list(posted),f)


# -----------------------------------
# SCRAPER
# -----------------------------------

def scrape_articles():

    articles=[]

    for name,url in SOURCES:

        try:

            r=requests.get(url,headers=SCRAPE_HEADERS,timeout=15)
            soup=BeautifulSoup(r.text,"html.parser")

            for a in soup.select("h2 a, h3 a, article a")[:30]:

                title=a.get_text(strip=True)
                link=a.get("href","")

                if len(title)<20:
                    continue

                if not link.startswith("http"):
                    continue

                articles.append({
                    "title":title,
                    "url":link,
                    "source":name
                })

        except Exception as e:
            print("scrape error",name,e)

    return articles


# -----------------------------------
# STORY SCORING
# -----------------------------------

KEYWORDS = {
"death":5,
"died":5,
"dead":5,
"charged":4,
"arrested":4,
"lawsuit":4,
"reunion":3,
"tour":3,
"new album":3,
"announces":2,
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

    return articles[:10]


# -----------------------------------
# GEMINI
# -----------------------------------

SYSTEM_PROMPT="""
Write an engaging rock music Facebook caption.

Rules
- Max 150 words
- No URLs
- End with a question
- Friendly rock fan tone
"""


def generate_caption(articles):

    headlines="\n".join(
    f"{a['title']} | {a['url']}" for a in articles
    )

    prompt=f"""
Pick the most interesting story from these headlines.

{headlines}

Return:

POST:
<caption>

ARTICLE_URL:
<link>
"""

    payload={
    "system_instruction":{"parts":[{"text":SYSTEM_PROMPT}]},
    "contents":[{"parts":[{"text":prompt}]}]
    }

    r=requests.post(GEMINI_URL,
        headers={"Content-Type":"application/json"},
        data=json.dumps(payload)
    )

    data=r.json()

    raw="".join(
    p.get("text","")
    for p in data["candidates"][0]["content"]["parts"]
    )

    post=re.search(r"POST:\s*(.*)",raw,re.S)

    caption=post.group(1).strip()

    url=re.search(r"ARTICLE_URL:\s*(\S+)",raw)

    article_url=url.group(1) if url else None

    caption=clean_caption(caption)

    return caption,article_url


# -----------------------------------
# CAPTION CLEANING
# -----------------------------------

def clean_caption(text):

    text=re.sub(r"https?://\S+","",text)

    text=re.sub(r"(charged with attempted murder)","facing serious criminal allegations",text,flags=re.I)

    text=text.strip()

    if "?" not in text[-50:]:
        text+="\n\nWhat do you think about this news?"

    text+="\n\nFollow @rockmusicworld.2 for more rock news."

    return text


# -----------------------------------
# IMAGE
# -----------------------------------

def fetch_image(article_url):

    try:

        r=requests.get(article_url,headers=SCRAPE_HEADERS)
        soup=BeautifulSoup(r.text,"html.parser")

        og=soup.find("meta",property="og:image")

        if og:
            img=og["content"]

            r=requests.get(img)

            return r.content

    except:
        pass

    return None


# -----------------------------------
# FACEBOOK
# -----------------------------------

def post_to_facebook(text,image):

    url=f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"

    files={"source":("img.jpg",BytesIO(image),"image/jpeg")}

    data={
    "message":text,
    "access_token":FB_PAGE_TOKEN
    }

    r=requests.post(url,files=files,data=data)

    res=r.json()

    return res.get("post_id") or res.get("id")


def comment_link(post_id,link):

    url=f"https://graph.facebook.com/v19.0/{post_id}/comments"

    data={
    "message":f"Full story:\n{link}",
    "access_token":FB_PAGE_TOKEN
    }

    requests.post(url,data=data)


# -----------------------------------
# MAIN
# -----------------------------------

def main():

    posted=load_posted()

    articles=scrape_articles()

    articles=rank_articles(articles)

    caption,article_url=generate_caption(articles)

    if article_url in posted:
        print("duplicate story")
        return

    image=fetch_image(article_url)

    post_id=post_to_facebook(caption,image)

    comment_link(post_id,article_url)

    posted.add(article_url)

    save_posted(posted)


if __name__=="__main__":
    main()
