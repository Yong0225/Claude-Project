"""Build DATA/manifest.json from the video lists produced by yt-dlp.

Each list file is lines of  id|duration|upload_date|title  (yt-dlp --print output).
LISTS maps a list file to the source label shown in the search page.
Guest appearances come from guests.txt with the extra channel field:
    id|duration|upload_date|channel|title

Run after refreshing the lists:
  yt-dlp --flat-playlist --extractor-args youtubetab:approximate_date \
         --print "%(id)s|%(duration)s|%(upload_date)s|%(title)s" <channel tab url> > main_videos.txt
"""
import json
import os

DATA = os.environ.get("HORMOZI_DATA", r"C:\Users\Yong\hormozi-search-data")

LISTS = [
    ("main_videos.txt", "youtube", "Alex Hormozi"),
    ("main_streams.txt", "live", "Alex Hormozi"),
    ("thegame_pl.txt", "podcast", "The Game w/ Alex Hormozi"),
]


def parse_date(s):
    s = (s or "").strip()
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 and s.isdigit() else None


def main():
    seen = {}
    for fname, kind, channel in LISTS:
        path = os.path.join(DATA, fname)
        if not os.path.exists(path):
            continue
        for line in open(path, encoding="utf-8", errors="replace"):
            parts = line.rstrip("\n").split("|", 3)
            if len(parts) < 4 or parts[0] in seen:
                continue
            vid, dur, date, title = parts
            seen[vid] = {
                "id": vid, "title": title.strip(), "channel": channel, "kind": kind,
                "duration": int(float(dur)) if dur not in ("NA", "") else None,
                "date": parse_date(date),
            }
    gpath = os.path.join(DATA, "guests.txt")
    if os.path.exists(gpath):
        for line in open(gpath, encoding="utf-8", errors="replace"):
            parts = line.rstrip("\n").split("|", 4)
            if len(parts) < 5 or parts[0] in seen or line.startswith("#"):
                continue
            vid, dur, date, channel, title = parts
            seen[vid] = {
                "id": vid, "title": title.strip(), "channel": channel.strip(), "kind": "guest",
                "duration": int(float(dur)) if dur not in ("NA", "") else None,
                "date": parse_date(date),
            }
    # Audio-only The Game episodes picked by podcast_transcribe.py select.
    ppath = os.path.join(DATA, "podcast", "selected.json")
    if os.path.exists(ppath):
        for e in json.load(open(ppath, encoding="utf-8")):
            seen.setdefault(e["id"], {
                "id": e["id"], "title": e["title"], "channel": "The Game w/ Alex Hormozi",
                "kind": "podcast", "duration": e["duration"], "date": e["date"],
                "audio_url": e["audio_url"],
            })
    manifest = list(seen.values())
    json.dump(manifest, open(os.path.join(DATA, "manifest.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=0)
    by_kind = {}
    for v in manifest:
        by_kind[v["kind"]] = by_kind.get(v["kind"], 0) + 1
    print(len(manifest), "videos", by_kind)


if __name__ == "__main__":
    main()
