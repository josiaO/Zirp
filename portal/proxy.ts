import { NextResponse, type NextRequest } from "next/server";
import { visitorChain } from "@/lib/visitor";

/**
 * Drivers and staff share this port. Staff pages exist only for visitors on
 * the site's own network, so publishing the pay page never publishes the
 * sign-in page. The Site Service knows the networks and checks each staff
 * call again; server actions, which can be sent to any page, end there too.
 */
export async function proxy(req: NextRequest) {
  const api = (process.env.ZIRP_API_URL || "http://127.0.0.1:8760").replace(/\/+$/, "");
  try {
    const res = await fetch(`${api}/auth/from-here`, { headers: { "x-forwarded-for": visitorChain(req.headers) }, cache: "no-store" });
    if (res.ok) return NextResponse.next();
  } catch {
    return new NextResponse("The parking server is not reachable right now.", { status: 503 });
  }
  return new NextResponse("Not Found", { status: 404 });
}

export const config = { matcher: ["/admin/:path*", "/api/zirp/:path*"] };
