"""
YouTube posts for the Deadikace channel (YouTube Data API v3, posts.insert).

Credentials come from GitHub secrets: YT_CLIENT_ID, YT_CLIENT_SECRET and
YT_REFRESH_TOKEN (scope youtube.force-ssl). The refresh token is exchanged for
a one-hour access token on every run.

YT_MODE=check  only reads which channel the token belongs to (posts nothing).
YT_MODE=pack   builds the next YouTube posts (3-5, at the Facebook slot times)
               as images + captions on the youtube-packs branch. The YouTube
               posts API is still limited to pilot partners (GA planned 2027),
               so the posts are scheduled in YouTube Studio from that pack.
"""

import os
import sys

import requests

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"


def access_token():
    missing = [k for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN") if not os.environ.get(k)]
    if missing:
        raise SystemExit(f"[youtube] Missing secrets: {', '.join(missing)}")
    r = requests.post(TOKEN_URL, data={
        "client_id": os.environ["YT_CLIENT_ID"].strip(),
        "client_secret": os.environ["YT_CLIENT_SECRET"].strip(),
        "refresh_token": os.environ["YT_REFRESH_TOKEN"].strip().strip('"'),
        "grant_type": "refresh_token",
    }, timeout=20)
    if r.status_code != 200:
        err = r.json().get("error", r.status_code) if r.headers.get("content-type", "").startswith("application/json") else r.status_code
        raise SystemExit(f"[youtube] Token refresh failed: {err} "
                         "(invalid_client = wrong/disabled client secret; invalid_grant = wrong or revoked refresh token)")
    return r.json()["access_token"]


def my_channel(token):
    r = requests.get(f"{API}/channels", params={"part": "snippet,statistics", "mine": "true"},
                     headers={"Authorization": f"Bearer {token}"}, timeout=20)
    r.raise_for_status()
    items = r.json().get("items") or []
    return items[0] if items else None


def check():
    channel = my_channel(access_token())
    if not channel:
        raise SystemExit("[youtube] The token works but has no YouTube channel attached")
    snip, stats = channel["snippet"], channel.get("statistics", {})
    print(f"[youtube] Token OK — channel: {snip.get('title')} ({channel['id']}), "
          f"{stats.get('subscriberCount', '?')} subscribers")
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(f"YouTube token linked to channel **{snip.get('title')}** ({channel['id']})\n")
    return channel


def probe():
    """Uploads a tiny test image (publishes nothing) to see if the posts API is open to this project."""
    import io
    from PIL import Image
    token = access_token()
    channel = my_channel(token)
    buf = io.BytesIO()
    Image.new("RGB", (800, 800), (197, 31, 43)).save(buf, "JPEG")
    r = requests.post("https://youtube.googleapis.com/upload/youtube/v3/posts/image",
                      params={"channelId": channel["id"], "uploadType": "media"},
                      headers={"Authorization": f"Bearer {token}", "Content-Type": "image/jpeg"},
                      data=buf.getvalue(), timeout=30)
    body = r.text[:600].replace("\n", " ")
    print(f"[youtube] imageUpload probe: HTTP {r.status_code} {body}")
    r2 = requests.get(f"{API}/posts", params={"part": "snippet", "channelId": channel["id"], "maxResults": 1},
                      headers={"Authorization": f"Bearer {token}"}, timeout=20)
    print(f"[youtube] posts.list probe: HTTP {r2.status_code} {r2.text[:400]}".replace("\n", " "))


# ── Daily pack ───────────────────────────────────────────────────────────────
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
HISTORY_FILE = "youtube_posted.json"
PACK_DIR = "youtube_pack"
MAX_POSTS = 5
MIN_LEAD_MINUTES = 40          # time needed to schedule the posts in Studio
LINK_CTA = "More details here:"


def load_yt_history():
    try:
        with open(HISTORY_FILE) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def upcoming_slots(now=None, limit_hours=17):
    """(datetime, kind) for the Facebook slots still ahead, in order."""
    import post_agent as pa
    now = now or datetime.now(PARIS)
    out = []
    base = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for day_offset in (0, 1):
        for hhmm, kind in pa._ALTERNATING_SLOTS:
            h, m = map(int, hhmm.split(":"))
            when = base + timedelta(days=day_offset, hours=h, minutes=m)
            if now + timedelta(minutes=MIN_LEAD_MINUTES) <= when <= now + timedelta(hours=limit_hours):
                out.append((when, kind))
    return sorted(out)


def with_link(caption, url):
    # Facebook captions point to the link comment; YouTube gets the link inline.
    caption = "\n".join(line for line in caption.splitlines()
                        if "in the comments" not in line.lower()).rstrip()
    return f"{caption}\n\n{LINK_CTA} {url}"


def build_pack():
    import post_agent as pa
    import birthday_agent as bday
    pa.resolve_gemini_endpoint()
    yt = load_yt_history()
    slots = upcoming_slots()
    if not slots:
        print("[youtube] No Facebook slot left in the next hours")
        return []

    # Birthdays: the Deadikace page's plan for today, not yet on YouTube.
    day = bday.today_new_york()
    profiles = bday.collect_todays_profiles(day)
    plan, _ = bday.plan_birthdays("DEADIKACE", profiles, day)
    bday_queue = [slug for slug in plan if f"bday:{slug}:{day.year}" not in yt]
    print(f"[youtube] Birthday candidates: {bday_queue or 'none'}")

    # News: the same selection the Deadikace page uses, against YouTube's history.
    articles, _ = pa.scrape_articles()
    news_posted = {k: v for k, v in yt.items() if not k.startswith("bday:")}

    os.makedirs(PACK_DIR, exist_ok=True)
    bhist = bday.load_birthday_history("DEADIKACE")
    items = []
    for when, kind in slots:
        if len(items) >= MAX_POSTS:
            break
        stamp = when.strftime("%Y-%m-%d %H:%M")
        try:
            if kind == "birthday" and bday_queue:
                slug = bday_queue.pop(0)
                profile = bday.fetch_profile(f"https://deadikace.com/artists/{slug}/")
                caption, image_bytes, info, _ = bday.make_post("DEADIKACE", profile, day, bhist)
                if image_bytes is None:
                    print(f"[youtube] No usable photo for {profile['name']} — skipped")
                    continue
                url = profile.get("url") or f"https://deadikace.com/artists/{slug}/"
                item = {"key": f"bday:{slug}:{day.year}", "kind": "birthday",
                        "title": profile["name"], "url": url}
            elif kind == "news":
                article, _ = pa.choose_deadikace_page_article(articles, news_posted)
                if not article:
                    continue
                news_posted[article["url"]] = {"posted_at": datetime.now().isoformat()}
                caption = pa.generate_caption(article)
                if not caption:
                    continue
                caption = pa.finalise_caption(caption, article.get("source", "Deadikace"), article)
                image_bytes = pa.select_post_image(article["url"]) or pa.make_deadikace_placeholder()
                item = {"key": article["url"], "kind": "news", "title": article["title"],
                        "url": article["url"]}
            else:
                continue
        except Exception as e:
            print(f"[youtube] Could not prepare the {kind} post for {stamp}: {e}")
            continue
        n = len(items) + 1
        image_name = f"{n:02d}-{when:%H%M}-{item['kind']}.jpg"
        with open(os.path.join(PACK_DIR, image_name), "wb") as f:
            f.write(image_bytes)
        item.update({"n": n, "when": stamp, "timezone": "Europe/Paris", "image": image_name,
                     "text": with_link(caption, item["url"])})
        items.append(item)
        print(f"[youtube] {stamp} {item['kind']}: {item['title'][:70]}")

    with open(os.path.join(PACK_DIR, "pack.json"), "w") as f:
        json.dump({"made_at": datetime.now(PARIS).isoformat(timespec="minutes"), "posts": items},
                  f, indent=2, ensure_ascii=False)
    lines = [f"# YouTube posts — {datetime.now(PARIS):%d %b %Y}", ""]
    for it in items:
        lines += [f"## {it['n']}. {it['when']} (Paris) — {it['kind']}: {it['title']}", "",
                  f"Image: `{it['image']}`", "", "```", it["text"], "```", ""]
    with open(os.path.join(PACK_DIR, "pack.md"), "w") as f:
        f.write("\n".join(lines))
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write("\n".join(lines) + "\n")
    print(f"[youtube] Pack ready: {len(items)} post(s)")
    return items


if __name__ == "__main__":
    mode = os.environ.get("YT_MODE", "check")
    if mode == "check":
        check()
    elif mode == "probe":
        probe()
    elif mode == "pack":
        build_pack()
    else:
        sys.exit(f"[youtube] Unknown mode {mode}")
