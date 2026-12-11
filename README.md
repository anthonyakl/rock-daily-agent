# 🎸 Rock Daily — Automatic Facebook Post Agent

## Current behaviour (November 2026)

**Both pages publish Deadikace.com content only.** Outside outlets were removed
from Rock Music News (mixing them is what caused the repeated Metallica Sphere
and Aerosmith Hollywood Bowl posts).

**Schedule (French time, the same on both pages, daylight saving handled by GitHub):**

| Time | Post |
|---|---|
| 13:00 | Birthday 1 |
| 15:00 | News 1 (strongest article) |
| 16:00 | Birthday 2 |
| 17:00 | News 2 |
| 18:30 | Birthday 3 |
| 20:00 | News 3 |
| 21:30 | Birthday 4 |
| 23:00 | News 4 |
| 00:30 | Birthday 5 |
| 02:00 | News 5 |
| 04:00 | News 6 |

A slot with nothing to post (no more birthdays, or no article strong enough)
is skipped.

**Timing:** GitHub's own scheduler started jobs 4-7 hours late, so slots are
triggered by a Cloudflare Worker (`cloudflare/slot-trigger-worker.js`, setup
steps at the top of the file) 3 minutes before each slot; the job prepares the
post and publishes on the round time. GitHub's schedule remains as a backup,
but any run more than 30 minutes late for its slot is skipped, and each slot
is posted at most once per page. The "read more" link comment is added 1 hour
after each post (queued in `pending_comments_*.json`, posted by the "Post Link
Comments" workflow that the Worker starts 61 minutes after each slot).

**Which article gets posted:** every eligible Deadikace article is scored 1–10
for likely Facebook engagement (big legend + high-stakes angle score highest),
ranked with a freshness penalty, and weak topics are skipped (Deadikace page
needs 7/10, Rock Music News 5/10). The same artist is not posted back to back.
The Deadikace page has its own scoring brief built from six months of its
Facebook results (artists that win and flop there; controversy, roster
decisions, health, reunions and new music win; reissues, archival clips,
tributes by younger acts, cameos, recaps, merch and non-US tours flop). Stories
about an occasion that has already passed (an election, a holiday) score 1.

**Captions:** 3–4 sentences, ~55–100 words. The hook leads with the biggest name
and any controversial/high-stakes fact from the article; the body teases instead
of giving everything away. Nothing may be added that is not in the article.

**Birthday / tribute posts** (`birthday_agent.py`): the homepage "Rock Birthdays
Today" widget → each artist profile → Gemini applies the page rules (fame +
genre; Deadikace strict, Rock Music News looser) → verified photo (override file
in `assets/birthday_overrides/<slug>.jpg`, then the profile's gallery tab, the
profile photo, then Wikimedia Commons; every automatic photo is checked by
Gemini vision) → page logo top-left, name + birth–death dates for artists who
have died → caption opener rotates between the approved openers. On Deadikace
the caption is short (opener + one or two lines on their signature songs +
"What's your favorite … song?"), and only core living legends and fame-5 icons
who have died qualify.
If no usable photo exists, an issue is opened in this repo (and an email is sent
to the page owner when `SMTP_USERNAME` / `SMTP_PASSWORD` secrets are set — a
Gmail address and a Gmail app password; alerts go to the `NOTIFY_EMAIL` secret,
or to the SMTP address itself when that secret is not set).

**Safety switch:** scheduled birthday posts only run when the repository
variable `BIRTHDAY_AUTOPOST` is `true`. Test first with **Actions → Birthday —
Manual Test / Post** (preview only by default: caption in the run summary, image
in the `birthday-preview` artifact and on the `birthday-previews` branch).

---

Posts daily rock music content to your Facebook page automatically, every evening at 6pm.
Uses Claude AI (with live web search) + Facebook Graph API + GitHub Actions.

**100% free to run** (within free tier limits).

---

## What you need before starting

- A Facebook Page (you already have this ✓)
- A free GitHub account → https://github.com/signup
- A free Anthropic API account → https://console.anthropic.com (comes with $5 free credit ≈ 300+ posts)
- A Facebook Developer account → https://developers.facebook.com (free)

---

## Step 1 — Create a GitHub repository

1. Go to https://github.com/new
2. Name it `rock-daily-agent` (or anything you like)
3. Set it to **Private** (keeps your secrets safe)
4. Click **Create repository**
5. Upload these two files:
   - `post_agent.py` → upload to the root of the repo
   - `daily_post.yml` → upload to `.github/workflows/daily_post.yml`
     (create folders by typing `.github/workflows/` in the filename field)

---

## Step 2 — Get your Anthropic API key

1. Go to https://console.anthropic.com
2. Sign up for a free account
3. Go to **API Keys** → click **Create Key**
4. Copy the key (starts with `sk-ant-...`) — save it somewhere safe

---

## Step 3 — Get your Facebook Page Access Token

1. Go to https://developers.facebook.com and log in
2. Click **My Apps** → **Create App** → choose **Other** → **Business**
3. Give it a name (e.g. "Rock Page Poster") → Create
4. In the left menu: **Tools** → **Graph API Explorer**
5. At the top right, click **Generate Access Token**
6. Select your Facebook Page from the dropdown
7. Check the permission: `pages_manage_posts` and `pages_read_engagement`
8. Click **Generate Token** → copy it
9. To make it long-lived (doesn't expire): click the **ℹ️ info icon** next to the token
   → click **Open in Access Token Tool** → click **Extend Access Token** → copy the new one

**Your Page ID:**
- Go to your Facebook Page
- Click **About** (or Settings → About)
- Scroll down to find **Page ID** (a long number like `123456789012345`)

---

## Step 4 — Add secrets to GitHub

1. In your GitHub repo, go to **Settings** → **Secrets and variables** → **Actions**
2. Click **New repository secret** for each of these:

| Secret name | Value |
|---|---|
| `ANTHROPIC_API_KEY` | Your Anthropic key (`sk-ant-...`) |
| `FB_PAGE_ID` | Your Facebook Page ID (numbers only) |
| `FB_PAGE_TOKEN` | Your long-lived Facebook Page Access Token |

---

## Step 5 — Test it manually

1. Go to your repo → **Actions** tab
2. Click **Rock Daily — Auto Post** in the left sidebar
3. Click **Run workflow** → **Run workflow**
4. Watch the logs — if it says `✓ Posted successfully!` you're all set!

---

## How it works

Every day at 6pm Paris time, GitHub automatically:
1. Runs the Python script
2. Claude searches the web for real, current rock news
3. Generates a fresh post (rotating between: news, community questions, birthdays, album/tour news, tributes)
4. Posts it directly to your Facebook page

The content category rotates daily:
- Mon: Latest news
- Tue: Community question ("Who's the most overrated guitarist?")
- Wed: Latest news
- Thu: Birthday celebration
- Fri: Album or tour announcement
- Sat: Community question
- Sun: In memoriam / tribute

---

## Cost estimate

| Service | Cost |
|---|---|
| GitHub Actions | Free (2,000 min/month free — this uses ~1 min/day) |
| Anthropic API | ~$0.01–0.02 per post — $5 free credit = ~300 free posts |
| Facebook Graph API | Free |

**Total to get started: $0**

---

## Troubleshooting

**"Facebook API error: Invalid OAuth access token"**
→ Your token expired. Go back to Graph API Explorer and generate a new long-lived token.

**"Claude returned no text content"**
→ Try running again. Rare API hiccup.

**Posts aren't appearing**
→ Check that `pages_manage_posts` permission was granted when generating the token.

---

## Refreshing your Facebook token

Long-lived tokens last ~60 days. When it expires:
1. Go to Graph API Explorer → generate a new token → extend it
2. Update the `FB_PAGE_TOKEN` secret in GitHub Settings → Secrets

*Tip: Set a reminder in your calendar for 55 days from now.*

## Daily Reels (Deadikace page)

`reel_agent.py`, run by **Deadikace — Daily Reels** (`reels.yml`) once a day
around midday French time, makes up to two silent vertical Reels:

- **News:** the strongest Deadikace-eligible story from the last two days
  (same scoring as the page's news posts, 6/10 or more).
- **Flashback / evergreen:** a "Today in Rock History" item from the homepage or
  an older Deadikace story (30–400 days old) that is still interesting today.

Each Reel is 1080×1920, 12 seconds: three of the article's photos with a slow
zoom, the hook, two short lines, "Full story in the comments" and the logo, all
inside the Reels safe zone. Every fact on screen must come from the article
(numbers not in the article are rejected). No birthday Reels.

Nothing is published automatically. The videos are emailed (same SMTP secrets
as the birthday alerts) with the caption to paste and the link for the first
comment, and kept as a download on the run for 14 days. Add music in the
Facebook app, paste the caption and post. `reels_made.json` stops the same story
being made twice.

Every Reel (with three still frames) is also saved on the `reel-previews`
branch, so it can be opened on github.com from any device.

Manual run: Actions → Deadikace — Daily Reels → Run workflow. Paste an
article URL to make one Reel from it, choose `news` or `flashback` only, or
untick "Email the Reels" for a preview you download from the run.

## Evergreen fallback (Deadikace page) — PAUSED

Paused on 11 Dec 2026 (`EVERGREEN_ENABLED = False` in post_agent.py): the first
evergreen post performed poorly and its visual needs reworking.

When no fresh story reaches the page's bar and the page has had no news post
for 20 hours, the news slot posts one older Deadikace story (30–400 days old)
that is still interesting without its news peg — the story behind a song, a
legendary concert, a feud, a surprising admission — scored 7/10 or more by
Gemini. At most one a day, never a story the page already posted, and the
caption presents it as a story worth revisiting, never as news.

## Comment engagement (Deadikace page)

`fb_engage.py` runs after every "Post Link Comments" run (about an hour after
each slot) on the posts of the last 48 hours:

- **Likes** positive comments (automatic).
- **Replies** in the page owner's voice (short, warm, chill, rarely 🤘🎸🔥,
  French only to French comments, never invents facts) to questions, fan
  memories, opinions and compliments: best 4 per post at most.
- **Hides** clear spam and very hateful comments.
- **Never replies** to politics, insults or trolls.
- Mistake reports, criticism of the post and negative comments about the page
  **always** wait for approval.

Replies, likes and hides are automatic (the owner ended the trial on
11 Dec 2026). Criticism of a post and negative comments about the page or its
owner are left alone (no reply, no like). Fans pointing out a mistake get a
draft that waits in `engage_state_DEADIKACE.json` until the owner checks it in
chat; approved drafts are posted with the workflow's `apply_items` mode.
Limits, to stay well clear of Meta's spam detection: 20–60 s between actions;
per run at most 4 replies, 10 likes, 3 hides; per day at most 20 replies, 60 likes, 8 hides. State: `engage_state_DEADIKACE.json`.
