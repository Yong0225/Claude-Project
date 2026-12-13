"""Transcribe The Game podcast episodes that are not already on YouTube, on this PC's GPU.

    py podcast_transcribe.py select        # read the RSS feed, drop episodes already in the
                                           # YouTube manifest, write DATA/podcast/selected.json
    py build_manifest.py                   # adds the selected episodes (kind "podcast")
    py podcast_transcribe.py run [--embed-every 10]

`run` goes newest first, downloads two episodes ahead, transcribes with faster-whisper
(large-v3-turbo on CUDA), writes DATA/transcripts/<id>.json in the usual [[start, text], ...]
format, deletes the audio and runs embed_upload.py every N episodes. Re-running skips
episodes that already have a transcript.

Needs: pip install faster-whisper "av<16" nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
"""
import argparse
import glob
import hashlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET

DEFAULT_DATA = os.environ.get("HORMOZI_DATA", r"C:\Users\Yong\hormozi-search-data")
FEED = "https://rss2.flightcast.com/zz5nwp81tktx53wb8fw6qq7j.xml"
UA = "Mozilla/5.0 (compatible; podcast client)"
ITUNES = {"itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd"}


def fetch(url, path=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=300) as r:
        if path is None:
            return r.read()
        with open(path + ".part", "wb") as f:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
    os.replace(path + ".part", path)


def words(s):
    s = re.sub(r"\|\s*ep\s*\d+", "", (s or "").lower())
    return set(re.sub(r"[^a-z0-9 ]", "", s).split())


def seconds(s):
    v = 0
    for x in (s or "0").split(":"):
        v = v * 60 + int(float(x or 0))
    return v


def select(data):
    pdir = os.path.join(data, "podcast")
    os.makedirs(pdir, exist_ok=True)
    root = ET.fromstring(fetch(FEED))
    eps = []
    for it in root.iter("item"):
        enc = it.find("enclosure")
        if enc is None:
            continue
        guid = it.findtext("guid") or enc.get("url")
        pub = time.strptime(it.findtext("pubDate")[5:16], "%d %b %Y")
        eps.append({
            "id": "tg-" + hashlib.sha1(guid.encode()).hexdigest()[:10],
            "title": (it.findtext("title") or "").strip(),
            "date": time.strftime("%Y-%m-%d", pub),
            "duration": seconds(it.findtext("itunes:duration", namespaces=ITUNES)),
            "audio_url": enc.get("url"),
        })
    yt = [(words(v["title"]), v.get("duration") or 0)
          for v in json.load(open(os.path.join(data, "manifest.json"), encoding="utf-8"))
          if v["kind"] != "podcast"]
    keep = []
    for e in eps:
        a = words(e["title"])
        dup = False
        for b, d in yt:
            if not a or not b:
                continue
            j = len(a & b) / len(a | b)
            close = abs(d - e["duration"]) <= 0.08 * max(e["duration"], 1)
            if j >= 0.75 or (j >= 0.45 and close):
                dup = True
                break
        if not dup and e["duration"] >= 120:
            keep.append(e)
    json.dump(keep, open(os.path.join(pdir, "selected.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=0)
    hours = sum(e["duration"] for e in keep) / 3600
    print(f"{len(eps)} episodes in feed, {len(keep)} not on YouTube ({hours:.0f} h)")


def shingles(lines, n=6):
    w = re.sub(r"[^a-z0-9 ]", " ", " ".join(t for _, t in lines).lower()).split()
    return {hash(" ".join(w[i:i + n])) for i in range(max(len(w) - n, 0))}  # ints: less memory


def youtube_index(tdir):
    """6-word shingles of every non-podcast transcript, to spot re-uploaded YouTube audio."""
    idx = {}
    for f in glob.glob(os.path.join(tdir, "*.json")):
        vid = os.path.basename(f)[:-5]
        if vid.startswith(("tg-", "_")):
            continue
        idx[vid] = shingles(json.load(open(f, encoding="utf-8")))
    return idx


def best_overlap(lines, idx):
    """Share of this transcript's shingles found in the closest YouTube transcript."""
    p = shingles(lines)
    if not p:
        return 0.0, None
    return max(((len(p & s) / len(p), vid) for vid, s in idx.items()), default=(0.0, None))


# Most recent episodes are the audio of a YouTube video under another title
# (e.g. Ep 1020 "Your Worst Employee..." = "15 Brutal Business Lessons"). A sample of
# a few minutes sharing this much text with a YouTube transcript is the same recording.
DUP_SHARE = 0.35


def load_model(name):
    base = os.path.join(sys.prefix, "Lib", "site-packages", "nvidia")
    for d in glob.glob(os.path.join(base, "*", "bin")):
        os.add_dll_directory(d)
        os.environ["PATH"] = d + os.pathsep + os.environ["PATH"]
    from faster_whisper import WhisperModel
    return WhisperModel(name, device="cuda", compute_type="int8_float16")


def run(data, model_name, embed_every):
    pdir = os.path.join(data, "podcast")
    adir = os.path.join(pdir, "audio")
    tdir = os.path.join(data, "transcripts")
    os.makedirs(adir, exist_ok=True)
    eps = json.load(open(os.path.join(pdir, "selected.json"), encoding="utf-8"))
    dup_path = os.path.join(pdir, "dups.json")
    dups = json.load(open(dup_path, encoding="utf-8")) if os.path.exists(dup_path) else {}
    todo = [e for e in sorted(eps, key=lambda e: e["date"], reverse=True)
            if not os.path.exists(os.path.join(tdir, e["id"] + ".json")) and e["id"] not in dups]
    yt = youtube_index(tdir)

    def mark_dup(e, share, vid):
        dups[e["id"]] = {"youtube": vid, "share": round(share, 2), "title": e["title"]}
        json.dump(dups, open(dup_path, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    total_h = sum(e["duration"] for e in todo) / 3600
    print(f"{len(todo)} episodes to transcribe ({total_h:.0f} h of audio)", flush=True)

    ready = queue.Queue(maxsize=2)

    def downloader():
        for e in todo:
            path = os.path.join(adir, e["id"] + ".mp3")
            for attempt in range(4):
                try:
                    if not os.path.exists(path):
                        fetch(e["audio_url"], path)
                    break
                except Exception as ex:
                    print(f"   download failed {e['id']}: {ex}", flush=True)
                    time.sleep(20 * (attempt + 1))
            ready.put((e, path if os.path.exists(path) else None))
        ready.put((None, None))

    threading.Thread(target=downloader, daemon=True).start()
    model = load_model(model_name)
    here = os.path.dirname(os.path.abspath(__file__))
    embedding = threading.Event()

    def embed_now():
        if embedding.is_set():
            return
        embedding.set()

        def go():
            try:
                subprocess.run([sys.executable, os.path.join(here, "embed_upload.py"), "--data", data])
            finally:
                embedding.clear()
        threading.Thread(target=go, daemon=True).start()

    done = 0
    t_start = time.time()
    audio_done = 0
    while True:
        e, path = ready.get()
        if e is None:
            break
        if not path:
            continue
        t = time.time()
        try:
            # Quick probe: 3 minutes from the middle of the episode.
            mid = max(e["duration"] / 2 - 90, 0)
            segs, _ = model.transcribe(path, language="en", beam_size=1,
                                       clip_timestamps=[mid, mid + 180])
            share, vid = best_overlap([[s.start, s.text] for s in segs], yt)
            if share >= DUP_SHARE:
                mark_dup(e, share, vid)
                os.remove(path)
                print(f"{time.strftime('%H:%M')} dup  {e['date']} {e['title'][:55]} = {vid} ({share:.2f})",
                      flush=True)
                continue
            segs, info = model.transcribe(path, language="en", beam_size=1, vad_filter=True)
            lines = [[round(s.start, 1), s.text.strip()] for s in segs if s.text.strip()]
        except Exception as ex:
            print(f"   transcribe failed {e['id']}: {ex}", flush=True)
            continue
        share, vid = best_overlap(lines, yt)
        if share >= DUP_SHARE:
            mark_dup(e, share, vid)
            os.remove(path)
            print(f"{time.strftime('%H:%M')} dup* {e['date']} {e['title'][:55]} = {vid} ({share:.2f})", flush=True)
            continue
        if lines:
            with open(os.path.join(tdir, e["id"] + ".json"), "w", encoding="utf-8") as f:
                json.dump(lines, f, ensure_ascii=False)
        os.remove(path)
        done += 1
        audio_done += e["duration"]
        speed = audio_done / max(time.time() - t_start, 1)
        left_h = (total_h * 3600 - audio_done) / max(speed, 0.1) / 3600
        print(f"{time.strftime('%H:%M')} [{done}/{len(todo)}] {e['date']} {e['title'][:55]} "
              f"({e['duration'] // 60} min in {time.time() - t:.0f}s, ~{left_h:.1f} h left)", flush=True)
        if embed_every and done % embed_every == 0:
            embed_now()
    while embedding.is_set():
        time.sleep(5)
    subprocess.run([sys.executable, os.path.join(here, "embed_upload.py"), "--data", data])
    print("ALL DONE", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["select", "run"])
    ap.add_argument("--data", default=DEFAULT_DATA)
    ap.add_argument("--model", default="large-v3-turbo")
    ap.add_argument("--embed-every", type=int, default=10)
    args = ap.parse_args()
    if args.step == "select":
        select(args.data)
    else:
        run(args.data, args.model, args.embed_every)


if __name__ == "__main__":
    main()
