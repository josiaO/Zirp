"""The Site Service's shared connection to the SDK host survives callers that give up.

SITE-PC01, 5 Dec 2026: callers wrap host calls in asyncio.wait_for. Each
cancellation during a connect left a dead CONNECTING entry in httpx's pool;
after a few hours all 16 slots were dead, every host call ended in
PoolTimeout, no camera was logged back in and the watchdog restarted the
healthy host every few minutes.
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import httpx

from app.services import hvx_client


def _client_with(handler):
    real = httpx.AsyncClient

    def factory(**kwargs):
        return real(**kwargs, transport=httpx.MockTransport(handler))

    return patch.object(hvx_client.httpx, "AsyncClient", side_effect=factory)


def test_a_caller_that_gives_up_does_not_cancel_the_request():
    finished = []

    async def handler(request):
        await asyncio.sleep(0.2)
        finished.append(request.url.path)
        return httpx.Response(200, json={"available": True})

    async def run():
        try:
            with _client_with(handler):
                host = hvx_client.HVXHostClient("http://host.test:8765")
                try:
                    await asyncio.wait_for(host.info(), timeout=0.01)
                except asyncio.TimeoutError:
                    pass
                await asyncio.sleep(0.4)
                assert finished == ["/info"]          # ran to its end, not cut off mid-connect
                assert (await host.info())["available"] is True
        finally:
            await hvx_client.close_host_clients()

    asyncio.run(run())


def test_a_jammed_pool_is_replaced_on_the_next_call():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.PoolTimeout("all connections busy", request=request)
        return httpx.Response(200, json={"available": True})

    async def run():
        try:
            with _client_with(handler) as construct:
                host = hvx_client.HVXHostClient("http://host.test:8765")
                first = hvx_client._shared_poll_client(host.base_url)
                try:
                    await host.info()
                    raise AssertionError("the PoolTimeout must reach the caller")
                except hvx_client.HVXHostUnavailable:
                    pass
                assert (await host.info())["available"] is True
                assert hvx_client._shared_poll_client(host.base_url) is not first
                assert construct.call_count == 2
        finally:
            await hvx_client.close_host_clients()

    asyncio.run(run())


def test_the_watchdog_can_renew_the_shared_client():
    async def run():
        try:
            with _client_with(lambda request: httpx.Response(200, json={"available": True})):
                url = "http://host.test:8765"
                first = hvx_client._shared_poll_client(url)
                hvx_client.renew_host_clients(url)
                await asyncio.sleep(0)
                assert hvx_client._shared_poll_client(url) is not first
                assert await hvx_client.host_answers_on_new_connection(url) is True
        finally:
            await hvx_client.close_host_clients()

    asyncio.run(run())
