from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger(__name__)

Handler = Callable[[Any], Awaitable[None]]


class EventBus:
    """Lightweight in-process async pub/sub event bus."""

    def __init__(self) -> None:
        self._subscribers: dict[str, list[Handler]] = defaultdict(list)

    def subscribe(self, topic: str, handler: Handler) -> None:
        if handler not in self._subscribers[topic]:
            self._subscribers[topic].append(handler)

    def unsubscribe(self, topic: str, handler: Handler) -> None:
        if topic in self._subscribers:
            try:
                self._subscribers[topic].remove(handler)
            except ValueError:
                pass

    async def publish(self, topic: str, payload: Any) -> None:
        handlers = list(self._subscribers.get(topic, ()))
        for handler in handlers:
            try:
                res = handler(payload)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                logger.exception("Unhandled error in EventBus handler for topic=%s", topic)
