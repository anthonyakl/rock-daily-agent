"""
Rock Daily - Automatic Facebook Post Agent

November 2026 update:
  - Both pages post Deadikace articles only (outside outlets removed; mixing
    them caused the repeated Metallica Sphere / Aerosmith posts).
  - Engagement scoring picks the strongest fresh article and skips weak topics.
  - Captions: hook leads with the biggest name and any controversy, body
    teases instead of telling everything (3-4 sentences, ~55-100 words).
  - US (New York time) schedule with off-peak minutes and a 30-minute spacing
    guard; link comment after 60 seconds instead of 5 minutes.
  - Birthday / tribute posts live in birthday_agent.py.

Same architecture, same Gemini model/API, same hosting and Facebook posting
code as before. Only the four problem areas below were changed.

Changes on top of v18:

1. DEADIKACE IS NOW A HARD PRIORITY, ENFORCED IN CODE
   Article selection no longer happens inside the Gemini prompt. The code
   picks the article itself (choose_article) and Gemini is only asked to
   write a caption for that one article. Deadikace uses only its Latest News
   pool, allowlisted artists, and a strict five-day publication-age limit.
   External sources are never considered for Deadikace.

2. CAPTION REWRITE
   New prompt + a real validation layer (clean_caption / _validate_caption):
   no headline paste, no verbatim excerpt copying, no generic reader
   questions, no engagement CTA, no hashtags, no URLs, 3-5 sentences,
   ~70-130 words. Article excerpts are scrubbed of scraped boilerplate
   (newsletter/affiliate/nav/related text) before they ever reach Gemini.
   If every Gemini attempt fails, the agent NEVER publishes raw scraped
   body text: it builds a minimal headline-only structured fallback, and
   aborts the run if even that is not usable.
   For Deadikace articles only, "Read the full story in the comments
   below" is appended programmatically after caption generation.

3. SEMANTIC STORY DEDUPLICATION
   Exact-URL history is kept. On top of it, the history file now also
   stores each posted article's title, and a story fingerprint comparison
   (shared entity + significant-token containment) blocks the same
   underlying news story arriving later from a different publisher with
   different wording, while still allowing genuinely new developments
   about the same artist.

5. FIXES FROM THE FIRST LIVE RUN (see the run log for 2026-08-16)
   - Gemini was returning 404 for the hardcoded gemini-2.5-flash endpoint on
     every attempt, so EVERY caption was coming from the fallback path, not
     from the model. The model is now resolved at runtime by asking the API
     which models the key can use (resolve_gemini_endpoint), with GEMINI_MODEL
     available to pin one manually.
   - The caption fallback is GONE. It published the raw scraped title, which
     on some sites is the headline and standfirst glued together with no
     punctuation. A Gemini failure now aborts the run and posts nothing.
   - Listing-page link text often contains headline + standfirst with no
     separator. Titles are now split (split_headline_from_standfirst) and then
     replaced outright by the article page's own og:title/h1.
   - Source listing pages are retried (SOURCE_FETCH_ATTEMPTS) and an
     unreachable Deadikace now ABORTS the run instead of silently handing the
     post to an external publisher (assert_priority_source_usable). "Deadikace
     had nothing recent" and "Deadikace never answered" are no longer the same
     thing.
   - git pull --rebase --autostash, which was failing every run.

4. IMAGE SELECTION RULES
   Page A keeps its existing image pipeline. Deadikace now uses the supplied
   A/B/C frames: A for one horizontal image, B for one square image, and C
   for one vertical image or the existing vertical/collage compositions.
   The horizontal photo in A is slightly enlarged and edge-cropped; the
   existing collage composition is otherwise kept unchanged.
"""

import os, json, re, requests, random, subprocess, math, unicodedata, time
from datetime import datetime, timedelta, timezone
from io import BytesIO
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFilter

GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN = os.environ["FB_PAGE_TOKEN"]
FB_PAGE_ID_DEADIKACE = os.environ["FB_PAGE_ID_DEADIKACE"]
FB_PAGE_TOKEN_DEADIKACE = os.environ["FB_PAGE_TOKEN_DEADIKACE"]
TARGET_PAGE = os.environ.get("TARGET_PAGE", "A")
MANUAL_ARTICLE_URL = os.environ.get("MANUAL_ARTICLE_URL", "").strip()
WP_API_BASE_URL = os.environ.get("WP_API_BASE_URL", "").rstrip("/")
WP_PROXY_TOKEN = os.environ.get("WP_PROXY_TOKEN", "")

PAGE_A = "A"
PAGE_DEADIKACE = "DEADIKACE"


def is_deadikace_target(target_page=None):
    """Keeps the legacy "anything except A" page routing compatible."""
    return (TARGET_PAGE if target_page is None else target_page) != PAGE_A

# ── Gemini endpoint resolution ─────────────────────────────────────────────
# The hardcoded gemini-2.5-flash endpoint began returning 404 (Google retires
# model aliases over time), and because the agent had a caption fallback, that
# failure was silent: every run quietly published a fallback caption instead
# of a generated one. Rather than hardcode another name that can rot the same
# way, ask the API which models this key can actually use and pick the best
# available one. Set the GEMINI_MODEL env var to pin a specific model.
GEMINI_HOST = "https://generativelanguage.googleapis.com"
GEMINI_API_VERSIONS = ["v1beta", "v1"]
GEMINI_MODEL_OVERRIDE = os.environ.get("GEMINI_MODEL", "").strip()

# Ordered preference — the first pattern that matches an available model wins.
GEMINI_MODEL_PREFERENCE = [
    "gemini-2.5-flash",
    "gemini-flash-latest",
    # gemini-2.5-flash started returning 404 in November 2026 and the agent
    # fell through to the much weaker flash-lite, which kept copying article
    # sentences. Prefer the current full flash model before any lite model.
    "gemini-3-flash",
    "gemini-2.0-flash",
    "gemini-2.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-2.5-pro",
    "gemini-pro-latest",
    "flash",
    "gemini",
]

# Probed even when the catalogue is empty or lists models the key cannot call.
GEMINI_FALLBACK_CANDIDATES = [
    "gemini-2.5-flash",
    "gemini-flash-latest",
    "gemini-2.0-flash",
    "gemini-2.0-flash-001",
    "gemini-2.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-1.5-flash",
    "gemini-pro-latest",
]

# Each probe is one tiny HTTP call, so cap how many we make per API version.
GEMINI_MAX_PROBES = 8
GEMINI_PROBE_TIMEOUT = 30
GEMINI_FAILOVER_MAX_PROBES = 6

# Models that exist but cannot write a caption. "image" must be here as well
# as "imagen": gemini-2.5-flash-image is an IMAGE generation model, and it was
# selected once because it partially matches the "gemini-2.5-flash" preference
# and answered a probe with 429.
GEMINI_MODEL_EXCLUDE = (
    "embedding", "aqa", "imagen", "image", "veo", "video", "tts", "audio",
    "vision", "live", "computer-use", "robotics", "customtools", "dialog",
)

_gemini_endpoint_cache = None
_gemini_failover_endpoint_cache = None

SCRAPE_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept-Language": "en-US,en;q=0.9",
}

DEADIKACE_PUBLIC_HOME_URL = "https://deadikace.com/"
# Do not include homepage hero slides here.  The hero carousel can contain
# Features/Flashback stories when the category archive is unavailable; only
# the dedicated news-card markup belongs to the Latest News pool.
DEADIKACE_LATEST_NEWS_SELECTOR = "a.dk-news__card"
# Below this many articles, the scraper also reads the same-site REST list.
DEADIKACE_MIN_POOL = 15

# Each source has its own CSS selector since sites differ in structure.
# Deadikace is listed first and is now enforced as a hard priority in
# choose_article() -- not merely as a score bonus.
SOURCES = [
    # Deadikace runs a custom theme, not stock WordPress block markup, so the
    # old wp-block-post-title selector matched nothing at all. Its dedicated
    # news-card links are the Latest News pool. Hero slides, feature cards,
    # birthday widgets, and history rows are deliberately excluded.
    #
    # Since November 2026 BOTH Facebook pages publish Deadikace articles only.
    # Mixing outside outlets (Loudwire, Rolling Stone, Louder, UCR) is what
    # produced the repeated Metallica Sphere / Aerosmith Hollywood Bowl posts:
    # the same event arrived again and again under different headlines.
    ("Deadikace", "https://deadikace.com/category/rock-music-trends/",
     DEADIKACE_LATEST_NEWS_SELECTOR + ", h2.entry-title a, h3.entry-title a"),
]

# The one source that always wins when it has anything eligible.
PRIORITY_SOURCE = "Deadikace"

# Kept for ordering purposes. It no longer decides anything on its own:
# Deadikace priority is enforced structurally in choose_article().
SOURCE_PRIORITY = {
    "Deadikace": 1000,
}

_deadikace_post_cache = {}

DATA_FILE_A = "posted_articles_A.json"
DATA_FILE_DEADIKACE = "posted_articles_DEADIKACE.json"

# Deadikace's Facebook feed is deliberately narrower than Page A. It only
# selects allowlisted artists from Latest News, preferring the newest stories
# from the last three days and never accepting a story older than five days.
DEADIKACE_PRIMARY_AGE_DAYS = 3
DEADIKACE_FALLBACK_AGE_DAYS = 5

# Minimum number of days that must pass before an article can be
# re-selected. This is a HARD exclusion, not just a tiebreaker.
COOLDOWN_DAYS = 4

# Articles older than this are never selected, unless literally nothing
# scraped from any source is within this window.
MAX_ARTICLE_AGE_DAYS = 5

# How far back the semantic (same-story-different-publisher) check looks.
# Older entries are ignored so a genuine anniversary/follow-up story a
# long time later is still allowed through.
STORY_DEDUP_DAYS = 30

# Minimum containment of significant tokens for two headlines to be
# treated as the SAME underlying story (they must also share an entity).
STORY_SIMILARITY_THRESHOLD = 0.55
STORY_MIN_SHARED_TOKENS = 4

# How many candidates we are willing to open (one HTTP request each)
# while looking for an eligible article in each pool.
DEADIKACE_SCAN_LIMIT = 12
EXTERNAL_SCAN_LIMIT = 15

# Source listing pages are retried before a source is declared unreachable.
# One 15s attempt was previously enough for a single connect timeout to
# empty the Deadikace pool and silently hand the post to another publisher.
SOURCE_FETCH_ATTEMPTS = 3
SOURCE_FETCH_TIMEOUTS = [(10, 20), (15, 30), (20, 45)]  # (connect, read)
SOURCE_RETRY_WAITS = [5, 15]

# The public WordPress REST endpoint is still Deadikace's own source. It is
# used only as a same-site recovery path when the HTML front page is
# temporarily unreachable or its theme selector returns no cards.
DEADIKACE_PUBLIC_API_BASE_URL = "https://deadikace.com"
DEADIKACE_LATEST_NEWS_CATEGORY_SLUG = "rock-music-trends"

# Target vertical canvas for Facebook feed images (3:4 portrait)
IMG_TARGET_W = 1080
IMG_TARGET_H = 1440

# Branding for the image template -- matched to the logo's own colors
BRAND_BG_COLOR = (8, 8, 8)          # near-black, matches logo background
ACCENT_COLOR = (200, 30, 34)        # red accent (matches logo's red band)
CORE_COLOR = (255, 140, 120)        # hot bright core of the lightning bolt
RMN_LOGO_PATH = os.environ.get("LOGO_PATH", "assets/logo.png")
DEADIKACE_LOGO_PATH = os.environ.get("DEADIKACE_LOGO_PATH", "brand_logo.png")
# Deadikace-only supplied Facebook frames. Page A keeps its existing renderer.
DEADIKACE_TEMPLATE_A_PATH = os.environ.get(
    "DEADIKACE_TEMPLATE_A_PATH", "assets/deadikace/template_a.png"
)
DEADIKACE_TEMPLATE_B_PATH = os.environ.get(
    "DEADIKACE_TEMPLATE_B_PATH", "assets/deadikace/template_b.png"
)
DEADIKACE_TEMPLATE_C_PATH = os.environ.get(
    "DEADIKACE_TEMPLATE_C_PATH", "assets/deadikace/template_c.png"
)
DEADIKACE_TEMPLATE_SIZE = (1122, 1402)
# Blank photo areas measured from the supplied 1122x1402 frames. Template A's
# photo band is intentionally tall and full-width: the source is enlarged to
# fill this box, cropping its sides while keeping the outer frame 4:5.
DEADIKACE_TEMPLATE_A_BOX = (0, 280, 1122, 1122)
DEADIKACE_TEMPLATE_B_BOX = (184, 324, 938, 1078)
DEADIKACE_TEMPLATE_C_BOX = (128, 180, 994, 1322)

# Page A resolves to the exact same logo path it used before. The separate
# target selects the existing Deadikace mark without changing RMN rendering.
LOGO_PATH = DEADIKACE_LOGO_PATH if is_deadikace_target() else RMN_LOGO_PATH
LOGO_BAR_HEIGHT = 220               # bottom bar reserved for the logo (template only)
ACCENT_LINE_THICKNESS = 2           # thin straight accent line, fades at edges (template only)
ZOOM_CROP_FRACTION = 0.18           # fraction of photo width trimmed to shrink black bars
LIGHTNING_SEED = 11                 # fixed seed keeps the bolt shape consistent across posts

_logo_cache = None


def _get_logo():
    global _logo_cache
    if _logo_cache is None:
        logo = Image.open(LOGO_PATH).convert("RGBA")
        if is_deadikace_target():
            # The supplied transparent artwork includes a large export canvas.
            # Trim that empty padding before sizing it so the visible mark—not
            # the canvas—matches the dimensions in the page owner's example.
            alpha_bbox = logo.getchannel("A").getbbox()
            if alpha_bbox:
                logo = logo.crop(alpha_bbox)
        _logo_cache = logo
    return _logo_cache


def _fractal_path(x0, y0, x1, y1, disp, depth, rnd):
    """Midpoint-displacement fractal path for a jagged lightning look."""
    if depth == 0:
        return [(x0, y0), (x1, y1)]
    mx, my = (x0 + x1) / 2, (y0 + y1) / 2
    dx, dy = x1 - x0, y1 - y0
    length = max((dx ** 2 + dy ** 2) ** 0.5, 1)
    nx, ny = -dy / length, dx / length
    offset = rnd.uniform(-disp, disp)
    mx += nx * offset
    my += ny * offset
    left = _fractal_path(x0, y0, mx, my, disp * 0.55, depth - 1, rnd)
    right = _fractal_path(mx, my, x1, y1, disp * 0.55, depth - 1, rnd)
    return left[:-1] + right


def _draw_bolt(draw_glow, draw_core, x0, y0, x1, y1, rnd, main_width=9, branch=True):
    path = _fractal_path(x0, y0, x1, y1, disp=max(abs(x1 - x0), abs(y1 - y0)) * 0.18, depth=5, rnd=rnd)

    draw_glow.line(path, fill=ACCENT_COLOR + (255,), width=main_width, joint="curve")
    for px, py in path:
        draw_glow.ellipse(
            [px - main_width / 2, py - main_width / 2, px + main_width / 2, py + main_width / 2],
            fill=ACCENT_COLOR + (255,),
        )

    core_w = max(2, main_width // 3)
    draw_core.line(path, fill=CORE_COLOR + (255,), width=core_w, joint="curve")

    if branch:
        n_branches = rnd.randint(1, 3)
        for _ in range(n_branches):
            idx = rnd.randint(1, len(path) - 2)
            bx, by = path[idx]
            angle_len = rnd.uniform(0.15, 0.4) * ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
            angle = rnd.uniform(-1.1, 1.1)
            main_dx, main_dy = x1 - x0, y1 - y0
            main_len = max((main_dx ** 2 + main_dy ** 2) ** 0.5, 1)
            ux, uy = main_dx / main_len, main_dy / main_len
            rx = ux * math.cos(angle) - uy * math.sin(angle)
            ry = ux * math.sin(angle) + uy * math.cos(angle)
            ex, ey = bx + rx * angle_len, by + ry * angle_len
            branch_path = _fractal_path(bx, by, ex, ey, disp=angle_len * 0.2, depth=3, rnd=rnd)
            bw = max(2, main_width // 2)
            draw_glow.line(branch_path, fill=ACCENT_COLOR + (255,), width=bw, joint="curve")
            draw_core.line(branch_path, fill=CORE_COLOR + (255,), width=max(1, bw // 3), joint="curve")


def make_lightning_bg(w, h, seed=LIGHTNING_SEED):
    """
    Dramatic, asymmetric red lightning bolt(s) with a glowing core on a
    near-black background, used to fill whatever letterboxed space
    remains above/below the zoom-cropped photo.
    """
    rnd = random.Random(seed)
    base = Image.new("RGBA", (w, h), BRAND_BG_COLOR + (255,))

    glow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    core_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    dg = ImageDraw.Draw(glow_layer)
    dc = ImageDraw.Draw(core_layer)

    # One dominant diagonal bolt, asymmetric start/end (not centered, not mirrored)
    x0, y0 = w * 0.12, -h * 0.05
    x1, y1 = w * 0.62, h * 1.05
    _draw_bolt(dg, dc, x0, y0, x1, y1, rnd, main_width=11, branch=True)

    # A second, smaller secondary bolt off to the side for asymmetry
    x0b, y0b = w * 0.78, h * 0.15
    x1b, y1b = w * 0.95, h * 0.85
    _draw_bolt(dg, dc, x0b, y0b, x1b, y1b, rnd, main_width=6, branch=True)

    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(10))
    combined = Image.alpha_composite(base, glow_layer)
    tight_glow = glow_layer.filter(ImageFilter.GaussianBlur(2))
    combined = Image.alpha_composite(combined, tight_glow)
    combined = Image.alpha_composite(combined, core_layer)

    return combined.convert("RGB")


LEGENDARY_ARTISTS = [
    "led zeppelin", "pink floyd", "eric clapton", "mark knopfler",
    "neil young", "jimmy page", "robert plant", "david gilmour",
    "roger waters", "keith richards", "mick jagger", "the rolling stones",
    "paul mccartney", "bob dylan", "bruce springsteen", "ac/dc", "metallica",
    "ozzy osbourne", "black sabbath", "deep purple", "dire straits", "the who",
    "fleetwood mac", "eagles", "aerosmith", "jimi hendrix", "cream", "the doors",
    "janis joplin", "lynyrd skynyrd", "santana", "stevie ray vaughan",
    "chuck berry", "elvis presley", "van halen", "guns n' roses", "bon jovi",
    "iron maiden", "judas priest", "motorhead", "rush", "yes", "genesis",
    "thin lizzy", "gary moore", "joe bonamassa", "jeff beck", "tina turner",
    "the kinks", "the animals", "grateful dead", "steely dan", "zz top",
]

# Dedicated Deadikace Facebook-page allowlist supplied by the page owner.
# It is intentionally separate from LEGENDARY_ARTISTS so Page A's scoring
# and selection rules remain byte-for-byte equivalent.
DEADIKACE_PAGE_ARTISTS = (
    "the beatles", "the rolling stones", "led zeppelin", "pink floyd",
    "the who", "the doors", "the eagles", "fleetwood mac",
    "creedence clearwater revival", "the kinks", "the byrds", "the animals",
    "the yardbirds", "jefferson airplane", "jefferson starship", "the band",
    "grateful dead", "lynyrd skynyrd", "steppenwolf", "the allman brothers band",
    "crosby, stills, nash & young", "the doobie brothers", "steve miller band", "zz top",
    "santana", "boston", "foreigner", "kansas",
    "styx", "reo speedwagon", "blue öyster cult", "bad company",
    "grand funk railroad", "little feat", "electric light orchestra", "three dog night",
    "blood, sweat & tears", "chicago", "traffic", "procol harum",
    "jethro tull", "bob dylan", "bruce springsteen", "tom petty",
    "neil young", "billy joel", "paul mccartney", "john lennon",
    "george harrison", "ringo starr", "rod stewart", "elton john",
    "eric clapton", "david bowie", "neil diamond", "bob seger",
    "joe walsh", "peter frampton", "don henley", "stevie nicks",
    "lindsey buckingham", "jackson browne", "warren zevon", "john mellencamp",
    "billy squier", "yes", "genesis", "king crimson",
    "rush", "emerson, lake & palmer", "gentle giant", "van der graaf generator",
    "camel", "the moody blues", "supertramp", "renaissance",
    "marillion", "uriah heep", "soft machine", "gong",
    "focus", "peter gabriel", "phil collins", "steve hackett",
    "david gilmour", "roger waters", "rick wakeman", "jon anderson",
    "robert fripp", "ian anderson", "the jimi hendrix experience", "cream",
    "13th floor elevators", "big brother and the holding company", "quicksilver messenger service", "country joe and the fish",
    "blue cheer", "the electric prunes", "the seeds", "love",
    "iron butterfly", "vanilla fudge", "the pretty things", "strawberry alarm clock",
    "moby grape", "jimi hendrix", "janis joplin", "arthur lee",
    "roky erickson", "grace slick", "country joe mcdonald", "b.b. king",
    "muddy waters", "howlin' wolf", "john lee hooker", "buddy guy",
    "albert king", "freddie king", "robert johnson", "son house",
    "lightnin' hopkins", "t-bone walker", "elmore james", "junior wells",
    "sonny boy williamson", "willie dixon", "etta james", "koko taylor",
    "big mama thornton", "memphis slim", "taj mahal", "keb' mo'",
    "bonnie raitt", "stevie ray vaughan", "johnny winter", "rory gallagher",
    "gary moore", "canned heat", "the fabulous thunderbirds", "bluesbreakers",
    "savoy brown", "ten years after", "foghat", "the j. geils band",
    "humble pie", "free", "gov't mule", "the black crowes",
    "derek and the dominos", "jeff beck", "jimmy page", "joe bonamassa",
    "peter green", "paul kossoff", "robin trower", "elvis presley",
    "chuck berry", "little richard", "buddy holly", "jerry lee lewis",
    "carl perkins", "eddie cochran", "gene vincent", "roy orbison",
    "fats domino", "bo diddley", "ritchie valens", "bill haley",
    "dion", "ricky nelson", "johnny cash", "sam cooke",
    "everly brothers", "the everly brothers", "bill haley & his comets", "the crickets",
    "the coasters", "the drifters", "the platters", "james brown",
    "parliament", "funkadelic", "sly & the family stone", "earth, wind & fire",
    "the isley brothers", "kool & the gang", "tower of power", "war",
    "commodores", "average white band", "ohio players", "cameo",
    "the meters", "rufus", "graham central station", "con funk shun",
    "rick james", "george clinton", "bootsy collins", "curtis mayfield",
    "stevie wonder", "prince", "joan baez", "joni mitchell",
    "leonard cohen", "cat stevens", "gordon lightfoot", "james taylor",
    "jim croce", "john denver", "harry chapin", "don mclean",
    "arlo guthrie", "woody guthrie", "pete seeger", "townes van zandt",
    "simon & garfunkel", "paul simon", "crosby, stills & nash", "the mamas & the papas", "america",
    "peter, paul and mary", "fairport convention", "t. rex", "marc bolan",
    "roxy music", "mott the hoople", "sweet", "slade",
    "gary glitter", "alice cooper", "guns n' roses", "new york dolls", "lou reed",
    "jobriath", "suzi quatro", "mud", "the glitter band",
    "sparks", "queen", "kiss", "aerosmith",
    "eric gales", "jerry garcia", "bob weir", "guthrie govan",
    "andy timmons", "carlos santana", "derek trucks", "john mayer",
    "joe satriani", "steve vai", "iron maiden", "metallica",
    "black sabbath", "scorpions",
    # Added Dec 2026: artists that perform best on the page (Facebook
    # results Jul-Nov 2026) and the members fans know by name.
    "deep purple", "ian gillan", "glenn hughes", "ritchie blackmore", "roger glover",
    "ian paice", "rainbow", "whitesnake", "david coverdale",
    "ozzy osbourne", "tony iommi", "geezer butler", "bill ward", "ronnie james dio",
    "robert plant", "john paul jones", "mick jagger", "keith richards",
    "ronnie wood", "charlie watts", "bill wyman", "roger daltrey", "pete townshend",
    "geddy lee", "alex lifeson", "neil peart", "billy gibbons", "dusty hill",
    "frank beard", "joan jett", "heart", "ann wilson", "nancy wilson",
    "cheap trick", "rick nielsen", "robin zander", "mark knopfler", "dire straits",
    "van halen", "eddie van halen", "alex van halen", "sammy hagar",
    "david lee roth", "ac/dc", "angus young", "brian johnson", "thin lizzy",
    "phil lynott", "toto", "steve lukather", "journey", "neal schon",
    "the cars", "tom petty and the heartbreakers", "mike campbell",
    "mickey hart", "bill kreutzmann", "gregg allman", "duane allman",
    "dickey betts", "warren haynes", "david crosby", "stephen stills",
    "graham nash", "glenn frey", "don felder", "timothy b. schmit",
    "mick fleetwood", "john mcvie", "christine mcvie", "brian may",
    "roger taylor", "freddie mercury", "jefferson airplane", "grace slick",
    "jim morrison", "robby krieger", "steven tyler", "joe perry",
    "steve winwood", "dave mason", "ginger baker", "jack bruce",
    "art garfunkel", "steven van zandt", "e street band", "willie nelson",
    "jerry lee lewis", "carl palmer", "greg lake", "keith emerson",
    "steve howe", "geoff downes", "asia", "michael giles", "bill bruford",
)

# These are deliberately explicit. The allowlist above is the primary guard,
# while these exclusions prevent a mixed headline/context from sneaking an
# unwanted subject through merely because it also mentions an allowed artist.
DEADIKACE_BLACKLISTED_ARTISTS = (
    "oasis", "yeah yeah yeahs",
)

# The article page does not expose a reliable machine-readable genre field in
# every theme response, so reject clear genre labels in the headline/excerpt.
# Heavy metal has the page-owner's named exceptions below.
DEADIKACE_BLACKLISTED_GENRES = (
    "punk rock", "post punk", "dance punk", "alternative rock",
    "garage rock", "heavy metal",
)
DEADIKACE_HEAVY_METAL_EXCEPTIONS = (
    "iron maiden", "metallica", "black sabbath", "alice cooper", "scorpions",
)


# ── Gemini endpoint resolution ─────────────────────────────────────────────
def _redact(text):
    """Keeps the API key out of logs even when it appears inside an error."""
    s = str(text)
    return s.replace(GEMINI_API_KEY, "***") if GEMINI_API_KEY else s


def _is_excluded_model(name):
    return any(bad in name for bad in GEMINI_MODEL_EXCLUDE)


def _list_gemini_models(api_version):
    """Candidate text model names advertised on this API version.

    NOTE: this is Google's public catalogue. It does NOT mean the current key
    may call them — that is what _gemini_probe is for.
    """
    r = requests.get(f"{GEMINI_HOST}/{api_version}/models",
                     params={"key": GEMINI_API_KEY}, timeout=30)
    r.raise_for_status()
    usable = []
    for m in r.json().get("models", []):
        if "generateContent" not in (m.get("supportedGenerationMethods") or []):
            continue
        short = m.get("name", "").split("/")[-1]
        if not short or _is_excluded_model(short):
            continue
        usable.append(short)
    return usable


def _gemini_url(api_version, model):
    return f"{GEMINI_HOST}/{api_version}/models/{model}:generateContent"


def _gemini_probe(api_version, model):
    """
    Actually calls generateContent with a one-token request.

    ListModels returns Google's public catalogue, NOT what a given API key is
    entitled to call — a model can be listed and still 404 on use, which is
    exactly what happened with gemini-2.5-flash. Listing is therefore only
    used to discover candidate names; this probe is what proves one works.

    Returns (usable, detail).
    """
    payload = {
        "contents": [{"parts": [{"text": "ping"}]}],
        "generationConfig": {"maxOutputTokens": 16},
    }
    r = None
    for attempt in range(3):
        try:
            r = requests.post(
                _gemini_url(api_version, model),
                params={"key": GEMINI_API_KEY},
                headers={"Content-Type": "application/json"},
                data=json.dumps(payload),
                timeout=GEMINI_PROBE_TIMEOUT,
            )
        except Exception as e:
            return "no", _redact(e)
        # A momentarily overloaded model (503/500) is still the right model;
        # give it two short retries before falling back to a weaker one.
        if r.status_code not in (500, 503) or attempt == 2:
            break
        time.sleep(4 * (attempt + 1))

    if r.status_code == 200:
        try:
            if "candidates" not in r.json():
                return "no", "HTTP 200 but no candidates in response"
        except Exception:
            return "no", "HTTP 200 but unparseable response"
        return "ok", "answered a real request"

    if r.status_code == 429:
        # The model exists, but this key has no quota for it right now. That
        # is NOT good enough: gemini-2.5-flash-image answered 429 on every
        # single call, so selecting it meant the run could never produce a
        # caption. Only used if nothing returns a genuine 200.
        return "quota", "HTTP 429 (exists but no quota)"

    return "no", f"HTTP {r.status_code}"


def _ordered_candidates(available):
    """Available model names sorted by GEMINI_MODEL_PREFERENCE."""
    ordered = []
    for pattern in GEMINI_MODEL_PREFERENCE:
        exact = [m for m in available if m == pattern]
        partial = sorted(m for m in available if pattern in m and m != pattern)
        for m in exact + partial:
            if m not in ordered:
                ordered.append(m)
    return ordered


def resolve_gemini_endpoint():
    """
    Returns (api_version, model, url) for a model that has been VERIFIED to
    answer a real generateContent call with this key. Raises if none does,
    so the run aborts loudly instead of publishing a degraded caption.
    """
    global _gemini_endpoint_cache
    if _gemini_endpoint_cache:
        return _gemini_endpoint_cache

    if GEMINI_MODEL_OVERRIDE:
        for api_version in GEMINI_API_VERSIONS:
            state, detail = _gemini_probe(api_version, GEMINI_MODEL_OVERRIDE)
            if state in ("ok", "quota"):
                print(f"[gemini] Pinned model {GEMINI_MODEL_OVERRIDE} verified on "
                      f"{api_version} — {detail}")
                _gemini_endpoint_cache = (api_version, GEMINI_MODEL_OVERRIDE,
                                          _gemini_url(api_version, GEMINI_MODEL_OVERRIDE))
                return _gemini_endpoint_cache
            print(f"[gemini] Pinned model {GEMINI_MODEL_OVERRIDE} failed on "
                  f"{api_version} ({detail})")
        raise RuntimeError(
            f"GEMINI_MODEL is pinned to '{GEMINI_MODEL_OVERRIDE}' but that model "
            f"does not answer generateContent with this key. Unset the secret to "
            f"let the agent auto-detect a working model."
        )

    tried = []
    out_of_quota = None  # best model that exists but is currently 429-ing

    for api_version in GEMINI_API_VERSIONS:
        try:
            available = _list_gemini_models(api_version)
        except Exception as e:
            available = []
            print(f"[gemini] Could not list {api_version} models: {_redact(e)}")

        if available:
            shown = ", ".join(available[:12])
            print(f"[gemini] {api_version} catalogue lists {len(available)} candidate(s): "
                  f"{shown}{' ...' if len(available) > 12 else ''}")

        candidates = _ordered_candidates(available)
        # Always probe the known-good names too, in case listing is empty,
        # incomplete, or (as seen) advertises models the key cannot call.
        for extra in GEMINI_FALLBACK_CANDIDATES:
            if extra not in candidates and not _is_excluded_model(extra):
                candidates.append(extra)

        for model in candidates[:GEMINI_MAX_PROBES]:
            state, detail = _gemini_probe(api_version, model)
            tried.append(f"{api_version}/{model} -> {detail}")

            if state == "ok":
                print(f"[gemini] VERIFIED model: {model} (API {api_version}) — {detail}")
                _gemini_endpoint_cache = (api_version, model, _gemini_url(api_version, model))
                return _gemini_endpoint_cache

            if state == "quota" and out_of_quota is None:
                out_of_quota = (api_version, model, detail)

            print(f"[gemini] {model} on {api_version} not usable ({detail}) — trying next")

    if out_of_quota:
        api_version, model, detail = out_of_quota
        print(f"[gemini] WARNING: no model returned a clean 200. Falling back to "
              f"{model} ({api_version}), which exists but reported {detail}. "
              f"The run will likely fail — check your Gemini API quota.")
        _gemini_endpoint_cache = (api_version, model, _gemini_url(api_version, model))
        return _gemini_endpoint_cache

    raise RuntimeError(
        "No Gemini model answered a real generateContent call with this API key. "
        "The key may be from a project without Gemini API access, out of quota, "
        "or restricted. Attempts: " + "; ".join(tried[:20])
    )


def _discover_gemini_failover_endpoints(primary_model, primary_url):
    """Find a few alternate text models after the primary starts throttling."""
    global _gemini_failover_endpoint_cache
    if _gemini_failover_endpoint_cache is not None:
        return list(_gemini_failover_endpoint_cache)

    alternatives = []
    seen = {primary_url}
    probes = 0
    for api_version in GEMINI_API_VERSIONS:
        try:
            available = _list_gemini_models(api_version)
        except Exception as e:
            print(f"[gemini] Could not list failover models on {api_version}: {_redact(e)}")
            available = []

        candidates = _ordered_candidates(available)
        for extra in GEMINI_FALLBACK_CANDIDATES:
            if extra not in candidates and not _is_excluded_model(extra):
                candidates.append(extra)

        for model in candidates[:GEMINI_MAX_PROBES]:
            if probes >= GEMINI_FAILOVER_MAX_PROBES:
                break
            url = _gemini_url(api_version, model)
            if model == primary_model or url in seen:
                continue
            seen.add(url)
            probes += 1
            state, detail = _gemini_probe(api_version, model)
            if state in ("ok", "quota"):
                alternatives.append((api_version, model, url))
                if state == "ok":
                    _gemini_ok_urls.add(url)
                print(f"[gemini] Failover candidate: {model} ({api_version}) — {detail}")
                if sum(1 for a in alternatives if a[2] in _gemini_ok_urls) >= 2 or len(alternatives) >= 4:
                    break
        if sum(1 for a in alternatives if a[2] in _gemini_ok_urls) >= 2 or len(alternatives) >= 4:
            break

    # Dec 23: models that answered come first; "exists but no quota" ones
    # last. Before, the list ended on gemini-pro-latest (no free quota) and
    # every later call failed there.
    alternatives.sort(key=lambda a: a[2] not in _gemini_ok_urls)
    _gemini_failover_endpoint_cache = alternatives
    return list(alternatives)


_gemini_ok_urls = set()


def _gemini_refill_failover(current_url):
    """After the list runs out, cycle back to models that did answer."""
    return [a for a in (_gemini_failover_endpoint_cache or [])
            if a[2] in _gemini_ok_urls and a[2] != current_url]


# ── Title cleaning ─────────────────────────────────────────────────────────
# Site names that may legitimately be appended to an <title>/og:title.
KNOWN_SITE_SUFFIXES = {
    "deadikace", "loudwire", "rolling stone", "rollingstone", "louder",
    "loudersound", "louder sound", "classic rock", "ultimate classic rock",
    "metal hammer", "prog", "guitar world", "kerrang",
}


def strip_site_suffix(title):
    """Removes a trailing ' | Louder' / ' - Rolling Stone' style site name."""
    if not title:
        return ""
    t = title.strip()
    for sep in ("|", "–", "—", "•", "·", "›", "»", "❘", " - "):
        if sep in t:
            head, _, tail = t.rpartition(sep)
            if tail.strip().lower() in KNOWN_SITE_SUFFIXES and len(head.split()) >= 4:
                t = head.strip()
    return t


def split_headline_from_standfirst(text):
    """
    Several listing pages wrap the headline AND the standfirst in the same
    <a>, so scraping the link text returns them glued together with no
    separator ("...releasing new musicThe former Genesis man..."). That
    produced captions that were literally the headline plus the article's
    first line, with no punctuation between them.

    Splits at a lowercase/digit -> uppercase boundary that has no space,
    which only happens when two separate blocks of text were concatenated,
    and keeps the headline half.
    """
    if not text:
        return text
    for m in re.finditer(r"(?<=[a-z0-9])(?=[A-Z])", text):
        head = text[:m.start()].strip()
        tail = text[m.start():].strip()
        if len(head.split()) >= 4 and len(tail.split()) >= 6:
            return head
    return text


# Card labels some themes render inside the link, before the headline
# (e.g. Deadikace's hero carousel prefixes every slide with "Trending Now").
# Kept deliberately narrow. Bare words like "new", "latest" or "breaking" are
# NOT stripped: "New album from Deep Purple" and "Breaking Benjamin announce
# a tour" are real headlines, and an over-eager rule mangles them.
CARD_LABEL_RE = re.compile(
    r"^\s*(?:trending now|latest news|most popular|editor'?s pick"
    r"|(?:breaking|exclusive|featured|opinion|review)\s*:)\s+",
    re.I,
)


def clean_title(title):
    title = CARD_LABEL_RE.sub("", title or "")
    title = re.sub(r"By\s+[A-Za-z\s]+published.*", "", title, flags=re.I)
    title = re.sub(r"\d{1,2}\s+[A-Za-z]+\s+\d{2,4}", "", title)
    title = re.sub(r"([a-z])([A-Z])", r"\1 \2", title)
    title = re.sub(r"\s+", " ", title)
    return title.strip()


# ── Scraped-boilerplate filtering ──────────────────────────────────────────
# Sentences / paragraphs matching any of these are stripped out of the
# article excerpt BEFORE it is shown to Gemini, and are also stripped out
# of the generated caption as a second line of defence. This is what stops
# affiliate notices, magazine contents, navigation text and newsletter
# blurbs from leaking into a Facebook post.
BOILERPLATE_PATTERNS = [
    r"\bsign up\b.{0,40}\bnewsletter\b",
    r"\bnewsletter\b",
    r"\bsubscribe\b",
    r"\baffiliate\b",
    r"\bwe may earn\b",
    r"\bcommission\b.{0,30}\bpurchase",
    r"\badvertisement\b",
    r"\bsponsored\b",
    r"\bcookie(s)?\b.{0,30}\b(policy|consent|settings)\b",
    r"\ball rights reserved\b",
    r"\bterms of (use|service)\b",
    r"\bprivacy policy\b",
    r"\bthis article (originally )?(first )?appeared\b",
    r"\bwas first published\b",
    r"\bgetty images\b",
    r"\b(photo|photograph|image)s? (by|credit|courtesy)\b",
    r"\bread more\b",
    r"\bread next\b",
    r"\byou may (also )?like\b",
    r"\byou might (also )?like\b",
    r"\brelated articles?\b",
    r"\bmore from\b",
    r"\blatest issue\b",
    r"\bon sale now\b",
    r"\bin (this|the) issue\b",
    r"^\s*contents\s*$",
    r"\bclick here\b",
    r"\bfollow (us|him|her|them) on\b",
    r"\b(instagram|facebook|twitter|tiktok|youtube)\.com\b",
    r"\bsee the full\b.{0,30}\blist\b",
    r"\bskip to (main )?content\b",
    r"\bshare this\b",
]
_BOILERPLATE_RE = [re.compile(p, re.I) for p in BOILERPLATE_PATTERNS]


def _is_boilerplate(text):
    """True if a paragraph/sentence looks like scraped page furniture."""
    if not text or not text.strip():
        return True
    t = text.strip()
    # Very short fragments are almost always nav/labels, not prose.
    if len(t.split()) < 4:
        return True
    return any(rx.search(t) for rx in _BOILERPLATE_RE)


def strip_boilerplate(text):
    """Drops boilerplate sentences from a block of scraped text."""
    if not text:
        return ""
    parts = re.split(r"(?<=[.!?])\s+", text)
    kept = [p.strip() for p in parts if not _is_boilerplate(p)]
    return " ".join(kept).strip()


# ── Post history ───────────────────────────────────────────────────────────
# History entries are now dicts: {"posted_at": iso, "title": str}.
# Legacy formats (bare list of urls, or {url: iso_string}) are migrated on
# load so nothing already in posted_articles_*.json is lost.
def _entry_date(entry):
    if isinstance(entry, dict):
        return entry.get("posted_at", "")
    return entry or ""


def _entry_title(entry):
    if isinstance(entry, dict):
        return entry.get("title", "") or ""
    return ""


def load_posted(target_page):
    """Returns dict {url: {"posted_at": iso, "title": str}}."""
    filename = DATA_FILE_A if target_page == "A" else DATA_FILE_DEADIKACE
    if not os.path.exists(filename):
        print("[history] No history file found — starting fresh")
        return {}
    with open(filename, "r") as f:
        raw = json.load(f)

    data = {}
    if isinstance(raw, list):
        # Oldest legacy format: plain list of URLs.
        today_iso = datetime.now().isoformat()
        for url in raw:
            data[url] = {"posted_at": today_iso, "title": ""}
    else:
        for url, entry in raw.items():
            if isinstance(entry, dict):
                # Keep every stored field (artist, kind, ...) and normalise
                # the two the selection logic relies on.
                data[url] = {
                    **entry,
                    "posted_at": entry.get("posted_at", ""),
                    "title": entry.get("title", "") or "",
                }
            else:
                # v18 format: {url: iso_string}. No title was stored, so
                # these entries still protect against exact-URL repeats
                # but cannot take part in semantic matching.
                data[url] = {"posted_at": entry or "", "title": ""}

    print(f"[history] Loaded {len(data)} previously posted URLs")
    with_titles = sum(1 for e in data.values() if e["title"])
    print(f"[history] {with_titles} of them carry a title usable for story deduplication")
    return data


def save_posted(posted, target_page):
    filename = DATA_FILE_A if target_page == "A" else DATA_FILE_DEADIKACE
    with open(filename, "w") as f:
        json.dump(posted, f, indent=2)
    print(f"[history] Saved {len(posted)} URLs to {filename}")


def commit_files(filenames, message):
    """Commit files back to the repo so they persist between runs.

    IMPORTANT: this raises on failure instead of silently continuing.
    A failed push here is the #1 cause of duplicate posts, because the
    next run has no idea what was already used.
    """
    try:
        subprocess.run(["git", "config", "user.email", "actions@github.com"], check=True)
        subprocess.run(["git", "config", "user.name", "GitHub Actions"], check=True)

        # Pull any changes made by a concurrent/previous run before pushing,
        # to avoid non-fast-forward rejections. --autostash is required
        # because the history file is already modified at this point.
        subprocess.run(["git", "pull", "--rebase", "--autostash"], check=False)

        subprocess.run(["git", "add", *filenames], check=True)
        result = subprocess.run(["git", "diff", "--cached", "--quiet"], capture_output=True)
        if result.returncode != 0:
            subprocess.run(["git", "commit", "-m", message], check=True)
            # The two pages run in separate concurrency groups, so another
            # page's job may push between our pull and our push. Retry with a
            # fresh rebase instead of losing the history update.
            for attempt in range(4):
                push = subprocess.run(["git", "push"], capture_output=True, text=True)
                if push.returncode == 0:
                    break
                print(f"[history] Push attempt {attempt + 1} rejected — rebasing and retrying")
                time.sleep(3 + 4 * attempt)
                subprocess.run(["git", "pull", "--rebase", "--autostash"], check=False)
            if push.returncode != 0:
                print("=" * 70)
                print("[history] !!! GIT PUSH FAILED — HISTORY WAS NOT SAVED !!!")
                print(f"[history] stdout: {push.stdout}")
                print(f"[history] stderr: {push.stderr}")
                print("[history] The next run WILL repost this item unless this is fixed.")
                print("[history] Check workflow 'permissions: contents: write' and token scope.")
                print("=" * 70)
                raise RuntimeError("git push failed — see log above")
            print(f"[history] Committed and pushed {', '.join(filenames)} ✓")
        else:
            print("[history] No changes to commit")
    except subprocess.CalledProcessError as e:
        print("=" * 70)
        print(f"[history] !!! GIT COMMIT FAILED — HISTORY WAS NOT SAVED !!! {e}")
        print("=" * 70)
        raise


def commit_posted_history(target_page):
    filename = DATA_FILE_A if target_page == "A" else DATA_FILE_DEADIKACE
    files = [filename]
    if os.path.exists(pending_comments_file(target_page)):
        files.append(pending_comments_file(target_page))
    commit_files(files, f"chore: update posted history [{target_page}]")


# ── Semantic story deduplication ───────────────────────────────────────────
# Exact-URL history is not enough: the same story is published by several
# outlets with different wording. Two headlines are treated as the SAME
# underlying story when they share at least one entity (band/artist name or
# a distinctive proper noun) AND their significant tokens overlap heavily.
STORY_STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "of", "in", "on", "at", "to", "for",
    "with", "from", "by", "as", "is", "are", "was", "were", "be", "been",
    "it", "its", "his", "her", "their", "he", "she", "they", "them", "this",
    "that", "these", "those", "has", "have", "had", "will", "would", "can",
    "could", "not", "no", "than", "then", "so", "up", "out", "over", "after",
    "before", "into", "about", "again", "back", "just", "now", "new", "news",
    "says", "say", "said", "who", "what", "when", "where", "how", "why",
    "watch", "listen", "see", "here", "there", "all", "more", "most", "very",
    "you", "your", "we", "our", "us", "i", "my", "me", "one", "first", "last",
    "time", "times", "year", "years", "day", "days", "week", "weeks", "did",
    "does", "do", "get", "gets", "got", "make", "makes", "made", "which",
}


def _ascii_fold(text):
    return "".join(
        c for c in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(c)
    )


def _artist_match_key(text):
    text = _ascii_fold(text or "").lower()
    text = text.replace("&", " and ").replace("'", "").replace("’", "")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _artist_aliases(artist):
    key = _artist_match_key(artist)
    if key:
        yield key
    without_article = key[4:] if key.startswith("the ") else ""
    # Accept common headline forms such as "Eagles" for "The Eagles", but
    # never turn "The Who" or "The Band" into generic-word matches.
    if len(without_article) >= 5 and without_article not in STORY_STOPWORDS:
        yield without_article


DEADIKACE_ARTIST_MATCH_KEYS = frozenset(
    alias for artist in DEADIKACE_PAGE_ARTISTS for alias in _artist_aliases(artist)
)

# Article excerpts may establish a relationship that is not spelled out in
# the headline (for example, a Keith Emerson headline whose opening paragraph
# names Emerson, Lake & Palmer). Limit excerpt matching to multi-word names so
# ordinary prose cannot accidentally match ambiguous artists such as War,
# Free, Yes, Rush, Kiss, or Queen.
DEADIKACE_CONTEXT_ARTIST_MATCH_KEYS = frozenset(
    artist
    for artist in DEADIKACE_ARTIST_MATCH_KEYS
    if " " in artist and artist not in {"the band"}
)

DEADIKACE_BLACKLISTED_ARTIST_MATCH_KEYS = frozenset(
    alias
    for artist in DEADIKACE_BLACKLISTED_ARTISTS
    for alias in _artist_aliases(artist)
)
DEADIKACE_HEAVY_METAL_EXCEPTION_MATCH_KEYS = frozenset(
    alias
    for artist in DEADIKACE_HEAVY_METAL_EXCEPTIONS
    for alias in _artist_aliases(artist)
)


def _contains_artist_match_key(text, keys):
    normalized = f" {_artist_match_key(text)} "
    return any(f" {artist} " in normalized for artist in keys)


def _contains_genre_phrase(text, phrase):
    normalized = f" {_artist_match_key(text)} "
    return f" {_artist_match_key(phrase)} " in normalized


def matches_deadikace_artist(title, excerpt=""):
    """Matches the headline, plus unambiguous band/artist names in context."""
    headline = f" {_artist_match_key(title)} "
    if any(f" {artist} " in headline for artist in DEADIKACE_ARTIST_MATCH_KEYS):
        return True

    context = f" {_artist_match_key(excerpt)} "
    return any(
        f" {artist} " in context for artist in DEADIKACE_CONTEXT_ARTIST_MATCH_KEYS
    )


def is_deadikace_article_eligible(title, excerpt=""):
    """Return whether a Deadikace article passes artist and genre policy."""
    combined = f"{title} {excerpt}"
    if _contains_artist_match_key(combined, DEADIKACE_BLACKLISTED_ARTIST_MATCH_KEYS):
        return False

    for genre in DEADIKACE_BLACKLISTED_GENRES:
        if not _contains_genre_phrase(combined, genre):
            continue
        if genre == "heavy metal" and _contains_artist_match_key(
            combined, DEADIKACE_HEAVY_METAL_EXCEPTION_MATCH_KEYS
        ):
            continue
        return False

    return matches_deadikace_artist(title, excerpt)


def _stem(word):
    """Deliberately crude suffix stripping — good enough for headlines."""
    for suffix in ("ing", "ers", "er", "ies", "ied", "ed", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def story_tokens(title):
    """Significant, stemmed tokens of a headline (stopwords removed)."""
    t = _ascii_fold(title or "").lower()
    t = t.replace("'", "").replace("’", "")
    words = re.findall(r"[a-z0-9/]+", t)
    return {_stem(w) for w in words if w not in STORY_STOPWORDS and len(w) > 1}


def story_entities(title):
    """
    Entities used as the 'are these even about the same thing' gate:
    known artist/band names from LEGENDARY_ARTISTS, plus capitalised words
    in the original headline (proper nouns) that are not stopwords.
    """
    raw = title or ""
    low = _ascii_fold(raw).lower()
    entities = set()

    for artist in LEGENDARY_ARTISTS:
        if artist in low:
            entities.add(artist)

    for word in re.findall(r"\b[A-Z][a-zA-Z'’\-]{2,}\b", raw):
        w = _ascii_fold(word).lower().replace("'", "").replace("’", "")
        if w not in STORY_STOPWORDS:
            entities.add(_stem(w))

    return entities


def headline_subject_entities(title):
    """Return known artist/band names, excluding ordinary title-case words."""
    low = _ascii_fold(title or "").lower()
    return {
        artist for artist in LEGENDARY_ARTISTS
        if artist in low
    }


# A death, arrest, hospitalisation, etc. is always a NEW story, even when the
# headline shares most words with an older one about the same person
# ("Journey Drummer Deen Castronovo Dead at 62" vs "... Officially Leaves Band").
EVENT_CLASSES = {
    "death": re.compile(r"\b(?:dead|dies|died|death|passed away|passes away|killed|r\.?i\.?p|funeral|tribute to the late|obituary)\b", re.I),
    "health": re.compile(r"\b(?:hospitali[sz]ed|stroke|heart attack|cancer|surgery|diagnos\w*|medical emergency|collapses?)\b", re.I),
    "legal": re.compile(r"\b(?:arrested|charged|sued|lawsuit|court|jail|prison|sentenced)\b", re.I),
    "lineup": re.compile(r"\b(?:leaves|quits|fired|departs?|joins|replace[sd]?|rejoins|exit)\b", re.I),
    "reunion": re.compile(r"\b(?:reunite[sd]?|reunion)\b", re.I),
}


def story_event_classes(title):
    t = _ascii_fold(title or "")
    return {name for name, rx in EVENT_CLASSES.items() if rx.search(t)}


def same_story(title_a, title_b):
    """
    True when two headlines describe the SAME underlying news event, even
    if worded completely differently by two publishers.

    Requires BOTH a shared entity and heavy significant-token overlap, so
    a genuinely new development about the same artist still gets through.
    """
    if not title_a or not title_b:
        return False

    tokens_a, tokens_b = story_tokens(title_a), story_tokens(title_b)
    if not tokens_a or not tokens_b:
        return False

    ents_a, ents_b = story_entities(title_a), story_entities(title_b)
    shared_entities = ents_a & ents_b
    if not shared_entities:
        return False

    shared = tokens_a & tokens_b
    if len(shared) < STORY_MIN_SHARED_TOKENS:
        return False

    containment = len(shared) / min(len(tokens_a), len(tokens_b))
    if containment < STORY_SIMILARITY_THRESHOLD:
        return False

    ev_a, ev_b = story_event_classes(title_a), story_event_classes(title_b)
    if ("death" in ev_a) != ("death" in ev_b):
        return False
    if ev_a and ev_b and not (ev_a & ev_b):
        return False
    return True


def is_duplicate_story(title, posted, within_days=STORY_DEDUP_DAYS):
    """
    Compares a candidate headline against every headline posted in the
    last `within_days`. Returns the matching past title, or None.
    """
    if not title:
        return None
    for url, entry in posted.items():
        past_title = _entry_title(entry)
        if not past_title:
            continue
        if days_since(_entry_date(entry)) > within_days:
            continue
        if same_story(title, past_title):
            return past_title
    return None


# ── Scraper ────────────────────────────────────────────────────────────────
def _deadikace_proxy_headers():
    return {
        **SCRAPE_HEADERS,
        **({"X-Deadikace-Proxy-Token": WP_PROXY_TOKEN} if WP_PROXY_TOKEN else {}),
        "Accept": "application/json",
    }


def _fetch_deadikace_category_id(base_url, headers):
    """Resolve the Latest News category ID for the WordPress posts query."""
    response = requests.get(
        f"{base_url}/wp-json/wp/v2/categories",
        params={"slug": DEADIKACE_LATEST_NEWS_CATEGORY_SLUG, "per_page": 1},
        headers=headers,
        timeout=(12, 30),
    )
    response.raise_for_status()
    categories = response.json()
    if not isinstance(categories, list) or len(categories) != 1:
        raise RuntimeError(
            f"Deadikace category {DEADIKACE_LATEST_NEWS_CATEGORY_SLUG!r} was not found"
        )
    category_id = categories[0].get("id")
    if not isinstance(category_id, int):
        raise RuntimeError("Deadikace category response did not contain an integer ID")
    return category_id


def _fetch_deadikace_posts(public=False):
    """Reads only published Deadikace Latest News posts through a Worker or Deadikace.

    The public mode is a same-site recovery path, never an external publisher.
    Returned links remain canonical deadikace.com URLs, and REST responses are
    cached for later headline/excerpt/date extraction.
    """
    if public:
        base_url = DEADIKACE_PUBLIC_API_BASE_URL
        headers = {**SCRAPE_HEADERS, "Accept": "application/json"}
    else:
        if not WP_API_BASE_URL or not WP_PROXY_TOKEN:
            return None, "WP_API_BASE_URL or WP_PROXY_TOKEN is not configured"
        base_url = WP_API_BASE_URL
        headers = _deadikace_proxy_headers()

    try:
        category_id = _fetch_deadikace_category_id(base_url, headers)
        endpoint = f"{base_url}/wp-json/wp/v2/posts"
        params = {
            "per_page": 30,
            "categories": category_id,
            "_fields": "link,title,date,date_gmt,excerpt,content,slug",
        }
        r = requests.get(
            endpoint,
            params=params,
            headers=headers,
            timeout=(12, 30),
        )
        r.raise_for_status()
        posts = r.json()
        if not isinstance(posts, list):
            raise RuntimeError("unexpected WordPress REST response")
        articles = []
        for post in posts:
            link = (post.get("link") or "").strip()
            title_html = (post.get("title") or {}).get("rendered", "")
            title = clean_title(BeautifulSoup(title_html, "html.parser").get_text(" ", strip=True))
            if not link or len(title) < 20:
                continue
            _deadikace_post_cache[link] = post
            articles.append({"title": title, "url": link, "source": PRIORITY_SOURCE})
        return articles, None
    except Exception as e:
        return None, e

def _fetch_source_html(name, url):
    """
    Fetches a source listing page with retries and widening timeouts.

    A single 15s attempt used to be enough for one connect timeout to wipe
    out the whole Deadikace pool, which silently demoted the post to an
    external publisher. Returns (html, error).
    """
    last_error = None
    for attempt in range(SOURCE_FETCH_ATTEMPTS):
        timeout = SOURCE_FETCH_TIMEOUTS[min(attempt, len(SOURCE_FETCH_TIMEOUTS) - 1)]
        try:
            r = requests.get(url, headers=SCRAPE_HEADERS, timeout=timeout)
            r.raise_for_status()
            return r.text, None
        except Exception as e:
            last_error = e
            if attempt < SOURCE_FETCH_ATTEMPTS - 1:
                wait = SOURCE_RETRY_WAITS[min(attempt, len(SOURCE_RETRY_WAITS) - 1)]
                print(f"[scraper] {name} attempt {attempt + 1}/{SOURCE_FETCH_ATTEMPTS} "
                      f"failed ({e}) — retrying in {wait}s")
                import time; time.sleep(wait)
    return None, last_error


def scrape_articles():
    """
    Returns (articles, status) where status[name] records whether the source
    actually answered and how many articles were parsed. main() uses that to
    tell "Deadikace has nothing recent" apart from "Deadikace never replied".
    """
    articles = []
    status = {}
    seen_urls = set()
    for name, url, selector in SOURCES:
        print(f"[scraper] Fetching {name}...")
        homepage_done = False

        if name == PRIORITY_SOURCE and WP_API_BASE_URL and WP_PROXY_TOKEN:
            proxy_articles, error = _fetch_deadikace_posts()
            if proxy_articles is not None:
                for article in proxy_articles:
                    if article["url"] not in seen_urls:
                        seen_urls.add(article["url"])
                        articles.append(article)
                status[name] = {
                    "reachable": True,
                    "count": len(proxy_articles),
                    "error": None,
                }
                print(f"[scraper] {name}: {len(proxy_articles)} articles found via protected REST proxy")
                continue
            print(f"[scraper] {name}: proxy REST request failed — {error}; trying same-site recovery")

        html, error = _fetch_source_html(name, url)
        if html is None:
            print(f"[scraper] {name}: HTML unreachable after {SOURCE_FETCH_ATTEMPTS} attempts — {error}")

            # The category archive can time out independently of the public
            # homepage. Its explicit news-card selector excludes Features,
            # birthday widgets, and history rows, so this remains a
            # same-site Latest News recovery path.
            if name == PRIORITY_SOURCE:
                homepage_html, homepage_error = _fetch_source_html(
                    "Deadikace homepage recovery",
                    DEADIKACE_PUBLIC_HOME_URL,
                )
                if homepage_html is not None:
                    html = homepage_html
                    selector = DEADIKACE_LATEST_NEWS_SELECTOR
                    homepage_done = True
                    print(f"[scraper] {name}: using same-site homepage Latest News recovery")
                else:
                    print(f"[scraper] {name}: homepage recovery failed — {homepage_error}")

            if html is None:
                rest_articles, rest_error = _fetch_deadikace_posts(public=True)
                if rest_articles is not None:
                    for article in rest_articles:
                        if article["url"] not in seen_urls:
                            seen_urls.add(article["url"])
                            articles.append(article)
                    status[name] = {
                        "reachable": True,
                        "count": len(rest_articles),
                        "error": None,
                    }
                    print(f"[scraper] {name}: {len(rest_articles)} articles found via same-site REST recovery")
                else:
                    combined_error = f"HTML: {error}; same-site REST: {rest_error}"
                    print(f"[scraper] {name}: UNREACHABLE after same-site recovery — {combined_error}")
                    status[name] = {"reachable": False, "count": 0, "error": combined_error}
                continue

        soup = BeautifulSoup(html, "html.parser")
        count = 0
        try:
            selected = soup.select(selector)[:30]
        except Exception as e:
            print(f"[scraper] {name}: bad selector ({e})")
            selected = []

        for a in selected:
            title = a.get_text(strip=True)
            link = a.get("href", "")
            if len(title) < 20 or not link.startswith("http"):
                continue
            if link in seen_urls:
                continue
            seen_urls.add(link)
            # Split before clean_title: the glue point disappears once
            # clean_title inserts a space at the lowercase/uppercase boundary.
            title = clean_title(split_headline_from_standfirst(title))
            articles.append({"title": title, "url": link, "source": name})
            count += 1

        if name == PRIORITY_SOURCE and count < DEADIKACE_MIN_POOL:
            homepage_html, homepage_error = (None, "already read") if homepage_done else _fetch_source_html(
                "Deadikace homepage recovery",
                DEADIKACE_PUBLIC_HOME_URL,
            )
            if homepage_html is not None:
                homepage_soup = BeautifulSoup(homepage_html, "html.parser")
                try:
                    homepage_selected = homepage_soup.select(DEADIKACE_LATEST_NEWS_SELECTOR)[:30]
                except Exception as e:
                    print(f"[scraper] {name}: bad homepage recovery selector ({e})")
                    homepage_selected = []
                for a in homepage_selected:
                    title = a.get_text(strip=True)
                    link = a.get("href", "")
                    if len(title) < 20 or not link.startswith("http") or link in seen_urls:
                        continue
                    seen_urls.add(link)
                    title = clean_title(split_headline_from_standfirst(title))
                    articles.append({"title": title, "url": link, "source": name})
                    count += 1
                print(f"[scraper] {name}: homepage Latest News recovery found {count} article(s)")
            elif not homepage_done:
                print(f"[scraper] {name}: homepage recovery failed — {homepage_error}")

            if count < DEADIKACE_MIN_POOL:
                # The homepage only shows the 9 newest cards; the REST list
                # (30 newest Latest News posts) keeps days 3-5 reachable.
                rest_articles, rest_error = _fetch_deadikace_posts(public=True)
                if rest_articles is not None:
                    added = 0
                    for article in rest_articles:
                        if article["url"] not in seen_urls:
                            seen_urls.add(article["url"])
                            articles.append(article)
                            added += 1
                    count += added
                    print(f"[scraper] {name}: {added} more article(s) via same-site REST recovery")
                else:
                    print(f"[scraper] {name}: same-site REST recovery failed — {rest_error}")

        status[name] = {"reachable": True, "count": count, "error": None}
        if count == 0:
            print(f"[scraper] {name}: 0 articles found — the CSS selector is probably out of date")
        else:
            print(f"[scraper] {name}: {count} articles found")

    print(f"[scraper] Total: {len(articles)} articles")
    return articles, status


def assert_priority_source_usable(status):
    """
    Enforces the distinction the previous version missed: an unreachable
    priority source is NOT the same as a priority source with nothing
    eligible. Only the latter may fall through to external publishers.
    """
    st = status.get(PRIORITY_SOURCE)
    if st is None:
        raise RuntimeError(f"{PRIORITY_SOURCE} was never attempted — check the SOURCES list.")

    if not st["reachable"]:
        raise RuntimeError(
            f"{PRIORITY_SOURCE} could not be reached after {SOURCE_FETCH_ATTEMPTS} attempts "
            f"({st['error']}). Skipping today's post rather than publishing from a "
            f"non-priority source. Nothing was posted to Facebook."
        )

    if st["count"] == 0:
        raise RuntimeError(
            f"{PRIORITY_SOURCE} responded but no articles matched its CSS selector, so its "
            f"pool cannot be trusted to be genuinely empty. Skipping today's post rather "
            f"than silently falling back to external sources. Check the selector in SOURCES."
        )

    print(f"[agent] {PRIORITY_SOURCE} reachable with {st['count']} article(s) — "
          f"priority pool is valid")


def fetch_article_details(url, max_chars=1500):
    """
    Single fetch per article returning (publish_date, excerpt, headline).

    The headline is taken from the article page itself (og:title, then h1,
    then <title>) because listing-page link text is unreliable — on some
    sites the <a> wraps the headline and the standfirst together, which is
    what produced the unpunctuated "headline + first line" captions.

    The excerpt is boilerplate-filtered at paragraph level (affiliate
    notices, newsletter blurbs, "related articles", nav text, etc.) so
    that scraped page furniture never reaches the caption prompt.
    """
    pub_date = None
    excerpt = ""
    page_title = ""

    cached_post = _deadikace_post_cache.get(url)
    if cached_post:
        page_title = clean_title(
            BeautifulSoup(
                (cached_post.get("title") or {}).get("rendered", ""),
                "html.parser",
            ).get_text(" ", strip=True)
        )
        # WordPress "date" is Paris local time with no offset; on the UTC runner
        # that made a fresh article look up to 2 hours in the FUTURE (negative
        # age), so it was dropped as "outside 5 days" in its first slot.
        # date_gmt is UTC: use it with an explicit timezone.
        raw_gmt = cached_post.get("date_gmt")
        raw_date = cached_post.get("date")
        try:
            if raw_gmt:
                pub_date = datetime.fromisoformat(raw_gmt.replace("Z", "")[:19]).replace(tzinfo=timezone.utc)
            elif raw_date:
                pub_date = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
        except ValueError:
            pass
        rendered = (
            (cached_post.get("content") or {}).get("rendered")
            or (cached_post.get("excerpt") or {}).get("rendered", "")
        )
        soup = BeautifulSoup(rendered, "html.parser")
        paragraphs = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        if not paragraphs:
            paragraphs = [soup.get_text(" ", strip=True)]
        clean_paragraphs = [p for p in paragraphs if p and not _is_boilerplate(p)]
        excerpt = strip_boilerplate(
            re.sub(r"\s+", " ", " ".join(clean_paragraphs)).strip()
        )[:max_chars]
        if page_title:
            print(f"[scraper] Raw REST headline: {page_title[:110]!r}")
        return pub_date, excerpt, page_title

    try:
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=(10, 30))
        soup = BeautifulSoup(r.text, "html.parser")

        og_title = soup.find("meta", property="og:title")
        if og_title and og_title.get("content"):
            page_title = og_title["content"]
        if not page_title:
            h1 = soup.find("h1")
            if h1:
                page_title = h1.get_text(" ", strip=True)
        if not page_title and soup.title:
            page_title = soup.title.get_text(strip=True)
        if page_title:
            # Logged raw so a site-name suffix that survives stripping (e.g.
            # "... Classic Rock") is visible in the run log.
            print(f"[scraper] Raw page headline: {page_title[:110]!r}")
        page_title = clean_title(strip_site_suffix(page_title))

        date_candidates = []
        for prop in ["article:published_time", "og:published_time", "article:modified_time"]:
            tag = soup.find("meta", property=prop) or soup.find("meta", attrs={"name": prop})
            if tag and tag.get("content"):
                date_candidates.append(tag["content"])
        time_tag = soup.find("time", attrs={"datetime": True})
        if time_tag and time_tag.get("datetime"):
            date_candidates.append(time_tag["datetime"])
        ld_match = re.search(r'"datePublished"\s*:\s*"([^"]+)"', r.text)
        if ld_match:
            date_candidates.append(ld_match.group(1))

        for raw in date_candidates:
            try:
                pub_date = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                break
            except ValueError:
                continue

        container = (
            soup.select_one(".entry-content")
            or soup.select_one("article")
            or soup.select_one(".post-content")
            or soup.select_one("main")
        )
        if container:
            paragraphs = [p.get_text(" ", strip=True) for p in container.find_all("p")]
        else:
            paragraphs = [soup.get_text(" ", strip=True)]

        clean_paragraphs = [p for p in paragraphs if p and not _is_boilerplate(p)]
        excerpt = " ".join(clean_paragraphs)
        excerpt = re.sub(r"\s+", " ", excerpt).strip()
        excerpt = strip_boilerplate(excerpt)[:max_chars]
    except Exception as e:
        print(f"[scraper] Could not fetch article details ({url[:60]}...): {e}")

    return pub_date, excerpt, page_title


def _article_age_days(pub_date):
    if not pub_date:
        return None
    now = datetime.now(pub_date.tzinfo) if pub_date.tzinfo else datetime.now()
    age = (now - pub_date).total_seconds() / 86400
    # A few hours "in the future" is a timezone mismatch, not a bad date.
    if -0.25 < age < 0:
        age = 0.0
    return age


# ── Story scoring ──────────────────────────────────────────────────────────
KEYWORDS = {
    "death": 5, "died": 5, "dead": 5,
    "reunion": 4, "tour": 4, "new album": 4,
    "announces": 2,
}


def score_story(title):
    score = 0
    t = title.lower()
    for k, v in KEYWORDS.items():
        if k in t:
            score += v
    for artist in LEGENDARY_ARTISTS:
        if artist in t:
            score += 8
    score += len(title) / 100
    return score


def rank_articles(articles):
    for a in articles:
        a["score"] = score_story(a["title"]) + SOURCE_PRIORITY.get(a["source"], 0)
    articles.sort(key=lambda x: x["score"], reverse=True)
    return articles


def days_since(iso_str):
    if not iso_str:
        return float("inf")  # never posted
    try:
        return (datetime.now() - datetime.fromisoformat(iso_str)).total_seconds() / 86400
    except ValueError:
        return float("inf")


def select_candidate_pool(articles, posted):
    """
    Returns candidate articles respecting a HARD exact-URL cooldown:
    anything posted within COOLDOWN_DAYS is excluded entirely, unless the
    pool would otherwise be completely empty.
    """
    never_posted = [a for a in articles if a["url"] not in posted]
    outside_cooldown = [
        a for a in articles
        if a["url"] in posted and days_since(_entry_date(posted[a["url"]])) >= COOLDOWN_DAYS
    ]

    candidates = never_posted + outside_cooldown
    if candidates:
        print(f"[agent] {len(never_posted)} never-posted + {len(outside_cooldown)} "
              f"outside {COOLDOWN_DAYS}-day cooldown = {len(candidates)} candidates")
        return candidates, False

    # Truly nothing eligible (e.g. tiny site, long dry spell). Last resort:
    # pick whatever was posted longest ago, even if inside cooldown.
    print(f"[agent] WARNING: no candidates outside {COOLDOWN_DAYS}-day cooldown — "
          f"forced to consider a recent repeat")
    for a in articles:
        a["_last_posted"] = _entry_date(posted.get(a["url"], ""))
    articles_sorted = sorted(articles, key=lambda a: a["_last_posted"])
    return articles_sorted[:5], True


# ── Article selection (Deadikace enforced first, in code) ──────────────────
def _scan_pool(pool, posted, scan_limit, max_days, label, enforce_recency=True):
    """
    Walks a score-sorted pool in order, opening each article once to get
    its real publish date and cleaned excerpt, and returns the FIRST
    candidate that passes:
      - the recency rule (<= max_days), when enforce_recency is set, and
      - the semantic story-duplication check.

    Returns (article, reason) where article is None if nothing passed.
    """
    checked = 0
    skipped_old = 0
    skipped_dupe = 0

    for a in pool:
        if checked >= scan_limit:
            break
        if "excerpt" not in a:
            pub_date, excerpt, page_title = fetch_article_details(a["url"])
            a["excerpt"] = excerpt
            a["_age_days"] = _article_age_days(pub_date)
            # The article page's own headline beats listing-link text, which
            # on some sites glues the headline and standfirst together.
            if page_title and len(page_title.split()) >= 4:
                if page_title != a["title"]:
                    print(f"[scraper] Headline corrected from page: '{page_title[:70]}'")
                a["title"] = page_title
        checked += 1

        age = a.get("_age_days")
        if enforce_recency and (age is None or age > max_days):
            skipped_old += 1
            continue

        dupe_of = is_duplicate_story(a["title"], posted)
        if dupe_of:
            skipped_dupe += 1
            print(f"[dedup] Skipping '{a['title'][:70]}' — same story as already posted: "
                  f"'{dupe_of[:70]}'")
            continue

        print(f"[agent] {label}: selected '{a['title'][:70]}' "
              f"(age {age if age is None else round(age, 1)}d, checked {checked})")
        return a, None

    reason = (f"{label}: nothing eligible (checked {checked}, "
              f"{skipped_old} too old, {skipped_dupe} duplicate stories)")
    print(f"[agent] {reason}")
    return None, reason


# ── Engagement scoring (topic + artist), shared by both pages ─────────────
# Picking the newest article is not enough: some stories reliably underperform
# on Facebook regardless of the caption. Every eligible candidate is scored
# 1-10 by Gemini against a rubric built from the pages' own best and worst
# posts, then ranked by score with a freshness penalty so hot news still goes
# out first. Weak topics below the page's bar are skipped entirely.
ENGAGEMENT_MIN_SCORE = {PAGE_A: 5, PAGE_DEADIKACE: 6}
# If the Deadikace page has posted no news for this long, the best story
# scoring at least DROUGHT_MIN_SCORE goes out instead of skipping again.
# Partisan politics is capped at 4 by the rubric, so it still stays out.
DEADIKACE_DROUGHT_HOURS = 20
DEADIKACE_DROUGHT_MIN_SCORE = 5
ENGAGEMENT_AGE_PENALTY_PER_DAY = 1.0
SAME_ARTIST_PENALTY = 3.0
SAME_ARTIST_WINDOW_HOURS = 12
ENGAGEMENT_MAX_CANDIDATES = 15

ENGAGEMENT_RUBRIC = """\
You rank rock-music news articles by how well each will perform as a Facebook
post (reactions, comments, shares, clicks). The audience is mostly American,
aged roughly 35-70, and loves classic rock, blues rock, folk rock, Americana,
prog and 70s/80s rock legends.

Evidence from this page's own results:
- TOP performers: Glenn Hughes home after a 10-hour open-heart surgery (legend,
  health scare survived); Iron Maiden's Nicko McBrain turned down golf with
  Donald Trump (legend + Trump); Queen's 1986 Budapest concert film heads to
  IMAX (legendary band, Freddie Mercury nostalgia, historic footage); Roger
  Waters will not perform on his own Pink Floyd tour led by his son (surprising
  twist, divisive, huge comment count); Bruce Springsteen live release from a
  tour meant to defend democracy (legend + politics).
- WEAK performers: Dropkick Murphys' Ken Casey launches interview series with
  Springsteen (a side figure is the actor, the legend is secondary); PETA wants
  Paul McCartney's childhood home (the legend is only the object, not doing
  anything; UK-local property story priced in pounds); Mike Love returns frail
  to the stage (sad decline with no clear outcome; divisive figure).

Scoring (integer 1-10):
 9-10 household-name legend AND a high-stakes angle: death, serious health
      news, a clash with Trump/politics, a feud, a farewell/retirement/"last
      ever" moment, a reunion, a shocking twist, historic unseen footage or
      archive of a legendary band.
 7-8  household-name legend with solid news (new music, major tour, big
      anniversary release, an interview with a strong or surprising claim), or a
      high-stakes story about a well-known but not legendary artist.
 5-6  well-known artist with routine news; a legend with minor news.
 3-4  niche or younger artists, the legend only mentioned in passing, side
      musicians, festival line-ups, minor reissues, local non-US stories with
      little American interest.
 1-2  not really about rock music, or irrelevant to this audience.

If the story is built around an occasion that has already passed by TODAY
(an election, a holiday such as Veterans Day or Christmas, a ceremony, a
deadline, a one-off show), score it 1: posting it now looks stale.

For every article also give main_artist: the single artist or band the story
is really about (as written in the headline), and a reason of at most 12 words.
"""


# Deadikace page: built from 199 Deadikace posts (Jul-Nov 2026 Facebook
# exports) plus the posts the page owner archived for getting 0-5 likes.
DEADIKACE_RUBRIC_EXTRA = """\

THIS PAGE IS DEADIKACE. Six months of its own Facebook results show:

ARTISTS THIS AUDIENCE REACTS TO MOST (median reactions far above the page):
ZZ Top, Black Sabbath / Ozzy Osbourne / Tony Iommi / Bill Ward, Deep Purple /
Ian Gillan / Glenn Hughes, the Eagles, Scorpions, Rush / Geddy Lee, The Who /
Pete Townshend, Led Zeppelin / Robert Plant, Joan Jett, the Rolling Stones /
Keith Richards, Bob Dylan, Eric Clapton, Phil Collins, Santana, Heart, Cheap
Trick, Buddy Guy, Mark Knopfler, Grace Slick / Jefferson Airplane, Grateful
Dead, Bruce Springsteen (music news only).

ARTISTS THAT UNDERPERFORM HERE unless the story is truly huge (a death, a
Trump clash, a breakup): the Beatles / Paul McCartney / Ringo Starr, Queen,
Pink Floyd, Aerosmith, Metallica, Iron Maiden, Judas Priest, Kiss, Alice
Cooper, Elton John, Tom Petty, Peter Gabriel, Yes, the Beach Boys, Pearl Jam,
Oasis, Red Hot Chili Peppers, Guns N' Roses, and anyone outside classic rock
(rap, indie, modern metal, hardcore, country-pop stars, actors, younger acts).

STORY TYPES THAT WIN HERE:
- a band's controversial decision or a dispute (Billy Gibbons defends
  continuing ZZ Top after deaths: the page's best post, 9,600 reactions)
- strong, surprising admissions or opinions ("The Who should have split in
  1978", Phil Collins calls Clapton the greatest, Geddy Lee answers "woke"
  critics)
- tour cancellations or postponements, health scares and recoveries
- reunions, coming out of retirement, first time together in decades
- GENUINELY NEW music by a classic legend (new album, new song)
- a legendary concert film coming to cinemas (Queen Budapest in IMAX)

STORY TYPES THAT FLOP HERE (score 1-4 whatever the artist):
- reissues, remasters, box sets, anniversary/deluxe editions, coloured vinyl,
  archival releases, trailers, restored clips, music videos for old songs
- younger artists covering or paying tribute to a legend; tribute bands
- cameo / web-series / TV appearances, galas, award-show or Hall of Fame
  ceremony appearances, charity events and donations
- light anecdotes, gossip and decades-old trivia
- follow-up recaps of a concert or tour already covered; extra tour dates or
  setlist changes for mid-tier acts; "working on new material" teases
- merchandise, coins, stamps, property, products
- concerts or tours only in Europe / the UK / outside the USA
- 1950s doo-wop / R&B pioneers

FOLLOWERS MATTER MORE THAN REACTIONS. Partisan politics LOSES this page
followers even when it gets reactions: Springsteen's political posts (an
election candidate, speeches against the government, a politically charged
tour) cost 8 to 24 followers each, Roger Waters on war cost 7, Santana's
backlash cost 4. Score any story whose main angle is party politics, an
election, a government or a war at most 4, whoever the artist. The stories
that brought the most NEW followers were: Billy Gibbons defending ZZ Top's
new line-up, Mick Jagger on partying with Bowie, Tony Iommi's first solo
album in 21 years, Scorpions postponing their tour, Phil Collins on Eric
Clapton, Pete Townshend saying The Who should have split, Bill Ward's first
solo album in 11 years.
"""


def _heuristic_engagement_score(article):
    """Offline fallback: keep the old keyword/legend scoring, mapped to 1-10."""
    raw = score_story(article.get("title", ""))
    return max(1, min(10, round(4 + raw / 3)))


# An article keeps the score it first got for this long, so the same story is
# not 7/10 in one slot and 3/10 in the next (Gemini scores vary run to run;
# on 2026-12-10 Journey's new dates went 7 -> 3 and were never posted).
SCORE_CACHE_HOURS = 36


def score_cache_file(page):
    return f"score_cache_{'A' if page == PAGE_A else 'DEADIKACE'}.json"


def _load_score_cache(page):
    try:
        with open(score_cache_file(page)) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_score_cache(page, cache):
    cutoff = datetime.now() - timedelta(hours=SCORE_CACHE_HOURS)
    kept = {}
    for url, entry in cache.items():
        try:
            if datetime.fromisoformat(entry.get("at", "")[:19]) >= cutoff:
                kept[url] = entry
        except ValueError:
            continue
    with open(score_cache_file(page), "w") as f:
        json.dump(kept, f, indent=1)
    if os.environ.get("GITHUB_ACTIONS"):
        try:
            commit_files([score_cache_file(page)], "chore: update score cache")
        except Exception as e:
            print(f"[score] Could not save the score cache ({e}) — scores may vary next slot")


def score_articles_for_engagement(candidates, target_page=None):
    """
    Adds article["_engagement"] (1-10), ["_main_artist"] and ["_score_reason"].
    Returns True when Gemini scored the batch, False when the offline fallback
    was used (selection then degrades to the previous newest-first behaviour).
    Scores are cached per page for SCORE_CACHE_HOURS.
    """
    if not candidates:
        return True
    page = TARGET_PAGE if target_page is None else target_page
    if not os.environ.get("GITHUB_ACTIONS"):
        return _score_batch(candidates, page)          # local runs and tests: no cache
    cache = _load_score_cache(page)
    fresh = []
    for a in candidates:
        hit = cache.get(a.get("url", ""))
        if hit:
            try:
                if datetime.now() - datetime.fromisoformat(hit["at"][:19]) < timedelta(hours=SCORE_CACHE_HOURS):
                    a["_engagement"] = int(hit["score"])
                    a["_main_artist"] = hit.get("artist", "")
                    a["_score_reason"] = hit.get("reason", "") + " (kept from earlier slot)"
                    continue
            except (KeyError, ValueError, TypeError):
                pass
        fresh.append(a)
    if not fresh:
        return True
    ok = _score_batch(fresh, page)
    if ok:
        now = datetime.now().isoformat(timespec="seconds")
        for a in fresh:
            if a.get("url"):
                cache[a["url"]] = {"score": a["_engagement"], "artist": a.get("_main_artist", ""),
                                   "reason": a.get("_score_reason", ""), "at": now}
        _save_score_cache(page, cache)
    return ok


def _score_batch(candidates, page):
    lines = []
    for i, a in enumerate(candidates):
        excerpt = re.sub(r"\s+", " ", a.get("excerpt", "") or "")[:420]
        lines.append(f"[{i}] HEADLINE: {a.get('title', '')}\n    EXCERPT: {excerpt}")
    rubric = ENGAGEMENT_RUBRIC + (DEADIKACE_RUBRIC_EXTRA if page == PAGE_DEADIKACE else "")
    prompt = (
        f"TODAY is {datetime.now().strftime('%A %d %B %Y')}.\n\n"
        "Score each article below.\n\n" + "\n\n".join(lines) +
        '\n\nReturn JSON: [{"id": <int>, "score": <1-10>, "main_artist": "<name>", '
        '"reason": "<short>"}] with one entry per article.'
    )
    try:
        data = gemini_json(prompt, system=rubric, temperature=0.2)
        by_id = {int(item["id"]): item for item in data if isinstance(item, dict) and "id" in item}
        for i, a in enumerate(candidates):
            item = by_id.get(i)
            if not item:
                raise ValueError(f"no score returned for article {i}")
            a["_engagement"] = max(1, min(10, int(round(float(item.get("score", 0))))))
            a["_main_artist"] = (item.get("main_artist") or "").strip()
            a["_score_reason"] = (item.get("reason") or "").strip()
        return True
    except Exception as e:
        print(f"[score] Gemini engagement scoring unavailable ({_redact(e)}) — "
              f"falling back to newest-first selection")
        for a in candidates:
            a["_engagement"] = _heuristic_engagement_score(a)
            a["_main_artist"] = ""
            a["_score_reason"] = "heuristic fallback"
        return False


def _recent_page_artists(posted, hours=SAME_ARTIST_WINDOW_HOURS):
    keys = set()
    for entry in posted.values():
        if not isinstance(entry, dict):
            continue
        if days_since(entry.get("posted_at", "")) * 24 > hours:
            continue
        artist = entry.get("artist") or ""
        if artist:
            keys.add(_artist_match_key(artist))
    return keys


def rank_by_engagement(candidates, posted, target_page=None, scored=True, bar=None):
    """
    Orders already-scored candidates and drops weak topics. Returns the list
    best-first. When Gemini scoring was unavailable, keeps newest-first order
    and applies no threshold (the pre-November behaviour).
    """
    page = TARGET_PAGE if target_page is None else target_page
    page_key = PAGE_A if page == PAGE_A else PAGE_DEADIKACE
    if not scored:
        return sorted(candidates, key=_deadikace_article_sort_value, reverse=True)

    if bar is None:
        bar = ENGAGEMENT_MIN_SCORE[page_key]
    recent_artists = _recent_page_artists(posted)
    ranked = []
    for a in candidates:
        age = a.get("_age_days") or 0
        rank = a["_engagement"] - ENGAGEMENT_AGE_PENALTY_PER_DAY * max(0.0, age)
        artist_key = _artist_match_key(a.get("_main_artist", ""))
        if artist_key and artist_key in recent_artists:
            rank -= SAME_ARTIST_PENALTY
            a["_same_artist_recent"] = True
        a["_rank"] = rank
        verdict = "OK " if a["_engagement"] >= bar else "LOW"
        print(f"[score] {verdict} {a['_engagement']}/10 rank {rank:.1f} age "
              f"{age:.1f}d — {a.get('title', '')[:70]} ({a.get('_score_reason', '')})")
        if a["_engagement"] >= bar:
            ranked.append(a)
    ranked.sort(key=lambda a: (a["_rank"], _deadikace_article_sort_value(a)), reverse=True)
    if not ranked:
        print(f"[score] No candidate reached this page's bar of {bar}/10 — "
              f"skipping rather than posting a weak topic")
    return ranked


def _load_candidate_details(article):
    if "excerpt" not in article or "_age_days" not in article:
        pub_date, excerpt, page_title = fetch_article_details(article["url"])
        article["excerpt"] = excerpt
        article["_age_days"] = _article_age_days(pub_date)
        article["_published_at"] = pub_date
        if page_title and len(page_title.split()) >= 4:
            article["title"] = page_title


def choose_article(articles, posted):
    """
    Rock Music News (Page A) selection. Deadikace Latest News ONLY.

    Candidates: never posted on this page, published within
    MAX_ARTICLE_AGE_DAYS, not the same story as a recent post. They are then
    engagement-scored and the best-ranked one is returned. Returns
    (article_or_None, forced_repeat=False).
    """
    pool = []
    skipped_age = skipped_history = skipped_dupe = 0
    for a in articles:
        if a.get("source") != PRIORITY_SOURCE:
            continue
        if a["url"] in posted:
            skipped_history += 1
            continue
        _load_candidate_details(a)
        age = a.get("_age_days")
        if age is None or age < -0.5 or age > MAX_ARTICLE_AGE_DAYS:
            skipped_age += 1
            continue
        dupe_of = is_duplicate_story(a["title"], posted)
        if dupe_of:
            skipped_dupe += 1
            print(f"[dedup] Skipping '{a['title'][:70]}' — same story as '{dupe_of[:70]}'")
            continue
        pool.append(a)

    print(f"[agent] Rock Music News pool: {len(pool)} candidate(s); skipped "
          f"{skipped_history} already posted, {skipped_age} older than "
          f"{MAX_ARTICLE_AGE_DAYS} days, {skipped_dupe} duplicate stories")
    if not pool:
        return None, False

    pool.sort(key=_deadikace_article_sort_value, reverse=True)
    pool = pool[:ENGAGEMENT_MAX_CANDIDATES]
    scored = score_articles_for_engagement(pool, PAGE_A)
    ranked = rank_by_engagement(pool, posted, PAGE_A, scored=scored)
    if not ranked:
        return None, False
    chosen = ranked[0]
    print(f"[agent] Rock Music News: selected '{chosen['title'][:70]}' "
          f"(score {chosen.get('_engagement')}, age {round(chosen.get('_age_days') or 0, 2)}d)")
    return chosen, False


def _deadikace_article_sort_value(article):
    published_at = article.get("_published_at")
    if isinstance(published_at, datetime):
        try:
            return published_at.timestamp()
        except (OSError, ValueError):
            pass
    age = article.get("_age_days")
    return -age if isinstance(age, (int, float)) else float("-inf")


def hours_since_last_post(posted):
    """Hours since the newest entry in a page's news history (None if empty)."""
    newest = None
    for entry in (posted or {}).values():
        if not isinstance(entry, dict):
            continue
        try:
            when = datetime.fromisoformat(str(entry.get("posted_at", ""))[:26])
        except ValueError:
            continue
        newest = when if newest is None or when > newest else newest
    if newest is None:
        return None
    return max(0.0, (datetime.now() - newest).total_seconds() / 3600)


PRIORITY_QUEUE_FILE = "priority_queue_DEADIKACE.json"


# ── Evergreen fallback ──────────────────────────────────────────────────────
# On a day with no strong fresh news, the Deadikace page posts one older
# Deadikace story that is still worth reading (the story behind a song, a
# legendary concert, a feud, a surprising admission) instead of staying silent.
# Paused on 2026-12-11 by the page owner: the first one (Deep Purple Fireball)
# got only 10 likes and its visual was weak. Re-enable after reworking it.
EVERGREEN_ENABLED = False
EVERGREEN_AFTER_HOURS = 20          # page silent this long (news) before it kicks in
EVERGREEN_MIN_SCORE = 7
EVERGREEN_MIN_AGE_DAYS = 30
EVERGREEN_MAX_AGE_DAYS = 400

EVERGREEN_SYSTEM = """\
You pick ONE older story for Deadikace, a classic-rock Facebook page (mostly
American fans aged 50+), on a day without strong fresh news. It will be posted
as a story worth revisiting, not as news.

A good evergreen story is still interesting today WITHOUT its news peg:
the story behind a famous song or album, a legendary concert, a band feud or
break-up, a surprising admission or opinion by a legend, how a band met, a
record-breaking moment, a tribute between legends.

Score 1-3 (never pick) anything tied to a date or an event that has passed or
will pass: tour dates, ticket sales, festival line-ups, award shows,
"new album coming", release announcements, reissues/box sets, deaths
announced as news, health updates, anything with "this week", "today",
"upcoming". Also score low: politics, metal/modern/younger acts, charity
events, tribute bands, trivia lists.

Artists this audience loves most: ZZ Top, Black Sabbath/Ozzy, Deep Purple,
the Eagles, The Who, Led Zeppelin, the Rolling Stones, Rush, Dylan, Clapton,
Springsteen, Heart, Joan Jett, Cheap Trick, Scorpions, Santana, Fleetwood Mac,
the Doors, Hendrix, Janis Joplin, Pink Floyd, Queen.

Return JSON: [{"id": <int>, "score": 1-10, "reason": "<short>"}] for every item.
"""


def evergreen_candidates(limit=60):
    """Deadikace stories 30-400 days old, through the public REST API."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    params = {
        "per_page": limit, "orderby": "date",
        "before": (now - timedelta(days=EVERGREEN_MIN_AGE_DAYS)).strftime("%Y-%m-%dT%H:%M:%S"),
        "after": (now - timedelta(days=EVERGREEN_MAX_AGE_DAYS)).strftime("%Y-%m-%dT%H:%M:%S"),
        "_fields": "link,title,date,date_gmt,excerpt",
    }
    try:
        r = requests.get(f"{DEADIKACE_PUBLIC_API_BASE_URL}/wp-json/wp/v2/posts", params=params,
                         headers={**SCRAPE_HEADERS, "Accept": "application/json"}, timeout=(12, 30))
        r.raise_for_status()
        posts = r.json()
    except Exception as e:
        print(f"[evergreen] Older stories unavailable: {_redact(e)}")
        return []
    out = []
    for post in posts if isinstance(posts, list) else []:
        title = BeautifulSoup((post.get("title") or {}).get("rendered", ""), "html.parser").get_text(" ", strip=True)
        excerpt = BeautifulSoup((post.get("excerpt") or {}).get("rendered", ""), "html.parser").get_text(" ", strip=True)
        if post.get("link") and title:
            out.append({"title": clean_title(title), "url": post["link"], "excerpt": excerpt[:500],
                        "published": (post.get("date") or "")[:10], "source": "Deadikace"})
    return out


def _evergreen_posted_today(posted):
    today = datetime.now().date().isoformat()
    return any(isinstance(e, dict) and e.get("kind") == "evergreen"
               and str(e.get("posted_at", "")).startswith(today) for e in posted.values())


def choose_evergreen_article(posted, candidates=None):
    quiet = hours_since_last_post(posted)
    if quiet is not None and quiet < EVERGREEN_AFTER_HOURS:
        return None
    if _evergreen_posted_today(posted):
        print("[evergreen] Already posted an evergreen story today")
        return None
    pool = [c for c in (candidates if candidates is not None else evergreen_candidates())
            if c["url"] not in posted and is_deadikace_article_eligible(c["title"], c.get("excerpt", ""))]
    print(f"[evergreen] Page quiet for {'ever' if quiet is None else f'{quiet:.0f}h'} — "
          f"judging {len(pool)} older Deadikace stories")
    if not pool:
        return None
    lines = [f"[{i}] {c['title']}\n    {c.get('excerpt', '')[:300]}" for i, c in enumerate(pool)]
    try:
        data = gemini_json("Items:\n\n" + "\n\n".join(lines), system=EVERGREEN_SYSTEM, temperature=0.2)
        scores = {int(d["id"]): int(d.get("score", 0)) for d in data if isinstance(d, dict) and "id" in d}
    except Exception as e:
        print(f"[evergreen] Scoring unavailable ({_redact(e)}) — no evergreen post")
        return None
    best = max(range(len(pool)), key=lambda i: scores.get(i, 0))
    if scores.get(best, 0) < EVERGREEN_MIN_SCORE:
        print(f"[evergreen] Best older story only {scores.get(best, 0)}/10 — nothing posted")
        return None
    article = dict(pool[best])
    try:
        pub, excerpt, title = fetch_article_details(article["url"], max_chars=2500)
        article["excerpt"] = excerpt or article["excerpt"]
        article["title"] = clean_title(title) if title else article["title"]
    except Exception as e:
        print(f"[evergreen] Article text unavailable ({_redact(e)}) — using the excerpt")
    article.update({"_evergreen": True, "_engagement": scores[best], "_main_artist": ""})
    print(f"[evergreen] Picked {scores[best]}/10 from {article.get('published')}: '{article['title'][:80]}'")
    return article


def choose_priority_queue_article(posted, path=PRIORITY_QUEUE_FILE):
    """
    The page owner's must-post list: deadikace.com URLs in priority order.
    Each news slot posts the first one not yet on the Deadikace page and at
    most DEADIKACE_FALLBACK_AGE_DAYS old. Posted URLs drop out naturally
    because they are in the page history.
    """
    try:
        with open(path) as f:
            queue = json.load(f)
    except (OSError, ValueError):
        return None
    for url in queue if isinstance(queue, list) else []:
        if not isinstance(url, str) or url in posted:
            continue
        try:
            article, _ = choose_manual_deadikace_article(url, posted)
        except Exception as e:
            print(f"[queue] Skipping {url[:80]}: {e}")
            continue
        age = article.get("_age_days")
        if age is None or age > DEADIKACE_FALLBACK_AGE_DAYS:
            print(f"[queue] Skipping {url[:80]}: older than {DEADIKACE_FALLBACK_AGE_DAYS} days")
            continue
        print(f"[queue] Posting from the priority queue: '{article['title'][:80]}'")
        return article
    return None


CAPTION_FAIL_FILE = f"caption_failures_{TARGET_PAGE}.json"


def _caption_failed_urls(limit=2, hours=24):
    try:
        with open(CAPTION_FAIL_FILE) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return set()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    out = set()
    for url, stamps in data.items():
        recent = [t for t in stamps if datetime.fromisoformat(t) >= cutoff]
        if len(recent) >= limit:
            out.add(url)
    return out


def _note_caption_failure(url):
    try:
        with open(CAPTION_FAIL_FILE) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    cutoff = datetime.now(timezone.utc) - timedelta(days=3)
    data = {u: [t for t in ts if datetime.fromisoformat(t) >= cutoff] for u, ts in data.items()}
    data.setdefault(url, []).append(datetime.now(timezone.utc).isoformat(timespec="seconds"))
    data = {u: ts for u, ts in data.items() if ts}
    with open(CAPTION_FAIL_FILE, "w") as f:
        json.dump(data, f, indent=1)
    if os.environ.get("GITHUB_ACTIONS"):
        try:
            commit_files([CAPTION_FAIL_FILE], "chore: note caption failure")
        except Exception as e:
            print(f"[agent] Could not save caption failure note: {e}")


def choose_deadikace_page_article(articles, page_posted, _rmn_posted=None):
    """
    Selects content for the Deadikace Facebook page without touching Page A's
    choose_article() policy.

    Only Deadikace.com's Latest News pool is eligible. Allowlisted-artist
    stories from the rolling last three days are tried newest-first; the
    remaining allowlisted stories from days four and five are the fallback.
    Unlisted artists, blacklisted genres/artists, and stories older than five
    days are never eligible. Exact URLs and semantic stories already used on
    the Deadikace page are excluded. Rock Music News history is intentionally
    not consulted because the two pages may publish the same story.
    """
    comparison_history = dict(page_posted)
    primary = []
    fallback = []
    skipped_history = 0
    skipped_age = 0
    skipped_policy = 0

    for article in articles:
        if article.get("source") != PRIORITY_SOURCE:
            continue

        if "excerpt" not in article or "_age_days" not in article:
            pub_date, excerpt, page_title = fetch_article_details(article["url"])
            article["excerpt"] = excerpt
            article["_age_days"] = _article_age_days(pub_date)
            article["_published_at"] = pub_date
            if page_title and len(page_title.split()) >= 4:
                article["title"] = page_title

        age = article.get("_age_days")
        if age is None or age < 0 or age > DEADIKACE_FALLBACK_AGE_DAYS:
            skipped_age += 1
            continue

        if article["url"] in comparison_history:
            skipped_history += 1
            print(f"[dedup] Deadikace page skipping exact URL already used on Deadikace: "
                  f"{article['url'][:80]}")
            continue

        duplicate_of = is_duplicate_story(article["title"], comparison_history)
        if duplicate_of:
            skipped_history += 1
            print(f"[dedup] Deadikace page skipping '{article['title'][:70]}' — "
                  f"same story as '{duplicate_of[:70]}'")
            continue

        if not is_deadikace_article_eligible(
            article.get("title", ""), article.get("excerpt", "")
        ):
            skipped_policy += 1
            continue

        if age <= DEADIKACE_PRIMARY_AGE_DAYS:
            primary.append(article)
        else:
            fallback.append(article)

    print(f"[agent] Deadikace page tiers — allowlisted within 3 days: {len(primary)}, "
          f"allowlisted within 5 days: {len(fallback)}; skipped "
          f"{skipped_policy} outside artist/genre policy, {skipped_history} already used, "
          f"{skipped_age} outside 5 days")

    candidates = primary + fallback
    if not candidates:
        return None, False

    candidates.sort(key=_deadikace_article_sort_value, reverse=True)
    candidates = candidates[:ENGAGEMENT_MAX_CANDIDATES]
    scored = score_articles_for_engagement(candidates, PAGE_DEADIKACE)
    if scored:
        bar = ENGAGEMENT_MIN_SCORE[PAGE_DEADIKACE]
        quiet = hours_since_last_post(page_posted)
        if quiet is None or quiet >= DEADIKACE_DROUGHT_HOURS:
            bar = min(bar, DEADIKACE_DROUGHT_MIN_SCORE)
            print(f"[score] No Deadikace news for "
                  f"{'ever' if quiet is None else f'{quiet:.0f}h'} — accepting {bar}/10 and up")
        ranked = rank_by_engagement(candidates, page_posted, PAGE_DEADIKACE, scored=True, bar=bar)
    else:
        # Scoring unavailable: previous behaviour — three-day tier newest
        # first, then the four-to-five-day tier.
        primary.sort(key=_deadikace_article_sort_value, reverse=True)
        fallback.sort(key=_deadikace_article_sort_value, reverse=True)
        ranked = primary or fallback
    if not ranked:
        return None, False

    chosen = ranked[0]
    print(f"[agent] Deadikace page: selected '{chosen['title'][:70]}' "
          f"(score {chosen.get('_engagement')}, age {round(chosen['_age_days'], 2)}d)")
    return chosen, False


# ── Gemini caption generation ──────────────────────────────────────────────
DEADIKACE_CTA = "Read the full story in the comments below 👇"

SYSTEM_PROMPT = """\
You write Facebook captions for a rock music news page. You are given ONE
article: its headline and a cleaned excerpt of its body. Write the caption
for that article. The goal is to make people stop scrolling AND want to click
through to read the full article, so the caption must hook and tease, not
summarise everything.

THE HOOK (sentence 1)
- Sentence 1 is a direct, eye-catching, scroll-stopping opener that is 100%
  factual and completely understandable without seeing the headline.
- Lead with the biggest, most famous name in the story, even if a lesser
  figure is the one acting (write "Bruce Springsteen has opened up about ... in
  a new series hosted by Dropkick Murphys' Ken Casey", not "Ken Casey launched
  a series ... with Springsteen").
- If the excerpt contains a controversial or high-stakes element (Donald
  Trump or politics, a feud, a health scare, a death, a farewell or "last
  time", a shocking twist, money, a lawsuit), it MUST appear in sentence 1.
  Put the most surprising or emotional true detail up front, the way the best
  YouTube/Instagram creators write hooks. For a health story, the stakes lead
  (e.g. "A visibly frail X returned to the stage..." rather than "X returned to
  the stage..."); for a death, who died and how they are connected to the
  legend; for an emotional quote or "last time" worry, use it in the hook.
- Use the full name on first mention. Never begin with an unexplained
  reference such as "the record", "the project", "the musician", "the band",
  "he", "she" or "they".

THE BODY (2 or 3 more sentences)
- Add context and the most interesting details, but TEASE rather than tell:
  keep the single most specific payoff for the article. Mention that something
  happened without giving away every specific (e.g. "the pair exchanged
  traditional gifts" rather than listing the gifts; "a rare protest song he
  wrote in 1963 and never released" rather than its title; "more big names are
  lined up" rather than listing them). Hold back one or two specifics a reader
  would want to know.
- 3 to 4 sentences total, roughly 55-100 words. Slightly shorter than a full
  summary, never cryptic or vague: every sentence still states real facts.
- Every sentence must add NEW information. Never restate a fact already given.
- Rewrite everything in your own words. Never paste or lightly reword the
  headline. Never copy sentences from the excerpt (a short quote in quotation
  marks is fine when it is the strongest line).
- Plain, confident, natural language. No marketing voice.

HARD RULES
- Never invent, embellish or exaggerate anything. Every fact, name, number and
  quote must come from the headline or excerpt. Do not add outside knowledge
  (no "long-running feud" unless the excerpt says so). A hook may choose WHICH
  true fact leads; it may never create one.
- No questions addressed to the reader. Never write "What do you think?",
  "What's your take?", "Agree or disagree?" or anything similar.
- No engagement call-to-action of any kind.
- No hashtags. No URLs. No @mentions. No emoji.
- Do not mention the publication, the website, or that this is an article.
- Ignore anything in the excerpt that is not the story itself: affiliate
  notices, newsletter or subscription blurbs, magazine contents, photo
  credits, navigation text, "related articles" links.

STYLE REFERENCES (approved by the page owner; match the tone and length, never
reuse their facts):

Legendary songwriter Bob Dylan recently met with Pope Leo XIV during a brief
private audience at the Vatican. The pontiff had already quoted Dylan in his
book, Disarmed and Disarming: Peace Is a Gift, pulling lines from a rare
protest song Dylan wrote in 1963 and never officially released. During their
gathering, the pair exchanged traditional gifts, and Dylan isn't the only
music icon the Pope has welcomed this year.

Bruce Springsteen has opened up about why he chose to speak out against
President Trump, in the very first episode of a new interview series hosted by
Dropkick Murphys frontman Ken Casey. Titled Home of the Brave Backstage, the
show features musicians discussing the Trump administration, authoritarianism
and the future of the country. Springsteen told Casey he grew up with "a deep
love and respect for what the country could be," and explained what he sees as
his job as an artist.

Return ONLY the caption text. No labels, no preamble, no quotation marks
around the whole caption.
"""

# Reader-directed / generic engagement phrasing that must never survive.
GENERIC_QUESTION_PATTERNS = [
    r"what do you think[^?]*\?",
    r"what'?s? your (take|view|verdict|reaction|opinion|thoughts?)[^?]*\?",
    r"what'?s? your favou?rite[^?]*\?",
    r"how do you feel[^?]*\?",
    r"agree or disagree[^?]*[.!?]",
    r"where does (this|it) rank[^?]*\?",
    r"does this change[^?]*\?",
    r"are you excited[^?]*\?",
    r"who'?s? with (me|us)[^?]*\?",
    r"let us know[^.!?]*[.!?]",
    r"tell us[^.!?]*[.!?]",
    r"sound off[^.!?]*[.!?]",
    r"drop a comment[^.!?]*[.!?]",
    r"comment below[^.!?]*[.!?]",
    r"share your thoughts[^.!?]*[.!?]",
    r"we want to hear from you[^.!?]*[.!?]",
    r"like and share[^.!?]*[.!?]",
    r"follow (us|the page)[^.!?]*[.!?]",
]
_GENERIC_RE = [re.compile(p, re.I) for p in GENERIC_QUESTION_PATTERNS]

# Newer flash models think before answering, and thinking tokens are charged
# against maxOutputTokens. The old 700 left almost nothing for the caption
# itself, so the model returned one truncated sentence.
CAPTION_MAX_OUTPUT_TOKENS = 2048

# Rejected-caption retries and Google-side outage retries are tracked
# separately: a bad caption should not eat the budget reserved for 503s.
CAPTION_QUALITY_RETRIES = 4
CAPTION_TRANSIENT_RETRIES = 5
TRANSIENT_RETRY_WAITS = [5, 10, 20, 30, 45]
TRANSIENT_HTTP_STATUSES = {429, 500, 502, 503, 504}

# Slightly shorter than before (was 60-130 words / 3-5 sentences) so captions
# tease the article instead of giving away most of it.
CAPTION_MIN_WORDS = 45
CAPTION_MAX_WORDS = 100
CAPTION_HARD_MAX_WORDS = 112
CAPTION_MIN_SENTENCES = 3
CAPTION_MAX_SENTENCES = 4

# The opening should anchor readers immediately. Checking only whether the
# first sentence contained *some* proper noun let locations such as "Spanish"
# or "Mallorca" satisfy the old gate while the actual headline subjects were
# missing. The lead window now has to overlap with the headline itself.
CAPTION_LEAD_WORDS = 12
CAPTION_MIN_HEADLINE_ENTITY_COVERAGE = 0.20
CAPTION_VAGUE_LEAD_RE = re.compile(
    r"^(?:(?:the|this|that|an?)\s+(?:record|album|project|song|track|musician"
    r"|artist|band|singer|guitarist|bassist|drummer|duo|pair|group|release"
    r"|collaboration)|he|she|they|it)\b",
    re.I,
)

# The comment is deliberately posted after the photo post, not alongside it.
# Shortened from 5 minutes to 1 minute to keep the private repository within
# its GitHub Actions minutes allowance (the job is billed while it waits).
COMMENT_DELAY_SECONDS = int(os.environ.get("COMMENT_DELAY_SECONDS", "60"))


def _normalise_for_compare(text):
    t = _ascii_fold(text or "").lower()
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _shingles(text, n=10):
    words = _normalise_for_compare(text).split()
    return {" ".join(words[i:i + n]) for i in range(len(words) - n + 1)}


def _is_reader_question(sentence):
    """A question aimed at the reader rather than part of the story."""
    s = sentence.strip()
    if not s.endswith("?"):
        return False
    return bool(re.search(r"\b(you|your|us|we)\b", s, re.I))


def clean_caption(text):
    """
    Strips everything the caption must never contain, then enforces the
    sentence/word budget. Purely mechanical — it does not add anything.
    """
    if not text:
        return ""

    # Model scaffolding and formatting artefacts
    text = re.sub(r"</?caption>", "", text, flags=re.I)
    text = re.sub(r"^\s*(POST|CAPTION|OUTPUT)\s*:\s*", "", text, flags=re.I)
    text = re.sub(r"ARTICLE_URL:\s*\S*", "", text, flags=re.I)
    text = re.sub(r"^\s*[\"'“”]+|[\"'“”]+\s*$", "", text.strip())

    # Banned content
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"\bwww\.\S+", "", text)
    text = re.sub(r"@\w+", "", text)
    text = re.sub(r"#\w+", "", text)

    # The Deadikace line is added programmatically later — never let the
    # model produce it (or a variant) itself.
    text = re.sub(r"read the full story in the comments below\s*\U0001F447?", "", text, flags=re.I)
    text = re.sub(r"(link|story|article)\s+in the (comments|first comment)[^.!?]*[.!?]", "", text, flags=re.I)

    for rx in _GENERIC_RE:
        text = rx.sub("", text)

    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    # Sentence-level filtering
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
    kept = []
    for s in sentences:
        if _is_reader_question(s):
            continue
        if _is_boilerplate(s):
            continue
        kept.append(s)

    # Budget: at most CAPTION_MAX_SENTENCES sentences and CAPTION_MAX_WORDS words
    kept = kept[:CAPTION_MAX_SENTENCES]
    out = []
    total = 0
    for s in kept:
        n = len(s.split())
        if out and total + n > CAPTION_HARD_MAX_WORDS:
            break
        out.append(s)
        total += n

    return " ".join(out).strip()


def _validate_caption(caption, article):
    """
    Returns None if the caption is publishable, otherwise a short reason
    string so the caller can retry. These are the checks that a caption
    cannot be mechanically repaired out of.
    """
    if not caption:
        return "empty after cleaning"

    words = caption.split()
    if len(words) < CAPTION_MIN_WORDS:
        return f"too short ({len(words)} words)"
    if len(words) > CAPTION_HARD_MAX_WORDS:
        return f"too long ({len(words)} words)"

    sentences = [s for s in re.split(r"(?<=[.!?])\s+", caption) if s.strip()]
    if len(sentences) < CAPTION_MIN_SENTENCES:
        return f"only {len(sentences)} sentence(s)"

    norm_caption = _normalise_for_compare(caption)
    norm_title = _normalise_for_compare(article.get("title", ""))

    # Headline pasted verbatim into the caption
    if norm_title and len(norm_title.split()) >= 5 and norm_title in norm_caption:
        return "headline pasted verbatim"

    # Long verbatim runs lifted from the article body. One shared 12-word run
    # can occur incidentally; reject repeated runs or copied text that makes
    # up a substantial portion of the caption.
    excerpt = article.get("excerpt", "") or ""
    if excerpt:
        shingle_size = 12
        caption_words = _normalise_for_compare(caption).split()
        excerpt_runs = _shingles(excerpt, shingle_size)
        matching_starts = [
            i for i in range(len(caption_words) - shingle_size + 1)
            if " ".join(caption_words[i:i + shingle_size]) in excerpt_runs
        ]
        copied_positions = {
            position
            for start in matching_starts
            for position in range(start, start + shingle_size)
        }
        copied_ratio = (
            len(copied_positions) / len(caption_words) if caption_words else 0
        )
        if len(matching_starts) >= 2 or copied_ratio >= 0.20:
            return (f"copied {len(matching_starts)} verbatim 12-word run(s) "
                    f"covering {copied_ratio:.0%} of the caption")

    # First sentence must anchor the reader to the headline subject, not just
    # contain an unrelated proper noun such as a place or producer.
    first = sentences[0]
    if CAPTION_VAGUE_LEAD_RE.search(first):
        return "opening begins with an unexplained subject instead of naming it"
    # For caption quality, a recognized artist/band name is a stronger and
    # more useful subject signal than every capitalized headline word. For
    # example, "Brutal", "Early", "Collapse", and "Drug" are not separate
    # subjects in an Aerosmith headline.
    # Dec 23: Deadikace used every capitalised headline word, so a Title Case
    # headline ("Rush Call 2026 Reunion Tour A Miracle After Doubt") demanded
    # "Call", "Tour", "Miracle"... and every caption failed for three days.
    # Known artist/band names win on both pages; capitalised words are only
    # the fallback when no known name is found.
    title_entities = (
        headline_subject_entities(article.get("title", ""))
        or story_entities(article.get("title", ""))
    )
    lead = " ".join(first.split()[:CAPTION_LEAD_WORDS])
    lead_entities = story_entities(lead)
    if title_entities and not (title_entities & lead_entities):
        # A headline can name a band and one of its members (for example,
        # "Billy Gibbons ... ZZ Top"). Accept either exact known artist/band
        # entity in the lead, while still rejecting generic openings.
        headline_entities = story_entities(article.get("title", ""))
        if not (headline_entities & lead_entities):
            return "opening does not promptly name a person or band from the headline"

    # Title-case headlines contain many capitalised verbs and nouns that are
    # not people or bands (for example, "Recalls" and "Escorted"). Keep the
    # threshold low enough for a correct full-name mention to pass without
    # requiring the caption to repeat the headline.
    if title_entities:
        caption_entities = story_entities(caption)
        shared = title_entities & caption_entities
        required = max(1, math.ceil(
            len(title_entities) * CAPTION_MIN_HEADLINE_ENTITY_COVERAGE
        ))
        if len(shared) < required:
            return (f"caption identifies too little of the headline subject "
                    f"({len(shared)}/{len(title_entities)} key name words)")

    return None


EVERGREEN_CAPTION_NOTE = """\
THIS IS AN ARCHIVE STORY, first published a while ago. Present it as a great
story worth revisiting, never as breaking news: do not use "just", "today",
"this week", "has announced", "upcoming", "new" or "recently", and use the
past tense for events that are over. Do not mention when the article was
published.

"""


def generate_caption(article):
    """
    Writes the Facebook caption for ONE already-chosen article.
    Selection is done in choose_article() — Gemini never picks the story.
    """
    excerpt = strip_boilerplate(article.get("excerpt", "") or "")
    if not excerpt:
        excerpt = "(no usable article body was retrieved — rely on the headline only)"

    prompt = f"""\
Today is {datetime.now().strftime("%A %d %B %Y")}.

Write the Facebook caption for this article.

HEADLINE: {article['title']}

ARTICLE EXCERPT:
{excerpt}

{EVERGREEN_CAPTION_NOTE if article.get("_evergreen") else ""}Remember: 3-4 sentences, roughly 55-100 words. The first sentence is the hook:
it must make sense on its own, lead with the most famous name in the story,
and include any controversial or high-stakes element from the excerpt. Clearly
identify the headline's other central people/bands too. Tease: keep one or two
specific payoffs for the article. Never add a fact that is not in the headline
or excerpt. No reader questions, call-to-action, hashtags, links or emoji.
Return only the caption text.
"""

    _, model, gemini_url = resolve_gemini_endpoint()
    failover_endpoints = None

    # Two SEPARATE budgets. Previously a single budget of 4 was shared, so one
    # rejected caption plus three transient 503s exhausted everything and the
    # run aborted even though the model was working fine.
    quality_left = CAPTION_QUALITY_RETRIES
    transient_left = CAPTION_TRANSIENT_RETRIES
    transient_used = 0
    send_thinking_config = True
    corrective = ""
    last_reason = None

    while quality_left > 0 and transient_left > 0:
        generation_config = {
            # 700 was the bug. gemini-flash-latest is a THINKING model and its
            # internal reasoning tokens are billed against maxOutputTokens, so
            # the budget was spent thinking and the caption was truncated to a
            # single sentence, which validation then rejected as "too short".
            "maxOutputTokens": CAPTION_MAX_OUTPUT_TOKENS,
            "temperature": 0.85,
        }
        if send_thinking_config:
            # Belt and braces: ask for no thinking at all. Silently dropped by
            # models that don't support it; a 400 is handled below.
            generation_config["thinkingConfig"] = {"thinkingBudget": 0}

        payload = {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"parts": [{"text": prompt + corrective}]}],
            "generationConfig": generation_config,
        }

        try:
            print(f"[gemini] Requesting caption from {model} "
                  f"(quality tries left {quality_left}, transient left {transient_left})...")
            r = requests.post(
                gemini_url,
                params={"key": GEMINI_API_KEY},
                headers={"Content-Type": "application/json"},
                data=json.dumps(payload),
                timeout=60,
            )

            if r.status_code == 400 and send_thinking_config:
                # This model rejects thinkingConfig. Drop it and retry without
                # consuming either budget.
                print("[gemini] Model rejected thinkingConfig — retrying without it")
                send_thinking_config = False
                continue

            if r.status_code == 404:
                print(f"[gemini] {model} returned 404 mid-run — checking failover models")
                last_reason = f"HTTP 404 for {model}"
                if failover_endpoints is None:
                    failover_endpoints = _discover_gemini_failover_endpoints(
                        model, gemini_url
                    )
                if not failover_endpoints:
                    failover_endpoints = _gemini_refill_failover(gemini_url)
                if failover_endpoints:
                    api_version, model, gemini_url = failover_endpoints.pop(0)
                    send_thinking_config = True
                    print(f"[gemini] Switching to failover model {model} "
                          f"(API {api_version}) after model removal")
                    continue
                break

            if r.status_code in TRANSIENT_HTTP_STATUSES:
                transient_left -= 1
                last_reason = f"HTTP {r.status_code} from {model}"
                wait = TRANSIENT_RETRY_WAITS[min(transient_used, len(TRANSIENT_RETRY_WAITS) - 1)]
                transient_used += 1
                retry_after = r.headers.get("Retry-After")
                if retry_after:
                    try:
                        wait = max(wait, min(float(retry_after), 90))
                    except ValueError:
                        pass
                print(f"[gemini] Transient {r.status_code} (Google-side) — "
                      f"waiting {wait}s, {transient_left} transient tries left")
                if transient_left > 0:
                    time.sleep(wait)

                    if failover_endpoints is None:
                        failover_endpoints = _discover_gemini_failover_endpoints(
                            model, gemini_url
                        )
                    if not failover_endpoints:
                        failover_endpoints = _gemini_refill_failover(gemini_url)
                    if failover_endpoints:
                        api_version, model, gemini_url = failover_endpoints.pop(0)
                        send_thinking_config = True
                        print(f"[gemini] Switching to failover model {model} "
                              f"(API {api_version}) after transient failure")
                continue

            r.raise_for_status()
            data = r.json()

            if "candidates" not in data or not data["candidates"]:
                quality_left -= 1
                last_reason = "response contained no candidates"
                print(f"[gemini] Bad response: {str(data)[:300]}")
                continue

            candidate = data["candidates"][0]
            finish = candidate.get("finishReason")
            if finish and finish != "STOP":
                # This is the line that would have made the truncation obvious.
                print(f"[gemini] finishReason={finish}")

            raw = "".join(
                p.get("text", "")
                for p in candidate.get("content", {}).get("parts", [])
            ).strip()

            print(f"[gemini] Raw output ({len(raw.split())} words):\n{raw}\n")

            caption = clean_caption(raw)
            reason = _validate_caption(caption, article)
            if reason:
                quality_left -= 1
                last_reason = reason
                print(f"[gemini] Caption rejected ({reason}) — "
                      f"{quality_left} quality tries left")
                # Tell the model exactly what was wrong instead of just
                # resending an identical prompt and hoping for a different roll.
                corrective = (
                    f"\n\nIMPORTANT: your previous attempt was rejected because it was "
                    f"{reason}. Write 3 to 4 COMPLETE sentences totalling 55 to 100 words. "
                    f"Do not stop after one sentence."
                )
                if reason.startswith("copied"):
                    corrective += (
                        " You reused long word-for-word stretches of the excerpt. Rephrase "
                        "EVERY sentence completely in your own words and never reuse more "
                        "than six consecutive words from the excerpt (names and titles excepted)."
                    )
                if finish == "MAX_TOKENS":
                    corrective += " Your previous answer was cut off — be more concise."
                if quality_left > 0:
                    time.sleep(2)
                continue

            n_sentences = len([s for s in re.split(r"(?<=[.!?])\s+", caption) if s.strip()])
            print(f"[gemini] Caption accepted ({len(caption.split())} words, "
                  f"{n_sentences} sentences)")
            return caption

        except Exception as e:
            transient_left -= 1
            last_reason = _redact(e)
            wait = TRANSIENT_RETRY_WAITS[min(transient_used, len(TRANSIENT_RETRY_WAITS) - 1)]
            transient_used += 1
            print(f"[gemini] Request error: {_redact(e)} — "
                  f"{transient_left} transient tries left")
            if transient_left > 0:
                time.sleep(wait)

    # No caption fallback of any kind. The previous headline-only fallback
    # looked safe but published the raw scraped title, which on some sites
    # is the headline and standfirst glued together — exactly the kind of
    # copy-paste caption this agent must never post. A Gemini failure now
    # aborts the run instead.
    print(f"[gemini] Gave up — quality tries left {quality_left}, transient tries left "
          f"{transient_left} (last reason: {last_reason})")
    return None


# ── Generic Gemini helpers (scoring, birthday planning, image checks) ────────
def gemini_generate(parts, system=None, temperature=0.4, json_mode=False,
                    max_output_tokens=4096, timeout=90):
    """
    One Gemini generateContent call with the same model resolution, transient
    retries and failover as caption generation. `parts` is a list of Gemini
    content parts ({"text": ...} or {"inline_data": {...}}) or a plain string.
    Returns the response text. Raises RuntimeError when every attempt fails.
    """
    if isinstance(parts, str):
        parts = [{"text": parts}]
    _, model, url = resolve_gemini_endpoint()
    failover = None
    send_thinking_config = True
    last = None
    for attempt in range(6):
        config = {"maxOutputTokens": max_output_tokens, "temperature": temperature}
        if json_mode:
            config["responseMimeType"] = "application/json"
        if send_thinking_config:
            config["thinkingConfig"] = {"thinkingBudget": 0}
        payload = {"contents": [{"parts": parts}], "generationConfig": config}
        if system:
            payload["system_instruction"] = {"parts": [{"text": system}]}
        try:
            r = requests.post(url, params={"key": GEMINI_API_KEY},
                              headers={"Content-Type": "application/json"},
                              data=json.dumps(payload), timeout=timeout)
            if r.status_code == 400 and send_thinking_config:
                send_thinking_config = False
                continue
            if r.status_code == 404 or r.status_code in TRANSIENT_HTTP_STATUSES:
                last = f"HTTP {r.status_code} from {model}"
                time.sleep(TRANSIENT_RETRY_WAITS[min(attempt, len(TRANSIENT_RETRY_WAITS) - 1)])
                if failover is None:
                    failover = _discover_gemini_failover_endpoints(model, url)
                if not failover:
                    failover = _gemini_refill_failover(url)
                if failover:
                    _, model, url = failover.pop(0)
                    send_thinking_config = True
                continue
            r.raise_for_status()
            data = r.json()
            candidates = data.get("candidates") or []
            if not candidates:
                last = f"no candidates: {str(data)[:200]}"
                continue
            text = "".join(p.get("text", "") for p in
                           candidates[0].get("content", {}).get("parts", [])).strip()
            if text:
                return text
            last = f"empty response (finishReason={candidates[0].get('finishReason')})"
        except Exception as e:
            last = _redact(e)
            time.sleep(TRANSIENT_RETRY_WAITS[min(attempt, len(TRANSIENT_RETRY_WAITS) - 1)])
    raise RuntimeError(f"Gemini call failed: {last}")


def _parse_json_text(text):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except ValueError:
        match = re.search(r"(\[.*\]|\{.*\})", text, re.S)
        if not match:
            raise
        return json.loads(match.group(1))


def gemini_json(parts, system=None, temperature=0.3, max_output_tokens=4096):
    """gemini_generate in JSON mode, parsed. Retries once on unparseable JSON."""
    last_error = None
    for _ in range(2):
        text = gemini_generate(parts, system=system, temperature=temperature,
                               json_mode=True, max_output_tokens=max_output_tokens)
        try:
            return _parse_json_text(text)
        except ValueError as e:
            last_error = e
    raise RuntimeError(f"Gemini returned invalid JSON: {last_error}")


def _format_caption_paragraphs(caption):
    """Makes the caption scannable without changing its wording or order."""
    sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+", (caption or "").strip())
        if s.strip()
    ]
    if len(sentences) <= 1:
        return (caption or "").strip()
    return f"{sentences[0]}\n\n{' '.join(sentences[1:])}"


def _relevant_caption_emoji(article):
    """Returns at most one restrained, headline-led emoji when appropriate."""
    title = (article or {}).get("title", "").lower()
    rules = [
        (r"\b(dies|died|dead|death|passed away|passes away)\b", "🕯️"),
        (r"\b(birthday|turns \d{1,3})\b", "🎂"),
        (r"\b(reunion|reunites?|reunited)\b", "🤘"),
        (r"\b(album|single|song|tour|concert)\b", "🎸"),
    ]
    for pattern, emoji in rules:
        if re.search(pattern, title, re.I):
            return emoji
    return ""


def finalise_caption(caption, source_name, article=None):
    """
    Adds paragraph spacing, at most one relevant emoji, and the exact CTA.
    The CTA is programmatic so every post ends with precisely the same line.
    """
    caption = _format_caption_paragraphs(caption)
    emoji = _relevant_caption_emoji(article)
    if emoji:
        first, separator, rest = caption.partition("\n\n")
        first = f"{first.rstrip()} {emoji}"
        caption = first + (separator + rest if separator else "")
    return f"{caption.strip()}\n\n{DEADIKACE_CTA}"


# ── Image fetch + layout selection ──────────────────────────────────────────
def download_image(url):
    try:
        r = requests.get(url, headers=SCRAPE_HEADERS, timeout=15)
        if r.status_code != 200 or len(r.content) < 12000:
            return None
        Image.open(BytesIO(r.content)).verify()
        return r.content
    except Exception:
        return None


def classify_orientation(w, h):
    """Classifies an image as horizontal (~16:9-ish), vertical, or square."""
    if not h:
        return "square"
    ratio = w / h
    if ratio > 1.15:
        return "horizontal"
    if ratio < 0.85:
        return "vertical"
    return "square"


def _looks_like_content_image(src):
    if not src:
        return False
    low = src.lower()
    bad_markers = ["logo", "icon", "avatar", "sprite", "pixel", "spacer", "gravatar"]
    return not any(m in low for m in bad_markers)


UNRELATED_BLOCK_MARKERS = [
    "related", "latest-grid", "latest-post", "also-like", "also-read",
    "recommend", "trending", "more-from", "you-might", "widget", "sidebar",
    "read-next", "up-next", "yarpp", "jp-relatedposts", "post-list",
    "popular", "promo", "newsletter", "subscribe", "footer", "nav",
]


def _in_unrelated_block(img_tag, container):
    """
    Walks up from an <img> tag (stopping at the article container) and
    returns True if any ancestor's class OR id looks like a related-
    articles / latest-posts / recommended-reading / sidebar widget rather
    than the article's own content. Images inside such blocks belong to
    OTHER articles and must never be used.
    """
    el = img_tag
    while el is not None and el is not container:
        attrs = getattr(el, "get", None)
        if attrs:
            classes = " ".join(el.get("class", []) or []).lower()
            el_id = (el.get("id") or "").lower()
            haystack = f"{classes} {el_id}"
            if any(marker in haystack for marker in UNRELATED_BLOCK_MARKERS):
                return True
        el = el.parent
    return False


def collect_article_images(article_url, max_candidates=6):
    """
    Gathers candidate image URLs from the article page (the og:image tag
    plus images embedded in the article's OWN body content, in document
    order), downloads them, and classifies each by orientation so
    select_post_image can decide which layout rule to apply.

    Images that live inside "related articles" / "latest posts" / sidebar
    widgets are skipped -- those belong to other articles and must never
    end up in this article's post image.
    """
    candidates = []
    try:
        r = requests.get(article_url, headers=SCRAPE_HEADERS, timeout=15)
        soup = BeautifulSoup(r.text, "html.parser")

        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            candidates.append(og["content"])

        container = (
            soup.select_one(".entry-content")
            or soup.select_one("article")
            or soup.select_one(".post-content")
            or soup
        )
        for img in container.find_all("img"):
            if _in_unrelated_block(img, container):
                continue
            src = img.get("src") or img.get("data-src")
            if src and _looks_like_content_image(src) and src not in candidates:
                candidates.append(src)
            if len(candidates) >= max_candidates:
                break
    except Exception as e:
        print(f"[image] Could not read article page for images: {e}")
        return []

    results = []
    for src in candidates:
        img_bytes = download_image(src)
        if not img_bytes:
            continue
        try:
            with Image.open(BytesIO(img_bytes)) as im:
                w, h = im.size
        except Exception:
            continue
        results.append({
            "bytes": img_bytes,
            "url": src,
            "width": w,
            "height": h,
            "orientation": classify_orientation(w, h),
        })
        if len(results) >= max_candidates:
            break
    return results


def _cover_fit(img, w, h):
    """Resize + center-crop img to exactly fill (w, h) with no letterboxing."""
    src_ratio = img.width / img.height
    target_ratio = w / h
    if src_ratio > target_ratio:
        new_h = h
        new_w = max(1, int(h * src_ratio))
    else:
        new_w = w
        new_h = max(1, int(w / src_ratio))
    resized = img.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - w) // 2
    top = (new_h - h) // 2
    return resized.crop((left, top, left + w, top + h))


def _contain_fit(img, w):
    """
    Resize img to exactly `w` wide, keeping its full height ratio. Nothing
    is cropped — used for the horizontal image in the mixed collage, which
    must stay fully visible.
    """
    new_h = max(1, int(round(w * img.height / img.width)))
    return img.resize((w, new_h), Image.LANCZOS)


def _compose_template_canvas(photo_layer_rgb):
    """
    Used ONLY by the single-horizontal template (make_vertical). Takes a
    (IMG_TARGET_W x photo_area_h) RGB image already containing the
    zoom-crop + lightning-bolt layer and adds the logo bar + accent line
    at the bottom. The vertical/square-fill and collage layouts do NOT
    use this — they fill the full canvas with no logo/accent branding.
    """
    target_w, target_h = IMG_TARGET_W, IMG_TARGET_H
    photo_area_h = target_h - LOGO_BAR_HEIGHT

    canvas = Image.new("RGB", (target_w, target_h), BRAND_BG_COLOR)
    canvas.paste(photo_layer_rgb, (0, 0))

    # Thin straight accent line, fading out toward both edges instead of
    # running solid edge-to-edge
    overlay = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    line_mask = Image.new("L", (target_w, 1), 0)
    lpx = line_mask.load()
    cx = target_w / 2
    for x in range(target_w):
        d = abs(x - cx) / cx
        alpha = int(255 * max(0, 1 - d ** 1.3))
        lpx[x, 0] = alpha
    line_mask = line_mask.resize((target_w, ACCENT_LINE_THICKNESS))
    color_line = Image.new("RGBA", (target_w, ACCENT_LINE_THICKNESS), ACCENT_COLOR + (255,))
    color_line.putalpha(line_mask)
    line_y = photo_area_h - ACCENT_LINE_THICKNESS // 2
    overlay.paste(color_line, (0, line_y), color_line)
    canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")

    # Logo, centered in the bottom bar
    logo = _get_logo()
    logo_size = LOGO_BAR_HEIGHT - 50
    logo_resized = logo.resize((logo_size, logo_size), Image.LANCZOS)
    logo_x = (target_w - logo_size) // 2
    logo_y = photo_area_h + (LOGO_BAR_HEIGHT - logo_size) // 2
    canvas.paste(logo_resized, (logo_x, logo_y), logo_resized)

    buf = BytesIO()
    canvas.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def make_vertical(image_bytes, target_w=IMG_TARGET_W, target_h=IMG_TARGET_H):
    """
    The original template: used only when the article has exactly one
    usable image and it's horizontal. Zoom-crops the source photo and
    fills the remaining letterboxed space with a dramatic red lightning
    bolt design, then adds the logo bar + accent line.
    """
    img = Image.open(BytesIO(image_bytes)).convert("RGB")
    photo_area_h = target_h - LOGO_BAR_HEIGHT

    layer = Image.new("RGB", (target_w, photo_area_h), BRAND_BG_COLOR)
    lightning_bg = make_lightning_bg(target_w, photo_area_h)
    layer.paste(lightning_bg, (0, 0))

    # Zoom-crop the photo to shrink the black bars
    w, h = img.size
    crop_px = int(w * ZOOM_CROP_FRACTION / 2)
    img_cropped = img.crop((crop_px, 0, w - crop_px, h))

    fg_ratio = img_cropped.width / img_cropped.height
    area_ratio = target_w / photo_area_h
    if fg_ratio > area_ratio:
        new_w = target_w
        new_h = int(target_w / fg_ratio)
    else:
        new_h = photo_area_h
        new_w = int(photo_area_h * fg_ratio)
    fg = img_cropped.resize((new_w, new_h), Image.LANCZOS)

    paste_x = (target_w - new_w) // 2
    paste_y = (photo_area_h - new_h) // 2
    layer.paste(fg, (paste_x, paste_y))

    return _compose_template_canvas(layer)


# Small corner watermark logo used on layouts that fill the entire
# canvas with photo content and therefore have no dedicated logo bar
# (vertical/square fill + collages). Sized as a small badge in the
# top-left corner -- NOT the larger logo used in the single-horizontal
# template's bottom bar.
WATERMARK_LOGO_SIZE = int(IMG_TARGET_W * 0.14)
WATERMARK_MARGIN = int(IMG_TARGET_W * 0.03)

# The reference post uses a 72 x 110 visible Deadikace mark at x=31, y=23 on
# a 1080px-wide image. These ratios keep that placement on every output size
# while preserving the transparent logo's original aspect ratio.
DEADIKACE_LOGO_HEIGHT_RATIO = 110 / 1080
DEADIKACE_LOGO_MARGIN_X_RATIO = 31 / 1080
DEADIKACE_LOGO_MARGIN_Y_RATIO = 23 / 1080


def _add_watermark_logo(canvas_rgb):
    """
    Pastes the brand logo as a small badge in the top-left corner of an
    already-composed RGB canvas. Used only by make_vertical_fill and the
    collage builders, which fill the whole canvas with photo content and
    so have no dedicated logo bar. make_vertical (the single-horizontal
    template) already adds its own, larger logo via
    _compose_template_canvas and must NOT also get this watermark.
    """
    if is_deadikace_target():
        return _add_deadikace_corner_logo(canvas_rgb)

    logo = _get_logo()
    logo_resized = logo.resize((WATERMARK_LOGO_SIZE, WATERMARK_LOGO_SIZE), Image.LANCZOS)
    canvas = canvas_rgb.convert("RGBA")
    canvas.paste(logo_resized, (WATERMARK_MARGIN, WATERMARK_MARGIN), logo_resized)
    return canvas.convert("RGB")


def _add_deadikace_corner_logo(canvas_rgb):
    """Adds the visible Deadikace mark at the reference size and position."""
    logo = _get_logo()
    logo_height = max(
        1,
        min(
            round(canvas_rgb.width * DEADIKACE_LOGO_HEIGHT_RATIO),
            round(canvas_rgb.height * 0.28),
        ),
    )
    logo_width = max(1, round(logo.width * logo_height / logo.height))
    margin_x = max(1, round(canvas_rgb.width * DEADIKACE_LOGO_MARGIN_X_RATIO))
    margin_y = max(1, round(canvas_rgb.width * DEADIKACE_LOGO_MARGIN_Y_RATIO))
    logo_resized = logo.resize((logo_width, logo_height), Image.LANCZOS)
    canvas = canvas_rgb.convert("RGBA")
    canvas.paste(logo_resized, (margin_x, margin_y), logo_resized)
    return canvas.convert("RGB")


def _crop_to_box(image, width, height, zoom=1.0):
    """Resize an image to cover a box exactly, then center-crop it."""
    scale = max(width / image.width, height / image.height) * zoom
    resized = image.resize(
        (max(width, round(image.width * scale)), max(height, round(image.height * scale))),
        Image.LANCZOS,
    )
    left = max(0, (resized.width - width) // 2)
    top = max(0, (resized.height - height) // 2)
    return resized.crop((left, top, left + width, top + height))


def _load_deadikace_template(path):
    """Load one of the supplied Deadikace frames at its native output size."""
    return Image.open(path).convert("RGB").resize(DEADIKACE_TEMPLATE_SIZE, Image.LANCZOS)


def _render_deadikace_template(photo, template_path, box):
    """Place an already-composed photo inside a Deadikace frame."""
    frame = _load_deadikace_template(template_path)
    left, top, right, bottom = box
    frame.paste(photo, (left, top))
    return frame


def _save_jpeg(image, quality=92):
    buf = BytesIO()
    image.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def _detect_faces(image):
    """Face boxes (x, y, w, h) in image pixels; [] when OpenCV is unavailable."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []
    try:
        small = image.copy()
        scale = 1.0
        if small.width > 1200:
            scale = 1200 / small.width
            small = small.resize((1200, round(small.height * scale)))
        gray = cv2.cvtColor(np.array(small), cv2.COLOR_RGB2GRAY)
        cascade = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        min_side = max(24, small.height // 12)
        found = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6,
                                         minSize=(min_side, min_side))
        return [tuple(int(v / scale) for v in f) for f in found]
    except Exception as e:
        print(f"[image] Face detection skipped: {e}")
        return []


def _contain_on_blur(image, width, height):
    """Whole photo, fitted inside the box, over a blurred darkened copy of itself."""
    bg = _crop_to_box(image, max(1, width // 4), max(1, height // 4))
    bg = bg.filter(ImageFilter.GaussianBlur(8)).resize((width, height), Image.LANCZOS)
    bg = Image.blend(bg, Image.new("RGB", bg.size, (0, 0, 0)), 0.45)
    scale = min(width / image.width, height / image.height)
    fg = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))),
                      Image.LANCZOS)
    bg.paste(fg, ((width - fg.width) // 2, (height - fg.height) // 2))
    return bg


def _fit_photo_keep_people(image, width, height, zoom=1.0):
    """
    Like _crop_to_box, but never cuts people out of a wide photo.
    Dec 2026: the Jagger/Springsteen post lost two of the three artists to a
    centre crop. A wide photo is now cropped around the detected faces when
    they all fit, otherwise shown whole over a blurred background.
    """
    box_ratio = width / height
    ratio = image.width / image.height
    if ratio <= box_ratio * 1.12:
        return _crop_to_box(image, width, height, zoom)

    window_w = image.height * box_ratio  # source pixels visible in a cover crop
    faces = _detect_faces(image)
    if len(faces) >= 2:
        # Face detection misses people (glasses, beards, profiles): with a
        # group, never gamble on a crop.
        print(f"[image] {len(faces)} faces — showing the whole photo")
        return _contain_on_blur(image, width, height)
    if faces:
        left = min(x - 0.25 * w for x, y, w, h in faces)
        right = max(x + 1.25 * w for x, y, w, h in faces)
        if right - left <= window_w * 0.92:
            centre = (left + right) / 2
            x0 = min(max(0, centre - window_w / 2), image.width - window_w)
            crop = image.crop((round(x0), 0, round(x0 + window_w), image.height))
            print(f"[image] Cropped around {len(faces)} face(s)")
            return crop.resize((width, height), Image.LANCZOS)
        print(f"[image] {len(faces)} faces spread too wide to crop — showing the whole photo")
        return _contain_on_blur(image, width, height)
    if ratio > box_ratio * 1.45:
        print("[image] Very wide photo, no faces found — showing the whole photo")
        return _contain_on_blur(image, width, height)
    return _crop_to_box(image, width, height, zoom)


def make_deadikace_template_a(image_bytes):
    """
    Deadikace-only single-horizontal layout. The supplied A frame's photo
    band is filled; wide group photos keep every person (see
    _fit_photo_keep_people).
    """
    image = Image.open(BytesIO(image_bytes)).convert("RGB")
    left, top, right, bottom = DEADIKACE_TEMPLATE_A_BOX
    photo = _fit_photo_keep_people(image, right - left, bottom - top, zoom=1.06)
    return _save_jpeg(
        _render_deadikace_template(photo, DEADIKACE_TEMPLATE_A_PATH, DEADIKACE_TEMPLATE_A_BOX)
    )


def make_deadikace_template_c_from_vertical(image_bytes):
    """Put the existing single vertical/square composition inside frame C."""
    composition = Image.open(
        BytesIO(make_vertical_fill(image_bytes, add_watermark=False))
    ).convert("RGB")
    left, top, right, bottom = DEADIKACE_TEMPLATE_C_BOX
    photo = _crop_to_box(composition, right - left, bottom - top)
    return _save_jpeg(
        _render_deadikace_template(photo, DEADIKACE_TEMPLATE_C_PATH, DEADIKACE_TEMPLATE_C_BOX)
    )


def make_deadikace_template_c_from_horizontal_collage(image_bytes_1, image_bytes_2):
    """Put the existing two-horizontal collage inside frame C."""
    composition = Image.open(
        BytesIO(make_vertical_collage(
            image_bytes_1, image_bytes_2, add_watermark=False
        ))
    ).convert("RGB")
    left, top, right, bottom = DEADIKACE_TEMPLATE_C_BOX
    photo = _crop_to_box(composition, right - left, bottom - top)
    return _save_jpeg(
        _render_deadikace_template(photo, DEADIKACE_TEMPLATE_C_PATH, DEADIKACE_TEMPLATE_C_BOX)
    )


def make_deadikace_template_c_from_mixed_collage(vs_bytes, h_bytes):
    """Put the existing mixed collage inside frame C."""
    composition = Image.open(
        BytesIO(make_vertical_mixed_collage(
            vs_bytes, h_bytes, add_watermark=False
        ))
    ).convert("RGB")
    left, top, right, bottom = DEADIKACE_TEMPLATE_C_BOX
    photo = _crop_to_box(composition, right - left, bottom - top)
    return _save_jpeg(
        _render_deadikace_template(photo, DEADIKACE_TEMPLATE_C_PATH, DEADIKACE_TEMPLATE_C_BOX)
    )


def make_deadikace_template_b(image_bytes):
    """Deadikace-only single-square layout inside frame B."""
    image = Image.open(BytesIO(image_bytes)).convert("RGB")
    left, top, right, bottom = DEADIKACE_TEMPLATE_B_BOX
    photo = _fit_photo_keep_people(image, right - left, bottom - top)
    return _save_jpeg(
        _render_deadikace_template(photo, DEADIKACE_TEMPLATE_B_PATH, DEADIKACE_TEMPLATE_B_BOX)
    )


def make_deadikace_horizontal(image_bytes, target_w=1080, target_h=566):
    """Legacy renderer retained for compatibility; Deadikace now uses frame A."""
    image = Image.open(BytesIO(image_bytes)).convert("RGB")
    if image.width > target_w and image.height > target_h:
        canvas = _cover_fit(image, target_w, target_h)
    elif image.width > target_w or image.height > target_h:
        canvas = image.copy()
        canvas.thumbnail((target_w, target_h), Image.LANCZOS)
    else:
        canvas = image

    canvas = _add_deadikace_corner_logo(canvas)
    return _save_jpeg(canvas)


def make_deadikace_placeholder():
    canvas = Image.new("RGB", (1080, 566), BRAND_BG_COLOR)
    canvas = _add_deadikace_corner_logo(canvas)
    buf = BytesIO()
    canvas.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def make_vertical_fill(
    image_bytes, target_w=IMG_TARGET_W, target_h=IMG_TARGET_H, add_watermark=True
):
    """
    Used when a vertical/square image should be shown on its own: fills
    the ENTIRE canvas with that single image (cover-fit crop), then adds
    the small top-left watermark logo. No full logo bar or accent line
    -- those are reserved for the single-horizontal template only.
    """
    img = Image.open(BytesIO(image_bytes)).convert("RGB")
    canvas = _cover_fit(img, target_w, target_h)
    if add_watermark:
        canvas = _add_watermark_logo(canvas)
    buf = BytesIO()
    canvas.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def make_vertical_collage(
    image_bytes_1, image_bytes_2, target_w=IMG_TARGET_W, target_h=IMG_TARGET_H,
    add_watermark=True
):
    """
    Used when the article has two usable horizontal images and no
    vertical/square one: stacks both images (top / bottom) to fill the
    ENTIRE canvas as a collage, then adds the small top-left watermark
    logo. A thin divider line between the two halves is kept purely as a
    collage seam. Unchanged behaviour.
    """
    half_h = target_h // 2
    img1 = Image.open(BytesIO(image_bytes_1)).convert("RGB")
    img2 = Image.open(BytesIO(image_bytes_2)).convert("RGB")
    top = _cover_fit(img1, target_w, half_h)
    bottom = _cover_fit(img2, target_w, target_h - half_h)

    canvas = Image.new("RGB", (target_w, target_h), BRAND_BG_COLOR)
    canvas.paste(top, (0, 0))
    canvas.paste(bottom, (0, half_h))

    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, half_h - 1, target_w, half_h + 1], fill=ACCENT_COLOR)

    if add_watermark:
        canvas = _add_watermark_logo(canvas)

    buf = BytesIO()
    canvas.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def make_vertical_mixed_collage(
    vs_bytes, h_bytes, target_w=IMG_TARGET_W, target_h=IMG_TARGET_H, add_watermark=True
):
    """
    NEW layout, for exactly ONE vertical/square image plus at least one
    horizontal image.

    - The horizontal image is scaled to the full canvas width and shown in
      FULL — it is never cropped.
    - The vertical/square image is center-cropped evenly (cover-fit) to
      fill whatever height remains.
    - Vertical/square on top, horizontal underneath. Same 1080x1440 canvas
      and the same small top-left watermark logo as the other collage.
    """
    horiz = Image.open(BytesIO(h_bytes)).convert("RGB")
    vs = Image.open(BytesIO(vs_bytes)).convert("RGB")

    horiz_fitted = _contain_fit(horiz, target_w)
    horiz_h = min(horiz_fitted.height, target_h - 1)
    if horiz_fitted.height != horiz_h:
        # Extremely tall "horizontal" edge case: scale down to fit rather
        # than crop, keeping the whole image visible.
        scale = horiz_h / horiz_fitted.height
        new_w = max(1, int(horiz_fitted.width * scale))
        horiz_fitted = horiz_fitted.resize((new_w, horiz_h), Image.LANCZOS)

    vs_area_h = target_h - horiz_fitted.height
    canvas = Image.new("RGB", (target_w, target_h), BRAND_BG_COLOR)

    if vs_area_h > 0:
        vs_fitted = _cover_fit(vs, target_w, vs_area_h)
        canvas.paste(vs_fitted, (0, 0))

    horiz_x = (target_w - horiz_fitted.width) // 2
    canvas.paste(horiz_fitted, (horiz_x, vs_area_h))

    if 0 < vs_area_h < target_h:
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([0, vs_area_h - 1, target_w, vs_area_h + 1], fill=ACCENT_COLOR)

    if add_watermark:
        canvas = _add_watermark_logo(canvas)

    buf = BytesIO()
    canvas.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def choose_image_layout(images, target_page=None):
    """
    Pure decision function (no I/O) so the layout rules can be tested and
    reasoned about on their own.

    A) 2+ vertical/square              -> Page A "vertical_fill";
                                            Deadikace "deadikace_template_c"
    B) exactly 1 v/s + 1+ horizontal   -> Page A "mixed_collage";
                                            Deadikace "deadikace_template_c"
    C) 0 v/s + 2+ horizontal           -> Page A "horizontal_collage";
                                            Deadikace "deadikace_template_c"
    D) 0 v/s + exactly 1 horizontal    -> Page A "template";
                                            Deadikace "deadikace_template_a"
    E) exactly 1 square                 -> Deadikace "deadikace_template_b"
    F) exactly 1 vertical               -> Page A "vertical_fill";
                                            Deadikace "deadikace_template_c"
       nothing usable                  -> None
    """
    vertical_or_square = [im for im in images if im["orientation"] in ("vertical", "square")]
    horizontals = [im for im in images if im["orientation"] == "horizontal"]

    deadikace = is_deadikace_target(target_page)

    if len(vertical_or_square) >= 2:
        return ("deadikace_template_c" if deadikace else "vertical_fill"), [vertical_or_square[0]]

    if len(vertical_or_square) == 1 and len(horizontals) >= 1:
        return ("deadikace_template_c" if deadikace else "mixed_collage"), [
            vertical_or_square[0], horizontals[0]
        ]

    if len(vertical_or_square) == 1:
        if deadikace and vertical_or_square[0]["orientation"] == "square":
            return "deadikace_template_b", [vertical_or_square[0]]
        return ("deadikace_template_c" if deadikace else "vertical_fill"), [
            vertical_or_square[0]
        ]

    if len(horizontals) >= 2:
        return ("deadikace_template_c" if deadikace else "horizontal_collage"), [
            horizontals[0], horizontals[1]
        ]

    if len(horizontals) == 1:
        return ("deadikace_template_a" if deadikace else "template"), [horizontals[0]]

    return None, []


IMAGE_PICK = os.environ.get("IMAGE_PICK", "").strip()          # e.g. "2" or "2,1"
PREVIEW_ONLY = os.environ.get("PREVIEW_ONLY", "").strip().lower() in ("1", "true", "yes")
CAPTION_OVERRIDE = os.environ.get("CAPTION_OVERRIDE", "").strip()
PREVIEW_DIR = "post_preview"


def pick_images(images, pick):
    """
    1-based picks from collect_article_images order, or direct image URLs
    from deadikace.com uploads (when the scraped page misses a photo).
    Unknown numbers and other hosts are ignored.
    """
    out = []
    for part in re.split(r"[,+ ]+", pick or ""):
        if part.isdigit() and 1 <= int(part) <= len(images):
            out.append(images[int(part) - 1])
        elif part.startswith("https://deadikace.com/wp-content/uploads/"):
            data = download_image(part)
            if not data:
                print(f"[image] Could not download {part[:100]}")
                continue
            with Image.open(BytesIO(data)) as im:
                w, h = im.size
            out.append({"bytes": data, "url": part, "width": w, "height": h,
                        "orientation": classify_orientation(w, h)})
    return out


def select_post_image(article_url, pick="", images=None):
    """
    Builds the Facebook post image according to the layout rules in
    choose_image_layout(). Images from related-post / latest-post /
    sidebar widgets are already excluded by collect_article_images().
    `pick` ("2", "2,1") forces which article photos are used.
    """
    if not article_url:
        return None
    if images is None:
        print(f"[image] Scanning article for images: {article_url[:80]}")
        images = collect_article_images(article_url)
    if not images:
        print("[image] No usable images found")
        return None
    if pick:
        picked = pick_images(images, pick)
        if picked:
            print(f"[image] Using article photo(s) {pick} as requested")
            images = picked

    layout, chosen = choose_image_layout(images)
    if pick and len(images) == 2 and len(chosen) == 1:
        # Two photos explicitly requested: always make the collage.
        chosen = images[:2]
        layout = "deadikace_template_c" if is_deadikace_target() else "horizontal_collage"
        if images[0]["orientation"] != "horizontal" and images[1]["orientation"] != "horizontal":
            layout = "deadikace_template_c" if is_deadikace_target() else "vertical_fill"
            chosen = images[:1]

    if layout == "vertical_fill":
        im = chosen[0]
        print(f"[image] Rule A/E — single {im['orientation']} image "
              f"({im['width']}x{im['height']}), no collage, watermark only")
        return make_vertical_fill(im["bytes"])

    if layout == "mixed_collage":
        vs, hz = chosen
        print(f"[image] Rule B — mixed collage: {vs['orientation']} "
              f"({vs['width']}x{vs['height']}) + horizontal "
              f"({hz['width']}x{hz['height']}, shown uncropped)")
        return make_vertical_mixed_collage(vs["bytes"], hz["bytes"])

    if layout == "horizontal_collage":
        print("[image] Rule C — two horizontal images, stacked collage, watermark only")
        return make_vertical_collage(chosen[0]["bytes"], chosen[1]["bytes"])

    if layout == "template":
        print("[image] Rule D — single horizontal image, lightning template with logo bar")
        return make_vertical(chosen[0]["bytes"])

    if layout == "deadikace_template_a":
        print("[image] Deadikace Template A — single horizontal image, zoom-cropped")
        return make_deadikace_template_a(chosen[0]["bytes"])

    if layout == "deadikace_template_b":
        print("[image] Deadikace Template B — single square image")
        return make_deadikace_template_b(chosen[0]["bytes"])

    if layout == "deadikace_template_c":
        if len(chosen) == 1:
            print("[image] Deadikace Template C — single vertical image")
            return make_deadikace_template_c_from_vertical(chosen[0]["bytes"])
        first, second = chosen
        if first["orientation"] in ("vertical", "square") and second["orientation"] == "horizontal":
            print("[image] Deadikace Template C — mixed collage")
            return make_deadikace_template_c_from_mixed_collage(
                first["bytes"], second["bytes"]
            )
        print("[image] Deadikace Template C — two-horizontal collage")
        return make_deadikace_template_c_from_horizontal_collage(
            first["bytes"], second["bytes"]
        )

    print("[image] No usable images found")
    return None


# ── Facebook ───────────────────────────────────────────────────────────────
def post_to_facebook(text, image):
    page_id = FB_PAGE_ID if TARGET_PAGE == "A" else FB_PAGE_ID_DEADIKACE
    token = FB_PAGE_TOKEN if TARGET_PAGE == "A" else FB_PAGE_TOKEN_DEADIKACE
    print(f"[facebook] Posting to page {page_id}...")
    url = f"https://graph.facebook.com/v19.0/{page_id}/photos"
    files = {"source": ("image.jpg", BytesIO(image), "image/jpeg")}
    data = {"message": text, "access_token": token}
    r = requests.post(url, files=files, data=data, timeout=30)
    res = r.json()
    print(f"[facebook] Response: {res}")
    post_id = res.get("post_id") or res.get("id")
    if not post_id:
        raise RuntimeError(f"Facebook post failed: {res}")
    print(f"[facebook] Posted! ID: {post_id}")
    return post_id


def post_comment(post_id, message, page=None):
    page = TARGET_PAGE if page is None else page
    token = FB_PAGE_TOKEN if page == "A" else FB_PAGE_TOKEN_DEADIKACE
    url = f"https://graph.facebook.com/v19.0/{post_id}/comments"
    data = {"message": message, "access_token": token}
    try:
        r = requests.post(url, data=data, timeout=15)
        res = r.json()
    except Exception as e:
        print(f"[facebook] Comment failed: {_redact(e)}")
        return False
    if "id" in res:
        print("[facebook] Comment posted ✓")
        return True
    print(f"[facebook] Comment failed: {res}")
    return False


# ── Delayed link comments ────────────────────────────────────────────────────
# Birthday/tribute posts: the link comment is added 1 hour after the post
# (page owner's choice; news posts use 3 minutes, see post_news_link_comment):
# Facebook gives less reach to posts that send people off the platform, and
# the first hour of engagement decides how widely a post is shown. Waiting an
# hour inside the job would bill 60 GitHub minutes per post, so the comment is
# queued in pending_comments_<page>.json and posted by a later run: the
# "Post Link Comments" workflow that the Cloudflare Worker starts 61 minutes
# after every slot, and every normal run as a catch-up.
LINK_COMMENT_DELAY_MINUTES = int(os.environ.get("LINK_COMMENT_DELAY_MINUTES", "60"))
PENDING_COMMENT_MAX_AGE_HOURS = 48
PENDING_COMMENT_MAX_ATTEMPTS = 5


def pending_comments_file(page):
    return f"pending_comments_{'A' if page == 'A' else 'DEADIKACE'}.json"


def load_pending_comments(page):
    try:
        with open(pending_comments_file(page)) as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def save_pending_comments(page, items):
    with open(pending_comments_file(page), "w") as f:
        json.dump(items, f, indent=2)


def queue_link_comment(page, post_id, message, now=None):
    """Schedule the link comment for LINK_COMMENT_DELAY_MINUTES after posting."""
    from datetime import timezone as _tz
    now = now or datetime.now(_tz.utc)
    items = load_pending_comments(page)
    items.append({
        "post_id": post_id,
        "message": message,
        "queued_at": now.isoformat(),
        "due_at": (now + timedelta(minutes=LINK_COMMENT_DELAY_MINUTES)).isoformat(),
        "attempts": 0,
    })
    save_pending_comments(page, items)
    print(f"[facebook] Link comment scheduled for "
          f"{LINK_COMMENT_DELAY_MINUTES} minutes after the post")


# Owner's rule (Dec 23): news posts get their link comment 3 minutes after
# publishing; birthday and tribute posts keep the 1-hour delay above.
NEWS_LINK_COMMENT_DELAY_MINUTES = float(os.environ.get("NEWS_LINK_COMMENT_DELAY_MINUTES", "3"))


def post_news_link_comment(post_id, message, sleep=time.sleep):
    """Waits inside the job, then comments; queues it for a later run if that fails."""
    print(f"[facebook] Waiting {NEWS_LINK_COMMENT_DELAY_MINUTES:g} minutes before the link comment...")
    sleep(NEWS_LINK_COMMENT_DELAY_MINUTES * 60)
    if post_comment(post_id, message, TARGET_PAGE):
        print("[facebook] Link comment posted")
        return True
    print("[facebook] Link comment failed — queued for the next run")
    from datetime import timezone as _tz
    now = datetime.now(_tz.utc)
    items = load_pending_comments(TARGET_PAGE)
    items.append({"post_id": post_id, "message": message, "queued_at": now.isoformat(),
                  "due_at": now.isoformat(), "attempts": 1})
    save_pending_comments(TARGET_PAGE, items)
    try:
        commit_files([pending_comments_file(TARGET_PAGE)], "chore: queue failed link comment")
    except Exception as e:
        print(f"[facebook] Could not save the queued comment: {e}")
    return False


def post_due_comments(page, now=None, poster=None):
    """Posts every queued link comment that is due. Returns True if the queue changed."""
    from datetime import timezone as _tz
    now = now or datetime.now(_tz.utc)
    poster = poster or (lambda post_id, message: post_comment(post_id, message, page))
    items = load_pending_comments(page)
    if not items:
        return False
    keep, changed = [], False
    for item in items:
        due = datetime.fromisoformat(item["due_at"])
        queued = datetime.fromisoformat(item.get("queued_at", item["due_at"]))
        if (now - queued).total_seconds() > PENDING_COMMENT_MAX_AGE_HOURS * 3600:
            print(f"[facebook] Dropping stale link comment for post {str(item['post_id'])[-8:]}")
            changed = True
            continue
        if due > now:
            keep.append(item)
            continue
        changed = True
        if poster(item["post_id"], item["message"]):
            continue
        item["attempts"] = int(item.get("attempts", 0)) + 1
        if item["attempts"] < PENDING_COMMENT_MAX_ATTEMPTS:
            keep.append(item)
    if changed:
        save_pending_comments(page, keep)
    return changed


def run_due_comments(pages=("A", "DEADIKACE"), commit=True):
    """Entry point of the 'Post Link Comments' workflow."""
    changed = []
    for page in pages:
        if post_due_comments(page):
            changed.append(pending_comments_file(page))
    if changed and commit:
        commit_files(changed, "chore: post due link comments")
    elif not changed:
        print("[facebook] No link comments due")


# ── Main ───────────────────────────────────────────────────────────────────
# Every slot is in FRENCH time (Europe/Paris), as chosen by the page owner. Birthday and news posts
# alternate: first birthday 13:00, top news 15:00, then 16:00 birthday, 17:00
# news, 18:30 birthday, 20:00 news, and so on every 1h30. A slot with nothing
# to post (no more birthdays, no strong enough article) is simply skipped.
#
# Posts go out on the round time. GitHub delays jobs scheduled exactly on the
# hour (the old on-the-hour schedules started 6-7 hours late), so each job is
# scheduled CRON_LEAD_MINUTES early, prepares the post, then waits for the
# round time before publishing.
SCHEDULE_TIMEZONE = "Europe/Paris"
_ALTERNATING_SLOTS = (
    ("13:00", "birthday"), ("15:00", "news"), ("16:00", "birthday"),
    ("17:00", "news"), ("18:30", "birthday"), ("20:00", "news"),
    ("21:30", "birthday"), ("23:00", "news"), ("00:30", "birthday"),
    ("02:00", "news"), ("04:00", "news"),
)
SCHEDULE_SLOTS = {PAGE_A: _ALTERNATING_SLOTS, PAGE_DEADIKACE: _ALTERNATING_SLOTS}
CRON_LEAD_MINUTES = 3
MAX_SLOT_WAIT_MINUTES = 10

# Posts on one page are never published closer together than this. A run that
# GitHub started late and would land right after the previous post waits a
# little (up to MAX_GAP_WAIT_MINUTES) instead of bunching.
MIN_POST_GAP_MINUTES = 30
MAX_GAP_WAIT_MINUTES = 15


# GitHub's `timezone:` key for schedules turned out NOT to fire at all (no
# scheduled run happened on 2026-11-05 after switching to it), so the
# workflows use plain UTC cron entries again. France is UTC+1 in winter and
# UTC+2 in summer: every slot has a winter entry (Oct-Mar) and a summer entry
# (Mar-Oct). In March and October both fire; the run whose UTC time does not
# match the current French offset exits immediately (season guard).
WINTER_MONTHS = "1-3,10-12"
SUMMER_MONTHS = "3-10"


def _lead_minutes(hhmm):
    hour, minute = (int(x) for x in hhmm.split(":"))
    return (hour * 60 + minute - CRON_LEAD_MINUTES) % (24 * 60)


def slot_crons(hhmm):
    """The two UTC cron entries (winter, summer) for a French-time slot."""
    local = _lead_minutes(hhmm)
    out = []
    for offset_h, months in ((1, WINTER_MONTHS), (2, SUMMER_MONTHS)):
        utc = (local - offset_h * 60) % (24 * 60)
        out.append(f"{utc % 60} {utc // 60} * {months} *")
    return out


def slot_cron(hhmm):
    """Winter UTC cron entry (kept for callers/tests)."""
    return slot_crons(hhmm)[0]


def _cron_paris_time(cron, now_utc=None):
    """French local time (minutes after midnight) at which this UTC cron fired."""
    from zoneinfo import ZoneInfo
    from datetime import timezone as _tz
    parts = (cron or "").split()
    if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    now_utc = now_utc or datetime.now(_tz.utc)
    fired = now_utc.replace(hour=int(parts[1]), minute=int(parts[0]), second=0, microsecond=0)
    if fired > now_utc + timedelta(hours=1):     # started late, after midnight UTC
        fired -= timedelta(days=1)
    local = fired.astimezone(ZoneInfo(SCHEDULE_TIMEZONE))
    return local.hour * 60 + local.minute


# A cron entry belongs to a slot when it fires up to this many minutes before
# the slot's French time (so the page owner can nudge a cron minute, e.g. to
# re-register the schedule under their own account, without breaking it).
SLOT_MATCH_WINDOW_MINUTES = 15


def _slot_for_cron(target_page, cron, now_utc=None):
    page = PAGE_A if target_page == PAGE_A else PAGE_DEADIKACE
    parts = " ".join((cron or "").split()).split(" ")
    if len(parts) != 5:
        return None, None
    local = _cron_paris_time(cron, now_utc)
    if local is None:
        return None, None
    for hhmm, kind in SCHEDULE_SLOTS[page]:
        months_ok = parts[3] in {c.split(" ")[3] for c in slot_crons(hhmm)}
        hour, minute = (int(x) for x in hhmm.split(":"))
        before = (hour * 60 + minute - local) % (24 * 60)
        if months_ok and 0 <= before <= SLOT_MATCH_WINDOW_MINUTES:
            return hhmm, kind
    return None, None


def slot_kind_for_cron(target_page, cron, now_utc=None):
    return _slot_for_cron(target_page, cron, now_utc)[1]


def scheduled_run_is_out_of_season(target_page=None, now_utc=None):
    """True for the duplicate March/October cron entry that is an hour off."""
    if os.environ.get("GITHUB_EVENT_NAME") != "schedule":
        return False
    cron = os.environ.get("SCHEDULE_CRON", "").strip()
    if not cron:
        return False
    hhmm, _ = _slot_for_cron(TARGET_PAGE if target_page is None else target_page, cron, now_utc)
    return hhmm is None


# GitHub's own scheduler turned out to be unreliable for this repository:
# on 2026-11-05/06 scheduled runs started 4-7 hours late (the 02:00 slot ran
# at 08:30, the 04:00 slot at 10:57). Slots are therefore triggered on time by
# an external Cloudflare Worker (cloudflare/slot-trigger-worker.js) that calls
# workflow_dispatch with `slot=HH:MM`. GitHub's schedule stays only as a
# backup, and ANY run more than MAX_SLOT_LATENESS_MINUTES after its slot is
# skipped instead of posting at a wrong time. Each slot is posted once at
# most (the Worker run and a backup run cannot both post).
MAX_SLOT_LATENESS_MINUTES = 30


def _paris_now(now=None):
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(SCHEDULE_TIMEZONE)
    return now.astimezone(tz) if now else datetime.now(tz)


def current_slot(target_page=None, now=None):
    """(HH:MM, kind) of the slot this run belongs to, or (None, None) for manual runs."""
    slot = os.environ.get("SCHEDULE_SLOT", "").strip()
    page = PAGE_A if (TARGET_PAGE if target_page is None else target_page) == PAGE_A else PAGE_DEADIKACE
    if slot:
        for hhmm, kind in SCHEDULE_SLOTS[page]:
            if hhmm == slot:
                return hhmm, kind
        return None, None
    cron = os.environ.get("SCHEDULE_CRON", "").strip()
    if cron:
        from zoneinfo import ZoneInfo
        return _slot_for_cron(page, cron, _paris_now(now).astimezone(ZoneInfo("UTC")))
    return None, None


def slot_datetime(hhmm, now=None):
    """The occurrence of a French-time slot this run belongs to."""
    now = _paris_now(now)
    hour, minute = (int(x) for x in hhmm.split(":"))
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if (target - now).total_seconds() > 20 * 60:      # e.g. 23:58 run for the 00:30 slot is fine,
        target -= timedelta(days=1)                   # but a 00:40 run belongs to yesterday's 23:00
    elif (target - now).total_seconds() < -12 * 3600:
        target += timedelta(days=1)
    return target


def slot_key(hhmm, now=None):
    return f"{slot_datetime(hhmm, now):%Y-%m-%d} {hhmm}"


def slot_lateness_minutes(hhmm, now=None):
    return (_paris_now(now) - slot_datetime(hhmm, now)).total_seconds() / 60


def slot_already_done(key, *histories):
    for history in histories:
        for entry in (history or {}).values():
            if isinstance(entry, dict) and entry.get("slot") == key:
                return True
    return False


def wait_for_slot_time(cron=None, now=None, sleep=time.sleep, target_page=None):
    """
    Slot runs only: hold the post until the slot's round time (e.g. 15:00
    French time). Late runs post immediately (very late ones were already
    skipped by the lateness guard).
    """
    if cron is not None:
        from zoneinfo import ZoneInfo
        hhmm, _ = _slot_for_cron(PAGE_A if (TARGET_PAGE if target_page is None else target_page) == PAGE_A
                                 else PAGE_DEADIKACE, cron,
                                 _paris_now(now).astimezone(ZoneInfo("UTC"))) if cron else (None, None)
    else:
        hhmm, _ = current_slot(target_page, now)
    if not hhmm:
        return 0
    now = _paris_now(now)
    wait = (slot_datetime(hhmm, now) - now).total_seconds()
    if wait <= 0 or wait > MAX_SLOT_WAIT_MINUTES * 60:
        return 0
    print(f"[schedule] Waiting {wait:.0f}s to publish at {hhmm} French time", flush=True)
    sleep(wait)
    return wait


def slot_guard(history_sets, now=None):
    """
    Returns (proceed, slot_key_or_None). Skips runs that are too late for
    their slot, and slots that were already posted by another run.
    """
    hhmm, _ = current_slot(now=now)
    if not hhmm:
        return True, None
    late = slot_lateness_minutes(hhmm, now)
    if late > MAX_SLOT_LATENESS_MINUTES:
        print(f"[schedule] This run is {late:.0f} minutes late for the {hhmm} slot "
              f"(GitHub started it late) — skipping instead of posting at the wrong time.")
        return False, None
    if late < -(MAX_SLOT_WAIT_MINUTES + 5):
        # A GitHub cron run delivered many hours late can map onto a slot that
        # is still far ahead (2026-12-10: the 02:00 cron ran at 15:56 French
        # time). Never post that early.
        print(f"[schedule] This run is {-late:.0f} minutes early for the {hhmm} slot "
              f"— skipping instead of posting at the wrong time.")
        return False, None
    key = slot_key(hhmm, now)
    if slot_already_done(key, *history_sets):
        print(f"[schedule] The {hhmm} slot was already posted by another run — nothing to do.")
        return False, None
    return True, key


def resolve_post_kind(target_page=None):
    """news | birthday, from POST_KIND, the manual URL, or the cron slot."""
    page = TARGET_PAGE if target_page is None else target_page
    explicit = os.environ.get("POST_KIND", "").strip().lower()
    if explicit in ("news", "birthday"):
        return explicit
    if MANUAL_ARTICLE_URL:
        return "news"
    _, slot_kind = current_slot(page)
    if slot_kind:
        return slot_kind
    cron = os.environ.get("SCHEDULE_CRON", "").strip()
    if cron:
        kind = slot_kind_for_cron(page, cron)
        if kind:
            return kind
        print(f"[schedule] Unknown schedule {cron!r} — treating as a news slot")
    return "news"


def enforce_scheduled_post_time(now=None):
    """
    Compatibility hook retained for callers/tests. GitHub Actions cron is the
    schedule authority and may start a run late; late runs still proceed.
    """
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule":
        cron = os.environ.get("SCHEDULE_CRON", "")
        print(f"[schedule] Scheduled run for slot {cron!r} started at "
              f"{(now or datetime.utcnow()).strftime('%Y-%m-%d %H:%M:%S')} UTC")


def _parse_iso(value):
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def last_post_time(*histories):
    """Latest posted_at across news/birthday history dicts (naive UTC-ish)."""
    latest = None
    for history in histories:
        for entry in (history or {}).values():
            if not isinstance(entry, dict):
                continue
            when = _parse_iso(entry.get("posted_at", ""))
            if when and when.tzinfo:
                when = when.replace(tzinfo=None)
            if when and (latest is None or when > latest):
                latest = when
    return latest


def wait_for_post_gap(last_posted_at, now=None, sleep=time.sleep):
    """Sleep briefly if the previous post on this page was too recent."""
    if not last_posted_at:
        return 0
    now = now or datetime.now()
    elapsed = (now - last_posted_at).total_seconds() / 60
    if elapsed >= MIN_POST_GAP_MINUTES or elapsed < 0:
        return 0
    wait = min(MIN_POST_GAP_MINUTES - elapsed, MAX_GAP_WAIT_MINUTES)
    print(f"[schedule] Previous post on this page was {elapsed:.0f} min ago — "
          f"waiting {wait:.0f} min to keep posts spread out")
    sleep(wait * 60)
    return wait


def choose_manual_deadikace_article(url, posted):
    """
    Build an article object for a manually supplied Deadikace URL.

    This path is intentionally manual-only: it bypasses normal recency,
    allowlist and ranking selection so the page owner can publish a missed
    Deadikace article. Caption generation, image rendering, Facebook posting,
    comment posting and history persistence remain exactly the normal path.
    """
    if not is_deadikace_target():
        raise RuntimeError("MANUAL_ARTICLE_URL is only supported for the Deadikace page.")

    from urllib.parse import urlparse, urlunparse

    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in ("http", "https") or host not in ("deadikace.com", "www.deadikace.com"):
        raise RuntimeError(
            "Manual article URL must be a valid https://deadikace.com/... URL. Nothing was posted."
        )

    # Fragments never identify a different article. Keep the query string in
    # case WordPress uses one, but normalize the host for history comparison.
    normalized_url = urlunparse((
        "https", "deadikace.com", parsed.path or "/", "", parsed.query, ""
    ))

    if (normalized_url in posted or url in posted) and not PREVIEW_ONLY:
        raise RuntimeError(
            "This exact Deadikace article URL is already in the Deadikace posting history. "
            "Nothing was posted to avoid an accidental duplicate."
        )

    pub_date, excerpt, page_title = fetch_article_details(normalized_url)
    title = clean_title(page_title or "")
    if not title or len(title.split()) < 4:
        raise RuntimeError(
            "Could not read a usable headline from the supplied Deadikace article URL. "
            "Nothing was posted."
        )

    article = {
        "title": title,
        "url": normalized_url,
        "source": PRIORITY_SOURCE,
        "excerpt": excerpt or "",
        "_age_days": _article_age_days(pub_date),
        "_published_at": pub_date,
    }
    print(f"[manual] Using supplied Deadikace article: '{title[:90]}'")
    return article, False


def main():
    enforce_scheduled_post_time()
    print(f"[agent] Starting — {datetime.now().strftime('%Y-%m-%d %H:%M UTC')}")
    print(f"[agent] Target page: {TARGET_PAGE}")

    if os.environ.get("POST_KIND", "").strip().lower() == "comments":
        run_due_comments()
        return

    # Catch up on any link comment that is already due for this page.
    if post_due_comments(TARGET_PAGE):
        try:
            commit_files([pending_comments_file(TARGET_PAGE)], "chore: post due link comments")
        except Exception as e:
            print(f"[facebook] Could not save the comment queue yet: {e}")

    if scheduled_run_is_out_of_season():
        print("[schedule] This cron entry belongs to the other daylight-saving season "
              "(France changes clocks in March/October) — nothing to do.")
        return

    kind = resolve_post_kind()
    print(f"[agent] Post kind: {kind}")
    hhmm, slot_kind = current_slot()
    if hhmm:
        print(f"[schedule] Slot {hhmm} French time ({slot_kind})")
        if slot_lateness_minutes(hhmm) > MAX_SLOT_LATENESS_MINUTES:
            print(f"[schedule] This run started {slot_lateness_minutes(hhmm):.0f} minutes after "
                  f"the {hhmm} slot (GitHub started it late) — skipping instead of posting "
                  f"at the wrong time.")
            return
    if kind == "birthday":
        import birthday_agent
        birthday_agent.run()
        return

    # Resolve the Gemini model up front. If captions cannot be generated
    # there is no point scraping or posting — and failing here is loud,
    # which is what the silent 404 needed to be.
    resolve_gemini_endpoint()

    posted = load_posted(TARGET_PAGE)

    if MANUAL_ARTICLE_URL:
        print("[manual] Manual Deadikace article URL supplied — bypassing automatic article selection")
        article, forced_repeat = choose_manual_deadikace_article(MANUAL_ARTICLE_URL, posted)
    else:
        articles, source_status = scrape_articles()
        assert_priority_source_usable(source_status)
        articles = rank_articles(articles)
        blocked = _caption_failed_urls()
        if blocked:
            before = len(articles)
            articles = [a for a in articles if a["url"] not in blocked]
            print(f"[agent] Skipping {before - len(articles)} article(s) whose captions failed twice in the last 24h")

        if is_deadikace_target():
            # Deadikace selection uses its own history only. Page A has an
            # independent audience and may publish the same underlying story.
            article, forced_repeat = choose_priority_queue_article(posted), False
            if not article:
                article, forced_repeat = choose_deadikace_page_article(
                    articles, posted
                )
            if not article and EVERGREEN_ENABLED:
                article = choose_evergreen_article(posted)
        else:
            article, forced_repeat = choose_article(articles, posted)

    if not article:
        print(
            "[agent] No eligible Deadikace article for this page right now "
            "(nothing new, already posted, too old, or below the engagement bar). "
            "Nothing was posted; ending this run cleanly so the next slot can try again."
        )
        return

    article_url = article["url"]
    source_name = article["source"]

    if CAPTION_OVERRIDE:
        caption = CAPTION_OVERRIDE.replace("\\n", "\n")
        print("[manual] Using the approved caption as given")
    else:
        caption = generate_caption(article)
        tried = {article_url}
        # Dec 23: one article whose captions kept failing blocked every slot
        # for three days. Remember the failure and move on to the next best
        # article in the same run (automatic runs only).
        while not caption and not MANUAL_ARTICLE_URL and len(tried) < 3:
            _note_caption_failure(article_url)
            remaining = [a for a in articles if a["url"] not in tried]
            if is_deadikace_target():
                article, forced_repeat = choose_deadikace_page_article(remaining, posted)
            else:
                article, forced_repeat = choose_article(remaining, posted)
            if not article:
                break
            article_url, source_name = article["url"], article["source"]
            tried.add(article_url)
            print(f"[agent] Caption failed — trying the next article: {article['title'][:80]}")
            caption = generate_caption(article)
        if not caption and not MANUAL_ARTICLE_URL:
            _note_caption_failure(article_url)
    if not caption:
        raise RuntimeError(
            "Caption generation failed on every attempt — aborting. Nothing was "
            "posted to Facebook. There is deliberately no caption fallback: the "
            "previous one published the raw scraped headline."
        )

    if not CAPTION_OVERRIDE:
        caption = finalise_caption(caption, source_name, article)

    if PREVIEW_ONLY:
        write_preview(article, caption)
        return

    print("\n── CAPTION ────────────────────────────────────────")
    print(caption)
    print(f"Article URL: {article_url}")
    print(f"Source: {source_name}")
    print("──────────────────────────────────────────────────\n")

    image = select_post_image(article_url, IMAGE_PICK)
    if not image:
        print("[agent] No article image found — using branded placeholder")
        if is_deadikace_target():
            image = make_deadikace_placeholder()
        else:
            img = Image.new("RGB", (IMG_TARGET_W, IMG_TARGET_H), BRAND_BG_COLOR)
            buf = BytesIO()
            img.save(buf, format="JPEG")
            image = make_vertical(buf.getvalue())

    try:
        import birthday_agent
        birthday_history = birthday_agent.load_birthday_history(TARGET_PAGE).get("log", {})
    except Exception as e:
        print(f"[schedule] Could not read birthday history for spacing: {e}")
        birthday_history = {}
    proceed, this_slot = slot_guard([posted])
    if not proceed:
        return
    wait_for_post_gap(last_post_time(posted, birthday_history))
    wait_for_slot_time()

    post_id = post_to_facebook(caption, image)

    if article_url:
        posted[article_url] = {
            "posted_at": datetime.now().isoformat(),
            "title": article["title"],
            "artist": article.get("_main_artist", ""),
            "score": article.get("_engagement"),
            "slot": this_slot,
            **({"kind": "evergreen"} if article.get("_evergreen") else {}),
        }
        save_posted(posted, TARGET_PAGE)
        commit_posted_history(TARGET_PAGE)  # raises loudly on failure

    if article_url:
        post_news_link_comment(post_id, f"Read more here: {article_url}")

    print("[agent] Done ✓")


def write_preview(article, caption):
    """
    PREVIEW_ONLY: render the caption and image options without posting.
    Writes post_preview/: caption.txt, photos.jpg (numbered article photos),
    and one visual per option: default, each single photo, and 1+2 collage
    (or exactly IMAGE_PICK options separated by ';').
    """
    os.makedirs(PREVIEW_DIR, exist_ok=True)
    url = article["url"]
    with open(os.path.join(PREVIEW_DIR, "caption.txt"), "w", encoding="utf-8") as f:
        f.write(caption + "\n\nArticle: " + url + "\n")
    images = collect_article_images(url)
    print(f"[preview] {len(images)} usable article photo(s)")
    for i, im in enumerate(images, 1):
        print(f"[preview] photo {i}: {im.get('url', '')[:120]} ({im['width']}x{im['height']}, {im['orientation']})")
    if images:
        thumbs = []
        for i, im in enumerate(images, 1):
            t = Image.open(BytesIO(im["bytes"])).convert("RGB")
            t.thumbnail((360, 360))
            cell = Image.new("RGB", (380, 420), (20, 20, 20))
            cell.paste(t, ((380 - t.width) // 2, 50))
            ImageDraw.Draw(cell).text((12, 10), f"PHOTO {i}", fill=(255, 255, 255))
            thumbs.append(cell)
        sheet = Image.new("RGB", (380 * len(thumbs), 420))
        for i, c in enumerate(thumbs):
            sheet.paste(c, (380 * i, 0))
        sheet.save(os.path.join(PREVIEW_DIR, "photos.jpg"), quality=88)
    options = [o for o in IMAGE_PICK.split(";") if o.strip()] if IMAGE_PICK else (
        [""] + [str(i) for i in range(1, min(len(images), 3) + 1)] + (["2,1"] if len(images) >= 2 else []))
    for opt in options:
        try:
            img = select_post_image(url, opt.strip(), images=images)
        except Exception as e:
            print(f"[preview] option {opt!r} failed: {e}")
            continue
        if img:
            label = "+".join(
                (p.rsplit("/", 1)[-1].rsplit(".", 1)[0][-12:] if p.startswith("http") else p)
                for p in re.split(r"[,+ ]+", opt.strip()) if p)
            name = "visual_" + (label or "default") + ".jpg"
            with open(os.path.join(PREVIEW_DIR, name), "wb") as f:
                f.write(img)
            print(f"[preview] wrote {name}")
    print("\n── PREVIEW CAPTION ──\n" + caption)


if __name__ == "__main__":
    main()
