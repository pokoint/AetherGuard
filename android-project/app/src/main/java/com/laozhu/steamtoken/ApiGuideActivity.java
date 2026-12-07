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
import android.text.Editable;
import android.text.TextWatcher;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

/**
 * 官方免费 API 自动引导向导（SteamDT 开放平台 + CSQAQ 开放平台）：
 * - 内置官网网页，用户登录后可一键从页面 DOM 识别或监听剪贴板自动捕获 Key/Token；
 * - 保存后自动调用后台校验（CSQAQ 自动绑定本机公网 IP 白名单）；
 * - 支持 single（steamdt / csqaq）及 both（两步连续向导）模式。
 */
public class ApiGuideActivity extends Activity {

    public static final String EXTRA_PROVIDER = "provider";

    private static final String URL_STEAMDT_PORTAL = "https://www.steamdt.com/";
    private static final String URL_STEAMDT_DOCS = "https://doc.steamdt.com/";
    private static final String URL_CSQAQ_PORTAL = "https://csqaq.com/home";
    private static final String URL_CSQAQ_DOCS = "https://docs.csqaq.com/";

    private static final String UA_MOBILE = "Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36 "
            + "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36";
    private static final String UA_DESKTOP = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            + "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36";

    private WebView web;
    private TextView stageView, uaBtn, switchBtn;
    private EditText tokenInput;
    private Button saveVerifyBtn, scanBtn;
    private final Handler ui = new Handler(Looper.getMainLooper());

    private boolean bothMode = false;
    private String currentProvider = "steamdt";
    private boolean desktopUa = true;
    private boolean resumed = false;
    private boolean busy = false;
    private boolean ignoreTextWatch = false;
    private boolean userManuallyEdited = false;

    private String initialClip = "";
    private String lastHandledClip = "";

    private final Runnable clipPoll = new Runnable() {
        @Override
        public void run() {
            if (!isFinishing() && resumed) {
                checkClipboardForToken();
                ui.postDelayed(this, 1200);
            }
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        AppLock.applyWindowStyle(this);

        String req = getIntent().getStringExtra(EXTRA_PROVIDER);
        if (req == null) req = "both";
        req = req.trim().toLowerCase();
        if ("both".equals(req)) {
            bothMode = true;
            currentProvider = "steamdt";
        } else if ("csqaq".equals(req)) {
            bothMode = false;
            currentProvider = "csqaq";
        } else {
            bothMode = false;
            currentProvider = "steamdt";
        }

        initialClip = readClipText();
        lastHandledClip = initialClip;

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF171A21);
        root.addView(buildTopGuide(), new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        web = new WebView(this);
        web.setBackgroundColor(0xFF171A21);
        WebSettings ws = web.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setLoadWithOverviewMode(true);
        ws.setUseWideViewPort(true);
        ws.setBuiltInZoomControls(true);
        ws.setDisplayZoomControls(false);
        ws.setUserAgentString(UA_DESKTOP);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                if (!busy && tokenInput != null && tokenInput.getText().toString().trim().isEmpty()) {
                    tryAutoScanPage(true);
                }
            }
        });
        web.setWebChromeClient(new WebChromeClient());
        root.addView(web, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1.0f));

        root.addView(buildBottomCaptureBar(), new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        setContentView(root);
        switchProvider(currentProvider, true);
    }

    private LinearLayout buildTopGuide() {
        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.VERTICAL);
        bar.setBackgroundColor(0xFF101822);
        bar.setPadding(16, 12, 16, 10);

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

        uaBtn = makeBtn("切手机版", 0xFFE0A83C);
        uaBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                desktopUa = !desktopUa;
                uaBtn.setText(desktopUa ? "切手机版" : "切桌面版");
                if (web != null) {
                    web.getSettings().setUserAgentString(desktopUa ? UA_DESKTOP : UA_MOBILE);
                    web.reload();
                }
            }
        });
        ctrl.addView(uaBtn);

        TextView docsBtn = makeBtn("官方文档", 0xFF8EE27A);
        docsBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                if (web != null) {
                    web.loadUrl("csqaq".equals(currentProvider) ? URL_CSQAQ_DOCS : URL_STEAMDT_DOCS);
                }
            }
        });
        ctrl.addView(docsBtn);

        if (bothMode) {
            switchBtn = makeBtn("切换平台", 0xFF4CB2FF);
            switchBtn.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    switchProvider("steamdt".equals(currentProvider) ? "csqaq" : "steamdt", true);
                }
            });
            ctrl.addView(switchBtn);
        }

        View spacer = new View(this);
        ctrl.addView(spacer, new LinearLayout.LayoutParams(0, 1, 1f));

        TextView closeBtn = makeBtn("关闭", 0xFFE5604E);
        closeBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { finish(); }
        });
        ctrl.addView(closeBtn);
        bar.addView(ctrl);

        stageView = new TextView(this);
        stageView.setTextSize(12);
        stageView.setPadding(12, 8, 12, 8);
        stageView.setBackgroundColor(0xFF123A5C);
        stageView.setTextColor(0xFFD6E9FF);
        LinearLayout.LayoutParams sp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        sp.topMargin = 6;
        bar.addView(stageView, sp);

        return bar;
    }

    private LinearLayout buildBottomCaptureBar() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setBackgroundColor(0xFF101822);
        box.setPadding(16, 10, 16, 14);

        tokenInput = new EditText(this);
        tokenInput.setSingleLine(true);
        tokenInput.setTextColor(0xFFFFFFFF);
        tokenInput.setHintTextColor(0xFF8F98AB);
        tokenInput.setBackgroundColor(0xFF1D2533);
        tokenInput.setPadding(16, 14, 16, 14);
        tokenInput.setTextSize(13);
        tokenInput.addTextChangedListener(new TextWatcher() {
            @Override public void beforeTextChanged(CharSequence s, int start, int count, int after) {}
            @Override public void onTextChanged(CharSequence s, int start, int before, int count) {}
            @Override public void afterTextChanged(Editable s) {
                if (!ignoreTextWatch) {
                    userManuallyEdited = true;
                }
            }
        });
        box.addView(tokenInput, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        LinearLayout.LayoutParams rp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        rp.topMargin = 8;

        scanBtn = new Button(this);
        scanBtn.setText("从页面自动识别");
        scanBtn.setTextColor(0xFFD6E9FF);
        scanBtn.setBackgroundColor(0xFF263348);
        scanBtn.setTextSize(12);
        scanBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { tryAutoScanPage(false); }
        });
        row.addView(scanBtn, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.0f));

        View gap = new View(this);
        row.addView(gap, new LinearLayout.LayoutParams(16, 1));

        saveVerifyBtn = new Button(this);
        saveVerifyBtn.setText("验证并保存");
        saveVerifyBtn.setTextColor(0xFF08131F);
        saveVerifyBtn.setBackgroundColor(0xFF4CB2FF);
        saveVerifyBtn.setTextSize(13);
        saveVerifyBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { saveAndVerifyToken(); }
        });
        row.addView(saveVerifyBtn, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.3f));

        box.addView(row, rp);
        return box;
    }

    private TextView makeBtn(String label, int color) {
        TextView tv = new TextView(this);
        tv.setText(label);
        tv.setTextColor(color);
        tv.setTextSize(12);
        tv.setPadding(8, 4, 12, 4);
        return tv;
    }

    private void switchProvider(String provider, boolean loadPage) {
        currentProvider = "csqaq".equals(provider) ? "csqaq" : "steamdt";
        userManuallyEdited = false;
        ignoreTextWatch = true;
        if (tokenInput != null) {
            tokenInput.setText("");
            tokenInput.setHint("csqaq".equals(currentProvider)
                    ? "复制页面上的 CSQAQ ApiToken（将自动填入此处）"
                    : "复制页面上的 SteamDT API_KEY（将自动填入此处）");
        }
        ignoreTextWatch = false;

        if (stageView != null) {
            stageView.setBackgroundColor(0xFF123A5C);
            stageView.setTextColor(0xFFD6E9FF);
            if ("csqaq".equals(currentProvider)) {
                String prefix = bothMode ? "【第 2/2 步 · CSQAQ ApiToken + IP白名单】" : "【引导获取 CSQAQ ApiToken】";
                stageView.setText(prefix
                        + "\n1. 登录 CSQAQ 后点右上角头像进入个人中心，点击复制 ApiToken（请勿切换网络 IP）；"
                        + "\n2. 检测到后点底部「验证、绑定IP并保存」即可。官方限流：1次/秒 · 绑IP 30秒/次。");
            } else {
                String prefix = bothMode ? "【第 1/2 步 · SteamDT 官方 ApiKey】" : "【引导获取 SteamDT ApiKey】";
                stageView.setText(prefix
                        + "\n1. 在下方免费注册/登录 SteamDT → 打开「个人中心 - API 管理」→ 申请并复制 API_KEY；"
                        + "\n2. 复制或点「从页面自动识别」后验证保存。官方限流：single 60次/分 · batch 1次/分。");
            }
        }
        if (saveVerifyBtn != null) {
            saveVerifyBtn.setText("csqaq".equals(currentProvider) ? "验证、绑定IP并保存" : "验证并保存");
        }
        if (switchBtn != null) {
            switchBtn.setText("csqaq".equals(currentProvider) ? "切到SteamDT" : "切到CSQAQ");
        }
        if (loadPage && web != null) {
            web.loadUrl("csqaq".equals(currentProvider) ? URL_CSQAQ_PORTAL : URL_STEAMDT_PORTAL);
        }
    }

    private String readClipText() {
        try {
            ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
            if (cm == null || !cm.hasPrimaryClip()) return "";
            ClipData cd = cm.getPrimaryClip();
            if (cd == null || cd.getItemCount() == 0) return "";
            CharSequence cs = cd.getItemAt(0).coerceToText(this);
            return cs == null ? "" : cs.toString().trim();
        } catch (Exception ignored) {
            return "";
        }
    }

    private static boolean looksLikeApiToken(String s) {
        if (s == null) return false;
        String t = s.trim();
        if (t.length() < 16 || t.length() > 160) return false;
        if (t.startsWith("http://") || t.startsWith("https://")) return false;
        return t.matches("^[A-Za-z0-9._+/=-]+$");
    }

    private void checkClipboardForToken() {
        if (busy) return;
        String cur = readClipText();
        if (cur.isEmpty() || cur.equals(lastHandledClip)) return;
        if (looksLikeApiToken(cur)) {
            lastHandledClip = cur;
            fillCapturedToken(cur, "已自动检测到剪贴板 Key/Token，请点击下方一键验证保存");
        }
    }

    private void fillCapturedToken(String val, String bannerMsg) {
        if (tokenInput == null || val == null || val.trim().isEmpty()) return;
        String curText = tokenInput.getText().toString().trim();
        if (userManuallyEdited && !curText.isEmpty() && !curText.equals(val.trim())) {
            return;
        }
        ignoreTextWatch = true;
        tokenInput.setText(val.trim());
        tokenInput.setSelection(tokenInput.getText().length());
        ignoreTextWatch = false;
        userManuallyEdited = false;

        if (stageView != null) {
            stageView.setBackgroundColor(0xFF1B4A2B);
            stageView.setTextColor(0xFFD8FFE0);
            stageView.setText("✅ " + bannerMsg);
        }
        Toast.makeText(this, bannerMsg, Toast.LENGTH_SHORT).show();
    }

    private void tryAutoScanPage(final boolean silent) {
        if (web == null || isFinishing()) return;
        String js = "(function(){"
                + "try{"
                + "var tokRe=/^[A-Za-z0-9._+\\/=-]{18,128}$/;"
                + "var badRe=/^(https?:|steam:|mailto:|function|undefined|null)/i;"
                + "var els=document.querySelectorAll('input,textarea,code,pre,span,div,p,td');"
                + "for(var i=0;i<els.length;i++){"
                + "  var el=els[i];"
                + "  var v=(el.value!==undefined && el.value!==null)?String(el.value):'';"
                + "  if(!v && el.childElementCount===0) v=el.textContent||'';"
                + "  v=v.trim();"
                + "  if(!v || v.length<18 || v.length>128 || badRe.test(v) || !tokRe.test(v)) continue;"
                + "  var pText=((el.parentElement&&el.parentElement.innerText)||'') + ' ' + (el.placeholder||'') + ' ' + (el.name||'') + ' ' + (el.id||'');"
                + "  if(/token|api|key|密钥|令牌/i.test(pText)) return v;"
                + "}"
                + "}catch(e){}"
                + "return '';"
                + "})();";
        web.evaluateJavascript(js, new ValueCallback<String>() {
            @Override
            public void onReceiveValue(String value) {
                if (isFinishing()) return;
                String clean = unquoteJsString(value);
                if (looksLikeApiToken(clean)) {
                    fillCapturedToken(clean, "已从页面自动识别 Key/Token，请点击下方一键验证保存");
                } else if (!silent) {
                    Toast.makeText(ApiGuideActivity.this,
                            "未直接在当前视图扫到可见 Key，请在网页上点“复制”或手动粘贴到下方输入框",
                            Toast.LENGTH_LONG).show();
                }
            }
        });
    }

    private static String unquoteJsString(String raw) {
        if (raw == null || "null".equals(raw)) return "";
        try {
            return new JSONObject("{\"v\":" + raw + "}").optString("v", "").trim();
        } catch (Exception ignored) {
            return raw.replace("\"", "").trim();
        }
    }

    private void saveAndVerifyToken() {
        if (busy || tokenInput == null) return;
        final String tok = tokenInput.getText().toString().trim();
        if (tok.isEmpty()) {
            Toast.makeText(this, "请先在网页复制或输入 Key/Token", Toast.LENGTH_SHORT).show();
            return;
        }
        busy = true;
        saveVerifyBtn.setEnabled(false);
        saveVerifyBtn.setText("正在验证并保存…");
        if ("csqaq".equals(currentProvider) && stageView != null) {
            stageView.setBackgroundColor(0xFF5A3A12);
            stageView.setTextColor(0xFFFFE0B0);
            stageView.setText("⏳ 正在保存 ApiToken、绑定本机公网 IP 白名单并连通测试，请稍候…");
        } else if (stageView != null) {
            stageView.setBackgroundColor(0xFF5A3A12);
            stageView.setTextColor(0xFFFFE0B0);
            stageView.setText("⏳ 正在保存 SteamDT ApiKey 并校验实时报价连通性，请稍候…");
        }

        final String providerSnap = currentProvider;
        new Thread(new Runnable() {
            @Override
            public void run() {
                String dtArg = "steamdt".equals(providerSnap) ? tok : "";
                String qaArg = "csqaq".equals(providerSnap) ? tok : "";
                final String saveRes = AetherService.saveOfficialApiKeys(
                        ApiGuideActivity.this, dtArg, qaArg, "load_balance");
                final String testRes = AetherService.testOfficialApiKey(
                        ApiGuideActivity.this, providerSnap, tok);

                boolean saveOk = false;
                boolean testOk = false;
                String boundIp = "";
                String saveMsg = "";
                String testMsg = "";
                try {
                    JSONObject sObj = new JSONObject(saveRes);
                    saveOk = sObj.optBoolean("ok", false);
                    boundIp = sObj.optString("csqaqBoundIp", "");
                    saveMsg = sObj.optString("message", sObj.optString("error", ""));
                } catch (Exception ignored) {}
                try {
                    JSONObject tObj = new JSONObject(testRes);
                    testOk = tObj.optBoolean("ok", false);
                    if (boundIp.isEmpty()) {
                        boundIp = tObj.optString("bound_ip", "");
                    }
                    testMsg = tObj.optString("message", tObj.optString("error", testRes));
                } catch (Exception ignored) {
                    testMsg = testRes;
                }

                if (saveOk) {
                    Store.bumpDataVersion();
                }

                final boolean finalOk = saveOk && testOk;
                final String finalIp = boundIp;
                final String detailMsg = (testMsg != null && !testMsg.isEmpty()) ? testMsg : saveMsg;
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        busy = false;
                        if (isFinishing()) return;
                        saveVerifyBtn.setEnabled(true);
                        saveVerifyBtn.setText("csqaq".equals(providerSnap) ? "验证、绑定IP并保存" : "验证并保存");

                        if (finalOk) {
                            setResult(RESULT_OK);
                            if (stageView != null) {
                                stageView.setBackgroundColor(0xFF1B4A2B);
                                stageView.setTextColor(0xFFD8FFE0);
                                stageView.setText("✅ " + detailMsg);
                            }
                            if (bothMode && "steamdt".equals(providerSnap)) {
                                new AlertDialog.Builder(ApiGuideActivity.this)
                                        .setTitle("SteamDT 配置成功 ✅")
                                        .setMessage(detailMsg + "\n\n是否继续第 2 步：免费获取 CSQAQ ApiToken 并自动绑定 IP 白名单？")
                                        .setPositiveButton("继续获取 CSQAQ", new DialogInterface.OnClickListener() {
                                            @Override
                                            public void onClick(DialogInterface d, int w) {
                                                switchProvider("csqaq", true);
                                            }
                                        })
                                        .setNegativeButton("先完成返回", new DialogInterface.OnClickListener() {
                                            @Override public void onClick(DialogInterface d, int w) { finish(); }
                                        })
                                        .setCancelable(false)
                                        .show();
                            } else {
                                String ipNote = finalIp.isEmpty() ? "" : ("\n已绑定本机白名单 IP: " + finalIp);
                                new AlertDialog.Builder(ApiGuideActivity.this)
                                        .setTitle("配置并验证通过 ✅")
                                        .setMessage(detailMsg + ipNote)
                                        .setPositiveButton("完成返回", new DialogInterface.OnClickListener() {
                                            @Override public void onClick(DialogInterface d, int w) { finish(); }
                                        })
                                        .setCancelable(false)
                                        .show();
                            }
                        } else {
                            if (stageView != null) {
                                stageView.setBackgroundColor(0xFF5C2828);
                                stageView.setTextColor(0xFFFFD6D6);
                                stageView.setText("⚠️ 已保存但校验未通过：" + detailMsg);
                            }
                            Toast.makeText(ApiGuideActivity.this, "校验未通过: " + detailMsg, Toast.LENGTH_LONG).show();
                        }
                    }
                });
            }
        }).start();
    }

    @Override
    protected void onResume() {
        super.onResume();
        resumed = true;
        ui.removeCallbacks(clipPoll);
        ui.postDelayed(clipPoll, 600);
    }

    @Override
    protected void onPause() {
        resumed = false;
        ui.removeCallbacks(clipPoll);
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        resumed = false;
        ui.removeCallbacks(clipPoll);
        if (web != null) {
            try { web.destroy(); } catch (Exception ignored) {}
            web = null;
        }
        super.onDestroy();
    }
}
