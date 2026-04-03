"""
Rock Daily - Automatic Facebook Post Agent v5
Fixes:
- Real current news via Gemini Google Search (smarter prompt avoids refusals)
- Post word count enforced in code (no more cut-off captions)
- Headline cleaned of trailing punctuation/commas
- Wikimedia image search improved: skips logos/SVGs, tries multiple queries
- Falls back gracefully to quote card
"""

import os, json, re, requests, textwrap
from datetime import datetime
from io import BytesIO

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    raise SystemExit("Pillow not installed.")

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

# ── 7-day rotation ─────────────────────────────────────────────────────────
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
You manage a rock music Facebook page. Write like a passionate, knowledgeable rock fan.
Never write vague hype. Be specific: name the artist, album, year, fact.

GOOD examples:
"Mick Jagger turns 82 today. Over 60 years fronting the Stones, recorded 'Exile on Main St.' \
at 28, and somehow still performs like he's 30. What's your favourite Stones album? 🎸"

"AC/DC just confirmed they're back in the studio with Brian Johnson and Angus Young. \
After 'Power Up' in 2020 and everything they've been through — Malcolm's passing, \
Brian's hearing — this is genuinely exciting. Are you ready for another AC/DC record? 🤘"

"Is there a better debut album than Van Halen's first record? \
Eddie's tone, David Lee Roth's energy, 'Eruption' — all on a debut. Change my mind. 🎸"

BAD examples (never write like this):
"Hold onto your hats, rockers! Whispers have turned into full-blown roars!"
"Today we celebrate a legend who gave us so much amazing music!"
"Big news is shaking the rock world today!"

Hard rules:
- Max 150 words for the POST. Count carefully. Stop before 150 words.
- 40-70 words for community questions.
- End every post with a direct question.
- No hashtags, no URLs, no other platform mentions.
- Only state facts you are confident are true.
- Classic rock (60s-90s) priority. Modern rock only when genuinely big news.
- English only. 1-3 emojis max.

Output format — return EXACTLY this, nothing else before POST: or after the ARTIST: line:

POST:
<complete Facebook post, max 150 words, must be a complete sentence at the end>

HEADLINE:
<bold 4-7 word image card headline — no trailing comma or punctuation>

ARTIST:
<main artist/band name, or NONE for community questions>
"""

# ── Category prompts ───────────────────────────────────────────────────────
PROMPTS = {
    "latest_news": """\
Search for real rock music news from the past 7 days.
Focus on classic rock legends: Led Zeppelin, Rolling Stones, AC/DC, Pink Floyd, \
Metallica, Guns N Roses, Nirvana, Pearl Jam, The Who, Queen, Aerosmith, Black Sabbath, \
Bruce Springsteen, David Bowie, Foo Fighters, Red Hot Chili Peppers, U2.
Pick the most recent and genuinely newsworthy story.
Write a complete Facebook post (max 150 words) ending with a fan question.
If you cannot find news from the past 7 days with confidence, write about \
a notable upcoming anniversary or event instead — but say so clearly in the post.""",

    "community_question": """\
Write a rock fan debate question. Be specific and spicy. Under 70 words.
Good angles: best debut album, most underrated guitarist of a specific decade,
rank these 3 bands, worst band break-up, most iconic riff, best live band ever,
album that defined your youth, which era of [band] was best.
Sound like a real fan, not a host. ARTIST: NONE""",

    "birthday_or_death": """\
Today is {today}.
Find a famous rock musician whose birthday is today OR who died on this date any year.
Prioritise classic rock legends (60s-90s).
Birthday post: state exact age, name their most iconic album or song, ask a fan question.
Death post: state year they died and age at death, name their greatest contribution, \
invite fans to share a memory.
Be specific. Max 150 words.""",

    "album_or_tour": """\
Search for a real recent rock announcement from the past 2-3 weeks: \
new album, classic album reissue/anniversary, major tour, or reunion tour.
Prioritise classic or legacy artists.
Name the specific album or tour, include a date if known, \
explain why it matters to rock history in one sentence, ask if fans are excited.
Max 150 words.""",

    "in_memoriam": """\
Today is {today}.
Pick whichever is stronger:
A) A rock legend who died on this date any year — tribute their legacy, name their most iconic \
work, invite fans to share a memory or song.
B) A fascinating "on this day in rock history" fact — legendary album release, iconic concert, \
pivotal moment. Make it nostalgic and exciting.

Rock history context from classicbands.com for today:
{history}

Use these if accurate. Otherwise use your own knowledge. Be specific: name albums, years, venues.
Max 150 words.""",
}


# ── Helpers ────────────────────────────────────────────────────────────────
def enforce_word_limit(text: str, limit: int = 150) -> str:
    """Truncate at the last complete sentence within the word limit."""
    words = text.split()
    if len(words) <= limit:
        return text
    # Take first `limit` words, then cut back to last sentence boundary
    truncated = " ".join(words[:limit])
    for punct in ["?", "!", "."]:
        last = truncated.rfind(punct)
        if last > len(truncated) // 2:
            return truncated[:last + 1]
    return truncated


def clean_headline(headline: str) -> str:
    """Remove trailing commas, periods, colons from headline."""
    return re.sub(r"[,.:;]+$", "", headline.strip())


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
    return "\n".join(snippets[:6]) if snippets else "(no history data found)"


# ── Gemini call ────────────────────────────────────────────────────────────
def generate_post(category: str) -> tuple:
    today_str = datetime.now().strftime("%A, %d %B %Y")
    prompt = PROMPTS[category].replace("{today}", today_str)
    if category == "in_memoriam":
        prompt = prompt.replace("{history}", fetch_rock_history())

    # Use Google Search for news-based categories
    use_search = category in ("latest_news", "album_or_tour", "birthday_or_death")

    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
        "contents": [{"parts": [{"text": f"Today is {today_str}.\n\n{prompt}"}]}],
        "generationConfig": {"maxOutputTokens": 900, "temperature": 0.8},
    }
    if use_search:
        payload["tools"] = [{"google_search": {}}]

    print(f"[agent] Calling Gemini (search={'yes' if use_search else 'no'}) — {category}")
    r = requests.post(GEMINI_URL,
                      headers={"Content-Type": "application/json"},
                      data=json.dumps(payload), timeout=90)
    r.raise_for_status()
    data = r.json()

    try:
        raw = "".join(
            p.get("text", "")
            for p in data["candidates"][0]["content"]["parts"]
        ).strip()
    except (KeyError, IndexError):
        raise ValueError(f"Bad Gemini response: {data}")

    print(f"[agent] Raw output:\n{raw}\n")

    # Parse sections
    post_m = re.search(r"POST:\s*(.*?)(?=\n\s*HEADLINE:|\n\s*ARTIST:|$)", raw, re.DOTALL | re.IGNORECASE)
    head_m = re.search(r"HEADLINE:\s*(.*?)(?=\n\s*ARTIST:|$)", raw, re.DOTALL | re.IGNORECASE)
    art_m  = re.search(r"ARTIST:\s*(.+)", raw, re.IGNORECASE)

    post_text = post_m.group(1).strip() if post_m else ""
    headline  = head_m.group(1).strip() if head_m else ""
    artist    = art_m.group(1).strip()  if art_m  else "NONE"

    # Fallbacks
    if not post_text:
        post_text = re.split(r"HEADLINE:|ARTIST:", raw, flags=re.IGNORECASE)[0]
        post_text = re.sub(r"^POST:\s*", "", post_text, flags=re.IGNORECASE).strip()
    if not headline:
        headline = re.split(r"[.!?]", post_text)[0][:60].strip()

    # Clean up
    post_text = re.sub(r"^POST:\s*", "", post_text, flags=re.IGNORECASE).strip()
    headline  = clean_headline(re.sub(r"^HEADLINE:\s*", "", headline, flags=re.IGNORECASE))

    # Enforce word limit
    post_text = enforce_word_limit(post_text, 150)

    if len(post_text) < 20:
        raise ValueError(f"Gemini returned unusable content:\n{raw}")

    print(f"[agent] Post ({len(post_text.split())} words): {post_text[:100]}...")
    print(f"[agent] Headline: '{headline}' | Artist: {artist}")
    return post_text, headline, artist


# ── Wikimedia — improved to skip logos ────────────────────────────────────
def fetch_wikimedia_image(artist: str):
    """
    Try multiple search terms. Skip SVGs, logos, and non-photo images.
    Prefer images with 'photo', 'concert', 'live', or artist name in filename.
    """
    search_terms = [
        artist,
        f"{artist} band",
        f"{artist} concert",
    ]
    skip_keywords = ["logo", "svg", "wordmark", "icon", "symbol", "flag",
                     "signature", "text", "album", "cover", "artwork", "seal"]

    for term in search_terms:
        try:
            # Use allimages search to find actual photos
            r = requests.get("https://en.wikipedia.org/w/api.php", timeout=10, params={
                "action": "query", "format": "json",
                "prop": "images", "titles": term,
                "redirects": 1, "imlimit": 20,
            })
            pages = r.json().get("query", {}).get("pages", {})
            image_titles = []
            for page in pages.values():
                for img in page.get("images", []):
                    title = img.get("title", "")
                    tl = title.lower()
                    if any(k in tl for k in skip_keywords):
                        continue
                    if tl.endswith(".svg"):
                        continue
                    if tl.endswith((".jpg", ".jpeg", ".png")):
                        image_titles.append(title)

            # Get URLs for candidate images
            if image_titles:
                r2 = requests.get("https://en.wikipedia.org/w/api.php", timeout=10, params={
                    "action": "query", "format": "json",
                    "prop": "imageinfo", "iiprop": "url|size",
                    "titles": "|".join(image_titles[:5]),
                })
                img_pages = r2.json().get("query", {}).get("pages", {})
                best_url = None
                best_size = 0
                for p in img_pages.values():
                    ii = p.get("imageinfo", [{}])[0]
                    url = ii.get("url", "")
                    size = ii.get("width", 0) * ii.get("height", 0)
                    if url and size > best_size:
                        best_url = url
                        best_size = size

                if best_url:
                    img_r = requests.get(best_url, timeout=15)
                    if img_r.status_code == 200:
                        print(f"[image] Wikimedia OK: {best_url.split('/')[-1]}")
                        return img_r.content

        except Exception as e:
            print(f"[image] Wikimedia attempt failed for '{term}': {e}")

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

    for i in range(0, W + H, 18):
        draw.line([(i, 0), (0, i)], fill=(18, 18, 18), width=1)

    draw.rectangle([(0, 0), (10, H)], fill=(200, 0, 0))

    try:
        font_xl = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 68)
        font_md = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 28)
        font_sm = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 22)
    except Exception:
        font_xl = font_md = font_sm = ImageFont.load_default()

    wrapped = textwrap.fill(headline, width=22)
    lines   = wrapped.split("\n")
    line_h  = 82
    total_h = len(lines) * line_h
    y_start = (H - total_h) // 2 - 40
    for i, line in enumerate(lines):
        draw.text((70, y_start + i * line_h), line, font=font_xl, fill=(255, 255, 255))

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

    print("\n── FINAL POST ─────────────────────────────────────")
    print(post_text)
    print(f"\nWord count : {len(post_text.split())}")
    print(f"Headline   : {headline}")
    print(f"Artist     : {artist}")
    print("───────────────────────────────────────────────────\n")

    is_community = (category == "community_question")
    image_bytes  = get_image(artist, headline, is_community)
    post_to_facebook(post_text, image_bytes)
    print("[agent] Done ✓")


if __name__ == "__main__":
    main()
