"""
Rock Daily - Automatic Facebook Post Agent v12

Improvements
- Prioritizes legendary classic rock artists
- Rotates stories instead of repeating same one
- Robust image detection
- Only one comment: "Subscribe to our page..."
"""

import os, json, re, requests
from datetime import datetime
from io import BytesIO
from bs4 import BeautifulSoup
from PIL import Image

GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN = os.environ["FB_PAGE_TOKEN"]
FB_PAGE_ID_DEADIKACE = os.environ["FB_PAGE_ID_DEADIKACE"]
FB_PAGE_TOKEN_DEADIKACE = os.environ["FB_PAGE_TOKEN_DEADIKACE"]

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
    ("Blabbermouth","https://blabbermouth.net/news"),
    ("NME","https://www.nme.com/news/music"),
    ("LouderSound","https://www.loudersound.com/classic-rock")
]

DATA_FILE="posted_articles.json"

# ------------------------------------------------
# LEGENDARY ARTIST BOOST
# ------------------------------------------------

LEGENDARY_ARTISTS=[
    "led zeppelin","pink floyd","eric clapton","mark knopfler",
    "neil young","john mayer","jimmy page","robert plant",
    "david gilmour","roger waters","keith richards","mick jagger",
    "the rolling stones","paul mccartney","bob dylan",
    "bruce springsteen","ac/dc","metallica","ozzy osbourne",
    "black sabbath","deep purple","dire straits","the who",
    "fleetwood mac","eagles","aerosmith",
    "jimi hendrix","cream","the doors","janis joplin",
    "creedence clearwater revival","lynyrd skynyrd","santana",
    "the allman brothers band","bb king","muddy waters",
    "buddy guy","albert king","stevie ray vaughan",
    "john lee hooker","bo diddley","chuck berry",
    "little richard","elvis presley","van halen",
    "guns n' roses","bon jovi","iron maiden",
    "judas priest","motorhead","rush",
    "yes","genesis","king crimson",
    "thin lizzy","gary moore","joe bonamassa",
    "jeff beck","peter green","tina turner",
    "the kinks","the animals","grateful dead",
    "steely dan","zz top"
]

# ------------------------------------------------
# DUPLICATE PROTECTION
# ------------------------------------------------

def load_posted():
    if not os.path.exists(DATA_FILE):
        return set()
    with open(DATA_FILE,"r") as f:
        return set(json.load(f))

def save_posted(posted):
    with open(DATA_FILE,"w") as f:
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
    for artist in LEGENDARY_ARTISTS:
        if artist in t:
            score+=8
    score+=len(title)/100
    return score

def rank_articles(articles):
    for a in articles:
        a["score"]=score_story(a["title"])
    articles.sort(key=lambda x:x["score"],reverse=True)
    return articles[:10]

# ------------------------------------------------
# GEMINI
# ------------------------------------------------

SYSTEM_PROMPT="""
Write an engaging Facebook post for a rock news page.

Rules:
- First line must clearly state the artist and the news
- 2–3 sentences of context
- End with a question to fans
- Max 150 words
- No URLs
- No hashtags
- Emojis allowed: 🎸 🤘 🔥
"""

def generate_caption(articles,posted):
    fresh=[a for a in articles if a["url"] not in posted]
    if not fresh:
        fresh=articles
    candidates=fresh[:5]
    headlines="\n".join(
        f"{a['title']} | {a['url']}" for a in candidates
    )
    prompt=f"""
Today is {datetime.now().strftime("%A %d %B %Y")}

Pick ONE interesting rock story from these headlines.
Avoid repeating the same story every day.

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
    post=re.search(r"POST:\s*(.*?)(?:ARTICLE_URL:|$)",raw,re.S)
    caption=post.group(1).strip()
    url=re.search(r"ARTICLE_URL:\s*(\S+)",raw)
    article_url=url.group(1) if url else None
    caption=clean_caption(caption)
    return caption,article_url

# ------------------------------------------------
# CAPTION CLEANING
# ------------------------------------------------

def clean_caption(text):
    text=re.sub(r"<caption>","",text,flags=re.I)
    text=re.sub(r"ARTICLE_URL:.*","",text,flags=re.I)
    text=re.sub(r"https?://\S+","",text)
    words=text.split()
    if len(words)>150:
        text=" ".join(words[:150])
    if "?" not in text[-60:]:
        text+="\n\nWhat do you think?"
    return text.strip()

# ------------------------------------------------
# IMAGE FETCH
# ------------------------------------------------

def download_image(url):
    try:
        r=requests.get(url,headers=SCRAPE_HEADERS,timeout=15)
        if r.status_code!=200:
            return None
        if len(r.content)<12000:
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
        for img in soup.find_all("img"):
            src=(
                img.get("src")
                or img.get("data-src")
                or img.get("data-lazy-src")
                or ""
            )
            if src and not src.endswith(".svg"):
                image=download_image(src)
                if image:
                    return image
    except:
        pass
    return None

# ------------------------------------------------
# FACEBOOK
# ------------------------------------------------

def post_to_facebook(text, image, page_id=FB_PAGE_ID, page_token=FB_PAGE_TOKEN):
    url=f"https://graph.facebook.com/v19.0/{page_id}/photos"
    files={
        "source":("image.jpg",BytesIO(image),"image/jpeg")
    }
    data={
        "message":text,
        "access_token":page_token
    }
    r=requests.post(url,files=files,data=data)
    res=r.json()
    return res.get("post_id") or res.get("id")

def comment(post_id, message, page_token=FB_PAGE_TOKEN):
    url=f"https://graph.facebook.com/v19.0/{post_id}/comments"
    data={
        "message":message,
        "access_token":page_token
    }
    requests.post(url,data=data)

# ------------------------------------------------
# MAIN
# ------------------------------------------------

def main(target_page="A"):
    posted=load_posted()
    articles=scrape_articles()
    articles=rank_articles(articles)
    caption,article_url=generate_caption(articles,posted)
    image=fetch_image(article_url)
    if not image:
        img=Image.new("RGB",(1200,630),(15,15,15))
        buf=BytesIO()
        img.save(buf,format="JPEG")
        image=buf.getvalue()

    # Determine which page to post to
    if target_page=="A":
        page_id = FB_PAGE_ID
        page_token = FB_PAGE_TOKEN
    elif target_page=="DEADIKACE":
        page_id = FB_PAGE_ID_DEADIKACE
        page_token = FB_PAGE_TOKEN_DEADIKACE
    else:
        page_id = FB_PAGE_ID
        page_token = FB_PAGE_TOKEN

    post_id=post_to_facebook(caption,image,page_id,page_token)
    comment(post_id,"Subscribe to our page for more Rock Music News. 🎸", page_token)

    if article_url:
        posted.add(article_url)
        save_posted(posted)

# ------------------------------------------------
# ENTRY POINT
# ------------------------------------------------

if __name__=="__main__":
    import os
    target_page = os.environ.get("TARGET_PAGE", "A")  # read workflow input
    main(target_page)
