// hormozi-search: semantic search over Alex Hormozi transcripts.
// POST { q: string }  ->  { results: [...], reranked: boolean, cached?: boolean }
//
// 1. embed the query (Gemini embedding, RETRIEVAL_QUERY)
// 2. take the nearest CANDIDATES chunks from pgvector (hormozi_match)
// 3. ask a fast Gemini model to score each chunk 0-3 for "is this really about the topic"
//    and keep only chunks scored 1+ (rel field). If that step fails, results come back
//    unscored (rel = null) and the page falls back to a score window.
// Results are cached per query in hormozi_query_cache until the corpus changes.
// The Gemini key lives in the edge function secret GEMINI_API_KEY (never in the page).
import { createClient } from "npm:@supabase/supabase-js@2";

const CANDIDATES = 150;
const RERANK_BATCH = 50;
const RERANK_MODEL = "gemini-3.5-flash-lite";
const GEMINI = "https://generativelanguage.googleapis.com/v1beta/models";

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

function apiKey() {
  const k = Deno.env.get("GEMINI_API_KEY");
  if (!k) throw new Error("GEMINI_API_KEY secret is not set");
  return k;
}

async function sha256(s: string) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function embedQuery(q: string): Promise<number[]> {
  const r = await fetch(`${GEMINI}/gemini-embedding-001:embedContent`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "x-goog-api-key": apiKey() },
    body: JSON.stringify({
      model: "models/gemini-embedding-001",
      content: { parts: [{ text: q }] },
      taskType: "RETRIEVAL_QUERY",
      outputDimensionality: 768,
    }),
  });
  const j = await r.json();
  if (!r.ok) throw new Error("embedding failed: " + JSON.stringify(j).slice(0, 300));
  const v: number[] = j.embedding.values;
  const norm = Math.hypot(...v) || 1;
  return v.map((x) => x / norm);
}

// The transcripts are English. A query typed in Chinese (or any non-English text) is first
// turned into a short English search query, so both the vector search and the AI check
// read it by meaning. (Without this, 写广告 "write ads" was matched to "write off" taxes.)
async function toEnglish(q: string): Promise<string> {
  if (!/[^\x00-\x7f]/.test(q)) return q;
  try {
    const r = await fetch(`${GEMINI}/${RERANK_MODEL}:generateContent`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "x-goog-api-key": apiKey() },
      body: JSON.stringify({
        contents: [{ parts: [{ text:
          `A business owner typed this search to find clips from Alex Hormozi's videos about business, sales, marketing, hiring, money and life:\n"${q}"\nRewrite it as a natural English search query with the same meaning, in business terms. Output only the English query.` }] }],
        generationConfig: { temperature: 0, maxOutputTokens: 60 },
      }),
    });
    const j = await r.json();
    const t = String(j.candidates?.[0]?.content?.parts?.[0]?.text ?? "").trim().replace(/^"|"$/g, "");
    return t && t.length < 200 ? t : q;
  } catch {
    return q;
  }
}

type Row = Record<string, unknown> & { body: string; score: number; rel?: number | null };

// Score one batch of chunks; returns index -> score (0-3).
async function rerankBatch(q: string, rows: Row[]): Promise<Map<number, number>> {
  const items = rows.map((r, i) => `[${i}] ${String(r.body).slice(0, 700)}`).join("\n");
  const prompt = `The user is searching Alex Hormozi's videos for: "${q}"
(the search may be in Chinese or English; judge by meaning).
Below are transcript excerpts. Score how much each excerpt is about what the user is searching for:
3 = clearly about it: explains, teaches, gives advice on, or discusses it in depth
2 = substantially discusses it
1 = only mentions it in passing
0 = not about it (sharing a word or a loosely related idea is not enough)
Return JSON [{"i": index, "s": score}] for excerpts scored 1 or more. Return [] if none.

${items}`;
  const r = await fetch(`${GEMINI}/${RERANK_MODEL}:generateContent`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "x-goog-api-key": apiKey() },
    body: JSON.stringify({
      contents: [{ parts: [{ text: prompt }] }],
      generationConfig: {
        temperature: 0,
        responseMimeType: "application/json",
        responseSchema: {
          type: "ARRAY",
          items: {
            type: "OBJECT",
            properties: { i: { type: "INTEGER" }, s: { type: "INTEGER" } },
            required: ["i", "s"],
          },
        },
      },
    }),
  });
  const j = await r.json();
  if (!r.ok) throw new Error("rerank failed: " + JSON.stringify(j).slice(0, 200));
  const text = j.candidates?.[0]?.content?.parts?.[0]?.text ?? "[]";
  const out = new Map<number, number>();
  for (const o of JSON.parse(text)) if (typeof o.i === "number") out.set(o.i, o.s);
  return out;
}

async function rerank(q: string, rows: Row[]): Promise<Row[] | null> {
  try {
    const batches: Row[][] = [];
    for (let s = 0; s < rows.length; s += RERANK_BATCH) batches.push(rows.slice(s, s + RERANK_BATCH));
    const scored = await Promise.all(batches.map((b) => rerankBatch(q, b)));
    const kept: Row[] = [];
    batches.forEach((b, bi) =>
      b.forEach((row, i) => {
        const s = scored[bi].get(i) ?? 0;
        if (s >= 1) kept.push({ ...row, rel: s });
      })
    );
    kept.sort((a, b) => (b.rel! - a.rel!) || (b.score - a.score));
    return kept;
  } catch (e) {
    console.error(e);
    return null;
  }
}

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: cors });
  try {
    const body = await req.json();
    const q = String(body.q ?? "").trim().replace(/\s+/g, " ").slice(0, 300);

    // Tooling: raw vector search with a precomputed embedding (needs the ingest token).
    if (Array.isArray(body.embedding)) {
      const { data } = await db.from("hormozi_config").select("value").eq("key", "ingest_token_sha256").single();
      if (!data || (await sha256(req.headers.get("x-ingest-token") ?? "")) !== data.value) {
        return json({ error: "unauthorized" }, 401);
      }
      const n = Math.min(Math.max(Number(body.n) || 200, 10), 400);
      const { data: rows, error } = await db.rpc("hormozi_match", { q: JSON.stringify(body.embedding), n });
      if (error) throw error;
      return json({ results: rows });
    }

    if (!q) return json({ error: "empty query" }, 400);
    const key = "2:" + q.toLowerCase(); // "2:" = cache generation (bumped when search logic changes)

    const { data: ver } = await db.from("hormozi_config").select("value").eq("key", "corpus_version").single();
    const version = ver?.value ?? "";
    const { data: hit } = await db.from("hormozi_query_cache").select("results, corpus_version").eq("q", key)
      .maybeSingle();
    if (hit && hit.corpus_version === version) return json({ ...hit.results, cached: true });

    const en = await toEnglish(q);
    const vec = await embedQuery(en);
    const { data, error } = await db.rpc("hormozi_match", { q: JSON.stringify(vec), n: CANDIDATES });
    if (error) throw error;
    const rows = (data ?? []) as Row[];
    const reranked = await rerank(en, rows);
    const results = (reranked ?? rows).map((r) => ({
      ...r,
      body: String(r.body).slice(0, 320),
      rel: reranked ? r.rel : null,
    }));
    const payload = { results, reranked: !!reranked, query_en: en };
    if (reranked) {
      await db.from("hormozi_query_cache").upsert({ q: key, corpus_version: version, results: payload });
    }
    return json(payload);
  } catch (e) {
    return json({ error: String((e as Error).message ?? e) }, 500);
  }
});
