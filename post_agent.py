"""
Rock Daily - Automatic Facebook Post Agent v4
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

# ── Config ─────────────────────────────────────────────────────────────────
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID     = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN  = os.environ["FB_PAGE_TOKEN"]
LASTFM_API_KEY = os.environ.get("LASTFM_API_KEY", "")

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent?key=" + GEMINI_API_KEY
)

# ── Content rotation (7-day cycle) ────────────────────────────────────────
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
You write posts that feel authentic, knowledgeable, and emotionally engaging —
never corporate, never generic, never written like a press release.

Music focus:
- Primary: classic rock era (60s, 70s, 80s, 90s) — Led Zeppelin, Pink Floyd,
  The Rolling Stones, AC/DC, Guns N Roses, Nirvana, Pearl Jam, The Doors, etc.
- Secondary: modern rock when the news is genuinely exciting
- Always prioritise legendary artists and iconic moments

Writing rules:
- Length: 30-200 words depending on content type
- Tone: passionate, knowledgeable, fan-to-fan — like a real rock fan, not a bot
- Emojis: 1-3 max, only where they genuinely add energy

- Write in English only
- NO hashtags
- NO URLs
- NO mentions of other social media platforms
- NEVER make up facts — only use verified, real information

Additional rules for clarity and visuals:
- Make sure the post communicates a clear fact or news item: band name, release, event, or anniversary.
- Avoid vague metaphors or hype phrases without context.
- Create a short, snappy highlight (3-7 words) for the quote-style card, prefixed with QUOTE:
- Always anchor excitement in real events or facts.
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
prefixed with ARTIST: (e.g. ARTIST: Led Zeppelin).
At the end, provide a short 3-7 word highlight for the quote card, prefixed with QUOTE:""",
    "community_question": """Write a short, punchy community debate question for a rock music Facebook page.
Ask something genuinely controversial or nostalgic that makes fans stop and comment.
Great angles: Who is the most overrated/underrated guitarist? The best album of a specific decade,
greatest rock frontman ever, most iconic riff, bands that sold out,
albums that changed your life, underrated deep cuts, best live band ever.
Keep it under 100 words. Feel like a real fan asking, not a bot.
Return ARTIST: NONE at the end.
Provide a short 3-7 word highlight for the quote card, prefixed with QUOTE:""",
    "birthday_or_death": """Search for a famous rock musician whose birthday is today OR who died today (any year).
Prioritise classic rock legends. If it is a birthday: celebrate them, mention their age,
highlight their most iconic achievement or album, invite fans to share their favourite song.
If someone died today: write a respectful tribute, name them, describe their legacy,
invite fans to share memories. Use verified sources only.
Return the artist name at the end prefixed with ARTIST:
Provide a short 3-7 word highlight for the quote card, prefixed with QUOTE:""",
    "album_or_tour": """Search for a REAL recent rock music announcement from the past 2 weeks —
a new album, classic album reissue, major tour, or reunion tour.
Prioritise classic or legacy rock acts. Use reliable sources (Rolling Stone, NME, Billboard).
Write an excited post: name the artist, describe the news, explain why it matters,
ask fans if they are excited or planning to attend.
Return the main artist or band name at the end prefixed with ARTIST:
Provide a short 3-7 word highlight for the quote card, prefixed with QUOTE:""",
    "in_memoriam": """Today is {today}. Search for:
1. A rock legend who died on this date (any year), OR
2. A fascinating rock history fact from this date from classicbands.com or similar sources.
Write a heartfelt or exciting post about it. If it is a death anniversary, tribute their
legacy and invite fans to share memories. If it is a rock history fact, make it nostalgic
and exciting. End with a question. Use verified facts only.
Return the artist or subject name at the end prefixed with ARTIST:
Provide a short 3-7 word highlight for the quote card, prefixed with QUOTE:""",
}

# ── Scrape classicbands.com ───────────────────────────────────────────────
def fetch_rock_history_context() -> str:
    if not BS4_AVAILABLE:
        return ""
    today = datetime.now()
    month_day = today.strftime("%B %d").replace(" 0", " ")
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
                    snippet = " ".join(lines[max(0, i-1):i+3])
                    context_lines.append(snippet.strip())
        except Exception:
            continue
    return "\n".join(context_lines[:5]) if context_lines else ""

# ── Generate post via Gemini ──────────────────────────────────────────────
def generate_post(category: str) -> tuple:
    today = datetime.now().strftime("%A, %d %B %Y")
    prompt = CATEGORY_PROMPTS[category].replace("{today}", today)

    if category == "in_memoriam":
        rock_history = fetch_rock_history_context()
        if rock_history:
            prompt += f"\n\nRock history facts found for today:\n{rock_history}"

    full_prompt = f"Today is {today}.\n\n{prompt}\n\nReturn ONLY the post text followed by the ARTIST: line and QUOTE: line."

    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
        "contents": [{"parts": [{"text": full_prompt}]}],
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

    candidate = data.get("candidates", [{}])[0]
    content = candidate.get("content", {})
    parts = content.get("parts", [])

    if not parts:
        raise ValueError(
            f"Gemini returned no text. Finish reason: {candidate.get('finishReason')}"
        )

    full_text = " ".join(p.get("text", "") for p in parts).strip()

    artist = "NONE"
    quote_text = None
    post_text = full_text

    match_artist = re.search(r"ARTIST:\s*(.+)", full_text, re.IGNORECASE)
    match_quote = re.search(r"QUOTE:\s*(.+)", full_text, re.IGNORECASE)

    if match_artist:
        artist = match_artist.group(1).strip()
        post_text = full_text[:match_artist.start()].strip()
    if match_quote:
        quote_text = match_quote.group(1).strip()

    if len(post_text) < 30:
        raise ValueError(f"Gemini returned insufficient content: {post_text}")

    if not quote_text:
        # fallback: first sentence
        quote_text = post_text.split(".")[0].strip()

    print(f"[agent] Post generated ({len(post_text)} chars) | Artist: {artist} | Quote: {quote_text}")
    return post_text, quote_text, artist

# ── Image fetching hierarchy ──────────────────────────────────────────────
def fetch_wikimedia_image(artist: str) -> bytes:
    try:
        params = {
            "action": "query", "format": "json",
            "prop": "pageimages", "piprop": "original",
            "titles": artist, "redirects": 1,
        }
        resp = requests.get("https://en.wikipedia.org/w/api.php", params=params, timeout=10)
        pages = resp.json().get("query", {}).get("pages", {})
        for page in pages.values():
            img_url = page.get("original", {}).get("source", "")
            if img_url and any(img_url.lower().endswith(e) for e in [".jpg", ".jpeg", ".png"]):
                img_resp = requests.get(img_url, timeout=15)
                if img_resp.status_code == 200:
                    print(f"[image] Found on Wikimedia")
                    return img_resp.content
    except Exception as e:
        print(f"[image] Wikimedia failed: {e}")
    return None

def fetch_lastfm_image(artist: str) -> bytes:
    if not LASTFM_API_KEY:
        return None
    try:
        params = {
            "method": "artist.getinfo", "artist": artist,
            "api_key": LASTFM_API_KEY, "format": "json",
        }
        resp = requests.get("http://ws.audioscrobbler.com/2.0/", params=params, timeout=10)
        images = resp.json().get("artist", {}).get("image", [])
        for img in reversed(images):
            img_url = img.get("#text", "")
            if img_url and "2a96cbd8b46e442fc41c2b86b821562f" not in img_url:
                img_resp = requests.get(img_url, timeout=15)
                if img_resp.status_code == 200:
                    print(f"[image] Found on Last.fm")
                    return img_resp.content
    except Exception as e:
        print(f"[image] Last.fm failed: {e}")
    return None

def fetch_musicbrainz_image(artist: str) -> bytes:
    try:
        headers = {"User-Agent": "RockDailyAgent/1.0"}
        search_url = f"https://musicbrainz.org/ws/2/artist/?query={requests.utils.quote(artist)}&fmt=json&limit=1"
        resp = requests.get(search_url, headers=headers, timeout=10)
        results = resp.json().get("artists", [])
        if not results:
            return None
        mbid = results[0].get("id", "")
        if not mbid:
            return None
        fanart_url = f"https://webservice.fanart.tv/v3/music/{mbid}?api_key=nokey"
        fanart_resp = requests.get(fanart_url, headers=headers, timeout=10)
        if fanart_resp.status_code == 200:
            thumbs = fanart_resp.json().get("artistthumb", [])
            if thumbs:
                img_url = thumbs[0].get("url", "")
                if img_url:
                    img_resp = requests.get(img_url, timeout=15)
                    if img_resp.status_code == 200:
                        print(f"[image] Found on MusicBrainz/fanart")
                        return img_resp.content
    except Exception as e:
        print(f"[image] MusicBrainz failed: {e}")
    return None

# ── Quote card ───────────────────────────────────────────────────────────
def create_quote_card(quote_text: str, is_community_question: bool = False) -> bytes:
    width, height = 1200, 630
    img = Image.new("RGB", (width, height), color=(10, 10, 10))
    draw = ImageDraw.Draw(img)

    for i in range(0, width + height, 20):
        draw.line([(i, 0), (0, i)], fill=(20, 20, 20), width=1)

    draw.rectangle([(0, 0), (8, height)], fill=(180, 0, 0))

    first_sentence = quote_text.strip()
    if len(first_sentence) > 100:
        first_sentence = first_sentence[:97] + "..."

    try:
        font_large = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 52)
        font_tag   = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 22)
    except Exception:
        font_large = ImageFont.load_default()
        font_tag   = font_large

    wrapped = textwrap.fill(first_sentence, width=32)
    draw.text((60, 120), wrapped, font=font_large, fill=(255, 255, 255))
    draw.rectangle([(60, height - 140), (width - 60, height - 138)], fill=(180, 0, 0))
    label = "DROP YOUR ANSWER BELOW" if is_community_question else "ROCK DAILY"
    draw.text((60, height - 110), label, font=font_tag, fill=(180, 0, 0))

    buf = BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()

# ── Get image ────────────────────────────────────────────────────────────
def get_image(artist: str, quote_text: str, is_community_question: bool) -> bytes:
    if not is_community_question and artist and artist.upper() != "NONE":
        for fetcher in [fetch_wikimedia_image, fetch_lastfm_image, fetch_musicbrainz_image]:
            img = fetcher(artist)
            if img:
                return img
        print("[image] No band photo found, using quote card")
    else:
        print("[image] Using quote card")
    return create_quote_card(quote_text, is_community_question)

# ── Post to Facebook ─────────────────────────────────────────────────────
def post_to_facebook(text: str, image_bytes: bytes) -> str:
    url = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"
    files = {"source": ("image.jpg", BytesIO(image_bytes), "image/jpeg")}
    data = {
        "message": text,
        "access_token": FB_PAGE_TOKEN,
    }
    print("[agent] Posting to Facebook...")
    resp = requests.post(url, files=files, data=data, timeout=30)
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

    post_text, quote_text, artist = generate_post(category)

    print("\n── POST PREVIEW ──────────────────────────────")
    print(post_text)
    print(f"── QUOTE: {quote_text}")
    print(f"── ARTIST: {artist}")
    print("───────────────────────────────────────────────\n")

    is_community_question = category == "community_question"
    image_bytes = get_image(artist, quote_text, is_community_question)

    post_to_facebook(post_text, image_bytes)
    print("[agent] Done ✓")

if __name__ == "__main__":
    main()
