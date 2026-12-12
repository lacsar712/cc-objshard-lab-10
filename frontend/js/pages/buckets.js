/* 分片完整性台 · 桶册登记 */
(function () {
  const api = "/api/buckets";
  const title = "桶册登记";
  function lockBadge(row) {
    if (row && row.outbound_lock === "有效") {
      return '<span class="chip warn">已出站锁定</span> <span class="muted">' +
        (row.lock_reason || "") + (row.lock_sign_no ? "（" + row.lock_sign_no + "）" : "") + "</span>";
    }
    return '<span class="chip ok">未锁定</span>';
  }
  async function refresh() {
    const rows = await OS.get(api);
    OS.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "bucket_code"]);
    const locked = (rows.items || []).filter((row) => row.outbound_lock === "有效");
    const box = document.getElementById("lock-box");
    if (box) {
      box.innerHTML = locked.length
        ? locked.map((row) => "<div>" + row.bucket_code + " · " + lockBadge(row) + "</div>").join("")
        : '<p class="muted">当前没有受有效出站票锁定的桶。</p>';
    }
    const sum = await OS.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    const chk = await OS.get(api + "/checks");
    document.getElementById("checks-box").textContent = "已跑 " + chk.checks + " 项核对\n" + (chk.sample || []).join("\n");
  }
  function bind() {
    OS.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((err) => OS.flash(err, true));
    document.getElementById("action-form").onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        const fd = new FormData(ev.target);
        const body = {};
        fd.forEach((value, key) => { body[key] = value; });
        await OS.post(api, body);
        OS.flash(title + "已写入", false);
        ev.target.reset();
        await refresh();
      } catch (ex) { OS.flash(ex, true); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await OS.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        OS.renderReadiness(document.getElementById("readiness-box"), out.readiness);
      } catch (ex) { OS.flash(ex, true); }
    };

  }
  function start() {
    bind();
    setTimeout(async () => {
      try { await OS.boot(title); await refresh(); }
      catch (err) { OS.flash(err, true); }
    }, 40);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
