// What's on, worked out from the clock. The same rules as the Roku app (app/source/Schedule.brs,
// Lineup.brs and Areas.brs), so both show the same thing at the same moment. Times are in seconds.

const EPOCH = 1735689600;   // 2025-01-01 00:00 UTC
const BLOCK = 10800;        // where nothing is listed, blocks of up to three hours

export function prepare(lineup) {
  const programs = {};
  for (const [id, p] of Object.entries(lineup.programs || {})) {
    if (!p.url || !(p.seconds > 0)) continue;
    const url = p.url.includes("://") ? p.url : (lineup.base || "") + p.url;
    programs[id] = { ...p, id, url, seconds: Math.floor(p.seconds), picture: picture(url, p.pic) };
  }
  const channels = [];
  for (const c of lineup.channels || []) {
    const ch = { ...c, live: !!c.live_url, offset: c.offset || 0, area: c.area || "", categories: c.categories || [], total: 0 };
    ch.programs = ch.live ? [] : (c.programs || []).filter((id) => programs[id]);
    for (const id of ch.programs) ch.total += programs[id].seconds;
    if (ch.live || ch.total > 0) channels.push(ch);
  }
  const shelves = (lineup.shelves || [])
    .map((s) => ({ title: s.title, about: s.about || "", programs: s.programs.filter((id) => programs[id]) }))
    .filter((s) => s.programs.length);
  const used = new Set(channels.flatMap((c) => c.categories));
  return { programs, channels, shelves, categories: (lineup.categories || []).filter((n) => used.has(n)) };
}

// Archive.org keeps a still from every minute or so of each film.
export function picture(url, pic) {
  if (typeof pic === "string") return pic.includes("://") ? pic : "";
  if (typeof pic !== "number") return "";
  const part = url.split("/");
  if (part.length < 6) return "";
  const name = part.pop().replace(/\.[^.]*$/, "").replace(/(\.ia|_512kb)$/, "");
  part.splice(5, 0, part[4] + ".thumbs");
  return part.join("/") + "/" + name + "_" + String(pic).padStart(6, "0") + ".jpg";
}

export function applyListings(channels, guide) {
  if (!guide || !guide.shows || !guide.names || !guide.made) return;
  for (const ch of channels) {
    if (!ch.live) continue;
    ch.usual = guide.names[ch.id];
    ch.lines = guide.shows[ch.id];
    ch.from = guide.made;
    ch.shows = null;
  }
}

// Each line is: minutes after the start, length in minutes, title, episode.
export function showsOf(ch) {
  if (ch.shows) return ch.shows;
  const shows = [];
  let last = 0;
  for (const line of (ch.lines || "").split("\n")) {
    const [after, length, title, episode] = line.split("\t");
    const start = ch.from + Number(after) * 60, finish = start + Number(length) * 60;
    if (title && start >= last && finish > start) {
      shows.push({ start, finish, title, episode: episode || "" });
      last = finish;
    }
  }
  return (ch.shows = shows);
}

function liveSlot(ch, t) {
  const shows = showsOf(ch);
  let low = 0, high = shows.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (shows[middle].finish > t) high = middle; else low = middle + 1;
  }
  const next = shows[low], before = shows[low - 1];
  if (next && next.start <= t) return { live: true, listed: true, ...next };
  let start = t - (t % BLOCK), finish = start + BLOCK;
  if (before && before.finish > start) start = before.finish;
  if (next && next.start < finish) finish = next.start;
  return { live: true, listed: false, title: ch.usual || ch.name, episode: "", start, finish };
}

export function slotAt(ch, programs, t) {
  if (ch.live) return liveSlot(ch, t);
  const into = (((t - EPOCH + ch.offset) % ch.total) + ch.total) % ch.total;
  let start = t - into;
  for (const id of ch.programs) {
    const p = programs[id];
    if (t < start + p.seconds) return { live: false, id, title: p.title, start, finish: start + p.seconds };
    start += p.seconds;
  }
}

export function slotsBetween(ch, programs, from, to) {
  const slots = [slotAt(ch, programs, from)];
  if (ch.live) {
    while (slots.at(-1).finish < to) slots.push(liveSlot(ch, slots.at(-1).finish));
    return slots;
  }
  const into = (((slots[0].start - EPOCH + ch.offset) % ch.total) + ch.total) % ch.total;
  let index = 0;
  for (let at = 0; at < into; index++) at += programs[ch.programs[index]].seconds;
  for (let t = slots[0].finish; t < to;) {
    index = (index + 1) % ch.programs.length;
    const p = programs[ch.programs[index]];
    slots.push({ live: false, id: p.id, title: p.title, start: t, finish: t + p.seconds });
    t += p.seconds;
  }
  return slots;
}

// ---- Local news area. "all" means everywhere.

export function inCategory(ch, name, area) {
  return ch.categories.includes(name) && (name !== "Local news" || area === "all" || ch.area === area);
}

export const nearFirst = (channels, area) =>
  [...channels.filter((c) => c.area && c.area === area), ...channels.filter((c) => !c.area || c.area !== area)];

// A category that's all one city, such as Austin, is only worth a button there.
export function categoriesFor(names, channels, area) {
  if (area === "all") return names;
  return names.filter((n) => channels.some((c) => c.categories.includes(n) && (n === "Local news" || !c.area || c.area === area)));
}

// ---- Search

export function search(data, words, now) {
  const wanted = words.toLowerCase().trim();
  if (!wanted) return [];
  const found = [];
  const rank = (name, rest) => {
    const n = name.toLowerCase();
    if (n.startsWith(wanted)) return 0;
    if (n.includes(" " + wanted)) return 1;
    if (n.includes(wanted)) return 2;
    return (rest || "").toLowerCase().includes(wanted) ? 4 : 9;
  };
  for (const ch of data.channels) {
    const r = rank(ch.name, [ch.tagline, ch.area, ch.number, ...ch.categories].join(" "));
    if (r < 9) found.push({ kind: "channel", ch, rank: r });
    if (ch.live && ch.lines && ch.lines.toLowerCase().includes(wanted)) {
      const show = showsOf(ch).find((s) => s.finish > now && s.start < now + 86400 && s.title.toLowerCase().includes(wanted));
      if (show) found.push({ kind: "show", ch, show, rank: rank(show.title) + (show.start <= now ? 0.2 : 0.6) });
    }
  }
  for (const p of Object.values(data.programs)) {
    const r = rank(p.title, p.description);
    if (r < 9) found.push({ kind: "film", p, rank: r + 0.4 });
  }
  return found.sort((a, b) => a.rank - b.rank).slice(0, 80);
}
