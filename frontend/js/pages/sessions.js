/* 分片完整性台 · 分片会话 */
(function () {
  const api = "/api/sessions";
  const title = "分片会话";
  function lockBadge(row) {
    if (row && row.outbound_lock === "有效") {
      return '<span class="chip warn">已出站锁定 · 新分片入口关闭</span> <span class="muted">' +
        (row.lock_reason || "") + (row.lock_sign_no ? "（" + row.lock_sign_no + "）" : "") + "</span>";
    }
    return '<span class="chip ok">可开新分片</span>';
  }
  async function showDetail(sessionNo) {
    const box = document.getElementById("session-detail-box");
    if (!box) return;
    if (!sessionNo) { box.textContent = "请填写会话号。"; return; }
    const data = await OS.get(api + "/detail/" + encodeURIComponent(sessionNo));
    const item = data.item || {};
    const open = item.new_shard_open ? '<span class="chip ok">新分片入口开启</span>' : '<span class="chip warn">新分片入口关闭</span>';
    box.innerHTML = "<p>" + item.session_no + " · " + item.bucket_code + " · " + lockBadge(item) + "</p>" +
      "<p>" + open + " <span class=\"muted\">" + (item.new_shard_reason || "") + "</span></p>" +
      "<p class=\"muted\">落盘片数：" + ((item.parts || []).length) + "</p>";
  }
  async function refresh() {
    const rows = await OS.get(api);
    OS.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "session_no"]);
    const lockedBox = document.getElementById("session-lock-box");
    if (lockedBox) {
      const locked = (rows.items || []).filter((row) => row.outbound_lock === "有效");
      lockedBox.innerHTML = locked.length
        ? locked.map((row) => "<div>" + row.session_no + " · " + row.bucket_code + " · " + lockBadge(row) + "</div>").join("")
        : '<p class="muted">当前没有受有效出站票锁定的会话。</p>';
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

    const bp = document.getElementById("btn-probe");
    if (bp) bp.onclick = async () => {
      try {
        const raw = document.getElementById("probe-json").value.trim();
        const body = raw ? JSON.parse(raw) : {};
        const out = await OS.post("/api/shard/probe", body);
        document.getElementById("probe-out").textContent = JSON.stringify(out, null, 2);
      } catch (ex) { OS.flash(ex, true); }
    };

    const bd = document.getElementById("btn-detail");
    if (bd) bd.onclick = () => showDetail(document.getElementById("detail-session").value.trim()).catch((ex) => OS.flash(ex, true));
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
