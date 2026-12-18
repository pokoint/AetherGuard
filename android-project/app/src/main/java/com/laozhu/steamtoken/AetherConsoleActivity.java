package com.laozhu.steamtoken;

import android.app.Activity;
import android.app.PictureInPictureParams;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.res.Configuration;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.Rational;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.ConsoleMessage;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import java.io.OutputStream;
import java.nio.charset.StandardCharsets;

/**
 * 内嵌 AetherSwap 完整控制台：
 * - 顶部可折叠悬浮协作栏：实时显示本机引擎状态、一键同步当前令牌账号、快捷唤起 Steam/BUFF 登录；
 * - 主体 WebView 加载 http://127.0.0.1:28472/；
 * - 注入 window.AndroidAether 桥，拦截登录与外部支付链接拉起原生窗口。
 */
public class AetherConsoleActivity extends Activity {

    public static final String EXTRA_ACCT_ID = "acct_id";
    private static final int REQ_SAVE_FILE = 4102;

    private WebView web;
    private TextView statusText, toggleBtn;
    private LinearLayout topBar, toolRow, pipOverlay;
    private TextView pipTitleView, pipDetailView;
    private boolean barExpanded = true;
    private String acctId = "";
    private volatile String pendingSaveContent = null;
    private volatile String pendingSaveFilename = null;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private boolean needRefreshAfterLogin = false;
    private volatile boolean inPipMode = false;
    private final Runnable pipPollRunnable = new Runnable() {
        @Override
        public void run() {
            if (isFinishing() || isDestroyed()) return;
            pollStatusForPipAndNotif();
            ui.postDelayed(this, inPipMode ? 2000L : 6000L);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        AppLock.applyWindowStyle(this);

        acctId = getIntent().getStringExtra(EXTRA_ACCT_ID);
        if (acctId == null) acctId = "";

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF0B0D11);
        topBar = buildTopBar();
        root.addView(topBar, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        pipOverlay = buildPipOverlay();
        pipOverlay.setVisibility(View.GONE);
        root.addView(pipOverlay, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        web = new WebView(this);
        web.setBackgroundColor(0xFF0B0D11);
        WebSettings ws = web.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setAllowFileAccess(false);
        web.addJavascriptInterface(new ConsoleBridge(), "AndroidAether");
        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                updateStatusBanner();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request != null && request.isForMainFrame()) {
                    CharSequence desc = android.os.Build.VERSION.SDK_INT >= 23 && error != null ? error.getDescription() : "连接失败";
                    showErrorHtml("控制台页面加载失败", String.valueOf(desc), AetherService.getDiagnosticLog(AetherConsoleActivity.this));
                }
            }

            @Override
            public void onReceivedError(WebView view, int errorCode, String description, String failingUrl) {
                if (android.os.Build.VERSION.SDK_INT < 23) {
                    showErrorHtml("控制台页面加载失败 (" + errorCode + ")", description, AetherService.getDiagnosticLog(AetherConsoleActivity.this));
                }
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onConsoleMessage(ConsoleMessage cm) {
                if (cm != null && cm.messageLevel() == ConsoleMessage.MessageLevel.ERROR) {
                    AppLogger.log(AetherConsoleActivity.this, "ERROR", "AetherWebView",
                            cm.message() + " (" + cm.sourceId() + ":" + cm.lineNumber() + ")");
                }
                return super.onConsoleMessage(cm);
            }
        });
        root.addView(web, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1.0f));
        setContentView(root);

        ensureStartedAndLoad();
        ui.postDelayed(pipPollRunnable, 3000L);
    }

    private LinearLayout buildPipOverlay() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);
        box.setBackgroundColor(0xFF101822);
        box.setPadding(18, 14, 18, 14);

        pipTitleView = new TextView(this);
        pipTitleView.setText("AetherSwap · 运行监控");
        pipTitleView.setTextColor(0xFF8EE27A);
        pipTitleView.setTextSize(13);
        pipTitleView.setGravity(Gravity.CENTER);
        box.addView(pipTitleView);

        pipDetailView = new TextView(this);
        pipDetailView.setText("正在同步状态…\n点击悬浮窗可展开完整控制台");
        pipDetailView.setTextColor(0xFFDDE6F5);
        pipDetailView.setTextSize(11);
        pipDetailView.setGravity(Gravity.CENTER);
        pipDetailView.setPadding(0, 8, 0, 0);
        box.addView(pipDetailView);
        return box;
    }

    private LinearLayout buildTopBar() {
        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.VERTICAL);
        bar.setBackgroundColor(0xFF12151C);
        bar.setPadding(16, 10, 16, 10);

        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setGravity(Gravity.CENTER_VERTICAL);

        statusText = new TextView(this);
        statusText.setText("AetherSwap 本地引擎 · 初始化中…");
        statusText.setTextColor(0xFF22B8CF);
        statusText.setTextSize(12);
        header.addView(statusText, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        toggleBtn = makeBtn("收起", 0xFF94A3B8);
        toggleBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                barExpanded = !barExpanded;
                if (toolRow != null) toolRow.setVisibility(barExpanded ? View.VISIBLE : View.GONE);
                toggleBtn.setText(barExpanded ? "收起" : "展开");
            }
        });
        header.addView(toggleBtn);

        TextView floatBtn = makeBtn("悬浮窗", 0xFF22B8CF);
        floatBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { enterFloatingMode(); }
        });
        header.addView(floatBtn);

        TextView bgBtn = makeBtn("后台运行", 0xFFD97706);
        bgBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { minimizeToBackground(); }
        });
        header.addView(bgBtn);

        TextView backBtn = makeBtn("返回", 0xFFF43F5E);
        backBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { finish(); }
        });
        header.addView(backBtn);
        bar.addView(header);

        toolRow = new LinearLayout(this);
        toolRow.setOrientation(LinearLayout.HORIZONTAL);
        toolRow.setGravity(Gravity.CENTER_VERTICAL);
        LinearLayout.LayoutParams tp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        tp.topMargin = 6;

        TextView syncBtn = makeBtn("同步令牌/会话", 0xFF22B8CF);
        syncBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { syncNow(true); }
        });
        toolRow.addView(syncBtn);

        TextView steamBtn = makeBtn("Steam登录", 0xFF10B981);
        steamBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { openSteamLoginActivity(); }
        });
        toolRow.addView(steamBtn);

        TextView buffBtn = makeBtn("BUFF登录", 0xFFD97706);
        buffBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { openBuffLoginActivity(); }
        });
        toolRow.addView(buffBtn);

        TextView reloadBtn = makeBtn("刷新网页", 0xFF94A3B8);
        reloadBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { ensureStartedAndLoad(); }
        });
        toolRow.addView(reloadBtn);

        bar.addView(toolRow, tp);
        return bar;
    }

    private TextView makeBtn(String label, int color) {
        TextView tv = new TextView(this);
        tv.setText(label);
        tv.setTextColor(color);
        tv.setTextSize(12);
        tv.setPadding(8, 6, 12, 6);
        return tv;
    }

    private void showLoadingHtml(String detail) {
        if (web == null || isFinishing()) return;
        String html = "<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                + "<style>body{margin:0;background:#171A21;color:#E8ECF3;font-family:sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;padding:24px;box-sizing:border-box}"
                + ".card{max-width:420px;width:100%;background:#1E2430;border:1px solid #2D3648;border-radius:12px;padding:20px;text-align:center}"
                + ".sp{width:34px;height:34px;border:3px solid #2D3648;border-top-color:#4CB2FF;border-radius:50%;margin:0 auto 14px;animation:r 1s linear infinite}"
                + "@keyframes r{to{transform:rotate(360deg)}}h3{margin:0 0 8px;font-size:16px}p{margin:0;color:#9BA7BA;font-size:13px;line-height:1.6}</style></head>"
                + "<body><div class='card'><div class='sp'></div><h3>正在启动本地 AetherSwap 引擎…</h3>"
                + "<p>" + escHtml(detail) + "</p></div></body></html>";
        web.loadDataWithBaseURL(null, html, "text/html", "UTF-8", null);
    }

    private void showErrorHtml(String title, String error, String diag) {
        if (web == null || isFinishing()) return;
        String html = "<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                + "<style>body{margin:0;background:#171A21;color:#E8ECF3;font-family:sans-serif;padding:18px;box-sizing:border-box}"
                + ".card{background:#1E2430;border:1px solid #5C2828;border-radius:12px;padding:16px}"
                + "h3{margin:0 0 8px;color:#FF7B6E;font-size:16px}p{margin:0 0 12px;color:#F3C6C1;font-size:13px;line-height:1.5;word-break:break-word}"
                + "pre{background:#10141C;color:#9FB0C8;padding:10px;border-radius:8px;font-size:11px;line-height:1.45;overflow-x:auto;white-space:pre-wrap;word-break:break-all;max-height:46vh}"
                + "button{margin-top:12px;width:100%;padding:12px;border:none;border-radius:8px;background:#4CB2FF;color:#08131F;font-weight:bold;font-size:14px}</style></head>"
                + "<body><div class='card'><h3>" + escHtml(title) + "</h3>"
                + "<p>" + escHtml(error) + "</p>"
                + "<pre>" + escHtml(diag) + "</pre>"
                + "<button onclick='window.AndroidAether && window.AndroidAether.retryStart()'>重试启动引擎</button>"
                + "</div></body></html>";
        web.loadDataWithBaseURL(null, html, "text/html", "UTF-8", null);
    }

    private static String escHtml(String s) {
        if (s == null) return "";
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                .replace("\"", "&quot;").replace("'", "&#39;");
    }

    private void ensureStartedAndLoad() {
        if (statusText != null) {
            statusText.setText("AetherSwap 本地引擎 · 正在启动…");
            statusText.setTextColor(0xFFE0A83C);
        }
        showLoadingHtml("首次启动需初始化 Python 运行时并拉起 127.0.0.1:" + AetherService.PORT + "，通常耗时 5-15 秒，请稍候…");
        AetherService.startEngineService(this);
        new Thread(new Runnable() {
            @Override
            public void run() {
                final String res = AetherService.startEngineSync(AetherConsoleActivity.this);
                final boolean ok = AetherService.isJsonOk(res);
                if (ok) {
                    AetherService.syncAccountToAether(AetherConsoleActivity.this, acctId);
                }
                final String diag = ok ? "" : AetherService.getDiagnosticLog(AetherConsoleActivity.this);
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        if (isFinishing() || web == null) return;
                        updateStatusBanner();
                        if (ok) {
                            web.loadUrl("http://127.0.0.1:" + AetherService.PORT + "/");
                        } else {
                            String err = AetherService.extractJsonError(res);
                            if (statusText != null) {
                                statusText.setText("AetherSwap 启动失败");
                                statusText.setTextColor(0xFFE5604E);
                            }
                            showErrorHtml("内嵌 AetherSwap 引擎启动失败", err, diag);
                            Toast.makeText(AetherConsoleActivity.this, "引擎启动失败: " + err, Toast.LENGTH_LONG).show();
                        }
                    }
                });
            }
        }).start();
    }

    private void syncNow(final boolean showToast) {
        new Thread(new Runnable() {
            @Override
            public void run() {
                final String r = AetherService.syncAccountToAether(AetherConsoleActivity.this, acctId);
                final boolean ok = AetherService.isJsonOk(r);
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        if (isFinishing()) return;
                        if (showToast) {
                            Toast.makeText(AetherConsoleActivity.this,
                                    ok ? "已同步令牌与会话到 AetherSwap" : ("同步失败: " + AetherService.extractJsonError(r)),
                                    Toast.LENGTH_SHORT).show();
                        }
                        if (web != null && AetherService.isEngineRunning()) {
                            web.loadUrl("http://127.0.0.1:" + AetherService.PORT + "/");
                        }
                    }
                });
            }
        }).start();
    }

    private void updateStatusBanner() {
        if (statusText == null) return;
        boolean up = AetherService.isEngineRunning();
        statusText.setText(up ? ("AetherSwap 运行中 · 127.0.0.1:" + AetherService.PORT) : "AetherSwap 引擎启动中…");
        statusText.setTextColor(up ? 0xFF8EE27A : 0xFFE0A83C);
    }

    private void openSteamLoginActivity() {
        String targetId = acctId;
        String targetSteamId = "";
        try {
            org.json.JSONArray arr = new org.json.JSONObject(Store.readDataFile(this)).optJSONArray("accounts");
            org.json.JSONObject matched = null;
            if (arr != null && arr.length() > 0) {
                for (int i = 0; i < arr.length(); i++) {
                    org.json.JSONObject a = arr.optJSONObject(i);
                    if (a != null && !targetId.isEmpty() && targetId.equals(a.optString("id", ""))) {
                        matched = a;
                        break;
                    }
                }
                if (matched == null) matched = arr.optJSONObject(0);
            }
            if (matched != null) {
                targetId = matched.optString("id", "");
                targetSteamId = matched.optString("steamid", "").trim();
            }
        } catch (Exception ignored) {}
        if (targetId == null || targetId.isEmpty()) {
            Toast.makeText(this, "请先在令牌页添加一个 Steam 账号", Toast.LENGTH_SHORT).show();
            return;
        }
        acctId = targetId;
        needRefreshAfterLogin = true;
        Intent it = new Intent(this, LoginActivity.class);
        it.putExtra(LoginActivity.EXTRA_ACCT_ID, targetId);
        it.putExtra(LoginActivity.EXTRA_STEAM_ID, targetSteamId);
        startActivity(it);
    }

    private void openBuffLoginActivity() {
        needRefreshAfterLogin = true;
        startActivity(new Intent(this, BuffLoginActivity.class));
    }

    private void enterFloatingMode() {
        if (Build.VERSION.SDK_INT >= 26) {
            try {
                PictureInPictureParams params = new PictureInPictureParams.Builder()
                        .setAspectRatio(new Rational(16, 10))
                        .build();
                boolean entered = enterPictureInPictureMode(params);
                if (entered) {
                    pollStatusForPipAndNotif();
                    return;
                }
            } catch (Exception e) {
                Toast.makeText(this, "当前系统不支持画中画悬浮，已切入后台运行", Toast.LENGTH_SHORT).show();
            }
        }
        minimizeToBackground();
    }

    private void minimizeToBackground() {
        pollStatusForPipAndNotif();
        Toast.makeText(this, "AetherSwap 已切入后台运行，可从通知栏或令牌页随时返回", Toast.LENGTH_SHORT).show();
        moveTaskToBack(true);
    }

    private void pollStatusForPipAndNotif() {
        if (!AetherService.isEngineRunning()) return;
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    java.net.URL url = new java.net.URL("http://127.0.0.1:" + AetherService.PORT + "/api/status");
                    java.net.HttpURLConnection conn = (java.net.HttpURLConnection) url.openConnection();
                    conn.setConnectTimeout(1500);
                    conn.setReadTimeout(1500);
                    if (conn.getResponseCode() == 200) {
                        java.io.BufferedReader br = new java.io.BufferedReader(
                                new java.io.InputStreamReader(conn.getInputStream(), "UTF-8"));
                        StringBuilder sb = new StringBuilder();
                        String line;
                        while ((line = br.readLine()) != null) sb.append(line);
                        br.close();
                        final org.json.JSONObject st = new org.json.JSONObject(sb.toString());
                        final String status = st.optString("status", "idle");
                        final String step = st.optString("step", "");
                        final String item = st.optString("progress_item", "");
                        final int rem = st.optInt("wait_remaining_seconds", 0);
                        final long nextAt = st.optLong("next_round_at", 0);
                        final int pendingR = st.optInt("pending_receipt_count", 0);
                        final String statusZh = "running".equals(status) ? "运行中"
                                : "error".equals(status) ? "需处理"
                                : "stopped".equals(status) ? "已停止" : "待机中";
                        String nextClock = "";
                        if (nextAt > 0) {
                            nextClock = new java.text.SimpleDateFormat("HH:mm:ss", java.util.Locale.getDefault())
                                    .format(new java.util.Date(nextAt * 1000L));
                        }
                        final String notifTitle = "AetherSwap · " + statusZh + (step.isEmpty() ? "" : " (" + step + ")");
                        final String notifBody = !item.isEmpty() ? item
                                : (!nextClock.isEmpty() ? ("下一轮 " + nextClock + " · 待收货 " + pendingR + " 件")
                                : ("监听 127.0.0.1:" + AetherService.PORT + " · 待收货 " + pendingR + " 件"));
                        AetherService.updateForegroundNotification(AetherConsoleActivity.this, notifTitle, notifBody);
                        ui.post(new Runnable() {
                            @Override
                            public void run() {
                                if (pipTitleView != null) {
                                    pipTitleView.setText("AetherSwap · " + statusZh);
                                    pipTitleView.setTextColor("running".equals(status) ? 0xFF8EE27A
                                            : "error".equals(status) ? 0xFFE5604E : 0xFF4CB2FF);
                                }
                                if (pipDetailView != null) {
                                    StringBuilder d = new StringBuilder();
                                    if (!item.isEmpty()) d.append(item).append("\n");
                                    else if (!step.isEmpty()) d.append(step).append("\n");
                                    if (rem > 0) d.append("下一轮倒计时: ").append(rem).append("s\n");
                                    d.append("待收货: ").append(pendingR).append(" 件 · 点此展开");
                                    pipDetailView.setText(d.toString());
                                }
                            }
                        });
                    }
                    conn.disconnect();
                } catch (Exception ignored) {}
            }
        }).start();
    }

    @Override
    public void onPictureInPictureModeChanged(boolean isInPictureInPictureMode, Configuration newConfig) {
        super.onPictureInPictureModeChanged(isInPictureInPictureMode, newConfig);
        inPipMode = isInPictureInPictureMode;
        if (topBar != null) topBar.setVisibility(isInPictureInPictureMode ? View.GONE : View.VISIBLE);
        if (web != null) web.setVisibility(isInPictureInPictureMode ? View.GONE : View.VISIBLE);
        if (pipOverlay != null) pipOverlay.setVisibility(isInPictureInPictureMode ? View.VISIBLE : View.GONE);
        if (isInPictureInPictureMode) {
            pollStatusForPipAndNotif();
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (!needRefreshAfterLogin) {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    AetherService.syncCookiesFromAether(AetherConsoleActivity.this);
                }
            }).start();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        AppLock.applyWindowStyle(this);
        inPipMode = Build.VERSION.SDK_INT >= 24 && isInPictureInPictureMode();
        if (!inPipMode) {
            if (topBar != null) topBar.setVisibility(View.VISIBLE);
            if (web != null) web.setVisibility(View.VISIBLE);
            if (pipOverlay != null) pipOverlay.setVisibility(View.GONE);
        }
        updateStatusBanner();
        if (needRefreshAfterLogin) {
            needRefreshAfterLogin = false;
            syncNow(false);
        }
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) {
            web.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_SAVE_FILE) {
            final String content = pendingSaveContent;
            final String fname = pendingSaveFilename != null ? pendingSaveFilename : "export.txt";
            pendingSaveContent = null;
            pendingSaveFilename = null;
            if (resultCode == RESULT_OK && data != null && data.getData() != null && content != null) {
                final Uri uri = data.getData();
                new Thread(new Runnable() {
                    @Override
                    public void run() {
                        try (OutputStream os = getContentResolver().openOutputStream(uri)) {
                            if (os != null) {
                                os.write(content.getBytes(StandardCharsets.UTF_8));
                                os.flush();
                            }
                            ui.post(new Runnable() {
                                @Override
                                public void run() {
                                    Toast.makeText(AetherConsoleActivity.this, "已保存文件: " + fname, Toast.LENGTH_LONG).show();
                                }
                            });
                        } catch (final Exception e) {
                            ui.post(new Runnable() {
                                @Override
                                public void run() {
                                    Toast.makeText(AetherConsoleActivity.this, "写入文件失败: " + e.getMessage(), Toast.LENGTH_LONG).show();
                                }
                            });
                        }
                    }
                }).start();
            }
        }
    }

    @Override
    protected void onDestroy() {
        ui.removeCallbacksAndMessages(null);
        if (web != null) {
            try { web.destroy(); } catch (Exception ignored) {}
            web = null;
        }
        super.onDestroy();
    }

    class ConsoleBridge {
        @JavascriptInterface
        public void openSteamLogin() {
            ui.post(new Runnable() {
                @Override public void run() { openSteamLoginActivity(); }
            });
        }

        @JavascriptInterface
        public void openBuffLogin() {
            ui.post(new Runnable() {
                @Override public void run() { openBuffLoginActivity(); }
            });
        }

        @JavascriptInterface
        public void openPayUrl(final String url) {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
                    } catch (Exception e) {
                        Toast.makeText(AetherConsoleActivity.this, "无法打开支付链接，请用扫码方式付款", Toast.LENGTH_SHORT).show();
                    }
                }
            });
        }

        @JavascriptInterface
        public void openApiGuide(final String provider) {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    needRefreshAfterLogin = true;
                    try {
                        Intent i = new Intent(AetherConsoleActivity.this, ApiGuideActivity.class);
                        i.putExtra(ApiGuideActivity.EXTRA_PROVIDER, provider == null ? "both" : provider);
                        startActivity(i);
                    } catch (Exception e) {
                        Toast.makeText(AetherConsoleActivity.this, "无法打开 API 引导向导: " + e.getMessage(), Toast.LENGTH_SHORT).show();
                    }
                }
            });
        }

        @JavascriptInterface
        public void openExternalUrl(final String url) {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    try {
                        if (url != null && (url.startsWith("https://") || url.startsWith("http://"))) {
                            startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
                        }
                    } catch (Exception e) {
                        Toast.makeText(AetherConsoleActivity.this, "无法打开浏览器，请手动访问: " + url, Toast.LENGTH_SHORT).show();
                    }
                }
            });
        }

        @JavascriptInterface
        public void copyText(final String txt) {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    try {
                        ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                        cm.setPrimaryClip(ClipData.newPlainText("aether", txt));
                        Toast.makeText(AetherConsoleActivity.this, "已复制", Toast.LENGTH_SHORT).show();
                    } catch (Exception ignored) {}
                }
            });
        }

        @JavascriptInterface
        public void retryStart() {
            ui.post(new Runnable() {
                @Override public void run() { ensureStartedAndLoad(); }
            });
        }

        @JavascriptInterface
        public void toast(final String msg) {
            ui.post(new Runnable() {
                @Override public void run() { Toast.makeText(AetherConsoleActivity.this, msg, Toast.LENGTH_SHORT).show(); }
            });
        }

        @JavascriptInterface
        public void enterFloatingMode() {
            ui.post(new Runnable() {
                @Override public void run() { AetherConsoleActivity.this.enterFloatingMode(); }
            });
        }

        @JavascriptInterface
        public void minimizeToBackground() {
            ui.post(new Runnable() {
                @Override public void run() { AetherConsoleActivity.this.minimizeToBackground(); }
            });
        }

        @JavascriptInterface
        public void syncCookiesToToken() {
            new Thread(new Runnable() {
                @Override public void run() { AetherService.syncCookiesFromAether(AetherConsoleActivity.this); }
            }).start();
        }

        @JavascriptInterface
        public void saveFileWithPicker(final String filename, final String mimeType, final String content) {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    try {
                        pendingSaveContent = content != null ? content : "";
                        pendingSaveFilename = (filename != null && !filename.trim().isEmpty()) ? filename.trim() : "aether_export.txt";
                        Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT);
                        intent.addCategory(Intent.CATEGORY_OPENABLE);
                        intent.setType((mimeType != null && !mimeType.trim().isEmpty()) ? mimeType.trim() : "application/octet-stream");
                        intent.putExtra(Intent.EXTRA_TITLE, pendingSaveFilename);
                        startActivityForResult(intent, REQ_SAVE_FILE);
                    } catch (Exception e) {
                        pendingSaveContent = null;
                        Toast.makeText(AetherConsoleActivity.this, "无法调起系统文件保存器: " + e.getMessage(), Toast.LENGTH_SHORT).show();
                    }
                }
            });
        }

        @JavascriptInterface
        public void exportFullErrorLogs() {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    final String report = AppLogger.buildFullDiagnosticReport(AetherConsoleActivity.this);
                    String ts = new java.text.SimpleDateFormat("yyyyMMdd_HHmmss", java.util.Locale.US).format(new java.util.Date());
                    saveFileWithPicker("aetherguard_error_report_" + ts + ".txt", "text/plain", report);
                }
            }).start();
        }

        @JavascriptInterface
        public void shareFullErrorLogs() {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    final String report = AppLogger.buildFullDiagnosticReport(AetherConsoleActivity.this);
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            StringBuilder err = new StringBuilder();
                            if (!AppLogger.shareDiagnosticReport(AetherConsoleActivity.this, report, err)) {
                                Toast.makeText(AetherConsoleActivity.this, "分享失败: " + err, Toast.LENGTH_SHORT).show();
                            }
                        }
                    });
                }
            }).start();
        }
    }
}
