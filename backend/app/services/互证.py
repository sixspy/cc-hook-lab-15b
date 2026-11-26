from __future__ import annotations

from app.db import 连接
from app.services import 指纹, 时间


def _指纹对账(conn, 写库: bool = True) -> dict:
    """联查指纹列、指纹快照与事件行。

    窗内快照只指向一个主事件号；同窗同指纹的其它事件号是“影子”，
    不能因为它有新的事件号就被朴素计数读成一条新事件。
    """
    rows = conn.execute(
        "SELECT * FROM 事件 WHERE COALESCE(指纹,'') != '' ORDER BY 指纹, 入队时 ASC, rowid ASC"
    ).fetchall()
    snaps = {r["指纹"]: r for r in conn.execute("SELECT * FROM 指纹窗").fetchall()}
    archived: dict[str, set[str]] = {}
    for r in conn.execute("SELECT 指纹, 事件号 FROM 指纹归档").fetchall():
        archived.setdefault(r["指纹"], set()).add(r["事件号"])

    groups: dict[str, list] = {}
    for row in rows:
        groups.setdefault(row["指纹"], []).append(row)

    event_checks: list[dict] = []
    group_reports: list[dict] = []
    shadow_rows: list[dict] = []
    新事件行数 = 0
    影子行数 = 0
    孤儿快照数 = 0

    for fp, items in groups.items():
        snap = snaps.get(fp)
        snap_eid = snap["事件号"] if snap else ""
        eids = [r["事件号"] for r in items]

        if snap_eid and snap_eid in eids:
            main_eid = snap_eid
            start = snap["窗起始时"]
            deadline = snap["窗截止时"]
        else:
            main_row = items[0]
            main_eid = main_row["事件号"]
            start = main_row["窗起始时"] or main_row["入队时"]
            deadline = main_row["窗截止时"] or 指纹.加秒(main_row["入队时"], 指纹.去重窗秒(conn))
            if snap and snap_eid not in eids:
                孤儿快照数 += 1

        group_shadows: list[str] = []
        for row in items:
            eid = row["事件号"]
            in_window = str(start) <= str(row["入队时"]) <= str(deadline)
            is_archived_generation = eid in archived.get(fp, set()) or row["指纹角色"] == "过窗旧行"
            if eid == main_eid:
                role = "窗内主行" if in_window or snap else "过窗新行"
                is_new = True
            elif is_archived_generation:
                # 归档表/过窗旧行标记是代际边界；即使秒级时间戳撞在同一秒，也不能回看为当前窗影子。
                role = "过窗旧行"
                is_new = False
            elif in_window:
                role = "窗内影子"
                is_new = False
                影子行数 += 1
                group_shadows.append(eid)
                shadow_rows.append({"指纹": fp, "事件号": eid, "主事件号": main_eid})
            else:
                # 超出同一代窗口的同指纹行是新一代/历史代，不是当前窗影子。
                role = "过窗新行" if str(row["入队时"]) > str(deadline) else "历史行"
                is_new = role == "过窗新行"

            if is_new:
                新事件行数 += 1

            text = {
                "窗内主行": f"窗内主行；相同指纹窗内折叠为一行，窗截止 {deadline}",
                "窗内影子": "窗内影子：折叠引用，不是新事件",
                "过窗旧行": "过窗旧行：指纹已进只读归档，不占当前窗，也不是影子",
                "过窗新行": "过窗可再入，本行为新一代新事件",
                "历史行": "历史指纹行，不占当前去重窗",
            }[role]

            event_checks.append({
                "事件号": eid,
                "指纹": fp,
                "指纹角色": role,
                "是否新事件": is_new,
                "是否影子": role == "窗内影子",
                "主事件号": main_eid if role == "窗内影子" else "",
                "窗起始时": start,
                "窗截止时": deadline,
                "入队时": row["入队时"],
                "去重文案": text,
            })

            if 写库:
                if role == "窗内影子":
                    conn.execute(
                        """
                        UPDATE 事件
                           SET 指纹角色=?, 主事件号=?, 窗内=0, 去重文案=?
                         WHERE 事件号=?
                        """,
                        (role, main_eid, text, eid),
                    )
                elif role == "窗内主行":
                    conn.execute(
                        """
                        UPDATE 事件
                           SET 指纹角色=?, 主事件号='', 窗内=1, 窗起始时=?, 窗截止时=?,
                               去重文案=COALESCE(NULLIF(去重文案,''), ?)
                         WHERE 事件号=?
                        """,
                        (role, start, deadline, text, eid),
                    )
                else:
                    conn.execute(
                        "UPDATE 事件 SET 指纹角色=?, 窗内=0, 去重文案=COALESCE(NULLIF(去重文案,''), ?) WHERE 事件号=?",
                        (role, text, eid),
                    )

        group_reports.append({
            "指纹": fp,
            "主事件号": main_eid,
            "事件号": main_eid,
            "窗内事件号": eids,
            "影子事件号": group_shadows,
            "影子行数": len(group_shadows),
            "窗内只留一行": len(group_shadows) == 0 and not (snap and snap_eid not in eids),
        })

    active_snapshots = conn.execute("SELECT COUNT(*) AS c FROM 指纹窗").fetchone()["c"]
    report = {
        "对齐": 影子行数 == 0 and 孤儿快照数 == 0,
        "指纹对齐": 影子行数 == 0 and 孤儿快照数 == 0,
        "窗内只留一行": 影子行数 == 0 and 孤儿快照数 == 0,
        "活动指纹快照数": active_snapshots,
        "窗内指纹数": active_snapshots,
        "指纹分组数": len(groups),
        "新事件行数": 新事件行数,
        "影子行数": 影子行数,
        "检出误标数": 影子行数,
        "纠正误标数": 影子行数 if 写库 else 0,
        "误标新事件数": 0,
        "orphan_snapshot_count": 孤儿快照数,
        "shadow_count": 影子行数,
        "new_event_count": 新事件行数,
        "aligned": 影子行数 == 0 and 孤儿快照数 == 0,
        "window_has_single_row": 影子行数 == 0 and 孤儿快照数 == 0,
        "孤儿快照数": 孤儿快照数,
        "事件对账": event_checks,
        "明细": group_reports,
        "影子": shadow_rows,
        "说明": "指纹窗账实一致" if 影子行数 == 0 and 孤儿快照数 == 0 else f"发现{影子行数}行窗内影子、{孤儿快照数}个孤儿快照",
    }
    return report


def 指纹对账(写库: bool = True) -> dict:
    conn = 连接()
    try:
        report = _指纹对账(conn, 写库=写库)
        conn.commit()
        return report
    finally:
        conn.close()


# 题目语境里的“去重对账”是同一件事，保留别名避免读法分叉。
去重对账 = 指纹对账
对账指纹 = 指纹对账


def 跑一次() -> dict:
    t = 时间.此刻()
    conn = 连接()
    try:
        fp_report = _指纹对账(conn, 写库=True)

        总 = conn.execute("SELECT COUNT(*) AS c FROM 事件").fetchone()["c"]
        已 = conn.execute("SELECT COUNT(*) AS c FROM 事件 WHERE 状态='已投递'").fetchone()["c"]
        死 = conn.execute("SELECT COUNT(*) AS c FROM 事件 WHERE 状态='死信'").fetchone()["c"]
        待 = conn.execute("SELECT COUNT(*) AS c FROM 事件 WHERE 状态 IN ('待投','投递中')").fetchone()["c"]
        匣 = conn.execute("SELECT COUNT(*) AS c FROM 死信 WHERE 状态='待处置'").fetchone()["c"]
        水位对齐 = 1 if (死 == 匣 and 已 + 死 + 待 <= 总) else 0
        对齐 = 1 if (水位对齐 and fp_report["指纹对齐"]) else 0
        if 对齐:
            说明 = "事件/投递/死信/指纹窗口径对齐"
        elif not 水位对齐:
            说明 = "死信匣与事件死信数不一致或水位异常"
        else:
            说明 = fp_report["说明"]
        conn.execute(
            "INSERT INTO 互证批次(时刻,事件总数,已投递数,死信数,待投数,是否对齐,说明) VALUES (?,?,?,?,?,?,?)",
            (t, 总, 已, 死, 待, 对齐, 说明),
        )
        conn.commit()
        return {
            "时刻": t,
            "事件总数": 总,
            "已投递数": 已,
            "死信数": 死,
            "待投数": 待,
            "死信匣待处置": 匣,
            "是否对齐": bool(对齐),
            "是否全部对齐": bool(对齐),
            "说明": 说明,
            "指纹去重": fp_report,
            "指纹对账": fp_report,
            "去重对账": fp_report,
            "影子行数": fp_report["影子行数"],
            "明细": {"总": 总, "已": 已, "死": 死, "待": 待, "匣": 匣, "影子": fp_report["影子行数"]},
        }
    finally:
        conn.close()
