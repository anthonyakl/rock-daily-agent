"""Temporary end-to-end dry run (no Facebook posting). Removed before merge."""
import os, sys, json, traceback
os.environ["COMMENT_DELAY_SECONDS"] = "0"
import post_agent as pa
import birthday_agent as b

def bpreview(url, image_url=""):
    try:
        b.run_manual(pa.TARGET_PAGE, url, image_url, preview=True)
    except Exception:
        traceback.print_exc()

mode = sys.argv[1]
if mode == "birthday":
    pa.post_to_facebook = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no posting in dry run"))
    for url in sys.argv[2:]:
        print("\n\n=================", url)
        bpreview(url)
    day = b.today_new_york()
    profiles = b.collect_todays_profiles(day)
    plan, _ = b.plan_birthdays(pa.TARGET_PAGE, profiles, day)
    print("PLAN", pa.TARGET_PAGE, plan)
elif mode == "news":
    pa.post_to_facebook = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no posting in dry run"))
    pa.resolve_gemini_endpoint()
    posted = pa.load_posted(pa.TARGET_PAGE)
    articles, status = pa.scrape_articles()
    pa.assert_priority_source_usable(status)
    if pa.is_deadikace_target():
        art, _ = pa.choose_deadikace_page_article(articles, posted)
    else:
        art, _ = pa.choose_article(articles, posted)
    if art:
        cap = pa.generate_caption(art)
        print("\nSELECTED:", art["url"], "\nCAPTION:\n" + (pa.finalise_caption(cap, art["source"], art) if cap else "<<NONE — run would post nothing>>"))
elif mode == "captions":
    pa.resolve_gemini_endpoint()
    for url in sys.argv[2:]:
        pub, excerpt, title = pa.fetch_article_details(url)
        art = {"title": title, "url": url, "source": "Deadikace", "excerpt": excerpt}
        for i in range(2):
            cap = pa.generate_caption(art)
            print(f"\n===== {title} (take {i+1})\n" + (pa.finalise_caption(cap, "Deadikace", art) if cap else "<<NONE>>"))
# rerun 2
