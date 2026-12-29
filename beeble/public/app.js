import { prepare, applyListings, slotAt, slotsBetween, search, inCategory, nearFirst, categoriesFor } from "./schedule.js";

const $ = (id) => document.getElementById(id);
const video = $("video"), view = $("view"), message = $("message"), playButton = $("play");
const phone = matchMedia("(max-width: 760px)");
const now = () => Math.floor(Date.now() / 1000);
const HALF = 1800, DAY = 86400;

// ---- Kept in this browser only
const read = (key, usual) => { try { return JSON.parse(localStorage.getItem("beeble." + key)) ?? usual; } catch { return usual; } };
const write = (key, value) => { try { localStorage.setItem("beeble." + key, JSON.stringify(value)); } catch { /* private window */ } };
const kept = {
  area: read("area", "Austin, TX"), favorites: read("favorites", []), spots: read("spots", {}),
  fails: read("fails", {}), hide: read("hide", false), last: read("last", ""),
};
const save = (key) => write(key, kept[key]);
for (const [id, at] of Object.entries(kept.fails)) if (now() - at > 7 * DAY) delete kept.fails[id];

let data = null;            // channels, programs, shelves, categories
let picked = null;          // what the words beside the picture are about: { ch, slot } or { p }
let playing = null;         // { ch } or { p }, with film: the program, for either
let category = "All", shelf = 0, words = "", shift = 0;
let redraw = () => {};

// ---- Small helpers
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (k.startsWith("aria-") || k === "role") node.setAttribute(k, v);
    else node[k] = v;
  }
  node.append(...children.filter((c) => c !== "" && c != null));
  return node;
}
const button = (text, onclick, main) => el("button", { className: "button" + (main ? " main" : ""), onclick }, text);
const clock = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const day = (t) => new Date(t * 1000).toLocaleDateString([], { weekday: "long" });
function length(seconds) {
  const m = Math.max(1, Math.round(seconds / 60)), h = Math.floor(m / 60);
  return h ? `${h} hr` + (m % 60 ? ` ${m % 60} min` : "") : `${m} min`;
}
const dots = (...parts) => parts.filter(Boolean).join("  ·  ");

// ---- Playing
let hls = null, turn = 0, slowTimer = 0, loadPlayer = null;

function getPlayer() {
  return (loadPlayer ||= new Promise((resolve, reject) => {
    const s = el("script", { src: "/hls.min.js", onload: () => resolve(window.Hls), onerror: () => { loadPlayer = null; reject(new Error("player")); } });
    document.head.append(s);
  }));
}
function stop() {
  turn++;
  clearTimeout(slowTimer);
  hls?.destroy();
  hls = null;
  video.removeAttribute("src");
  video.load();
}
function say(...lines) {
  message.replaceChildren(...lines);
  message.hidden = !lines.length;
}
function start(mine) {
  video.play().catch((e) => {
    // Browsers may want a tap first. Anything else shows up as an error of its own.
    if (mine === turn && e.name === "NotAllowedError") { clearTimeout(slowTimer); say(); offer(); }
  });
}
// A big play button over the picture.
function offer() {
  const film = playing?.film ?? picked?.p;
  const name = playing ? (playing.ch?.name ?? playing.p.title) : picked?.ch?.name ?? film?.title ?? "";
  playButton.lastElementChild.textContent = name;
  playButton.style.setProperty("--still", film?.picture ? `url("${encodeURI(decodeURI(film.picture))}")` : "none");
  playButton.hidden = false;
  video.controls = false;
}

async function watch(ch) {
  stop();
  const mine = turn;
  kept.last = ch.id; save("last");
  playButton.hidden = true;
  const slot = slotAt(ch, data.programs, now());
  playing = { ch };
  pick({ ch, slot });
  if (!ch.live) return film(data.programs[slot.id], now() - slot.start);
  document.title = `${ch.name} - Beeble.tv`;
  video.poster = "";
  say(el("p", {}, "Tuning in"));
  slowTimer = setTimeout(() => mine === turn && failed(ch), 20000);
  let Hls;
  try { Hls = await getPlayer(); } catch { /* try the browser's own player */ }
  if (mine !== turn) return;
  if (Hls?.isSupported()) {
    hls = new Hls({ backBufferLength: 300, maxBufferLength: 30 });
    let mends = 0;
    hls.on(Hls.Events.ERROR, (_, e) => {
      if (mine !== turn || !e.fatal) return;
      if (e.type === Hls.ErrorTypes.MEDIA_ERROR && mends++ < 2) hls.recoverMediaError();
      else if (e.type === Hls.ErrorTypes.NETWORK_ERROR && ch.played && mends++ < 4) setTimeout(() => mine === turn && hls.startLoad(), 2000);
      else failed(ch);
    });
    hls.loadSource(ch.live_url);
    hls.attachMedia(video);
  } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
    video.src = ch.live_url;
  } else return failed(ch);
  start(mine);
}

function film(p, at) {
  const mine = turn;
  playing.film = p;
  document.title = `${p.title} - Beeble.tv`;
  playButton.hidden = true;
  say(el("p", {}, "Loading"));
  clearTimeout(slowTimer);
  slowTimer = setTimeout(() => mine === turn && say(el("p", {}, el("strong", {}, "Still loading"), "Archive.org can be slow at busy times.")), 15000);
  video.poster = p.picture;
  video.src = p.url;
  if (at > 5) video.addEventListener("loadedmetadata", () => { if (mine === turn) video.currentTime = Math.min(at, (video.duration || p.seconds) - 5); }, { once: true });
  start(mine);
}
function watchFilm(p, at) {
  stop();
  playing = { p };
  pick({ p });
  film(p, at ?? spotOf(p));
}
const spotOf = (p) => kept.spots[p.id] || 0;

function failed(ch) {
  stop();
  if (ch.live) { kept.fails[ch.id] = now(); save("fails"); }
  document.title = "Beeble.tv";
  say(
    el("p", {}, el("strong", {}, `${ch.name} won't play here`), ch.live ? "Many stations don't let web browsers play their stream. It may still work in Beeble.tv on a Roku." : "Try again in a little while."),
    el("div", {}, button("Next channel", () => step(1), true)),
  );
  redraw();
}
// Up or down a channel, in the order the guide shows them.
function step(by) {
  const list = listed();
  if (!list.length) return;
  const at = list.findIndex((c) => c.id === (playing?.ch?.id ?? kept.last));
  watch(list[at < 0 ? 0 : (at + by + list.length) % list.length]);
}

video.addEventListener("playing", () => {
  clearTimeout(slowTimer);
  say();
  playButton.hidden = true;
  video.controls = true;
  const ch = playing?.ch;
  if (ch) {
    ch.played = true;
    if (kept.fails[ch.id]) { delete kept.fails[ch.id]; save("fails"); redraw(); }
  }
});
video.addEventListener("error", () => {
  if (!playing || !video.getAttribute("src") || hls) return;
  if (playing.ch) return failed(playing.ch);
  clearTimeout(slowTimer);
  say(el("p", {}, el("strong", {}, "This one won't load"), "Archive.org may be busy. Try again in a little while."), button("Try again", () => watchFilm(playing.p), true));
});
video.addEventListener("ended", () => {
  if (playing?.ch && !playing.ch.live) watch(playing.ch);
  else if (playing?.p) { delete kept.spots[playing.p.id]; save("spots"); describe(); }
});
let noted = 0;
video.addEventListener("timeupdate", () => {
  if (!playing?.p || video.paused || Math.abs(video.currentTime - noted) < 5) return;
  noted = video.currentTime;
  if (noted > 30 && noted < video.duration - 60) kept.spots[playing.p.id] = Math.floor(noted);
  else delete kept.spots[playing.p.id];
  save("spots");
});
playButton.addEventListener("click", () => {
  if (playing && (hls || video.getAttribute("src"))) { playButton.hidden = true; say(el("p", {}, "Loading")); start(turn); }
  else if (picked?.ch) watch(picked.ch);
  else if (picked?.p) watchFilm(picked.p);
});

// ---- The words beside the picture
function pick(what) {
  picked = what;
  describe();
  if (!playing) offer();
  redraw();
}
function describe() {
  if (!picked) return;
  const { ch, slot } = picked, actions = [];
  let p = picked.p, kicker, title, meta, text;
  if (ch) {
    const t = now();
    if (slot.id) p = data.programs[slot.id];
    kicker = dots(`${ch.number}  ${ch.name}`, slot.start > t ? (slot.start > t + DAY / 2 ? day(slot.start) : "Later") : "");
    title = slot.title;
    meta = dots(slot.live && !slot.listed ? (ch.area || ch.category) : `${clock(slot.start)} to ${clock(slot.finish)}`, slot.episode, p?.year, p && length(p.seconds));
    text = p?.description || ch.about || ch.tagline || "";
    if (playing?.ch !== ch) actions.push(button(slot.start > t ? `Watch ${ch.name} now` : "Watch", () => watch(ch), true));
    if (p && (slot.start > t || t - slot.start > 60)) actions.push(button(slot.start > t ? "Play this now" : "From the beginning", () => watchFilm(p, 0)));
    const has = kept.favorites.includes(ch.id);
    actions.push(button(has ? "★ In Favorites" : "☆ Add to Favorites", () => favorite(ch)));
    if (playing?.ch === ch) actions.push(button("Channel −", () => step(-1)), button("Channel +", () => step(1)));
  } else {
    kicker = "Archive.org";
    title = p.title;
    meta = dots(p.year, length(p.seconds));
    text = p.description || "";
    const spot = spotOf(p);
    if (playing?.p !== p) actions.push(button(spot ? `Resume at ${length(spot)}` : "Play", () => watchFilm(p), true));
    if (spot || playing?.p === p) actions.push(button("From the beginning", () => watchFilm(p, 0)));
  }
  $("kicker").textContent = kicker;
  $("title").textContent = title;
  $("meta").textContent = meta;
  $("text").textContent = text;
  $("actions").replaceChildren(...actions);
}
function favorite(ch) {
  const at = kept.favorites.indexOf(ch.id);
  if (at < 0) kept.favorites.push(ch.id); else kept.favorites.splice(at, 1);
  save("favorites");
  describe();
  redraw();
}

// ---- The guide
const section = () => { const s = location.hash.slice(1); return ["favorites", "archive", "search", "settings"].includes(s) ? s : "guide"; };
function listed() {
  let list = section() === "favorites" ? data.channels.filter((c) => kept.favorites.includes(c.id)) : nearFirst(data.channels, kept.area);
  if (section() !== "favorites" && category !== "All") list = list.filter((c) => inCategory(c, category, kept.area));
  if (kept.hide) list = list.filter((c) => !kept.fails[c.id] || c === playing?.ch);
  return list;
}

function guideView() {
  const favorites = section() === "favorites";
  if (favorites && !kept.favorites.length) {
    redraw = () => { if (kept.favorites.length) show(); };
    return [el("p", { className: "note" }, "No favorites yet. Pick a channel in the guide, then choose Add to Favorites.")];
  }
  const names = ["All", ...categoriesFor(data.categories, data.channels, kept.area)];
  if (!names.includes(category)) category = "All";
  const chips = el("div", { className: "chips", role: "group", "aria-label": "Categories" }, ...names.map((n) =>
    el("button", { "aria-pressed": n === category, onclick: () => { category = n; show(); view.querySelector(".chips [aria-pressed=true]")?.focus(); } }, n)));

  const back = el("button", { "aria-label": "Earlier", onclick: () => move(-1) }, "‹");
  const ahead = el("button", { "aria-label": "Later", onclick: () => move(1) }, "›");
  const nowButton = el("button", { className: "now", onclick: () => { shift = 0; draw(true); } }, "Now");
  const marks = el("div", { className: "marks" });
  const body = el("div"), rows = el("div", { className: "rows" }, body);
  const drawn = new Map();
  let list = listed(), from = 0, span = 0;

  function move(by) { shift = Math.max(0, Math.min(44, shift + by * (phone.matches ? 2 : 3))); draw(true); }
  function draw(fresh) {
    if (fresh) {
      const high = phone.matches ? 52 : 50, t = now();
      list = listed();
      span = phone.matches ? 3600 : 2 * 3600;
      from = Math.floor(t / HALF) * HALF + shift * HALF;
      body.style.height = list.length * high + "px";
      marks.replaceChildren(...Array.from({ length: span / HALF }, (_, i) =>
        el("span", { style: `left:${(i * HALF * 100) / span}%` }, clock(from + i * HALF))));
      if (!shift) marks.append(el("i", { style: `left:${((t - from) * 100) / span}%` }));
      back.disabled = nowButton.disabled = !shift;
      ahead.disabled = shift >= 44;
      drawn.forEach((r) => r.remove());
      drawn.clear();
    }
    const high = phone.matches ? 52 : 50;
    const first = Math.max(0, Math.floor(rows.scrollTop / high) - 4);
    const last = Math.min(list.length, Math.ceil((rows.scrollTop + (rows.clientHeight || 600)) / high) + 4);
    for (const [n, r] of drawn) if ((n < first || n >= last) && !r.contains(document.activeElement)) { r.remove(); drawn.delete(n); }
    for (let n = first; n < last; n++) if (!drawn.has(n)) { const r = row(list[n], n * high); drawn.set(n, r); body.append(r); }
  }
  function row(ch, top) {
    const t = now(), end = from + span;
    const slots = slotsBetween(ch, data.programs, Math.max(from, shift ? from : 0), end).filter((s) => s.start < end && s.finish > from).map((s) => {
      const left = Math.max(0, s.start - from), right = Math.min(span, s.finish - from);
      return el("button", {
        className: s.start <= t && s.finish > t ? "now" : "", title: s.title,
        style: `left:${(left * 100) / span}%;width:${((right - left) * 100) / span}%`,
        onclick: () => (s.start > now() ? pick({ ch, slot: s }) : watch(ch)),
      }, s.title);
    });
    return el("div", { className: "row" + (playing?.ch === ch ? " tuned" : "") + (kept.fails[ch.id] ? " failed" : ""), style: `top:${top}px` },
      el("button", { onclick: () => watch(ch), title: kept.fails[ch.id] ? "Didn't play in this browser" : ch.tagline || "" },
        el("b", {}, String(ch.number)), el("span", {}, ch.name), kept.favorites.includes(ch.id) ? el("em", { "aria-label": "Favorite" }, "★") : ""),
      el("div", { className: "slots" }, ...slots));
  }
  rows.addEventListener("scroll", () => draw(false), { passive: true });
  // Arrow keys move around the grid.
  rows.addEventListener("keydown", (e) => {
    const here = e.target.closest(".row");
    if (!here || !e.key.startsWith("Arrow")) return;
    e.preventDefault();
    const buttons = [...here.querySelectorAll("button")], at = buttons.indexOf(e.target);
    if (e.key === "ArrowLeft") buttons[at - 1]?.focus();
    else if (e.key === "ArrowRight") buttons[at + 1]?.focus();
    else {
      const n = [...drawn].find(([, r]) => r === here)[0] + (e.key === "ArrowDown" ? 1 : -1);
      const next = drawn.get(n);
      if (!next) return;
      const spot = e.target.getBoundingClientRect().left + 4;
      const to = [...next.querySelectorAll("button")];
      (at === 0 ? to[0] : to.slice(1).findLast((b) => b.getBoundingClientRect().left <= spot) || to[1]).focus({ preventScroll: true });
      next.scrollIntoView({ block: "nearest" });
    }
  });
  redraw = () => {
    const focus = document.activeElement?.closest?.(".row") && [...drawn].find(([, r]) => r.contains(document.activeElement))?.[0];
    const at = focus == null ? 0 : [...drawn.get(focus).querySelectorAll("button")].indexOf(document.activeElement);
    draw(true);
    if (focus != null) drawn.get(focus)?.querySelectorAll("button")[at]?.focus({ preventScroll: true });
  };
  requestAnimationFrame(() => {
    draw(true);
    // Open at the channel that's on.
    const at = list.findIndex((c) => c.id === (playing?.ch?.id ?? kept.last));
    if (at > 3) rows.scrollTop = (at - 1) * (phone.matches ? 52 : 50);
  });
  return [favorites ? "" : chips, el("div", { className: "times" }, el("div", { className: "move" }, back, ahead, nowButton), marks), rows];
}

// ---- Archive.org
function archiveView() {
  redraw = () => {};
  const s = data.shelves[shelf];
  const kinds = el("div", { className: "kinds", role: "group", "aria-label": "Categories" }, ...data.shelves.map((k, n) =>
    el("button", { "aria-pressed": n === shelf, onclick: () => {
      shelf = n;
      const over = kinds.scrollTop, along = kinds.scrollLeft;
      show();
      const fresh = view.querySelector(".kinds");
      fresh.scrollTop = over; fresh.scrollLeft = along;
      fresh.children[n].focus({ preventScroll: true });
    } }, k.title)));
  const films = el("div", { className: "grid" }, ...s.programs.map((id) => {
    const p = data.programs[id];
    return el("button", { className: "film", onclick: () => watchFilm(p) },
      el("img", { loading: "lazy", alt: "", src: p.picture, onerror: (e) => { e.target.style.visibility = "hidden"; } }),
      el("strong", {}, p.title), el("small", {}, dots(p.year, length(p.seconds))));
  }));
  return [el("div", { className: "shelf" }, kinds, el("div", { className: "films" }, el("p", {}, dots(s.about, `${s.programs.length} titles`)), films))];
}

// ---- Search
function searchView() {
  redraw = () => {};
  const results = el("div", { className: "results" });
  const input = el("input", { type: "search", value: words, placeholder: "Channel, show, film, city or actor", "aria-label": "Search", autocomplete: "off", oninput: () => { words = input.value; find(); } });
  function find() {
    const t = now(), found = search(data, words, t);
    if (!found.length) return results.replaceChildren(el("p", { className: "note" }, words.trim() ? `Nothing found for "${words.trim()}".` : "Type a few letters to find a channel, show or film."));
    results.replaceChildren(...found.map(({ kind, ch, show: s, p }) => {
      if (kind === "channel") return el("button", { onclick: () => watch(ch) }, el("span", {}, `Channel ${ch.number}`), el("strong", {}, dots(ch.name, ch.tagline)), el("small", {}, ch.area));
      if (kind === "show") return el("button", { onclick: () => (s.start > now() ? pick({ ch, slot: { live: true, listed: true, ...s } }) : watch(ch)) },
        el("span", {}, s.start <= t ? "On now" : clock(s.start)), el("strong", {}, dots(s.title, s.episode)), el("small", {}, ch.name));
      return el("button", { onclick: () => watchFilm(p) }, el("span", {}, "Archive.org"), el("strong", {}, p.title), el("small", {}, dots(p.year, length(p.seconds))));
    }));
  }
  find();
  if (!phone.matches) requestAnimationFrame(() => input.focus());
  return [el("div", { className: "find" }, input), results];
}

// ---- Settings
function settingsView() {
  redraw = () => {};
  const areas = [...new Set(data.channels.map((c) => c.area).filter(Boolean))].sort((a, b) => a.slice(-2).localeCompare(b.slice(-2)) || a.localeCompare(b));
  const select = el("select", { id: "area", onchange: () => { kept.area = select.value; save("area"); } },
    el("option", { value: "all" }, "Everywhere"), ...areas.map((a) => el("option", { value: a }, a)));
  select.value = areas.includes(kept.area) ? kept.area : "all";
  const hide = el("input", { type: "checkbox", checked: kept.hide, onchange: () => { kept.hide = hide.checked; save("hide"); } });
  return [el("div", { className: "settings" },
    el("section", {}, el("h2", {}, el("label", { htmlFor: "area" }, "Local news area")), el("p", {}, "These stations come first in the guide, and fill the Local news category."), select),
    el("section", {}, el("h2", {}, "Channels that won't play here"), el("p", {}, "Many stations don't let web browsers play their stream. Ones that fail are crossed out for a week."), el("label", { className: "check" }, hide, "Leave them out of the guide")),
    el("section", {}, el("h2", {}, "On your TV"), el("p", {}, "The Roku app plays more of the channels, records shows, and plays files from a USB drive or network drive. Favorites and settings here are saved in this browser only.")))];
}

// ---- Putting it together
const views = { guide: guideView, favorites: guideView, archive: archiveView, search: searchView, settings: settingsView };
function show() {
  if (!data) return;
  const s = section();
  for (const a of $("tabs").children) if (a.hash === "#" + s) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  view.replaceChildren(...views[s]());
}
addEventListener("hashchange", () => { shift = 0; show(); });
phone.addEventListener("change", show);
addEventListener("resize", () => redraw());

// While full screen, up and down change the channel, as on the Roku.
addEventListener("keydown", (e) => {
  if (e.key === "f" && !e.target.closest("input, select") && !e.ctrlKey && !e.metaKey && playing) document.fullscreenElement ? document.exitFullscreen() : video.requestFullscreen?.();
  if (document.fullscreenElement && playing?.ch && (e.key === "ArrowUp" || e.key === "ArrowDown")) { e.preventDefault(); step(e.key === "ArrowDown" ? 1 : -1); }
}, true);

let minute = 0;
setInterval(() => {
  const t = now();
  $("clock").textContent = clock(t);
  const m = Math.floor(t / 60);
  if (!data || m === minute) return;
  minute = m;
  // The next show has started on the channel being watched.
  if (playing?.ch && picked?.ch === playing.ch && picked.slot.finish <= t) { picked = { ch: playing.ch, slot: slotAt(playing.ch, data.programs, t) }; describe(); }
  if (!document.hidden) redraw();
}, 1000);
$("clock").textContent = clock(now());

const get = (path) => fetch(path).then((r) => { if (!r.ok) throw new Error(path + " " + r.status); return r.json(); });
async function listings() {
  try { applyListings(data.channels, await get("/guide.json")); describe(); redraw(); } catch { /* the guide still works, with channel names */ }
}
async function open() {
  try { data = prepare(await get("/lineup.json")); } catch {
    view.replaceChildren(el("p", { className: "note" }, "Couldn't get the channels. Check your connection. ", el("br"), button("Try again", open)));
    return;
  }
  const ch = data.channels.find((c) => c.id === kept.last) || nearFirst(data.channels, kept.area)[0];
  show();
  await listings();
  if (!picked) pick({ ch, slot: slotAt(ch, data.programs, now()) });
  setInterval(listings, 30 * 60000);
}
open();
