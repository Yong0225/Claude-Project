# Hormozi 搜索

Search everything Alex Hormozi has said on video **by meaning**, not by keyword, and jump to the exact second.

Live: https://yong0225.github.io/Claude-Project/hormozi-search/

## How it works

1. `pipeline/` (runs on the owner's PC) lists videos with `yt-dlp`, downloads timestamped
   transcripts, cuts them into ~50-second chunks, embeds each chunk with Gemini
   (`gemini-embedding-001`, 768 dims) and uploads them through the `hormozi-ingest` edge function.
2. Supabase (project `rlaeklherxdfrlbduqde`) stores `hormozi_videos` and `hormozi_chunks`
   (pgvector `halfvec(768)`, HNSW index). RLS is on with no policies, so the public key cannot
   read the transcripts.
3. `index.html` sends the query to the `hormozi-search` edge function, which embeds it with the
   `GEMINI_API_KEY` secret and returns the nearest chunks (`hormozi_match`).
   The page groups them by video and links to `youtube.com/watch?v=ID&t=Ns`.

Transcripts and other data live outside the repo in `C:\Users\Yong\hormozi-search-data`
(override with `HORMOZI_DATA`). They are not committed.

## Sources

| kind | what |
|------|------|
| youtube | every long video on @AlexHormozi (`main_videos.txt`) |
| live | @AlexHormozi streams (`main_streams.txt`) |
| podcast | The Game playlist on YouTube (`thegame_pl.txt`) |
| guest | Alex as a guest on other channels (`guests.txt`, hand-picked) |

## Updating

```
cd hormozi-search/pipeline
py build_manifest.py                                   # after refreshing the *.txt lists
py fetch_transcripts.py --patient --sleep 15 --embed-every 15
py embed_upload.py                                     # embeds anything not yet uploaded
```

YouTube rate-limits transcript downloads per IP. `--patient` waits 20 minutes and retries
instead of stopping; keep `--sleep` at 10s or more.

**When this PC is blocked** (`IpBlocked`), read the transcripts in a signed-in Chrome tab instead
(this is how most of the first 605 videos were collected, ~10 s per video):

1. `py chrome_receiver.py` — listens on `127.0.0.1:8765`, hands out the next video without a
   transcript, saves what comes back to `transcripts/` and runs `embed_upload.py` every 20 saves.
2. In a youtube.com tab, run the reader loop (Claude in Chrome does this): for each id from `/next`
   it SPA-navigates to the video, opens the transcript panel (内容转文字), checks that the last
   timestamp fits the video's duration and differs from the previous video (the panel can show the
   previous video's text), then POSTs `/save` or `/skip`. Chrome asks once to allow local-network
   access for youtube.com.

Searches typed in Chinese are first rewritten into an English query (the transcripts are English),
then embedded and re-checked by the AI.

## One-time setup

- Edge function secret `GEMINI_API_KEY` (Supabase dashboard → Edge Functions → Secrets).
- `DATA/.ingest_token`: private upload token; its sha256 is in `hormozi_config.ingest_token_sha256`.
