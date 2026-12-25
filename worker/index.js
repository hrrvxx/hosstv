// A backup copy of what the HOSS.TV app loads: the newest from GitHub, kept for five
// minutes, or the last good copy if GitHub can't be reached.

const HOME = "https://raw.githubusercontent.com/hrrvxx/hosstv/";
const FILES = {
  "/lineup.json": HOME + "main/lineup.json",
  "/guide.json": HOME + "listings/guide.json",
  "/podcasts.json": HOME + "listings/podcasts.json",
};
const FRESH = 300;          // seconds
const KEEP = 7 * 86400;

const text = (body, status) =>
  new Response(body, { status, headers: { "content-type": "text/plain; charset=utf-8" } });

export default {
  async fetch(request, env, ctx) {
    if (request.method !== "GET" && request.method !== "HEAD") return text("Only GET works here.\n", 405);
    const { pathname, origin } = new URL(request.url);
    if (pathname === "/") return text("HOSS.TV is running.\n\n" + Object.keys(FILES).join("\n") + "\n", 200);
    const source = FILES[pathname];
    if (!source) return text("Nothing here.\n", 404);

    const cache = caches.default;
    const key = new Request(origin + pathname);
    const saved = await cache.match(key);
    if (saved && Date.now() - Number(saved.headers.get("x-saved")) < FRESH * 1000) return forApp(saved);

    let fresh;
    try {
      fresh = await fetch(source, { headers: { "user-agent": "hosstv-worker" } });
    } catch {
      // Same as a bad answer: use the saved copy if there is one.
    }
    if (!fresh || !fresh.ok) return saved ? forApp(saved) : text("Not available right now.\n", 502);

    const body = await fresh.text();
    const headers = { "content-type": "application/json; charset=utf-8" };
    ctx.waitUntil(cache.put(key, new Response(body, {
      headers: { ...headers, "x-saved": String(Date.now()), "cache-control": `max-age=${KEEP}` },
    })));
    return new Response(body, { headers: { ...headers, "cache-control": `max-age=${FRESH}` } });
  },
};

function forApp(saved) {
  return new Response(saved.body, {
    headers: { "content-type": saved.headers.get("content-type"), "cache-control": `max-age=${FRESH}` },
  });
}
