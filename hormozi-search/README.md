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

## One-time setup

- Edge function secret `GEMINI_API_KEY` (Supabase dashboard → Edge Functions → Secrets).
- `DATA/.ingest_token`: private upload token; its sha256 is in `hormozi_config.ingest_token_sha256`.
