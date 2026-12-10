// hormozi-search: semantic search over Alex Hormozi transcripts.
// POST { q: string, n?: number }  ->  { results: [...] }
// The Gemini key lives in the edge function secret GEMINI_API_KEY (never in the page).
import { createClient } from "npm:@supabase/supabase-js@2";

const cors = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "content-type, authorization, apikey, x-ingest-token",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { ...cors, "Content-Type": "application/json" } });

const db = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!, {
  auth: { persistSession: false },
});

const cache = new Map<string, number[]>();

async function sha256(s: string) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function embedQuery(q: string): Promise<number[]> {
  const key = q.toLowerCase();
  if (cache.has(key)) return cache.get(key)!;
  const apiKey = Deno.env.get("GEMINI_API_KEY");
  if (!apiKey) throw new Error("GEMINI_API_KEY secret is not set");
  const r = await fetch(
    "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:embedContent",
    {
      method: "POST",
      headers: { "Content-Type": "application/json", "x-goog-api-key": apiKey },
      body: JSON.stringify({
        model: "models/gemini-embedding-001",
        content: { parts: [{ text: q }] },
        taskType: "RETRIEVAL_QUERY",
        outputDimensionality: 768,
      }),
    },
  );
  const j = await r.json();
  if (!r.ok) throw new Error("embedding failed: " + JSON.stringify(j).slice(0, 300));
  const v: number[] = j.embedding.values;
  const norm = Math.hypot(...v) || 1;
  const out = v.map((x) => x / norm);
  if (cache.size > 500) cache.clear();
  cache.set(key, out);
  return out;
}

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: cors });
  try {
    const body = await req.json();
    const q = String(body.q ?? "").trim().slice(0, 300);
    const n = Math.min(Math.max(Number(body.n) || 200, 10), 400);
    let vec: number[] | null = null;

    // Testing / ingest tooling may pass a precomputed embedding, with the ingest token.
    if (Array.isArray(body.embedding)) {
      const { data } = await db.from("hormozi_config").select("value").eq("key", "ingest_token_sha256").single();
      if (!data || (await sha256(req.headers.get("x-ingest-token") ?? "")) !== data.value) {
        return json({ error: "unauthorized" }, 401);
      }
      vec = body.embedding;
    } else {
      if (!q) return json({ error: "empty query" }, 400);
      vec = await embedQuery(q);
    }

    const { data, error } = await db.rpc("hormozi_match", { q: JSON.stringify(vec), n });
    if (error) throw error;
    const results = (data ?? []).map((r: Record<string, unknown>) => ({
      ...r,
      body: String(r.body).slice(0, 320),
    }));
    return json({ results });
  } catch (e) {
    return json({ error: String((e as Error).message ?? e) }, 500);
  }
});
