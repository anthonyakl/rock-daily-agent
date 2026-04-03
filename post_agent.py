"""
Birthday Facebook Post Agent (v3)
- Posts a birthday shoutout for every musician listed for today's date
- Uses real images only (Wikimedia → Last.fm → MusicBrainz → Google Images)
- Logs all attempts and results
- Requires long-lived Page Access Token for Facebook
"""

import os
import requests
from bs4 import BeautifulSoup
from datetime import datetime
from io import BytesIO
import random
import re

FB_PAGE_ID = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN = os.environ["FB_PAGE_TOKEN"]
LASTFM_API_KEY = os.environ.get("LASTFM_API_KEY", "")
GOOGLE_API_KEY = os.environ.get("GOOGLE_API_KEY", "")
GOOGLE_CSE_ID  = os.environ.get("GOOGLE_CSE_ID", "")

# ---------------------- Birthday Fetch ----------------------
def fetch_today_birthdays():
    today = datetime.now()
    month_day = today.strftime("%B %d").replace(" 0", " ")
    url = "https://www.classicbands.com/birthdays.html"
    headers = {"User-Agent": "Mozilla/5.0"}
    birthdays = []
    try:
        resp = requests.get(url, headers=headers, timeout=10)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        lines = soup.get_text(separator="\n").splitlines()
        for ln in lines:
            if month_day.lower() in ln.lower():
                birthdays.append(ln.strip())
    except Exception as e:
        print(f"[scrape] Fetch failed: {e}")
    return birthdays

def parse_birthday_line(line):
    match = re.search(r"–\s*(.*?)\s*\((\d{4})\)", line)
    if match:
        name = match.group(1).strip()
        birth_year = int(match.group(2))
        age = datetime.now().year - birth_year
        return name, age
    return None, None

# ---------------------- Caption ----------------------
CAPTIONS = [
    "Happy {age}th birthday to {name}!",
    "{name} turns {age} today!",
    "Happy birthday to {name}, {age} today!"
]

def generate_caption(name, age):
    return random.choice(CAPTIONS).format(name=name, age=age)

# ---------------------- Image Fetch ----------------------
def fetch_wikimedia_image(artist):
    try:
        params = {
            "action":"query",
            "format":"json",
            "prop":"pageimages",
            "piprop":"original",
            "titles":artist,
            "redirects":1
        }
        r = requests.get("https://en.wikipedia.org/w/api.php", params=params, timeout=10)
        pages = r.json().get("query",{}).get("pages",{})
        for p in pages.values():
            url = p.get("original",{}).get("source","")
            if url and url.lower().endswith((".jpg",".jpeg",".png")):
                img_r = requests.get(url, timeout=15)
                if img_r.status_code == 200:
                    print(f"[image] Wikimedia found for {artist}")
                    return img_r.content
    except Exception as e:
        print(f"[image] Wikimedia fail: {e}")
    return None

def fetch_lastfm_image(artist):
    if not LASTFM_API_KEY:
        return None
    try:
        params = {"method":"artist.getinfo","artist":artist,"api_key":LASTFM_API_KEY,"format":"json"}
        r = requests.get("http://ws.audioscrobbler.com/2.0/", params=params, timeout=10)
        imgs = r.json().get("artist",{}).get("image",[])
        for img in reversed(imgs):
            url = img.get("#text","")
            if url:
                img_r = requests.get(url, timeout=15)
                if img_r.status_code == 200:
                    print(f"[image] Last.fm found for {artist}")
                    return img_r.content
    except Exception as e:
        print(f"[image] Last.fm fail: {e}")
    return None

def fetch_musicbrainz_image(artist):
    try:
        search_url = f"https://musicbrainz.org/ws/2/artist/?query={requests.utils.quote(artist)}&fmt=json&limit=1"
        r = requests.get(search_url, timeout=10)
        artists = r.json().get("artists",[])
        if artists:
            mbid = artists[0].get("id","")
            fanart_url = f"https://webservice.fanart.tv/v3/music/{mbid}?api_key=nokey"
            r2 = requests.get(fanart_url, timeout=10)
            thumbs = r2.json().get("artistthumb",[])
            if thumbs:
                img_url = thumbs[0].get("url","")
                img_r = requests.get(img_url, timeout=15)
                if img_r.status_code == 200:
                    print(f"[image] MusicBrainz found for {artist}")
                    return img_r.content
    except Exception as e:
        print(f"[image] MusicBrainz fail: {e}")
    return None

def fetch_google_image(artist):
    if not GOOGLE_API_KEY or not GOOGLE_CSE_ID:
        return None
    query = f"{artist} musician photo"
    url = "https://www.googleapis.com/customsearch/v1"
    try:
        resp = requests.get(url, params={
            "key": GOOGLE_API_KEY,
            "cx": GOOGLE_CSE_ID,
            "q": query,
            "searchType": "image",
            "num": 1
        }, timeout=10)
        resp.raise_for_status()
        items = resp.json().get("items", [])
        if items:
            img_url = items[0].get("link")
            img_r = requests.get(img_url, timeout=15)
            if img_r.status_code == 200:
                print(f"[image] Google Image fallback found for {artist}")
                return img_r.content
    except Exception as e:
        print(f"[image] Google fetch failed for {artist}: {e}")
    return None

def get_image_for(artist):
    # Try multiple normalized name variants
    for name_variant in [artist, artist.replace("The ",""), artist.split(" ")[0]]:
        for fn in [fetch_wikimedia_image, fetch_lastfm_image, fetch_musicbrainz_image]:
            img = fn(name_variant)
            if img:
                return img
    # Fallback to Google Images
    img = fetch_google_image(artist)
    if img:
        return img
    raise RuntimeError(f"No image found for {artist}")

# ---------------------- Post to Facebook ----------------------
def post_to_facebook(text, image_bytes):
    url = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"
    files = {"source":("image.jpg", BytesIO(image_bytes),"image/jpeg")}
    data = {"message":text, "access_token":FB_PAGE_TOKEN}
    r = requests.post(url, files=files, data=data)
    print("[facebook] status:", r.status_code, r.text)
    return r.json()

# ---------------------- Main ----------------------
def main():
    birthdays = fetch_today_birthdays()
    if not birthdays:
        print("[agent] No birthdays found today.")
        return
    for line in birthdays:
        name, age = parse_birthday_line(line)
        if not name:
            print("[agent] skip malformed line:", line)
            continue
        print(f"[agent] Posting for: {name}, Age {age}")
        caption = generate_caption(name, age)
        try:
            img = get_image_for(name)
        except Exception as e:
            print("[agent] Image fetch failed:", e)
            continue
        result = post_to_facebook(caption, img)
        print("[agent] Result:", result)

if __name__=="__main__":
    main()
