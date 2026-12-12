# -*- coding: utf-8 -*-
"""出站锁定规则 · 出站签发账册 ↔ 桶册登记 ↔ 分片会话。

有效出站票（票面状态仍在生效）落在某桶承载的对象上时，该桶的正式主行必须
保持已出站状态：拒绝退回草稿，同时关闭该桶的新分片写入入口。三页——
出站签发账册、桶册登记列表、分片会话详情——共用同一套判定，避免同一只桶
在不同页面呈现互相矛盾的状态。

判定链（桶代号 ← 对象键 ← 会话 ← ETag链 ← 合并完成 ← 出站签发）：

* ``bucket_book`` 行拿到 ``outbound_lock`` 标记（有效 / 无）。
* 有效锁定下的桶主行状态不得为草稿类状态（``DRAFT_STATES``）。
* 会话详情 ``new_shard_open`` 只有在该桶未被锁定时才为真。
* 票面依规作废（``VOID_TICKET_STATES``）后锁定解除，退回草稿才放开。

所有读判定都接受一个可选 ``conn``，便于调用方放进 ``BEGIN IMMEDIATE``
事务里做「先读后写」，从而把并发草稿回写串行化。
"""
from __future__ import annotations

import sqlite3
from typing import Any

# 出站票据面已依规作废的状态：一旦落到这些状态，锁定解除，可退回草稿。
VOID_TICKET_STATES = frozenset({"已过期", "已中止", "缺口", "摘要不符", "尺寸越界", "失败"})
# 草稿类桶状态：有效出站票下严禁写回。
DRAFT_STATES = frozenset({"草稿"})
# 链路异常状态：出现即视为出站链路已断，不再构成锁定。
BROKEN_STATES = frozenset({"已过期", "已中止", "缺口", "摘要不符", "尺寸越界", "失败"})

LOCK_REASON_VALID = "有效出站票锁定：该桶承载已出站对象，拒绝退回草稿并关闭新分片入口"
LOCK_REASON_EMPTY = "无有效出站票"


def _rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def ticket_state(status: str | None) -> str:
    """票面是否仍在生效：只有明确作废的状态才失效。"""
    text = str(status or "").strip()
    return "已作废" if text in VOID_TICKET_STATES else "有效"


def _active_tickets(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """所有票面仍有效、且链路完整的出站票据，附上承载对象的桶代号。"""
    rows = _rows(
        conn,
        "SELECT s.id AS sign_id, s.sign_no, s.merge_no, s.ticket, s.status AS sign_status, "
        "m.chain_no, m.status AS merge_status, e.session_no, e.status AS chain_status, "
        "ss.bucket_code, ss.object_key, ss.status AS session_status "
        "FROM outbound_sign s "
        "LEFT JOIN merge_complete m ON m.merge_no = s.merge_no "
        "LEFT JOIN etag_chain e ON e.chain_no = m.chain_no "
        "LEFT JOIN shard_session ss ON ss.session_no = e.session_no",
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        if ticket_state(row.get("sign_status")) != "有效":
            continue
        bucket = str(row.get("bucket_code") or "").strip()
        if not bucket:
            continue
        if any(str(row.get(key) or "") in BROKEN_STATES for key in ("merge_status", "chain_status", "session_status")):
            continue
        row["bucket_code"] = bucket
        out.append(row)
    return out


def _lock_map(conn: sqlite3.Connection) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    tickets = _active_tickets(conn)
    locked: dict[str, dict[str, Any]] = {}
    for ticket in tickets:
        locked.setdefault(ticket["bucket_code"], ticket)
    return locked, tickets


def locked_buckets(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """桶代号 → 生效中的出站票摘要。"""
    return _lock_map(conn)[0]


def bucket_lock_state(row: dict[str, Any], locked: dict[str, dict[str, Any]]) -> dict[str, Any]:
    code = str(row.get("bucket_code") or "")
    ticket = locked.get(code)
    if ticket:
        return {
            "outbound_lock": "有效",
            "lock_reason": LOCK_REASON_VALID,
            "lock_sign_no": str(ticket.get("sign_no") or ""),
            "lock_ticket": str(ticket.get("ticket") or ""),
            "new_shard_open": False,
            "draft_rejected": True,
        }
    return {
        "outbound_lock": "无",
        "lock_reason": LOCK_REASON_EMPTY,
        "lock_sign_no": "",
        "lock_ticket": "",
        "new_shard_open": True,
        "draft_rejected": False,
    }


def annotate_bucket(row: dict[str, Any], locked: dict[str, dict[str, Any]]) -> dict[str, Any]:
    item = dict(row)
    item.update(bucket_lock_state(item, locked))
    return item


def annotate_session(row: dict[str, Any], locked: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """分片会话详情：桶级锁 + 会话自身状态共同决定新分片入口是否关闭。"""
    item = dict(row)
    lock = bucket_lock_state(item, locked)
    item.update(lock)
    status = str(item.get("status") or "")
    session_open = lock["new_shard_open"] and status not in {"已合并", "已签发", "已完成", "已过期", "已中止"}
    item["new_shard_open"] = bool(session_open)
    if not lock["new_shard_open"]:
        item["new_shard_state"] = "已出站锁定"
        item["new_shard_reason"] = LOCK_REASON_VALID
    elif not session_open:
        item["new_shard_state"] = "会话关闭"
        item["new_shard_reason"] = "会话状态不可继续落盘"
    else:
        item["new_shard_state"] = "可开新分片"
        item["new_shard_reason"] = "未锁定"
    return item


def guard_bucket_status(conn: sqlite3.Connection, bucket_code: str, status: str) -> None:
    """有效出站票下拒绝对该桶的草稿回写。"""
    if str(status or "") not in DRAFT_STATES:
        return
    ticket = locked_buckets(conn).get(str(bucket_code or ""))
    if ticket:
        raise ValueError(
            LOCK_REASON_VALID
            + "（出站票 " + str(ticket.get("ticket") or ticket.get("sign_no") or "") + "）"
        )


def guard_session_open(conn: sqlite3.Connection, bucket_code: str) -> None:
    """有效出站票下拒绝为该桶新开分片会话 / 新分片写入入口。"""
    ticket = locked_buckets(conn).get(str(bucket_code or ""))
    if ticket:
        raise ValueError(
            "有效出站票锁定：该桶已出站，关闭新分片入口"
            + "（出站票 " + str(ticket.get("ticket") or ticket.get("sign_no") or "") + "）"
        )


def release_link_map(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """签发号 → 其承载对象的桶代号与链路状态。"""
    rows = _rows(
        conn,
        "SELECT s.sign_no, m.merge_no, m.status AS merge_status, e.chain_no, e.status AS chain_status, "
        "ss.bucket_code, ss.session_no, ss.status AS session_status "
        "FROM outbound_sign s "
        "LEFT JOIN merge_complete m ON m.merge_no = s.merge_no "
        "LEFT JOIN etag_chain e ON e.chain_no = m.chain_no "
        "LEFT JOIN shard_session ss ON ss.session_no = e.session_no",
    )
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = str(row.get("sign_no") or "")
        if key and key not in out:
            out[key] = row
    return out


def annotate_release(
    row: dict[str, Any],
    locked: dict[str, dict[str, Any]],
    links: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """出站签发账册行：补上票面有效性、承载桶与桶主行状态，供三页对账。"""
    item = dict(row)
    item["ticket_state"] = ticket_state(item.get("status"))
    link = (links or {}).get(str(item.get("sign_no") or "")) or {}
    bucket = str(link.get("bucket_code") or "")
    if bucket:
        item["bucket_code"] = bucket
    item["merge_status"] = link.get("merge_status")
    item["chain_status"] = link.get("chain_status")
    item["session_status"] = link.get("session_status")
    ticket = locked.get(bucket) if bucket else None
    item["outbound_lock"] = "有效" if ticket else "无"
    item["lock_reason"] = LOCK_REASON_VALID if ticket else LOCK_REASON_EMPTY
    return item


def reconcile(conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    """对账：出站票主行与其锁定的桶主行状态必须一致。

    返回两类漏洞：
    * ``valid_ticket_draft_bucket``：票面仍有效，桶主行却是草稿（失败测甲）。
    * ``session_counts_locked_bucket``：分片会话详情把违规草稿桶算成可开新分片（失败测乙）。
    """
    owns = conn is None
    conn = conn or _connect()
    try:
        locked, tickets = _lock_map(conn)
        buckets = _rows(conn, "SELECT * FROM bucket_book ORDER BY id")
        sessions = _rows(conn, "SELECT * FROM shard_session ORDER BY id")
    finally:
        if owns:
            conn.close()

    bucket_status = {str(b.get("bucket_code") or ""): str(b.get("status") or "") for b in buckets}
    shadow = []
    for bucket in buckets:
        code = str(bucket.get("bucket_code") or "")
        ticket = locked.get(code)
        if ticket and str(bucket.get("status") or "") in DRAFT_STATES:
            shadow.append(
                {
                    "bucket_code": code,
                    "bucket_id": bucket.get("id"),
                    "bucket_status": bucket.get("status"),
                    "sign_no": ticket.get("sign_no"),
                    "ticket": ticket.get("ticket"),
                    "kind": "出站锁定下桶主行诡写草稿",
                }
            )
    session_leaks = []
    for session in sessions:
        detail = annotate_session(session, locked)
        code = str(detail.get("bucket_code") or "")
        if code in locked and detail.get("new_shard_open"):
            session_leaks.append(
                {
                    "session_no": detail.get("session_no"),
                    "bucket_code": code,
                    "status": detail.get("status"),
                    "kind": "违规退回草稿桶仍暴露新分片入口",
                }
            )
    return {
        "ok": not shadow and not session_leaks,
        "active_tickets": len({str(t.get("sign_no") or "") for t in tickets}),
        "locked_buckets": sorted(locked.keys()),
        "valid_ticket_draft_bucket": shadow,
        "session_counts_locked_bucket": session_leaks,
        "ticket_bucket_reconciled": [
            {
                "sign_no": ticket.get("sign_no"),
                "ticket": ticket.get("ticket"),
                "bucket_code": code,
                "bucket_status": bucket_status.get(code, ""),
                "ticket_state": "有效",
            }
            for code, ticket in sorted(locked.items())
        ],
    }


def _connect():
    from db import connect

    return connect()
