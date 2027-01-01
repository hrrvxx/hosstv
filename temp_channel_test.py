import json, subprocess, time
from concurrent.futures import ThreadPoolExecutor
IDS = "binge nownetwork alientovision teleboston woxtv beachtv keywesttv myrtlebeach panamacity shalomprayer slocounty nowmedia nowmediaes".split()
C = {c["id"]: c for c in json.load(open("lineup.json"))["channels"]}
def once(u):
    code = subprocess.run(["curl", "-sSL", "-m", "15", "-o", "/dev/null", "-w", "%{http_code}", u], capture_output=True, text=True)
    r = subprocess.run(["timeout", "45", "ffmpeg", "-hide_banner", "-nostats", "-rw_timeout", "15000000", "-i", u, "-t", "12", "-an",
        "-vf", "freezedetect=n=0.001:d=8,blackdetect=d=8", "-f", "null", "-"], capture_output=True, text=True)
    e = r.stderr
    v = [l.strip()[:110] for l in e.split("\n") if "Video:" in l and "wrapped" not in l][:1]
    frames = [l for l in e.split("\n") if "frame=" in l][-1:]
    bad = [l.strip()[-110:] for l in e.split("\n") if "rror" in l or "denied" in l or "Not Found" in l][:2]
    return f"http={code.stdout} {code.stderr.strip()[:80]} plays={r.returncode == 0 and bool(frames)} frozen={'freeze_start' in e} black={'black_start' in e} {v} {frames} {bad if r.returncode else ''}"
def go(i):
    if i not in C: return i + " NOT IN LIST"
    o = []
    for k in range(2):
        o.append(once(C[i]["live_url"]))
        if k == 0: time.sleep(25)
    return f"{C[i]['number']} {C[i]['name']} || " + " || ".join(o)
with ThreadPoolExecutor(13) as p:
    for r in p.map(go, IDS):
        print("::notice::" + r.replace("\n", " "), flush=True)
