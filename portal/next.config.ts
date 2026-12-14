import type { NextConfig } from "next";

const dev = process.env.NODE_ENV !== "production";

// Everything the portal loads comes from its own origin: the pay page, its
// scripts, and the receipt photos (proxied from the Site Service). Next.js
// inlines its bootstrap scripts, hence 'unsafe-inline'; dev also needs eval.
const contentSecurityPolicy = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${dev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self' data:",
  `connect-src 'self'${dev ? " ws: wss:" : ""}`,
  "frame-ancestors 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "object-src 'none'",
].join("; ");

const securityHeaders = [
  { key: "Content-Security-Policy", value: contentSecurityPolicy },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "no-referrer" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=(), payment=()" },
  // Only once the portal is served over HTTPS (the same switch as the secure cookie).
  ...(process.env.ZIRP_SECURE_COOKIES === "true"
    ? [{ key: "Strict-Transport-Security", value: "max-age=31536000" }]
    : []),
];

// The Zirp API address is read at request time (lib/zirp.ts), not here, so
// changing ZIRP_API_URL only needs a restart, never a rebuild.
const nextConfig: NextConfig = {
  output: "standalone",
  // Release builds use their own folder so building an installer never
  // replaces the .next of a portal that is running on the build machine.
  distDir: process.env.ZIRP_PORTAL_DIST_DIR || ".next",
  poweredByHeader: false,
  reactStrictMode: true,
  async headers() {
    return [
      {
        source: "/:path*",
        headers: securityHeaders,
      },
    ];
  },
};

export default nextConfig;
