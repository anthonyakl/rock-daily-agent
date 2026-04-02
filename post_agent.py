"""
Rock Daily - Automatic Facebook Post Agent
Uses Google Gemini (free tier) to generate rock music content and post to Facebook.
Runs daily via GitHub Actions at 6pm Paris time.
"""

import requests
import random
import os
import json
from datetime import datetime

# ── Config from GitHub Secrets ─────────────────────────────────────────────
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID     = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN  = os.environ["FB_PAGE_TOKEN"]

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent?key=" + GEMINI_API_KEY
)

# ── Content categories — rotate by day of year ────────────────────────────
CATEGORIES = [
    "latest_news",
    "community_question",
    "latest_news",
    "birthday",
    "album_or_tour",
    "community_question",
    "in_memoriam",
]

CATEGORY_PROMPTS = {
    "latest_news": (
        "Write an engaging Facebook post about a REAL recent rock music news story "
        "from the past few days (new song, band drama, reunion, award, interview, etc.). "
        "Name the artist/band, describe the news excitingly, and end with a question "
        "or call-to-action for fans. Use 1-3 relevant emojis."
    ),
    "community_question": (
        "Write a provocative, fun community question post for a rock music Facebook page. "
        "Examples: most overrated guitarist, best debut album, worst band break-up, "
        "greatest live show ever, most underrated hidden gem. Make it spark debate. "
        "Keep it short and punchy. Use 1-2 emojis."
    ),
    "birthday": (
        "Write a birthday celebration post for a famous rock musician whose birthday is "
        "today or very soon. Name them, mention their age if known, cite a legendary "
        "achievement or album, and invite fans to send wishes. Use 2-3 emojis."
    ),
    "album_or_tour": (
        "Write an exciting Facebook post about a REAL recent or upcoming rock album release "
        "OR a major tour/concert announcement from the past 2 weeks. Name the band/artist, "
        "album or tour name, and why fans should be excited. Use 2-3 emojis."
    ),
    "in_memoriam": (
        "Write a heartfelt tribute post for a deceased rock legend — an anniversary "
        "of their death, their birth, or a timeless remembrance. Name them, highlight "
        "their legacy, and invite fans to share their favourite memory or song. Use 1-2 emojis."
    ),
}

SYSTEM_INSTRUCTION = (
    "You are a passionate social media manager for a rock music Facebook page "
    "with a large community of hardcore rock fans. You write posts that feel authentic, "
    "knowledgeable, and emotionally engaging — never corporate or generic.\n\n"
    "Rules:\n"
    "- Length: 100–200 words\n"
    "- Tone: passionate, knowledgeable, fan-to-fan\n"
    "- Emojis: 1–3 max, only where they add energy\n"
    "- End with something that invites engagement (question or 'drop a comment')\n"
    "- Write in English\n"
    "- NO hashtags\n"
    "- NO URLs\n"
)


def pick_category() -> str:
    day_of_year = datetime.now().timetuple().tm_yday
    return CATEGORIES[day_of_year % len(CATEGORIES)]


def generate_post(category: str) -> str:
    today = datetime.now().strftime("%A, %d %B %Y")
    prompt = (
        f"Today is {today}.\n\n"
        f"Search for current information and then: {CATEGORY_PROMPTS[category]}\n\n"
        "Return ONLY the Facebook post text, nothing else."
    )

    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
        "contents": [{"parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"maxOutputTokens": 512, "temperature": 0.9},
    }

    print(f"[agent] Generating post — category: {category}")
    response = requests.post(
        GEMINI_URL,
        headers={"Content-Type": "application/json"},
        data=json.dumps(payload),
        timeout=60,
    )
    response.raise_for_status()
    data = response.json()

    # Extract text from response
    try:
        parts = data["candidates"][0]["content"]["parts"]
        text = " ".join(p["text"] for p in parts if "text" in p).strip()
    except (KeyError, IndexError) as e:
        raise ValueError(f"Unexpected Gemini response structure: {data}") from e

    if not text:
        raise ValueError("Gemini returned empty content.")

    print(f"[agent] Post generated ({len(text)} chars)")
    return text


def post_to_facebook(text: str) -> str:
    url = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/feed"
    payload = {"message": text, "access_token": FB_PAGE_TOKEN}

    print("[agent] Posting to Facebook...")
    response = requests.post(url, data=payload, timeout=15)
    data = response.json()

    if "id" in data:
        print(f"[agent] Posted successfully! Post ID: {data['id']}")
        return data["id"]
    else:
        error_msg = data.get("error", {}).get("message", str(data))
        raise RuntimeError(f"Facebook API error: {error_msg}")


def main():
    print(f"[agent] Starting — {datetime.now().strftime('%Y-%m-%d %H:%M UTC')}")
    category = pick_category()
    post_text = generate_post(category)

    print("\n── POST PREVIEW ──────────────────────────────")
    print(post_text)
    print("──────────────────────────────────────────────\n")

    post_to_facebook(post_text)
    print("[agent] Done ✓")


if __name__ == "__main__":
    main()
