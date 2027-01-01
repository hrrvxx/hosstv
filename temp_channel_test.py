import json, subprocess, time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin
IDS = "binge nownetwork alientovision teleboston woxtv beachtv keywesttv myrtlebeach panamacity shalomprayer slocounty wfmztraffic".split()
C = {c["id"]: c for f in ("old_lineup.json", "lineup.json") for c in json.load(open(f))["channels"]}
def get(u):
    r = subprocess.run(["curl", "-sSL", "--compressed", "-m", "15", "-w", "\n@@%{http_code} %{url_effective}", u], capture_output=True)
    b, _, t = r.stdout.rpartition(b"\n@@")
    code, _, final = t.decode().partition(" ")
    return code, final, b, r.stderr.decode().strip()[:70]
def once(u):
    log = []
    for step in range(4):
        code, final, b, err = get(u)
        t = b[:200000].decode(errors="replace")
        if "#EXTM3U" not in t:
            return log + [f"{code} {len(b)}b {err}"], u
        log.append(f"{code} {err}".strip())
        L = [x for x in t.splitlines() if x and x[0] != "#"]
        if not L: return log + ["empty"], u
        u = urljoin(final, L[-1] if "#EXTINF" in t else L[0])
    return log, u
def go(i):
    o = []; last = None; same = []
    for k in range(4):
        l, u = once(C[i]["live_url"]); o.append(">".join(l)); same.append(u.split("?")[0].split("/")[-1][-28:])
        if k < 3: time.sleep(12)
    return f"{C[i]['number']} {C[i]['name']} | " + " | ".join(o) + f" | segs {same}"
with ThreadPoolExecutor(12) as p: rows = list(p.map(go, IDS))
for k in range(0, len(rows), 3): print("::notice::" + " @@ ".join(rows[k:k + 3]).replace("\n", " "), flush=True)
