import { readJobRunLog } from "@/lib/admin/read";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

// THE RUN LOG VIEW'S LIVE TAIL. The browser cannot hold the admin credential, so it polls this
// route, which reads the product API server-side with it. IAP admits only admins to this
// container, exactly as it does for the page itself. `after` is the last seq the browser holds.
export async function GET(request: Request, ctx: { params: Promise<{ jobId: string }> }) {
  const { jobId } = await ctx.params;
  const after = Number(new URL(request.url).searchParams.get("after") ?? "0");
  const read = await readJobRunLog(jobId, Number.isFinite(after) && after > 0 ? after : 0, 2000);
  if (read.error || !read.data) {
    return Response.json({ error: read.error ?? "unreadable" }, { status: 502 });
  }
  return Response.json(read.data, { headers: { "Cache-Control": "no-store" } });
}
