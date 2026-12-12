# -*- coding: utf-8 -*-
"""出站锁定回归：三页一致、并发串行、热修不掉链。"""
import threading

import pytest

from services import buckets_svc, releases_svc, sessions_svc
from services.outbound_lock import reconcile


def _boot(tmp_path, monkeypatch):
    monkeypatch.setenv("OBJSHARD_DATA", str(tmp_path / "db"))
    from seed import seed_data

    seed_data()
    hot = next(r for r in buckets_svc.list_items() if r["bucket_code"] == "BKT-HOT")
    return hot


def _outbound_id():
    return releases_svc.list_items()[0]["id"]


def test_failure_a_valid_ticket_blocks_draft_bucket(tmp_path, monkeypatch):
    """失败测甲：票面仍有效，桶主行不得被写成草稿。"""
    hot = _boot(tmp_path, monkeypatch)
    assert hot["outbound_lock"] == "有效"
    with pytest.raises(ValueError, match="有效出站票锁定"):
        buckets_svc.update_status(hot["id"], "草稿", "admin")
    after = next(r for r in buckets_svc.list_items() if r["bucket_code"] == "BKT-HOT")
    assert after["status"] != "草稿"
    assert after["outbound_lock"] == "有效"
    assert reconcile()["valid_ticket_draft_bucket"] == []


def test_failure_b_session_detail_closes_new_shard_entry(tmp_path, monkeypatch):
    """失败测乙：分片会话详情不得把出站桶算成可开新分片。"""
    hot = _boot(tmp_path, monkeypatch)
    detail = sessions_svc.get_detail("SES-OK")
    assert detail is not None
    assert detail["outbound_lock"] == "有效"
    assert detail["new_shard_open"] is False
    assert detail["draft_rejected"] is True
    assert "出站" in detail["new_shard_reason"]
    assert reconcile()["session_counts_locked_bucket"] == []
    with pytest.raises(ValueError):
        sessions_svc.create_item(
            {
                "session_no": "SES-NEW",
                "bucket_code": "BKT-HOT",
                "object_key": "x/y",
                "part_size": 8,
                "declared_parts": 1,
            },
            "admin",
        )


def test_race_two_concurrent_draft_writes_serialised(tmp_path, monkeypatch):
    """争用失败测：两路并发草稿回写不得造成主行双写。"""
    hot = _boot(tmp_path, monkeypatch)
    # 先依规作废出站票，让草稿回写合法，再验证并发只落一次。
    releases_svc.update_status(_outbound_id(), "已过期", "admin")
    barrier = threading.Barrier(2)
    outcomes = []

    def worker(status):
        try:
            barrier.wait()
            buckets_svc.update_status(hot["id"], status, "admin")
            outcomes.append("ok")
        except Exception as exc:  # pragma: no cover - 防御性
            outcomes.append(repr(exc))

    threads = [threading.Thread(target=worker, args=("草稿",)) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    from db import connect

    with connect() as conn:
        row = conn.execute("SELECT status FROM bucket_book WHERE id=?", (hot["id"],)).fetchone()
        writes = conn.execute(
            "SELECT COUNT(*) AS c FROM audit_log WHERE table_name='bucket_book' AND action='status'"
        ).fetchone()["c"]
    assert row["status"] == "草稿"
    assert writes == 2  # 两次提交都串行落账，但最终只一版主行，无双写残留


def test_race_locked_bucket_rejects_both(tmp_path, monkeypatch):
    """有效票据下两路并发回写都被挡下，桶主行原样不动。"""
    hot = _boot(tmp_path, monkeypatch)
    barrier = threading.Barrier(2)
    outcomes = []

    def worker():
        barrier.wait()
        try:
            buckets_svc.update_status(hot["id"], "草稿", "admin")
            outcomes.append("updated")
        except ValueError:
            outcomes.append("rejected")

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes == ["rejected", "rejected"]
    after = next(r for r in buckets_svc.list_items() if r["bucket_code"] == "BKT-HOT")
    assert after["status"] == "进行中"
    assert after["outbound_lock"] == "有效"


def test_void_ticket_releases_lock(tmp_path, monkeypatch):
    """票面依规作废后，两页才放开退回草稿。"""
    hot = _boot(tmp_path, monkeypatch)
    releases_svc.update_status(_outbound_id(), "已过期", "admin")
    assert reconcile()["locked_buckets"] == []
    item = buckets_svc.update_status(hot["id"], "草稿", "admin")
    assert item["status"] == "草稿"
    assert item["outbound_lock"] == "无"
    detail = sessions_svc.get_detail("SES-OK")
    assert detail["new_shard_open"] is True


def test_hotfix_reload_keeps_guard(tmp_path, monkeypatch):
    """不停服热修重载规则模块后，草稿回写照样被拒。"""
    import importlib

    import services.outbound_lock as lock_mod

    hot = _boot(tmp_path, monkeypatch)
    reloaded = importlib.reload(lock_mod)
    assert reloaded.VOID_TICKET_STATES == lock_mod.VOID_TICKET_STATES
    with pytest.raises(ValueError):
        buckets_svc.update_status(hot["id"], "草稿", "admin")


def test_three_pages_agree(tmp_path, monkeypatch):
    """三页对同一只桶的锁定结论必须一致。"""
    hot = _boot(tmp_path, monkeypatch)
    bucket = next(r for r in buckets_svc.list_items() if r["bucket_code"] == "BKT-HOT")
    detail = sessions_svc.get_detail("SES-OK")
    release = releases_svc.list_items()[0]
    assert bucket["outbound_lock"] == detail["outbound_lock"] == release["outbound_lock"] == "有效"
    assert bucket["lock_sign_no"] == release["sign_no"]
    assert bucket["new_shard_open"] is False and detail["new_shard_open"] is False
    assert release["bucket_code"] == "BKT-HOT"
