from __future__ import annotations

import hashlib
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

_TMP = tempfile.mkdtemp(prefix="fp-c-")
os.environ["数据目录"] = _TMP
os.environ["夹具目录"] = str(Path(__file__).resolve().parents[2] / "fixtures")

from app import db, seed  # noqa: E402
from app.services import 入队  # noqa: E402

WORKERS = 8


def 计算指纹(body: dict) -> str:
    raw = "|".join([
        "canonical-v1",
        str(body.get("端点键") or "").strip(),
        str(body.get("事件类型") or "").strip(),
        str(body.get("载荷摘要") or "").strip(),
    ]).encode("utf-8")
    return "fp_" + hashlib.sha256(raw).hexdigest()[:24]


@pytest.fixture()
def 独立库(tmp_path, monkeypatch):
    库 = tmp_path / "fp_c.db"
    monkeypatch.setattr(db, "库路径", 库)
    seed.初始化库()
    return 库


def test_丙_争用_八路同指纹同时入窗只留一行(独立库):
    body = {
        "事件类型": "chenhao.fp.race",
        "端点键": "ep-audit",
        "载荷摘要": "辰号夹具键=race-same",
        "优先级": "紧急",
    }
    fp = 计算指纹(body)
    barrier = Barrier(WORKERS)

    def worker():
        barrier.wait(timeout=10)
        return 入队.建事件(dict(body))

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        outcomes = [fut.result() for fut in [pool.submit(worker) for _ in range(WORKERS)]]

    event_ids = {r["事件号"] for r in outcomes}
    assert len(event_ids) == 1, f"并发同指纹产生多个事件号: {event_ids}"
    assert all(r["事件号"] == outcomes[0]["事件号"] for r in outcomes)

    with db.连接() as conn:
        event_count = conn.execute("SELECT COUNT(*) AS c FROM 事件 WHERE 指纹=?", (fp,)).fetchone()["c"] if {
            r["name"] for r in conn.execute("PRAGMA table_info(事件)").fetchall()
        } >= {"指纹"} else conn.execute("SELECT COUNT(*) AS c FROM 事件 WHERE 载荷摘要=?", (body["载荷摘要"],)).fetchone()["c"]
        active = conn.execute(
            "SELECT COUNT(*) AS c FROM 指纹窗 WHERE 指纹=? AND 仍在窗=1", (fp,)
        ).fetchone()["c"] if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='指纹窗'"
        ).fetchone() else 0

    assert event_count == 1
    assert active == 1
