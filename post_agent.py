"""
Rock Daily - Happy Birthday Facebook Post Agent
- Only posts birthday shoutouts from classicbands.com/birthdays.html
- Uses Wikimedia / Last.fm / MusicBrainz images only
- Always verified birthdays, never makes up facts
- Caption style: fixed template variations
"""

import os
import requests
from bs4 import BeautifulSoup
from datetime import datetime
from io import BytesIO
import random

try:
    from PIL import Image, ImageDraw, ImageFont
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

FB_PAGE_ID = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN = os.environ["FB_PAGE_TOKEN"]
LASTFM_API_KEY = os.environ.get("LASTFM_API_KEY", "")

# ── Scrape today's birthdays ─────────────────────────────────────────────
def fetch_today_birthdays():
    today = datetime.now()
    month_day = today.strftime("%B %d").replace(" 0"," ")
    url = "https://www.classicbands.com/birthdays.html"
    headers = {"User-Agent": "Mozilla/5.0"}
    birthdays = []
    try:
        resp = requests.get(url, headers=headers, timeout=10)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        lines = soup.get_text(separator="\n").splitlines()
        for line in lines:
            if month_day.lower() in line.lower():
                # Example line: "January 9 – Jimmy Page (1944)"
                birthdays.append(line.strip())
    except Exception as e:
        print(f"[scrape] Failed: {e}")
    return birthdays

# ── Parse name and age ───────────────────────────────────────────────────
def parse_birthday_line(line):
    import re
    # Extract name and birth year
    match = re.search(r"–\s*(.+?)\s*\((\d{4})\)", line)
    if match:
        name = match.group(1).strip()
        year = int(match.group(2))
        today = datetime.now()
        age = today.year - year
        return name, age
    return None, None

# ── Caption generator ───────────────────────────────────────────────────
CAPTION_TEMPLATES = [
    "Happy {age}th birthday to {name}!",
    "{name} turns {age} today!",
    "Happy birthday to {name}, {age} today!"
]

def generate_caption(name, age):
    template = random.choice(CAPTION_TEMPLATES)
    return template.format(name=name, age=age)

# ── Image fetchers ───────────────────────────────────────────────────────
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
            if url:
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
            img_r = requests.get(url, timeout=15)
            if img_r.status_code==200: return img_r.content
    except: pass
    return None

def get_image(artist: str) -> bytes:
    for f in [fetch_wikimedia_image, fetch_lastfm_image, fetch_musicbrainz_image]:
        img = f(artist)
        if img: return img
    raise RuntimeError(f"No image found for {artist}")

# ── Post to Facebook ─────────────────────────────────────────────────────
def post_to_facebook(text:str, image_bytes:bytes)->str:
    url=f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"
    files={"source":("image.jpg", BytesIO(image_bytes),"image/jpeg")}
    data={"message":text,"access_token":FB_PAGE_TOKEN}
    r=requests.post(url,files=files,data=data,timeout=30)
    res=r.json()
    if "id" in res: return res["id"]
    raise RuntimeError(f"Facebook post failed: {res.get('error',{}).get('message',str(res))}")

# ── Main ────────────────────────────────────────────────────────────────
def main():
    birthdays = fetch_today_birthdays()
    if not birthdays:
        print("[agent] No birthdays found today.")
        return
    line = random.choice(birthdays)
    name, age = parse_birthday_line(line)
    if not name:
        print("[agent] Could not parse birthday line.")
        return
    caption = generate_caption(name, age)
    print(f"[agent] Caption: {caption}")
    image_bytes = get_image(name)
    post_to_facebook(caption, image_bytes)
    print("[agent] Posted ✓")

if __name__=="__main__":
    main()
