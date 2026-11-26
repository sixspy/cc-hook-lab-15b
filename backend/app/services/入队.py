from __future__ import annotations

import sqlite3
import uuid

from app.db import 连接
from app.services import 校验, 指纹, 时间


def _折叠返回(conn, snap: sqlite3.Row, t: str) -> dict:
    """窗内重复不建第二行，只把命中叠到首行和指纹快照上。"""
    fp = snap["指纹"]
    eid = snap["事件号"]
    remaining = 指纹.剩余秒(snap["窗截止时"], t)
    hits = int(snap["命中次数"] or 1) + 1
    text = f"窗内折叠为一行；指纹 {fp}，窗剩余 {remaining} 秒"

    conn.execute(
        "UPDATE 指纹窗 SET 命中次数=?, 末次入队时=? WHERE 指纹=?",
        (hits, t, fp),
    )
    conn.execute(
        "UPDATE 事件 SET 折叠次数=?, 末次命中时=?, 更新时=?, 去重文案=? WHERE 事件号=?",
        (hits, t, t, text, eid),
    )
    conn.execute(
        "INSERT INTO 操作留痕(时刻,操作,事件号,详情) VALUES (?,?,?,?)",
        (t, "指纹窗内折叠", eid, f"{fp} 第{hits}次命中，未写第二行"),
    )
    conn.commit()

    row = dict(conn.execute("SELECT * FROM 事件 WHERE 事件号=?", (eid,)).fetchone())
    row.update({
        "重复": True,
        "是否重复": True,
        "duplicate": True,
        "折叠": True,
        "folded": True,
        "deduplicated": True,
        "窗内折叠": True,
        "新行": False,
        "is_new": False,
        "去重动作": "窗内折叠",
        "dedupe_action": "folded_in_window",
        "去重结果": "窗内折叠为一行",
        "去重文案": text,
        "message": text,
        "窗剩余秒": remaining,
        "window_remaining_seconds": remaining,
        "remaining_seconds": remaining,
        "命中次数": hits,
        "fingerprint": fp,
        "fp": fp,
    })
    return row


def _归档过窗快照(conn, snap: sqlite3.Row, t: str) -> None:
    fp = snap["指纹"]
    eid = snap["事件号"]
    conn.execute(
        """
        INSERT INTO 指纹归档(
          指纹,事件号,端点键,事件类型,窗起始时,窗截止时,命中次数,首次入队时,末次入队时,归档时
        ) VALUES (?,?,?,?,?,?,?,?,?,?)
        """,
        (
            fp, eid, snap["端点键"], snap["事件类型"], snap["窗起始时"], snap["窗截止时"],
            snap["命中次数"], snap["首次入队时"], snap["末次入队时"], t,
        ),
    )
    conn.execute(
        """
        UPDATE 事件
           SET 窗内=0, 指纹角色='过窗旧行',
               去重文案='过窗可再入：旧指纹已进只读归档，本次另起新行', 更新时=?
         WHERE 事件号=?
        """,
        (t, eid),
    )
    conn.execute("DELETE FROM 指纹窗 WHERE 指纹=?", (fp,))


def 建事件(body: dict) -> dict:
    类型 = 校验.非空("事件类型", body.get("事件类型"))
    端点键 = 校验.非空("端点键", body.get("端点键"))
    摘要 = str(body.get("载荷摘要") or "")
    优先级 = str(body.get("优先级") or "普通")
    指定事件号 = str(body.get("事件号") or "").strip()
    事件号 = 指定事件号 or f"EVT-{uuid.uuid4().hex[:10]}"
    t = 时间.此刻()

    # 指纹必须在入口、在任何投递回执之前算定；它只由入口事件字段决定。
    fp = 指纹.计算指纹(body)

    conn = 连接()
    try:
        ep = conn.execute("SELECT * FROM 投递端点 WHERE 端点键=?", (端点键,)).fetchone()
        if not ep:
            raise ValueError("端点不存在")
        if int(ep["启用"]) != 1:
            raise ValueError("端点已停用，拒绝入队")
        if 指定事件号 and conn.execute("SELECT 1 FROM 事件 WHERE 事件号=?", (事件号,)).fetchone():
            raise ValueError("事件号已存在")

        window = 指纹.去重窗秒(conn)
        窗起 = t
        窗止 = 指纹.加秒(t, window)

        # 指纹主键是争用终点：ON CONFLICT DO NOTHING + rowcount 让并发第二路拿不到新行资格。
        cur = conn.execute(
            """
            INSERT INTO 指纹窗(
              指纹,事件号,端点键,事件类型,窗起始时,窗截止时,仍在窗,命中次数,首次入队时,末次入队时
            ) VALUES (?,?,?,?,?,?,1,1,?,?)
            ON CONFLICT(指纹) DO NOTHING
            """,
            (fp, 事件号, 端点键, 类型, 窗起, 窗止, t, t),
        )

        action = "窗内新行"
        if cur.rowcount == 0:
            snap = conn.execute("SELECT * FROM 指纹窗 WHERE 指纹=?", (fp,)).fetchone()
            if not snap:
                # 理论上不会发生：rowcount=0 必为冲突。保留兜底，避免静默假绿。
                raise sqlite3.IntegrityError("指纹快照写入冲突后未读到窗内行")

            if str(snap["窗截止时"]) > t:
                return _折叠返回(conn, snap, t)

            # 过窗：旧代只读归档，入口快照表改绑新事件；同一指纹因此可以再入。
            _归档过窗快照(conn, snap, t)
            action = "过窗新行"
            cur = conn.execute(
                """
                INSERT INTO 指纹窗(
                  指纹,事件号,端点键,事件类型,窗起始时,窗截止时,仍在窗,命中次数,首次入队时,末次入队时
                ) VALUES (?,?,?,?,?,?,1,1,?,?)
                """,
                (fp, 事件号, 端点键, 类型, 窗起, 窗止, t, t),
            )
            if cur.rowcount != 1:
                raise sqlite3.IntegrityError("过窗指纹重入快照失败")

        if action == "过窗新行":
            role = "过窗新行"
            text = "过窗可再入：旧指纹已归档，本次为新行"
        else:
            role = "窗内主行"
            text = f"窗内首行；相同指纹在 {window} 秒窗内折叠为一行"

        conn.execute(
            """
            INSERT INTO 事件(
              事件号,事件类型,端点键,载荷摘要,优先级,状态,入队时,更新时,
              指纹,指纹算法,指纹角色,窗内,窗起始时,窗截止时,主事件号,
              折叠次数,末次命中时,去重文案
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,1,?,?)
            """,
            (
                事件号, 类型, 端点键, 摘要, 优先级, "待投", t, t,
                fp, 指纹.算法版本, role, 窗起, 窗止, "",
                t, text,
            ),
        )
        conn.execute(
            "INSERT INTO 操作留痕(时刻,操作,事件号,详情) VALUES (?,?,?,?)",
            (t, "入队", 事件号, f"{类型} · 指纹 {fp} · {action}"),
        )
        conn.commit()

        row = dict(conn.execute("SELECT * FROM 事件 WHERE 事件号=?", (事件号,)).fetchone())
        remaining = 指纹.剩余秒(窗止, t)
        is_expired = action == "过窗新行"
        row.update({
            "重复": False,
            "是否重复": False,
            "duplicate": False,
            "折叠": False,
            "folded": False,
            "deduplicated": False,
            "窗内折叠": False,
            "新行": True,
            "is_new": True,
            "去重动作": action,
            "dedupe_action": "new_after_window" if is_expired else "new_in_window",
            "去重结果": text,
            "去重文案": text,
            "message": text,
            "窗剩余秒": remaining,
            "window_remaining_seconds": remaining,
            "remaining_seconds": remaining,
            "命中次数": 1,
            "fingerprint": fp,
            "fp": fp,
        })
        return row
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
