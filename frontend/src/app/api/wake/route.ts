export const dynamic = "force-dynamic";
export const maxDuration = 300;
const API = process.env.NEXT_PUBLIC_API_BASE_URL ?? "";
async function loop(ms: number, wait: number, one: number) {
  const t0 = Date.now(); const out: string[] = []; let ok = false; let n = 0;
  while (!ok && Date.now() - t0 < ms) {
    const t = Date.now(); let a: string; n++;
    try {
      const r = await fetch(`${API}/health`, { cache: "no-store", signal: AbortSignal.timeout(Math.min(one, Math.max(1000, ms - (Date.now() - t0)))) });
      ok = r.ok; a = [r.status, r.headers.get("x-render-routing"), r.headers.get("retry-after"), r.headers.get("server")].join(".");
    } catch (e) { a = e instanceof Error ? e.name : "err"; }
    if (out.length < 12) out.push(`${Math.round((t - t0) / 1000)}s-${Date.now() - t}ms-${a}`);
    if (!ok) await new Promise((r) => setTimeout(r, wait));
  }
  return `n${n}_${out.join("_")}`;
}
export async function GET(): Promise<Response> {
  const a = await loop(50_000, 2_000, 50_000);
  const b = await loop(200_000, 5_000, 90_000);
  await fetch(`${API}/wake-test/old/${encodeURIComponent(a)}`, { cache: "no-store" });
  await fetch(`${API}/wake-test/new/${encodeURIComponent(b)}`, { cache: "no-store" });
  return Response.json({ a, b });
}
