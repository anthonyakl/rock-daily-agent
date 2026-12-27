"""
Facebook comment engagement for the Deadikace page.

What it does on the posts of the last 48 hours:
  - likes positive comments (automatic)
  - drafts replies in the page owner's voice to questions, fan memories,
    opinions/debates and compliments (a few per post, best ones first)
  - drafts replies to fans pointing out a mistake: kept for the owner to check
    in chat ("show me the comment drafts"), posted with mode apply_items
  - leaves criticism of the post and negative comments about the page alone
  - hides clear spam and very hateful comments
  - never replies to politics, insults or trolls

Approval: until REVIEW_UNTIL every reply and hide goes to one GitHub issue
("Comment replies to approve"). Tick the ones to keep, edit the reply text in
place if needed, then comment /post on the issue: only the ticked items are
posted. After REVIEW_UNTIL, ordinary replies and hides are automatic and only
the sensitive categories still wait for approval.

Modes (FB_ENGAGE_MODE):
  probe  report what the page token may do (changes nothing)
  run    one engagement pass (likes, auto replies/hides, new drafts to approve)
  apply  post the items ticked in the approval issue
"""

import json
import os
import random
import re
import time
from datetime import datetime, timedelta, timezone

import requests

GRAPH = "https://graph.facebook.com/v19.0"
REVIEW_UNTIL = "2026-12-10"          # trial ended early: the owner approved the first drafts on 2026-12-11
LOOKBACK_HOURS = 48
# Kept deliberately low so the page's activity looks like a person's, never
# a bot's (the owner asked not to risk a Meta block). A run happens right
# after each of the 6 daily Deadikace news slots (deadikace-manual.yml).
MAX_REPLIES_PER_POST = 4   # per post in total, across all runs (Dec 21)
MAX_REPLIES_PER_RUN = 4
MAX_LIKES_PER_RUN = 10
MAX_HIDES_PER_RUN = 3
DAILY_CAPS = {"replied": 20, "liked": 60, "hidden": 8}
CHUNK = 15                           # comments judged per Gemini call
PAUSE_RANGE = (8, 25)                # seconds between write actions (keeps runs short)
ISSUE_TITLE = "Comment replies to approve"
ISSUE_LABEL = "comment-replies"

AUTO_REPLY_CATEGORIES = {"question", "memory", "opinion", "compliment"}
REVIEW_ALWAYS_CATEGORIES = {"mistake_report"}          # checked by the owner in chat first
SILENT_CATEGORIES = {"criticism", "negative_about_page"}  # left alone: no reply, no like
USE_ISSUE = False                                       # owner approves in chat, not on GitHub
HIDE_CATEGORIES = {"spam", "hateful"}
NEVER_REPLY = {"political", "troll", "spam", "hateful", "other", "greeting", "lyric"}


# ── Graph API ────────────────────────────────────────────────────────────────
def page_creds(page):
    if page == "A":
        return os.environ["FB_PAGE_ID"], os.environ["FB_PAGE_TOKEN"]
    return os.environ["FB_PAGE_ID_DEADIKACE"], os.environ["FB_PAGE_TOKEN_DEADIKACE"]


def graph_get(path, token, **params):
    params["access_token"] = token
    r = requests.get(f"{GRAPH}/{path}", params=params, timeout=30)
    if not r.ok:
        raise RuntimeError(f"GET {path}: {r.json().get('error', {}).get('message', r.status_code)}")
    return r.json()


def graph_post(path, token, **data):
    data["access_token"] = token
    r = requests.post(f"{GRAPH}/{path}", data=data, timeout=30)
    if not r.ok:
        raise RuntimeError(f"POST {path}: {r.json().get('error', {}).get('message', r.status_code)}")
    return r.json()


def pause():
    if os.environ.get("GITHUB_ACTIONS"):
        time.sleep(random.uniform(*PAUSE_RANGE))


# ── State ────────────────────────────────────────────────────────────────────
def state_file(page):
    return f"engage_state_{'A' if page == 'A' else 'DEADIKACE'}.json"


def load_state(page):
    try:
        with open(state_file(page)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data.setdefault("seen", {})
    data.setdefault("pending", {})
    data.setdefault("next_id", 1)
    return data


def save_state(page, state):
    cutoff = datetime.now(timezone.utc) - timedelta(days=7)
    state["seen"] = {k: v for k, v in state["seen"].items()
                     if _parse(v.get("at")) and _parse(v.get("at")) >= cutoff}
    with open(state_file(page), "w") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)


def _parse(stamp):
    try:
        dt = datetime.fromisoformat(str(stamp).replace("Z", "+00:00").replace("+0000", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def in_review_period(today=None):
    today = today or datetime.now(timezone.utc).date()
    return today.isoformat() <= REVIEW_UNTIL


# ── Reading posts and comments ───────────────────────────────────────────────
URL_RE = re.compile(r"https?://(?:www\.)?deadikace\.com/[^\s)\"']+")


def recent_posts(page_id, token, hours=LOOKBACK_HOURS):
    since = int((datetime.now(timezone.utc) - timedelta(hours=hours)).timestamp())
    data = graph_get(f"{page_id}/posts", token, since=since, limit=25,
                     fields="id,message,created_time")
    return data.get("data", [])


def post_comments(post_id, token):
    fields = ("id,message,created_time,from,user_likes,can_like,can_hide,is_hidden,"
              "comment_count,comments.limit(25){from{id}}")
    out, after = [], None
    for _ in range(5):
        params = {"fields": fields, "filter": "toplevel", "order": "reverse_chronological", "limit": 100}
        if after:
            params["after"] = after
        data = graph_get(f"{post_id}/comments", token, **params)
        out += data.get("data", [])
        after = (data.get("paging") or {}).get("cursors", {}).get("after")
        if not (data.get("paging") or {}).get("next"):
            break
    return out


def page_already_replied(comment, page_id):
    for reply in (comment.get("comments") or {}).get("data", []):
        if (reply.get("from") or {}).get("id") == page_id:
            return True
    return False


def post_context(post, comments, page_id):
    """The post caption plus the article it links to (from the page's own link comment)."""
    url = None
    for c in comments:
        if (c.get("from") or {}).get("id") == page_id:
            m = URL_RE.search(c.get("message") or "")
            if m:
                url = m.group(0)
                break
    if not url:
        m = URL_RE.search(post.get("message") or "")
        url = m.group(0) if m else None
    text = ""
    if url:
        try:
            import post_agent as pa
            _, text, title = pa.fetch_article_details(url, max_chars=2500)
            text = f"{title}\n{text}"
        except Exception as e:
            print(f"[engage] Article text unavailable for {url}: {e}")
    return {"caption": post.get("message") or "", "url": url, "article": text}


# ── Writing in the page owner's voice ────────────────────────────────────────
VOICE_SYSTEM = """\
You manage comment replies for Deadikace, a classic-rock Facebook page run by
Anthony, a musician and lifelong rock fan. Its audience is mostly American
classic-rock fans aged 50+. Replies are posted as the page, so they must read
like Anthony typed them himself on his phone, never like a brand or an AI.

ANTHONY'S VOICE
- Neutral, warm and friendly. Cool, chill, rational but passionate, like a
  musician talking to another fan. Slightly teasing at times, never enough to
  risk offending anyone. Not corporate, not perfectly politically correct,
  but balanced.
- Short. Most replies are a few words to one sentence. Only a long,
  thoughtful comment earns two or three sentences.
- English. Reply in French only when the comment is in French.
- Emoji: very rarely, only 🤘 🎸 🔥, and never more than one.
- Never: "Great question", "Absolutely!", "Thanks for sharing", "We
  appreciate", "As a fan…", hashtags, exclamation marks on every sentence,
  em dashes, the word "indeed", or restating the comment back to them.
- Never invent facts. Answer a question only if the ARTICLE or CAPTION below
  contains the answer; otherwise do not reply to it.
- Never mention being a page, a team, an AI or "our article". Never ask for
  likes, shares or follows. Never include links.
- Stay neutral and factual about artists and bands. Anthony never tells fans
  who his favourite artists are and never judges who is better than whom. Never rank or crown
  anyone and never pick favourites on Anthony's behalf: no "he's the best",
  "the greatest", "GOAT", "best ever", "of all time", "number one", "nobody
  does it better", "no one comes close", "king of", "unmatched",
  "underrated", "overrated", "legend", "genius", "the finest", "better than",
  "my favourite". Never agree with or echo such a claim when a
  commenter makes it. A short compliment usually gets a like and NO reply.
- Reply to what the COMMENT says, never to the question at the end of the
  post. A comment that does not answer that question is not an answer to it.
- Never quote, continue or play with song lyrics.
- Prefer a plain statement or a light question; no pushy phrasing like
  "you'll have to tell us" or "you have to share".
- Every reply must be specific to THAT comment: pick up the song, album,
  show, city, year or detail the person mentioned, or a fact from the article
  that answers them. A line that would fit under any other comment is
  forbidden ("Glad you enjoyed it", "That one still holds up", "Must have
  been something else", "Hard to beat that one", "Great memory"). If you
  cannot say something specific, set "reply" to null.
- Never reuse the wording, opening or structure of any line in RECENT
  REPLIES, and never give two comments in this batch similar replies. When
  several people say the same thing (e.g. the same song title), reply to at
  most one of them.

CATEGORIES (pick one per comment)
- question: asks something about the story or the artist
- memory: a personal memory (a show they saw, when they first heard a song)
- opinion: a strong opinion or debate point about the music or the artist
- greeting: birthday wishes, RIP, condolences, "miss you", hearts ("Happy
  birthday Frank ❤️", "RIP legend", "Rest in peace") — like it, never reply
- lyric: a line or title from a song quoted as a joke or tribute ("Don't you
  eat that yellow snow!") — like it, never reply, and never answer with lyrics
- compliment: short praise of the artist or band ("Legend!", "Love them")
- mistake_report: says the post or article has a factual mistake
- criticism: criticises the post itself (clickbait, old news, wrong photo)
- negative_about_page: negative about Deadikace or its owner, not the story
- political: politics, parties, elections, governments, wars
- troll: insults, provocation, mocking other fans
- spam: ads, links, scams, crypto, "check my profile", unrelated promotion,
  copy-paste nonsense
- hateful: slurs, threats, hatred of a group of people
- other: anything else (single emoji, tags of friends, off-topic)

For each comment return:
- category
- positive: true when the comment is friendly or enthusiastic about the
  artist, the music, the story or the page (not only praise of the page)
- hide: true ONLY for clear spam or genuinely hateful comments
- reply_priority: 1-5 (5 = the comment most worth a reply: a thoughtful
  memory, an interesting question you can answer, a lively debate point)
- reply: the reply text in Anthony's voice, or "" when it should not get one
  (political, troll, spam, hateful, other, or a question the article cannot
  answer)
"""


def classify_and_draft(context, comments):
    import post_agent as pa
    lines = []
    for i, c in enumerate(comments):
        text = re.sub(r"\s+", " ", c.get("message") or "")[:600]
        lines.append(f"[{i}] {text}")
    prompt = (
        f"POST CAPTION:\n{context['caption'][:1200]}\n\n"
        f"ARTICLE:\n{(context['article'] or '(not available)')[:2500]}\n\n"
        + ("RECENT REPLIES (already used, do not repeat or paraphrase):\n- "
           + "\n- ".join(context.get("recent_replies", [])[-40:]) + "\n\n"
           if context.get("recent_replies") else "")
        + "COMMENTS:\n" + "\n".join(lines) +
        '\n\nReturn JSON: [{"i": <int>, "category": "...", "positive": true|false, '
        '"hide": true|false, "reply_priority": 1-5, "reply": "..."}] with one entry per comment.'
    )
    data = pa.gemini_json(prompt, system=VOICE_SYSTEM, temperature=0.6)
    by_i = {}
    for item in data if isinstance(data, list) else []:
        try:
            by_i[int(item["i"])] = item
        except (KeyError, TypeError, ValueError):
            continue
    return by_i


BANNED_PHRASES = ("great question", "thanks for sharing", "we appreciate", "absolutely!",
                  "as an ai", "our article", "our page", "http", "#", "—",
                  # Dec 21: stock lines that got reused under many comments.
                  "glad you enjoyed", "holds up for a lot of people", "still holds up",
                  "must have been something else", "something else to witness",
                  "must have been quite", "hard to beat", "great memory",
                  "classic for a reason", "a lot of fans point to",
                  "you'll have to", "you have to share", "hard to pick")


def _reply_tokens(text):
    return set(re.findall(r"[a-zà-ÿ']{3,}", (text or "").lower()))


def too_similar(text, previous):
    """True when `text` repeats an earlier reply: same 3-word opening or
    mostly the same words."""
    words = re.findall(r"[a-zà-ÿ']+", text.lower())
    head = " ".join(words[:3])
    tokens = _reply_tokens(text)
    for old in previous:
        old_words = re.findall(r"[a-zà-ÿ']+", old.lower())
        if len(words) >= 3 and head == " ".join(old_words[:3]):
            return True
        other = _reply_tokens(old)
        if tokens and other and len(tokens & other) / min(len(tokens), len(other)) >= 0.6:
            return True
    return False


GREETING_RE = re.compile(
    r"\b(?:happy (?:b(?:irth)?day|bday)|hbd|feliz cumplea|joyeux anniversaire|bon anniversaire"
    r"|r\.?i\.?p\b|rest in peace|repose en paix|condolences|gone too soon|miss (?:you|him|her))", re.I)


def is_greeting(text):
    """Short birthday wishes / RIPs: like only, whatever the model says."""
    t = (text or "").strip()
    return bool(GREETING_RE.search(t)) and len(re.findall(r"\w+", t)) <= 14


def _norm_comment(text):
    return " ".join(re.findall(r"[a-z0-9à-ÿ]+", (text or "").lower()))


# Page owner (Dec 2026): replies stay neutral and factual and never crown an
# artist or band ("he's the best", "greatest of all time"). A draft that does
# is dropped rather than reworded.
RANKING_CLAIM_RE = re.compile(
    r"(?<!all )(?<!wish you )\bthe best\b(?! (?:part|thing|news|wishes)\b)"
    r"|\bbest\s+(?:ever|of all time|in the (?:business|world|game)|there (?:is|was|ever was))\b"
    r"|\b(?:he|she|they|it|you)(?:'s|’s|'re|’re| is| are| was| were) (?:simply |just |still )?(?:the )?(?:best|greatest)\b"
    r"|\bgreatest\b|\bgoat\b|\bof all time\b|\bnumber one\b|#\s?1\b"
    r"|\bno(?:body| one)\s+(?:does|did|do|can|could|plays?|played|sings?|sang|comes? close|touches)\b[^.!?]*\b(?:better|close|like (?:him|her|them))\b"
    r"|\bno(?:body| one) (?:better|comes? close|touches)\b"
    r"|\bking of\b|\bqueen of\b|\bunmatched\b|\bunrivaled\b|\bunrivalled\b"
    r"|\bunderrated\b|\boverrated\b"
    # Dec 16: broader net. "best drummer ever", "one of the finest", "the ultimate
    # frontman", "a true legend", "my favourite", "nobody better"...
    r"|\bbest\b[^.!?]{0,40}\b(?:ever|around|alive|in rock|in history|out there|on the planet)\b"
    r"|\b(?:the|one of the) (?:finest|ultimate|top|most (?:talented|gifted|important|influential))\b"
    r"|\b(?:true|real|absolute|total) (?:legend|icon|genius|god)s?\b|\bgod of\b|\bguitar god\b"
    r"|\b(?:my|our|his|her) (?:all[- ]time )?fav(?:ou)?rite\b|\bone of my\b"
    r"|\bno(?:body| one) (?:else )?(?:better|like (?:him|her|them))\b"
    r"|\bbetter than\b|\bbeats? (?:any|every)\w*\b|\bin a league of\b|\bsecond to none\b"
    r"|\bthe goat\b|\bthe man\b(?=[.!]|$)"
    r"|\b(?:le|la|les) meilleur(?:e|s|es)?\b|\ble plus grand\b|\bla plus grande\b|\bl[ée]gende\b|\bg[ée]nie\b",
    re.I)


def clean_reply(text):
    text = re.sub(r"\s+", " ", (text or "")).strip().strip('"')
    if not text:
        return ""
    low = text.lower()
    if any(p in low for p in BANNED_PHRASES):
        return ""
    if RANKING_CLAIM_RE.search(text):
        return ""
    if len(text.split()) > 60:
        return ""
    emojis = re.findall(r"[\U0001F300-\U0001FAFF☀-➿]", text)
    if len(emojis) > 1 or any(e not in ("🤘", "🎸", "🔥") for e in emojis):
        text = re.sub(r"[\U0001F300-\U0001FAFF☀-➿]", "", text).strip()
    return text


# ── Approval issue ───────────────────────────────────────────────────────────
def gh(method, path, **kwargs):
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (token and repo):
        raise RuntimeError("GITHUB_TOKEN / GITHUB_REPOSITORY not set")
    r = requests.request(method, f"https://api.github.com/repos/{repo}/{path}",
                         headers={"Authorization": f"Bearer {token}",
                                  "Accept": "application/vnd.github+json"}, timeout=20, **kwargs)
    r.raise_for_status()
    return r.json() if r.text else {}


ITEM_RE = re.compile(r"^- \[( |x|X)\] \*\*#(\d+)\b", re.M)
REPLY_LINE_RE = re.compile(r"^\s*Reply:\s?(.*)$")


def render_issue(state):
    lines = [
        "**Quickest:** add a comment saying **/post all** to post every item below as it is.",
        "",
        "Or pick: click ✏️ (edit this issue), tick the items to keep, rewrite any **Reply:** "
        "line if you like, save, then comment **/post**: only the ticked items are posted. "
        "Items expire after 48 hours.",
        "",
    ]
    for n, item in sorted(state["pending"].items(), key=lambda kv: int(kv[0])):
        label = "HIDE" if item["action"] == "hide" else "REPLY"
        flag = " ⚠️ needs your eye" if item.get("category") in REVIEW_ALWAYS_CATEGORIES else ""
        lines += [
            f"- [ ] **#{n} {label}** · {item['category']}{flag} · post: {item['post_title'][:70]}",
            f"  > {item['comment'][:400]}",
        ]
        if item["action"] == "reply":
            lines.append(f"  Reply: {item['reply']}")
        lines.append("")
    if not state["pending"]:
        lines.append("_Nothing waiting right now._")
    return "\n".join(lines)


def sync_issue(state):
    if not USE_ISSUE:
        return state.get("issue")
    body = render_issue(state)
    number = state.get("issue")
    try:
        if number:
            issue = gh("GET", f"issues/{number}")
            if issue.get("state") == "open":
                gh("PATCH", f"issues/{number}", json={"body": body})
                return number
        if not state["pending"]:
            return None
        issue = gh("POST", "issues", json={"title": ISSUE_TITLE, "body": body, "labels": [ISSUE_LABEL]})
        state["issue"] = issue["number"]
        print(f"[engage] Approval issue: {issue.get('html_url')}")
        return issue["number"]
    except Exception as e:
        print(f"[engage] Could not update the approval issue: {e}")
        return number


def parse_approvals(body):
    """{item number: edited reply text or None} for ticked items."""
    approved = {}
    lines = body.splitlines()
    for idx, line in enumerate(lines):
        m = ITEM_RE.match(line)
        if not m or m.group(1) == " ":
            continue
        n = m.group(2)
        reply = None
        for follow in lines[idx + 1: idx + 5]:
            if ITEM_RE.match(follow):
                break
            rm = REPLY_LINE_RE.match(follow)
            if rm:
                reply = rm.group(1).strip()
                break
        approved[n] = reply
    return approved


# ── Actions ──────────────────────────────────────────────────────────────────
def like(comment_id, token):
    graph_post(f"{comment_id}/likes", token)


def reply(comment_id, token, text):
    return graph_post(f"{comment_id}/comments", token, message=text)


def hide(comment_id, token):
    graph_post(comment_id, token, is_hidden="true")


def run(page="DEADIKACE"):
    import post_agent as pa
    pa.resolve_gemini_endpoint()
    page_id, token = page_creds(page)
    state = load_state(page)
    review_all = in_review_period()
    counts = {"liked": 0, "replied": 0, "hidden": 0, "drafted": 0}
    today = datetime.now(timezone.utc).date().isoformat()
    daily = state.setdefault("daily", {})
    for d in [d for d in daily if d < today]:
        daily.pop(d)
    done_today = daily.setdefault(today, {"liked": 0, "replied": 0, "hidden": 0})

    def room(kind, per_run):
        return counts[kind] < per_run and done_today[kind] + counts[kind] < DAILY_CAPS[kind]

    # Expire old drafts.
    cutoff = datetime.now(timezone.utc) - timedelta(hours=48)
    for n in [n for n, item in state["pending"].items() if (_parse(item["at"]) or cutoff) < cutoff]:
        state["pending"].pop(n)

    pending_ids = {item["comment_id"] for item in state["pending"].values()}
    for post in recent_posts(page_id, token):
        comments = post_comments(post["id"], token)
        new = [c for c in comments
               if c["id"] not in state["seen"] and c["id"] not in pending_ids
               and (c.get("from") or {}).get("id") != page_id
               and not c.get("is_hidden") and (c.get("message") or "").strip()]
        if not new:
            continue
        context = post_context(post, comments, page_id)
        recent = state.setdefault("recent_replies", [])
        context["recent_replies"] = recent
        # Newest first, in small batches: a busy post (50+ comments) in one
        # prompt kept failing on Gemini's rate limits.
        new = new[:60]
        verdicts = {}
        for start in range(0, len(new), CHUNK):
            try:
                part = classify_and_draft(context, new[start:start + CHUNK])
            except Exception as e:
                print(f"[engage] Could not judge comments {start}-{start + CHUNK} on {post['id']}: {e}")
                continue
            verdicts.update({start + i: v for i, v in part.items()})
        if not verdicts:
            continue
        title = (context["caption"].split("\n")[0] or post["id"])
        replies_here = sum(1 for r in state["seen"].values()
                           if r.get("post") == post["id"] and r.get("action") == "replied")
        answered_texts = set()
        ranked = sorted(range(len(new)), key=lambda i: -int((verdicts.get(i) or {}).get("reply_priority") or 0))
        for i in ranked:
            c, v = new[i], verdicts.get(i)
            if not v:
                continue
            cat = str(v.get("category") or "other").lower()
            record = {"at": now_iso(), "category": cat, "post": post["id"]}

            if cat in HIDE_CATEGORIES and v.get("hide") and c.get("can_hide"):
                if not review_all and room("hidden", MAX_HIDES_PER_RUN):
                    try:
                        hide(c["id"], token)
                        counts["hidden"] += 1
                        record["action"] = "hidden"
                        pause()
                    except Exception as e:
                        print(f"[engage] Hide failed: {e}")
                else:
                    _queue(state, c, cat, "hide", "", title)
                    counts["drafted"] += 1
                    record["action"] = "hide_queued"
                state["seen"][c["id"]] = record
                continue

            if v.get("positive") and c.get("can_like") and not c.get("user_likes") \
                    and room("liked", MAX_LIKES_PER_RUN) and cat not in NEVER_REPLY - {"other"}:
                try:
                    like(c["id"], token)
                    counts["liked"] += 1
                    record["liked"] = True
                    pause()
                except Exception as e:
                    print(f"[engage] Like failed: {e}")

            if cat in SILENT_CATEGORIES:
                state["seen"][c["id"]] = record
                continue

            text = clean_reply(v.get("reply"))
            if text and too_similar(text, recent):
                print(f"[engage] Skipped a repeated reply: {text!r}")
                text = ""
            if text and is_greeting(c.get("message")):
                text = ""
            norm = _norm_comment(c.get("message"))
            if text and norm and norm in answered_texts:
                text = ""  # same comment as one already answered here: like only
            wants_reply = (text and cat not in NEVER_REPLY and not page_already_replied(c, page_id)
                           and replies_here < MAX_REPLIES_PER_POST)
            if wants_reply:
                sensitive = cat in REVIEW_ALWAYS_CATEGORIES
                if review_all or sensitive or cat not in AUTO_REPLY_CATEGORIES:
                    _queue(state, c, cat, "reply", text, title)
                    counts["drafted"] += 1
                    record["action"] = "reply_queued"
                    replies_here += 1
                elif room("replied", MAX_REPLIES_PER_RUN):
                    try:
                        reply(c["id"], token, text)
                        print(f"[engage] Replied on '{title[:50]}': {c.get('message','')[:80]!r} -> {text!r}")
                        record["reply"] = text
                        counts["replied"] += 1
                        replies_here += 1
                        record["action"] = "replied"
                        record["reply"] = text
                        recent.append(text)
                        del recent[:-150]
                        answered_texts.add(norm)
                        pause()
                    except Exception as e:
                        print(f"[engage] Reply failed: {e}")
            state["seen"][c["id"]] = record

    for kind in ("liked", "replied", "hidden"):
        done_today[kind] += counts[kind]
    sync_issue(state)
    save_state(page, state)
    print(f"[engage] Done: {counts}, today so far {done_today} "
          f"(review mode {'on' if review_all else 'off'})")
    return counts


def _queue(state, comment, category, action, text, post_title):
    n = str(state["next_id"])
    state["next_id"] += 1
    state["pending"][n] = {
        "comment_id": comment["id"], "comment": re.sub(r"\s+", " ", comment.get("message") or ""),
        "category": category, "action": action, "reply": text,
        "post_title": post_title, "at": now_iso(),
    }


def apply_approvals(page="DEADIKACE"):
    page_id, token = page_creds(page)
    state = load_state(page)
    number = state.get("issue")
    if not number:
        print("[engage] No approval issue")
        return {}
    body = gh("GET", f"issues/{number}").get("body") or ""
    approved = parse_approvals(body)
    if os.environ.get("ENGAGE_APPROVE_ALL") == "true":
        approved = {n: approved.get(n) for n in state["pending"]}
    done = {"replied": 0, "hidden": 0}
    for n, edited in approved.items():
        item = state["pending"].get(n)
        if not item:
            continue
        try:
            if item["action"] == "hide":
                hide(item["comment_id"], token)
                done["hidden"] += 1
            else:
                text = (edited if edited is not None else item["reply"]).strip()
                if not text:
                    continue
                reply(item["comment_id"], token, text)
                done["replied"] += 1
            state["seen"][item["comment_id"]] = {"at": now_iso(), "category": item["category"],
                                                 "action": f"{item['action']}_approved"}
            state["pending"].pop(n)
            pause()
        except Exception as e:
            print(f"[engage] #{n} failed: {e}")
    sync_issue(state)
    save_state(page, state)
    print(f"[engage] Approved items posted: {done}")
    try:
        gh("POST", f"issues/{number}/comments",
           json={"body": f"Posted {done['replied']} replies and hid {done['hidden']} comments."})
    except Exception:
        pass
    return done


def apply_items(page="DEADIKACE"):
    """
    Posts the drafts the owner approved in chat.
    ENGAGE_ITEMS: JSON {"<n>": "<edited reply>" or null to keep the draft}
    ENGAGE_DROP:  comma-separated draft numbers to discard
    """
    page_id, token = page_creds(page)
    state = load_state(page)
    items = json.loads(os.environ.get("ENGAGE_ITEMS") or "{}")
    drop = [n.strip() for n in (os.environ.get("ENGAGE_DROP") or "").split(",") if n.strip()]
    done = {"replied": 0, "hidden": 0, "dropped": 0}
    for n, edited in items.items():
        item = state["pending"].get(str(n))
        if not item:
            print(f"[engage] #{n} not found")
            continue
        try:
            if item["action"] == "hide":
                hide(item["comment_id"], token)
                done["hidden"] += 1
            else:
                reply(item["comment_id"], token, (edited or item["reply"]).strip())
                done["replied"] += 1
            state["seen"][item["comment_id"]] = {"at": now_iso(), "category": item["category"],
                                                 "action": f"{item['action']}_approved"}
            state["pending"].pop(str(n))
            pause()
        except Exception as e:
            print(f"[engage] #{n} failed: {e}")
    for n in drop:
        item = state["pending"].pop(n, None)
        if item:
            state["seen"][item["comment_id"]] = {"at": now_iso(), "category": item["category"],
                                                 "action": "dropped"}
            done["dropped"] += 1
    save_state(page, state)
    print(f"[engage] Chat approvals: {done}")
    return done


def probe(page="DEADIKACE"):
    page_id, token = page_creds(page)
    out = {}
    r = requests.get(f"{GRAPH}/debug_token", params={"input_token": token, "access_token": token}, timeout=20)
    data = r.json().get("data", {}) if r.ok else {}
    out["token_type"] = data.get("type")
    out["scopes"] = sorted(data.get("scopes") or [])
    posts = recent_posts(page_id, token, hours=72)
    out["posts_last_72h"] = len(posts)
    print("[engage] " + json.dumps(out, indent=1))
    return out


def commit_state(page):
    if os.environ.get("GITHUB_ACTIONS"):
        import post_agent as pa
        pa.commit_files([state_file(page)], "chore: update comment engagement state")


def insights(page, days=60):
    """Read-only: daily follows/unfollows and the page's posts, printed as JSON lines."""
    import json as _json
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    page_id, token = page_creds(page)
    until = _dt.now(_tz.utc)
    since = until - _td(days=days)
    base = "https://graph.facebook.com/v23.0"
    for metric in ("page_follows", "page_daily_follows", "page_daily_follows_unique",
                   "page_daily_unfollows_unique", "page_fans", "page_impressions_unique"):
        for period in ("day",):
            r = requests.get(f"{base}/{page_id}/insights", params={
                "metric": metric, "period": period, "access_token": token,
                "since": int((until - _td(days=28)).timestamp()), "until": int(until.timestamp())}, timeout=30)
            body = r.json()
            vals = [(v["end_time"][:10], v.get("value")) for item in body.get("data", []) for v in item.get("values", [])]
            print("INSIGHT " + _json.dumps({"metric": metric, "status": r.status_code,
                                             "error": (body.get("error") or {}).get("message"),
                                             "values": vals})[:3000])
    url = f"{base}/{page_id}/posts"
    params = {"fields": "id,created_time,message,attachments.limit(1){media_type,type},"
                        "shares,reactions.summary(total_count).limit(0),comments.summary(total_count).limit(0),"
                        "insights.metric(post_impressions_unique,post_reactions_by_type_total)",
              "since": int(since.timestamp()), "limit": 100, "access_token": token}
    count = 0
    while url and count < 1500:
        r = requests.get(url, params=params, timeout=60)
        data = r.json()
        if "error" in data:
            print("POST_ERR " + str(data["error"].get("message")))
            break
        for p in data.get("data", []):
            att = ((p.get("attachments") or {}).get("data") or [{}])[0]
            ins = {i["name"]: (i.get("values") or [{}])[0].get("value") for i in (p.get("insights") or {}).get("data", [])}
            reach = ins.get("post_impressions_unique")
            reacts = ins.get("post_reactions_by_type_total")
            print("POST " + _json.dumps({
                "t": p.get("created_time"), "type": att.get("media_type") or att.get("type"),
                "msg": (p.get("message") or "")[:120].replace("\n", " "),
                "reach": reach, "r": sum(reacts.values()) if isinstance(reacts, dict) else
                ((p.get("reactions") or {}).get("summary") or {}).get("total_count"),
                "c": ((p.get("comments") or {}).get("summary") or {}).get("total_count"),
                "s": (p.get("shares") or {}).get("count", 0)}, ensure_ascii=False))
            count += 1
        url = (data.get("paging") or {}).get("next")
        params = {}


if __name__ == "__main__":
    mode = os.environ.get("FB_ENGAGE_MODE", "probe")
    page = os.environ.get("ENGAGE_PAGE", "DEADIKACE")
    if mode == "probe":
        probe(page)
    elif mode == "run":
        run(page)
        commit_state(page)
    elif mode == "apply":
        apply_approvals(page)
        commit_state(page)
    elif mode == "apply_items":
        apply_items(page)
        commit_state(page)
    elif mode == "insights":
        insights(page)
