/**
 * Rock Daily — slot trigger (Cloudflare Worker).
 *
 * GitHub's own scheduler started the posting jobs 4-7 hours late, so posts
 * went out at random times. This Worker runs every minute (Cron Trigger
 * "* * * * *"), and 3 minutes before each French-time slot it starts the
 * right GitHub workflows with workflow_dispatch. The jobs then prepare the
 * post and publish exactly on the round time.
 *
 * Setup (Cloudflare dashboard):
 *   1. Workers & Pages > Create > Worker > name it "rock-daily-slot-trigger",
 *      paste this file, Deploy.
 *   2. Settings > Variables and Secrets > add a SECRET named GITHUB_TOKEN:
 *      a fine-grained GitHub token for anthonyakl/rock-daily-agent with
 *      "Actions: Read and write".
 *   3. Settings > Trigger Events (Cron Triggers) > add "* * * * *".
 *   4. Check: open https://<worker-url>/status — it shows the next slot.
 *
 * Keep SLOTS in sync with SCHEDULE_SLOTS in post_agent.py.
 */
const REPO = "anthonyakl/rock-daily-agent";
const LEAD_MINUTES = 3;
const SLOTS = {
  "13:00": "birthday",
  "15:00": "news",
  "16:00": "birthday",
  "17:00": "news",
  "18:30": "birthday",
  "20:00": "news",
  "21:30": "birthday",
  "23:00": "news",
  "00:30": "birthday",
  "02:00": "news",
  "04:00": "news"
};
const WORKFLOWS = {
  news: ["daily_post.yml", "deadikace-manual.yml"],      // Rock Music News, Deadikace
  birthday: ["birthday_posts.yml"],                       // both pages
};

function parisHHMM(date) {
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Paris", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).format(date);
}

async function dispatch(env, file, slot) {
  const res = await fetch(`https://api.github.com/repos/${REPO}/actions/workflows/${file}/dispatches`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "rock-daily-slot-trigger",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ ref: "main", inputs: { slot } }),
  });
  const ok = res.status === 204;
  console.log(`${file} slot ${slot}: ${ok ? "started" : `FAILED ${res.status} ${await res.text()}`}`);
  return ok;
}

export default {
  async scheduled(event, env, ctx) {
    const slot = parisHHMM(new Date(event.scheduledTime + LEAD_MINUTES * 60_000));
    const kind = SLOTS[slot];
    if (!kind) return;
    ctx.waitUntil(Promise.all(WORKFLOWS[kind].map((f) => dispatch(env, f, slot))));
  },

  async fetch(request, env) {
    const now = Date.now();
    let next = null;
    for (let m = 1; m <= 24 * 60 && !next; m++) {
      const slot = parisHHMM(new Date(now + m * 60_000));
      if (SLOTS[slot]) next = `${slot} French time (${SLOTS[slot]})`;
    }
    return new Response(
      `Rock Daily slot trigger is running.\nFrench time now: ${parisHHMM(new Date(now))}\n` +
      `Next slot: ${next}\nGitHub token configured: ${env.GITHUB_TOKEN ? "yes" : "NO"}\n`,
      { headers: { "content-type": "text/plain; charset=utf-8" } },
    );
  },
};
