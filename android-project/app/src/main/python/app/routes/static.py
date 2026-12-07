"""Static file serving routes – must be registered LAST (catch-all)."""
import os
from pathlib import Path
from typing import Optional

from fastapi import APIRouter
from fastapi.responses import FileResponse, HTMLResponse

from app.paths import get_web_dir

router = APIRouter()

_ANDROID_INJECT = r"""
<style id="android-mobile-adapt">
@media (max-width: 820px) {
  html, body { font-size: 14px !important; overflow-x: hidden !important; }
  .app-shell, .layout, .main-layout { flex-direction: column !important; display: flex !important; }
  .sidebar, aside, nav.sidebar { width: 100% !important; min-width: 0 !important; max-width: 100% !important; position: static !important; height: auto !important; flex-direction: row !important; flex-wrap: wrap !important; gap: 6px !important; padding: 8px !important; }
  .content, main, .main-content { width: 100% !important; max-width: 100% !important; padding: 10px !important; margin-left: 0 !important; }
  .grid, .cards-grid, .stats-grid { grid-template-columns: 1fr !important; }
  table { display: block !important; overflow-x: auto !important; white-space: nowrap !important; }
  .modal-content, .dialog-box { width: 94vw !important; max-width: 94vw !important; max-height: 88vh !important; overflow-y: auto !important; }
  button, input, select, textarea { max-width: 100%; }
}
</style>
<script id="android-native-bridge">
(function(){
  if (!window.AndroidAether) return;
  const origFetch = window.fetch.bind(window);
  window.fetch = async function(input, init) {
    const url = typeof input === "string" ? input : (input && input.url ? input.url : "");
    const res = await origFetch(input, init);
    if (url.indexOf("/api/auth/steam/relogin_start") >= 0 || url.indexOf("/api/auth/buff/relogin_start") >= 0) {
      try {
        const clone = res.clone();
        const data = await clone.json();
        if (data && data.code === "android_native_login") {
          const overlay = document.getElementById("relogin-overlay");
          if (overlay) overlay.classList.add("hidden");
          if (data.login_type === "buff" && window.AndroidAether.openBuffLogin) {
            window.AndroidAether.openBuffLogin();
          } else if (window.AndroidAether.openSteamLogin) {
            window.AndroidAether.openSteamLogin();
          }
        }
      } catch(e) {}
    }
    return res;
  };
  document.addEventListener("click", function(ev){
    const a = ev.target && ev.target.closest ? ev.target.closest("a[href]") : null;
    if (!a) return;
    const href = a.getAttribute("href") || "";
    if (/^(alipays?:|weixin:|https:\/\/qr\.alipay\.com|https:\/\/mclient\.alipay\.com)/i.test(href)) {
      if (window.AndroidAether.openPayUrl) {
        ev.preventDefault();
        window.AndroidAether.openPayUrl(href);
      }
    } else if (/^https:\/\/([a-z0-9-]+\.)?(steamdt\.com|csqaq\.com)(\/|$)/i.test(href)) {
      if (window.AndroidAether.openExternalUrl) {
        ev.preventDefault();
        window.AndroidAether.openExternalUrl(href);
      }
    }
  }, true);
})();
</script>
"""


def _web_dir() -> Path:
    return get_web_dir()


def _web_file_response(path: Path) -> FileResponse:
    headers = {}
    if path.suffix.lower() in {".html", ".js"}:
        headers["Cache-Control"] = "no-cache"
    return FileResponse(path, headers=headers)


def _serve_index():
    f = _web_dir() / "index.html"
    if not f.exists():
        return {"app": "aetherswap", "ui": "web/index.html not found"}
    if os.environ.get("AETHERSWAP_ANDROID") == "1":
        html = f.read_text(encoding="utf-8", errors="replace")
        if "</body>" in html:
            html = html.replace("</body>", _ANDROID_INJECT + "\n</body>", 1)
        else:
            html += _ANDROID_INJECT
        return HTMLResponse(content=html, headers={"Cache-Control": "no-cache"})
    return _web_file_response(f)


def _safe_web_file(path: str) -> Optional[Path]:
    root = _web_dir().resolve()
    candidate = (root / (path or "")).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


@router.get("/")
def index():
    return _serve_index()


@router.get("/{path:path}")
def static_or_index(path: str):
    f = _safe_web_file(path)
    if f:
        return _web_file_response(f)
    if (_web_dir() / "index.html").exists():
        return _serve_index()
    return {"error": "not found"}
