/* 分片完整性台 · 出站签发 */
(function () {
  const api = "/api/releases";
  const title = "出站签发";
  function ticketBadge(row) {
    const state = row.ticket_state || "";
    const cls = state === "已作废" ? "ok" : "warn";
    return '<span class="chip ' + cls + '">票面' + state + "</span>";
  }
  async function refresh() {
    const rows = await OS.get(api);
    OS.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "sign_no"]);
    const box = document.getElementById("release-lock-box");
    if (box) {
      const items = rows.items || [];
      box.innerHTML = items.length
        ? items.map((row) => "<div>" + row.sign_no + " · " + ticketBadge(row) + " " +
            (row.bucket_code ? "承载桶 " + row.bucket_code + " · " : "") +
            (row.outbound_lock === "有效" ? '<span class="chip warn">已锁定桶</span>' : '<span class="chip ok">未锁定</span>') +
            "</div>").join("")
        : '<p class="muted">暂无出站票据。</p>';
    }
    const rec = await OS.get("/api/reconcile");
    const recBox = document.getElementById("reconcile-box");
    if (recBox) {
      recBox.textContent = JSON.stringify(rec, null, 2);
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
