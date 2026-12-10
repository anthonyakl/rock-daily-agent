"""
Facebook comment engagement for the Deadikace page (likes, replies, hiding spam).

FB_ENGAGE_MODE=probe  reads the latest posts' comments and reports what the page
                      token is allowed to do (can_like / can_comment / can_hide).
                      Posts, likes and hides nothing.
"""

import json
import os

import requests

GRAPH = "https://graph.facebook.com/v19.0"


def page_creds(page):
    if page == "A":
        return os.environ["FB_PAGE_ID"], os.environ["FB_PAGE_TOKEN"]
    return os.environ["FB_PAGE_ID_DEADIKACE"], os.environ["FB_PAGE_TOKEN_DEADIKACE"]


def probe(page="DEADIKACE"):
    page_id, token = page_creds(page)
    out = {}
    r = requests.get(f"{GRAPH}/debug_token", params={"input_token": token, "access_token": token}, timeout=20)
    data = r.json().get("data", {}) if r.ok else {}
    out["token_type"] = data.get("type")
    out["scopes"] = sorted(data.get("scopes") or [])
    out["expires_at"] = data.get("expires_at")
    if not r.ok:
        out["debug_error"] = r.json().get("error", {}).get("message")
    r = requests.get(f"{GRAPH}/{page_id}/posts", params={
        "access_token": token, "limit": 5,
        "fields": "id,created_time,comments.limit(25).summary(true){id,created_time,can_like,can_comment,can_hide,can_remove,like_count,comment_count,user_likes,from}"},
        timeout=30)
    if not r.ok:
        out["posts_error"] = r.json().get("error", {})
    else:
        posts = r.json().get("data", [])
        stats = []
        for p in posts:
            cs = (p.get("comments") or {}).get("data", [])
            stats.append({
                "post": p["id"][-6:], "created": p.get("created_time", "")[:16],
                "total_comments": (p.get("comments") or {}).get("summary", {}).get("total_count"),
                "read": len(cs),
                "with_author": sum(1 for c in cs if c.get("from")),
                "can_like": sum(1 for c in cs if c.get("can_like")),
                "can_comment": sum(1 for c in cs if c.get("can_comment")),
                "can_hide": sum(1 for c in cs if c.get("can_hide")),
                "already_liked": sum(1 for c in cs if c.get("user_likes")),
            })
        out["posts"] = stats
    print("[engage] " + json.dumps(out, indent=1))
    return out


if __name__ == "__main__":
    mode = os.environ.get("FB_ENGAGE_MODE", "probe")
    if mode == "probe":
        probe(os.environ.get("TARGET_PAGE", "DEADIKACE"))
