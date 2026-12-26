"""Delete one post from a Facebook Page (owner-requested removals).
Env: FB_POST_ID (post id, with or without the page prefix), TARGET_PAGE (A or DEADIKACE)."""
import os, sys, requests

page = os.environ.get("TARGET_PAGE", "A")
page_id = os.environ["FB_PAGE_ID"] if page == "A" else os.environ["FB_PAGE_ID_DEADIKACE"]
token = os.environ["FB_PAGE_TOKEN"] if page == "A" else os.environ["FB_PAGE_TOKEN_DEADIKACE"]
post_id = os.environ["FB_POST_ID"].strip()
if "_" not in post_id:
    post_id = f"{page_id}_{post_id}"
r = requests.delete(f"https://graph.facebook.com/v19.0/{post_id}", params={"access_token": token}, timeout=30)
print(f"[delete] {r.status_code} {r.text[:200]}")
sys.exit(0 if r.ok and r.json().get("success") else 1)
