"""
Rock Daily - Automatic Facebook Post Agent v3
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

# ── PIL for image generation (quote cards) ────────────────────────────────
try:
    from PIL import Image, ImageDraw, ImageFont
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

# ── BeautifulSoup for scraping classicbands.com ───────────────────────────
try:
    from bs4 import BeautifulSoup
    BS4_AVAILABLE = True
except ImportError:
    BS4_AVAILABLE = False

# ── Config ─────────────────────────────────────────────────────────────────
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID     = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN  = os.environ["FB_PAGE_TOKEN"]
LASTFM_API_KEY = os.environ.get("LASTFM_API_KEY", "")  # optional

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent?key=" + GEMINI_API_KEY
)

# ── Content rotation (7-day cycle) ────────────────────────────────────────
CATEGORIES = [
    "latest_news",        # Day 0
    "community_question", # Day 1
    "latest_news",        # Day 2
    "birthday_or_death",  # Day 3
    "album_or_tour",      # Day 4
    "community_question", # Day 5
    "in_memoriam",        # Day 6
]

# ── System instruction ────────────────────────────────────────────────────
SYSTEM_INSTRUCTION = """You are a passionate social media manager for a rock music Facebook page
with a large community of hardcore rock fans spanning all generations.
You write posts that feel authentic, knowledgeable, and emotionally engaging —
never corporate, never generic, never written like a press release.

Music focus:
- Primary: classic rock era (60s, 70s, 80s, 90s) — Led Zeppelin, Pink Floyd,
  The Rolling Stones, AC/DC, Guns N' Roses, Nirvana, Pearl Jam, The Doors, etc.
- Secondary: modern rock when the news is genuinely exciting
- Always prioritise legendary artists and iconic moments

Writing rules:
- Length: 50–200 words depending on content type
- Tone: passionate, knowledgeable, fan-to-fan — like a real rock fan, not a bot
- Emojis: 1–3 max, only where they genuinely add energy (🎸 🤘 🔥)
- Always end with an engaging question or call-to-action to spark comments
- Write in English only
- NO hashtags
- NO URLs
- NO mentions of other social media platforms
- NEVER make up facts — only use verified, real information
- Return ONLY the post text, nothing else, no intro, no explanation
"""

# ── Category prompts ──────────────────────────────────────────────────────
CATEGORY_PROMPTS = {
    "latest_news": """Search for a REAL rock music news story from the past 48 hours.
Prioritise stories about classic rock legends (reunions, new music, anniversaries,
interviews, deaths, awards) over newer bands. Use only reliable sources like
Rolling Stone, NME, Billboard, Consequence of Sound, Loudwire, or BBC Music.
Write an engaging post: name the artist/band, describe the news with passion,
and end with a question inviting fans to share their thoughts.
Also return the main artist or band name on a separate line at the very end,
prefixed with ARTIST: (e.g. ARTIST: Led Zeppelin). This will be used to find an image.""",

    "community_question": """Write a short, punchy community debate question for a rock music Facebook page.
Ask something genuinely controversial or nostalgic that makes fans stop and comment.
Great angles: most overrated/underrated guitarist, best album of a specific decade,
greatest rock frontman ever, most iconic riff, bands that sold out,
albums that changed your life, underrated deep cuts, best live band ever.
Keep it under 100 words. Feel like a real fan asking, not a bot.
NOTE: This is a community question post — no artist image needed.
Return ARTIST: NONE at the end.""",

    "birthday_or_death": """Search for a famous rock musician whose birthday is today OR who died today (any year).
Prioritise classic rock legends. If it's a birthday: celebrate them, mention their age,
highlight their most iconic achievement or album, invite fans to share their favourite song.
If someone died today: write a respectful tribute, name them, describe their legacy,
invite fans to share memories. Use verified sources only.
Also return the artist name on a separate line at the end prefixed with ARTIST:""",

    "album_or_tour": """Search for a REAL recent rock music announcement from the past 2 weeks —
a new album, classic album reissue, major tour, or reunion tour.
Prioritise classic or legacy rock acts. Use reliable sources (Rolling Stone, NME, Billboard).
Write an excited post: name the artist, describe the news, explain why it matters,
ask fans if they're excited or planning to attend.
Also return the main artist or band name at the end prefixed with ARTIST:""",

    "in_memoriam": """Today's date is {today}. Do two things:
1. Search classicbands.com/history.html and classicbands.com/trivia.html for rock history
   facts matching today's date, OR search for a rock legend who died on this date any year.
2. Write a heartfelt post about it: if it's a death anniversary, tribute their legacy and
   invite fans to share memories. If it's a rock history fact (first concert, album release,
   iconic event), make it feel exciting and nostalgic. End with a question.
Use verified facts only. Also return the artist or subject name at the end prefixed with ARTIST:""",
}


# ── Scrape classicbands.com for today in rock history ────────────────────
def fetch_rock_history_context() -> str:
    if not BS4_AVAILABLE:
        return ""
    today = datetime.now()
    month_day = today.strftime("%B %d").replace(" 0", " ")  # "April 3"
    context_lines = []
    urls = [
        "https://www.classicbands.com/history.html",
        "https://www.classicbands.com/trivia.html",
    ]
    headers = {"User-Agent": "Mozilla/5.0"}
    for url in urls:
        try:
            resp = requests.get(url, headers=headers, timeout=10)
            if resp.status_code != 200:
                continue
            soup = BeautifulSoup(resp.text, "html.parser")
            text = soup.get_text(separator="\n")
            lines = text.splitlines()
            for i, line in enumerate(lines):
                if month_day.lower() in line.lower():
                    snippet = " ".join(lines[max(0,i-1):i+3])
                    context_lines.append(snippet.strip())
        except Exception:
            continue
    return "\n".join(context_lines[:5]) if context_lines else ""


# ── Generate post text via Gemini ─────────────────────────────────────────
def generate_post(category: str) -> tuple[str, str]:
    """Returns (post_text, artist_name)"""
    today = datetime.now().strftime("%A, %d %B %Y")
    prompt_template = CATEGORY_PROMPTS[category]
    prompt = prompt_template.replace("{today}", today)

    # Inject classicbands context for in_memoriam
    if category == "in_memoriam":
        rock_history = fetch_rock_history_context()
        if rock_history:
            prompt += f"\n\nHere are some rock history facts found for today:\n{rock_history}"

    full_prompt = f"Today is {today}.\n\n{prompt}\n\nReturn ONLY the post text followed by the ARTIST: line."

    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
        "contents": [{"parts": [{"text": full_prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"maxOutputTokens": 600, "temperature": 0.9},
    }

    print(f"[agent] Generating post — category: {category}")
    response = requests.post(
        GEMINI_URL,
        headers={"Content-Type": "application/json"},
        data=json.dumps(payload),
        timeout=90,
    )
    response.raise_for_status()
    data = response.json()

    try:
        parts = data["candidates"][0]["content"]["parts"]
        full_text = " ".join(p["text"] for p in parts if "text" in p).strip()
    except (KeyError, IndexError) as e:
        raise ValueError(f"Unexpected Gemini response: {data}") from e

    # Extract ARTIST: line
    artist = "NONE"
    post_text = full_text
    match = re.search(r"ARTIST:\s*(.+)", full_text, re.IGNORECASE)
    if match:
        artist = match.group(1).strip()
        post_text = full_text[:match.start()].strip()

    print(f"[agent] Post generated ({len(post_text)} chars) | Artist: {artist}")
    return post_text, artist


# ── Image fetching hierarchy ──────────────────────────────────────────────

def fetch_wikimedia_image(artist: str) -> bytes | None:
    """Search Wikimedia Commons for a high-quality artist image."""
    try:
        search_url = "https://en.wikipedia.org/w/api.php"
        params = {
            "action": "query", "format": "json",
            "prop": "pageimages", "piprop": "original",
            "titles": artist, "redirects": 1,
        }
        resp = requests.get(search_url, params=params, timeout=10)
        pages = resp.json().get("query", {}).get("pages", {})
        for page in pages.values():
            img_url = page.get("original", {}).get("source", "")
            if img_url and any(img_url.lower().endswith(ext) for ext in [".jpg", ".jpeg", ".png"]):
                img_resp = requests.get(img_url, timeout=15)
                if img_resp.status_code == 200:
                    print(f"[image] Found on Wikimedia: {img_url}")
                    return img_resp.content
    except Exception as e:
        print(f"[image] Wikimedia failed: {e}")
    return None


def fetch_lastfm_image(artist: str) -> bytes | None:
    """Fetch artist image from Last.fm API."""
    if not LASTFM_API_KEY:
        return None
    try:
        url = "http://ws.audioscrobbler.com/2.0/"
        params = {
            "method": "artist.getinfo", "artist": artist,
            "api_key": LASTFM_API_KEY, "format": "json",
        }
        resp = requests.get(url, params=params, timeout=10)
        data = resp.json()
        images = data.get("artist", {}).get("image", [])
        # Get the largest image (last in list = "mega" size)
        for img in reversed(images):
            img_url = img.get("#text", "")
            if img_url and "2a96cbd8b46e442fc41c2b86b821562f" not in img_url:
                img_resp = requests.get(img_url, timeout=15)
                if img_resp.status_code == 200:
                    print(f"[image] Found on Last.fm: {img_url}")
                    return img_resp.content
    except Exception as e:
        print(f"[image] Last.fm failed: {e}")
    return None


def fetch_musicbrainz_image(artist: str) -> bytes | None:
    """Fetch artist image via MusicBrainz + Cover Art Archive."""
    try:
        headers = {"User-Agent": "RockDailyAgent/1.0 (contact@example.com)"}
        search_url = f"https://musicbrainz.org/ws/2/artist/?query={requests.utils.quote(artist)}&fmt=json&limit=1"
        resp = requests.get(search_url, headers=headers, timeout=10)
        results = resp.json().get("artists", [])
        if not results:
            return None
        mbid = results[0].get("id", "")
        if not mbid:
            return None
        # Try to get image from fanart.tv via MusicBrainz ID
        fanart_url = f"https://webservice.fanart.tv/v3/music/{mbid}?api_key=nokey"
        fanart_resp = requests.get(fanart_url, headers=headers, timeout=10)
        if fanart_resp.status_code == 200:
            fanart_data = fanart_resp.json()
            thumbs = fanart_data.get("artistthumb", [])
            if thumbs:
                img_url = thumbs[0].get("url", "")
                if img_url:
                    img_resp = requests.get(img_url, timeout=15)
                    if img_resp.status_code == 200:
                        print(f"[image] Found on MusicBrainz/fanart: {img_url}")
                        return img_resp.content
    except Exception as e:
        print(f"[image] MusicBrainz failed: {e}")
    return None


def create_quote_card(post_text: str, is_community_question: bool = False) -> bytes:
    """Generate a styled rock-themed quote card image."""
    width, height = 1200, 630
    img = Image.new("RGB", (width, height), color=(10, 10, 10))
    draw = ImageDraw.Draw(img)

    # Background texture — subtle diagonal lines
    for i in range(0, width + height, 20):
        draw.line([(i, 0), (0, i)], fill=(20, 20, 20), width=1)

    # Red accent bar on left
    draw.rectangle([(0, 0), (8, height)], fill=(180, 0, 0))

    # Extract key quote — first sentence or first 80 chars
    sentences = post_text.replace("🎸", "").replace("🤘", "").replace("🔥", "").strip()
    first_sentence = sentences.split("?")[0].split("!")[0].split(".")[0].strip()
    if len(first_sentence) > 100:
        first_sentence = first_sentence[:97] + "..."

    # Try to load a font, fall back to default
    try:
        font_large = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 52)
        font_small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 28)
        font_tag   = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 22)
    except Exception:
        font_large = ImageFont.load_default()
        font_small = font_large
        font_tag   = font_large

    # Wrap and draw main quote text
    wrapped = textwrap.fill(first_sentence, width=32)
    draw.text((60, 120), wrapped, font=font_large, fill=(255, 255, 255))

    # Divider line
    draw.rectangle([(60, height - 140), (width - 60, height - 138)], fill=(180, 0, 0))

    # Label
    label = "DROP YOUR ANSWER BELOW 👇" if is_community_question else "ROCK DAILY"
    draw.text((60, height - 110), label, font=font_tag, fill=(180, 0, 0))

    # Rock music emoji decoration
    draw.text((width - 120, height - 115), "🎸", font=font_small, fill=(200, 200, 200))

    buf = BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def get_image(artist: str, post_text: str, is_community_question: bool) -> bytes:
    """Full image hierarchy: Wikimedia → Last.fm → MusicBrainz → Quote card."""
    if not is_community_question and artist and artist.upper() != "NONE":
        img = fetch_wikimedia_image(artist)
        if img:
            return img
        img = fetch_lastfm_image(artist)
        if img:
            return img
        img = fetch_musicbrainz_image(artist)
        if img:
            return img
        print("[image] No photo found, falling back to quote card")

    print("[image] Generating quote card")
    return create_quote_card(post_text, is_community_question)


# ── Post to Facebook with image ───────────────────────────────────────────

def upload_image_to_facebook(image_bytes: bytes) -> str:
    """Upload image to Facebook and return photo ID."""
    url = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"
    files = {"source": ("image.jpg", BytesIO(image_bytes), "image/jpeg")}
    data = {"access_token": FB_PAGE_TOKEN, "published": "false"}
    resp = requests.post(url, files=files, data=data, timeout=30)
    result = resp.json()
    if "id" in result:
        print(f"[facebook] Image uploaded, ID: {result['id']}")
        return result["id"]
    raise RuntimeError(f"Image upload failed: {result}")


def post_to_facebook(text: str, image_bytes: bytes) -> str:
    """Post text + image to Facebook page."""
    # Upload image first (as unpublished)
    photo_id = upload_image_to_facebook(image_bytes)

    # Post with attached image
    url = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/feed"
    payload = {
        "message": text,
        "attached_media": json.dumps([{"media_fbid": photo_id}]),
        "access_token": FB_PAGE_TOKEN,
    }
    resp = requests.post(url, data=payload, timeout=15)
    result = resp.json()

    if "id" in result:
        print(f"[facebook] Posted successfully! Post ID: {result['id']}")
        return result["id"]
    raise RuntimeError(f"Facebook post failed: {result.get('error', {}).get('message', str(result))}")


# ── Main ──────────────────────────────────────────────────────────────────

def main():
    print(f"[agent] Starting — {datetime.now().strftime('%Y-%m-%d %H:%M UTC')}")

    day_of_year = datetime.now().timetuple().tm_yday
    category = CATEGORIES[day_of_year % len(CATEGORIES)]
    print(f"[agent] Category: {category}")

    post_text, artist = generate_post(category)

    print("\n── POST PREVIEW ──────────────────────────────")
    print(post_text)
    print(f"── ARTIST: {artist}")
    print("──────────────────────────────────────────────\n")

    is_community_question = category == "community_question"
    image_bytes = get_image(artist, post_text, is_community_question)

    post_to_facebook(post_text, image_bytes)
    print("[agent] Done ✓")


if __name__ == "__main__":
    main()
