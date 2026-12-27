/** The time of our own server, so the clock is right even when the device's clock is not. */
export const dynamic = "force-dynamic";

export function GET(): Response {
  return Response.json({ now: Date.now() }, { headers: { "Cache-Control": "no-store" } });
}
