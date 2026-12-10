"""Chunk transcripts, embed them with Gemini, and upload to Supabase.

Usage:  py embed_upload.py [--data DIR] [--redo]

Needs:
  GEMINI_API_KEY   in the repo's .env (or the environment)
  DATA/.ingest_token   the private upload token (its sha256 is in hormozi_config)
Videos that already have chunks in Supabase are skipped unless --redo.
"""
import argparse
import json
import math
import os
import sys
import time

import requests

DEFAULT_DATA = os.environ.get("HORMOZI_DATA", r"C:\Users\Yong\hormozi-search-data")
FUNCTIONS = "https://rlaeklherxdfrlbduqde.supabase.co/functions/v1"
EMBED_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:batchEmbedContents"
CHUNK_SECONDS = 50     # a chunk closes once it spans this many seconds...
CHUNK_WORDS = 170      # ...or holds this many words
DIM = 768


def gemini_key():
    if os.environ.get("GEMINI_API_KEY"):
        return os.environ["GEMINI_API_KEY"]
    here = os.path.dirname(os.path.abspath(__file__))
    for p in [os.path.join(here, "..", "..", ".env"),
              r"C:\Users\Yong\OneDrive\Desktop\Claude Project\.env"]:
        if os.path.exists(p):
            for line in open(p, encoding="utf-8"):
                if line.startswith("GEMINI_API_KEY="):
                    return line.split("=", 1)[1].strip()
    sys.exit("GEMINI_API_KEY not found")


def make_chunks(lines):
    """lines: [[start_seconds, text], ...] -> [(start, end, text), ...]"""
    chunks, cur, cur_start, words = [], [], None, 0
    for i, (start, text) in enumerate(lines):
        text = " ".join(str(text).split())
        if not text or text.startswith("[") and text.endswith("]"):
            continue
        if cur_start is None:
            cur_start = start
        cur.append(text)
        words += len(text.split())
        nxt = lines[i + 1][0] if i + 1 < len(lines) else start + 5
        if nxt - cur_start >= CHUNK_SECONDS or words >= CHUNK_WORDS:
            chunks.append((int(cur_start), int(nxt), " ".join(cur)))
            # keep the last line as overlap so ideas split across chunks still match
            cur, cur_start, words = [text], start, len(text.split())
    if cur and (not chunks or len(cur) > 1):
        chunks.append((int(cur_start), int(cur_start + 5), " ".join(cur)))
    return chunks


def embed(texts, title, key):
    body = {"requests": [{
        "model": "models/gemini-embedding-001",
        "content": {"parts": [{"text": t}]},
        "taskType": "RETRIEVAL_DOCUMENT",
        "title": title[:200],
        "outputDimensionality": DIM,
    } for t in texts]}
    for attempt in range(8):
        try:
            r = requests.post(EMBED_URL, json=body, headers={"x-goog-api-key": key}, timeout=120)
        except requests.RequestException as e:
            print(f"   gemini network error ({type(e).__name__}), retrying", flush=True)
            time.sleep(15 * (attempt + 1))
            continue
        if r.status_code == 200:
            out = []
            for e in r.json()["embeddings"]:
                v = e["values"]
                n = math.sqrt(sum(x * x for x in v)) or 1.0
                out.append([round(x / n, 5) for x in v])
            return out
        if r.status_code in (429, 500, 503):
            wait = 20 * (attempt + 1)
            print(f"   gemini {r.status_code}, waiting {wait}s", flush=True)
            time.sleep(wait)
            continue
        sys.exit(f"gemini error {r.status_code}: {r.text[:300]}")
    sys.exit("gemini kept failing")


def ingest(payload, token):
    for attempt in range(5):
        try:
            r = requests.post(f"{FUNCTIONS}/hormozi-ingest", json=payload,
                              headers={"x-ingest-token": token}, timeout=180)
        except requests.RequestException as e:
            print(f"   ingest network error ({type(e).__name__}), retrying", flush=True)
            time.sleep(15 * (attempt + 1))
            continue
        if r.status_code == 200:
            return r.json()
        print(f"   ingest {r.status_code}: {r.text[:200]}", flush=True)
        time.sleep(10 * (attempt + 1))
    sys.exit("ingest kept failing")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=DEFAULT_DATA)
    ap.add_argument("--redo", action="store_true")
    args = ap.parse_args()

    key = gemini_key()
    token = open(os.path.join(args.data, ".ingest_token"), encoding="utf-8").read().strip()
    manifest = {v["id"]: v for v in json.load(open(os.path.join(args.data, "manifest.json"), encoding="utf-8"))}
    tdir = os.path.join(args.data, "transcripts")
    in_db = set(ingest({"list_videos": True}, token)["ids"])
    done = set() if args.redo else in_db

    # Keep titles/dates of uploaded videos in step with the manifest.
    rows = [{"id": vid, "title": v["title"], "channel": v.get("channel"), "kind": v["kind"],
             "duration": v.get("duration"), "published": v.get("date"), "audio_url": v.get("audio_url")}
            for vid, v in manifest.items() if vid in in_db]
    for s in range(0, len(rows), 300):
        ingest({"videos": rows[s:s + 300]}, token)

    todo = [vid for vid in manifest if os.path.exists(os.path.join(tdir, vid + ".json")) and vid not in done]
    print(f"{len(todo)} videos to embed ({len(done)} already in Supabase)", flush=True)
    for i, vid in enumerate(todo, 1):
        v = manifest[vid]
        lines = json.load(open(os.path.join(tdir, vid + ".json"), encoding="utf-8"))
        chunks = make_chunks(lines)
        if not chunks:
            continue
        vecs = []
        for s in range(0, len(chunks), 100):
            vecs += embed([c[2] for c in chunks[s:s + 100]], v["title"], key)
        video_row = {k: v.get(k) for k in ("id", "title", "channel", "kind", "duration")}
        video_row["published"] = v.get("date")
        video_row["audio_url"] = v.get("audio_url")
        rows = [{"video_id": vid, "start_s": c[0], "end_s": c[1], "body": c[2], "embedding": e}
                for c, e in zip(chunks, vecs)]
        for s in range(0, len(rows), 120):
            payload = {"chunks": rows[s:s + 120]}
            if s == 0:
                payload["videos"] = [video_row]
                payload["replace_video_ids"] = [vid]
            ingest(payload, token)
        print(f"[{i}/{len(todo)}] {vid} {len(chunks)} chunks  {v['title'][:60]}", flush=True)


if __name__ == "__main__":
    main()
