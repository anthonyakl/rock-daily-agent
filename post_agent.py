"""
Birthday Facebook Post Agent (v5) — Reliable Version
- Posts birthday messages for musicians listed for today
- Logs which musician is being posted
- Uses Facebook feed posting exactly like the old agent
- Optional image posting can be added later
"""

import os
import requests
from bs4 import BeautifulSoup
from datetime import datetime
import random
import re

FB_PAGE_ID = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN = os.environ["FB_PAGE_TOKEN"]

BIRTHDAYS_URL = "https://www.classicbands.com/birthdays.html"

# ---------------------- Scrape today's birthdays ----------------------
def fetch_today_birthdays():
    today = datetime.now()
    month_day = today.strftime("%B %d").replace(" 0", " ")
    headers = {"User-Agent": "Mozilla/5.0"}
    birthdays = []

    try:
        resp = requests.get(BIRTHDAYS_URL, headers=headers, timeout=10)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        lines = soup.get_text(separator="\n").splitlines()
        for line in lines:
            if month_day.lower() in line.lower():
                birthdays.append(line.strip())
    except Exception as e:
        print(f"[scrape] Failed to fetch birthdays: {e}")

    print(f"[scrape] Found {len(birthdays)} birthday lines for today")
    return birthdays

def parse_birthday_line(line):
    match = re.search(r"–\s*(.*?)\s*\((\d{4})\)", line)
    if match:
        name = match.group(1).strip()
        birth_year = int(match.group(2))
        age = datetime.now().year - birth_year
        return name, age
    return None, None

# ---------------------- Generate caption ----------------------
CAPTIONS = [
    "Happy {age}th birthday to {name}!",
    "{name} turns {age} today!",
    "Happy birthday to {name}, {age} today!"
]

def generate_caption(name, age):
    return random.choice(CAPTIONS).format(name=name, age=age)

# ---------------------- Post to Facebook ----------------------
def post_to_facebook(text):
    url = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/feed"
    data = {
        "message": text,
        "access_token": FB_PAGE_TOKEN,
    }
    try:
        resp = requests.post(url, data=data, timeout=15)
        result = resp.json()
        print(f"[facebook] Response: {result}")
        return result
    except Exception as e:
        print(f"[facebook] Post failed: {e}")
        return None

# ---------------------- Main ----------------------
def main():
    birthdays = fetch_today_birthdays()
    if not birthdays:
        print("[agent] No birthdays found today. Exiting.")
        return

    for line in birthdays:
        name, age = parse_birthday_line(line)
        if not name:
            print(f"[agent] Skipping malformed line: {line}")
            continue

        caption = generate_caption(name, age)
        print(f"[agent] Posting for musician: {name} (Age {age})")
        print(f"[agent] Caption: {caption}")

        # Text-only post for testing
        result = post_to_facebook(caption)
        if "id" in result:
            print(f"[agent] Successfully posted! Post ID: {result['id']}")
        else:
            print(f"[agent] Post failed. Response: {result}")

if __name__ == "__main__":
    main()
