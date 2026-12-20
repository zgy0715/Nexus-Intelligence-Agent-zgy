"""统一并发预算：Agent / 批量 / 单页 / 定时共用同一组执行槽位。"""

from __future__ import annotations

import threading

from nia.utils.config import Config

_lock = threading.Lock()
_active = 0


def limit() -> int:
    return max(1, int(Config.MAX_CONCURRENT_CRAWLS))


def active() -> int:
    with _lock:
        return _active


def try_acquire() -> bool:
    global _active
    with _lock:
        if _active >= limit():
            return False
        _active += 1
        return True


def release() -> None:
    global _active
    with _lock:
        _active = max(0, _active - 1)


def reset() -> None:
    global _active
    with _lock:
        _active = 0
