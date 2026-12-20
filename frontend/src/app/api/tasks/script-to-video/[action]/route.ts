import { NextResponse } from "next/server";
import { createProxyResponse, fetchBackend } from "@/server/backend-api";
import { getServerSession } from "@/server/session";

export const maxDuration = 900;

export async function POST(request: Request, { params }: { params: Promise<{ action: string }> }) {
  const session = await getServerSession();
  if (!session?.user?.id) return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  const { action } = await params;
  if (!["preflight", "create", "music", "direction"].includes(action)) return new Response(null, { status: 404 });
  const contentType = request.headers.get("content-type") ?? "application/json";
  // Preserve multipart bytes. The generic tasks proxy reads text and corrupts audio uploads.
  const init: RequestInit & { duplex: "half"; userId: string; extraHeaders: Record<string, string> } = {
    method: "POST", userId: session.user.id, signal: request.signal,
    extraHeaders: { "Content-Type": contentType }, body: request.body, duplex: "half",
  };
  const upstream = await fetchBackend(`/tasks/script-to-video/${action}`, init);
  return createProxyResponse(upstream);
}
