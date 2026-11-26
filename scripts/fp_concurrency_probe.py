#!/usr/bin/env python3
"""并发顶同一个入口指纹。

用法：
  python3 scripts/fp_concurrency_probe.py --base-url http://127.0.0.1:8500 \
      --workers 16 [--db /path/to/投递台.db]

只验证一件事：去重窗内，相同指纹是否只留下一个事件号/一行。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib import request, parse
from http.cookiejar import CookieJar


def 计算指纹(body: dict) -> str:
    raw = "|".join([
        "canonical-v1",
        str(body.get("端点键") or "").strip(),
        str(body.get("事件类型") or "").strip(),
        str(body.get("载荷摘要") or "").strip(),
    ]).encode("utf-8")
    return "fp_" + hashlib.sha256(raw).hexdigest()[:24]


def make_opener(base: str, user: str, password: str):
    jar = CookieJar()
    opener = request.build_opener(request.HTTPCookieProcessor(jar))
    req = request.Request(
        base + parse.quote("/api/登录"),
        data=json.dumps({"账号": user, "密码": password}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(req, timeout=10) as resp:
        resp.read()
    return opener


def post_event(opener, base: str, body: dict, barrier: Barrier):
    barrier.wait(timeout=10)
    req = request.Request(
        base + parse.quote("/api/事件/入队"),
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode())
    except Exception as exc:  # noqa: BLE001 - probe needs report all worker outcomes
        return 0, {"错误": repr(exc)}


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--base-url", default="http://127.0.0.1:8500")
    p.add_argument("--user", default="admin")
    p.add_argument("--password", default="123456")
    p.add_argument("--workers", type=int, default=16)
    p.add_argument("--marker", default=f"probe-{int(time.time())}")
    p.add_argument("--db", default="")
    args = p.parse_args()

    body = {
        "事件类型": "chenhao.fp.http-race",
        "端点键": "ep-partner",
        "载荷摘要": f"辰号夹具键={args.marker}",
        "优先级": "紧急",
    }
    fp = 计算指纹(body)
    opener = make_opener(args.base_url.rstrip("/"), args.user, args.password)
    barrier = Barrier(args.workers)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        outcomes = list(pool.map(lambda _: post_event(opener, args.base_url.rstrip("/"), body, barrier), range(args.workers)))

    ids = sorted({(r.get("事件") or r).get("事件号") for _, r in outcomes if isinstance(r, dict) and (r.get("事件号") or r.get("事件"))})
    print("fingerprint:", fp)
    for i, (status, r) in enumerate(outcomes, 1):
        print(i, status, r.get("事件号"), r.get("去重动作"), r.get("窗剩余秒"), r.get("错误", ""))
    print("distinct_event_ids:", ids)

    if args.db:
        conn = sqlite3.connect(args.db)
        conn.row_factory = sqlite3.Row
        event_count = conn.execute("SELECT COUNT(*) AS c FROM 事件 WHERE 指纹=?", (fp,)).fetchone()["c"]
        active_count = conn.execute("SELECT COUNT(*) AS c FROM 指纹窗 WHERE 指纹=?", (fp,)).fetchone()["c"]
        print("db_event_rows:", event_count, "db_active_fp_rows:", active_count)
        if event_count != 1 or active_count != 1:
            print("RED: 去重窗内相同指纹留下多行", file=sys.stderr)
            return 1

    if len(ids) != 1:
        print("RED: 并发同指纹返回多个事件号", file=sys.stderr)
        return 1
    print("GREEN: 去重窗内相同指纹只留一行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
