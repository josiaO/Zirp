/** Set by lib/peer-address.ts to the address of the TCP connection; a visitor can't choose it. */
export const PEER_HEADER = "x-zirp-peer";

const REPORTED_BY = ["x-forwarded-for", "cf-connecting-ip", "true-client-ip", "x-real-ip", "x-client-ip"];

/**
 * Every address this request is said to come from, the connection itself last.
 * The Site Service lets staff pages through only when all of them are on the
 * site's network. "unknown" (never on the network) when the connection is not known.
 */
export function visitorChain(headers: Headers): string {
  const hops = REPORTED_BY.flatMap((name) => (headers.get(name) || "").split(","));
  for (const [, hop] of (headers.get("forwarded") || "").matchAll(/for=([^;,]+)/gi)) hops.push(hop);
  hops.push(headers.get(PEER_HEADER) || "unknown");
  return hops.map((hop) => hop.trim()).filter(Boolean).join(", ");
}
