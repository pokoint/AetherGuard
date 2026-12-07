package com.laozhu.steamtoken;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.Color;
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

import org.json.JSONArray;
import org.json.JSONObject;

/**
 * 抓取 Steam 备用码（紧急代码）：内嵌 Steam 官方备用码页面。
 * 采用纵向 LinearLayout 避免遮挡网页；先异步清空 Cookie 再注入当前账号会话后加载；
 * 自动识别未登录/入口/短信验证码/备用码结果 4 种页面阶段并精确从 #twofactor_printable 提取 7 位备用码。
 */
public class RecoveryActivity extends Activity {

    public static final String EXTRA_ACCT_ID = "acct_id";
    public static final String EXTRA_STEAM_ID = "steam_id";
    private static final String UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            + "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36";
    private static final String RECOVERY_URL = "https://store.steampowered.com/twofactor/emergency_codes";

    private String acctId, targetSteamId, secret;
    private WebView web;
    private TextView codeView, remainView, stageView, extractBtn, codeHint, toggleGuideBtn;
    private LinearLayout guideBody;
    private boolean guideExpanded = true;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private boolean done = false;
    private int currentStage = -1;
    private int detectSeq = 0;

    private static final int STAGE_LOADING = 0;
    private static final int STAGE_TOKEN = 1;
    private static final int STAGE_SMS = 2;
    private static final int STAGE_CODES = 3;
    private static final int STAGE_LOGIN = 4;

    private static final String DETECT_JS = "(function(){"
            + "var href=(location&&location.href)?location.href:'';"
            + "var t=document.body?(document.body.innerText||document.body.textContent||''):'';"
            + "var nodes=document.querySelectorAll('#twofactor_printable .twofactor_emergency_code_left,#twofactor_printable .twofactor_emergency_code');"
            + "var count=nodes?nodes.length:0;"
            + "var stage=0;"
            + "if(count>0||href.indexOf('manage_generate_emergency_codes')>=0){stage=3;}"
            + "else if(href.indexOf('/login')>=0||document.querySelector('input[type=\"password\"]')){stage=4;}"
            + "else if(href.indexOf('manage_action')>=0"
            + "     || t.indexOf('我们刚刚将验证码')>=0"
            + "     || t.indexOf('立即生成代码')>=0){stage=2;}"
            + "else if(href.indexOf('/twofactor/emergency_codes')>=0"
            + "     || t.indexOf('Steam 令牌备用码')>=0"
            + "     || t.indexOf('获取备用码')>=0){stage=1;}"
            + "return JSON.stringify({stage:stage,count:count});"
            + "})()";

    private final Runnable tick = new Runnable() {
        @Override
        public void run() {
            if (!isFinishing() && codeView != null) {
                codeView.setText(TokenHelper.currentCode(secret));
                remainView.setText("剩余 " + TokenHelper.remainSeconds() + " 秒 · 点击复制");
            }
            ui.postDelayed(this, 1000);
        }
    };

    private final Runnable stagePoll = new Runnable() {
        @Override
        public void run() {
            if (!isFinishing() && !done) {
                detectStage();
                syncRefreshedSessionCookie();
                ui.postDelayed(this, 1500);
            }
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        AppLock.applyWindowStyle(this);

        acctId = getIntent().getStringExtra(EXTRA_ACCT_ID);
        targetSteamId = getIntent().getStringExtra(EXTRA_STEAM_ID);
        if (acctId == null || acctId.isEmpty()) {
            finish();
            return;
        }
        secret = TokenHelper.secretOf(this, acctId);
        TokenHelper.refreshServerDiff();

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF171A21);
        root.addView(buildBar(), new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        web = new WebView(this);
        WebSettings ws = web.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setUserAgentString(UA);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                applyStage(STAGE_LOADING, 0);
            }
            @Override
            public void onPageFinished(WebView view, String url) {
                ui.postDelayed(new Runnable() {
                    @Override public void run() { if (!isFinishing()) detectStage(); }
                }, 900);
            }
        });
        web.setWebChromeClient(new WebChromeClient());
        root.addView(web, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1.0f));
        setContentView(root);

        SharedPreferences sp = getSharedPreferences("steam_web_session", Context.MODE_PRIVATE);
        final String sid = sp.getString("sid_" + acctId, "");
        final String sls = sp.getString("sls_" + acctId, "");

        final CookieManager cm = CookieManager.getInstance();
        cm.removeAllCookies(new ValueCallback<Boolean>() {
            @Override
            public void onReceiveValue(Boolean value) {
                if (!sid.isEmpty()) {
                    cm.setCookie("https://store.steampowered.com/", "sessionid=" + sid);
                    cm.setCookie("https://steamcommunity.com/", "sessionid=" + sid);
                }
                if (!sls.isEmpty()) {
                    cm.setCookie("https://store.steampowered.com/", "steamLoginSecure=" + sls);
                    cm.setCookie("https://steamcommunity.com/", "steamLoginSecure=" + sls);
                }
                cm.flush();
                if (!isFinishing() && web != null) {
                    web.loadUrl(RECOVERY_URL);
                }
            }
        });

        ui.post(tick);
        ui.post(stagePoll);
        applyStage(STAGE_LOADING, 0);

        if (sid.isEmpty() || sls.isEmpty()) {
            Toast.makeText(this, "当前暂无本地会话，如网页要求登录请直接输入账号完成验证", Toast.LENGTH_LONG).show();
        }
    }

    private LinearLayout buildBar() {
        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.VERTICAL);
        bar.setBackgroundColor(0xFF101822);
        bar.setPadding(20, 14, 20, 12);

        // 顶部紧凑导航栏
        LinearLayout nav = new LinearLayout(this);
        nav.setOrientation(LinearLayout.HORIZONTAL);
        nav.setGravity(Gravity.CENTER_VERTICAL);

        TextView backBtn = makeCtrlBtn("← 后退", 0xFF8F98AB);
        backBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { if (web != null && web.canGoBack()) web.goBack(); }
        });
        nav.addView(backBtn);

        TextView reloadBtn = makeCtrlBtn("刷新", 0xFF4CB2FF);
        reloadBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { if (web != null) web.reload(); }
        });
        nav.addView(reloadBtn);

        toggleGuideBtn = makeCtrlBtn("收起提示", 0xFF8F98AB);
        toggleGuideBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                guideExpanded = !guideExpanded;
                if (guideBody != null) guideBody.setVisibility(guideExpanded ? View.VISIBLE : View.GONE);
                toggleGuideBtn.setText(guideExpanded ? "收起提示" : "展开提示");
            }
        });
        nav.addView(toggleGuideBtn);

        View spacer = new View(this);
        nav.addView(spacer, new LinearLayout.LayoutParams(0, 1, 1f));

        TextView closeBtn = makeCtrlBtn("关闭", 0xFFE5604E);
        closeBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { finish(); }
        });
        nav.addView(closeBtn);
        bar.addView(nav);

        guideBody = new LinearLayout(this);
        guideBody.setOrientation(LinearLayout.VERTICAL);

        stageView = new TextView(this);
        stageView.setTextSize(13);
        stageView.setGravity(Gravity.START);
        stageView.setPadding(12, 8, 12, 8);
        LinearLayout.LayoutParams sp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        sp.topMargin = 6;
        guideBody.addView(stageView, sp);

        codeHint = new TextView(this);
        codeHint.setTextSize(11);
        codeHint.setTextColor(0xFF8F98AB);
        codeHint.setGravity(Gravity.CENTER);
        codeHint.setText("当前账号动态令牌（点击复制）");
        LinearLayout.LayoutParams chp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        chp.topMargin = 6;
        guideBody.addView(codeHint, chp);

        codeView = new TextView(this);
        codeView.setTextSize(24);
        codeView.setTextColor(0xFF4CB2FF);
        codeView.setGravity(Gravity.CENTER);
        codeView.setText("------");
        guideBody.addView(codeView, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        remainView = new TextView(this);
        remainView.setTextSize(11);
        remainView.setTextColor(0xFF8EE27A);
        remainView.setGravity(Gravity.CENTER);
        guideBody.addView(remainView);

        View.OnClickListener copyClick = new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                String code = TokenHelper.currentCode(secret);
                try {
                    ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                    cm.setPrimaryClip(ClipData.newPlainText("steam-code", code));
                    Toast.makeText(RecoveryActivity.this, "已复制 " + code, Toast.LENGTH_SHORT).show();
                } catch (Exception e) {
                    Toast.makeText(RecoveryActivity.this, "复制失败", Toast.LENGTH_SHORT).show();
                }
            }
        };
        codeView.setOnClickListener(copyClick);
        remainView.setOnClickListener(copyClick);
        bar.addView(guideBody);

        extractBtn = new TextView(this);
        extractBtn.setText("提取页面上的备用码 →");
        extractBtn.setTextSize(14);
        extractBtn.setTextColor(Color.WHITE);
        extractBtn.setBackgroundColor(0xFF2A6FB5);
        extractBtn.setGravity(Gravity.CENTER);
        extractBtn.setPadding(12, 12, 12, 12);
        LinearLayout.LayoutParams ep = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        ep.topMargin = 8;
        bar.addView(extractBtn, ep);

        extractBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { runExtractScript(); }
        });
        return bar;
    }

    private TextView makeCtrlBtn(String label, int color) {
        TextView tv = new TextView(this);
        tv.setText(label);
        tv.setTextColor(color);
        tv.setTextSize(13);
        tv.setPadding(10, 4, 14, 4);
        return tv;
    }

    /** 若用户在备用码页内重新登录了匹配的目标账号，顺带刷新本地会话 */
    private void syncRefreshedSessionCookie() {
        try {
            String cookie = CookieManager.getInstance().getCookie("https://store.steampowered.com/");
            if (cookie == null || cookie.isEmpty()) return;
            String sls = extractCookie(cookie, "steamLoginSecure");
            String sid = extractCookie(cookie, "sessionid");
            if (sls == null || sls.isEmpty()) return;
            if (targetSteamId != null && !targetSteamId.isEmpty()) {
                String actual = LoginActivity.jwtSubject(sls);
                if (actual == null || !targetSteamId.equals(actual)) return;
            }
            SteamClient.saveSession(this, acctId, sid == null ? "" : sid, sls);
        } catch (Exception ignored) {}
    }

    private static String extractCookie(String cookie, String name) {
        for (String p : cookie.split(";")) {
            String s = p.trim();
            if (s.startsWith(name + "=")) return s.substring(name.length() + 1).trim();
        }
        return null;
    }

    private void detectStage() {
        if (isFinishing() || web == null) return;
        final int mySeq = ++detectSeq;
        web.evaluateJavascript(DETECT_JS, new ValueCallback<String>() {
            @Override
            public void onReceiveValue(String value) {
                if (isFinishing() || done || mySeq != detectSeq) return;
                int stage = STAGE_LOADING;
                int count = 0;
                try {
                    String v = value;
                    if (v != null && v.startsWith("\"")) {
                        v = new JSONObject("{\"v\":" + v + "}").getString("v");
                    }
                    if (v != null && !v.equals("null")) {
                        JSONObject o = new JSONObject(v);
                        stage = o.optInt("stage", STAGE_LOADING);
                        count = o.optInt("count", 0);
                    }
                } catch (Exception ignored) {}
                applyStage(stage, count);
            }
        });
    }

    private void applyStage(int stage, int count) {
        if (stageView == null) return;
        if (stage == currentStage && stage != STAGE_CODES) return;
        currentStage = stage;
        String text;
        int bg, fg;
        switch (stage) {
            case STAGE_LOGIN:
                text = "【需要登录 Steam】会话已过期或未登录。\n"
                        + "请在下方登录目标账号，如需动态码可直接点击下方蓝色令牌复制。";
                bg = 0xFF4A2323; fg = 0xFFFFD8D6;
                break;
            case STAGE_TOKEN:
                text = "【页面 1 / 3  获取备用 Steam 令牌验证码】\n"
                        + "点击网页里的「获取备用码」按钮继续（此步无需输入令牌码）。";
                bg = 0xFF123A5C; fg = 0xFFD6E9FF;
                break;
            case STAGE_SMS:
                text = "【页面 2 / 3  输入短信 / 邮箱验证码】\n"
                        + "⚠️ 生成新备用码将使所有旧备用码作废。\n"
                        + "在网页填入手机短信或邮箱收到的验证码，点「立即生成代码」。";
                bg = 0xFF5A3A12; fg = 0xFFFFE0B0;
                break;
            case STAGE_CODES:
                text = "【页面 3 / 3  备用码已显示 ✅ 找到 " + count + " 个】\n"
                        + "点击下方绿色「提取页面上的备用码」按钮自动保存到本账号。";
                bg = 0xFF1B4A2B; fg = 0xFFD8FFE0;
                break;
            case STAGE_LOADING:
            default:
                text = "【正在加载 Steam 备用码页面…】";
                bg = 0xFF252B33; fg = 0xFFB0B8C4;
                break;
        }
        stageView.setText(text);
        stageView.setBackgroundColor(bg);
        stageView.setTextColor(fg);

        boolean showToken = (stage == STAGE_LOGIN || stage == STAGE_TOKEN || stage == STAGE_LOADING)
                && (secret != null && !secret.trim().isEmpty());
        int vis = showToken ? View.VISIBLE : View.GONE;
        if (codeHint != null) codeHint.setVisibility(vis);
        if (codeView != null) codeView.setVisibility(vis);
        if (remainView != null) remainView.setVisibility(vis);

        if (extractBtn != null) {
            boolean ready = (stage == STAGE_CODES);
            extractBtn.setText(ready ? "✅ 提取页面上的备用码 →" : "提取页面上的备用码 →（等备用码显示后再点）");
            extractBtn.setBackgroundColor(ready ? 0xFF2E8B57 : 0xFF3A4653);
            extractBtn.setTextColor(ready ? 0xFFFFFFFF : 0xFF9AA5B1);
        }
    }

    private void runExtractScript() {
        String js = "(function(){"
                + "var out=[];"
                + "function add(s){s=(s||'').trim().toUpperCase();"
                + "if(/^[A-Z0-9]{7}$/.test(s)&&out.indexOf(s)<0)out.push(s);}"
                + "var nodes=document.querySelectorAll('#twofactor_printable .twofactor_emergency_code_left,#twofactor_printable .twofactor_emergency_code');"
                + "for(var i=0;i<nodes.length;i++){add(nodes[i].innerText||nodes[i].textContent);}"
                + "if(out.length===0){nodes=document.querySelectorAll('.twofactor_emergency_code_container .twofactor_emergency_code_left,.twofactor_emergency_code_container .twofactor_emergency_code');"
                + "for(var j=0;j<nodes.length;j++){add(nodes[j].innerText||nodes[j].textContent);}}"
                + "if(out.length===0){var box=document.getElementById('twofactor_printable')||document.querySelector('.twofactor_emergency_code_container');"
                + "if(box){var txt=box.innerText||box.textContent||'';var m=txt.match(/[A-Z0-9]{7}/g)||[];"
                + "for(var k=0;k<m.length;k++){add(m[k]);}}}"
                + "return JSON.stringify({codes:out});"
                + "})()";
        web.evaluateJavascript(js, new ValueCallback<String>() {
            @Override
            public void onReceiveValue(String value) {
                if (done) return;
                if (value == null || value.length() < 5 || value.equals("null")) {
                    Toast.makeText(RecoveryActivity.this, "未找到备用码，请先按提示完成验证", Toast.LENGTH_SHORT).show();
                    return;
                }
                try {
                    String v = value;
                    if (v.startsWith("\"")) {
                        v = new JSONObject("{\"v\":" + v + "}").getString("v");
                    }
                    JSONObject o = new JSONObject(v);
                    JSONArray arr = o.optJSONArray("codes");
                    if (arr == null || arr.length() == 0) {
                        Toast.makeText(RecoveryActivity.this, "未找到备用码，请确认网页已显示备用码", Toast.LENGTH_SHORT).show();
                        return;
                    }
                    finishWithCodes(arr);
                } catch (Exception e) {
                    Toast.makeText(RecoveryActivity.this, "解析失败: " + e.getMessage(), Toast.LENGTH_SHORT).show();
                }
            }
        });
    }

    private void finishWithCodes(JSONArray arr) {
        if (arr.length() < 5) {
            Toast.makeText(RecoveryActivity.this,
                    "只找到 " + arr.length() + " 个码，请确认网页已显示完整备用码列表后再提取",
                    Toast.LENGTH_LONG).show();
            return;
        }
        done = true;
        boolean saved = saveCodes(arr);
        Toast.makeText(RecoveryActivity.this, saved
                ? ("已保存 " + arr.length() + " 个备用码")
                : "找到 " + arr.length() + " 个码，但保存失败", Toast.LENGTH_SHORT).show();
        if (saved) finish();
        else done = false;
    }

    private boolean saveCodes(JSONArray arr) {
        try {
            String raw = Store.readDataFile(this);
            JSONObject root = new JSONObject(raw);
            JSONArray accounts = root.optJSONArray("accounts");
            if (accounts == null) return false;
            for (int i = 0; i < accounts.length(); i++) {
                JSONObject a = accounts.optJSONObject(i);
                if (a == null || !acctId.equals(a.optString("id", ""))) continue;
                JSONArray codes = new JSONArray();
                for (int k = 0; k < arr.length(); k++) {
                    JSONObject c = new JSONObject();
                    c.put("c", String.valueOf(arr.opt(k)).toUpperCase());
                    c.put("used", false);
                    codes.put(c);
                }
                a.put("codes", codes);
                return Store.writeDataFile(this, root.toString());
            }
        } catch (Exception ignored) {}
        return false;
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
    protected void onDestroy() {
        ui.removeCallbacks(tick);
        ui.removeCallbacks(stagePoll);
        CookieManager.getInstance().removeAllCookies(null);
        if (web != null) {
            try { web.destroy(); } catch (Exception ignored) {}
            web = null;
        }
        super.onDestroy();
    }
}
