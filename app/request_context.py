"""Who is asking: the client address and desktop name of the current request.

Kept in context variables so the audit log can record them without every
function passing the request along. Outside a request (lanes, background
work) both are empty.
"""

from __future__ import annotations

import re
from contextvars import ContextVar

MACHINE_HEADER = "x-zirp-machine"

client_ip: ContextVar[str] = ContextVar("zirp_client_ip", default="")
machine: ContextVar[str] = ContextVar("zirp_machine", default="")

_NOT_A_NAME = re.compile(r"[^\w.\- ]")


def clean_machine(value: str) -> str:
    """The name a desktop gives itself: information, not proof."""
    return _NOT_A_NAME.sub("", str(value or "")).strip()[:64]


class RequestContext:
    """Plain ASGI, so streams are untouched.

    ``scope["client"]`` is the TCP peer. For a proxy on this same computer
    Uvicorn has already replaced it with the forwarded address; from anywhere
    else that header is ignored, because the sender could write anything.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        name = next((v for k, v in scope.get("headers") or () if k == MACHINE_HEADER.encode()), b"")
        ip_mark = client_ip.set(str((scope.get("client") or ("",))[0] or "")[:64])
        machine_mark = machine.set(clean_machine(name.decode("latin-1")))
        try:
            await self.app(scope, receive, send)
        finally:
            client_ip.reset(ip_mark)
            machine.reset(machine_mark)
