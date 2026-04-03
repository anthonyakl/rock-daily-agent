"""
Rock Daily - Automatic Facebook Post Agent v14
- Scrapes Loudwire + Rolling Stone for current rock news + article images
- Gemini 2.5 Flash for post generation
- April Fools filter, 150-word cap, clean headlines
- Uses real article hero images, fallback to quote card only if needed
- Hashtags at the end (after empty line)
- Comment starts with question + "Subscribe for more rock news."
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

# ── Secrets ────────────────────────────────────────────────────────────────
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID     = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN  = os.environ["FB_PAGE_TOKEN"]

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent?key=" + GEMINI_API_KEY
)

# ── Post rotation ───────────────────────────────────────────────────────────
CATEGORIES = [
    "latest_news",
    "community_question",
    "latest_news",
    "birthday_or_death",
    "album_or_tour",
    "community_question",
    "in_memoriam",
]

SYSTEM_INSTRUCTION = """\
You manage a rock music Facebook page. Write like a passionate, knowledgeable rock fan.
Never write vague hype. Be specific: name the artist, album, year, fact.

Max 150 words for POST. End on a complete sentence.
40-70 words for community questions.
End every post with a direct question to fans.
No hashtags, no URLs, no other platform mentions.
English only. 1-3 emojis max (🎸 🤘 🔥 only).
Never use April 1 articles.
Output EXACTLY this format:

POST:
<Facebook post>

HEADLINE:
<4-7 word headline>

ARTIST:
<main artist/band name or NONE>

ARTICLE_URL:
<exact article URL or NONE>
"""

SCRAPE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

APRIL_FOOLS_WORDS = ["april fool", "april 1", "joke", "prank", "fake news",
                     "satire", "parody", "hoax", "not real", "breaking: just kidding"]

def is_april_fools(text: str) -> bool:
    tl = text.lower()
    return any(w in tl for w in APRIL_FOOLS_WORDS)

# ── Scraping ───────────────────────────────────────────────────────────────
def scrape_articles() -> list:
    if not BS4_AVAILABLE: return []

    sources = [
        {"name":"Loudwire","url":"https://loudwire.com/category/news/","selector":"article a, .article-title a, h2 a, h3 a","base":"https://loudwire.com"},
        {"name":"Rolling Stone","url":"https://www.rollingstone.com/music/music-news/","selector":"h2 a, h3 a, .c-card__title a, article a","base":"https://www.rollingstone.com"},
    ]

    articles = []
    today = datetime.now()
    near_april = today.month==4 and today.day<=3

    for src in sources:
        try:
            r = requests.get(src["url"], headers=SCRAPE_HEADERS, timeout=12)
            if r.status_code != 200: continue
            soup = BeautifulSoup(r.text, "html.parser")
            seen_urls = set()
            for a in soup.select(src["selector"])[:30]:
                title = a.get_text(strip=True)
                href  = a.get("href","")
                if not title or len(title)<20 or not href: continue
                if not href.startswith("http"): href = src["base"] + href
                if href in seen_urls: continue
                seen_urls.add(href)
                if near_april and is_april_fools(title): continue
                articles.append({"title":title,"url":href,"source":src["name"]})
        except Exception: continue
    return articles[:25]

# ── Fetch article hero image ───────────────────────────────────────────────
def download_image(url:str)->bytes:
    try:
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=12)
        if r.status_code==200 and len(r.content)>15000:
            buf = BytesIO(r.content)
            Image.open(buf).verify()
            return r.content
    except Exception: pass
    return None

def fetch_article_image(url:str)->bytes:
    if not url or url=="NONE" or not BS4_AVAILABLE: return None
    try:
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=12)
        if r.status_code!=200: return None
        soup = BeautifulSoup(r.text,"html.parser")
        for tag in ["og:image","twitter:image"]:
            meta = soup.find("meta",property=tag) or soup.find("meta",attrs={"name":tag})
            if meta and meta.get("content"):
                img = download_image(meta["content"])
                if img: return img
        for img in soup.select("article img, .entry-content img, .article-body img"):
            src = img.get("src") or img.get("data-src","")
            if src and not src.lower().endswith(".svg") and "logo" not in src.lower():
                img_bytes = download_image(src)
                if img_bytes: return img_bytes
    except Exception: pass
    return None

# ── Quote card fallback ─────────────────────────────────────────────────────
def create_quote_card(headline:str)->bytes:
    W,H = 1200,630
    img = Image.new("RGB",(W,H),(10,10,10))
    draw = ImageDraw.Draw(img)
    for i in range(0,W+H,18): draw.line([(i,0),(0,i)],fill=(18,18,18),width=1)
    draw.rectangle([(0,0),(10,H)],fill=(200,0,0))
    try:
        font_xl = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",68)
    except: font_xl = ImageFont.load_default()
    wrapped = textwrap.fill(headline, width=22)
    lines = wrapped.split("\n")
    line_h = 82
    y_start = (H-len(lines)*line_h)//2-40
    for i,line in enumerate(lines): draw.text((70,y_start+i*line_h),line,font=font_xl,fill=(255,255,255))
    buf=BytesIO(); img.save(buf,format="JPEG",quality=93); return buf.getvalue()

# ── Gemini call ────────────────────────────────────────────────────────────
def build_prompt(category:str, articles:list)->str:
    today_str = datetime.now().strftime("%A, %d %B %Y")
    base = f"Today is {today_str}.\n\n"
    if category in ("latest_news","album_or_tour"):
        headlines = "\n".join(f"- [{a['source']}] {a['title']} | URL: {a['url']}" for a in articles) if articles else "(no articles scraped — use your own knowledge)"
        task = (
            "Pick ONE story from the headlines below that is the most interesting and recent.\n"
            f"{headlines}\nWrite a complete Facebook post (max 150 words) about the chosen story.\n"
            "Skip anything April Fools or older than 7 days.\nReturn POST, HEADLINE, ARTIST, ARTICLE_URL."
        )
        return base + task
    elif category=="community_question":
        return base+"Write a rock fan debate question (40-70 words). Set ARTICLE_URL: NONE"
    elif category=="birthday_or_death":
        return base+"Write a musician birthday/death post (max 150 words). Set ARTICLE_URL: NONE"
    elif category=="in_memoriam":
        return base+"Write an 'on this day in rock history' post (max 150 words). Set ARTICLE_URL: NONE"
    return base

def enforce_word_limit(text:str,limit:int=150)->str:
    words=text.split()
    if len(words)<=limit: return text
    truncated=" ".join(words[:limit])
    for p in [".","!","?"]:
        last = truncated.rfind(p)
        if last>len(truncated)//2: return truncated[:last+1]
    return truncated

def clean_headline(h:str)->str:
    return re.sub(r"[,.:;!?]+$","",h.strip())

def generate_post(category:str,articles:list)->tuple:
    prompt = build_prompt(category,articles)
    payload={"system_instruction":{"parts":[{"text":SYSTEM_INSTRUCTION}]},"contents":[{"parts":[{"text":prompt}]}],"generationConfig":{"maxOutputTokens":900,"temperature":0.8}}
    r = requests.post(GEMINI_URL, headers={"Content-Type":"application/json"}, data=json.dumps(payload), timeout=60)
    r.raise_for_status()
    data=r.json()
    try: raw="".join(p.get("text","") for p in data["candidates"][0]["content"]["parts"]).strip()
    except: raise ValueError(f"Bad Gemini response: {data}")
    # Parse sections
    post_m = re.search(r"POST:\s*(.*?)(?=\n\s*HEADLINE:|\n\s*ARTIST:|\n\s*ARTICLE_URL:|$)",raw,re.DOTALL|re.IGNORECASE)
    head_m = re.search(r"HEADLINE:\s*(.*?)(?=\n\s*ARTIST:|\n\s*ARTICLE_URL:|$)",raw,re.DOTALL|re.IGNORECASE)
    art_m  = re.search(r"ARTIST:\s*(.*?)(?=\n\s*ARTICLE_URL:|$)",raw,re.DOTALL|re.IGNORECASE)
    url_m  = re.search(r"ARTICLE_URL:\s*(.+)",raw,re.IGNORECASE)
    post_text   = post_m.group(1).strip() if post_m else ""
    headline    = head_m.group(1).strip() if head_m else ""
    artist      = art_m.group(1).strip()  if art_m  else "NONE"
    article_url = url_m.group(1).strip()  if url_m  else "NONE"
    if not post_text: post_text=re.sub(r"^POST:\s*","",raw.split("HEADLINE:")[0],flags=re.IGNORECASE).strip()
    post_text=enforce_word_limit(post_text,150)
    headline=clean_headline(headline)
    return post_text,headline,artist,article_url

# ── Image selector ─────────────────────────────────────────────────────────
def get_image(article_url:str,headline:str)->bytes:
    if article_url!="NONE":
        img = fetch_article_image(article_url)
        if img: return img
    return create_quote_card(headline)

# ── Facebook ───────────────────────────────────────────────────────────────
def post_to_facebook(text:str,image_bytes:bytes)->str:
    url=f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"
    files={"source":("image.jpg",BytesIO(image_bytes),"image/jpeg")}
    data={"message":text,"access_token":FB_PAGE_TOKEN}
    r=requests.post(url,files=files,data=data,timeout=30)
    res=r.json()
    if "id" in res: return res["id"]
    raise RuntimeError(f"Facebook failed: {res.get('error',{}).get('message',str(res))}")

# ── Main ───────────────────────────────────────────────────────────────────
def main():
    print(f"[agent] Starting — {datetime.now().strftime('%Y-%m-%d %H:%M UTC')}")
    day_of_year = datetime.now().timetuple().tm_yday
    category = CATEGORIES[day_of_year % len(CATEGORIES)]
    print(f"[agent] Category: {category}")
    articles=[]
    if category in ("latest_news","album_or_tour"): articles=scrape_articles()
    post_text,headline,artist,article_url=generate_post(category,articles)
    hashtags="\n\n#RockNews #MusicIndustry #RockDaily"
    post_text = post_text.rstrip(". ") + "." + hashtags
    comment_text = f"What do you think about this?\nSubscribe for more rock news."
    image_bytes = get_image(article_url,headline)
    fb_id = post_to_facebook(post_text,image_bytes)
    print(f"[facebook] Posted! ID: {fb_id}")
    print(f"[facebook] Comment: {comment_text}")

if __name__=="__main__":
    main()
