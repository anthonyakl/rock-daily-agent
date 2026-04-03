"""
Rock Daily - Automatic Facebook Post Agent v5
- Gemini 2.5 Flash (free tier) for content generation with Google Search
- Image hierarchy: Wikimedia → Last.fm → MusicBrainz → Styled quote card
- Scrapes classicbands.com for "today in rock history" facts
- Posts to Facebook with image attached
- Runs daily via GitHub Actions at 6pm Paris time
"""

import os
import json
import re
import requests
import textwrap
from datetime import datetime
from io import BytesIO

try:
    from PIL import Image, ImageDraw, ImageFont
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

try:
    from bs4 import BeautifulSoup
    BS4_AVAILABLE = True
except ImportError:
    BS4_AVAILABLE = False

# ── Config ──────────────────────────────────────────────────────────────
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID     = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN  = os.environ["FB_PAGE_TOKEN"]
LASTFM_API_KEY = os.environ.get("LASTFM_API_KEY", "")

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

# ── System instruction ────────────────────────────────────────────────────
SYSTEM_INSTRUCTION = """You are a passionate social media manager for a rock music Facebook page
with a large community of hardcore rock fans spanning all generations.
Write posts that feel authentic, knowledgeable, and fan-to-fan — never corporate or generic.

Music focus:
- Classic rock (60s–90s) primary, modern rock secondary
- Legendary artists and iconic moments
- Tone: passionate, knowledgeable, clear
- 30-200 words per post
- Include 1-3 emojis only if natural
- No hashtags, URLs, or other platform mentions
- Only verified facts

Additional rules:
- Provide a short 3-7 word highlight for quote card, prefixed with QUOTE:
- Avoid vague hype or incomplete sentences
- Always anchor excitement in real events or facts
"""

# ── Category prompts ──────────────────────────────────────────────────────
CATEGORY_PROMPTS = {
    "latest_news": """Find a REAL rock news story from the past 48h.
Focus on classic rock legends. Write an engaging post mentioning the artist, the news,
and end with a fan question. Return ARTIST: at the end, plus a 3-7 word highlight prefixed with QUOTE:""",
    "community_question": """Write a punchy fan question under 100 words.
Return ARTIST: NONE and a short 3-7 word highlight prefixed with QUOTE:""",
    "birthday_or_death": """Find a famous rock musician with birthday or death today.
Return ARTIST: at the end and a short 3-7 word highlight prefixed with QUOTE:""",
    "album_or_tour": """Find a recent album/tour announcement in the last 2 weeks.
Return ARTIST: at the end and a short 3-7 word highlight prefixed with QUOTE:""",
    "in_memoriam": """Today is {today}. Find a rock legend death anniversary or interesting history fact.
Return ARTIST: at the end and a short 3-7 word highlight prefixed with QUOTE:""",
}

# ── Fetch rock history ─────────────────────────────────────────────────────
def fetch_rock_history_context() -> str:
    if not BS4_AVAILABLE:
        return ""
    today = datetime.now()
    month_day = today.strftime("%B %d").replace(" 0", " ")
    snippets = []
    urls = ["https://www.classicbands.com/history.html", "https://www.classicbands.com/trivia.html"]
    headers = {"User-Agent": "Mozilla/5.0"}
    for url in urls:
        try:
            r = requests.get(url, headers=headers, timeout=10)
            if r.status_code != 200: continue
            soup = BeautifulSoup(r.text, "html.parser")
            lines = soup.get_text(separator="\n").splitlines()
            for i, line in enumerate(lines):
                if month_day.lower() in line.lower():
                    snippet = " ".join(lines[max(0,i-1):i+3])
                    snippets.append(snippet.strip())
        except Exception:
            continue
    return "\n".join(snippets[:5]) if snippets else ""

# ── Generate post ─────────────────────────────────────────────────────────
def generate_post(category: str) -> tuple:
    today_str = datetime.now().strftime("%A, %d %B %Y")
    prompt = CATEGORY_PROMPTS[category].replace("{today}", today_str)

    if category == "in_memoriam":
        history = fetch_rock_history_context()
        if history:
            prompt += f"\n\nRock history today:\n{history}"

    full_prompt = f"Today is {today_str}\n\n{prompt}\nReturn ONLY the post, ARTIST:, and QUOTE:"

    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
        "contents": [{"parts": [{"text": full_prompt}]}],
        "generationConfig": {"maxOutputTokens": 1200, "temperature": 0.8},
    }

    r = requests.post(GEMINI_URL, headers={"Content-Type": "application/json"},
                      data=json.dumps(payload), timeout=90)
    r.raise_for_status()
    data = r.json()
    candidate = data.get("candidates", [{}])[0]
    content = candidate.get("content", {})
    parts = content.get("parts", [])
    full_text = " ".join(p.get("text","") for p in parts).strip()

    # Extract post, artist, quote safely
    artist_match = re.search(r"ARTIST:\s*(.+)", full_text, re.IGNORECASE)
    quote_match  = re.search(r"QUOTE:\s*(.+)", full_text, re.IGNORECASE)

    artist = artist_match.group(1).strip() if artist_match else "NONE"
    quote_text = quote_match.group(1).strip() if quote_match else None

    # Remove ARTIST and QUOTE lines from post
    post_text = full_text
    if artist_match: post_text = post_text[:artist_match.start()].strip()
    if quote_match: post_text = post_text[:quote_match.start()].strip()

    # Fallback if no quote provided
    if not quote_text:
        quote_text = post_text.split(".")[0].strip()

    return post_text, quote_text, artist

# ── Image fetchers ─────────────────────────────────────────────────────────
def fetch_wikimedia_image(artist: str) -> bytes:
    try:
        params = {"action":"query","format":"json","prop":"pageimages",
                  "piprop":"original","titles":artist,"redirects":1}
        r = requests.get("https://en.wikipedia.org/w/api.php", params=params, timeout=10)
        pages = r.json().get("query",{}).get("pages",{})
        for p in pages.values():
            url = p.get("original",{}).get("source","")
            if url and url.lower().endswith((".jpg",".jpeg",".png")):
                img_r = requests.get(url, timeout=15)
                if img_r.status_code==200: return img_r.content
    except: pass
    return None

def fetch_lastfm_image(artist: str) -> bytes:
    if not LASTFM_API_KEY: return None
    try:
        params = {"method":"artist.getinfo","artist":artist,
                  "api_key":LASTFM_API_KEY,"format":"json"}
        r = requests.get("http://ws.audioscrobbler.com/2.0/", params=params, timeout=10)
        images = r.json().get("artist",{}).get("image",[])
        for img in reversed(images):
            url = img.get("#text","")
            if url and "2a96cbd8b46e442fc41c2b86b821562f" not in url:
                img_r = requests.get(url, timeout=15)
                if img_r.status_code==200: return img_r.content
    except: pass
    return None

def fetch_musicbrainz_image(artist: str) -> bytes:
    try:
        headers={"User-Agent":"RockDailyAgent/1.0"}
        search_url = f"https://musicbrainz.org/ws/2/artist/?query={requests.utils.quote(artist)}&fmt=json&limit=1"
        r = requests.get(search_url, headers=headers, timeout=10)
        artists = r.json().get("artists",[])
        if not artists: return None
        mbid = artists[0].get("id","")
        if not mbid: return None
        fanart_url = f"https://webservice.fanart.tv/v3/music/{mbid}?api_key=nokey"
        r2 = requests.get(fanart_url, headers=headers, timeout=10)
        thumbs = r2.json().get("artistthumb",[])
        if thumbs:
            url = thumbs[0].get("url","")
            if url:
                img_r = requests.get(url, timeout=15)
                if img_r.status_code==200: return img_r.content
    except: pass
    return None

# ── Quote card ───────────────────────────────────────────────────────────
def create_quote_card(quote_text: str, is_community=False) -> bytes:
    width, height = 1200, 630
    img = Image.new("RGB", (width,height), color=(10,10,10))
    draw = ImageDraw.Draw(img)
    for i in range(0,width+height,20):
        draw.line([(i,0),(0,i)], fill=(20,20,20), width=1)
    draw.rectangle([(0,0),(8,height)], fill=(180,0,0))
    first = quote_text.strip()
    if len(first)>100: first=first[:97]+"..."
    try:
        font_large = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",52)
        font_tag   = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",22)
    except:
        font_large=ImageFont.load_default()
        font_tag=font_large
    wrapped = textwrap.fill(first,width=32)
    draw.text((60,120), wrapped, font=font_large, fill=(255,255,255))
    draw.rectangle([(60,height-140),(width-60,height-138)], fill=(180,0,0))
    label = "DROP YOUR ANSWER BELOW" if is_community else "ROCK DAILY"
    draw.text((60,height-110), label, font=font_tag, fill=(180,0,0))
    buf=BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()

# ── Select image ─────────────────────────────────────────────────────────
def get_image(artist: str, quote_text: str, is_community=False) -> bytes:
    if not is_community and artist.upper()!="NONE":
        for f in [fetch_wikimedia_image, fetch_lastfm_image, fetch_musicbrainz_image]:
            img = f(artist)
            if img: return img
        print("[image] No band photo found, using quote card")
    else:
        print("[image] Using quote card")
    return create_quote_card(quote_text, is_community)

# ── Post to Facebook ─────────────────────────────────────────────────────
def post_to_facebook(text:str, image_bytes:bytes)->str:
    url=f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"
    files={"source":("image.jpg", BytesIO(image_bytes),"image/jpeg")}
    data={"message":text,"access_token":FB_PAGE_TOKEN}
    r=requests.post(url,files=files,data=data,timeout=30)
    res=r.json()
    if "id" in res: return res["id"]
    raise RuntimeError(f"Facebook post failed: {res.get('error',{}).get('message',str(res))}")

# ── Main ─────────────────────────────────────────────────────────────────
def main():
    print(f"[agent] Starting — {datetime.now().strftime('%Y-%m-%d %H:%M UTC')}")
    day_of_year = datetime.now().timetuple().tm_yday
    category = CATEGORIES[day_of_year % len(CATEGORIES)]
    print(f"[agent] Category: {category}")
    post_text, quote_text, artist = generate_post(category)
    print("\n── POST PREVIEW ──────────────────────────────")
    print(post_text)
    print(f"── QUOTE: {quote_text}")
    print(f"── ARTIST: {artist}")
    print("───────────────────────────────────────────────\n")
    is_community = category=="community_question"
    img_bytes = get_image(artist, quote_text, is_community)
    post_to_facebook(post_text,img_bytes)
    print("[agent] Done ✓")

if __name__=="__main__":
    main()
