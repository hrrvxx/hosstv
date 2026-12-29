// Beeble.tv's worker. Cloudflare serves the web app itself from public/. This answers the rest:
// the channel list and listings, the newest from GitHub, kept for five minutes, or the last
// good copy if GitHub can't be reached. Video never passes through here: browsers play it
// straight from the stations.

const HOME = "https://raw.githubusercontent.com/hrrvxx/hosstv/";
const FILES = {
  "/lineup.json": HOME + "main/lineup.json",
  "/guide.json": HOME + "listings/guide.json",
};
const FRESH = 300;          // seconds
const KEEP = 7 * 86400;

const text = (body, status) =>
  new Response(body, { status, headers: { "content-type": "text/plain; charset=utf-8" } });

export default {
  async fetch(request, env, ctx) {
    if (request.method !== "GET" && request.method !== "HEAD") return text("Only GET works here.\n", 405);
    const { pathname, origin } = new URL(request.url);
    const source = FILES[pathname];
    if (!source) return text("Nothing here.\n", 404);

    const cache = caches.default;
    const key = new Request(origin + pathname);
    const saved = await cache.match(key);
    if (saved && Date.now() - Number(saved.headers.get("x-saved")) < FRESH * 1000) return send(saved.body);

    let fresh;
    try {
      fresh = await fetch(source, { headers: { "user-agent": "beeble-worker" } });
    } catch {
      // Same as a bad answer: use the saved copy if there is one.
    }
    if (!fresh || !fresh.ok) return saved ? send(saved.body) : text("Not available right now.\n", 502);

    const body = await fresh.text();
    ctx.waitUntil(cache.put(key, new Response(body, {
      headers: { "x-saved": String(Date.now()), "cache-control": `max-age=${KEEP}` },
    })));
    return send(body);
  },
};

function send(body) {
  return new Response(body, {
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": `max-age=${FRESH}` },
  });
}
