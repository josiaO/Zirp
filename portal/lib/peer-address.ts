import { Server } from "node:http";
import type { IncomingMessage } from "node:http";
import { PEER_HEADER } from "./visitor";

/**
 * Next.js does not tell pages who is connected: it only fills in
 * X-Forwarded-For when the visitor did not send one, so a visitor could write
 * a site address there. This notes the real address of the connection on every
 * request, over anything the visitor sent under that name.
 */
const emit = Server.prototype.emit;
Server.prototype.emit = function (this: Server, event: string | symbol, ...args: unknown[]) {
  if (event === "request" || event === "upgrade") {
    const req = args[0] as IncomingMessage;
    req.headers[PEER_HEADER] = req.socket.remoteAddress || "unknown";
  }
  return Reflect.apply(emit, this, [event, ...args]);
} as typeof emit;
