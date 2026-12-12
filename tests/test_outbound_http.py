# -*- coding: utf-8 -*-
"""出站锁定 · HTTP 层压测：热修后仍拒、并发不双写、三页同口径。"""
import json
import threading

import pytest


def _login(tmp_path, monkeypatch):
    monkeypatch.setenv("OBJSHARD_DATA", str(tmp_path / "http"))
    monkeypatch.setenv("LAB_FRONTEND", str(__import__("pathlib").Path(__file__).resolve().parents[1] / "frontend"))
    from http_core import boot, handle

    boot()
    status, body, _ctype, cookie, *_ = handle(
        "POST", "/api/login", {"username": "admin", "password": "admin123"}, {}, {}
    )
    assert status == 200
    token = cookie[1]
    return handle, {"objshard_session": token}


def _items(handle, path, cookies):
    status, body, *_ = handle("GET", path, None, cookies, {})
    assert status == 200
    return json.loads(body)


def test_http_three_endpoints_locked(tmp_path, monkeypatch):
    handle, cookies = _login(tmp_path, monkeypatch)
    hot = next(r for r in _items(handle, "/api/buckets", cookies)["items"] if r["bucket_code"] == "BKT-HOT")
    assert hot["outbound_lock"] == "有效" and hot["new_shard_open"] is False

    status, body, *_ = handle("POST", f"/api/buckets/{hot['id']}/status", {"status": "草稿"}, cookies, {})
    assert status == 400
    assert "有效出站票锁定" in json.loads(body)["error"]

    status, body, *_ = handle("GET", "/api/sessions/detail/SES-OK", None, cookies, {})
    assert status == 200
    assert json.loads(body)["item"]["new_shard_open"] is False

    status, body, *_ = handle(
        "POST", "/api/shard/open", {"bucket": "BKT-HOT", "object_key": "x/y"}, cookies, {}
    )
    assert status == 409
    assert json.loads(body)["status"] == "失败"

    status, body, *_ = handle("GET", "/api/reconcile", None, cookies, {})
    assert status == 200 and json.loads(body)["ok"] is True


def test_http_hotfix_stress_still_rejects(tmp_path, monkeypatch):
    """热修压测：反复重载规则后再打，全部拒绝、零失败落账。"""
    handle, cookies = _login(tmp_path, monkeypatch)
    hot = next(r for r in _items(handle, "/api/buckets", cookies)["items"] if r["bucket_code"] == "BKT-HOT")
    import importlib

    import services.outbound_lock as lock_mod

    ok = 0
    for _ in range(20):
        importlib.reload(lock_mod)
        status, body, *_ = handle("POST", f"/api/buckets/{hot['id']}/status", {"status": "草稿"}, cookies, {})
        if status == 400 and "有效出站票锁定" in json.loads(body)["error"]:
            ok += 1
    assert ok == 20
    status, body, *_ = handle("GET", "/api/buckets", None, cookies, {})
    after = next(r for r in json.loads(body)["items"] if r["bucket_code"] == "BKT-HOT")
    assert after["status"] == "进行中" and after["outbound_lock"] == "有效"


def test_http_concurrent_draft_race(tmp_path, monkeypatch):
    handle, cookies = _login(tmp_path, monkeypatch)
    hot = next(r for r in _items(handle, "/api/buckets", cookies)["items"] if r["bucket_code"] == "BKT-HOT")
    barrier = threading.Barrier(2)
    statuses = []

    def worker():
        barrier.wait()
        status, body, *_ = handle("POST", f"/api/buckets/{hot['id']}/status", {"status": "草稿"}, cookies, {})
        statuses.append(status)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert statuses == [400, 400]
    status, body, *_ = handle("GET", "/api/reconcile", None, cookies, {})
    assert json.loads(body)["ok"] is True
