from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

import pytest

# 与既有测试一致：每进程独立临时库，避免重复跑 pytest 时复用指纹窗状态。
_TMP = tempfile.mkdtemp(prefix="fp-a-")
os.environ["数据目录"] = _TMP
os.environ["夹具目录"] = str(Path(__file__).resolve().parents[2] / "fixtures")

from app import db, seed  # noqa: E402
from app.factory import create_app  # noqa: E402
from app.services import 入队, 互证  # noqa: E402


def 计算指纹(body: dict) -> str:
    """测试侧复现入口规范：端点、类型、载荷摘要共同决定指纹，事件号不参与。"""
    raw = "|".join([
        "canonical-v1",
        str(body.get("端点键") or "").strip(),
        str(body.get("事件类型") or "").strip(),
        str(body.get("载荷摘要") or "").strip(),
    ]).encode("utf-8")
    return "fp_" + hashlib.sha256(raw).hexdigest()[:24]


@pytest.fixture()
def 独立库(tmp_path, monkeypatch):
    库 = tmp_path / "fp_a.db"
    monkeypatch.setattr(db, "库路径", 库)
    seed.初始化库()
    return 库


def _同指纹体(标记: str = "辰号连送") -> dict:
    return {
        "事件类型": "chenhao.fp.probe",
        "端点键": "ep-billing",
        "载荷摘要": f"辰号夹具键={标记}-same",
        "优先级": "普通",
    }


def test_甲_同指纹连送两次窗内只留一行且返回折叠(独立库):
    body = _同指纹体()
    fp = 计算指纹(body)

    first = 入队.建事件(dict(body))
    second = 入队.建事件(dict(body))

    assert first["指纹"] == fp
    assert second["指纹"] == fp
    assert second["事件号"] == first["事件号"], "窗内第二次必须折叠回首行，不能给第二个事件号"
    assert second.get("重复") is True
    assert second.get("去重动作") == "窗内折叠"
    assert "窗内折叠为一行" in str(second.get("去重文案") or second.get("说明") or "")
    assert int(second.get("窗剩余秒") or 0) > 0

    with db.连接() as conn:
        rows = conn.execute("SELECT 事件号, 指纹 FROM 事件 WHERE 指纹=?", (fp,)).fetchall()
        active = conn.execute(
            "SELECT 事件号 FROM 指纹窗 WHERE 指纹=? AND 仍在窗=1", (fp,)
        ).fetchall()

    assert [r["事件号"] for r in rows] == [first["事件号"]]
    assert len(active) == 1


def test_甲_过窗后同指纹允许生成新行(独立库):
    body = _同指纹体("过窗")
    first = 入队.建事件(dict(body))
    folded = 入队.建事件(dict(body))
    assert folded["事件号"] == first["事件号"]

    fp = first["指纹"]
    with db.连接() as conn:
        conn.execute("UPDATE 指纹窗 SET 窗截止时=? WHERE 指纹=?", ("2000-01-01T00:00:00Z", fp))
        conn.commit()

    third = 入队.建事件(dict(body))

    assert third["事件号"] != first["事件号"]
    assert third.get("去重动作") == "过窗新行"
    assert "过窗可再入" in str(third.get("去重文案") or "")

    with db.连接() as conn:
        all_rows = conn.execute("SELECT 事件号 FROM 事件 WHERE 指纹=? ORDER BY rowid", (fp,)).fetchall()
        active = conn.execute("SELECT 事件号 FROM 指纹窗 WHERE 指纹=?", (fp,)).fetchall()
        archived = conn.execute("SELECT 事件号 FROM 指纹归档 WHERE 指纹=?", (fp,)).fetchall()

    assert [r["事件号"] for r in all_rows] == [first["事件号"], third["事件号"]]
    assert [r["事件号"] for r in active] == [third["事件号"]]
    assert [r["事件号"] for r in archived] == [first["事件号"]]

    # 秒级时间戳可能相同；归档代际必须阻止对账把旧代误判成窗内影子。
    fp_report = 互证.指纹对账()
    own = [x for x in fp_report["事件对账"] if x["指纹"] == fp]
    roles = {x["事件号"]: x["指纹角色"] for x in own}
    assert roles[first["事件号"]] == "过窗旧行"
    assert roles[third["事件号"]] in {"窗内主行", "过窗新行"}
    assert fp_report["影子行数"] == 0


def test_甲_api入口折叠与队列列表不是两套假绿(独立库):
    app = create_app()
    client = app.test_client()
    login = client.post("/api/登录", json={"账号": "admin", "密码": "123456"})
    assert login.status_code == 200

    body = _同指纹体("api-fake-green")
    r1 = client.post("/api/事件/入队", json=body)
    r2 = client.post("/api/事件/入队", json=body)
    assert r1.status_code == 200
    assert r2.status_code == 200
    first = r1.get_json()
    second = r2.get_json()
    assert second["事件号"] == first["事件号"]
    assert second["去重动作"] == "窗内折叠"

    queue = client.get("/api/事件").get_json()
    same = [r for r in queue if r.get("指纹") == first["指纹"]]
    assert len(same) == 1
    assert same[0]["事件号"] == first["事件号"]
    assert "窗内折叠为一行" in same[0]["去重文案"]

    # 影子读法必须显式带参才能看到；正常队列不把第二行影子当卡片。
    with_shadow = client.get("/api/事件?含影子=1").get_json()
    assert [r["事件号"] for r in with_shadow if r.get("指纹") == first["指纹"]] == [first["事件号"]]
