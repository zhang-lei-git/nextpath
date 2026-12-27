function safeBookmarkletHash(rawHash) {
  const hash = typeof rawHash === "string" ? rawHash : "";
  return /^#evidence-calibration(?:\?.*)?$/.test(hash) ? hash : "";
}

(function showBookmarkletLoginHint() {
  const hash = safeBookmarkletHash(window.location && window.location.hash);
  if (!hash || !hash.startsWith("#evidence-calibration?")) return;
  const form = document.querySelector("#loginForm");
  if (!form || !form.parentNode) return;
  const hint = document.createElement("p");
  hint.id = "bookmarkletLoginHint";
  hint.className = "selection-note";
  hint.setAttribute("role", "status");
  hint.textContent = "检测到书签推送的社媒线索，管理员登录后将自动带入预览表单（不会自动入库）。";
  form.parentNode.insertBefore(hint, form);
})();

document.querySelector("#loginForm").addEventListener("submit", async (event) => {
  const base=window.location.pathname.startsWith('/ops') ? '/ops' : '';
  event.preventDefault();
  const error = document.querySelector("#loginError");
  error.textContent = "";
  const payload = Object.fromEntries(new FormData(event.currentTarget).entries());
  const response = await fetch(base+'/api/auth/login', { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
  if (!response.ok) { error.textContent = (await response.json()).detail || "登录失败"; return; }
  const nextHash = safeBookmarkletHash(window.location && window.location.hash);
  window.location.assign(base + '/' + nextHash);
});
