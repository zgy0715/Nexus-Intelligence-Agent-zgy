"""pytest 根配置：把 backend/ 加入 sys.path，保证 `import nia` 在任何 cwd 下可用。

测试全部离线运行：不依赖 MySQL / Redis / DeepSeek / 外网 DNS
（需要解析的地方用 monkeypatch 替换 ``url_safety._resolve_host``）。
"""

from __future__ import annotations

import sys
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))


import pytest


@pytest.fixture(autouse=True)
def _offline_defaults(monkeypatch):
    """离线测试默认值：关闭异步索引/统一队列等依赖真实 MySQL 的后台行为。"""
    from nia.utils.config import Config
    from nia.services import slots, task_registry

    monkeypatch.setattr(Config, "INDEX_ASYNC", False)
    monkeypatch.setattr(Config, "CRAWL_PROXY_URL", "")
    slots.reset()
    # 测试里 task_registry 的 DB 写入不应落到真实 MySQL
    monkeypatch.setattr(task_registry, "_get_db", lambda: (_ for _ in ()).throw(RuntimeError("offline")))
    try:
        yield
    finally:
        slots.reset()
