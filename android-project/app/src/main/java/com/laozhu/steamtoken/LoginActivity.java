package com.laozhu.steamtoken;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.DialogInterface;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;

/**
 * 内嵌 Steam 官方登录页：
 * - 采用纵向 LinearLayout，顶部固定令牌栏与控制栏，彻底避免遮挡网页；
 * - 异步清空 Cookie 回调后再加载登录页，杜绝账号串号；
 * - 实时检测 SPA 登录态，拿到 steamLoginSecure 后若缺 sessionid 自动补充一次首页请求。
 */
public class LoginActivity extends Activity {

    public static final String EXTRA_ACCT_ID = "acct_id";
    public static final String EXTRA_STEAM_ID = "steam_id";
    private static final String LOGIN_URL = "https://steamcommunity.com/login/home/?goto=https%3A%2F%2Fsteamcommunity.com%2F";
    private static final String UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            + "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36";

    private String acctId, targetSteamId, secret, acctName;
    private WebView web;
    private TextView codeView, remainView, stageView;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private boolean done = false;
    private boolean triggeredSidFetch = false;
    private boolean triggeredStoreFetch = false;
    private long firstSlsSeenMs = 0L;
    private long firstStoreFetchMs = 0L;

    private final Runnable tick = new Runnable() {
        @Override
        public void run() {
            if (!isFinishing()) {
                if (codeView != null && secret != null && !secret.isEmpty()) {
                    codeView.setText(TokenHelper.currentCode(secret));
                    remainView.setText("剩余 " + TokenHelper.remainSeconds() + " 秒 · 点击复制");
                }
                checkCookies(false);
                ui.postDelayed(this, 1000);
            }
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        AppLock.applyWindowStyle(this);

        acctId = getIntent().getStringExtra(EXTRA_ACCT_ID);
        if (acctId == null || acctId.isEmpty()) {
            Toast.makeText(this, "未指定账号", Toast.LENGTH_SHORT).show();
            finish();
            return;
        }
        targetSteamId = getIntent().getStringExtra(EXTRA_STEAM_ID);
        secret = TokenHelper.secretOf(this, acctId);
        acctName = TokenHelper.nameOf(this, acctId);
        TokenHelper.refreshServerDiff();

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF171A21);
        root.addView(buildTopBar(), new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        web = new WebView(this);
        WebSettings ws = web.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setUserAgentString(UA);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                checkCookies(false);
            }
        });
        web.setWebChromeClient(new WebChromeClient());
        root.addView(web, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1.0f));
        setContentView(root);

        // 等待异步清空旧 Cookie 完成后再加载登录页，彻底杜绝竞态串号
        final CookieManager cm = CookieManager.getInstance();
        cm.removeAllCookies(new ValueCallback<Boolean>() {
            @Override
            public void onReceiveValue(Boolean value) {
                cm.flush();
                if (!isFinishing() && web != null) {
                    web.loadUrl(LOGIN_URL);
                }
            }
        });

        ui.post(tick);
        Toast.makeText(this, "登录成功后将自动保存会话", Toast.LENGTH_SHORT).show();
    }

    private LinearLayout buildTopBar() {
        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.VERTICAL);
        bar.setBackgroundColor(0xFF101822);
        bar.setPadding(24, 16, 24, 14);

        LinearLayout ctrl = new LinearLayout(this);
        ctrl.setOrientation(LinearLayout.HORIZONTAL);
        ctrl.setGravity(Gravity.CENTER_VERTICAL);

        TextView title = new TextView(this);
        title.setText((acctName.isEmpty() ? "Steam 登录" : acctName) + " · 自动获取会话");
        title.setTextColor(0xFF8F98AB);
        title.setTextSize(13);
        ctrl.addView(title, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        TextView reloadBtn = new TextView(this);
        reloadBtn.setText("刷新");
        reloadBtn.setTextColor(0xFF4CB2FF);
        reloadBtn.setTextSize(13);
        reloadBtn.setPadding(18, 6, 18, 6);
        reloadBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                if (web != null) web.reload();
            }
        });
        ctrl.addView(reloadBtn);

        TextView closeBtn = new TextView(this);
        closeBtn.setText("关闭");
        closeBtn.setTextColor(0xFFE5604E);
        closeBtn.setTextSize(13);
        closeBtn.setPadding(18, 6, 4, 6);
        closeBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) { onBackPressed(); }
        });
        ctrl.addView(closeBtn);
        bar.addView(ctrl);

        stageView = new TextView(this);
        stageView.setTextSize(12);
        stageView.setPadding(12, 8, 12, 8);
        stageView.setBackgroundColor(0xFF123A5C);
        stageView.setTextColor(0xFFD6E9FF);
        stageView.setText("【步骤 1/2 登录 Steam】登录后将自动保存会话并同步至内嵌 AetherSwap。");
        LinearLayout.LayoutParams stp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        stp.topMargin = 6;
        bar.addView(stageView, stp);

        TextView manualBtn = new TextView(this);
        manualBtn.setText("半手动立即检测 Steam 会话 →");
        manualBtn.setTextSize(12);
        manualBtn.setTextColor(0xFFFFFFFF);
        manualBtn.setBackgroundColor(0xFF2A6FB5);
        manualBtn.setGravity(Gravity.CENTER);
        manualBtn.setPadding(10, 8, 10, 8);
        LinearLayout.LayoutParams mbp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        mbp.topMargin = 6;
        bar.addView(manualBtn, mbp);
        manualBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) { checkCookies(true); }
        });

        if (secret != null && !secret.trim().isEmpty()) {
            codeView = new TextView(this);
            codeView.setTextSize(26);
            codeView.setTextColor(0xFF4CB2FF);
            codeView.setGravity(Gravity.CENTER);
            codeView.setText("------");
            LinearLayout.LayoutParams cp = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            cp.topMargin = 4;
            bar.addView(codeView, cp);

            remainView = new TextView(this);
            remainView.setTextSize(12);
            remainView.setTextColor(0xFF8EE27A);
            remainView.setGravity(Gravity.CENTER);
            bar.addView(remainView);

            View.OnClickListener copyClick = new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    String code = TokenHelper.currentCode(secret);
                    try {
                        ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                        cm.setPrimaryClip(ClipData.newPlainText("steam-code", code));
                        Toast.makeText(LoginActivity.this, "已复制 " + code, Toast.LENGTH_SHORT).show();
                    } catch (Exception e) {
                        Toast.makeText(LoginActivity.this, "复制失败", Toast.LENGTH_SHORT).show();
                    }
                }
            };
            codeView.setOnClickListener(copyClick);
            remainView.setOnClickListener(copyClick);
        }
        return bar;
    }

    private void checkCookies(boolean manual) {
        if (done) return;
        try {
            CookieManager cm = CookieManager.getInstance();
            String cookieComm = cm.getCookie("https://steamcommunity.com/");
            String cookieStore = cm.getCookie("https://store.steampowered.com/");
            String cookieLogin = cm.getCookie("https://login.steampowered.com/");
            String cookie = (cookieComm == null ? "" : cookieComm);
            String sid = extract(cookie, "sessionid");
            String sls = extract(cookie, "steamLoginSecure");
            String sc = extract(cookie, "steamCountry");
            String storeSls = cookieStore == null ? null : extract(cookieStore, "steamLoginSecure");
            String storeSc = cookieStore == null ? null : extract(cookieStore, "steamCountry");
            String refreshSls = cookieLogin == null ? null : extract(cookieLogin, "steamRefresh_steam");
            if ((refreshSls == null || refreshSls.isEmpty()) && cookieComm != null) {
                refreshSls = extract(cookieComm, "steamRefresh_steam");
            }
            if ((sid == null || sid.isEmpty()) && cookieStore != null) {
                sid = extract(cookieStore, "sessionid");
            }
            if (manual && (sls == null || sls.isEmpty()) && storeSls != null && !storeSls.isEmpty()) {
                sls = storeSls;
            }
            if ((sc == null || sc.isEmpty()) && storeSc != null && !storeSc.isEmpty()) {
                sc = storeSc;
            }
            if (cookie.isEmpty() && (cookieStore == null || cookieStore.isEmpty())) {
                if (manual) Toast.makeText(this, "尚未检测到 Steam Cookie，请先完成登录", Toast.LENGTH_SHORT).show();
                return;
            }
            if (sls == null || sls.isEmpty()) {
                if (manual) Toast.makeText(this, "尚未检测到 steamLoginSecure，请先完成登录", Toast.LENGTH_SHORT).show();
                return;
            }

            // 若刚登录完成尚缺 sessionid，引导加载社区主页触发签发
            if ((sid == null || sid.isEmpty()) && !manual) {
                if (stageView != null) {
                    stageView.setBackgroundColor(0xFF5A3A12);
                    stageView.setTextColor(0xFFFFE0B0);
                    stageView.setText("【正在补齐 sessionid…】已检测到登录态，正在跳转社区页获取完整 Cookie。");
                }
                if (firstSlsSeenMs == 0L) firstSlsSeenMs = System.currentTimeMillis();
                if (!triggeredSidFetch && web != null) {
                    triggeredSidFetch = true;
                    web.loadUrl("https://steamcommunity.com/");
                    return;
                }
                if (System.currentTimeMillis() - firstSlsSeenMs < 4000L) {
                    return;
                }
            }

            // 同步跳转商店域账户页以捕获 store.steampowered.com 的 Cookie（解决跨区钱包获取失败）
            if ((storeSls == null || storeSls.isEmpty()) && !manual) {
                if (stageView != null) {
                    stageView.setBackgroundColor(0xFF123A5C);
                    stageView.setTextColor(0xFFD6E9FF);
                    stageView.setText("【正在同步商店域钱包会话…】正在访问商店页以支持全区钱包与币种识别，请稍候。");
                }
                if (firstStoreFetchMs == 0L) firstStoreFetchMs = System.currentTimeMillis();
                if (!triggeredStoreFetch && web != null) {
                    triggeredStoreFetch = true;
                    web.loadUrl("https://store.steampowered.com/account/");
                    return;
                }
                if (System.currentTimeMillis() - firstStoreFetchMs < 3500L) {
                    return;
                }
            }

            if (targetSteamId != null && !targetSteamId.isEmpty()) {
                String actualId = jwtSubject(sls);
                if (actualId == null || actualId.isEmpty()) {
                    done = true;
                    new AlertDialog.Builder(this).setTitle("无法确认账号")
                            .setMessage("无法从登录结果中识别 SteamID，已拒绝保存，避免账号串号。")
                            .setPositiveButton("知道了", new DialogInterface.OnClickListener() {
                                @Override public void onClick(DialogInterface d, int w) { finish(); }
                            }).setCancelable(false).show();
                    return;
                }
                if (!targetSteamId.equals(actualId)) {
                    done = true;
                    new AlertDialog.Builder(this).setTitle("账号不匹配")
                            .setMessage("当前登录的是 SteamID " + actualId + "，但你要配置的是 " + targetSteamId
                                    + "。已拒绝保存，请重新用目标账号登录。")
                            .setPositiveButton("知道了", new DialogInterface.OnClickListener() {
                                @Override public void onClick(DialogInterface d, int w) { finish(); }
                            }).setCancelable(false).show();
                    return;
                }
            }

            done = true;
            if (stageView != null) {
                stageView.setBackgroundColor(0xFF1B4A2B);
                stageView.setTextColor(0xFFD8FFE0);
                stageView.setText("【步骤 2/2 登录成功 ✅】会话已保存并同步到内嵌 AetherSwap。");
            }
            SteamClient.saveSession(
                    this,
                    acctId,
                    sid == null ? "" : sid,
                    sls,
                    sc == null ? "" : sc,
                    storeSls == null ? "" : storeSls,
                    refreshSls == null ? "" : refreshSls
            );
            cm.flush();
            cm.removeAllCookies(null);
            new Thread(new Runnable() {
                @Override
                public void run() {
                    AetherService.syncAccountToAether(LoginActivity.this, acctId);
                }
            }).start();

            new AlertDialog.Builder(this)
                    .setTitle("登录成功")
                    .setMessage(sid == null || sid.isEmpty()
                            ? "已保存 steamLoginSecure，但未获取到 sessionid，请回确认页手动补填 sessionid。"
                            : "会话已保存并同步至内嵌 AetherSwap，现在可以直接拉取确认或运行倒余额。")
                    .setPositiveButton("完成", new DialogInterface.OnClickListener() {
                        @Override public void onClick(DialogInterface d, int w) { finish(); }
                    })
                    .setCancelable(false)
                    .show();
        } catch (Exception ignored) {}
    }

    /** 解析 steamLoginSecure（兼容原始 JWT、steamid||jwt 与 steamid%7C%7Cjwt）中的 sub */
    public static String jwtSubject(String token) {
        if (token == null || token.trim().isEmpty()) return null;
        try {
            String raw = token.trim();
            if (raw.contains("%7C") || raw.contains("%7c")) {
                raw = URLDecoder.decode(raw, "UTF-8");
            }
            int sep = raw.indexOf("||");
            if (sep >= 0) {
                raw = raw.substring(sep + 2);
            }
            String[] parts = raw.split("\\.");
            if (parts.length < 2) return null;
            String payload = parts[1].replace('-', '+').replace('_', '/');
            while (payload.length() % 4 != 0) payload += "=";
            byte[] bytes = android.util.Base64.decode(payload, android.util.Base64.DEFAULT);
            String json = new String(bytes, StandardCharsets.UTF_8);
            String sub = new JSONObject(json).optString("sub", "").trim();
            return sub.isEmpty() ? null : sub;
        } catch (Exception e) {
            return null;
        }
    }

    private static String extract(String cookie, String name) {
        String[] parts = cookie.split(";");
        for (String p : parts) {
            String s = p.trim();
            if (s.startsWith(name + "=")) {
                return s.substring(name.length() + 1).trim();
            }
        }
        return null;
    }

    @Override
    protected void onDestroy() {
        ui.removeCallbacks(tick);
        if (web != null) {
            try { web.destroy(); } catch (Exception ignored) {}
            web = null;
        }
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack() && !done) {
            web.goBack();
            return;
        }
        if (!done) {
            new AlertDialog.Builder(this)
                    .setMessage("尚未检测到登录成功，确定退出吗？")
                    .setPositiveButton("退出", new DialogInterface.OnClickListener() {
                        @Override public void onClick(DialogInterface d, int w) { finish(); }
                    })
                    .setNegativeButton("继续登录", null)
                    .show();
        } else {
            finish();
        }
    }
}
