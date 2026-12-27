import { pingBackendHealth } from "@/lib/api/client";

/**
 * Vercel visits this every morning and evening (see vercel.json) to wake the server, which sleeps
 * when unused. It then stores the day's prices and extends the Dhan login. It needs no secret:
 * all it does is open the server's public health page.
 */
export const dynamic = "force-dynamic";
export const maxDuration = 60;

export async function GET(): Promise<Response> {
  const until = Date.now() + 50_000;
  let awake = false;
  while (!awake && Date.now() < until) {
    awake = await pingBackendHealth(until - Date.now());
    if (!awake) await new Promise((r) => setTimeout(r, 2000));
  }
  return Response.json({ awake }, { status: awake ? 200 : 504 });
}
