"""
YouTube posts for the Deadikace channel (YouTube Data API v3, posts.insert).

Credentials come from GitHub secrets: YT_CLIENT_ID, YT_CLIENT_SECRET and
YT_REFRESH_TOKEN (scope youtube.force-ssl). The refresh token is exchanged for
a one-hour access token on every run.

YT_MODE=check  only reads which channel the token belongs to (posts nothing).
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


if __name__ == "__main__":
    mode = os.environ.get("YT_MODE", "check")
    if mode == "check":
        check()
    elif mode == "probe":
        probe()
    else:
        sys.exit(f"[youtube] Unknown mode {mode}")
