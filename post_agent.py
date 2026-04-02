"""
Rock Daily - Automatic Facebook Post Agent
Generates rock music content using Claude AI and posts to Facebook.
Runs daily via GitHub Actions.
"""

import anthropic
import requests
import random
import os
import sys
from datetime import datetime

# ── Config from environment variables (set as GitHub Secrets) ──────────────
ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]
FB_PAGE_ID        = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN     = os.environ["FB_PAGE_TOKEN"]

# ── Rotate content categories day by day ───────────────────────────────────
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
        "Examples of angles: most overrated guitarist, best debut album, worst band break-up, "
        "greatest live show ever, underrated hidden gem. Make it spark debate in the comments. "
        "Keep it short and punchy. Use 1-2 emojis."
    ),
    "birthday": (
        "Write a birthday celebration post for a famous rock musician whose birthday is "
        "today or within the next day or two. Name them, mention their age, cite a legendary "
        "achievement or album, and invite fans to send wishes. Use 2-3 emojis."
    ),
    "album_or_tour": (
        "Write an exciting Facebook post about a REAL recent or upcoming rock album release "
        "OR a major tour/concert announcement from the past 2 weeks. Name the band/artist, "
        "album or tour name, and why fans should be excited. Use 2-3 emojis."
    ),
    "in_memoriam": (
        "Write a heartfelt tribute post for a deceased rock legend — either an anniversary "
        "of their death, their birth, or simply a timeless remembrance. Name them, highlight "
        "their legacy, and invite fans to share their favourite memory or song. Use 1-2 emojis."
    ),
}

SYSTEM_PROMPT = """You are a passionate social media manager for a rock music Facebook page 
with a large community of hardcore rock fans. You write posts that feel authentic, knowledgeable, 
and emotionally engaging — never corporate or generic. 

Guidelines:
- Length: 100–200 words
- Tone: passionate, knowledgeable, fan-to-fan
- Emojis: use sparingly (1–3 max), only where they add energy
- Always end with something that invites engagement (question, poll idea, or "drop a comment")
- Write in English
- Do NOT include hashtags (they look spammy on Facebook)
- Do NOT include URLs
- Today's date: {date}
"""


def pick_category() -> str:
    """Pick category based on day of year for consistent rotation."""
    day_of_year = datetime.now().timetuple().tm_yday
    return CATEGORIES[day_of_year % len(CATEGORIES)]


def generate_post(category: str) -> str:
    """Call Claude API with web search to generate a fresh rock post."""
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    today = datetime.now().strftime("%A, %d %B %Y")
    system = SYSTEM_PROMPT.format(date=today)
    user_prompt = CATEGORY_PROMPTS[category]

    print(f"[agent] Generating post — category: {category}")

    response = client.messages.create(
        model="claude-opus-4-5",
        max_tokens=1000,
        system=system,
        tools=[{"type": "web_search_20250305", "name": "web_search"}],
        messages=[{"role": "user", "content": user_prompt}],
    )

    # Extract text from potentially mixed content blocks (text + tool use)
    text_parts = [block.text for block in response.content if block.type == "text"]
    post_text = "\n".join(text_parts).strip()

    if not post_text:
        raise ValueError("Claude returned no text content.")

    print(f"[agent] Post generated ({len(post_text)} chars)")
    return post_text


def post_to_facebook(text: str) -> str:
    """Publish the post to the Facebook page via Graph API."""
    url = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/feed"
    payload = {"message": text, "access_token": FB_PAGE_TOKEN}

    print("[agent] Posting to Facebook...")
    response = requests.post(url, data=payload, timeout=15)
    data = response.json()

    if "id" in data:
        print(f"[agent] ✓ Posted successfully! Post ID: {data['id']}")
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
