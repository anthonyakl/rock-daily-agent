# -----------------------------------
# GEMINI + CAPTION CLEANING
# -----------------------------------

SYSTEM_PROMPT="""
Write an engaging rock music Facebook caption.

Rules
- Max 150 words
- No URLs in caption
- End with a question
- Hook must be clear and click-worthy in the first sentence
- Friendly rock fan tone
"""

def generate_caption(articles):

    headlines="\n".join(
        f"{a['title']} | {a['url']}" for a in articles
    )

    prompt=f"""
Pick the most interesting story from these headlines.

{headlines}

Return format:

POST:
<caption>

ARTICLE_URL:
<link>
"""

    payload={
        "system_instruction":{"parts":[{"text":SYSTEM_PROMPT}]},
        "contents":[{"parts":[{"text":prompt}]}]
    }

    try:
        r=requests.post(GEMINI_URL,
            headers={"Content-Type":"application/json"},
            data=json.dumps(payload),
            timeout=60
        )

        data=r.json()

        # Safely get text
        raw=""
        candidates = data.get("candidates",[])
        if candidates and "content" in candidates[0]:
            raw="".join(
                p.get("text","") for p in candidates[0]["content"]
            )
        else:
            raise ValueError("No candidates returned by Gemini")

        # Extract POST text
        post_match=re.search(r"POST:\s*(.*?)(?:\nARTICLE_URL:|$)", raw, re.S)
        caption=post_match.group(1).strip() if post_match else ""

        # Extract URL
        url_match=re.search(r"ARTICLE_URL:\s*(\S+)", raw)
        article_url=url_match.group(1) if url_match else None

        # Clean and improve hook
        caption=clean_caption(caption)

        return caption, article_url

    except Exception as e:
        print("Error generating post:", e)
        # Fallback: pick first article
        first=articles[0]
        caption=f"{first['title']}\n\nWhat do you think about this news?\n\nFollow @rockmusicworld.2 for more rock news."
        return caption, first["url"]


def clean_caption(text):
    """
    Strip unwanted tokens, fix first sentence hook, add CTA/question
    """
    text = text.replace("<caption>","")
    text = re.sub(r"ARTICLE_URL:.*","",text)
    text = text.strip()

    # Ensure first sentence is hooky: capitalize first word
    sentences = re.split(r"(?<=[.!?])\s+", text)
    if sentences:
        sentences[0] = sentences[0].capitalize()
    text = " ".join(sentences)

    # Ensure question + CTA at end
    if "?" not in text[-50:]:
        text += "\n\nWhat do you think about this news?"
    text += "\n\nFollow @rockmusicworld.2 for more rock news."

    return text
