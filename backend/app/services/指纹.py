from __future__ import annotations

import hashlib
import os
from datetime import datetime, timedelta, timezone
from typing import Any

from app.db import 连接

算法版本 = "sha256:canonical-v1"
默认去重窗秒 = 300
配置键 = ("指纹去重窗秒", "去重窗秒", "指纹窗秒")
骨签 = "去重窗内相同指纹只留一行"


def 计算指纹(body: dict | None) -> str:
    """在入口计算指纹。

    事件号是每次受理的身份，不参与指纹；同一端点、类型与载荷摘要才判为相同指纹。
    投递尝试/回执签名是投递阶段的另一组值，不能拿来做入口去重。
    """
    body = body or {}
    endpoint = str(body.get("端点键") or body.get("endpoint") or "").strip()
    event_type = str(body.get("事件类型") or body.get("type") or "").strip()
    summary = str(body.get("载荷摘要") or body.get("payload_hash") or body.get("摘要") or "").strip()
    canonical = "|".join(["canonical-v1", endpoint, event_type, summary])
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
    return f"fp_{digest}"


def 解析时刻(value: str | datetime | None) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    text = str(value or "").strip()
    if not text:
        return datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        dt = datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def 格式化时刻(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def 加秒(value: str | datetime, seconds: int) -> str:
    return 格式化时刻(解析时刻(value) + timedelta(seconds=max(0, int(seconds))))


def 剩余秒(截止时: str | datetime | None, now: str | datetime | None = None) -> int:
    if not 截止时:
        return 0
    delta = 解析时刻(截止时) - 解析时刻(now)
    return max(0, int(delta.total_seconds()))


def 去重窗秒(conn=None) -> int:
    env_value = os.environ.get("指纹去重窗秒") or os.environ.get("去重窗秒") or os.environ.get("指纹窗秒")
    if env_value not in (None, ""):
        try:
            return max(0, int(float(env_value)))
        except ValueError:
            return 默认去重窗秒

    own_conn = conn is None
    if own_conn:
        conn = 连接()
    try:
        for key in 配置键:
            row = conn.execute("SELECT 值 FROM 签名规 WHERE 键=?", (key,)).fetchone()
            if row and str(row["值"]).strip():
                return max(0, int(float(row["值"])))
    except Exception:
        # 初始化早期或极简测试库没有签名规时，仍保证入口可工作。
        return 默认去重窗秒
    finally:
        if own_conn:
            conn.close()
    return 默认去重窗秒


def 预览(body: dict | None, now: str | datetime | None = None, conn=None) -> dict[str, Any]:
    """入口旁的只读预览：给页面显示指纹与窗剩余，不承担写入锁。"""
    fp = 计算指纹(body)
    current = 解析时刻(now)
    window = 去重窗秒(conn)
    own_conn = conn is None
    if own_conn:
        conn = 连接()
    try:
        snap = conn.execute("SELECT * FROM 指纹窗 WHERE 指纹=?", (fp,)).fetchone()
        if snap and str(snap["窗截止时"]) > 格式化时刻(current):
            remaining = 剩余秒(snap["窗截止时"], current)
            return {
                "指纹": fp,
                "算法": 算法版本,
                "去重窗秒": window,
                "仍在窗内": True,
                "窗剩余秒": remaining,
                "关联事件号": snap["事件号"],
                "命中次数": int(snap["命中次数"] or 1),
                "去重动作": "窗内折叠",
                "去重文案": f"窗内折叠为一行；窗剩余 {remaining} 秒",
            }
        return {
            "指纹": fp,
            "算法": 算法版本,
            "去重窗秒": window,
            "仍在窗内": False,
            "窗剩余秒": 0 if not snap else 剩余秒(snap["窗截止时"], current),
            "关联事件号": snap["事件号"] if snap else "",
            "去重动作": "可入新行" if not snap else "过窗新行",
            "去重文案": "过窗可再入" if snap else "指纹首次出现，可入新行",
        }
    finally:
        if own_conn:
            conn.close()
