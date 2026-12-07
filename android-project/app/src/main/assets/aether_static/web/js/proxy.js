
let _proxyList = [];
let _flclashGroups = [];
function proxyUrl(entry) {
    if (entry.username && entry.password) {
        return `${entry.host}:${entry.port} (${entry.username})`;
    }
    return `${entry.host}:${entry.port}`;
}
async function loadProxyConfig() {
    try {
        const d = await fetchJson(API + "/proxy/config");
        const cfg = d.proxy_pool || {};
        _proxyList = (cfg.proxies || []).map(p => ({ ...p }));
        const strategy = cfg.strategy ?? 1;
        selectStrategy(strategy);
        const testUrlEl = el("proxy-test-url");
        if (testUrlEl) testUrlEl.value = cfg.test_url || "https://ipv4.webshare.io/";
        const timeoutEl = el("proxy-timeout");
        if (timeoutEl) timeoutEl.value = cfg.timeout_seconds ?? 10;
        const wsKeyEl = el("proxy-webshare-apikey");
        if (wsKeyEl) wsKeyEl.value = cfg.webshare_api_key || "";
        const clashUrlEl = el("proxy-clash-url");
        if (clashUrlEl) clashUrlEl.value = cfg.clash_subscription_url || "";
        const mixedEl = el("proxy-flclash-mixed-port");
        if (mixedEl) mixedEl.value = cfg.flclash_mixed_port ?? 7890;
        const ctrlEl = el("proxy-flclash-controller");
        if (ctrlEl) ctrlEl.value = cfg.flclash_controller_url || "http://127.0.0.1:9090";
        const secretEl = el("proxy-flclash-secret");
        if (secretEl) secretEl.value = cfg.flclash_controller_secret || "";
        renderProxyList();
    } catch (e) {
        console.error("加载代理配置失败", e);
    }
}
function renderProxyList(testResults) {
    const tbody = el("proxy-list-tbody");
    if (!tbody) return;
    const resultMap = {};
    if (testResults) {
        testResults.forEach(r => { resultMap[`${r.host}:${r.port}`] = r; });
    }
    if (_proxyList.length === 0) {
        tbody.innerHTML = `
      <tr>
        <td colspan="6" style="text-align:center;opacity:.5;padding:24px 0;">
          暂无代理，请添加
        </td>
      </tr>`;
        return;
    }
    tbody.innerHTML = _proxyList.map((p, i) => {
        const key = `${p.host}:${p.port}`;
        const r = resultMap[key];
        let statusHtml = `<span class="proxy-badge proxy-badge--idle">未测试</span>`;
        if (r) {
            if (r.status === "ok") {
                statusHtml = `<span class="proxy-badge proxy-badge--ok">✓ 正常</span>`;
            } else {
                statusHtml = `<span class="proxy-badge proxy-badge--fail" title="${r.error || ""}">✗ 失败</span>`;
            }
        }
        const latency = r && r.status === "ok"
            ? `<span class="proxy-latency">${r.latency_ms} ms</span>`
            : `<span style="opacity:.35">—</span>`;
        const detectedIp = r && r.ip_detected
            ? `<code class="proxy-detected-ip">${r.ip_detected}</code>`
            : `<span style="opacity:.35">—</span>`;
        const schemeTag = p.scheme ? `<span class="badge" style="font-size:10px;margin-left:4px">${escapeHtml(String(p.scheme).toUpperCase())}</span>` : "";
        const relayTag = p.relay_required ? `<span class="badge" style="font-size:10px;margin-left:4px;color:#f59e0b" title="加密节点需通过 FlClash 混合端口中继">需中继</span>` : "";
        const nameLine = p.name ? `<div style="font-size:11px;color:var(--text-muted,#888)">${escapeHtml(p.name)}</div>` : "";
        return `<tr data-idx="${i}">
      <td><span class="proxy-index">#${i + 1}</span></td>
      <td><code>${escapeHtml(p.host)}:${p.port}</code>${schemeTag}${relayTag}${nameLine}</td>
      <td><span style="opacity:.6">${escapeHtml(p.username || "—")}</span></td>
      <td>${statusHtml}</td>
      <td>${latency}</td>
      <td>${detectedIp}</td>
      <td>
        <button class="btn btn-sm btn-danger-outline" onclick="removeProxy(${i})">删除</button>
      </td>
    </tr>`;
    }).join("");
}
function addSingleProxy() {
    const host = (el("proxy-add-host")?.value || "").trim();
    const port = parseInt(el("proxy-add-port")?.value || "0", 10);
    const user = (el("proxy-add-user")?.value || "").trim();
    const pass = (el("proxy-add-pass")?.value || "").trim();
    if (!host || !port) {
        toast("请填写主机和端口", "主机和端口为必填项");
        return;
    }
    _proxyList.push({ host, port, username: user, password: pass });
    renderProxyList();
    ["proxy-add-host", "proxy-add-port", "proxy-add-user", "proxy-add-pass"].forEach(id => {
        const e = el(id);
        if (e) e.value = "";
    });
    toast("已添加", `${host}:${port}`);
}
function parseBulkProxyImport() {
    const raw = (el("proxy-bulk-input")?.value || "").trim();
    if (!raw) { toast("请输入代理列表"); return; }
    const lines = raw.split(/[\n\r]+/).map(l => l.trim()).filter(Boolean);
    let added = 0;
    const errors = [];
    lines.forEach((line, i) => {
        const parts = line.split(":");
        if (parts.length < 2) {
            errors.push(`行${i + 1}: 格式错误`);
            return;
        }
        const host = parts[0].trim();
        const port = parseInt(parts[1], 10);
        const username = parts[2]?.trim() || "";
        const password = parts[3]?.trim() || "";
        if (!host || isNaN(port)) {
            errors.push(`行${i + 1}: IP 或端口无效`);
            return;
        }
        const dup = _proxyList.some(p => p.host === host && p.port === port);
        if (dup) return;
        _proxyList.push({ host, port, username, password });
        added++;
    });
    renderProxyList();
    const el_bulk = el("proxy-bulk-input");
    if (el_bulk) el_bulk.value = "";
    if (errors.length > 0) {
        toast(`已导入 ${added} 条，${errors.length} 条失败`, errors.slice(0, 3).join("; "));
    } else {
        toast(`已导入 ${added} 条代理`);
    }
}
function removeProxy(idx) {
    _proxyList.splice(idx, 1);
    renderProxyList();
}
async function testAllProxies() {
    if (_proxyList.length === 0) {
        toast("代理列表为空", "请先添加代理 IP");
        return;
    }
    const btn = el("btn-proxy-test");
    if (btn) {
        btn.disabled = true;
        btn.textContent = "测试中...";
    }
    await _doSaveProxyConfig();
    try {
        const d = await fetchJson(API + "/proxy/test", { method: "POST" });
        renderProxyList(d.results || []);
        const ok = (d.results || []).filter(r => r.status === "ok").length;
        const fail = (d.results || []).length - ok;
        toast(`测试完成：${ok} 成功 / ${fail} 失败`);
    } catch (e) {
        toast("测试失败", e.message || "请检查后端日志");
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.textContent = "测试连通性";
        }
    }
}
async function _doSaveProxyConfig() {
    const strategy = Number(
        document.querySelector(".proxy-strategy-card.active")?.dataset?.strategy ?? 1
    );
    const enabled = strategy !== 3;
    const testUrl = el("proxy-test-url")?.value?.trim() || "https://ipv4.webshare.io/";
    const timeout = parseInt(el("proxy-timeout")?.value || "10", 10);
    const webshareApiKey = el("proxy-webshare-apikey")?.value?.trim() || "";
    const clashUrl = el("proxy-clash-url")?.value?.trim() || "";
    const flMixedPort = parseInt(el("proxy-flclash-mixed-port")?.value || "7890", 10) || 7890;
    const flController = el("proxy-flclash-controller")?.value?.trim() || "http://127.0.0.1:9090";
    const flSecret = el("proxy-flclash-secret")?.value || "";
    const flGroup = el("flclash-group-select")?.value || "GLOBAL";
    await fetchJson(API + "/proxy/config", {
        method: "POST",
        body: JSON.stringify({
            proxy_pool: {
                enabled,
                strategy,
                test_url: testUrl,
                timeout_seconds: timeout,
                webshare_api_key: webshareApiKey,
                clash_subscription_url: clashUrl,
                flclash_mixed_port: flMixedPort,
                flclash_controller_url: flController,
                flclash_controller_secret: flSecret,
                flclash_group: flGroup,
                proxies: _proxyList,
            }
        })
    });
}
async function saveProxyConfig() {
    try {
        await _doSaveProxyConfig();
        toast("代理池配置已保存");
    } catch (e) {
        toast("保存失败", e.message || "请检查后端日志");
    }
}
function selectStrategy(strategyId) {
    document.querySelectorAll(".proxy-strategy-card").forEach(card => {
        card.classList.toggle("active", Number(card.dataset.strategy) === strategyId);
    });
}
async function clearAllProxies() {
    if (!(await appConfirm(`确定要清空所有 ${_proxyList.length} 个代理吗？此操作不可撤销。`, { title: "清空代理", danger: true, confirmText: "清空" }))) return;
    const btn = el("btn-proxy-clear");
    if (btn) { btn.disabled = true; btn.textContent = "清除中..."; }
    try {
        const d = await fetchJson(API + "/proxy/clear", { method: "POST" });
        if (d.ok) {
            _proxyList = [];
            renderProxyList();
            toast("已清空代理列表");
        } else {
            toast("清除失败", d.message || "");
        }
    } catch (e) {
        toast("清除失败", e.message || "");
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = "🗑 清除全部"; }
    }
}
async function fetchWebshareProxies() {
    const apiKey = (el("proxy-webshare-apikey")?.value || "").trim();
    if (!apiKey) {
        toast("请先填写 Webshare API Key", "在测试参数区域输入后再点击获取");
        return;
    }
    const btn = el("btn-proxy-webshare");
    if (btn) { btn.disabled = true; btn.textContent = "获取中..."; }
    try {
        await _doSaveProxyConfig();
    } catch (e) {  }
    try {
        const d = await fetchJson(API + "/proxy/webshare", { method: "POST" });
        if (d.ok) {
            toast(`✅ 获取成功`, d.message || `已导入 ${d.count} 个代理`);
            await loadProxyConfig();  
        } else {
            toast("获取失败", d.message || "请检查 API Key 或账户状态");
        }
    } catch (e) {
        toast("获取失败", e.message || "");
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = "☁ 获取订阅"; }
    }
}

async function importClashSubscription(force = false) {
    const url = (el("proxy-clash-url")?.value || "").trim();
    if (!url) {
        toast("请先填写 Clash 订阅链接", "或展开下方文本框粘贴 YAML/节点内容");
        return;
    }
    const btn = el(force ? "btn-clash-force" : "btn-clash-import");
    const orig = btn ? btn.textContent : "";
    if (btn) { btn.disabled = true; btn.textContent = "解析中..."; }
    try {
        const d = await fetchJson(API + "/proxy/clash/import", {
            method: "POST",
            body: JSON.stringify({ url, force: !!force, replace: true, auto_add_flclash_local: true }),
        });
        const statusEl = el("flclash-status-text");
        if (d.ok) {
            toast("Clash 订阅导入完成", d.message || "");
            if (statusEl) {
                const warn = (d.warnings || []).join("；");
                statusEl.textContent = warn ? `${d.message}。提示：${warn}` : d.message;
            }
            await loadProxyConfig();
        } else {
            toast("导入失败", d.message || "订阅返回异常");
            if (statusEl) statusEl.textContent = `导入失败：${d.message || "未知错误"}`;
        }
    } catch (e) {
        toast("导入失败", e.message || "");
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = orig; }
    }
}

async function importClashRawYaml() {
    const raw_yaml = (el("proxy-clash-raw")?.value || "").trim();
    if (!raw_yaml) {
        toast("请先粘贴 Clash YAML 或节点内容");
        return;
    }
    try {
        const d = await fetchJson(API + "/proxy/clash/import", {
            method: "POST",
            body: JSON.stringify({ raw_yaml, replace: true, auto_add_flclash_local: true }),
        });
        const statusEl = el("flclash-status-text");
        if (d.ok) {
            toast("离线订阅解析完成", d.message || "");
            if (statusEl) {
                const warn = (d.warnings || []).join("；");
                statusEl.textContent = warn ? `${d.message}。提示：${warn}` : d.message;
            }
            await loadProxyConfig();
        } else {
            toast("解析失败", d.message || "");
        }
    } catch (e) {
        toast("解析失败", e.message || "");
    }
}

function onFlClashGroupChange() {
    const gName = el("flclash-group-select")?.value || "";
    const nodeSel = el("flclash-node-select");
    if (!nodeSel) return;
    const grp = _flclashGroups.find(g => g.name === gName);
    if (!grp) {
        nodeSel.innerHTML = "";
        return;
    }
    nodeSel.innerHTML = (grp.all || []).map(n =>
        `<option value="${escapeHtml(n)}" ${n === grp.now ? "selected" : ""}>${escapeHtml(n)}${n === grp.now ? " (当前)" : ""}</option>`
    ).join("");
}

async function probeFlClash() {
    const controller_url = (el("proxy-flclash-controller")?.value || "").trim() || "http://127.0.0.1:9090";
    const secret = el("proxy-flclash-secret")?.value || "";
    const mixed_port = parseInt(el("proxy-flclash-mixed-port")?.value || "7890", 10) || 7890;
    const statusEl = el("flclash-status-text");
    if (statusEl) statusEl.textContent = "正在探测 FlClash 混合端口与控制接口…";
    try {
        const d = await fetchJson(API + "/proxy/flclash/probe", {
            method: "POST",
            body: JSON.stringify({ controller_url, secret, mixed_port }),
        });
        const ms = d.mixed_status || {};
        const ctrl = d.controller || {};
        const mixedDesc = ms.status === "ok"
            ? `混合端口 ${d.mixed_port} 正常 (${ms.latency_ms}ms, IP=${ms.ip_detected || "—"})`
            : `混合端口 ${d.mixed_port} 不可达 (${ms.error || "未开启"})`;
        const ctrlDesc = ctrl.reachable
            ? `Controller 已连接 (${ctrl.version || "Mihomo"})`
            : `Controller 未连接 (${ctrl.error || "请在 FlClash 开启外部控制"})`;
        if (statusEl) statusEl.textContent = `${mixedDesc} ｜ ${ctrlDesc}`;
        _flclashGroups = ctrl.groups || [];
        const ctrlRow = el("flclash-ctrl-row");
        const grpSel = el("flclash-group-select");
        if (ctrlRow && grpSel && _flclashGroups.length > 0) {
            grpSel.innerHTML = _flclashGroups.map(g =>
                `<option value="${escapeHtml(g.name)}">${escapeHtml(g.name)} (${escapeHtml(g.type || "")})</option>`
            ).join("");
            ctrlRow.style.display = "flex";
            onFlClashGroupChange();
        } else if (ctrlRow) {
            ctrlRow.style.display = "none";
        }
        toast(d.ok ? "FlClash 探测完成" : "FlClash 未就绪", mixedDesc);
    } catch (e) {
        if (statusEl) statusEl.textContent = `探测失败: ${e.message || ""}`;
        toast("探测失败", e.message || "");
    }
}

async function switchFlClashNode() {
    const group = el("flclash-group-select")?.value || "";
    const node = el("flclash-node-select")?.value || "";
    const controller_url = (el("proxy-flclash-controller")?.value || "").trim() || "http://127.0.0.1:9090";
    const secret = el("proxy-flclash-secret")?.value || "";
    if (!group || !node) {
        toast("请先探测并选择节点组与节点");
        return;
    }
    try {
        const d = await fetchJson(API + "/proxy/flclash/switch", {
            method: "POST",
            body: JSON.stringify({ group, node, controller_url, secret }),
        });
        if (d.ok) {
            toast("FlClash 节点已切换", `${group} → ${node}`);
            await probeFlClash();
        } else {
            toast("切换失败", d.error || "");
        }
    } catch (e) {
        toast("切换失败", e.message || "");
    }
}
