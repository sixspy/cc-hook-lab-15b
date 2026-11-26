#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from http.cookiejar import CookieJar
from urllib import parse, request

BASE = os.environ.get("VERIFY_BASE", "http://127.0.0.1:8515").rstrip("/")
DB = os.environ.get("VERIFY_DB", "/tmp/fp-live-db/投递台.db")
jar = CookieJar()
opener = request.build_opener(request.HTTPCookieProcessor(jar))


def call(path, data=None):
    url = BASE + parse.quote(path, safe="/?=&")
    if data is None:
        req = request.Request(url)
    else:
        req = request.Request(
            url,
            data=json.dumps(data, ensure_ascii=False).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
    with opener.open(req, timeout=20) as resp:
        raw = resp.read().decode()
        return resp.status, json.loads(raw) if raw else {}


def html(path):
    return opener.open(BASE + parse.quote(path, safe="/?=&"), timeout=10).read().decode()


def main() -> int:
    _, login = call("/api/登录", {"账号": "admin", "密码": "123456"})
    assert login.get("ok") is True

    marker = f"live-{int(time.time())}"
    body = {
        "事件类型": "chenhao.live.fp",
        "端点键": "ep-billing",
        "载荷摘要": f"辰号活体验收={marker}",
        "优先级": "普通",
    }
    _, first = call("/api/事件/入队", body)
    _, second = call("/api/事件/入队", body)
    assert first["事件号"] == second["事件号"]
    assert second["去重动作"] == "窗内折叠"
    print("sequential:", first["事件号"], second["去重文案"])

    conn = sqlite3.connect(DB)
    conn.execute("UPDATE 指纹窗 SET 窗截止时='2000-01-01T00:00:00Z' WHERE 指纹=?", (first["指纹"],))
    conn.commit()
    conn.close()

    _, after = call("/api/事件/入队", body)
    assert after["事件号"] != first["事件号"]
    assert after["去重动作"] == "过窗新行"
    print("window-pass:", after["事件号"], after["去重文案"])

    _, detail = call("/api/事件/" + after["事件号"])
    assert detail["指纹"] == first["指纹"]
    assert detail["去重动作"] == "过窗新行"

    _, delivered = call("/api/投递", {"事件号": after["事件号"]})
    assert delivered["状态"] == "成功"

    fail_body = {
        "事件类型": "chenhao.live.fail",
        "端点键": "ep-billing",
        "载荷摘要": f"fail-{marker}",
        "优先级": "低",
    }
    _, failed_event = call("/api/事件/入队", fail_body)
    last = {}
    for _ in range(3):
        try:
            _, last = call("/api/投递", {"事件号": failed_event["事件号"], "强制失败": True})
        except Exception:
            break
    assert last.get("事件状态") == "死信"

    _, endpoints = call("/api/端点")
    _, attempts = call("/api/投递")
    _, dead = call("/api/死信")
    _, reconcile = call("/api/互证/跑", {})
    assert endpoints and attempts
    assert any(x["事件号"] == failed_event["事件号"] for x in dead)
    assert reconcile["指纹去重"]["影子行数"] == 0
    assert reconcile["是否全部对齐"] is True
    print("chain:", len(endpoints), "endpoints", len(attempts), "attempts", len(dead), "dead")
    print("reconcile:", reconcile["说明"])

    queue = html("/事件队列.html")
    for phrase in ["骨签：去重窗内相同指纹只留一行", "窗内折叠为一行", "过窗可再入", "指纹预览", "row-fingerprint"]:
        assert phrase in queue, phrase
    detail_page = html("/事件详情.html?事件号=" + first["事件号"])
    assert "detail-fp-card" in detail_page and "窗内折叠为一行" in detail_page
    assert "端点名册" in html("/端点名册.html")
    assert "HMAC" in html("/投递流水.html")
    assert "死信号" in html("/死信匣.html")
    reconcile_page = html("/投递互证.html")
    assert "fp-reconcile" in reconcile_page and "影子" in reconcile_page
    print("pages: queue/detail/endpoints/deliveries/dead-letter/reconcile GREEN")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AssertionError as exc:
        print("LIVE VERIFY RED:", exc, file=sys.stderr)
        raise
