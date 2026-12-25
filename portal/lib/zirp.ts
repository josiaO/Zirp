import "server-only";
import { cookies, headers as requestHeaders } from "next/headers";
import { visitorChain } from "@/lib/visitor";

/** Server-side access to the Zirp Site Service API. Never imported by client code. */

export const TOKEN_COOKIE = "zirp_token";

export function apiUrl(): string {
  return (process.env.ZIRP_API_URL || "http://127.0.0.1:8760").replace(/\/+$/, "");
}

export function siteName(): string {
  return process.env.ZIRP_SITE_NAME || "Zirp Parking";
}

export function supportPhone(): string {
  return process.env.ZIRP_SUPPORT_PHONE || "";
}

/** Who is really asking, for API calls made on a signed-in person's behalf: the server checks and records it. */
export async function visitorHeaders(): Promise<Record<string, string>> {
  return { "x-forwarded-for": visitorChain(await requestHeaders()) };
}

/**
 * Whether the sign-in cookie may only travel over HTTPS: yes as soon as the
 * site's public address is https, unless ZIRP_SECURE_COOKIES says otherwise.
 */
export async function secureCookies(): Promise<boolean> {
  const chosen = (process.env.ZIRP_SECURE_COOKIES || "").trim().toLowerCase();
  if (chosen === "true" || chosen === "false") return chosen === "true";
  try {
    const res = await fetch(`${apiUrl()}/auth/from-here`, { headers: await visitorHeaders(), cache: "no-store" });
    return res.ok && (await res.json()).public_https === true;
  } catch {
    return true; // can't tell: the safe answer
  }
}

export class ApiError extends Error {
  /** info: what the API said besides the words, such as `code: "reauth_required"`. */
  constructor(public status: number, message: string, public info: Record<string, unknown> = {}) {
    super(message);
  }
}

async function failure(res: Response): Promise<ApiError> {
  try {
    const { detail } = await res.json();
    if (typeof detail === "string") return new ApiError(res.status, detail);
    if (typeof detail?.message === "string") return new ApiError(res.status, detail.message, detail);
    // A form error from FastAPI: the first one, in its own words.
    if (Array.isArray(detail) && typeof detail[0]?.msg === "string") return new ApiError(res.status, detail[0].msg);
  } catch { /* not JSON */ }
  return new ApiError(res.status, res.statusText || `HTTP ${res.status}`);
}

/** GET/POST JSON from the API, optionally as the signed-in operator. */
export async function api<T>(path: string, init: RequestInit & { auth?: boolean } = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("accept", "application/json");
  if (init.auth) {
    const token = (await cookies()).get(TOKEN_COOKIE)?.value;
    if (!token) throw new ApiError(401, "Not signed in");
    headers.set("authorization", `Bearer ${token}`);
    for (const [name, value] of Object.entries(await visitorHeaders())) headers.set(name, value);
  }
  let res: Response;
  try {
    res = await fetch(apiUrl() + path, { ...init, headers, cache: "no-store" });
  } catch {
    throw new ApiError(503, "The parking server is not reachable right now.");
  }
  if (!res.ok) throw await failure(res);
  return (await res.json()) as T;
}

const HOP_BY_HOP = new Set([
  "connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "host", "content-length",
  "proxy-authorization", "proxy-authenticate",
]);

// Never passed through from the browser: credentials, and every header that
// names the client or the original host. The API rate-limits by client
// address, so a browser that could set these could pick its own identity.
const NOT_FORWARDED = new Set([
  ...HOP_BY_HOP, "cookie", "authorization", "forwarded", "x-forwarded-for", "x-forwarded-host",
  "x-forwarded-proto", "x-forwarded-port", "x-real-ip", "cf-connecting-ip", "true-client-ip", "x-client-ip",
  "x-zirp-peer",
]);

const IP_LIKE = /^[0-9A-Fa-f:.]{2,45}$/;

/**
 * The visitor's address, as reported by the proxy in front of the portal.
 *
 * ZIRP_CLIENT_IP_HEADER names the header that proxy sets: "x-forwarded-for"
 * (default; the last hop, the one the nearest proxy appended), or
 * "cf-connecting-ip" behind Cloudflare, or "x-real-ip" behind nginx.
 */
export function clientIp(req: Request): string {
  const name = (process.env.ZIRP_CLIENT_IP_HEADER || "x-forwarded-for").trim().toLowerCase();
  const hops = (req.headers.get(name) || "").split(",").map((hop) => hop.trim()).filter(Boolean);
  const ip = name === "x-forwarded-for" ? hops[hops.length - 1] : hops[0];
  return ip && IP_LIKE.test(ip) ? ip : "unknown";
}

/** "." and ".." segments would let a crafted URL walk out of the proxied prefix. */
function safeApiPath(path: string): boolean {
  return path.startsWith("/") && !path.split("/").some((part) => part === "." || part === "..");
}

/**
 * Pass a request through to the API unchanged (method, raw body bytes, query).
 * Raw bytes matter: provider webhooks are verified with a checksum over the body.
 */
export async function proxy(req: Request, path: string, opts: { auth?: boolean } = {}): Promise<Response> {
  if (!safeApiPath(path)) return Response.json({ detail: "Not Found" }, { status: 404 });
  const url = new URL(req.url);
  const headers = new Headers();
  req.headers.forEach((value, key) => {
    if (!NOT_FORWARDED.has(key.toLowerCase())) headers.set(key, value);
  });
  headers.set("x-forwarded-for", clientIp(req));
  headers.set("x-forwarded-host", url.host);
  headers.set("x-forwarded-proto", url.protocol.replace(":", ""));
  if (opts.auth) {
    const token = (await cookies()).get(TOKEN_COOKIE)?.value;
    if (!token) return Response.json({ detail: "Not signed in" }, { status: 401 });
    headers.set("authorization", `Bearer ${token}`);
    headers.set("x-forwarded-for", visitorChain(req.headers));
    // Staff may use the public name too (proxy.ts let them in by their address). Naming it here would
    // make the server treat this as a driver's request and refuse it; it still checks every address above.
    headers.delete("x-forwarded-host");
  }
  const body = ["GET", "HEAD"].includes(req.method) ? undefined : await req.arrayBuffer();
  let upstream: Response;
  try {
    upstream = await fetch(apiUrl() + path + url.search, {
      method: req.method,
      headers,
      body,
      cache: "no-store",
      redirect: "manual",
    });
  } catch {
    return Response.json({ detail: "The parking server is not reachable right now." }, { status: 503 });
  }
  const out = new Headers();
  upstream.headers.forEach((value, key) => {
    if (!HOP_BY_HOP.has(key.toLowerCase()) && key.toLowerCase() !== "content-encoding") out.set(key, value);
  });
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

// ---------------------------------------------------------------------------
// API shapes (the subset the portal uses)
// ---------------------------------------------------------------------------

export type PaymentIntent = {
  id: number;
  status: "CREATED" | "PENDING" | "SUCCEEDED" | "FAILED" | "EXPIRED" | "MISMATCH" | "BLOCKED" | string;
  amount: number;
  currency: string;
  phone?: string;
  provider_id?: string;
  error?: string;
  message?: string;
  created_at?: string;
  reference?: string;
  method?: string;
  /** Bank payment: the number the driver pays. */
  control_number?: string | null;
};

export type Receipt = {
  ok: boolean;
  token: string;
  plate: string;
  entry_gate: string | null;
  entry_time: string | null;
  /** Written the way the site's settings say. */
  entry_time_label?: string;
  /** Phone or e-mail from the site's settings. */
  support_contact?: string;
  exit_time: string | null;
  currency: string;
  amount_due: number;
  amount_paid: number;
  amount_remaining: number;
  payment_status: string;
  status: string;
  paid: boolean;
  payment_stage: string;
  online_payment_available: boolean;
  kiosk_payment_available: boolean;
  payable: boolean;
  can_exit: boolean;
  pay_blocked_reason?: string;
  qr_url?: string;
  image_note?: string;
  snapshot_url?: string | null;
  crop_url?: string | null;
  duration_label?: string;
  still_inside?: boolean;
  reference?: string;
  free_label?: string;
  chargeable_label?: string;
  rate_label?: string;
  paid_at?: string | null;
  exit_grace_until?: string | null;
  server_time?: string;
  mobile_provider?: string;
  payment_mode?: "MOCK" | "LIVE" | "LIVE_DISABLED" | "UNCONFIGURED" | "SIMULATED" | string;
  pay_endpoint?: string;
  pay_methods?: string[];
  intent?: PaymentIntent | null;
};

export type Dashboard = {
  cameras: number;
  sdk_connected: number;
  vehicles_inside: number;
  registered_plates: number;
  entries_today: number;
  exits_today: number;
  revenue_today: number;
  revenue_today_label: string;
  unpaid_active: number;
  subscribers_inside: number;
  alerts: string[];
  currency: string;
  timezone: string;
  lanes: { camera_id: number; label: string; lane: string; side: string; camera: string; live_video?: string }[];
};

export type SessionRow = {
  id: number;
  plate: string;
  gate_id: number | null;
  lane_direction: string;
  status: string;
  parker_kind: string;
  public_token: string;
  entry_time: string | null;
  exit_time: string | null;
  currency: string;
  amount_due: number;
  amount_paid: number;
  due_now?: number | null;
  snapshot_url?: string | null;
  plate_confidence?: number | null;
};

export type Transaction = {
  id: number;
  intent_id: number | null;
  session_id: number | null;
  provider_id: string;
  method: string;
  amount: number;
  currency: string;
  status: string;
  is_test?: boolean;
  provider_transaction_id: string;
  confirmed_at: string | null;
  created_at: string;
};

export type PaymentsHealth = {
  active_mobile_provider: string;
  reconcile_seconds: number;
  providers: Record<string, { mode?: string; available?: boolean; reason?: string; real_money?: boolean; base_url?: string }>;
  stats: Record<string, number | string | null>;
  pending_intents: number;
};

export type ReportSummary = {
  currency: string;
  start: string;
  end: string;
  entries: number;
  exits: number;
  still_inside: number;
  unpaid_casual: number;
  average_stay_seconds: number;
  collected: number;
  collected_label: string;
  by_method: { method: string; amount: number; count: number; label?: string }[];
  sections: { title: string; rows: { label: string; value: string }[] }[];
};

export type Me = { id: number; username: string; full_name: string; permissions: string[] };
