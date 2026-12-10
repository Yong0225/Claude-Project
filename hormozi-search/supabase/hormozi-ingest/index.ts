// hormozi-ingest: upload videos and embedded chunks from the local pipeline.
// Header x-ingest-token must hash (sha256) to hormozi_config.ingest_token_sha256.
// POST { videos: [{id,title,channel,kind,published,duration,audio_url}],
//        chunks: [{video_id,start_s,end_s,body,embedding:number[]}],
//        replace_video_ids?: string[] }        // their old chunks are deleted first
//   or { list_videos: true }  -> { ids: [...] } (videos that already have chunks)
import { createClient } from "npm:@supabase/supabase-js@2";

const db = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!, {
  auth: { persistSession: false },
});
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

async function sha256(s: string) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

Deno.serve(async (req) => {
  try {
    const { data: cfg } = await db.from("hormozi_config").select("value").eq("key", "ingest_token_sha256").single();
    if (!cfg || (await sha256(req.headers.get("x-ingest-token") ?? "")) !== cfg.value) {
      return json({ error: "unauthorized" }, 401);
    }
    const body = await req.json();

    if (body.list_videos) {
      const ids = new Set<string>();
      for (let from = 0; ; from += 1000) {
        const { data, error } = await db.from("hormozi_chunks").select("video_id").range(from, from + 999);
        if (error) throw error;
        data!.forEach((r) => ids.add(r.video_id));
        if (data!.length < 1000) break;
      }
      return json({ ids: [...ids] });
    }

    if (body.videos?.length) {
      const { error } = await db.from("hormozi_videos").upsert(body.videos);
      if (error) throw error;
    }
    if (body.replace_video_ids?.length) {
      const { error } = await db.from("hormozi_chunks").delete().in("video_id", body.replace_video_ids);
      if (error) throw error;
    }
    if (body.chunks?.length) {
      const rows = body.chunks.map((c: Record<string, unknown>) => ({
        ...c,
        embedding: JSON.stringify(c.embedding),
      }));
      const { error } = await db.from("hormozi_chunks").insert(rows);
      if (error) throw error;
      // new content invalidates cached search results
      await db.from("hormozi_config").upsert({ key: "corpus_version", value: new Date().toISOString() });
    }
    return json({ ok: true, videos: body.videos?.length ?? 0, chunks: body.chunks?.length ?? 0 });
  } catch (e) {
    return json({ error: String((e as Error).message ?? e) }, 500);
  }
});
