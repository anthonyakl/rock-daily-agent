"""
Rock Daily - Automatic Facebook Post Agent v4
- Gemini 2.5 Flash (free tier), no Google Search tool (avoids refusals)
- Image: Wikimedia → Last.fm → MusicBrainz → styled quote card
- Quote card shows a bold meaningful headline, not a caption excerpt
- Scrapes classicbands.com for today-in-rock-history context
- Posts to Facebook with image in a single API call
"""

import os, json, re, requests, textwrap
from datetime import datetime
from io import BytesIO

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    raise SystemExit("Pillow not installed. Run: pip install Pillow")

try:
    from bs4 import BeautifulSoup
    BS4_AVAILABLE = True
except ImportError:
    BS4_AVAILABLE = False

# ── Secrets ────────────────────────────────────────────────────────────────
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID     = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN  = os.environ["FB_PAGE_TOKEN"]
LASTFM_API_KEY = os.environ.get("LASTFM_API_KEY", "")

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent?key=" + GEMINI_API_KEY
)

# ── 7-day content rotation ─────────────────────────────────────────────────
CATEGORIES = [
    "latest_news",
    "community_question",
    "latest_news",
    "birthday_or_death",
    "album_or_tour",
    "community_question",
    "in_memoriam",
]

# ── System prompt ──────────────────────────────────────────────────────────
SYSTEM_INSTRUCTION = """\
You manage a rock music Facebook page. Your posts are written like a knowledgeable rock fan,
not a journalist or a bot. You are direct, specific, passionate, and never vague.

Style rules — study these examples carefully:

GOOD post (news):
"AC/DC just confirmed they're back in the studio working on a follow-up to 'Power Up'. 
Brian Johnson, Angus Young, and the crew — all in. No release date yet but the fact 
that it's happening at all after everything they've been through is wild. 
Are you ready for another AC/DC album? 🤘"

BAD post (news):
"Hold onto your hats, rockers! Whispers have turned into full-blown roars about something big!"

GOOD post (birthday):
"Mick Jagger turns 82 today. The man fronted the Rolling Stones for over 60 years, 
recorded 'Exile on Main St.' at 28, and somehow still performs like he's 30. 
What's your favourite Stones album? 🎸"

BAD post (birthday):
"Today we celebrate a rock legend who has given us so much amazing music over the decades!"

GOOD community question:
"Is there a better debut album than Van Halen's first record? 
Eddie's tone, David Lee Roth's energy, 'Eruption' — all on a debut. 
Change my mind. 🎸"

BAD community question:
"What do you think about rock music? Share your thoughts below!"

Strict rules:
- Be specific. Name the artist, album, year, fact. Never be vague or use hype without substance.
- 80–180 words for news/birthday/tour posts. 40–80 words for community questions.
- 1–3 emojis max (🎸 🤘 🔥 only).
- End every post with a direct question to fans.
- No hashtags. No URLs. No other platform mentions.
- Only state facts you are confident are accurate.
- Classic rock (60s–90s) is the priority.
- English only.

Output format — return EXACTLY this structure, nothing before POST: and nothing after the ARTIST: line:

POST:
<full Facebook post text>

HEADLINE:
<bold 4–8 word image card headline, e.g. "Ozzy turns 76 today 🎸" or "Best debut album ever?">

ARTIST:
<main artist/band name, or NONE for community questions>
"""

# ── Prompts per category ───────────────────────────────────────────────────
PROMPTS = {
    "latest_news": """\
Write a Facebook post about a real rock music news story from the past week.
Prioritise classic rock legends (Led Zeppelin, Rolling Stones, AC/DC, Pink Floyd,
Metallica, Guns N' Roses, Nirvana, Pearl Jam, The Who, Queen, Aerosmith, etc.).
Name the artist, describe the specific news concretely, end with a fan question.
Only use facts you are confident are accurate and recent.""",

    "community_question": """\
Write a short punchy debate question for rock fans. Make it specific and spicy enough to spark comments.
Good angles: best debut album, most underrated guitarist of a specific decade,
rank these 3 bands, worst band break-up, most iconic riff, which era of a band was best.
Under 80 words. Sound like a real fan, not a host.
ARTIST: NONE""",

    "birthday_or_death": """\
Today is {today}.
Find a famous rock musician whose birthday is today OR who died on this date (any year).
Prioritise classic rock legends (60s–90s).
For a birthday: state their exact age, name their most iconic album or song, end with a fan question.
For a death: state the year they died and their age at death, name their greatest contribution, 
invite fans to share a memory. Be concrete and specific.""",

    "album_or_tour": """\
Write a post about a real recent rock announcement — new album, classic album reissue,
anniversary edition, major tour, or reunion tour — from the past 2–3 weeks.
Prioritise classic or legacy artists. Name the specific album or tour, give a date if known,
explain in one sentence why it matters to rock history, ask fans if they are excited.""",

    "in_memoriam": """\
Today is {today}.
Choose whichever has the stronger story:
A) A rock legend who died on this date any year — tribute their legacy, name their most iconic work,
   invite fans to share a favourite memory or song.
B) A fascinating "on this day in rock history" fact for today — legendary album release, iconic concert,
   pivotal rock moment. Make it feel exciting and nostalgic.

Rock history context from classicbands.com for today:
{history}

Use these facts if they are accurate and interesting. Be specific — name albums, years, venues.""",
}


# ── classicbands.com scraper ───────────────────────────────────────────────
def fetch_rock_history() -> str:
    if not BS4_AVAILABLE:
        return "(no history data available)"
    today = datetime.now()
    month_day = today.strftime("%B %d").replace(" 0", " ")
    snippets = []
    headers = {"User-Agent": "Mozilla/5.0"}
    for url in ["https://www.classicbands.com/history.html",
                "https://www.classicbands.com/trivia.html"]:
        try:
            r = requests.get(url, headers=headers, timeout=10)
            if r.status_code != 200:
                continue
            lines = BeautifulSoup(r.text, "html.parser").get_text("\n").splitlines()
            for i, line in enumerate(lines):
                if month_day.lower() in line.lower():
                    snippets.append(" ".join(lines[max(0, i-1):i+4]).strip())
        except Exception:
            continue
    return "\n".join(snippets[:6]) if snippets else "(no history data found for today)"


# ── Gemini call ────────────────────────────────────────────────────────────
def generate_post(category: str) -> tuple:
    """Returns (post_text, headline, artist)"""
    today_str = datetime.now().strftime("%A, %d %B %Y")
    prompt = PROMPTS[category].replace("{today}", today_str)
    if category == "in_memoriam":
        prompt = prompt.replace("{history}", fetch_rock_history())

    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "maxOutputTokens": 800,
            "temperature": 0.85,
        },
    }

    print(f"[agent] Calling Gemini — category: {category}")
    r = requests.post(GEMINI_URL,
                      headers={"Content-Type": "application/json"},
                      data=json.dumps(payload), timeout=60)
    r.raise_for_status()
    data = r.json()

    try:
        raw = "".join(
            p.get("text", "")
            for p in data["candidates"][0]["content"]["parts"]
        ).strip()
    except (KeyError, IndexError):
        raise ValueError(f"Bad Gemini response: {data}")

    print(f"[agent] Raw Gemini output:\n{raw}\n")

    # Parse structured sections
    post_match     = re.search(r"POST:\s*(.*?)(?:\n\s*HEADLINE:|\n\s*ARTIST:|$)", raw, re.DOTALL | re.IGNORECASE)
    headline_match = re.search(r"HEADLINE:\s*(.*?)(?:\n\s*ARTIST:|$)", raw, re.DOTALL | re.IGNORECASE)
    artist_match   = re.search(r"ARTIST:\s*(.+)", raw, re.IGNORECASE)

    post_text = post_match.group(1).strip() if post_match else ""
    headline  = headline_match.group(1).strip() if headline_match else ""
    artist    = artist_match.group(1).strip() if artist_match else "NONE"

    # Fallbacks if parsing fails
    if not post_text:
        post_text = re.split(r"HEADLINE:|ARTIST:", raw, flags=re.IGNORECASE)[0].strip()
        post_text = re.sub(r"^POST:\s*", "", post_text, flags=re.IGNORECASE).strip()
    if not headline:
        headline = re.split(r"[.!?]", post_text)[0][:60].strip()
    if not post_text or len(post_text) < 20:
        raise ValueError(f"Gemini returned unusable content:\n{raw}")

    # Strip any leftover label artifacts from post text
    post_text = re.sub(r"^POST:\s*", "", post_text, flags=re.IGNORECASE).strip()
    headline  = re.sub(r"^HEADLINE:\s*", "", headline, flags=re.IGNORECASE).strip()

    print(f"[agent] Post ({len(post_text)} chars): {post_text[:100]}...")
    print(f"[agent] Headline: {headline} | Artist: {artist}")
    return post_text, headline, artist


# ── Image fetchers ─────────────────────────────────────────────────────────
def fetch_wikimedia_image(artist: str):
    try:
        r = requests.get("https://en.wikipedia.org/w/api.php", timeout=10, params={
            "action": "query", "format": "json", "prop": "pageimages",
            "piprop": "original", "titles": artist, "redirects": 1,
        })
        for page in r.json().get("query", {}).get("pages", {}).values():
            url = page.get("original", {}).get("source", "")
            if url and url.lower().endswith((".jpg", ".jpeg", ".png")):
                img = requests.get(url, timeout=15)
                if img.status_code == 200:
                    print("[image] Wikimedia OK")
                    return img.content
    except Exception as e:
        print(f"[image] Wikimedia failed: {e}")
    return None

def fetch_lastfm_image(artist: str):
    if not LASTFM_API_KEY:
        return None
    try:
        r = requests.get("http://ws.audioscrobbler.com/2.0/", timeout=10, params={
            "method": "artist.getinfo", "artist": artist,
            "api_key": LASTFM_API_KEY, "format": "json",
        })
        for img in reversed(r.json().get("artist", {}).get("image", [])):
            url = img.get("#text", "")
            if url and "2a96cbd8b46e442fc41c2b86b821562f" not in url:
                ir = requests.get(url, timeout=15)
                if ir.status_code == 200:
                    print("[image] Last.fm OK")
                    return ir.content
    except Exception as e:
        print(f"[image] Last.fm failed: {e}")
    return None

def fetch_musicbrainz_image(artist: str):
    try:
        headers = {"User-Agent": "RockDailyAgent/1.0"}
        r = requests.get(
            f"https://musicbrainz.org/ws/2/artist/?query={requests.utils.quote(artist)}&fmt=json&limit=1",
            headers=headers, timeout=10)
        artists = r.json().get("artists", [])
        if not artists:
            return None
        mbid = artists[0].get("id", "")
        if not mbid:
            return None
        r2 = requests.get(f"https://webservice.fanart.tv/v3/music/{mbid}?api_key=nokey",
                          headers=headers, timeout=10)
        thumbs = r2.json().get("artistthumb", [])
        if thumbs:
            ir = requests.get(thumbs[0]["url"], timeout=15)
            if ir.status_code == 200:
                print("[image] MusicBrainz/fanart OK")
                return ir.content
    except Exception as e:
        print(f"[image] MusicBrainz failed: {e}")
    return None


# ── Quote card ─────────────────────────────────────────────────────────────
def create_quote_card(headline: str, is_community: bool = False) -> bytes:
    W, H = 1200, 630
    img  = Image.new("RGB", (W, H), (10, 10, 10))
    draw = ImageDraw.Draw(img)

    # Subtle diagonal texture
    for i in range(0, W + H, 18):
        draw.line([(i, 0), (0, i)], fill=(18, 18, 18), width=1)

    # Left red bar
    draw.rectangle([(0, 0), (10, H)], fill=(200, 0, 0))

    # Fonts
    try:
        font_xl = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 68)
        font_md = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 28)
        font_sm = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 22)
    except Exception:
        font_xl = font_md = font_sm = ImageFont.load_default()

    # Headline — vertically centred
    wrapped = textwrap.fill(headline, width=22)
    lines   = wrapped.split("\n")
    line_h  = 82
    total_h = len(lines) * line_h
    y_start = (H - total_h) // 2 - 40
    for i, line in enumerate(lines):
        draw.text((70, y_start + i * line_h), line, font=font_xl, fill=(255, 255, 255))

    # Bottom bar
    draw.rectangle([(0, H - 80), (W, H)], fill=(20, 0, 0))
    label = "DROP YOUR ANSWER BELOW" if is_community else "ROCK DAILY"
    draw.text((70, H - 52), label, font=font_md, fill=(200, 0, 0))
    draw.text((W - 240, H - 48),
              datetime.now().strftime("%B %d, %Y"),
              font=font_sm, fill=(90, 90, 90))

    buf = BytesIO()
    img.save(buf, format="JPEG", quality=93)
    return buf.getvalue()


# ── Image selector ─────────────────────────────────────────────────────────
def get_image(artist: str, headline: str, is_community: bool) -> bytes:
    if not is_community and artist.upper() != "NONE":
        for fn in [fetch_wikimedia_image, fetch_lastfm_image, fetch_musicbrainz_image]:
            img = fn(artist)
            if img:
                return img
        print("[image] No photo found — using quote card")
    else:
        print("[image] Community question — using quote card")
    return create_quote_card(headline, is_community)


# ── Facebook ───────────────────────────────────────────────────────────────
def post_to_facebook(text: str, image_bytes: bytes) -> str:
    url   = f"https://graph.facebook.com/v19.0/{FB_PAGE_ID}/photos"
    files = {"source": ("image.jpg", BytesIO(image_bytes), "image/jpeg")}
    data  = {"message": text, "access_token": FB_PAGE_TOKEN}
    r     = requests.post(url, files=files, data=data, timeout=30)
    res   = r.json()
    if "id" in res:
        print(f"[facebook] Posted! ID: {res['id']}")
        return res["id"]
    raise RuntimeError(f"Facebook failed: {res.get('error', {}).get('message', str(res))}")


# ── Main ───────────────────────────────────────────────────────────────────
def main():
    print(f"[agent] Starting — {datetime.now().strftime('%Y-%m-%d %H:%M UTC')}")
    day_of_year = datetime.now().timetuple().tm_yday
    category    = CATEGORIES[day_of_year % len(CATEGORIES)]
    print(f"[agent] Category: {category}")

    post_text, headline, artist = generate_post(category)

    print("\n── FINAL POST ────────────────────────────────")
    print(post_text)
    print(f"\nHeadline : {headline}")
    print(f"Artist   : {artist}")
    print("──────────────────────────────────────────────\n")

    is_community = (category == "community_question")
    image_bytes  = get_image(artist, headline, is_community)
    post_to_facebook(post_text, image_bytes)
    print("[agent] Done ✓")


if __name__ == "__main__":
    main()
