
let inventoryRefreshSeconds = 600;
let inventoryTimer = null;
let currentPriceRefreshMinutes = 10;
let currentPriceTimer = null;
function detectBrowserTimezone() {
  let name = "";
  try {
    name = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
  } catch (_err) {
    name = "";
  }
  const offsetMinutes = -new Date().getTimezoneOffset();
  return {
    name,
    offsetMinutes: Number.isFinite(offsetMinutes)
      ? Math.trunc(offsetMinutes)
      : undefined,
  };
}
function browserTimezoneLabel(timezone = detectBrowserTimezone()) {
  const offset = timezone.offsetMinutes;
  const offsetLabel = Number.isFinite(offset)
    ? `UTC${offset >= 0 ? "+" : "-"}${String(Math.floor(Math.abs(offset) / 60)).padStart(2, "0")}:${String(Math.abs(offset) % 60).padStart(2, "0")}`
    : "UTC offset unavailable";
  return timezone.name ? `${timezone.name} (${offsetLabel})` : offsetLabel;
}
const ALL_PAY_METHODS = ["buff_alipay", "buff_epay", "alipay", "wechat"];
function _payMethodDomId(method) {
  return "cfg-pay-" + method.replace(/_/g, "-");
}
function syncPaymentPriority() {
  const priority = el("cfg-pay-priority");
  if (!priority) return;
  const selected = ALL_PAY_METHODS.filter(method => el(_payMethodDomId(method))?.checked);
  priority.disabled = selected.length <= 1;
  if (selected.length === 1) priority.value = selected[0];
}

function syncDesktopPaymentDuration() {
  const duration = el("cfg-desktop-payment-duration");
  if (duration) duration.disabled = !el("cfg-desktop-payment-enabled")?.checked;
}

function paymentMethodsFromForm() {
  if (!ALL_PAY_METHODS.some(m => el(_payMethodDomId(m)))) return undefined;
  const selected = ALL_PAY_METHODS.filter(method => el(_payMethodDomId(method))?.checked);
  if (!selected.length) throw new Error("请至少选择一种支付方式");
  const preferred = el("cfg-pay-priority")?.value;
  return selected.includes(preferred) ? [preferred, ...selected.filter(method => method !== preferred)] : selected;
}

async function loadConfig() {
  const d = await fetchJson(API + "/config");
  const c = d.config || {};
  const i = c.iflow || {};
  const b = c.buff || {};
  const p = c.pipeline || {};
  const s = c.stability || {};
  const inv = c.inventory || {};
  const sys = c.system || {};
  const gGames = el("cfg-games");
  if (gGames) gGames.value = i.type || i.games || "";
  const gPlatforms = el("cfg-platforms");
  if (gPlatforms) gPlatforms.value = i.platforms || "";
  const gSort = el("cfg-sort_by");
  if (gSort) gSort.value = i.sort_by || "";
  const gMinPrice = el("cfg-min_price");
  if (gMinPrice) gMinPrice.value = i.min_price ?? "";
  const gMaxPrice = el("cfg-max_price");
  if (gMaxPrice) gMaxPrice.value = i.max_price ?? "";
  const gMinVolume = el("cfg-min_volume");
  if (gMinVolume) gMinVolume.value = i.min_volume ?? "";
  const payMethods = b.pay_methods?.length ? b.pay_methods : [(b.pay_method || "alipay").toLowerCase()];
  ALL_PAY_METHODS.forEach(method => {
    const checkbox = el(_payMethodDomId(method));
    if (checkbox) checkbox.checked = payMethods.includes(method);
  });
  const payPriority = el("cfg-pay-priority");
  if (payPriority) payPriority.value = payMethods[0];
  syncPaymentPriority();
  const gTarget = el("cfg-target_balance");
  if (gTarget) gTarget.value = p.target_balance ?? "";
  const gMaxDisc = el("cfg-max_discount");
  if (gMaxDisc) gMaxDisc.value = p.max_discount ?? 0.8;
  const gHugeProfitOffset = el("cfg-huge_profit_offset");
  if (gHugeProfitOffset) gHugeProfitOffset.value = p.huge_profit_offset ?? "";
  const gIflowTopN = el("cfg-iflow_top_n");
  if (gIflowTopN) gIflowTopN.value = p.iflow_top_n ?? "";
  const gExclude = el("cfg-exclude_keywords");
  if (gExclude) gExclude.value = (p.exclude_keywords && p.exclude_keywords.length > 0 ? p.exclude_keywords : ["印花"]).join("\n");
  const gCv = el("cfg-cv_threshold");
  if (gCv) gCv.value = s.cv_threshold ?? "";
  const gR2 = el("cfg-r2_threshold");
  if (gR2) gR2.value = s.r2_threshold ?? "";
  const gPpCeil = el("cfg-price_percentile_ceil");
  if (gPpCeil) gPpCeil.value = s.price_percentile_ceil ?? "";
  const gR2Rising = el("cfg-r2_rising_threshold");
  if (gR2Rising) gR2Rising.value = s.r2_rising_threshold ?? "";
  const gSlopeCeil = el("cfg-slope_pct_ceil");
  if (gSlopeCeil) gSlopeCeil.value = s.slope_pct_ceil ?? "";
  const gMaCeil = el("cfg-ma_deviation_ceil");
  if (gMaCeil) gMaCeil.value = s.ma_deviation_ceil ?? "";
  const gLpMa30Ceil = el("cfg-last_price_ma30_ceil");
  if (gLpMa30Ceil) gLpMa30Ceil.value = s.last_price_ma30_ceil ?? "";
  const gSlopeFloor = el("cfg-slope_stable_floor");
  if (gSlopeFloor) gSlopeFloor.value = s.slope_stable_floor ?? "";
  const gPpRising = el("cfg-price_percentile_ceil_rising");
  if (gPpRising) gPpRising.value = s.price_percentile_ceil_rising ?? "";
  const gUseVwap = el("cfg-use_vwap");
  if (gUseVwap) gUseVwap.checked = s.use_vwap !== false;
  const gRetrySec = el("cfg-retry_interval_seconds");
  if (gRetrySec) gRetrySec.value = p.retry_interval_seconds ?? "";
  const verboseCb = el("cfg-verbose-debug");
  if (verboseCb) verboseCb.checked = !!p.verbose_debug;
  const steamListingsDebugCb = el("cfg-steam-listings-debug");
  if (steamListingsDebugCb) steamListingsDebugCb.checked = !!p.steam_listings_debug;
  const sellStrategy = el("cfg-sell_strategy");
  if (sellStrategy) sellStrategy.value = String(p.sell_strategy ?? 1);
  const sellOffset = el("cfg-sell_price_offset");
  if (sellOffset) sellOffset.value = p.sell_price_offset ?? "";
  const wallVol = el("cfg-sell_price_wall_volume");
  if (wallVol) wallVol.value = p.sell_price_wall_volume ?? "";
  const maxIgnore = el("cfg-sell_price_max_ignore_volume");
  if (maxIgnore) maxIgnore.value = p.sell_price_max_ignore_volume ?? "";
  const sellTrendDays = el("cfg-sell_trend_days");
  if (sellTrendDays) sellTrendDays.value = p.sell_trend_days ?? "";
  const maxListingsPerItem = el("cfg-max_listings_per_item");
  if (maxListingsPerItem) maxListingsPerItem.value = p.max_listings_per_item ?? "";
  const listingDelayEl = el("cfg-listing_delay_seconds");
  if (listingDelayEl) listingDelayEl.value = p.listing_delay_seconds ?? "";
  const resellRatioEl = el("cfg-resell_ratio");
  if (resellRatioEl) resellRatioEl.value = p.resell_ratio ?? "";
  const safeHardCap = el("cfg-safe_purchase_hard_qty_cap");
  if (safeHardCap) safeHardCap.value = p.safe_purchase_hard_qty_cap ?? "";
  const safeLiqRatio = el("cfg-safe_purchase_liquidity_ratio");
  if (safeLiqRatio) safeLiqRatio.value = p.safe_purchase_liquidity_ratio ?? "";
  const safeLowPriceThresh = el("cfg-safe_purchase_low_price_threshold");
  if (safeLowPriceThresh) safeLowPriceThresh.value = p.safe_purchase_low_price_threshold ?? "";
  const safeLowPricePenalty = el("cfg-safe_purchase_low_price_penalty");
  if (safeLowPricePenalty) safeLowPricePenalty.value = p.safe_purchase_low_price_penalty ?? "";
  const safeLowPriceCap = el("cfg-safe_purchase_low_price_hard_cap");
  if (safeLowPriceCap) safeLowPriceCap.value = p.safe_purchase_low_price_hard_cap ?? "";
  const sellPressureN = el("cfg-sell_pressure_orders_n");
  if (sellPressureN) sellPressureN.value = p.sell_pressure_orders_n ?? "";
  const sellPressureThresh = el("cfg-sell_pressure_threshold");
  if (sellPressureThresh) sellPressureThresh.value = p.sell_pressure_threshold ?? "";
  const currentPriceRefreshEl = el("cfg-current-price-refresh-minutes");
  if (currentPriceRefreshEl) currentPriceRefreshEl.value = p.current_price_refresh_minutes ?? "";
  currentPriceRefreshMinutes = parseInt(p.current_price_refresh_minutes, 10) || currentPriceRefreshMinutes || 10;
  const gStartTimeLimitEnabled = el("cfg-start-time-limit-enabled");
  if (gStartTimeLimitEnabled) gStartTimeLimitEnabled.checked = !!p.start_time_limit_enabled;
  const gStartTimeHour = el("cfg-start-time-hour");
  if (gStartTimeHour) gStartTimeHour.value = p.start_time_hour ?? "";
  const gEndTimeHour = el("cfg-end-time-hour");
  if (gEndTimeHour) gEndTimeHour.value = p.end_time_hour ?? "";
  const gFxSafetyBuffer = el("cfg-fx-safety-buffer");
  if (gFxSafetyBuffer) gFxSafetyBuffer.value = p.fx_safety_buffer ?? 0.015;
  const timezoneDisplay = el("cfg-timezone-display");
  if (timezoneDisplay) {
    timezoneDisplay.textContent = `时间判断采用当前浏览器时区：${browserTimezoneLabel()}`;
  }
  const invInput = el("cfg-inv-refresh");
  if (invInput) invInput.value = inv.refresh_seconds ?? "";
  inventoryRefreshSeconds = parseInt(inv.refresh_seconds, 10) || inventoryRefreshSeconds || 600;
  const n = c.notify || {};
  const gDesktopPayment = el("cfg-desktop-payment-enabled");
  if (gDesktopPayment) gDesktopPayment.checked = n.desktop_payment_enabled !== false;
  const gDesktopDuration = el("cfg-desktop-payment-duration");
  if (gDesktopDuration) gDesktopDuration.value = n.desktop_payment_duration_seconds ?? 30;
  syncDesktopPaymentDuration();
  const gPush = el("cfg-pushplus_token");
  if (gPush) gPush.value = n.pushplus_token ?? "";
  const gHoldingsReport = el("cfg-holdings_report_interval_hours");
  if (gHoldingsReport) gHoldingsReport.value = n.holdings_report_interval_hours ?? "";
  const gHoldingsThreshold = el("cfg-holdings_report_change_threshold_pct");
  if (gHoldingsThreshold) gHoldingsThreshold.value = n.holdings_report_change_threshold_pct ?? "";
  const gHoldingsDropEnabled = el("cfg-holdings-drop-enabled");
  if (gHoldingsDropEnabled) gHoldingsDropEnabled.checked = n.holdings_report_drop_enabled !== false;
  const gEmailUser = el("cfg-email_user");
  if (gEmailUser) gEmailUser.value = n.email_user ?? "";
  const gEmailPass = el("cfg-email_pass");
  if (gEmailPass) gEmailPass.value = n.email_pass ?? "";
  const gImap = el("cfg-imap_server");
  if (gImap) gImap.value = n.imap_server ?? "";
  const gTargetSender = el("cfg-target_sender");
  if (gTargetSender) gTargetSender.value = n.target_sender ?? "";
  const gAllowedSender = el("cfg-allowed_sender");
  if (gAllowedSender) gAllowedSender.value = n.allowed_sender ?? "";
  const gSubSuccess = el("cfg-subject_success");
  if (gSubSuccess) gSubSuccess.value = n.subject_success ?? "";
  const gSubFail = el("cfg-subject_fail");
  if (gSubFail) gSubFail.value = n.subject_fail ?? "";
  const gEmailTimeout = el("cfg-email_timeout_seconds");
  if (gEmailTimeout) gEmailTimeout.value = n.email_timeout_seconds ?? "";
  const sg = c.steam_guard || {};
  const gSteamSecret = el("cfg-steam-shared-secret");
  if (gSteamSecret) gSteamSecret.value = sg.shared_secret ?? "";
  const sc = c.steam_confirm || {};
  const gAutoConfirm = el("cfg-steam-auto-confirm");
  if (gAutoConfirm) gAutoConfirm.checked = !!sc.enabled;
  const gIdentitySecret = el("cfg-steam-identity-secret");
  if (gIdentitySecret) gIdentitySecret.value = sc.identity_secret ?? "";
  const gDeviceId = el("cfg-steam-device-id");
  if (gDeviceId) gDeviceId.value = sc.device_id ?? "";
  const gFx = el("cfg-exchange-refresh-hours");
  if (gFx) gFx.value = sys.exchange_rate_refresh_hours ?? "";
  const gBuffKeepalive = el("cfg-buff-session-keepalive-enabled");
  if (gBuffKeepalive) gBuffKeepalive.checked = sys.buff_session_keepalive_enabled === true;
  const gKeepaliveHours = el("cfg-session-keepalive-hours");
  if (gKeepaliveHours) gKeepaliveHours.value = sys.session_keepalive_hours ?? 4;
  const gUiScale = el("cfg-ui_scale");
  if (gUiScale) {
    gUiScale.value = sys.ui_scale || "0.7";
    document.documentElement.style.zoom = sys.ui_scale || "0.7";
    gUiScale.addEventListener("change", (e) => {
      document.documentElement.style.zoom = e.target.value;
    });
  }
  const sd = c.steam_deals || {};
  const gSdEnabled = el("cfg-steam-deals-enabled");
  if (gSdEnabled) gSdEnabled.checked = !!sd.enabled;
  const gSdRefresh = el("cfg-steam-deals-auto-refresh-days");
  if (gSdRefresh) gSdRefresh.value = sd.auto_refresh_days ?? "";
  const gSdGameThreads = el("cfg-steam-deals-game-threads");
  if (gSdGameThreads) gSdGameThreads.value = sd.max_game_threads ?? "";
  const gSdRegionThreads = el("cfg-steam-deals-region-threads");
  if (gSdRegionThreads) gSdRegionThreads.value = sd.max_region_threads ?? "";
  const ds = c.data_source || {};
  const gDsMode = el("cfg-ds-mode");
  if (gDsMode) gDsMode.value = ds.mode || "load_balance";
  const gDsBalSteam = el("cfg-ds-balance-steam");
  if (gDsBalSteam) gDsBalSteam.checked = ds.balance_steam_queries !== false;
  const gDsFallback429 = el("cfg-ds-fallback-429");
  if (gDsFallback429) gDsFallback429.checked = ds.allow_fallback_on_429 !== false;
  const qa = c.csqaq || {};
  const gQaEnabled = el("cfg-csqaq-enabled");
  if (gQaEnabled) gQaEnabled.checked = !!qa.enabled;
  const gQaToken = el("cfg-csqaq-token");
  if (gQaToken) gQaToken.value = qa.api_token ?? "";
  const gQaAutoBind = el("cfg-csqaq-auto-bind");
  if (gQaAutoBind) gQaAutoBind.checked = qa.auto_bind_ip !== false;
  const gQaUseProxy = el("cfg-csqaq-use-proxy");
  if (gQaUseProxy) gQaUseProxy.checked = !!qa.use_proxy;
  const sOpen = c.steamdt_open || {};
  const gSoEnabled = el("cfg-steamdt-open-enabled");
  if (gSoEnabled) gSoEnabled.checked = !!sOpen.enabled;
  const gSoKey = el("cfg-steamdt-open-key");
  if (gSoKey) gSoKey.value = sOpen.api_key ?? "";
  // 加载完成后刷新 UX 状态组件与数据源配额状态
  updateUXStatus(c);
  refreshDataSourceRateStatus();
}

function formToConfig() {
  const browserTimezone = detectBrowserTimezone();
  const payMethods = paymentMethodsFromForm();
  const readNumberInput = (id) => {
    const node = el(id);
    if (!node) return undefined;
    const raw = String(node.value ?? "").trim();
    if (raw === "") return undefined;
    const value = Number(raw);
    return Number.isFinite(value) ? value : undefined;
  };
  const readIntInput = (id) => {
    const value = readNumberInput(id);
    return value === undefined ? undefined : Math.trunc(value);
  };
  return compactConfig({
    iflow: {
      type: el("cfg-games") ? el("cfg-games").value.trim() : undefined,
      platforms: el("cfg-platforms") ? el("cfg-platforms").value.trim() : undefined,
      sort_by: el("cfg-sort_by") ? el("cfg-sort_by").value.trim() : undefined,
      min_price: readNumberInput("cfg-min_price"),
      max_price: readNumberInput("cfg-max_price"),
      min_volume: readIntInput("cfg-min_volume"),
    },
    buff: {
      pay_methods: payMethods,
      pay_method: payMethods?.[0],
      game: el("cfg-buff-game") ? el("cfg-buff-game").value.trim() : undefined,
      price_tolerance: el("cfg-price_tolerance") ? parseFloat(el("cfg-price_tolerance").value) || undefined : undefined,
    },
    pipeline: {
      target_balance: el("cfg-target_balance") ? parseFloat(el("cfg-target_balance").value) || undefined : undefined,
      max_discount: el("cfg-max_discount") ? parseFloat(el("cfg-max_discount").value) || undefined : undefined,
      huge_profit_offset: el("cfg-huge_profit_offset") ? parseFloat(el("cfg-huge_profit_offset").value) : undefined,
      iflow_top_n: el("cfg-iflow_top_n") ? parseInt(el("cfg-iflow_top_n").value, 10) || undefined : undefined,
      sell_price_ratio: el("cfg-sell_ratio") ? parseFloat(el("cfg-sell_ratio").value) || undefined : undefined,
      retry_interval_seconds: el("cfg-retry_interval_seconds") ? parseInt(el("cfg-retry_interval_seconds").value, 10) || undefined : undefined,
      exclude_keywords: el("cfg-exclude_keywords") ? Array.from(
        new Set(
          (el("cfg-exclude_keywords").value || "")
            .split(/\n/)
            .map((s) => s.trim())
            .filter(Boolean)
        )
      ) : undefined,
      verbose_debug: el("cfg-verbose-debug") ? el("cfg-verbose-debug").checked : false,
      steam_listings_debug: el("cfg-steam-listings-debug") ? el("cfg-steam-listings-debug").checked : false,
      sell_strategy: el("cfg-sell_strategy") ? parseInt(el("cfg-sell_strategy").value, 10) || 1 : undefined,
      sell_price_offset: el("cfg-sell_price_offset") ? parseFloat(el("cfg-sell_price_offset").value) || 0 : undefined,
      sell_price_wall_volume: el("cfg-sell_price_wall_volume") ? parseInt(el("cfg-sell_price_wall_volume").value, 10) : undefined,
      sell_price_max_ignore_volume: el("cfg-sell_price_max_ignore_volume") ? parseInt(el("cfg-sell_price_max_ignore_volume").value, 10) : undefined,
      sell_trend_days: el("cfg-sell_trend_days") ? parseInt(el("cfg-sell_trend_days").value, 10) || undefined : undefined,
      max_listings_per_item: el("cfg-max_listings_per_item") ? parseInt(el("cfg-max_listings_per_item").value, 10) || undefined : undefined,
      listing_delay_seconds: el("cfg-listing_delay_seconds") ? parseInt(el("cfg-listing_delay_seconds").value, 10) || undefined : undefined,
      resell_ratio: el("cfg-resell_ratio") ? parseFloat(el("cfg-resell_ratio").value) || undefined : undefined,
      safe_purchase_hard_qty_cap: el("cfg-safe_purchase_hard_qty_cap") ? parseInt(el("cfg-safe_purchase_hard_qty_cap").value, 10) : undefined,
      safe_purchase_liquidity_ratio: el("cfg-safe_purchase_liquidity_ratio") ? parseFloat(el("cfg-safe_purchase_liquidity_ratio").value) : undefined,
      safe_purchase_low_price_threshold: el("cfg-safe_purchase_low_price_threshold") ? parseFloat(el("cfg-safe_purchase_low_price_threshold").value) : undefined,
      safe_purchase_low_price_penalty: el("cfg-safe_purchase_low_price_penalty") ? parseFloat(el("cfg-safe_purchase_low_price_penalty").value) : undefined,
      safe_purchase_low_price_hard_cap: el("cfg-safe_purchase_low_price_hard_cap") ? parseInt(el("cfg-safe_purchase_low_price_hard_cap").value, 10) : undefined,
      sell_pressure_orders_n: el("cfg-sell_pressure_orders_n") ? parseInt(el("cfg-sell_pressure_orders_n").value, 10) : undefined,
      sell_pressure_threshold: el("cfg-sell_pressure_threshold") ? parseFloat(el("cfg-sell_pressure_threshold").value) : undefined,
      current_price_refresh_minutes: el("cfg-current-price-refresh-minutes") ? parseInt(el("cfg-current-price-refresh-minutes").value, 10) || undefined : undefined,
      start_time_limit_enabled: !!el("cfg-start-time-limit-enabled")?.checked,
      start_time_hour: el("cfg-start-time-hour") ? (parseInt(el("cfg-start-time-hour").value, 10) >= 0 && parseInt(el("cfg-start-time-hour").value, 10) <= 23 ? parseInt(el("cfg-start-time-hour").value, 10) : undefined) : undefined,
      end_time_hour: el("cfg-end-time-hour") ? (parseInt(el("cfg-end-time-hour").value, 10) >= 0 && parseInt(el("cfg-end-time-hour").value, 10) <= 23 ? parseInt(el("cfg-end-time-hour").value, 10) : undefined) : undefined,
      fx_safety_buffer: el("cfg-fx-safety-buffer") ? (Number.isFinite(parseFloat(el("cfg-fx-safety-buffer").value)) ? parseFloat(el("cfg-fx-safety-buffer").value) : 0.015) : undefined,
    },
    stability: {
      days: el("cfg-stability-days") ? parseInt(el("cfg-stability-days").value, 10) || undefined : undefined,
      cv_threshold: el("cfg-cv_threshold") ? parseFloat(el("cfg-cv_threshold").value) || undefined : undefined,
      r2_threshold: el("cfg-r2_threshold") ? parseFloat(el("cfg-r2_threshold").value) || undefined : undefined,
      price_percentile_ceil: el("cfg-price_percentile_ceil") ? parseFloat(el("cfg-price_percentile_ceil").value) : undefined,
      r2_rising_threshold: el("cfg-r2_rising_threshold") ? parseFloat(el("cfg-r2_rising_threshold").value) : undefined,
      slope_pct_ceil: el("cfg-slope_pct_ceil") ? parseFloat(el("cfg-slope_pct_ceil").value) : undefined,
      ma_deviation_ceil: el("cfg-ma_deviation_ceil") ? parseFloat(el("cfg-ma_deviation_ceil").value) : undefined,
      last_price_ma30_ceil: el("cfg-last_price_ma30_ceil") ? parseFloat(el("cfg-last_price_ma30_ceil").value) : undefined,
      slope_stable_floor: el("cfg-slope_stable_floor") ? parseFloat(el("cfg-slope_stable_floor").value) : undefined,
      price_percentile_ceil_rising: el("cfg-price_percentile_ceil_rising") ? parseFloat(el("cfg-price_percentile_ceil_rising").value) : undefined,
      use_vwap: el("cfg-use_vwap") ? el("cfg-use_vwap").checked : undefined,
    },
    inventory: {
      refresh_seconds: el("cfg-inv-refresh") ? parseInt(el("cfg-inv-refresh").value, 10) || undefined : undefined,
    },
    notify: {
      desktop_payment_enabled: el("cfg-desktop-payment-enabled") ? el("cfg-desktop-payment-enabled").checked : undefined,
      desktop_payment_duration_seconds: readIntInput("cfg-desktop-payment-duration"),
      pushplus_token: el("cfg-pushplus_token") ? el("cfg-pushplus_token").value.trim() : undefined,
      holdings_report_interval_hours: el("cfg-holdings_report_interval_hours") ? parseInt(el("cfg-holdings_report_interval_hours").value, 10) : undefined,
      holdings_report_change_threshold_pct: el("cfg-holdings_report_change_threshold_pct") ? parseFloat(el("cfg-holdings_report_change_threshold_pct").value) : undefined,
      holdings_report_drop_enabled: el("cfg-holdings-drop-enabled") ? !!el("cfg-holdings-drop-enabled").checked : undefined,
      email_user: el("cfg-email_user") ? el("cfg-email_user").value.trim() : undefined,
      email_pass: el("cfg-email_pass") ? el("cfg-email_pass").value.trim() : undefined,
      imap_server: el("cfg-imap_server") ? el("cfg-imap_server").value.trim() : undefined,
      target_sender: el("cfg-target_sender") ? el("cfg-target_sender").value.trim() : undefined,
      allowed_sender: el("cfg-allowed_sender") ? el("cfg-allowed_sender").value.trim() : undefined,
      subject_success: el("cfg-subject_success") ? el("cfg-subject_success").value.trim() : undefined,
      subject_fail: el("cfg-subject_fail") ? el("cfg-subject_fail").value.trim() : undefined,
      email_timeout_seconds: el("cfg-email_timeout_seconds") ? parseInt(el("cfg-email_timeout_seconds").value, 10) || undefined : undefined,
    },
    steam_guard: {
      shared_secret: el("cfg-steam-shared-secret") ? el("cfg-steam-shared-secret").value.trim() : undefined,
    },
    steam_confirm: {
      enabled: !!el("cfg-steam-auto-confirm")?.checked,
      identity_secret: el("cfg-steam-identity-secret") ? el("cfg-steam-identity-secret").value.trim() : undefined,
      device_id: el("cfg-steam-device-id") ? el("cfg-steam-device-id").value.trim() : undefined,
    },
    system: {
      exchange_rate_refresh_hours: el("cfg-exchange-refresh-hours") ? parseFloat(el("cfg-exchange-refresh-hours").value) || undefined : undefined,
      buff_session_keepalive_enabled: !!el("cfg-buff-session-keepalive-enabled")?.checked,
      session_keepalive_hours: readNumberInput("cfg-session-keepalive-hours"),
      timezone: browserTimezone.name,
      timezone_offset_minutes: browserTimezone.offsetMinutes,
      ui_scale: el("cfg-ui_scale") ? el("cfg-ui_scale").value : undefined,
    },
    steam_deals: {
      enabled: !!el("cfg-steam-deals-enabled")?.checked,
      auto_refresh_days: el("cfg-steam-deals-auto-refresh-days") ? parseInt(el("cfg-steam-deals-auto-refresh-days").value, 10) : undefined,
      max_game_threads: el("cfg-steam-deals-game-threads") ? parseInt(el("cfg-steam-deals-game-threads").value, 10) || undefined : undefined,
      max_region_threads: el("cfg-steam-deals-region-threads") ? parseInt(el("cfg-steam-deals-region-threads").value, 10) || undefined : undefined,
    },
    data_source: {
      mode: el("cfg-ds-mode") ? el("cfg-ds-mode").value : "load_balance",
      balance_steam_queries: el("cfg-ds-balance-steam") ? !!el("cfg-ds-balance-steam").checked : true,
      allow_fallback_on_429: el("cfg-ds-fallback-429") ? !!el("cfg-ds-fallback-429").checked : true,
    },
    csqaq: {
      enabled: !!el("cfg-csqaq-enabled")?.checked,
      api_token: el("cfg-csqaq-token") ? el("cfg-csqaq-token").value.trim() : "",
      auto_bind_ip: el("cfg-csqaq-auto-bind") ? !!el("cfg-csqaq-auto-bind").checked : true,
      use_proxy: !!el("cfg-csqaq-use-proxy")?.checked,
    },
    steamdt_open: {
      enabled: !!el("cfg-steamdt-open-enabled")?.checked,
      api_key: el("cfg-steamdt-open-key") ? el("cfg-steamdt-open-key").value.trim() : "",
    },
  });
}
function compactConfig(value) {
  if (Array.isArray(value)) return value.map(compactConfig);
  if (value && typeof value === "object") {
    const out = {};
    Object.entries(value).forEach(([key, val]) => {
      if (val === undefined) return;
      const cleaned = compactConfig(val);
      if (cleaned && typeof cleaned === "object" && !Array.isArray(cleaned) && Object.keys(cleaned).length === 0) return;
      out[key] = cleaned;
    });
    return out;
  }
  return value;
}
async function saveConfigFromForm() {
  // Capture the form before awaiting I/O so a concurrent refresh cannot
  // replace the user's pending checkbox values.
  const pending = formToConfig();
  const saved = await fetchJson(API + "/config", {
    method: "POST",
    body: JSON.stringify({ config: pending }),
  });
  if (!saved.ok) throw new Error(saved.error || "配置写入失败");
  await loadConfig();
  setupInventoryAutoRefresh();
}
async function startPipeline() {
  try {
    await saveConfigFromForm();
    const d = await fetchJson(API + "/config");
    const payload = { config: d.config || {} };
    let result = await fetchJson(API + "/pipeline/start", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (result && result.reconciliation_required) {
      const checkout = result.checkout || {};
      if (!checkout.intent_id) {
        toast(
          "BUFF 对账门禁文件异常",
          "无法安全识别原 checkout，请先备份并人工检查 config/buff_checkout_guard.json",
        );
        return;
      }
      const refs = [
        checkout.stage ? `stage=${checkout.stage}` : "",
        checkout.order_id ? `order_id=${checkout.order_id}` : "",
        checkout.batch_id ? `batch_id=${checkout.batch_id}` : "",
        checkout.goods_id ? `goods_id=${checkout.goods_id}` : "",
        Array.isArray(checkout.completed_order_ids) && checkout.completed_order_ids.length
          ? `completed_order_ids=${checkout.completed_order_ids.join(",")}`
          : "",
        checkout.reason ? `reason=${checkout.reason}` : "",
      ].filter(Boolean).join("\n");
      const confirmed = await appConfirm(
        `检测到上一次 BUFF 下单结果尚未对账。\n\n${refs || "未取得外部订单号"}\n\n请先在 BUFF 官网检查订单/批次状态。只有确认不会重复下单后，才能解除门禁并重新启动。`,
        {
          title: "BUFF 订单对账确认",
          danger: true,
          confirmText: "我已核对，解除门禁",
        },
      );
      if (!confirmed) {
        toast("启动已取消", "请先完成 BUFF 订单对账");
        return;
      }
      payload.acknowledge_buff_reconciliation = true;
      payload.buff_reconciliation_intent_id = checkout.intent_id || "";
      result = await fetchJson(API + "/pipeline/start", {
        method: "POST",
        body: JSON.stringify(payload),
      });
    }
    if (result && result.already_running) {
      toast("买入流水线已在运行");
    } else if (result && result.ok === false) {
      toast("启动失败", result.error || "请检查 BUFF 状态");
    } else {
      toast("启动请求已发送");
    }
    refreshStatus();
  } catch (e) {
    toast("启动失败", e.message || "请检查配置与后端日志");
  }
}
async function stopPipeline() {
  try {
    await fetchJson(API + "/pipeline/stop", { method: "POST" });
    toast("停止请求已发送");
    refreshStatus();
  } catch (e) {
    toast("停止失败", e.message || "请稍后再试");
  }
}
async function confirmPayment(ok) {
  try {
    await fetchJson(API + "/confirm_payment", { method: "POST", body: JSON.stringify({ ok }) });
    el("pending-payment")?.classList.add("hidden");
    toast(ok ? "已确认付款" : "已标记为失败");
    refreshStatus();
  } catch (e) {
    toast("操作失败", e.message || "请稍后再试");
  }
}
async function exportConfig() {
  try {
    const data = await fetchJson(API + "/export_full");
    const jsonText = JSON.stringify(data, null, 2);
    const pad = (n) => String(n).padStart(2, "0");
    const now = new Date();
    const fname = `aetherswap_backup_${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}.json`;
    if (window.AndroidAether && typeof window.AndroidAether.saveFileWithPicker === "function") {
      window.AndroidAether.saveFileWithPicker(fname, "application/json", jsonText);
      toast("请选择保存位置", `即将保存系统备份 ${fname}`);
      return;
    }
    const blob = new Blob([jsonText], { type: "application/json;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = fname;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    toast("已导出完整数据", `已下载 ${fname}`);
  } catch (e) {
    toast("导出失败", e.message || "请稍后再试");
  }
}
function isFullBackup(json) {
  return json && (typeof json.version === "number" || json.app_config != null || json.credentials != null || json.transactions != null || json.accounts != null);
}
async function importConfigFromFile(file) {
  if (!file) return;
  try {
    const text = await file.text();
    const json = JSON.parse(text);
    if (isFullBackup(json)) {
      const r = await fetchJson(API + "/import_full", { method: "POST", body: JSON.stringify(json) });
      if (!r.ok) throw new Error(r.error || "导入失败");
      await loadConfig();
      await refreshTransactions();
      await refreshAccounts();
      logLines = [];
      const out = el("log-output");
      if (out) out.dataset.lastIndex = "0";
      await refreshLog();
      toast("已恢复完整数据", "配置、账号、交易、凭证、操作记录");
    } else {
      await fetchJson(API + "/config", { method: "POST", body: JSON.stringify({ config: json }) });
      await loadConfig();
      toast("已导入配置", "仅应用配置已写入");
    }
  } catch (e) {
    toast("导入失败", e.message || "请确认 JSON 格式正确");
  } finally {
    const input = el("cfg-import-file");
    if (input) input.value = "";
  }
}
function setupInventoryAutoRefresh() {
  if (inventoryTimer) {
    clearInterval(inventoryTimer);
    inventoryTimer = null;
  }
  if (currentPriceTimer) {
    clearInterval(currentPriceTimer);
    currentPriceTimer = null;
  }
  if (inventoryRefreshSeconds && inventoryRefreshSeconds > 0) {
    inventoryTimer = setInterval(() => {
      refreshInventory(true);
    }, inventoryRefreshSeconds * 1000);
  }
  if (currentPriceRefreshMinutes && currentPriceRefreshMinutes > 0) {
    refreshMarketPrices(false, true);
    currentPriceTimer = setInterval(() => {
      refreshMarketPrices(true, true);
    }, currentPriceRefreshMinutes * 60 * 1000);
  }
}

// ---- 配置完整性检查 & 新手引导向导 ----
const WIZARD_SKIP_KEY = "aetherswap_onboard_skip";

function _wizardIsFirstTime(cfg, accounts, buffNoCookie) {
  const sg = cfg.steam_guard || {};
  const sc = cfg.steam_confirm || {};
  const n = cfg.notify || {};
  const noConfig = !sg.shared_secret && !sc.identity_secret && !n.pushplus_token;
  const noAccount = !accounts || accounts.length === 0;
  // 全未配置 或者 buff cookie 不存在也弹向导
  return (noConfig && noAccount) || buffNoCookie;
}

async function checkAndShowOnboardingWizard() {
  if (localStorage.getItem(WIZARD_SKIP_KEY) === "1") return false;
  let cfg = {}, accounts = [], buffNoCookie = false;
  try {
    const [cfgData, accData, statusData] = await Promise.all([
      fetchJson(API + "/config"),
      fetchJson(API + "/accounts"),
      fetchJson(API + "/status"),
    ]);
    cfg = cfgData.config || {};
    accounts = accData.accounts || [];
    buffNoCookie = !!statusData.buff_no_cookie;

    if (typeof _hasAnyAccount !== 'undefined') {
      _hasAnyAccount = accounts.length > 0;
    }
  } catch (e) { /* 网络错误时默认弹出 */ }
  if (!_wizardIsFirstTime(cfg, accounts, buffNoCookie)) return false;
  // 只有「其他都已配置、仅 Buff Cookie 缺失」时才直接跳到第 3 步
  const sg = cfg.steam_guard || {};
  const sc = cfg.steam_confirm || {};
  const n = cfg.notify || {};
  const configDone = sg.shared_secret && sc.identity_secret;
  const accountDone = accounts.length > 0;
  const onlyBuffMissing = buffNoCookie && configDone && accountDone;
  _showWizard(onlyBuffMissing);
  return true;
}

function _showWizard(startAtBuffStep = false) {
  // startAtBuffStep=true 仅当「其他已配置、仅 Buff Cookie 缺失」时才成立

  const overlay = el("onboard-wizard-overlay");
  if (!overlay) return;
  overlay.classList.remove("hidden");

  let currentStep = 0;
  const TOTAL_STEPS = 4; // steps 1-4 (0 is welcome)

  const dots = overlay.querySelectorAll(".wizard-dot");
  const lines = overlay.querySelectorAll(".wizard-line");
  const steps = overlay.querySelectorAll(".wizard-step");
  const btnNext = el("wizard-btn-next");
  const btnSkip = el("wizard-btn-skip");
  const noRemindCb = el("wizard-no-remind");

  // Buff relogin state
  let _buffReloginStarted = false;

  function updateProgress(step) {
    dots.forEach((d, i) => {
      d.classList.remove("active", "done");
      if (i < step) d.classList.add("done");
      else if (i === step) d.classList.add("active");
    });
    lines.forEach((l, i) => {
      l.classList.toggle("done", i < step);
    });
  }

  function updateButtons(step) {
    if (step === 0) {
      btnNext.textContent = "开始配置 →";
      btnSkip.textContent = "跳过全部";
    } else if (step === TOTAL_STEPS) {
      btnNext.textContent = "完成引导 ✓";
      btnSkip.textContent = "跳过";
    } else {
      btnNext.textContent = "下一步 →";
      btnSkip.textContent = "跳过此步";
    }
  }

  function goToStep(step) {
    currentStep = step;
    steps.forEach((s, i) => s.classList.toggle("active", i === step));
    updateProgress(step);
    updateButtons(step);

    // 进入 Buff 步骤时重置状态
    if (step === 3) {
      _buffReloginStarted = false;
      const doneBtn = el("wiz-buff-done");
      if (doneBtn) doneBtn.disabled = true;
      const statusEl = el("wiz-buff-status");
      if (statusEl) statusEl.textContent = "";
    }
  }

  const wizRestoreBtn = el("wiz-restore-btn");
  const wizRestoreFile = el("wiz-restore-file");
  const wizRestoreStatus = el("wiz-restore-status");
  if (wizRestoreBtn && wizRestoreFile) {
    wizRestoreBtn.onclick = () => wizRestoreFile.click();
    wizRestoreFile.onchange = async () => {
      const file = wizRestoreFile.files && wizRestoreFile.files[0];
      if (!file) return;
      wizRestoreBtn.disabled = true;
      if (wizRestoreStatus) { wizRestoreStatus.style.display = "block"; wizRestoreStatus.textContent = "⏳ 正在导入，请稍候…"; wizRestoreStatus.style.color = "var(--text-muted,#aaa)"; }
      try {
        const text = await file.text();
        const json = JSON.parse(text);
        if (!isFullBackup(json)) throw new Error("所选文件不是完整备份，请确认文件正确");
        const r = await fetchJson(API + "/import_full", { method: "POST", body: JSON.stringify(json) });
        if (!r.ok) throw new Error(r.error || "导入失败");
        if (wizRestoreStatus) { wizRestoreStatus.textContent = "✅ 数据已恢复！正在刷新…"; wizRestoreStatus.style.color = "#4ade80"; }
        await loadConfig();
        try { await refreshTransactions(); } catch { }
        try { await refreshAccounts(); } catch { }
        try { logLines = []; const out = el("log-output"); if (out) out.dataset.lastIndex = "0"; await refreshLog(); } catch { }
        toast("已从备份恢复全部数据", "配置、账号、交易记录均已导入");
        setTimeout(() => closeWizard(null), 900);
      } catch (e) {
        if (wizRestoreStatus) { wizRestoreStatus.textContent = "❌ " + (e.message || "导入失败，请确认 JSON 格式正确"); wizRestoreStatus.style.color = "#f87171"; }
        wizRestoreBtn.disabled = false;
      } finally {
        wizRestoreFile.value = "";
      }
    };
  }

  // Buff 登录按钮

  const buffOpenBtn = el("wiz-buff-open");
  const buffDoneBtn = el("wiz-buff-done");
  if (buffOpenBtn) {
    buffOpenBtn.onclick = async () => {
      buffOpenBtn.disabled = true;
      const statusEl = el("wiz-buff-status");
      if (statusEl) statusEl.textContent = "正在打开浏览器，请稍候…";
      if (typeof runtimeCanLaunchBrowser === "function" && !runtimeCanLaunchBrowser()) {
        if (statusEl) statusEl.textContent = "当前为服务器/无桌面模式，请手动粘贴 Buff Cookie。";
        const saved = await promptManualCookieLogin("buff", "", {
          refreshAfterSave: false,
          message: typeof runtimeManualLoginMessage === "function" ? runtimeManualLoginMessage("buff") : "",
        });
        if (saved) {
          if (statusEl) statusEl.textContent = "✅ Buff Cookie 已手动保存！";
          setTimeout(() => goToStep(currentStep + 1), 800);
        } else {
          buffOpenBtn.disabled = false;
        }
        return;
      }
      try {
        const r = await fetchJson(API + "/auth/buff/relogin_start", { method: "POST" });
        if (r.ok) {
          _buffReloginStarted = true;
          if (statusEl) statusEl.textContent = "✅ 浏览器已打开，请在其中完成 Buff 登录后点击「已完成登录」。";
          if (buffDoneBtn) buffDoneBtn.disabled = false;
        } else {
          const saved = await promptManualCookieLogin("buff", r.error || "", { refreshAfterSave: false });
          if (saved) {
            if (statusEl) statusEl.textContent = "✅ Buff Cookie 已手动保存！";
            setTimeout(() => goToStep(currentStep + 1), 800);
          } else {
            if (statusEl) statusEl.textContent = "❌ 打开失败：" + compactLoginError(r.error || "请检查运行环境");
            buffOpenBtn.disabled = false;
          }
        }
      } catch (e) {
        const saved = await promptManualCookieLogin("buff", e.message || "", { refreshAfterSave: false });
        if (saved) {
          if (statusEl) statusEl.textContent = "✅ Buff Cookie 已手动保存！";
          setTimeout(() => goToStep(currentStep + 1), 800);
        } else {
          if (statusEl) statusEl.textContent = "❌ 请求失败：" + compactLoginError(e.message || "");
          buffOpenBtn.disabled = false;
        }
      }
    };
  }
  if (buffDoneBtn) {
    buffDoneBtn.onclick = async () => {
      buffDoneBtn.disabled = true;
      const statusEl = el("wiz-buff-status");
      if (statusEl) statusEl.textContent = "正在保存 Cookie，请稍候…";
      try {
        const r = await fetchJson(API + "/auth/buff/relogin_finish", {
          method: "POST",
          body: JSON.stringify({ success: true }),
        });
        if (r.ok) {
          if (statusEl) statusEl.textContent = "✅ Buff Cookie 已保存！";
          // 自动推进到下一步
          setTimeout(() => goToStep(currentStep + 1), 800);
        } else {
          if (statusEl) statusEl.textContent = "❌ 保存失败：" + (r.error || "");
          buffDoneBtn.disabled = false;
        }
      } catch (e) {
        if (statusEl) statusEl.textContent = "❌ 请求失败：" + (e.message || "");
        buffDoneBtn.disabled = false;
      }
    };
  }

  async function saveCurrentStep() {
    try {
      const d = await fetchJson(API + "/config");
      const cfg = d.config || {};
      if (currentStep === 1) {
        const ss = (el("wiz-shared-secret")?.value || "").trim();
        const is = (el("wiz-identity-secret")?.value || "").trim();
        if (!ss && !is) return;
        const sg = { ...(cfg.steam_guard || {}), ...(ss ? { shared_secret: ss } : {}) };
        const sc = { ...(cfg.steam_confirm || {}), ...(is ? { identity_secret: is } : {}) };
        await fetchJson(API + "/config", {
          method: "POST",
          body: JSON.stringify({ config: { ...cfg, steam_guard: sg, steam_confirm: sc } }),
        });
        const gSteamSecret = el("cfg-steam-shared-secret");
        if (gSteamSecret && ss) gSteamSecret.value = ss;
        const gIdentSec = el("cfg-steam-identity-secret");
        if (gIdentSec && is) gIdentSec.value = is;
      } else if (currentStep === 2) {
        const tok = (el("wiz-pushplus-token")?.value || "").trim();
        if (!tok) return;
        const notify = { ...(cfg.notify || {}), pushplus_token: tok };
        await fetchJson(API + "/config", {
          method: "POST",
          body: JSON.stringify({ config: { ...cfg, notify } }),
        });
        const gPush = el("cfg-pushplus_token");
        if (gPush) gPush.value = tok;
      }
      // step 3 (Buff) is handled by its own buttons; step 4 is info-only
      try { updateUXStatus(((await fetchJson(API + "/config")).config || {})); } catch { }
    } catch (e) {
      toast("保存失败", e.message || "请稍后手动在设置页填写");
    }
  }

  function closeWizard(goToTab) {
    // 如果用户在 Buff 步骤打开了浏览器但没点「已完成」，发送 cancel
    if (_buffReloginStarted) {
      fetchJson(API + "/auth/buff/relogin_finish", {
        method: "POST",
        body: JSON.stringify({ success: false }),
      }).catch(() => { });
      _buffReloginStarted = false;
    }
    if (noRemindCb && noRemindCb.checked) {
      localStorage.setItem(WIZARD_SKIP_KEY, "1");
    }
    overlay.classList.add("hidden");
    if (goToTab) {
      const tabEl = document.querySelector(`[data-tab="${goToTab}"]`);
      if (tabEl) tabEl.click();
    }
  }

  btnNext.onclick = async () => {
    if (currentStep === 3) {
      // Buff 步骤：「下一步」仅在未启动 relogin 时可直接跳过
      goToStep(4);
    } else if (currentStep < TOTAL_STEPS) {
      await saveCurrentStep();
      goToStep(currentStep + 1);
    } else {
      closeWizard("accounts");
    }
  };

  btnSkip.onclick = () => {
    if (currentStep === 0 || currentStep === TOTAL_STEPS) {
      closeWizard(null);
    } else if (currentStep === 3 && _buffReloginStarted) {
      // 已打开浏览器但选择跳过：取消 relogin
      fetchJson(API + "/auth/buff/relogin_finish", {
        method: "POST",
        body: JSON.stringify({ success: false }),
      }).catch(() => { });
      _buffReloginStarted = false;
      goToStep(currentStep + 1);
    } else if (currentStep < TOTAL_STEPS) {
      goToStep(currentStep + 1);
    } else {
      closeWizard(null);
    }
  };

  // 如果只是 buff cookie 缺失，从步骤 3 开始
  goToStep(startAtBuffStep ? 3 : 0);
}


// ---- UX 状态统一更新入口 ----
async function updateUXStatus(cfg) {
  let accounts = [];
  try {
    const d = await fetchJson(API + "/accounts");
    accounts = d.accounts || [];
  } catch (e) { }
  updateNavBadges(cfg, accounts);
  renderGettingStartedCard(cfg, accounts);
}

function updateNavBadges(cfg, accounts) {
  const sg = cfg.steam_guard || {};
  const sc = cfg.steam_confirm || {};
  const n = cfg.notify || {};
  const configOk = sg.shared_secret && sc.identity_secret && n.pushplus_token;
  const accountOk = accounts.length > 0;

  const badgeSettings = el("nav-badge-settings");
  if (badgeSettings) badgeSettings.classList.toggle("hidden", !!configOk);

  const badgeAccounts = el("nav-badge-accounts");
  if (badgeAccounts) badgeAccounts.classList.toggle("hidden", accountOk);
}

function renderGettingStartedCard(cfg, accounts) {
  const card = el("getting-started-card");
  if (!card) return;

  // 已被用户手动关闭时不再显示
  if (localStorage.getItem("aetherswap_gs_card_closed") === "1") {
    card.style.display = "none";
    return;
  }

  const sg = cfg.steam_guard || {};
  const sc = cfg.steam_confirm || {};
  const n = cfg.notify || {};
  const sOpen = cfg.steamdt_open || {};
  const qa = cfg.csqaq || {};
  const hasApi = !!(sOpen.api_key || qa.api_token);

  const steps = [
    {
      done: !!sg.shared_secret && !!sc.identity_secret,
      label: "填写 Steam 令牌密钥（<span class='gs-link' onclick='document.querySelector(\"[data-tab=settings]\").click()'>系统设置 → Steam 令牌</span>）",
    },
    {
      done: hasApi,
      label: "免费配置 SteamDT / CSQAQ 官方 API Key（<span class='gs-link' onclick='document.querySelector(\"[data-tab=settings]\").click()'>系统设置 → 多数据源</span>）",
    },
    {
      done: !!n.pushplus_token,
      label: "填写 PushPlus 推送 Token（<span class='gs-link' onclick='document.querySelector(\"[data-tab=settings]\").click()'>系统设置 → 推送与邮箱</span>）",
    },
    {
      done: accounts.length > 0,
      label: "添加 Steam 账号并登录（<span class='gs-link' onclick='document.querySelector(\"[data-tab=accounts]\").click()'>账号管理</span>）",
    },
    {
      done: accounts.length > 0 && !!sg.shared_secret && !!sc.identity_secret && !!n.pushplus_token,
      label: "返回仪表盘点击「启动任务」🚀",
    },
  ];

  const allDone = steps.every((s) => s.done);
  if (allDone) {
    card.style.display = "none";
    return;
  }

  card.style.display = "";
  const stepsEl = el("gs-steps");
  if (!stepsEl) return;
  stepsEl.innerHTML = steps
    .map(
      (s) =>
        `<div class="gs-step ${s.done ? "done" : ""}">
          <span class="gs-icon">${s.done ? "✅" : "⬜"}</span>
          <span>${s.label}</span>
        </div>`
    )
    .join("");

  // 绑定关闭按钮（只绑一次）
  const closeBtn = el("btn-gs-close");
  if (closeBtn && !closeBtn._bound) {
    closeBtn._bound = true;
    closeBtn.addEventListener("click", () => {
      localStorage.setItem("aetherswap_gs_card_closed", "1");
      card.style.display = "none";
    });
  }
}

async function refreshDataSourceRateStatus() {
  const statusBox = el("ds-rate-limit-status");
  if (!statusBox) return;
  try {
    const d = await fetchJson(API + "/data_sources/status");
    const rl = d.rate_limits || {};
    const qa = rl.csqaq || {};
    const dt = rl.steamdt_open || {};
    const boundIp = d.csqaq_bound_ip || qa.bound_ip || "未绑定/待首次请求自动绑定";
    const qaCd = qa.bind_cooldown_seconds > 0 ? ` · 绑IP冷却 ${qa.bind_cooldown_seconds}s` : "";
    const dtBatchCd = dt.batch_cooldown_seconds > 0 ? ` · batch冷却 ${dt.batch_cooldown_seconds}s` : "";
    statusBox.textContent =
      `CSQAQ 白名单 IP: ${boundIp}（1次/秒, 近期 ${qa.requests_last_minute || 0} 次/分${qaCd}） · SteamDT single ${dt.single_used_60s || 0}/60（batch 1次/分${dtBatchCd}）`;
  } catch (e) {
    statusBox.textContent = "数据源状态读取失败: " + (e.message || e);
  }
}

function showDesktopApiGuideModal(provider) {
  const isCsqaq = provider === "csqaq";
  const portalUrl = isCsqaq ? "https://csqaq.com/home" : "https://www.steamdt.com/";
  const docsUrl = isCsqaq ? "https://docs.csqaq.com/" : "https://doc.steamdt.com/";
  const existing = el("desktop-api-guide-modal");
  if (existing) existing.remove();
  const overlay = document.createElement("div");
  overlay.id = "desktop-api-guide-modal";
  overlay.className = "modal";
  overlay.style.cssText = "position:fixed;inset:0;background:rgba(8,12,20,0.75);display:flex;align-items:center;justify-content:center;z-index:9999;padding:16px";
  overlay.innerHTML = `<div style="max-width:460px;width:100%;background:#18202c;border:1px solid #2d3a50;border-radius:12px;padding:18px;color:#e8ecf3">
    <h3 style="margin:0 0 10px">${isCsqaq ? "自动引导获取 CSQAQ ApiToken" : "自动引导获取 SteamDT ApiKey"}</h3>
    <ol style="margin:0 0 12px;padding-left:20px;line-height:1.7;font-size:13px">
      ${isCsqaq
        ? "<li>打开并免费注册/登录 <b>csqaq.com</b>；</li><li>点击右上角用户头像进入个人中心，复制 <b>ApiToken</b>；</li><li>粘贴回设置框后点击「立即绑定本机 IP 白名单」（限流 1次/秒，绑IP 30秒/次）。</li>"
        : "<li>打开并免费注册/登录 <b>www.steamdt.com</b>；</li><li>进入「个人中心 → API 管理」免费申请并复制 <b>API_KEY</b>；</li><li>粘贴回设置框后点击「测试 SteamDT ApiKey」（限流 single 60次/分，batch 1次/分）。</li>"}
    </ol>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <a class="btn btn-primary btn-sm" href="${portalUrl}" target="_blank" rel="noopener">打开${isCsqaq ? "CSQAQ" : "SteamDT"}官网</a>
      <a class="btn btn-secondary btn-sm" href="${docsUrl}" target="_blank" rel="noopener">查看官方文档</a>
      <button type="button" class="btn btn-secondary btn-sm" id="btn-close-guide-modal">完成关闭</button>
    </div>
  </div>`;
  document.body.appendChild(overlay);
  overlay.querySelector("#btn-close-guide-modal")?.addEventListener("click", () => overlay.remove());
  overlay.addEventListener("click", (ev) => { if (ev.target === overlay) overlay.remove(); });
}

function launchApiGuide(provider) {
  if (window.AndroidAether && typeof window.AndroidAether.openApiGuide === "function") {
    window.AndroidAether.openApiGuide(provider || "both");
    return;
  }
  showDesktopApiGuideModal(provider);
}

function bindUXEvents() {
  // 账号面板操作提示关闭按钮
  const aguClose = el("btn-agu-close");
  if (aguClose) {
    aguClose.addEventListener("click", () => {
      const callout = el("accounts-guide-callout");
      if (callout) callout.classList.add("hidden");
    });
  }
  const btnGuideSteamdt = el("btn-guide-steamdt");
  if (btnGuideSteamdt && !btnGuideSteamdt._bound) {
    btnGuideSteamdt._bound = true;
    btnGuideSteamdt.addEventListener("click", () => launchApiGuide("steamdt"));
  }
  const btnGuideCsqaq = el("btn-guide-csqaq");
  if (btnGuideCsqaq && !btnGuideCsqaq._bound) {
    btnGuideCsqaq._bound = true;
    btnGuideCsqaq.addEventListener("click", () => launchApiGuide("csqaq"));
  }
  const btnBindCsqaqIp = el("btn-bind-csqaq-ip");
  if (btnBindCsqaqIp && !btnBindCsqaqIp._bound) {
    btnBindCsqaqIp._bound = true;
    btnBindCsqaqIp.addEventListener("click", async () => {
      const statusEl = el("csqaq-test-status");
      const token = el("cfg-csqaq-token")?.value?.trim() || "";
      const useProxy = !!el("cfg-csqaq-use-proxy")?.checked;
      btnBindCsqaqIp.disabled = true;
      if (statusEl) statusEl.textContent = "正在绑定当前公网 IP 到 CSQAQ 白名单…";
      try {
        const res = await fetchJson(API + "/data_sources/csqaq/bind_ip", {
          method: "POST",
          body: JSON.stringify({ api_token: token, use_proxy: useProxy }),
        });
        const msg = res.message || res.error || (res.ok ? "IP 白名单绑定成功" : "绑定失败");
        if (statusEl) statusEl.textContent = msg;
        toast(res.ok ? "CSQAQ IP 白名单已绑定" : "CSQAQ 绑IP提示", msg);
        refreshDataSourceRateStatus();
      } catch (err) {
        if (statusEl) statusEl.textContent = "绑定请求失败: " + (err.message || err);
      } finally {
        btnBindCsqaqIp.disabled = false;
      }
    });
  }
  const btnTestCsqaq = el("btn-test-csqaq");
  if (btnTestCsqaq && !btnTestCsqaq._bound) {
    btnTestCsqaq._bound = true;
    btnTestCsqaq.addEventListener("click", async () => {
      const statusEl = el("csqaq-test-status");
      const token = el("cfg-csqaq-token")?.value?.trim() || "";
      const autoBind = !!el("cfg-csqaq-auto-bind")?.checked;
      const useProxy = !!el("cfg-csqaq-use-proxy")?.checked;
      btnTestCsqaq.disabled = true;
      if (statusEl) statusEl.textContent = "正在测试 CSQAQ 连通性…";
      try {
        const res = await fetchJson(API + "/data_sources/csqaq/test", {
          method: "POST",
          body: JSON.stringify({ api_token: token, auto_bind_ip: autoBind, use_proxy: useProxy }),
        });
        if (statusEl) statusEl.textContent = res.message || (res.ok ? "连通正常" : "测试失败");
        toast(res.ok ? "CSQAQ 连通测试完成" : "CSQAQ 连通提示", res.message || "");
        refreshDataSourceRateStatus();
      } catch (err) {
        if (statusEl) statusEl.textContent = "测试请求失败: " + (err.message || err);
      } finally {
        btnTestCsqaq.disabled = false;
      }
    });
  }
  const btnOpenBuffPay = el("btn-open-buff-pay-settings");
  if (btnOpenBuffPay && !btnOpenBuffPay._bound) {
    btnOpenBuffPay._bound = true;
    btnOpenBuffPay.addEventListener("click", () => {
      const targetUrl = "https://buff.163.com/user-center/asset/";
      if (window.AndroidAether && typeof window.AndroidAether.openExternalUrl === "function") {
        window.AndroidAether.openExternalUrl(targetUrl);
      } else {
        window.open(targetUrl, "_blank", "noopener");
      }
    });
  }
  const btnCheckBuffPay = el("btn-check-buff-pay");
  if (btnCheckBuffPay && !btnCheckBuffPay._bound) {
    btnCheckBuffPay._bound = true;
    btnCheckBuffPay.addEventListener("click", async () => {
      const stEl = el("buff-pay-status-text");
      btnCheckBuffPay.disabled = true;
      if (stEl) stEl.textContent = "正在检测 BUFF 会话与支付状态…";
      try {
        const res = await fetchJson(API + "/buff/payment_status");
        if (res.ok && res.logged_in) {
          const bal = res.balance != null ? `余额 ¥${res.balance}` : "会话已认证";
          const modeHint = res.free_password_ready ? "已配置 BUFF 余额免密渠道" : "当前为外部扫码支付渠道（建议勾选 BUFF 余额）";
          const msg = `BUFF 昵称: ${res.nickname || "已登录"} · ${bal} · ${modeHint}`;
          if (stEl) stEl.textContent = msg;
          toast("BUFF 支付检测完成", msg);
        } else {
          const msg = res.error || "BUFF 会话未就绪，请先登录";
          if (stEl) stEl.textContent = msg;
          toast("BUFF 检测提示", msg);
        }
      } catch (e) {
        if (stEl) stEl.textContent = "检测失败: " + (e.message || e);
      } finally {
        btnCheckBuffPay.disabled = false;
      }
    });
  }
  const btnTestSteamdt = el("btn-test-steamdt");
  if (btnTestSteamdt && !btnTestSteamdt._bound) {
    btnTestSteamdt._bound = true;
    btnTestSteamdt.addEventListener("click", async () => {
      const statusEl = el("steamdt-test-status");
      const apiKey = el("cfg-steamdt-open-key")?.value?.trim() || "";
      btnTestSteamdt.disabled = true;
      if (statusEl) statusEl.textContent = "正在验证 SteamDT ApiKey…";
      try {
        const res = await fetchJson(API + "/data_sources/steamdt/test", {
          method: "POST",
          body: JSON.stringify({ api_key: apiKey }),
        });
        if (statusEl) statusEl.textContent = res.message || (res.ok ? "验证通过" : "验证失败");
        toast(res.ok ? "SteamDT ApiKey 验证通过" : "SteamDT 验证提示", res.message || "");
        refreshDataSourceRateStatus();
      } catch (err) {
        if (statusEl) statusEl.textContent = "验证请求失败: " + (err.message || err);
      } finally {
        btnTestSteamdt.disabled = false;
      }
    });
  }
}
