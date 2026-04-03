def generate_caption(articles, posted):
    fresh = [a for a in articles if a["url"] not in posted]
    if not fresh:
        fresh = articles  # fallback if all articles already posted
    fresh = rank_articles(fresh)
    
    # weighted random selection from top 30 fresh articles
    weights = [a["score"] for a in fresh]
    chosen = random.choices(fresh, weights=weights, k=1)[0]

    headlines="\n".join(f"{a['title']} | {a['url']}" for a in fresh[:30])
    prompt=f"""
Today is {datetime.now().strftime("%A %d %B %Y")}

Pick ONE interesting rock story from these headlines.
Avoid repeating the same story every day.

Headlines:
{headlines}

Return format:

POST:
text

ARTICLE_URL:
url
"""
    payload={
        "system_instruction":{"parts":[{"text":SYSTEM_PROMPT}]},
        "contents":[{"parts":[{"text":prompt}]}]
    }

    try:
        r = requests.post(GEMINI_URL, headers={"Content-Type":"application/json"}, data=json.dumps(payload), timeout=60)
        data = r.json()
        candidates = data.get("candidates")
        if not candidates or len(candidates) == 0:
            raise ValueError("No candidates returned from Gemini")
        raw="".join(p.get("text","") for p in candidates[0]["content"]["parts"])
    except Exception as e:
        print("Gemini API error:", e)
        # fallback caption
        raw = f"Check out this rock news: {chosen['title']}"

    post = re.search(r"POST:\s*(.*?)(?:ARTICLE_URL:|$)", raw, re.S)
    caption = post.group(1).strip() if post else raw
    url_match = re.search(r"ARTICLE_URL:\s*(\S+)", raw)
    article_url = url_match.group(1) if url_match else chosen['url']

    caption = clean_caption(caption)
    caption = apply_emojis(caption)

    return caption, article_url
