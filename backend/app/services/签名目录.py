from __future__ import annotations
from app.db import 连接
from app.services import 指纹
from app.services import 校验


def 签名规() -> dict:
    conn = 连接()
    try:
        rows = conn.execute("SELECT 键,值 FROM 签名规").fetchall()
        return {r["键"]: r["值"] for r in rows}
    finally:
        conn.close()


def 改签名规(body: dict) -> dict:
    conn = 连接()
    try:
        for k, v in body.items():
            键 = 校验.非空("键", k)
            值 = 校验.非空("值", v)
            conn.execute(
                "INSERT INTO 签名规(键,值) VALUES (?,?) ON CONFLICT(键) DO UPDATE SET 值=excluded.值",
                (键, 值),
            )
        conn.commit()
        return 签名规()
    finally:
        conn.close()


def 概览() -> dict:
    conn = 连接()
    try:
        def c(sql):
            return conn.execute(sql).fetchone()[0]
        return {
            "端点数": c("SELECT COUNT(*) FROM 投递端点"),
            "启用端点": c("SELECT COUNT(*) FROM 投递端点 WHERE 启用=1"),
            "事件总数": c("SELECT COUNT(*) FROM 事件"),
            "待投": c("SELECT COUNT(*) FROM 事件 WHERE 状态='待投'"),
            "投递中": c("SELECT COUNT(*) FROM 事件 WHERE 状态='投递中'"),
            "已投递": c("SELECT COUNT(*) FROM 事件 WHERE 状态='已投递'"),
            "死信": c("SELECT COUNT(*) FROM 事件 WHERE 状态='死信'"),
            "尝试数": c("SELECT COUNT(*) FROM 投递尝试"),
            "死信匣": c("SELECT COUNT(*) FROM 死信 WHERE 状态='待处置'"),
            "签名规": 签名规(),
        }
    finally:
        conn.close()


def _丰富事件行(conn, row) -> dict:
    d = dict(row)
    fp = d.get("指纹") or ""
    d.setdefault("指纹", "")
    d.setdefault("指纹角色", "历史行")
    d.setdefault("主事件号", "")
    d.setdefault("折叠次数", 1)
    d.setdefault("去重文案", "")
    d.setdefault("窗截止时", "")
    d["含影子"] = d.get("指纹角色") == "窗内影子"

    if not fp:
        d["仍在窗"] = False
        d["窗剩余秒"] = 0
        d.setdefault("去重动作", "无指纹")
        d.update({"fingerprint": "", "fp": "", "window_remaining_seconds": 0})
        return d

    snap = conn.execute("SELECT * FROM 指纹窗 WHERE 指纹=?", (fp,)).fetchone()
    if snap and str(snap["窗截止时"]) > 指纹.格式化时刻(指纹.解析时刻(None)):
        remaining = 指纹.剩余秒(snap["窗截止时"])
        hits = int(snap["命中次数"] or d.get("折叠次数") or 1)
        d["仍在窗"] = True
        d["窗剩余秒"] = remaining
        d["折叠次数"] = hits
        if d.get("指纹角色") == "窗内影子":
            d["去重动作"] = "窗内影子"
            d["去重文案"] = d.get("去重文案") or "窗内影子：折叠引用，不是新事件"
        elif d.get("指纹角色") == "过窗新行":
            d["去重动作"] = "过窗新行"
            d["新行"] = True
            d["去重文案"] = d.get("去重文案") or "过窗可再入，本次为新行"
        elif hits > 1:
            d["去重动作"] = "窗内折叠"
            d["窗内折叠"] = True
            d["重复"] = True
            d["去重文案"] = d.get("去重文案") or f"窗内折叠为一行 ×{hits}；剩余 {remaining} 秒"
        else:
            d["去重动作"] = "窗内新行"
            d["窗内折叠"] = False
            d["重复"] = False
            d["去重文案"] = d.get("去重文案") or f"窗内首行；剩余 {remaining} 秒"
    else:
        d["仍在窗"] = False
        d["窗剩余秒"] = 0
        if d.get("指纹角色") == "窗内影子":
            d["去重动作"] = "窗内影子"
            d["去重文案"] = d.get("去重文案") or "窗内影子：折叠引用，不是新事件"
        elif d.get("指纹角色") == "过窗旧行":
            d["去重动作"] = "过窗旧行"
            d["去重文案"] = d.get("去重文案") or "过窗可再入：旧指纹只读归档"
        elif d.get("指纹角色") == "过窗新行":
            d["去重动作"] = "过窗新行"
            d["去重文案"] = d.get("去重文案") or "过窗可再入，本次为新行"
        else:
            d["去重动作"] = "历史行"
            d["去重文案"] = d.get("去重文案") or "历史指纹行，不占当前窗"

    action_english = {
        "窗内折叠": "folded_in_window",
        "窗内新行": "new_in_window",
        "窗内影子": "shadow_reference",
        "过窗新行": "new_after_window",
        "过窗旧行": "archived_after_window",
        "历史行": "history",
        "无指纹": "none",
    }.get(d.get("去重动作"), "")
    d.update({
        "fingerprint": fp,
        "fp": fp,
        "window_remaining_seconds": d.get("窗剩余秒", 0),
        "dedupe_action": action_english,
        "duplicate": bool(d.get("重复", False)) or d.get("指纹角色") == "窗内影子",
        "folded": d.get("去重动作") == "窗内折叠",
        "is_shadow": d.get("指纹角色") == "窗内影子",
    })
    return d


def 事件列表(含影子: bool = True) -> list:
    conn = 连接()
    try:
        sql = "SELECT * FROM 事件"
        if not 含影子:
            sql += " WHERE COALESCE(指纹角色,'') != '窗内影子'"
        sql += " ORDER BY 入队时 DESC, rowid DESC"
        return [_丰富事件行(conn, r) for r in conn.execute(sql).fetchall()]
    finally:
        conn.close()


def 事件一条(事件号: str) -> dict | None:
    conn = 连接()
    try:
        row = conn.execute("SELECT * FROM 事件 WHERE 事件号=?", (事件号,)).fetchone()
        if not row:
            return None
        d = _丰富事件行(conn, row)
        d["尝试"] = [dict(x) for x in conn.execute(
            "SELECT * FROM 投递尝试 WHERE 事件号=? ORDER BY 投递时 DESC", (事件号,)
        ).fetchall()]
        dl = conn.execute("SELECT * FROM 死信 WHERE 事件号=?", (事件号,)).fetchone()
        d["死信"] = dict(dl) if dl else None
        if d.get("指纹"):
            d["指纹快照"] = dict(conn.execute(
                "SELECT * FROM 指纹窗 WHERE 指纹=?", (d["指纹"],)
            ).fetchone() or {})
            d["指纹归档"] = [dict(x) for x in conn.execute(
                "SELECT * FROM 指纹归档 WHERE 指纹=? ORDER BY 归档号 DESC", (d["指纹"],)
            ).fetchall()]
        return d
    finally:
        conn.close()


def 投递列表() -> list:
    conn = 连接()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM 投递尝试 ORDER BY 投递时 DESC LIMIT 200"
        ).fetchall()]
    finally:
        conn.close()


def 死信列表() -> list:
    conn = 连接()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM 死信 ORDER BY 入匣时 DESC").fetchall()]
    finally:
        conn.close()


def 端点列表() -> list:
    conn = 连接()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM 投递端点 ORDER BY 端点键").fetchall()]
    finally:
        conn.close()


def 互证列表() -> list:
    conn = 连接()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM 互证批次 ORDER BY 批次号 DESC LIMIT 50").fetchall()]
    finally:
        conn.close()
