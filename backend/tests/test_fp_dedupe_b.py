from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

_TMP = tempfile.mkdtemp(prefix="fp-b-")
os.environ["数据目录"] = _TMP
os.environ["夹具目录"] = str(Path(__file__).resolve().parents[2] / "fixtures")

from app import db, seed  # noqa: E402
from app.services import 互证, 签名目录  # noqa: E402

FP = "fp_b_reconcile_shadow"
MAIN = "EVT-FP-B-MAIN"
SHADOW = "EVT-FP-B-SHADOW"


@pytest.fixture()
def 带两行影子的库(tmp_path, monkeypatch):
    库 = tmp_path / "fp_b.db"
    monkeypatch.setattr(db, "库路径", 库)
    seed.初始化库()
    with db.连接() as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(事件)").fetchall()}
        if "指纹" not in cols:
            conn.execute("ALTER TABLE 事件 ADD COLUMN 指纹 TEXT NOT NULL DEFAULT ''")
        t = "2026-11-27T03:00:00Z"
        # 模拟未加指纹闸时留下的两行：同指纹、同窗、不同事件号。
        for eid in (MAIN, SHADOW):
            conn.execute(
                "INSERT INTO 事件(事件号,事件类型,端点键,载荷摘要,优先级,状态,入队时,更新时,指纹) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (eid, "chenhao.fp.shadow", "ep-billing", "辰号对账=shadow", "普通", "待投", t, t, FP),
            )
        conn.commit()
    return 库


def test_乙_对账把第二行识别为窗内影子而不是新事件(带两行影子的库):
    report = 互证.跑一次()

    fp_report = report.get("指纹去重") or {}
    assert fp_report.get("影子行数") == 1
    assert fp_report.get("窗内只留一行") is False
    assert fp_report.get("误标新事件数", 1) == 0

    classifications = {
        x["事件号"]: x
        for x in fp_report.get("事件对账", [])
        if x.get("指纹") == FP
    }
    assert classifications[MAIN]["指纹角色"] in {"窗内主行", "新事件", "窗内新行"}
    assert classifications[SHADOW]["指纹角色"] == "窗内影子"
    assert classifications[SHADOW].get("是否新事件") is False

    detail = 签名目录.事件一条(SHADOW)
    assert detail["指纹角色"] == "窗内影子"
    assert detail.get("主事件号") == MAIN
    assert "影子" in str(detail.get("去重文案") or "")

    all_rows = 签名目录.事件列表()
    assert SHADOW in {r["事件号"] for r in all_rows}, "读服务默认仍应能读到并展示影子角色"
    queue_rows = 签名目录.事件列表(含影子=False)
    assert SHADOW not in {r["事件号"] for r in queue_rows}, "队列折叠读法不能把影子当新卡片"
