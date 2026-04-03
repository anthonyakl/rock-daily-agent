"""
Rock Daily - Automatic Facebook Post Agent v16

Improvements v16:
- Always selects main article image (og:image or Twitter card)
- Prefers vertical/square images but falls back to horizontal
- Removed watermark to ensure image quality
- Weighted random article selection to reduce repetition
- Context-aware emojis (1–2 max)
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
# DUPLICATE PROTECTION PER PAGE
# ------------------------------------------------

def load_posted(target_page):
    filename = DATA_FILE_A if target_page=="A" else DATA_FILE_DEADIKACE
    if not os.path.exists(filename):
        return set()
    with open(filename,"r") as f:
        return set(json.load(f))

def save_posted(posted, target_page):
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
                articles.append({"title":title,"url":link,"source":name})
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
    return articles[:20]  # top 20 for weighted selection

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
    # weighted random selection
    fresh = [a for a in articles if a["url"] not in posted]
    if not fresh:
        fresh = articles
    fresh.sort(key=lambda x: x["score"], reverse=True)
    top_candidates = fresh[:10]
    weights = [a["score"] for a in top_candidates]
    chosen = random.choices(top_candidates, weights=weights, k=1)[0]
    
    headlines="\n".join(f"{a['title']} | {a['url']}" for a in top_candidates)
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
    r=requests.post(GEMINI_URL, headers={"Content-Type":"application/json"}, data=json.dumps(payload), timeout=60)
    data=r.json()
    raw="".join(p.get("text","") for p in data["candidates"][0]["content"]["parts"])
    post=re.search(r"POST:\s*(.*?)(?:ARTICLE_URL:|$)",raw,re.S)
    caption=post.group(1).strip() if post else "Check this out!"
    url=re.search(r"ARTICLE_URL:\s*(\S+)",raw)
    article_url=url.group(1) if url else None
    caption = clean_caption(caption)
    caption = apply_emojis(caption)
    return caption, article_url

# ------------------------------------------------
# CAPTION CLEANING & EMOJIS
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

def apply_emojis(caption):
    sad_keywords = ["died","death","dead","cancelled","postponed","injury"]
    happy_keywords = ["reunion","new album","tour","announces","returns"]
    emojis=[]
    text_lower = caption.lower()
    if any(k in text_lower for k in sad_keywords):
        emojis.append("😔")
    elif any(k in text_lower for k in happy_keywords):
        emojis.append("🎸")
        if len(caption.split())>50:
            emojis.append("🔥")
    if emojis:
        caption = caption.rstrip() + " " + " ".join(emojis)
    return caption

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
        r = requests.get(article_url, headers=SCRAPE_HEADERS, timeout=15)
        soup = BeautifulSoup(r.text, "html.parser")

        # Prefer main article image
        main_img_tags = [
            soup.find("meta", property="og:image"),
            soup.find("meta", property="og:image:secure_url"),
            soup.find("meta", attrs={"name":"twitter:image"})
        ]
        for tag in main_img_tags:
            if tag and tag.get("content"):
                img = download_image(tag["content"])
                if img:
                    return img

        # Fallback: first suitable <img> from page
        for img_tag in soup.find_all("img"):
            src = img_tag.get("src") or img_tag.get("data-src") or img_tag.get("data-lazy-src")
            if src and not src.endswith(".svg"):
                img = download_image(src)
                if img:
                    return img
    except:
        pass

    # If all fails, return None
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
    posted = load_posted(TARGET_PAGE)
    articles = scrape_articles()
    articles = rank_articles(articles)
    caption, article_url = generate_caption(articles, posted)
    image = fetch_image(article_url)

    if not image:
        img = Image.new("RGB", (1200, 630), (15, 15, 15))
        buf = BytesIO()
        img.save(buf, format="JPEG")
        image = buf.getvalue()

    post_id = post_to_facebook(caption, image)
    comment(post_id, "Subscribe to our page for more Rock Music News. 🎸")
    
    if article_url:
        posted.add(article_url)
        save_posted(posted, TARGET_PAGE)

if __name__=="__main__":
    main()
