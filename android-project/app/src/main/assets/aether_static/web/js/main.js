
function formatTimeHHMM(d = new Date()) {
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}
async function tabSwitch(name) {
  console.log("tabSwitch called with name:", name);
  const activePanel = document.querySelector(".panel.active");
  if (activePanel?.id === "panel-strategies" && name !== "strategies" && typeof window.strategyConfirmLeave === "function") {
    const ok = await window.strategyConfirmLeave();
    if (!ok) return false;
  }
  document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.remove("active"));
  const panel = el("panel-" + name);
  const btn = document.querySelector(`.nav-menu [data-tab="${name}"]`);
  console.log("tabSwitch found panel:", panel, "btn:", btn);
  if (panel) {
    panel.classList.add("active");
    panel.style.animation = 'none';
    panel.offsetHeight;
    panel.style.animation = '';
  }
  if (btn) {
    btn.classList.add("active");
    const text = btn.querySelector("span")?.innerText;
    if (text && el("page-title-display")) el("page-title-display").innerText = text;
  }
  if (name === "debug") refreshLog();
  if (name === "inventory") refreshInventory(false);
  if (name === "purchases" || name === "sales" || name === "purchase-history") refreshTransactions();
  if (name === "analytics") refreshAnalytics();
  if (name === "accounts") refreshAccounts();
  if (name === "steam-guard") initSteamGuardPanel();
  if (name !== "steam-guard") stopSteamGuardTimer();
  if (name === "proxy") {
    loadProxyConfig();
  }
  if (name === "strategies" && typeof loadStrategies === "function") {
    loadStrategies();
  }
  return true;
}

window.openPaymentDashboard = async function () {
  if (!(await tabSwitch("auto"))) return false;
  await refreshStatus();
  const payment = el("pending-payment");
  if (payment && !payment.classList.contains("hidden")) {
    payment.scrollIntoView({ behavior: "smooth", block: "center" });
  }
  return true;
};

function handlePaymentNotificationLink() {
  if (window.location.hash === "#payment") {
    return window.openPaymentDashboard();
  }
}

window.addEventListener("hashchange", handlePaymentNotificationLink);

let lastStatus = "idle";
let _lastLyricText = "";
// 是否已配置账号的缓存标志（避免 popup 在未配置时误弹出）
let _hasAnyAccount = false;

function pushLyricLine(text, subText) {
  if (text === _lastLyricText) return;
  _lastLyricText = text;
  const track = el("step-scroll-track");
  if (!track) return;
  const LINE_H = 24;
  const MAX_LINES = 10;
  const oldSub = track.querySelector(".lyric-sub");
  if (oldSub) oldSub.remove();
  const oldLines = track.querySelectorAll(".lyric-line");
  oldLines.forEach((l, i) => {
    const dist = oldLines.length - i;
    let op;
    if (dist === 1) op = 0.35;
    else if (dist === 2) op = 0.15;
    else op = 0.05;
    l.style.transition = "opacity 0.6s ease";
    l.style.opacity = String(op);
  });
  const line = document.createElement("div");
  line.className = "lyric-line";
  line.textContent = text;
  line.style.opacity = "0";
  line.style.transition = "none";
  track.appendChild(line);
  if (subText) {
    const sub = document.createElement("div");
    sub.className = "lyric-line lyric-sub";
    sub.textContent = subText;
    sub.style.opacity = "0";
    sub.style.transition = "none";
    track.appendChild(sub);
  }
  track.style.transition = "none";
  track.style.transform = `translateY(${LINE_H}px)`;
  void track.offsetHeight;
  track.style.transition = "";
  track.style.transform = "translateY(0)";
  requestAnimationFrame(() => {
    line.style.transition = "opacity 0.45s cubic-bezier(0.22, 1, 0.36, 1) 0.12s";
    line.style.opacity = "1";
    const newSub = track.querySelector(".lyric-sub");
    if (newSub) {
      newSub.style.transition = "opacity 0.45s cubic-bezier(0.22, 1, 0.36, 1) 0.2s";
      newSub.style.opacity = "0.3";
    }
  });
  while (track.querySelectorAll(".lyric-line:not(.lyric-sub)").length > MAX_LINES) {
    track.removeChild(track.firstChild);
  }
  const mainCount = track.querySelectorAll(".lyric-line:not(.lyric-sub)").length;
  if (mainCount > 1) {
    const vp = el("step-scroll-viewport");
    if (vp) vp.style.height = subText ? "72px" : "48px";
  }
}
function renderPaymentDetails(payment) {
  const qrWrap = el("pay-qrcode-wrap");
  const qrBox = el("pay-qrcode");
  const status = el("pay-qrcode-status");
  const url = payment?.qr_image_url || "";
  const isAlipay = payment?.pay_type === "alipay";
  const supported = isAlipay || payment?.pay_type === "wechat";
  // Order identity matters even if BUFF happens to reuse a payment URL.
  const key = JSON.stringify([payment?.order_id, payment?.pay_type, url]);
  if (status) {
    status.textContent = !payment?.pay_url ? "" : payment.qr_status === "ready" ? ""
      : payment.qr_status === "unavailable" ? "未能读取付款二维码，请打开支付链接完成付款。"
      : isAlipay ? "正在读取支付宝收银台中的付款二维码…" : "正在生成微信付款二维码…";
  }
  if (url.startsWith("/api/payment_qrcode/") && supported && qrWrap && qrBox) {
    if (qrBox.dataset.paymentKey !== key) {
      qrBox.replaceChildren();
      delete qrBox.dataset.paymentKey;
      const link = document.createElement("a");
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.title = "点击查看原尺寸二维码";
      const image = document.createElement("img");
      image.alt = isAlipay ? "支付宝收银台付款二维码" : "微信付款二维码";
      image.addEventListener("error", () => {
        if (status) status.textContent = "二维码加载失败，请打开支付链接完成付款。";
      });
      image.src = url;
      link.appendChild(image);
      qrBox.appendChild(link);
      qrBox.dataset.paymentKey = key;
      qrWrap.classList.remove("hidden");
    }
    const label = el("pay-qrcode-label");
    if (label) label.textContent = isAlipay ? "支付宝付款码" : "微信付款码";
    const hint = el("pay-qrcode-hint");
    if (hint) hint.textContent = (isAlipay ? "请使用支付宝扫一扫付款。" : "请使用微信扫一扫付款。") + "点击二维码可查看原尺寸。";
  } else {
    qrWrap?.classList.add("hidden");
    qrBox?.replaceChildren();
    if (qrBox) delete qrBox.dataset.paymentKey;
  }

}

const _reloginDismissedAt = {};
let _countdownNextRoundAt = 0;

function _fmtClockHHMMSS(tsSec) {
  if (!tsSec || tsSec <= 0) return "—";
  const d = new Date(tsSec * 1000);
  if (isNaN(d.getTime())) return "—";
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}:${String(d.getSeconds()).padStart(2, "0")}`;
}

function _fmtRemain(remSec) {
  const s = Math.max(0, Math.floor(remSec || 0));
  if (s <= 0) return "—";
  const mm = Math.floor(s / 60);
  const ss = s % 60;
  return mm > 0 ? `${mm}分${String(ss).padStart(2, "0")}秒` : `${ss}秒`;
}

function openExternalLinkUrl(url) {
  if (!url) return;
  if (window.AndroidAether && typeof window.AndroidAether.openExternalUrl === "function") {
    window.AndroidAether.openExternalUrl(url);
    return;
  }
  window.open(url, "_blank", "noopener,noreferrer");
}

function _formatProtectionBadge(ts) {
  if (!ts) return "7天保护中";
  const d = new Date(Number(ts) * 1000);
  if (isNaN(d.getTime())) return "7天保护中";
  const pad = (n) => String(n).padStart(2, "0");
  return `7天保护至 ${d.getMonth() + 1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function _renderDashboardRecent(items) {
  const box = el("dashboard-recent-list");
  if (!box) return;
  if (!Array.isArray(items) || items.length === 0) {
    box.textContent = "暂无最近记录";
    return;
  }
  const statusMap = {
    reversed: { label: "已撤回", cls: "text-bad" },
    sold: { label: "已出售", cls: "text-ok" },
    listing: { label: "出售中", cls: "text-ok" },
    protected: { label: "7天保护中", cls: "" },
    pending: { label: "待收货", cls: "" },
    holding: { label: "持有中", cls: "" },
  };
  box.innerHTML = items.map((it) => {
    const meta = statusMap[it.status] || { label: it.status || "—", cls: "" };
    const mainUrl = it.steam_inventory_url || it.buff_goods_url || it.steam_market_url || "";
    const nameHtml = mainUrl
      ? `<a href="${escapeHtml(mainUrl)}" target="_blank" rel="noopener" class="dash-recent-link" style="color:var(--accent,#4cb2ff);text-decoration:none;font-weight:500">${escapeHtml(it.name || "—")}</a>`
      : `<span>${escapeHtml(it.name || "—")}</span>`;
    const subLinks = [
      it.buff_goods_url ? `<a href="${escapeHtml(it.buff_goods_url)}" target="_blank" rel="noopener" class="dash-recent-link" style="font-size:11px;opacity:.85">BUFF</a>` : "",
      it.steam_market_url ? `<a href="${escapeHtml(it.steam_market_url)}" target="_blank" rel="noopener" class="dash-recent-link" style="font-size:11px;opacity:.85">市场</a>` : "",
      it.steam_inventory_url ? `<a href="${escapeHtml(it.steam_inventory_url)}" target="_blank" rel="noopener" class="dash-recent-link" style="font-size:11px;opacity:.85">库存</a>` : "",
    ].filter(Boolean).join(" ");
    const pricePart = `¥${Number(it.price || 0).toFixed(2)}` + (it.sale_price != null ? ` → ¥${Number(it.sale_price).toFixed(2)}` : "");
    return `<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:4px 0;border-bottom:1px solid rgba(255,255,255,0.05)">
      <div style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${nameHtml} <span style="margin-left:6px;font-size:11px" class="${meta.cls}">[${meta.label}]</span></div>
      <div style="display:flex;gap:8px;align-items:center;flex-shrink:0"><span class="mono" style="font-size:11px">${pricePart}</span>${subLinks}</div>
    </div>`;
  }).join("");
  box.querySelectorAll("a.dash-recent-link").forEach((a) => {
    a.addEventListener("click", (ev) => {
      if (window.AndroidAether && typeof window.AndroidAether.openExternalUrl === "function") {
        ev.preventDefault();
        openExternalLinkUrl(a.href);
      }
    });
  });
}

async function refreshStatus() {
  try {
    const d = await fetchJson(API + "/status");
    const nowMs = Date.now();
    const isOverlayHidden = el("relogin-overlay")?.classList.contains("hidden");
    if (d.buff_verification_required && _hasAnyAccount) {
      if (isOverlayHidden && nowMs - (_reloginDismissedAt.buff || 0) > 90000) {
        showReloginModal("buff", { reason: "verification_required", error: d.buff_verification_reason });
      }
    } else if (d.buff_auth_expired && _hasAnyAccount) {
      if (isOverlayHidden && nowMs - (_reloginDismissedAt.buff || 0) > 90000) {
        showReloginModal("buff");
      }
    } else if (d.steam_auth_expired && _hasAnyAccount) {
      if (isOverlayHidden && nowMs - (_reloginDismissedAt.steam || 0) > 90000) {
        showReloginModal("steam", { error: d.steam_auth_expired_reason });
      }
    }
    const raw = d.status || "idle";
    const statusText = raw === "running" ? "运行中" : raw === "error" ? "错误" : raw === "stopped" ? "已停止" : "空闲中";
    const top = el("status-text");
    if (top) top.textContent = statusText;
    const inline = el("status-text-inline");
    if (inline) inline.textContent = statusText;
    const stepLabels = {
      WAITING_RETRY: "轮次等待（自动扫报价收货）",
      STEAM_COOLDOWN: "Steam 限流冷却（自动扫报价收货）",
      STEAM_RATE_LIMITED: "Steam 持续限流，任务已停止",
      TIME_LIMIT_WAIT: "非运行时段等待",
      SYNCING_RECEIPTS: "正在同步收货状态",
      BUFF_AUTH_EXPIRED: "BUFF 登录已过期",
      STEAM_AUTH_EXPIRED: "Steam 登录已过期",
    };
    const stepDesc = stepLabels[d.step] || d.step || "";
    const item = d.progress_item || "";
    const newText = stepDesc && item ? `${stepDesc}：${item}` : (stepDesc || item || "—");
    const nextItem = d.next_progress_item || "";
    const subText = stepDesc && nextItem ? `${stepDesc}：${nextItem}` : nextItem;
    pushLyricLine(newText, subText);

    const roundBadge = el("round-num-badge");
    if (roundBadge) roundBadge.textContent = d.round_number > 0 ? `第 ${d.round_number} 轮` : "未启动";
    _countdownNextRoundAt = Number(d.next_round_at || 0);
    const nextClockEl = el("next-round-clock");
    if (nextClockEl) nextClockEl.textContent = _countdownNextRoundAt > 0 ? _fmtClockHHMMSS(_countdownNextRoundAt) : "—";
    const countdownEl = el("next-round-countdown");
    if (countdownEl) {
      const rem = Number(d.wait_remaining_seconds || 0);
      countdownEl.textContent = _countdownNextRoundAt > 0 ? _fmtRemain(rem) : "—";
    }
    const waitActEl = el("wait-activity-text");
    if (waitActEl) {
      if (d.wait_activity) waitActEl.textContent = d.wait_activity;
      else if (raw === "running") waitActEl.textContent = stepDesc || "正在选品与交易处理…";
      else waitActEl.textContent = "空闲待命（运行中将在轮次等待时自动扫描 BUFF 报价）";
    }
    const pendingBadge = el("pending-receipt-badge");
    if (pendingBadge) {
      const cnt = Number(d.pending_receipt_count || 0);
      pendingBadge.textContent = `待收货 ${cnt} 件`;
      pendingBadge.style.color = cnt > 0 ? "#ffd166" : "";
    }
    const pill = el("status-pill");
    if (pill) {
      pill.classList.remove("status-idle", "status-running", "status-stopped", "status-error");
      pill.classList.add(raw === "running" ? "status-running" : raw === "error" ? "status-error" : raw === "stopped" ? "status-stopped" : "status-idle");
    }
    const controlBar = document.querySelector(".control-bar");
    if (controlBar) {
      if (raw === "running") controlBar.classList.add("running");
      else controlBar.classList.remove("running");
    }
    const lu = el("last-updated");
    if (lu) lu.textContent = formatTimeHHMM();
    if (raw !== lastStatus) {
      if (raw === "running") toast("已开始运行");
      if (raw === "stopped") toast("已停止");
      if (raw === "error") toast("发生错误", stepDesc || "请看调试日志");
      lastStatus = raw;
    }
  } catch {
  }
  try {
    const d = await fetchJson(API + "/pending_payment");
    const p = d.pending;
    const box = el("pending-payment");
    if (!box) return;
    if (p && p.pay_url) {
      box.classList.remove("hidden");
      const link = el("pay-link");
      if (link) {
        link.href = p.pay_url;
        link.textContent = p.pay_type === "wechat" ? "微信支付链接（可复制到浏览器）" : "新窗口打开支付宝收银台";
      }
      const t = el("pay-type");
      if (t) t.textContent = p.name ? "订单: " + p.name : "";
      const autoStatus = el("pay-auto-status");
      if (autoStatus) {
        const remaining = Math.max(0, Math.ceil((p.auto_check_until || 0) - Date.now() / 1000));
        autoStatus.textContent = p.auto_check_until
          ? (remaining > 0 ? `每 5 秒自动检查付款结果，剩余 ${remaining} 秒；支付后无需手动确认` : "自动检查已结束，请核对 BUFF 订单状态")
          : "支付后请确认已完成支付";
      }
      box.dataset.payUrl = p.pay_url;
      renderPaymentDetails(p);
    } else {
      box.classList.add("hidden");
      box.dataset.payUrl = "";
      renderPaymentDetails(null);
      el("pay-link")?.removeAttribute("href");
    }
  } catch {
  }
  try {
    const s = await fetchJson(API + "/stats");
    const set = (id, text) => {
      const e = el(id);
      if (e) e.textContent = text;
    };
    animateValue(el("stat-total-purchased"), s.total_purchased ?? 0);
    animateValue(el("stat-total-sold"), s.total_sold ?? 0);
    const diffEl = el("stat-diff");
    if (s.total_profit != null) {
      animateValue(diffEl, s.total_profit);
      diffEl.classList.remove("text-ok", "text-bad");
      if (s.total_profit > 0) diffEl.classList.add("text-ok");
      else if (s.total_profit < 0) diffEl.classList.add("text-bad");
    } else set("stat-diff", "—");
    const ratioEl = el("stat-ratio");
    if (s.discount_ratio != null) {
      animateValue(ratioEl, s.discount_ratio, 400);
      const targetRatio = 0.85;
      ratioEl.classList.remove("text-ok", "text-bad");
      if (s.discount_ratio <= targetRatio) ratioEl.classList.add("text-ok");
      else ratioEl.classList.add("text-bad");
    } else set("stat-ratio", "—");
    set("stat-holding-cnt", String(s.holding_count ?? 0));
    set("stat-listing-cnt", String(s.listing_count ?? 0));
    set("stat-pending-cnt", String(s.pending_count ?? 0));
    set("stat-protected-cnt", String(s.protected_count ?? 0));
    set("stat-reversed-cnt", String(s.reversed_count ?? 0));
    set("stat-sold-cnt", String(s.sold_count ?? 0));
    _renderDashboardRecent(s.recent_items || []);
  } catch {
  }
}
let reloginType = "steam";
let inventoryRefreshInFlight = false;
function showReloginModal(type, opts = {}) {
  reloginType = type || "steam";
  const overlay = el("relogin-overlay");
  if (overlay) overlay.classList.remove("hidden");
  const title = el("relogin-title");
  const msg = el("relogin-message");
  if (reloginType === "buff") {
    if (opts.reason === "verification_required") {
      if (title) title.textContent = "Buff 需要验证";
      if (msg) msg.textContent = opts.error
        ? `Buff 返回：${compactErrorText(opts.error, 180)}。请打开内置浏览器，进入 Buff 市场或任意商品页，完成刷新/人机验证后点击完成。`
        : "Buff 需要刷新页面状态或完成人机验证。请打开内置浏览器，进入 Buff 市场或任意商品页，完成验证后点击完成。";
    } else {
      if (title) title.textContent = "Buff 登录已过期";
      if (msg) msg.textContent = "登录已过期，请按当前运行环境打开浏览器登录 Buff，或手动填写 Cookie 后继续。";
    }
  } else {
    if (title) title.textContent = "Steam 登录已过期";
    if (opts.reason === "need_2fa") {
      if (msg) msg.textContent = "需要二次验证（验证码），请点击下方按钮打开浏览器并完成 Steam 登录。";
    } else if (opts.error) {
      if (msg) msg.textContent = compactErrorText(opts.error, 220);
    } else {
      if (msg) msg.textContent = "登录已过期，请按当前运行环境打开浏览器登录 Steam，或手动填写 Cookie 后继续。";
    }
  }
  const btnNative = el("relogin-btn-android-native");
  if (btnNative) {
    const hasAndroidBridge = !!(window.AndroidAether && (window.AndroidAether.openSteamLogin || window.AndroidAether.openBuffLogin));
    if (hasAndroidBridge) {
      btnNative.classList.remove("hidden");
      btnNative.textContent = reloginType === "buff" ? "打开内置 BUFF 登录" : "打开内置 Steam 登录";
    } else {
      btnNative.classList.add("hidden");
    }
  }
  const btnOk = el("relogin-btn-ok");
  if (btnOk) btnOk.disabled = false;
  if (typeof runtimeCanLaunchBrowser === "function" && !runtimeCanLaunchBrowser()) {
    if (msg && !opts.error && typeof runtimeManualLoginMessage === "function") msg.textContent = runtimeManualLoginMessage(reloginType);
    if (btnOk) btnOk.disabled = true;
  }
  if (typeof applyRuntimeUiHints === "function") applyRuntimeUiHints();
}
function hideReloginModal() {
  _reloginDismissedAt[reloginType || "steam"] = Date.now();
  const overlay = el("relogin-overlay");
  if (overlay) overlay.classList.add("hidden");
}
async function refreshInventory(forceRefresh = true, forcePrice = false) {
  if (inventoryRefreshInFlight) return;
  inventoryRefreshInFlight = true;
  const dataStatus = el("inv-data-status");
  if (dataStatus) {
    dataStatus.textContent = forcePrice ? "正在强制拉取最新库存与市场价…" : "正在读取库存…";
    dataStatus.title = "";
  }
  try {
    const qs = forceRefresh ? ("?refresh=1" + (forcePrice ? "&force_price=1" : "")) : "";
    const d = await fetchJson(API + "/inventory" + qs);
    if (dataStatus) {
      const authLabels = {
        auth_pending: "登录凭证等待超时",
        busy: "登录进行中",
        network_error: "会话状态暂无法确认",
        account_changed: "账号已切换",
      };
      const sourceLabel = d.source === "live" ? "实时库存" : "缓存库存";
      const detail = authLabels[d.auth_status] || (d.auth_expired ? "登录已过期" : d.error ? "刷新失败" : "");
      dataStatus.textContent = detail ? `${sourceLabel} · ${detail}` : sourceLabel;
      dataStatus.title = d.error || "";
    }
    if (d.auth_expired && _hasAnyAccount) {
      showReloginModal("steam", { reason: d.auth_expired_reason, error: d.error });
      return;
    }
    const items = d.items || [];
    const tbody = document.querySelector("#inv-table tbody");
    if (!tbody) return;
    let totalValue = 0;
    const rowHtmls = [];
    for (const it of items) {
      const sellHtml = it.is_listing
        ? '<span class="badge" style="font-size:10px;color:#10B981">出售中</span>'
        : (`<span class="${it.can_sell ? "text-ok" : "text-bad"}">${it.can_sell ? "是" : "否"}</span>` +
          (it.trade_protected ? ' <span class="badge" style="font-size:10px;color:#f59e0b">7天保护中</span>' : (it.marketable ? "" : ' <span class="text-bad">(不可上架)</span>')));
      const tradeHtml =
        `<span class="${it.can_trade ? "text-ok" : "text-bad"}">${it.can_trade ? "是" : "否"}</span>` +
        (it.tradable ? "" : ' <span class="text-bad">(不可交易)</span>');
      // Also extract timestamps from inventory cached before the backend parser fix.
      const dateMatch = (it.cooldown_text || "").match(/\[date\](\d+)\[\/date\]/);
      const cooldownSeconds = Number(it.cooldown_at || (dateMatch && dateMatch[1]));
      const rawTime = it.cooldown_at_iso || (cooldownSeconds > 0 ? cooldownSeconds * 1000 : null);
      let displayTime = "";
      if (rawTime !== null) {
        const d = new Date(rawTime);
        if (!isNaN(d.getTime())) {
          const pad = (value) => String(value).padStart(2, "0");
          displayTime = `${String(d.getFullYear()).padStart(4, "0")}/${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
        }
      }
      const timeHtml = displayTime ? `<span class="text-bad">${escapeHtml(displayTime)}</span>` : "—";
      const lowest = Number(it.lowest_price) || 0;
      totalValue += lowest;
      const lowestStr = lowest > 0 ? lowest.toFixed(2) : "—";
      const mhn = (it.market_hash_name || it.name || "").trim();
      const ctxId = (it.trade_protected && !it.is_listing) ? "16" : (it.contextid || "2");
      const steamUrl = it.steam_market_url || (mhn
        ? "https://steamcommunity.com/market/listings/730/" + encodeURIComponent(mhn)
        : "");
      const buffUrl = it.buff_search_url || (mhn
        ? "https://buff.163.com/market/csgo?tab=selling&search=" + encodeURIComponent(mhn)
        : "");
      const invUrl = it.steam_inventory_url || (d.steam_id && it.assetid
        ? `https://steamcommunity.com/profiles/${encodeURIComponent(String(d.steam_id))}/inventory/#730_${ctxId}_${encodeURIComponent(String(it.assetid))}`
        : "");
      const primaryUrl = invUrl || steamUrl || buffUrl;
      const itemNameHtml = primaryUrl
        ? `<a href="${escapeHtml(primaryUrl)}" target="_blank" rel="noopener" class="inv-ext-link" style="color:inherit;text-decoration:underline;text-decoration-style:dotted">${escapeHtml(it.name || "")}</a>`
        : escapeHtml(it.name || "");
      const linksHtml = [
        invUrl ? `<a href="${escapeHtml(invUrl)}" target="_blank" rel="noopener" class="link-inv inv-ext-link" style="color:#10B981">库存</a>` : "",
        steamUrl ? `<a href="${escapeHtml(steamUrl)}" target="_blank" rel="noopener" class="link-steam inv-ext-link">Steam</a>` : "",
        buffUrl ? `<a href="${escapeHtml(buffUrl)}" target="_blank" rel="noopener" class="link-buff inv-ext-link">Buff</a>` : "",
      ].filter(Boolean).join(" ") || "—";
      rowHtmls.push(`
        <tr data-assetid="${escapeHtml(String(it.assetid || ''))}" data-market-hash-name="${escapeHtml(mhn)}">
        <td><input type="checkbox" class="inv-select" aria-label="选择物品" ${it.assetid ? '' : 'disabled'}></td>
        <td class="inv-name">${itemNameHtml}</td>
        <td class="mono">${escapeHtml(String(it.assetid || '—'))}</td>
        <td class="inv-links">${linksHtml}</td>
        <td>${sellHtml}</td>
        <td>${tradeHtml}</td>
        <td>${timeHtml}</td>
        <td class="mono inv-price">${escapeHtml(lowestStr)}</td>
        <td class="muted small">${escapeHtml(it.cooldown_text || "")}</td></tr>
      `);
    }
    tbody.innerHTML = rowHtmls.join("");
    tbody.querySelectorAll("a.inv-ext-link").forEach((a) => {
      a.addEventListener("click", (ev) => {
        if (window.AndroidAether && typeof window.AndroidAether.openExternalUrl === "function") {
          ev.preventDefault();
          openExternalLinkUrl(a.href);
        }
      });
    });
    if (typeof updateInventorySelection === "function") updateInventorySelection();
    const c = el("inv-count");
    if (c) c.textContent = items.length;
    const v = el("inv-total-value");
    if (v) v.textContent = totalValue.toFixed(2);
    const taxEl = el("inv-tax-value");
    if (taxEl) taxEl.textContent = (totalValue / 1.15).toFixed(2);
  } catch (e) {
    if (dataStatus) {
      dataStatus.textContent = "刷新失败 · 保留原有库存";
      dataStatus.title = e.message || "";
    }
    toast("刷新库存失败", e.message || "请检查 Steam Cookie");
  } finally {
    inventoryRefreshInFlight = false;
  }
}
async function refreshMarketPrices(force = false, silent = false, triggerBtn = null) {
  if (triggerBtn && triggerBtn.disabled) return;
  const origBtnTxt = triggerBtn ? triggerBtn.textContent : "";
  if (triggerBtn) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = "更新中…";
  }
  try {
    const d = await fetchJson(API + "/market-prices" + (force ? "?force=1" : ""));
    const prices = d.prices || {};
    const cnt = Object.keys(prices).length;
    if (cnt === 0) {
      if (force && !silent) toast("价格更新提示", d.error || "暂未获取到最新报价（请检查 Steam/API 登录或稍后重试）");
      return;
    }
    const invItems = getInventoryCache();
    if (invItems && invItems.length > 0) {
      let totalValue = 0;
      const tbody = document.querySelector("#inv-table tbody");
      if (tbody) {
        const rows = tbody.querySelectorAll("tr");
        rows.forEach((row) => {
          const priceTd = row.querySelector(".inv-price");
          if (!priceTd) return;
          const name = row.dataset.marketHashName;
          const price = prices[name];
          if (price != null) {
            priceTd.textContent = price.toFixed(2);
          }
        });
        rows.forEach((row) => {
          const priceTd = row.querySelector(".inv-price");
          const v = parseFloat(priceTd?.textContent);
          if (!isNaN(v)) totalValue += v;
        });
        const v = el("inv-total-value");
        if (v) v.textContent = totalValue.toFixed(2);
        const taxEl = el("inv-tax-value");
        if (taxEl) taxEl.textContent = (totalValue / 1.15).toFixed(2);
      }
    }
    if (!lastEnrichData) {
      await refreshTransactions(false);
    }
    if (lastEnrichData && lastEnrichData.length > 0) {
      for (const t of lastEnrichData) {
        if (t.type !== "purchase" || t.sale_price != null) continue;
        const p = prices[t.name];
        if (p != null) t.current_market_price = p;
      }
      lastEnrichTime = Date.now();
      refreshTransactions(false);
    }
    if (force && !silent) {
      toast("最新价格已更新", `已绕过缓存拉取 ${cnt} 种饰品实时报价`);
    }
  } catch (e) {
    if (force && !silent) toast("更新价格失败", e.message || "");
  } finally {
    if (triggerBtn) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = origBtnTxt;
    }
  }
}

async function runSyncSoldAndRefresh(triggerBtn) {
  if (triggerBtn && triggerBtn.disabled) return;
  const origText = triggerBtn ? triggerBtn.textContent : "";
  if (triggerBtn) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = "同步中…";
  }
  try {
    const r = await fetchJson(API + "/sync_sold_from_history", { method: "POST" });
    if (r.ok) {
      await refreshTransactions(false);
      await refreshStatus();
      const parts = [];
      if (r.updated) parts.push(`新确认已售 ${r.updated} 条`);
      if (r.listing_synced) parts.push(`同步在售 ${r.listing_synced} 条`);
      if (r.filled) parts.push(`补全 assetid ${r.filled} 条`);
      if (r.protection_updated) parts.push(`保护状态更新 ${r.protection_updated} 条`);
      if (r.reversed_count) parts.push(`识别撤回 ${r.reversed_count} 条`);
      toast("同步完成", parts.length ? parts.join(" · ") : `活跃在售 ${r.active_listings_count || 0} 条，当前已最新`);
    } else {
      toast("同步失败", r.error || "请检查 Steam 会话");
    }
  } catch (e) {
    toast("同步失败", e.message || "请求异常");
  } finally {
    if (triggerBtn) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = origText;
    }
  }
}

async function runFullRefreshAndSync(triggerBtn) {
  if (triggerBtn && triggerBtn.disabled) return;
  const origText = triggerBtn ? triggerBtn.textContent : "";
  if (triggerBtn) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = "更新中…";
  }
  try {
    const r = await fetchJson(API + "/refresh_all", { method: "POST" });
    if (r.ok) {
      await Promise.all([refreshInventory(false), refreshTransactions(true), refreshStatus()]);
      const msg = `库存 ${r.inventory_count || 0} 件 · 更新报价 ${r.prices_updated || 0} 种 · 新售出 ${r.sold_updated || 0} 条 · 在售 ${r.active_listings_count || 0} 件`;
      toast("全量更新与同步完成", r.sync_warning ? `${msg}（${r.sync_warning}）` : msg);
    } else {
      toast("更新失败", r.error || "");
    }
  } catch (e) {
    toast("更新失败", e.message || "");
  } finally {
    if (triggerBtn) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = origText;
    }
  }
}

let _oneClickPreviewCtx = { assetids: null, includeNonPurchased: false, data: null };

function calcSteamSellerNet(displayAmt, accCur = "CNY") {
  const amt = Number(displayAmt);
  if (!Number.isFinite(amt) || amt <= 0) return null;
  const totalCents = Math.round(amt * 100);
  if (totalCents <= 2) return 0;
  const minFee = String(accCur || "CNY").toUpperCase() === "CNY" ? 7 : 1;
  const marketMin = minFee;
  const totalWithFees = (base) => {
    const pubFee = Math.max(minFee, Math.floor(base * 0.10));
    const steamFee = Math.max(minFee, Math.floor(base * 0.05));
    return base + pubFee + steamFee;
  };
  let base = Math.min(Math.floor(totalCents / 1.15), totalCents - 2 * minFee);
  base = Math.max(marketMin, base);
  for (let i = 0; i < 3; i++) {
    const calc = totalWithFees(base);
    if (calc === totalCents) break;
    if (calc < totalCents) base += 1;
    else {
      base -= 1;
      break;
    }
  }
  return Math.max(marketMin, base) / 100.0;
}

function _updateOneClickRowMetrics(tr) {
  if (!tr) return;
  const inp = tr.querySelector(".oneclick-price-input");
  const netEl = tr.querySelector(".oneclick-net-preview");
  const diffEl = tr.querySelector(".oneclick-diff-preview");
  const plEl = tr.querySelector(".oneclick-profit-preview");
  if (!inp || !netEl) return;

  const accCur = tr.dataset.currency || "CNY";
  const sym = tr.dataset.symbol || "¥";
  const fxRate = parseFloat(tr.dataset.fx || "1") || 1;
  const buyCny = tr.dataset.buyCny ? parseFloat(tr.dataset.buyCny) : NaN;
  const origMp = tr.dataset.origMp ? parseFloat(tr.dataset.origMp) : NaN;
  const preVal = parseFloat(inp.value);

  if (!Number.isFinite(preVal) || preVal <= 0) {
    netEl.textContent = "填写标价后自动计算税后实收";
    if (diffEl) { diffEl.textContent = "—"; diffEl.className = "oneclick-diff-preview"; }
    if (plEl) { plEl.textContent = ""; plEl.className = "oneclick-profit-preview"; }
    return;
  }
  const preCny = accCur === "CNY" ? preVal : preVal * fxRate;
  const netLocal = calcSteamSellerNet(preVal, accCur);
  if (netLocal == null || netLocal <= 0) {
    netEl.textContent = "标价过低，税后实收不足最低限";
    return;
  }
  const netCny = accCur === "CNY" ? netLocal : netLocal * fxRate;
  const feePct = ((1 - netLocal / preVal) * 100).toFixed(1);
  const cnySub = accCur !== "CNY" ? ` (≈¥${netCny.toFixed(2)})` : "";
  netEl.innerHTML = `<span class="text-ok">税后实收 ${escapeHtml(sym)}${netLocal.toFixed(2)}${escapeHtml(cnySub)}</span> · <span style="opacity:.8">税费 ${escapeHtml(feePct)}%</span>`;

  if (diffEl) {
    if (Number.isFinite(origMp) && origMp > 0) {
      const chg = ((preCny - origMp) / origMp) * 100;
      diffEl.textContent = `${chg >= 0 ? "+" : ""}${chg.toFixed(1)}%`;
      diffEl.className = "oneclick-diff-preview " + (chg > 0 ? "text-ok" : chg < -3 ? "text-bad" : "");
    } else {
      diffEl.textContent = "—";
      diffEl.className = "oneclick-diff-preview";
    }
  }
  if (plEl) {
    if (Number.isFinite(buyCny) && buyCny > 0) {
      const pl = netCny - buyCny;
      plEl.textContent = `预估 ${pl >= 0 ? "+" : ""}¥${pl.toFixed(2)}`;
      plEl.className = "oneclick-profit-preview " + (pl >= 0 ? "text-ok" : "text-bad");
    } else {
      plEl.textContent = accCur !== "CNY" ? `税前 ≈¥${preCny.toFixed(2)}` : "";
      plEl.className = "oneclick-profit-preview muted";
    }
  }
}

function renderOneClickSellModal(d) {
  const summaryEl = el("oneclick-sell-summary");
  const tbody = el("oneclick-sell-tbody");
  const confirmBtn = el("oneclick-sell-confirm");
  if (!summaryEl || !tbody) return;
  const items = d.items || [];
  const skipped = d.skipped || [];
  const sym = d.currency_symbol || "¥";
  const cur = d.account_currency || "CNY";
  const fxNote = cur === "CNY" ? "CNY" : `${cur}（汇率 1 ${cur} ≈ ¥${d.fx_rate}）`;
  const stratHint = Number(d.sell_strategy) === 4
    ? " · 提示：当前自动出售策略为「暂停自动出售（策略4）」，手动一键上架仍可正常执行"
    : "";
  const warnNote = d.inventory_warning ? ` · ⚠️ ${d.inventory_warning}` : "";
  summaryEl.textContent = `账号结算币种：${fxNote} · 可一键上架 ${items.length} 件` + (skipped.length ? ` · 跳过 ${skipped.length} 件（保护期/已上架/不可售）` : "") + stratHint + warnNote;
  if (!items.length) {
    const allCnt = Number(d.all_sellable_count || 0);
    if (!d.include_non_purchased && allCnt > 0) {
      tbody.innerHTML = `<tr><td colspan="5" style="padding:18px;text-align:center;color:var(--text-muted,#9aa6b8)">
        <div>未检测到「持有饰品」中尚未上架的可售商品（全库存中共有 <b>${allCnt}</b> 件可售物品）。</div>
        <button type="button" id="btn-oneclick-show-all" class="btn btn-sm btn-primary" style="margin-top:10px">显示全部可售库存（${allCnt} 件）</button>
      </td></tr>`;
      el("btn-oneclick-show-all")?.addEventListener("click", () => {
        openOneClickSellModal(_oneClickPreviewCtx.assetids, true);
      });
    } else {
      tbody.innerHTML = `<tr><td colspan="5" style="padding:18px;text-align:center;color:var(--text-muted,#9aa6b8)">当前没有可直接上架的商品（7 天保护期或已上架物品已自动排除）</td></tr>`;
    }
    if (confirmBtn) confirmBtn.disabled = true;
    return;
  }
  if (confirmBtn) confirmBtn.disabled = false;
  tbody.innerHTML = items.map((it) => {
    const buyStr = it.buy_price != null ? `买 ¥${Number(it.buy_price).toFixed(2)}` : "非本地购入";
    const refStr = it.orig_market_price != null ? `参 ¥${Number(it.orig_market_price).toFixed(2)}` : "";
    const diffStr = it.price_change_pct != null ? `${it.price_change_pct >= 0 ? "+" : ""}${it.price_change_pct.toFixed(1)}%` : "—";
    const diffCls = it.price_change_pct != null ? (it.price_change_pct > 0 ? "text-ok" : it.price_change_pct < -3 ? "text-bad" : "") : "";
    const plStr = it.est_profit_cny != null ? `预估 ${(it.est_profit_cny >= 0 ? "+" : "")}¥${it.est_profit_cny.toFixed(2)}` : "";
    const plCls = it.est_profit_cny != null ? (it.est_profit_cny >= 0 ? "text-ok" : "text-bad") : "";
    const srcMap = { steam: "Steam实时", csqaq_official: "CSQAQ报价", steamdt_official: "SteamDT报价", feed_cache: "行情参考" };
    const srcBadge = srcMap[it.price_source] || it.price_source || "需手动填价";
    const warnHtml = it.price_warning ? `<div class="text-bad" style="font-size:11px;margin-top:2px">${escapeHtml(it.price_warning)}</div>` : "";
    const dispVal = it.display_price != null ? Number(it.display_price).toFixed(2) : "";

    const fmtSide = (locVal, cnyVal) => {
      if (locVal == null || Number(locVal) <= 0) return "—";
      const locStr = `${sym}${Number(locVal).toFixed(2)}`;
      return cur !== "CNY" && cnyVal != null && Number(cnyVal) > 0
        ? `${locStr} (¥${Number(cnyVal).toFixed(2)})`
        : locStr;
    };
    const sell1Str = fmtSide(it.sell1_price_local, it.sell1_price_cny);
    const buy1Str = fmtSide(it.buy1_price_local, it.buy1_price_cny);
    const sell1Btn = it.sell1_price_local != null && Number(it.sell1_price_local) > 0.03
      ? `<button type="button" class="btn btn-xs btn-secondary oneclick-fill-btn" data-fill="${Math.max(0.03, Number(it.sell1_price_local) - 0.01).toFixed(2)}" style="padding:1px 6px;font-size:10px">卖一-0.01</button>`
      : "";
    const buy1Btn = it.buy1_price_local != null && Number(it.buy1_price_local) > 0.03
      ? `<button type="button" class="btn btn-xs btn-secondary oneclick-fill-btn" data-fill="${Number(it.buy1_price_local).toFixed(2)}" style="padding:1px 6px;font-size:10px">按买一秒出</button>`
      : "";

    let netPreview = "填写标价后自动计算税后实收";
    if (it.net_proceeds_local != null && Number(it.net_proceeds_local) > 0) {
      const cnyPart = cur !== "CNY" && it.net_proceeds_cny != null ? ` (≈¥${Number(it.net_proceeds_cny).toFixed(2)})` : "";
      const feePart = it.effective_fee_pct != null ? ` · 税费 ${Number(it.effective_fee_pct).toFixed(1)}%` : "";
      netPreview = `<span class="text-ok">税后实收 ${escapeHtml(sym)}${Number(it.net_proceeds_local).toFixed(2)}${escapeHtml(cnyPart)}</span>${escapeHtml(feePart)}`;
    }

    return `
      <tr style="border-bottom:1px solid var(--border)" data-currency="${escapeHtml(cur)}" data-symbol="${escapeHtml(sym)}" data-fx="${escapeHtml(String(d.fx_rate || 1))}" data-buy-cny="${it.buy_price != null ? escapeHtml(String(it.buy_price)) : ""}" data-orig-mp="${it.orig_market_price != null ? escapeHtml(String(it.orig_market_price)) : ""}">
        <td style="padding:8px 6px"><input type="checkbox" class="oneclick-item-cb" data-assetid="${escapeHtml(it.assetid)}" checked /></td>
        <td style="padding:8px 6px">
          <div style="font-weight:600">${escapeHtml(it.name)}</div>
          <div style="font-size:11px;color:var(--text-muted,#9aa6b8)">ID: ${escapeHtml(it.assetid)} · ${escapeHtml(srcBadge)}${it.price_reason ? ` · ${escapeHtml(it.price_reason)}` : ""}</div>
          <div style="font-size:11px;margin-top:3px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            <span class="mono">卖一: <b>${escapeHtml(sell1Str)}</b></span>
            <span class="mono">买一: <b>${escapeHtml(buy1Str)}</b></span>
            ${sell1Btn}${buy1Btn}
          </div>
          ${warnHtml}
        </td>
        <td class="mono" style="padding:8px 6px">${escapeHtml(buyStr)}${refStr ? `<div style="font-size:11px;color:var(--text-muted,#9aa6b8)">${escapeHtml(refStr)}</div>` : ""}</td>
        <td style="padding:8px 6px">
          <div style="display:flex;align-items:center;gap:4px">
            <span class="mono">${escapeHtml(sym)}</span>
            <input type="number" step="0.01" min="0.03" class="oneclick-price-input mono" data-assetid="${escapeHtml(it.assetid)}" value="${escapeHtml(dispVal)}" placeholder="手填标价" style="width:92px;padding:4px 6px" />
          </div>
          ${cur !== "CNY" && it.latest_price_cny ? `<div class="mono" style="font-size:11px;color:var(--text-muted,#9aa6b8)">税前 ≈ ¥${Number(it.latest_price_cny).toFixed(2)}</div>` : ""}
          <div class="mono oneclick-net-preview" style="font-size:11px;margin-top:3px">${netPreview}</div>
        </td>
        <td class="mono" style="padding:8px 6px">
          <div class="oneclick-diff-preview ${diffCls}">${escapeHtml(diffStr)}</div>
          <div class="oneclick-profit-preview ${plCls}" style="font-size:11px">${escapeHtml(plStr)}</div>
        </td>
      </tr>
    `;
  }).join("");
  tbody.querySelectorAll(".oneclick-price-input").forEach((inp) => {
    inp.addEventListener("input", () => _updateOneClickRowMetrics(inp.closest("tr")));
  });
  tbody.querySelectorAll(".oneclick-fill-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tr = btn.closest("tr");
      const inp = tr?.querySelector(".oneclick-price-input");
      if (inp) {
        inp.value = btn.dataset.fill || "";
        _updateOneClickRowMetrics(tr);
      }
    });
  });
  const allCb = el("oneclick-select-all");
  if (allCb) allCb.checked = true;
}

async function openOneClickSellModal(assetids = null, includeNonPurchased = false) {
  _oneClickPreviewCtx = { assetids: assetids && assetids.length ? assetids : null, includeNonPurchased: Boolean(includeNonPurchased), data: null };
  const ov = el("oneclick-sell-overlay");
  const summaryEl = el("oneclick-sell-summary");
  const tbody = el("oneclick-sell-tbody");
  const confirmBtn = el("oneclick-sell-confirm");
  const repriceBtn = el("btn-oneclick-reprice");
  if (ov) ov.classList.remove("hidden");
  if (summaryEl) summaryEl.textContent = "正在扫描实时 CS2 库存并查询买一/卖一与税后实收（自动跳过保护期物品）…";
  if (tbody) tbody.innerHTML = "";
  if (confirmBtn) confirmBtn.disabled = true;
  if (repriceBtn) repriceBtn.disabled = true;
  try {
    const r = await fetchJson(API + "/sell/preview", {
      method: "POST",
      body: JSON.stringify({
        assetids: _oneClickPreviewCtx.assetids || [],
        include_non_purchased: _oneClickPreviewCtx.includeNonPurchased,
        force_refresh: true,
      }),
    });
    if (!r.ok) {
      if (summaryEl) summaryEl.textContent = r.error || "获取可上架预览失败";
      if (tbody) {
        const loginBtnHtml = r.auth_expired && window.AndroidAether && typeof window.AndroidAether.openSteamLogin === "function"
          ? `<div style="margin-top:10px"><button type="button" id="btn-oneclick-relogin" class="btn btn-sm btn-primary">去重新登录 Steam</button></div>`
          : "";
        tbody.innerHTML = `<tr><td colspan="5" style="padding:18px;text-align:center;color:var(--text-bad,#ef4444)">${escapeHtml(r.error || "获取可上架预览失败")}${loginBtnHtml}</td></tr>`;
        el("btn-oneclick-relogin")?.addEventListener("click", () => {
          ov?.classList.add("hidden");
          window.AndroidAether.openSteamLogin();
        });
      }
      toast("无法加载一键上架列表", r.error || "");
      return;
    }
    _oneClickPreviewCtx.data = r;
    renderOneClickSellModal(r);
  } catch (e) {
    if (summaryEl) summaryEl.textContent = e.message || "请求异常";
    if (tbody) {
      tbody.innerHTML = `<tr><td colspan="5" style="padding:18px;text-align:center;color:var(--text-bad,#ef4444)">${escapeHtml(e.message || "请求异常")}</td></tr>`;
    }
    toast("无法加载一键上架列表", e.message || "");
  } finally {
    if (repriceBtn) repriceBtn.disabled = false;
  }
}

async function submitOneClickSell() {
  const tbody = el("oneclick-sell-tbody");
  const confirmBtn = el("oneclick-sell-confirm");
  if (!tbody || !confirmBtn || confirmBtn.disabled) return;
  const rows = [];
  tbody.querySelectorAll(".oneclick-item-cb:checked").forEach((cb) => {
    const aid = (cb.dataset.assetid || "").trim();
    if (!aid) return;
    const inp = tbody.querySelector(`.oneclick-price-input[data-assetid="${CSS.escape(aid)}"]`);
    const p = inp ? parseFloat(inp.value) : NaN;
    rows.push(Number.isFinite(p) && p > 0 ? { assetid: aid, display_price: p } : { assetid: aid });
  });
  if (!rows.length) {
    toast("请至少勾选一件要上架的饰品");
    return;
  }
  const autoConfirm = Boolean(el("oneclick-auto-confirm")?.checked);
  const origTxt = confirmBtn.textContent;
  confirmBtn.disabled = true;
  confirmBtn.textContent = "提交上架中…";
  try {
    const r = await fetchJson(API + "/sell/list_now", {
      method: "POST",
      body: JSON.stringify({ items: rows, auto_confirm: autoConfirm }),
    });
    if (r.ok) {
      el("oneclick-sell-overlay")?.classList.add("hidden");
      const extra = r.confirm_message ? ` · ${r.confirm_message}` : "";
      toast("一键上架完成", `已提交上架 ${r.listed || 0}/${rows.length} 件${extra}`);
      await Promise.all([refreshTransactions(false), refreshInventory(false), refreshStatus()]);
    } else {
      toast("一键上架失败", r.error || "部分或全部物品未能提交上架");
    }
  } catch (e) {
    toast("一键上架失败", e.message || "请求异常");
  } finally {
    confirmBtn.disabled = false;
    confirmBtn.textContent = origTxt;
  }
}
function getInventoryCache() {
  const tbody = document.querySelector("#inv-table tbody");
  if (!tbody) return [];
  return Array.from(tbody.querySelectorAll("tr")).map((row) => {
    return { name: row.dataset.marketHashName || "" };
  });
}
function aggregateByItemName(purchases, resellRatio = 0.85) {
  const ratio = Math.max(0.01, Math.min(1, Number(resellRatio) || 0.85));
  const byName = new Map();
  for (const t of purchases) {
    const name = (t.name || "—").toString();
    if (!byName.has(name)) {
      byName.set(name, {
        name,
        count: 0,
        totalPrice: 0,
        totalMp: 0,
        mpCount: 0,
        soldCount: 0,
        totalSalePrice: 0,
        totalDiscountRatio: 0,
        totalCashProfit: 0,
        totalDeviation: 0,
        totalSoldMp: 0,
        deviationCount: 0,
      });
    }
    const r = byName.get(name);
    r.count += 1;
    r.totalPrice += Number(t.price) || 0;
    if (t.market_price != null) {
      r.totalMp += Number(t.market_price);
      r.mpCount += 1;
    }
    const sold = t.sale_price != null && Number(t.sale_price) > 0;
    if (sold) {
      const saleP = Number(t.sale_price);
      const cost = Number(t.price) || 0;
      const mp = t.market_price != null ? Number(t.market_price) : 0;
      const afterTax = saleP / 1.15;
      r.soldCount += 1;
      r.totalSalePrice += saleP;
      if (afterTax > 0 && cost > 0) r.totalDiscountRatio += cost / afterTax;
      r.totalCashProfit += afterTax * ratio - cost;
      if (mp > 0) {
        r.totalDeviation += saleP - mp;
        r.totalSoldMp += mp;
        r.deviationCount += 1;
      }
    }
  }
  return Array.from(byName.values())
    .map((r) => ({
      name: r.name,
      count: r.count,
      avgPrice: r.count > 0 ? r.totalPrice / r.count : 0,
      avgMp: r.mpCount > 0 ? r.totalMp / r.mpCount : null,
      totalSaleAmount: r.soldCount > 0 ? r.totalSalePrice : null,
      avgSalePrice: r.soldCount > 0 ? r.totalSalePrice / r.soldCount : null,
      avgDiscountRatio: r.soldCount > 0 && r.totalDiscountRatio > 0 ? r.totalDiscountRatio / r.soldCount : null,
      totalCashProfit: r.soldCount > 0 ? r.totalCashProfit : null,
      avgDeviation: r.deviationCount > 0 ? r.totalDeviation / r.deviationCount : null,
      avgDeviationPct: r.deviationCount > 0 && r.totalSoldMp > 0 ? (r.totalDeviation / r.totalSoldMp) * 100 : null,
    }))
    .sort((a, b) => b.count - a.count);
}
function refreshAnalytics(purchases, resellRatio) {
  const tbody = document.querySelector("#analytics-table tbody");
  if (!tbody) return;
  const render = (list, ratio) => {
    const rows = aggregateByItemName(list, ratio);
    const rowHtmls = rows.map((r) => {
      const avgPriceStr = r.avgPrice > 0 ? r.avgPrice.toFixed(2) : "—";
      const avgMpStr = r.avgMp != null ? r.avgMp.toFixed(2) : "—";
      const totalSaleStr = r.totalSaleAmount != null ? r.totalSaleAmount.toFixed(2) : "—";
      const avgSaleStr = r.avgSalePrice != null ? r.avgSalePrice.toFixed(2) : "—";
      const avgDiscountStr = r.avgDiscountRatio != null ? r.avgDiscountRatio.toFixed(4) : "—";
      const discountRatioClass = avgDiscountStr !== "—" ? (parseFloat(avgDiscountStr) > ratio ? "text-bad" : "text-ok") : "";
      const cashProfitStr = r.totalCashProfit != null ? (r.totalCashProfit >= 0 ? "+" : "") + r.totalCashProfit.toFixed(2) : "—";
      const cashClass = r.totalCashProfit != null ? (r.totalCashProfit > 0 ? "text-ok" : r.totalCashProfit < 0 ? "text-bad" : "") : "";
      const avgDevPctStr = r.avgDeviationPct != null ? (r.avgDeviationPct >= 0 ? "+" : "") + r.avgDeviationPct.toFixed(2) + "%" : "";
      const avgDevStr = r.avgDeviation != null ? (r.avgDeviation >= 0 ? "+" : "") + r.avgDeviation.toFixed(2) + (avgDevPctStr ? " (" + avgDevPctStr + ")" : "") : "—";
      const devClass = r.avgDeviation != null ? (r.avgDeviation > 0 ? "text-ok" : r.avgDeviation < 0 ? "text-bad" : "") : "";
      return `<tr><td>${escapeHtml(r.name)}</td><td class="mono">${r.count}</td><td class="mono">${avgPriceStr}</td><td class="mono">${avgMpStr}</td><td class="mono">${totalSaleStr}</td><td class="mono">${avgSaleStr}</td><td class="mono ${discountRatioClass}">${avgDiscountStr}</td><td class="mono ${cashClass}">${cashProfitStr}</td><td class="mono ${devClass}">${avgDevStr}</td></tr>`;
    });
    tbody.innerHTML = rowHtmls.length ? rowHtmls.join("") : "<tr><td colspan='9' class='text-muted'>暂无数据</td></tr>";
  };
  if (purchases != null && resellRatio != null) {
    render(purchases, resellRatio);
  } else {
    fetchJson(API + "/transactions?enrich_current_price=0")
      .then((d) => {
        const list = (d.transactions || []).filter((t) => t.type === "purchase");
        const ratio = Math.max(0.01, Math.min(1, Number(d.resell_ratio) || 0.85));
        render(list, ratio);
      })
      .catch((e) => {
        toast("加载数据分析失败", e.message || "");
        tbody.innerHTML = "<tr><td colspan='9' class='text-muted'>加载失败</td></tr>";
      });
  }
}
async function copyPayLink() {
  const box = el("pending-payment");
  const url = box?.dataset.payUrl;
  if (!url) return;
  try {
    await navigator.clipboard.writeText(url);
    toast("已复制链接");
  } catch {
    const ta = document.createElement("textarea");
    ta.value = url;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    toast("已复制链接");
  }
}
function bindEvents() {
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => tabSwitch(btn.dataset.tab));
  });
  el("btn-quit")?.addEventListener("click", async () => {
    if (await appConfirm("确定要退出程序吗？退出后后台所有的交易、保活和查询任务都将停止。", { title: "退出程序", danger: true, confirmText: "退出" })) {
      fetchJson(API + "/system/shutdown", { method: "POST" })
        .then(() => {
          toast("程序正在退出", "您可以安全地直接关闭此窗口", 100000);
          setTimeout(() => window.close(), 1000);
        })
        .catch(() => {
          toast("程序已退出", "您可以安全地直接关闭此窗口", 100000);
        });
    }
  });
  el("btn-start")?.addEventListener("click", startPipeline);
  el("btn-stop")?.addEventListener("click", stopPipeline);
  el("btn-paid")?.addEventListener("click", () => confirmPayment(true));
  el("btn-fail")?.addEventListener("click", () => confirmPayment(false));
  el("btn-copy-pay")?.addEventListener("click", copyPayLink);
  el("btn-save-config")?.addEventListener("click", () =>
    saveConfigFromForm()
      .then(() => toast("设置已保存"))
      .catch((e) => toast("保存失败", e.message || "请稍后再试"))
  );
  el("btn-refresh-inventory")?.addEventListener("click", () => refreshInventory(true, true));
  el("btn-inv-refresh-prices")?.addEventListener("click", (e) => refreshMarketPrices(true, false, e.currentTarget));
  el("btn-inv-oneclick-sell")?.addEventListener("click", () => {
    const selectedIds = [...document.querySelectorAll("#inv-table .inv-select:checked")]
      .map((cb) => cb.closest("tr")?.dataset?.assetid || "")
      .filter(Boolean);
    openOneClickSellModal(selectedIds.length ? selectedIds : null, true);
  });
  el("btn-holdings-refresh-prices")?.addEventListener("click", (e) => refreshMarketPrices(true, false, e.currentTarget));
  el("btn-holdings-sync-sold")?.addEventListener("click", () => runSyncSoldAndRefresh(el("btn-holdings-sync-sold")));
  el("btn-holdings-oneclick-sell")?.addEventListener("click", () => openOneClickSellModal(null, false));
  el("btn-history-sync-sold")?.addEventListener("click", () => runSyncSoldAndRefresh(el("btn-history-sync-sold")));
  el("btn-history-refresh")?.addEventListener("click", () => refreshTransactions(true));
  el("btn-analytics-sync-sold")?.addEventListener("click", () => runSyncSoldAndRefresh(el("btn-analytics-sync-sold")));
  el("btn-dash-oneclick-sell")?.addEventListener("click", () => openOneClickSellModal(null, false));
  el("btn-dash-sync-all")?.addEventListener("click", () => runFullRefreshAndSync(el("btn-dash-sync-all")));
  el("oneclick-sell-cancel")?.addEventListener("click", () => el("oneclick-sell-overlay")?.classList.add("hidden"));
  el("btn-oneclick-reprice")?.addEventListener("click", () => openOneClickSellModal(_oneClickPreviewCtx.assetids, _oneClickPreviewCtx.includeNonPurchased));
  el("oneclick-sell-confirm")?.addEventListener("click", submitOneClickSell);
  el("oneclick-select-all")?.addEventListener("change", (ev) => {
    document.querySelectorAll("#oneclick-sell-tbody .oneclick-item-cb").forEach((cb) => {
      cb.checked = ev.target.checked;
    });
  });
  el("btn-refresh-sales")?.addEventListener("click", () => refreshTransactions(false));
  el("btn-add-account")?.addEventListener("click", () => openAccountForm());
  el("accounts-search")?.addEventListener("input", (e) => {
    accountsSearchTerm = e.target?.value || "";
    renderAccountsUI(accountsCache || [], accountsCurrentId);
  });
  el("account-form-cancel")?.addEventListener("click", closeAccountForm);
  el("account-form-save")?.addEventListener("click", () => saveAccountForm());
  el("btn-add-purchase")?.addEventListener("click", async () => {
    const nameEl = el("add-purchase-name");
    const steamLinkEl = el("add-purchase-steam-link");
    const priceEl = el("add-purchase-price");
    const qtyEl = el("add-purchase-quantity");
    const goodsIdEl = el("add-purchase-goods-id");
    const name = (nameEl?.value || "").trim();
    const steamLink = (steamLinkEl?.value || "").trim();
    const price = priceEl ? parseFloat(priceEl.value) : NaN;
    let qty = qtyEl ? parseInt(qtyEl.value, 10) : 1;
    if (!name && !steamLink) {
      toast("请填写物品名称或 Steam 市场链接");
      return;
    }
    if (!Number.isFinite(price) || price <= 0) {
      toast("请填写有效价格");
      return;
    }
    if (!Number.isFinite(qty) || qty < 1) qty = 1;
    const goodsId = goodsIdEl?.value ? parseInt(goodsIdEl.value, 10) : null;
    if (goodsId !== null && isNaN(goodsId)) {
      toast("goods_id 须为数字");
      return;
    }
    try {
      const payload = { name, price, quantity: qty };
      if (steamLink) payload.steam_link = steamLink;
      if (goodsId != null && goodsId > 0) payload.goods_id = goodsId;
      const res = await fetchJson(API + "/purchase", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (res.ok !== true) {
        toast(res.error || "添加失败");
        return;
      }
      if (nameEl) nameEl.value = "";
      if (steamLinkEl) steamLinkEl.value = "";
      if (priceEl) priceEl.value = "";
      if (qtyEl) qtyEl.value = "1";
      if (goodsIdEl) goodsIdEl.value = "";
      await refreshTransactions();
      refreshStatus();
      toast(res.added > 1 ? `已添加 ${res.added} 条操作记录` : "已添加操作记录");
    } catch (e) {
      toast("添加失败", e.message || "");
    }
  });
  el("btn-clear-log")?.addEventListener("click", clearLog);
  el("btn-toggle-pause")?.addEventListener("click", togglePause);
  el("btn-toggle-scroll")?.addEventListener("click", toggleAutoScroll);
  el("btn-download-log")?.addEventListener("click", downloadLog);
  el("btn-export-log")?.addEventListener("click", exportLog);
  el("log-search")?.addEventListener("input", () => renderLogFull());
  el("log-level")?.addEventListener("change", () => renderLogFull());
  el("cfg-verbose-debug")?.addEventListener("change", async () => {
    try {
      const result = await fetchJson(API + "/config", {
        method: "POST",
        body: JSON.stringify({
          config: {
            pipeline: {
              verbose_debug: el("cfg-verbose-debug").checked,
            },
          },
        }),
      });
      if (!result.ok) throw new Error(result.error || "配置写入失败");
      toast("已保存", "详细调试 " + (el("cfg-verbose-debug").checked ? "已开启，下次运行生效" : "已关闭"));
    } catch (e) {
      toast("保存失败", e.message || "");
    }
  });
  el("cfg-steam-listings-debug")?.addEventListener("change", async () => {
    try {
      const result = await fetchJson(API + "/config", {
        method: "POST",
        body: JSON.stringify({
          config: {
            pipeline: {
              steam_listings_debug: el("cfg-steam-listings-debug").checked,
            },
          },
        }),
      });
      if (!result.ok) throw new Error(result.error || "配置写入失败");
      toast("已保存", "Steam 在售/历史调试 " + (el("cfg-steam-listings-debug").checked ? "已开启" : "已关闭"));
    } catch (e) {
      toast("保存失败", e.message || "");
    }
  });
  el("btn-export-config")?.addEventListener("click", exportConfig);
  el("btn-data-init")?.addEventListener("click", async () => {
    if (!(await appConfirm("警告：此操作将清空所有数据（包括交易记录、自动挂刀配置、绑定的 Steam 账号与凭据）！\n\n您确定要进行“恢复出厂设置”吗？", { title: "恢复出厂设置", danger: true, confirmText: "继续" }))) {
      return;
    }
    if (!(await appConfirm("再次确认：数据一旦清空将无法恢复。是否继续？", { title: "最终确认", danger: true, confirmText: "清空数据" }))) {
      return;
    }
    try {
      await fetchJson(API + "/data/init", { method: "POST" });
      await refreshStatus();
      toast("数据已清空，即将刷新页面");
      setTimeout(() => location.reload(), 1500);
    } catch (e) {
      toast("初始化失败", e.message || "");
    }
  });
  el("btn-sync-sold")?.addEventListener("click", async () => {
    const btn = el("btn-sync-sold");
    if (btn?.disabled) return;
    btn.disabled = true;
    toast("正在同步", "请稍候…");
    try {
      const r = await fetchJson(API + "/sync_sold_from_history", { method: "POST" });
      if (r.ok) {
        await refreshTransactions();
        await refreshStatus();
        const u = r.updated ?? 0;
        const f = r.filled ?? 0;
        if (u || f) toast("同步成功", `售出更新 ${u} 条，填充 assetid ${f} 条`);
        else toast("同步成功", "无变更");
      } else {
        toast("同步失败", r.error || "接口请求未返回 error 字段");
      }
    } catch (e) {
      toast("同步失败", e.message || "请求异常");
    } finally {
      btn.disabled = false;
    }
  });
  el("btn-repair-error")?.addEventListener("click", async () => {
    const btn = el("btn-repair-error");
    if (btn?.disabled) return;
    btn.disabled = true;
    toast("正在紧急修复", "请稍候…");
    try {
      const r = await fetchJson(API + "/repair_error_records", { method: "POST" });
      if (r.ok) {
        await refreshTransactions();
        await refreshStatus();
        const filled = r.filled ?? 0;
        const missing = r.missing ?? 0;
        const total = r.total ?? 0;
        const changed = r.changed ?? 0;
        if (total === 0) toast("无需紧急修复", "没有操作记录可重建");
        else if (missing === 0) toast("紧急修复成功", `已确认 ${filled}/${total} 条，写入 ${changed} 条变更`);
        else toast("紧急修复完成", `已确认 ${filled}/${total} 条，仍有 ${missing} 条待处理`);
      } else {
        toast("紧急修复失败", r.error || "接口未返回 error 字段");
      }
    } catch (e) {
      toast("紧急修复失败", e.message || "请求异常");
    } finally {
      btn.disabled = false;
    }
  });
  el("cfg-import-file")?.addEventListener("change", (e) => importConfigFromFile(e.target.files?.[0]));
  el("relogin-btn-android-native")?.addEventListener("click", () => {
    const t = reloginType || "steam";
    hideReloginModal();
    if (t === "buff" && window.AndroidAether?.openBuffLogin) window.AndroidAether.openBuffLogin();
    else if (window.AndroidAether?.openSteamLogin) window.AndroidAether.openSteamLogin();
  });
  el("relogin-btn-open")?.addEventListener("click", openBrowserAndLogin);
  el("relogin-btn-ok")?.addEventListener("click", () => finishRelogin(true));
  el("relogin-btn-fail")?.addEventListener("click", () => { hideReloginModal(); finishRelogin(false); });
  el("btn-receive-now")?.addEventListener("click", async () => {
    const btn = el("btn-receive-now");
    if (!btn || btn.disabled) return;
    btn.disabled = true;
    const orig = btn.textContent;
    btn.textContent = "核对中…";
    try {
      const r = await fetchJson(API + "/receive_now", { method: "POST" });
      if (r.ok) {
        const extra = [];
        if (r.manual_synced) extra.push(`同步手动单 ${r.manual_synced} 条`);
        if (r.reversed_count) extra.push(`识别撤回 ${r.reversed_count} 件`);
        const suffix = extra.length ? `（${extra.join("，")}）` : "";
        toast("收货检查完成", `本次核对收取 ${r.received || 0} 件，剩余待收货 ${r.pending_count || 0} 件${suffix}`);
        await refreshTransactions();
        await refreshStatus();
      } else {
        toast("收货检查提示", r.error || "请稍后重试");
      }
    } catch (e) {
      toast("收货检查失败", e.message || "");
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  });
  if (window.AndroidAether) {
    const btnFloat = el("btn-dash-float");
    const btnBg = el("btn-dash-bg");
    if (btnFloat && window.AndroidAether.enterFloatingMode) {
      btnFloat.classList.remove("hidden");
      btnFloat.addEventListener("click", () => window.AndroidAether.enterFloatingMode());
    }
    if (btnBg && window.AndroidAether.minimizeToBackground) {
      btnBg.classList.remove("hidden");
      btnBg.addEventListener("click", () => window.AndroidAether.minimizeToBackground());
    }
  }
  el("edit-tx-cancel")?.addEventListener("click", () => {
    el("edit-tx-overlay")?.classList.add("hidden");
    delete el("edit-tx-overlay")?.dataset.editType;
    delete el("edit-tx-overlay")?.dataset.editIdx;
  });
  el("edit-tx-save")?.addEventListener("click", async () => {
    const ov = el("edit-tx-overlay");
    const type = ov?.dataset?.editType;
    const idx = parseInt(ov?.dataset?.editIdx ?? "", 10);
    if (!type || !Number.isFinite(idx)) return;
    const nameVal = (el("edit-tx-name")?.value ?? "").trim();
    const priceVal = el("edit-tx-price")?.value;
    const price = priceVal ? parseFloat(priceVal) : NaN;
    const goodsIdVal = el("edit-tx-goods-id")?.value;
    const goodsId = goodsIdVal ? parseInt(goodsIdVal, 10) : null;
    const marketPriceVal = el("edit-tx-market-price")?.value;
    const marketPrice = marketPriceVal ? parseFloat(marketPriceVal) : null;
    if (!Number.isFinite(price) || price <= 0) {
      toast("请输入有效金额");
      return;
    }
    const payload = { type, idx, name: nameVal || null, price: Math.round(price * 100) / 100 };
    if (goodsId !== null && !isNaN(goodsId)) payload.goods_id = goodsId;
    if (type === "purchase") {
      payload.market_price = (marketPriceVal === "" || !Number.isFinite(marketPrice) || marketPrice < 0) ? 0 : Math.round(marketPrice * 100) / 100;
      const assetidVal = (el("edit-tx-assetid")?.value ?? "").trim();
      payload.assetid = assetidVal || null;
      const statusVal = el("edit-tx-listing")?.value;
      payload.pending_receipt = statusVal === "2";
      payload.listing = statusVal === "1";
    }
    try {
      const r = await fetchJson(API + "/transaction", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      if (r.ok) {
        ov.classList.add("hidden");
        delete ov.dataset.editType;
        delete ov.dataset.editIdx;
        refreshTransactions();
        toast("已保存");
      } else {
        toast("保存失败", r.error || "");
      }
    } catch (e) {
      toast("保存失败", e.message || "");
    }
  });
  el("sell-tx-price")?.addEventListener("input", () => {
    const ov = el("sell-tx-overlay");
    const box = el("sell-tx-calc-preview");
    if (!box) return;
    const net = parseFloat(el("sell-tx-price")?.value || "");
    const mkt = ov?.dataset?.sellMarketPrice ? parseFloat(ov.dataset.sellMarketPrice) : NaN;
    const cost = ov?.dataset?.sellCostPrice ? parseFloat(ov.dataset.sellCostPrice) : NaN;
    const mktNote = Number.isFinite(mkt) && mkt > 0
      ? `现市场价 ¥${mkt.toFixed(2)}（税后参考 ¥${(mkt / 1.15).toFixed(2)}）`
      : "";
    if (!Number.isFinite(net) || net <= 0) {
      box.textContent = mktNote ? `${mktNote}；输入税后到手自动显示折合税前标价` : "输入实收金额后，将自动显示对应税前标价与当前参考价。";
      return;
    }
    const pre = net * 1.15;
    const fee = pre - net;
    const parts = [`税后实收 <b>¥${net.toFixed(2)}</b> → 折合税前标价 <b>¥${pre.toFixed(2)}</b>（含税费约 ¥${fee.toFixed(2)}）`];
    if (Number.isFinite(cost) && cost > 0) {
      const pl = net - cost;
      parts.push(`<span class="${pl >= 0 ? "text-ok" : "text-bad"}">预估自用盈亏 ${pl >= 0 ? "+" : ""}¥${pl.toFixed(2)}</span>`);
    }
    if (mktNote) parts.push(escapeHtml(mktNote));
    box.innerHTML = parts.join(" · ");
  });
  el("sell-tx-cancel")?.addEventListener("click", () => {
    el("sell-tx-overlay")?.classList.add("hidden");
    delete el("sell-tx-overlay")?.dataset.sellIdx;
    delete el("sell-tx-overlay")?.dataset.sellIdxList;
  });
  el("sell-tx-confirm")?.addEventListener("click", async () => {
    const ov = el("sell-tx-overlay");
    const priceVal = el("sell-tx-price")?.value;
    const salePrice = priceVal ? parseFloat(priceVal) : NaN;
    if (!Number.isFinite(salePrice) || salePrice <= 0) {
      toast("请输入有效售出价格");
      return;
    }
    const listJson = ov?.dataset?.sellIdxList;
    const idxList = listJson ? (() => { try { return JSON.parse(listJson); } catch { return []; } })() : null;
    const singleIdx = listJson ? null : parseInt(ov?.dataset?.sellIdx ?? "", 10);
    const indices = Array.isArray(idxList) && idxList.length ? idxList : (Number.isFinite(singleIdx) ? [singleIdx] : []);
    if (!indices.length) return;
    try {
      const priceRounded = Math.round(salePrice * 100) / 100;
      for (const idx of indices) {
        const r = await fetchJson(API + "/transaction", {
          method: "PUT",
          body: JSON.stringify({ type: "purchase", idx, sale_proceeds: priceRounded }),
        });
        if (!r.ok) {
          toast("操作失败", r.error || "");
          return;
        }
      }
      ov.classList.add("hidden");
      delete ov.dataset.sellIdx;
      delete ov.dataset.sellIdxList;
      if (indices.length > 1) holdingsMultiSelectMode = false;
      refreshTransactions();
      toast(indices.length > 1 ? `已批量记录售出 ${indices.length} 条` : "已记录售出");
    } catch (e) {
      toast("操作失败", e.message || "");
    }
  });
  el("btn-holdings-multiselect")?.addEventListener("click", () => {
    holdingsMultiSelectMode = !holdingsMultiSelectMode;
    refreshTransactions();
  });
  el("btn-history-multiselect")?.addEventListener("click", () => {
    historyMultiSelectMode = !historyMultiSelectMode;
    refreshTransactions();
  });
  el("btn-history-batch-del")?.addEventListener("click", async () => {
    const checked = document.querySelectorAll("#transactions-table-purchase-history .history-checkbox:checked");
    const indices = Array.from(checked).map((cb) => parseInt(cb.dataset.idx, 10)).filter((n) => Number.isFinite(n));
    if (!indices.length) {
      toast("请先勾选要删除的项");
      return;
    }
    if (!(await appConfirm(`确定删除所选 ${indices.length} 条记录？删除后将从持有饰品与操作记录中同时移除。`, { title: "批量删除记录", danger: true, confirmText: "删除" }))) return;
    try {
      const sorted = indices.slice().sort((a, b) => b - a);
      for (const idx of sorted) {
        const r = await fetchJson(API + "/transaction?" + new URLSearchParams({ type: "purchase", idx }), { method: "DELETE" });
        if (!r.ok) { toast("删除失败", r.error || ""); return; }
      }
      historyMultiSelectMode = false;
      refreshTransactions();
      toast(`已删除 ${indices.length} 条`);
    } catch (e) {
      toast("删除失败", e.message || "");
    }
  });
  el("btn-holdings-batch-del")?.addEventListener("click", async () => {
    const checked = document.querySelectorAll("#transactions-table-purchases .holding-checkbox:checked");
    const indices = Array.from(checked).map((cb) => parseInt(cb.dataset.idx, 10)).filter((n) => Number.isFinite(n));
    if (!indices.length) {
      toast("请先勾选要删除的项");
      return;
    }
    if (!(await appConfirm(`确定删除所选 ${indices.length} 条记录？`, { title: "批量删除记录", danger: true, confirmText: "删除" }))) return;
    try {
      const sorted = indices.slice().sort((a, b) => b - a);
      for (const idx of sorted) {
        const r = await fetchJson(API + "/transaction?" + new URLSearchParams({ type: "purchase", idx }), { method: "DELETE" });
        if (!r.ok) { toast("删除失败", r.error || ""); return; }
      }
      holdingsMultiSelectMode = false;
      refreshTransactions();
      toast(`已删除 ${indices.length} 条`);
    } catch (e) {
      toast("删除失败", e.message || "");
    }
  });
  el("btn-holdings-batch-sell")?.addEventListener("click", () => {
    const checked = document.querySelectorAll("#transactions-table-purchases .holding-checkbox:checked");
    const indices = Array.from(checked).map((cb) => parseInt(cb.dataset.idx, 10)).filter((n) => Number.isFinite(n));
    if (!indices.length) {
      toast("请先勾选要售出的项");
      return;
    }
    const allRows = typeof lastEnrichData !== "undefined" && Array.isArray(lastEnrichData) ? lastEnrichData : [];
    const blocked = indices.find((idx) => {
      const row = allRows.find((x) => x.type === "purchase" && x.idx === idx);
      return row && ((row.trade_protected && !row.listing) || row.pending_receipt || row.reversed);
    });
    if (blocked !== undefined) {
      toast("无法批量出售", "所选物品中包含 7 天交易保护期、待收货或已撤回记录，请取消勾选后再试");
      return;
    }
    const nameEl = el("sell-tx-item-name");
    if (nameEl) nameEl.textContent = `批量售出（共 ${indices.length} 条）`;
    el("sell-tx-overlay").dataset.sellIdxList = JSON.stringify(indices);
    delete el("sell-tx-overlay").dataset.sellIdx;
    el("sell-tx-price").value = "";
    el("sell-tx-overlay").classList.remove("hidden");
    el("sell-tx-price")?.focus();
  });
  el("btn-theme")?.addEventListener("click", () => Theme.cycle());
  el("steam-token-circle")?.addEventListener("click", handleSteamGuardClick);
}
function setupScrollToTop() {
  const btn = el("scroll-top-btn");
  if (!btn) return;
  const panels = document.querySelectorAll(".panel");
  const check = () => {
    const active = document.querySelector(".panel.active");
    if (active && active.scrollTop > 200) btn.classList.add("visible");
    else btn.classList.remove("visible");
  };
  panels.forEach(p => p.addEventListener("scroll", check, { passive: true }));
  btn.addEventListener("click", () => {
    const active = document.querySelector(".panel.active");
    if (active) active.scrollTo({ top: 0, behavior: "smooth" });
  });
}
function setupKeyboardShortcuts() {
  const tabMap = { "1": "auto", "2": "inventory", "3": "purchases", "4": "purchase-history", "5": "analytics", "6": "sales", "7": "accounts", "8": "steam-guard", "9": "settings", "0": "debug" };
  document.addEventListener("keydown", async (e) => {
    if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA" || e.target.tagName === "SELECT" || e.target.isContentEditable) return;
    if (e.altKey && tabMap[e.key]) {
      e.preventDefault();
      await tabSwitch(tabMap[e.key]);
    }
  });
}
async function init() {
  handlePaymentNotificationLink();
  Theme.apply(Theme.get());
  if (window.matchMedia) {
    const mm = window.matchMedia("(prefers-color-scheme: dark)");
    mm.addEventListener?.("change", () => {
      if (Theme.get() === "system") Theme.apply("system");
    });
  }
  if (typeof _updateScrollBtn === "function") _updateScrollBtn();
  bindEvents();
  setupScrollToTop();
  setupKeyboardShortcuts();
  setupButtonInteractions();
  bindUXEvents();
  if (typeof loadRuntimeProfile === "function") {
    await loadRuntimeProfile();
  }

  let wizardShown = false;
  try {
    // 提前执行新手引导检查，避免被后续可能超时的库存请求阻塞
    wizardShown = await checkAndShowOnboardingWizard();
  } catch (e) {
    console.warn("Failed to check onboarding wizard:", e);
  }

  try {
    await loadConfig();
    await loadProxyConfig();
  } catch (e) {
    toast("加载配置失败", e.message || "请检查后端是否可用");
  }

  if (wizardShown) {
    // 如果弹出了引导，则不对无配置的 Steam 发起可能超时的库存请求，仅设置自动刷新
    setupInventoryAutoRefresh();
  } else {
    // 异步加载库存，避免因 Steam 网络问题阻塞页面其余部分的初始化和展示
    refreshInventory(true).then(() => {
      setupInventoryAutoRefresh();
    });
  }

  await refreshStatus();
  setInterval(refreshStatus, 2000);
  setInterval(() => {
    if (_countdownNextRoundAt > 0) {
      const countdownEl = el("next-round-countdown");
      if (countdownEl) {
        const rem = Math.max(0, Math.round(_countdownNextRoundAt - Date.now() / 1000));
        countdownEl.textContent = _fmtRemain(rem);
      }
    }
  }, 1000);
  setInterval(() => {
    if (document.querySelector("#panel-debug.active")) refreshLog();
  }, 1500);
}
function setupButtonInteractions() {
  document.addEventListener('mousemove', (e) => {
    const btn = e.target.closest('.btn');
    if (btn) {
      const rect = btn.getBoundingClientRect();
      const x = ((e.clientX - rect.left) / rect.width * 100).toFixed(0);
      const y = ((e.clientY - rect.top) / rect.height * 100).toFixed(0);
      btn.style.setProperty('--ripple-x', x + '%');
      btn.style.setProperty('--ripple-y', y + '%');
    }
  });
}
init();
