"""asyncio front-end: the same API as ``Client``, with awaitable methods.

Each call runs the synchronous client in a worker thread, so the event loop
is never blocked and the SDK keeps zero dependencies::

    from cloudhpc.aio import AsyncClient
    c = AsyncClient(user_key, from_env=False)
    sims = await c.simulations.list(active=True)
    await c.storage.download("RUN/FDS.tar.gz", "/tmp")

Properties (``calls``, ``rate_limit``, ``base_url``...) are read directly.
"""

import asyncio
import functools
from typing import Any

from .client import Client


async def _run(fn, *args, **kwargs):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, functools.partial(fn, *args, **kwargs))


class _AsyncProxy:
    def __init__(self, target: Any):
        self._target = target

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._target, name)
        if callable(attr) and not name.startswith("_"):
            @functools.wraps(attr)
            async def call(*args, **kwargs):
                return await _run(attr, *args, **kwargs)
            return call
        return attr


class AsyncClient(_AsyncProxy):
    """Async wrapper of :class:`cloudhpc.Client` (same arguments)."""

    def __init__(self, *args: Any, **kwargs: Any):
        self.sync = Client(*args, **kwargs)
        super().__init__(self.sync)
        self.simulations = _AsyncProxy(self.sync.simulations)
        self.storage = _AsyncProxy(self.sync.storage)

    def __repr__(self) -> str:
        return f"<cloudhpc.aio.AsyncClient {self.sync.base_url}>"
