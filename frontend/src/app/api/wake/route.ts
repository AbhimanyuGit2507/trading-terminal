/**
 * Vercel visits this every morning and evening (see vercel.json) to wake the server, which sleeps
 * when unused. It then stores the day's prices and extends the Dhan login. It needs no secret:
 * all it does is open the server's public health page.
 */
export const dynamic = "force-dynamic";
export const maxDuration = 300;

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";
const TRY_FOR_MS = 280_000;

export async function GET(): Promise<Response> {
  const started = Date.now();
  const until = started + TRY_FOR_MS;
  const answers: string[] = [];
  let awake = false;
  while (!awake && Date.now() < until) {
    let answer: string;
    try {
      const res = await fetch(`${API_BASE}/health`, {
        cache: "no-store",
        signal: AbortSignal.timeout(Math.min(90_000, Math.max(1_000, until - Date.now()))),
      });
      awake = res.ok;
      answer = [res.status, res.headers.get("x-render-routing"), res.headers.get("retry-after")].filter(Boolean).join(" ");
    } catch (exc) {
      answer = exc instanceof Error ? exc.name : "failed";
    }
    if (answers.at(-1) !== answer) answers.push(answer);
    if (!awake) await new Promise((r) => setTimeout(r, 5_000));
  }
  const report = { awake, seconds: Math.round((Date.now() - started) / 1000), answers };
  console.log("wake", JSON.stringify(report));
  return Response.json(report, { status: awake ? 200 : 504 });
}
