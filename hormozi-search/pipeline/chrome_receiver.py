"""Local receiver for transcripts read in the owner's own Chrome.

When YouTube blocks this machine's anonymous caption requests, the transcript
panel still works inside a signed-in browser tab. A small script running in
that tab asks this server which video is next, opens the video, reads the
transcript panel and posts the lines back here. Only listens on 127.0.0.1.

    py chrome_receiver.py [--data DIR] [--port 8765] [--embed-every 20]

Endpoints: GET /next, POST /save {id, segs:[[t,text],...]}, POST /skip {id, why},
GET /status.
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_DATA = r"C:\Users\Yong\hormozi-search-data"
ORIGIN = "https://www.youtube.com"

lock = threading.Lock()
state = {"saved": 0, "skipped": 0, "since_embed": 0, "embedding": False, "last": None}
inflight = {}  # id -> time handed out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=DEFAULT_DATA)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--embed-every", type=int, default=20)
    args = ap.parse_args()

    tdir = os.path.join(args.data, "transcripts")
    os.makedirs(tdir, exist_ok=True)
    skip_path = os.path.join(args.data, "chrome_skip.json")
    skips = json.load(open(skip_path, encoding="utf-8")) if os.path.exists(skip_path) else {}
    manifest = json.load(open(os.path.join(args.data, "manifest.json"), encoding="utf-8"))
    here = os.path.dirname(os.path.abspath(__file__))

    def todo():
        return [v for v in manifest
                if v["id"] not in skips
                and not os.path.exists(os.path.join(tdir, v["id"] + ".json"))]

    def run_embed():
        try:
            subprocess.run([sys.executable, os.path.join(here, "embed_upload.py"), "--data", args.data])
        finally:
            with lock:
                state["embedding"] = False

    def maybe_embed(force=False):
        with lock:
            if state["embedding"] or (state["since_embed"] < args.embed_every and not force) \
                    or state["since_embed"] == 0:
                return
            state["embedding"] = True
            state["since_embed"] = 0
        threading.Thread(target=run_embed, daemon=True).start()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", ORIGIN)
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", ORIGIN)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "content-type")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.end_headers()

        def do_GET(self):
            if self.path.startswith("/next"):
                now = time.time()
                with lock:
                    for v in todo():
                        if now - inflight.get(v["id"], 0) > 300:
                            inflight[v["id"]] = now
                            return self._send(200, {"id": v["id"], "title": v["title"],
                                                    "duration": v.get("duration")})
                maybe_embed(force=True)
                return self._send(200, {"id": None})
            if self.path.startswith("/status"):
                with lock:
                    return self._send(200, {**state, "left": len(todo())})
            self._send(404, {})

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                data = json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception:
                return self._send(400, {"error": "bad json"})
            vid = str(data.get("id") or "")
            if not vid or "/" in vid or "\\" in vid or len(vid) > 20:
                return self._send(400, {"error": "bad id"})
            if self.path.startswith("/save"):
                segs = [[float(t), str(x)] for t, x in data.get("segs") or [] if str(x).strip()]
                if not segs:
                    return self._send(400, {"error": "empty"})
                with open(os.path.join(tdir, vid + ".json"), "w", encoding="utf-8") as f:
                    json.dump(segs, f, ensure_ascii=False)
                with lock:
                    state["saved"] += 1
                    state["since_embed"] += 1
                    state["last"] = vid
                    inflight.pop(vid, None)
                print(time.strftime("%H:%M"), "saved", vid, len(segs), "lines", flush=True)
                maybe_embed()
                return self._send(200, {"ok": True})
            if self.path.startswith("/skip"):
                with lock:
                    skips[vid] = str(data.get("why") or "")[:200]
                    json.dump(skips, open(skip_path, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
                    state["skipped"] += 1
                    inflight.pop(vid, None)
                print(time.strftime("%H:%M"), "skip", vid, skips[vid], flush=True)
                return self._send(200, {"ok": True})
            self._send(404, {})

    print(f"listening on 127.0.0.1:{args.port}, {len(todo())} videos to go", flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), H).serve_forever()


if __name__ == "__main__":
    main()
