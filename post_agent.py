"""
Birthday Facebook Post Agent (v4) — TEXT-ONLY TEST MODE
- Posts a birthday shoutout for each musician listed for today's date
- Skips images for testing purposes
- Logs every step and Facebook API response
- Compatible with long-lived Page tokens
"""

import os
import requests
from bs4 import BeautifulSoup
from datetime import datetime
import random
import re

FB_PAGE_ID = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN = os.environ["FB_PAGE_TOKEN"]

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

# ---------------------- Facebook Text-Only Post ----------------------
def post_to_facebook_text_only(text):
    url = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/feed"
    data = {
        "message": text,
        "access_token": FB_PAGE_TOKEN,
    }
    try:
        r = requests.post(url, data=data, timeout=15)
        print("[facebook] status:", r.status_code, r.text)
        return r.json()
    except Exception as e:
        print("[facebook] post failed:", e)
        return None

# ---------------------- Main ----------------------
def main():
    birthdays = fetch_today_birthdays()
    if not birthdays:
        print("[agent] No birthdays found today.")
        return
    for line in birthdays:
        name, age = parse_birthday_line(line)
        if not name:
            print("[agent] Skip malformed line:", line)
            continue
        print(f"[agent] Posting for: {name}, Age {age}")
        caption = generate_caption(name, age)
        # Text-only post for testing
        result = post_to_facebook_text_only(caption)
        print("[agent] Post result:", result)

if __name__=="__main__":
    main()
