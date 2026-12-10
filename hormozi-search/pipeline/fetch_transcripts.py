"""Download timestamped YouTube transcripts for every video in manifest.json.

Usage:  py fetch_transcripts.py [--data DIR] [--sleep 1.5]

Reads   DATA/manifest.json  (list of {id, title, ...})
Writes  DATA/transcripts/<id>.json  ([[start_seconds, text], ...])
Videos that already have a file are skipped, so the script can be re-run any time.
Videos without captions are recorded in DATA/transcripts/_missing.json.
"""
import argparse
import json
import os
import random
import sys
import time

from youtube_transcript_api import YouTubeTranscriptApi
from youtube_transcript_api._errors import (
    NoTranscriptFound,
    TranscriptsDisabled,
    VideoUnavailable,
)

DEFAULT_DATA = os.environ.get("HORMOZI_DATA", r"C:\Users\Yong\hormozi-search-data")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=DEFAULT_DATA)
    ap.add_argument("--sleep", type=float, default=1.5)
    ap.add_argument("--patient", action="store_true",
                    help="when YouTube blocks us, wait 20 minutes and keep going instead of stopping")
    ap.add_argument("--embed-every", type=int, default=0,
                    help="run embed_upload.py after this many new transcripts (0 = never)")
    args = ap.parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    new_since_embed = 0

    def run_embed():
        import subprocess
        print("-- embedding new transcripts", flush=True)
        subprocess.run([sys.executable, os.path.join(here, "embed_upload.py"), "--data", args.data])

    manifest = json.load(open(os.path.join(args.data, "manifest.json"), encoding="utf-8"))
    out_dir = os.path.join(args.data, "transcripts")
    os.makedirs(out_dir, exist_ok=True)
    missing_path = os.path.join(out_dir, "_missing.json")
    missing = json.load(open(missing_path, encoding="utf-8")) if os.path.exists(missing_path) else {}

    api = YouTubeTranscriptApi()
    todo = [v for v in manifest
            if not os.path.exists(os.path.join(out_dir, v["id"] + ".json")) and v["id"] not in missing]
    print(f"{len(manifest)} videos, {len(todo)} to fetch", flush=True)

    consecutive_errors = 0
    i = 0
    while i < len(todo):
        v = todo[i]
        vid = v["id"]
        try:
            t = api.fetch(vid, languages=["en", "en-US", "en-GB"])
            rows = [[round(s.start, 1), s.text.replace("\n", " ")] for s in t.snippets]
            with open(os.path.join(out_dir, vid + ".json"), "w", encoding="utf-8") as f:
                json.dump(rows, f, ensure_ascii=False)
            consecutive_errors = 0
            new_since_embed += 1
            print(f"[{i + 1}/{len(todo)}] ok {vid} ({len(rows)} lines)", flush=True)
            if args.embed_every and new_since_embed >= args.embed_every:
                run_embed()
                new_since_embed = 0
        except (NoTranscriptFound, TranscriptsDisabled, VideoUnavailable) as e:
            missing[vid] = type(e).__name__
            json.dump(missing, open(missing_path, "w", encoding="utf-8"), indent=1)
            print(f"[{i + 1}/{len(todo)}] none {vid}: {type(e).__name__}", flush=True)
        except Exception as e:  # rate limit / network
            consecutive_errors += 1
            print(f"[{i + 1}/{len(todo)}] ERROR {vid}: {type(e).__name__}: {str(e)[:120]}", flush=True)
            if consecutive_errors >= 3:
                if not args.patient:
                    print("Too many errors in a row (probably rate-limited). Stopping; re-run later.", flush=True)
                    break
                if new_since_embed and args.embed_every:
                    run_embed()
                    new_since_embed = 0
                print(time.strftime("%H:%M"), "blocked by YouTube, waiting 20 minutes", flush=True)
                time.sleep(20 * 60)
                consecutive_errors = 0
            else:
                time.sleep(30 * consecutive_errors)
            continue  # retry the same video
        i += 1
        time.sleep(args.sleep + random.random() * args.sleep)
    if args.embed_every and new_since_embed:
        run_embed()
    print("done", flush=True)


if __name__ == "__main__":
    main()
