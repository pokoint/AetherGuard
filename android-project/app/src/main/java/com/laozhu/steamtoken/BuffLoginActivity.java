package com.laozhu.steamtoken;

import android.app.Activity;
import android.app.AlertDialog;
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

/**
 * 内嵌网易 BUFF 登录页（带顶部悬浮操作与阶段引导窗）：
 * - 自动轮询检测 session + csrf_token Cookie，捕获后自动保存到本机并同步进内嵌 AetherSwap；
 * - 若遇到风控验证或 SPA 未触发 csrf_token，支持点击「切桌面/手机UA」「手动提取 Cookie」半手动完成获取。
 */
public class BuffLoginActivity extends Activity {

    private static final String BUFF_URL = "https://buff.163.com/";
    private static final String UA_DESKTOP = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            + "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36";
    private static final String UA_MOBILE = "Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36 "
            + "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36";

    private WebView web;
    private TextView stageView, uaBtn, extractBtn;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private boolean desktopUa = false;
    private boolean done = false;
    private boolean triedRefreshForCsrf = false;

    private final Runnable poll = new Runnable() {
        @Override
        public void run() {
            if (!isFinishing() && !done) {
                checkBuffCookies(false);
                ui.postDelayed(this, 1000);
            }
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        AppLock.applyWindowStyle(this);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF171A21);
        root.addView(buildTopGuide(), new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        web = new WebView(this);
        WebSettings ws = web.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setUserAgentString(UA_MOBILE);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                checkBuffCookies(false);
            }
        });
        web.setWebChromeClient(new WebChromeClient());
        root.addView(web, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1.0f));
        setContentView(root);

        final CookieManager cm = CookieManager.getInstance();
        cm.removeAllCookies(new ValueCallback<Boolean>() {
            @Override
            public void onReceiveValue(Boolean value) {
                cm.flush();
                if (!isFinishing() && web != null) {
                    web.loadUrl(BUFF_URL);
                }
            }
        });

        ui.post(poll);
        Toast.makeText(this, "请登录网易 BUFF，登录后自动提取会话并同步", Toast.LENGTH_SHORT).show();
    }

    private LinearLayout buildTopGuide() {
        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.VERTICAL);
        bar.setBackgroundColor(0xFF101822);
        bar.setPadding(20, 14, 20, 12);

        LinearLayout ctrl = new LinearLayout(this);
        ctrl.setOrientation(LinearLayout.HORIZONTAL);
        ctrl.setGravity(Gravity.CENTER_VERTICAL);

        TextView backBtn = makeBtn("← 后退", 0xFF8F98AB);
        backBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { if (web != null && web.canGoBack()) web.goBack(); }
        });
        ctrl.addView(backBtn);

        TextView reloadBtn = makeBtn("刷新", 0xFF4CB2FF);
        reloadBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { if (web != null) web.reload(); }
        });
        ctrl.addView(reloadBtn);

        uaBtn = makeBtn("切桌面版", 0xFFE0A83C);
        uaBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                desktopUa = !desktopUa;
                uaBtn.setText(desktopUa ? "切手机版" : "切桌面版");
                if (web != null) {
                    web.getSettings().setUserAgentString(desktopUa ? UA_DESKTOP : UA_MOBILE);
                    web.loadUrl("https://buff.163.com/user-center/profile");
                }
            }
        });
        ctrl.addView(uaBtn);

        View spacer = new View(this);
        ctrl.addView(spacer, new LinearLayout.LayoutParams(0, 1, 1f));

        TextView closeBtn = makeBtn("关闭", 0xFFE5604E);
        closeBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { onBackPressed(); }
        });
        ctrl.addView(closeBtn);
        bar.addView(ctrl);

        stageView = new TextView(this);
        stageView.setTextSize(12);
        stageView.setPadding(12, 8, 12, 8);
        stageView.setBackgroundColor(0xFF123A5C);
        stageView.setTextColor(0xFFD6E9FF);
        stageView.setText("【步骤 1/2  登录网易 BUFF】\n请在下方登录 BUFF 账号；若手机版风控或看不全，可点上方「切桌面版」。");
        LinearLayout.LayoutParams sp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        sp.topMargin = 6;
        bar.addView(stageView, sp);

        extractBtn = new TextView(this);
        extractBtn.setText("半手动立即提取当前 BUFF 会话 →");
        extractBtn.setTextSize(13);
        extractBtn.setTextColor(0xFFFFFFFF);
        extractBtn.setBackgroundColor(0xFF2A6FB5);
        extractBtn.setGravity(Gravity.CENTER);
        extractBtn.setPadding(12, 10, 12, 10);
        LinearLayout.LayoutParams ep = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        ep.topMargin = 6;
        bar.addView(extractBtn, ep);
        extractBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { checkBuffCookies(true); }
        });

        return bar;
    }

    private TextView makeBtn(String label, int color) {
        TextView tv = new TextView(this);
        tv.setText(label);
        tv.setTextColor(color);
        tv.setTextSize(13);
        tv.setPadding(10, 4, 14, 4);
        return tv;
    }

    private void checkBuffCookies(boolean manual) {
        if (done) return;
        try {
            CookieManager cm = CookieManager.getInstance();
            String cookie = cm.getCookie("https://buff.163.com/");
            if (cookie == null) cookie = "";
            String sess = extract(cookie, "session");
            String csrf = extract(cookie, "csrf_token");

            if (sess == null || sess.isEmpty()) {
                if (manual) {
                    Toast.makeText(this, "尚未检测到 session Cookie，请先完成 BUFF 登录", Toast.LENGTH_SHORT).show();
                }
                return;
            }
            if ((csrf == null || csrf.isEmpty()) && !manual) {
                stageView.setBackgroundColor(0xFF5A3A12);
                stageView.setTextColor(0xFFFFE0B0);
                stageView.setText("【正在补齐 csrf_token…】已检测到 session，正在刷新页面获取完整令牌，也可点击下方按钮立即提取。");
                if (!triedRefreshForCsrf && web != null) {
                    triedRefreshForCsrf = true;
                    web.loadUrl("https://buff.163.com/market/csgo");
                }
                return;
            }

            done = true;
            stageView.setBackgroundColor(0xFF1B4A2B);
            stageView.setTextColor(0xFFD8FFE0);
            stageView.setText("【步骤 2/2  已获取 BUFF 会话 ✅】正在保存到本机并同步至内嵌 AetherSwap…");

            final String finalCookie = cookie;
            final String finalUa = (web != null && web.getSettings() != null)
                    ? web.getSettings().getUserAgentString() : UA_MOBILE;
            cm.flush();

            new Thread(new Runnable() {
                @Override
                public void run() {
                    final String res = AetherService.saveBuffSession(BuffLoginActivity.this, finalCookie, finalUa);
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            if (isFinishing()) return;
                            boolean ok = false;
                            boolean hasCsrf = false;
                            String errMsg = res;
                            try {
                                org.json.JSONObject jo = new org.json.JSONObject(res);
                                ok = jo.optBoolean("ok", false);
                                hasCsrf = jo.optBoolean("hasCsrf", false);
                                errMsg = jo.optString("error", res);
                            } catch (Exception ignored) {}
                            String msg = ok
                                    ? (hasCsrf ? "BUFF 会话（session + csrf_token）已保存并同步到 AetherSwap。"
                                    : "已保存 BUFF session（暂缺 csrf_token，若购买失败请再到页面里点开任意饰品再重新提取）。")
                                    : ("同步失败: " + errMsg);
                            new AlertDialog.Builder(BuffLoginActivity.this)
                                    .setTitle(ok ? "获取成功" : "提示")
                                    .setMessage(msg)
                                    .setPositiveButton("完成", new DialogInterface.OnClickListener() {
                                        @Override public void onClick(DialogInterface d, int w) { finish(); }
                                    })
                                    .setCancelable(false)
                                    .show();
                        }
                    });
                }
            }).start();
        } catch (Exception ignored) {}
    }

    private static String extract(String cookie, String name) {
        for (String p : cookie.split(";")) {
            String s = p.trim();
            if (s.startsWith(name + "=")) {
                String v = s.substring(name.length() + 1).trim();
                if (!v.isEmpty() && !"\"\"".equals(v)) return v;
            }
        }
        return null;
    }

    @Override
    protected void onDestroy() {
        ui.removeCallbacks(poll);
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
                    .setMessage("尚未检测到 BUFF 登录完成，确定退出吗？")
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
