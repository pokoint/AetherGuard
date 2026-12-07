package com.laozhu.steamtoken;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.NotificationManager;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.OpenableColumns;
import android.provider.Settings;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.ConsoleMessage;
import android.webkit.JavascriptInterface;
import android.webkit.JsPromptResult;
import android.webkit.JsResult;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/**
 * 主界面容器：
 * - WebView + 安全 Java 桥（所有 UI 操作均切回主线程，禁止在桥线程直接弹 Toast）
 * - 可选 PIN 码启动锁 & 超时自动锁屏遮罩
 * - 数据版本号感知：仅在原生子页面修改数据时才刷新前端，避免无谓重载
 * - SAF 文件选择（支持导入 .maFile / WinAuth XML 与本地恢复备份）
 */
public class MainActivity extends Activity {

    private static final int REQ_PICK_FILE = 2001;
    private static final int REQ_SAVE_DIAG = 2002;
    private static final int REQ_POST_NOTIFICATIONS = 2003;
    private static final int MAX_PICK_BYTES = 5 * 1024 * 1024;

    WebView webView;
    Handler ui = new Handler(Looper.getMainLooper());
    private FrameLayout rootContainer;
    private LinearLayout lockOverlay;
    private EditText pinInput;
    private TextView lockErrView;

    private long lastSeenDataVersion = -1L;
    private long lastBackgroundAt = 0L;
    private boolean unlockedThisSession = false;
    private String pendingPickPurpose = "";
    private volatile String pendingSaveDiagContent = null;
    private volatile String pendingSaveDiagFilename = null;
    private volatile String pendingOpenTab = null;
    private volatile boolean pageLoaded = false;

    private int backSeq = 0;
    private Runnable pendingBackRunnable;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        AppLogger.init(this);
        AppLock.applyWindowStyle(this);

        rootContainer = new FrameLayout(this);
        rootContainer.setBackgroundColor(0xFF0B0D11);

        webView = new WebView(this);
        WebSettings ws = webView.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setAllowFileAccess(true);
        ws.setAllowContentAccess(false);
        ws.setAllowFileAccessFromFileURLs(false);
        ws.setAllowUniversalAccessFromFileURLs(false);

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onJsAlert(WebView view, String url, String message, JsResult result) {
                showDialog(message, result, false);
                return true;
            }
            @Override
            public boolean onJsConfirm(WebView view, String url, String message, JsResult result) {
                showDialog(message, result, true);
                return true;
            }
            @Override
            public boolean onJsPrompt(WebView view, String url, String message, String defaultValue, JsPromptResult result) {
                showPromptDialog(message, defaultValue, result);
                return true;
            }
            @Override
            public boolean onConsoleMessage(ConsoleMessage cm) {
                if (cm != null && (cm.messageLevel() == ConsoleMessage.MessageLevel.ERROR
                        || cm.messageLevel() == ConsoleMessage.MessageLevel.WARNING)) {
                    AppLogger.log(MainActivity.this, cm.messageLevel().name(), "MainWebView",
                            cm.message() + " (" + cm.sourceId() + ":" + cm.lineNumber() + ")");
                }
                return super.onConsoleMessage(cm);
            }
        });

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                pageLoaded = true;
                dispatchPendingOpenTab();
            }
        });

        webView.addJavascriptInterface(new Bridge(), "Native");
        rootContainer.addView(webView, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        buildLockOverlay();
        rootContainer.addView(lockOverlay, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(rootContainer);

        lastSeenDataVersion = Store.getDataVersion();
        extractOpenTab(getIntent());
        updateLockStateOnStart();
        webView.loadUrl("file:///android_asset/www/index.html");
        requestNotificationPermissionIfNeeded(false);

        // 启动时检查自动备份
        long last = Store.prefs(this).getLong("lastBackupTime", 0L);
        int hours = Store.readInterval(this);
        if (hours > 0 && Store.isWebdavConfigured(this)
                && System.currentTimeMillis() - last > hours * 3600000L) {
            Store.backupNowAsync(this, null);
        }
    }

    private void buildLockOverlay() {
        lockOverlay = new LinearLayout(this);
        lockOverlay.setOrientation(LinearLayout.VERTICAL);
        lockOverlay.setGravity(Gravity.CENTER);
        lockOverlay.setBackgroundColor(0xFF0B0D11);
        lockOverlay.setPadding(64, 48, 64, 48);
        lockOverlay.setClickable(true);
        lockOverlay.setVisibility(View.GONE);

        TextView title = new TextView(this);
        title.setText("AetherGuard 已锁定");
        title.setTextColor(0xFFF1F5F9);
        title.setTextSize(20);
        title.setGravity(Gravity.CENTER);
        lockOverlay.addView(title);

        TextView sub = new TextView(this);
        sub.setText("请输入 PIN 码解锁");
        sub.setTextColor(0xFF8F98AB);
        sub.setTextSize(13);
        sub.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams sp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        sp.topMargin = 10;
        lockOverlay.addView(sub, sp);

        pinInput = new EditText(this);
        pinInput.setHint("4-8 位数字 PIN 码");
        pinInput.setHintTextColor(0xFF6B7385);
        pinInput.setTextColor(0xFFE8ECF3);
        pinInput.setBackgroundColor(0xFF252B3B);
        pinInput.setInputType(InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_VARIATION_PASSWORD);
        pinInput.setGravity(Gravity.CENTER);
        pinInput.setPadding(24, 24, 24, 24);
        LinearLayout.LayoutParams pp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        pp.topMargin = 28;
        lockOverlay.addView(pinInput, pp);

        lockErrView = new TextView(this);
        lockErrView.setTextColor(0xFFE5604E);
        lockErrView.setTextSize(12);
        lockErrView.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams ep = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        ep.topMargin = 12;
        lockOverlay.addView(lockErrView, ep);

        Button btn = new Button(this);
        btn.setText("解锁");
        btn.setTextColor(0xFF06161B);
        btn.setBackgroundColor(0xFF22B8CF);
        LinearLayout.LayoutParams bp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        bp.topMargin = 20;
        btn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                String pin = pinInput.getText().toString();
                String err = AppLock.verifyPin(MainActivity.this, pin);
                if (err == null) {
                    unlockedThisSession = true;
                    pinInput.setText("");
                    lockErrView.setText("");
                    lockOverlay.setVisibility(View.GONE);
                    if (webView != null) webView.setVisibility(View.VISIBLE);
                } else {
                    lockErrView.setText(err);
                    pinInput.setText("");
                }
            }
        });
        lockOverlay.addView(btn, bp);
    }

    private void updateLockStateOnStart() {
        if (AppLock.hasPin(this) && !unlockedThisSession) {
            showLockOverlay();
        }
    }

    private void showLockOverlay() {
        if (lockOverlay == null) return;
        if (pinInput != null) pinInput.setText("");
        if (lockErrView != null) lockErrView.setText("");
        if (webView != null) webView.setVisibility(View.INVISIBLE);
        lockOverlay.setVisibility(View.VISIBLE);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        extractOpenTab(intent);
        dispatchPendingOpenTab();
    }

    private void extractOpenTab(Intent intent) {
        if (intent == null) return;
        String tab = intent.getStringExtra("openTab");
        if (tab != null && !tab.trim().isEmpty()) {
            pendingOpenTab = tab.trim();
        }
    }

    private void dispatchPendingOpenTab() {
        final String tab = pendingOpenTab;
        if (tab == null || !pageLoaded) return;
        pendingOpenTab = null;
        evalJs("window.NativeCallback && window.NativeCallback.onOpenTab && window.NativeCallback.onOpenTab("
                + JSONObject.quote(tab) + ")");
    }

    private boolean isNotificationPermissionGranted() {
        if (Build.VERSION.SDK_INT >= 24) {
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null && !nm.areNotificationsEnabled()) {
                return false;
            }
        }
        if (Build.VERSION.SDK_INT >= 33) {
            return checkSelfPermission("android.permission.POST_NOTIFICATIONS")
                    == PackageManager.PERMISSION_GRANTED;
        }
        return true;
    }

    private void requestNotificationPermissionIfNeeded(boolean forceOpenSettingsIfDenied) {
        if (Build.VERSION.SDK_INT >= 33) {
            if (checkSelfPermission("android.permission.POST_NOTIFICATIONS")
                    != PackageManager.PERMISSION_GRANTED) {
                boolean asked = Store.prefs(this).getBoolean("notif_perm_requested", false);
                if (!asked || forceOpenSettingsIfDenied) {
                    Store.prefs(this).edit().putBoolean("notif_perm_requested", true).apply();
                    requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"},
                            REQ_POST_NOTIFICATIONS);
                }
                return;
            }
        }
        if (forceOpenSettingsIfDenied && !isNotificationPermissionGranted()) {
            openAppNotificationSettings();
        }
    }

    private void openAppNotificationSettings() {
        try {
            Intent intent;
            if (Build.VERSION.SDK_INT >= 26) {
                intent = new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                        .putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName());
            } else {
                intent = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                        Uri.parse("package:" + getPackageName()));
            }
            startActivity(intent);
        } catch (Exception e) {
            try {
                startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                        Uri.parse("package:" + getPackageName())));
            } catch (Exception ignored) {}
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_POST_NOTIFICATIONS) {
            boolean granted = grantResults != null && grantResults.length > 0
                    && grantResults[0] == PackageManager.PERMISSION_GRANTED;
            evalJs("window.NativeCallback && window.NativeCallback.onNotifPermissionChanged && window.NativeCallback.onNotifPermissionChanged("
                    + (granted ? "true" : "false") + ")");
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        lastBackgroundAt = System.currentTimeMillis();
    }

    @Override
    protected void onResume() {
        super.onResume();
        AppLock.applyWindowStyle(this);

        if (AppLock.hasPin(this) && unlockedThisSession && lastBackgroundAt > 0L) {
            long elapsedSec = (System.currentTimeMillis() - lastBackgroundAt) / 1000L;
            int timeout = AppLock.getTimeoutSec(this);
            if (elapsedSec >= timeout) {
                unlockedThisSession = false;
                showLockOverlay();
            }
        }

        long curVer = Store.getDataVersion();
        if (curVer != lastSeenDataVersion) {
            lastSeenDataVersion = curVer;
            evalJs("window.NativeCallback && window.NativeCallback.onDataChanged && window.NativeCallback.onDataChanged()");
        } else {
            evalJs("window.NativeCallback && window.NativeCallback.onResumeCheck && window.NativeCallback.onResumeCheck()");
        }
        if (AetherService.isEngineRunning()) {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    AetherService.syncCookiesFromAether(MainActivity.this);
                }
            }).start();
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_PICK_FILE) {
            final String purpose = pendingPickPurpose;
            pendingPickPurpose = "";
            if (resultCode != RESULT_OK || data == null || data.getData() == null) {
                return;
            }
            final Uri uri = data.getData();
            new Thread(new Runnable() {
                @Override
                public void run() {
                    try {
                        String name = queryDisplayName(uri);
                        InputStream is = getContentResolver().openInputStream(uri);
                        if (is == null) throw new Exception("无法打开所选文件");
                        ByteArrayOutputStream bos = new ByteArrayOutputStream();
                        try {
                            byte[] buf = new byte[4096];
                            int n, total = 0;
                            while ((n = is.read(buf)) > 0) {
                                total += n;
                                if (total > MAX_PICK_BYTES) {
                                    throw new Exception("文件超过 5MB 大小限制");
                                }
                                bos.write(buf, 0, n);
                            }
                        } finally {
                            is.close();
                        }
                        final String content = bos.toString("UTF-8");
                        final String fName = name;
                        ui.post(new Runnable() {
                            @Override public void run() {
                                evalJs("window.NativeCallback && window.NativeCallback.onFilePicked("
                                        + JSONObject.quote(purpose) + ","
                                        + JSONObject.quote(fName) + ","
                                        + JSONObject.quote(content) + ")");
                            }
                        });
                    } catch (final Exception e) {
                        toastUi("读取文件失败: " + (e.getMessage() == null ? "未知错误" : e.getMessage()));
                    }
                }
            }).start();
        } else if (requestCode == REQ_SAVE_DIAG) {
            final String report = pendingSaveDiagContent;
            final String fname = pendingSaveDiagFilename != null ? pendingSaveDiagFilename : "aetherguard_error_report.txt";
            pendingSaveDiagContent = null;
            pendingSaveDiagFilename = null;
            if (resultCode == RESULT_OK && data != null && data.getData() != null && report != null) {
                final Uri uri = data.getData();
                new Thread(new Runnable() {
                    @Override
                    public void run() {
                        try (OutputStream os = getContentResolver().openOutputStream(uri)) {
                            if (os != null) {
                                os.write(report.getBytes(StandardCharsets.UTF_8));
                                os.flush();
                            }
                            ui.post(new Runnable() {
                                @Override
                                public void run() {
                                    toastUi("错误诊断报告已保存: " + fname);
                                    evalJs("window.NativeCallback && window.NativeCallback.onErrorLogExported && window.NativeCallback.onErrorLogExported(true,"
                                            + JSONObject.quote("已保存: " + fname) + ")");
                                }
                            });
                        } catch (final Exception e) {
                            toastUi("保存失败: " + e.getMessage());
                            evalJs("window.NativeCallback && window.NativeCallback.onErrorLogExported && window.NativeCallback.onErrorLogExported(false,"
                                    + JSONObject.quote(e.getMessage() == null ? "保存失败" : e.getMessage()) + ")");
                        }
                    }
                }).start();
            }
        }
    }

    private String queryDisplayName(Uri uri) {
        Cursor c = null;
        try {
            c = getContentResolver().query(uri, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null);
            if (c != null && c.moveToFirst()) {
                String n = c.getString(0);
                if (n != null && !n.isEmpty()) return n;
            }
        } catch (Exception ignored) {
        } finally {
            if (c != null) c.close();
        }
        String seg = uri.getLastPathSegment();
        return seg == null ? "file.json" : seg;
    }

    @Override
    public void onBackPressed() {
        if (lockOverlay != null && lockOverlay.getVisibility() == View.VISIBLE) {
            finish();
            return;
        }
        if (pendingBackRunnable != null) {
            ui.removeCallbacks(pendingBackRunnable);
            pendingBackRunnable = null;
        }
        final int mySeq = ++backSeq;
        pendingBackRunnable = new Runnable() {
            @Override
            public void run() {
                if (mySeq == backSeq && !isFinishing()) finish();
            }
        };
        ui.postDelayed(pendingBackRunnable, 600);

        webView.evaluateJavascript(
                "(function(){var m=document.querySelector('.mask.show');"
                        + "if(m){m.classList.remove('show');return 'closed';}return 'none';})()",
                new ValueCallback<String>() {
                    @Override
                    public void onReceiveValue(String v) {
                        if (mySeq != backSeq) return;
                        if (pendingBackRunnable != null) {
                            ui.removeCallbacks(pendingBackRunnable);
                            pendingBackRunnable = null;
                        }
                        if (v != null && v.contains("closed")) return;
                        if (!isFinishing()) finish();
                    }
                });
    }

    private void evalJs(final String script) {
        ui.post(new Runnable() {
            @Override
            public void run() {
                if (webView != null && !isFinishing()) {
                    webView.evaluateJavascript(script, null);
                }
            }
        });
    }

    private void toastUi(final String msg) {
        ui.post(new Runnable() {
            @Override
            public void run() {
                if (!isFinishing()) Toast.makeText(MainActivity.this, msg, Toast.LENGTH_SHORT).show();
            }
        });
    }

    void showDialog(String msg, final JsResult result, boolean hasCancel) {
        AlertDialog.Builder b = new AlertDialog.Builder(MainActivity.this)
                .setMessage(msg)
                .setPositiveButton("确定", new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface d, int w) { result.confirm(); }
                })
                .setOnCancelListener(new DialogInterface.OnCancelListener() {
                    @Override public void onCancel(DialogInterface d) { result.cancel(); }
                });
        if (hasCancel) {
            b.setNegativeButton("取消", new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface d, int w) { result.cancel(); }
            });
        }
        b.show();
    }

    void showPromptDialog(String msg, String defaultVal, final JsPromptResult result) {
        final EditText input = new EditText(MainActivity.this);
        if (defaultVal != null) input.setText(defaultVal);
        new AlertDialog.Builder(MainActivity.this)
                .setMessage(msg)
                .setView(input)
                .setPositiveButton("确定", new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface d, int w) { result.confirm(input.getText().toString()); }
                })
                .setNegativeButton("取消", new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface d, int w) { result.cancel(); }
                })
                .setOnCancelListener(new DialogInterface.OnCancelListener() {
                    @Override public void onCancel(DialogInterface d) { result.cancel(); }
                })
                .show();
    }

    @Override
    protected void onDestroy() {
        if (pendingBackRunnable != null) ui.removeCallbacks(pendingBackRunnable);
        ui.removeCallbacksAndMessages(null);
        if (webView != null) {
            try { webView.destroy(); } catch (Exception ignored) {}
            webView = null;
        }
        super.onDestroy();
    }

    class Bridge {

        private AccountBinder binder;

        @JavascriptInterface
        public String loadData() {
            return Store.readDataFile(MainActivity.this);
        }

        @JavascriptInterface
        public boolean saveData(final String json) {
            boolean ok = Store.writeDataFile(MainActivity.this, json);
            if (ok) lastSeenDataVersion = Store.getDataVersion();
            return ok;
        }

        @JavascriptInterface
        public void syncServerTime() {
            TokenHelper.syncServerTime(new SteamClient.Callback() {
                @Override
                public void onDone(boolean ok, String diffStr) {
                    evalJs("window.NativeCallback && window.NativeCallback.onServerTime("
                            + ok + "," + diffStr + ")");
                }
            });
        }

        @JavascriptInterface
        public void backupNow() {
            Store.backupNowAsync(MainActivity.this, new Store.BackupCallback() {
                @Override
                public void onDone(boolean ok, String msg) {
                    evalJs("window.NativeCallback && window.NativeCallback.onBackupResult("
                            + ok + "," + JSONObject.quote(msg) + ")");
                }
            });
        }

        @JavascriptInterface
        public void testWebdav() {
            Store.testWebdavConnection(MainActivity.this, new Store.BackupCallback() {
                @Override
                public void onDone(boolean ok, String msg) {
                    evalJs("window.NativeCallback && window.NativeCallback.onWebdavTest("
                            + ok + "," + JSONObject.quote(msg) + ")");
                }
            });
        }

        @JavascriptInterface
        public void restoreBackup(final String password) {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    StringBuilder msg = new StringBuilder();
                    String downloaded = Store.davDownload(MainActivity.this, msg);
                    if (downloaded == null) {
                        evalJs("window.NativeCallback && window.NativeCallback.onRestoreResult(false,"
                                + JSONObject.quote(msg.length() == 0 ? "下载失败" : msg.toString()) + ")");
                        return;
                    }
                    StringBuilder err = new StringBuilder();
                    String data = Store.restoreFullBackup(MainActivity.this, downloaded, password, err);
                    if (data == null) {
                        String reason = err.length() == 0 ? "备份数据格式无法识别" : err.toString();
                        evalJs("window.NativeCallback && window.NativeCallback.onRestoreResult(false,"
                                + JSONObject.quote(reason) + ")");
                        return;
                    }
                    evalJs("window.NativeCallback && window.NativeCallback.onRestoreResult(true,"
                            + JSONObject.quote(data) + ")");
                }
            }).start();
        }

        @JavascriptInterface
        public String restoreLocalJson(String rawJson, String password) {
            StringBuilder err = new StringBuilder();
            String data = Store.restoreFullBackup(MainActivity.this, rawJson, password, err);
            JSONObject out = new JSONObject();
            try {
                if (data != null) {
                    out.put("ok", true);
                    out.put("data", data);
                } else {
                    out.put("ok", false);
                    out.put("error", err.length() == 0 ? "无法识别的备份格式" : err.toString());
                }
            } catch (Exception ignored) {}
            return out.toString();
        }

        @JavascriptInterface
        public String exportLocalBackup() {
            StringBuilder msg = new StringBuilder();
            boolean ok = Store.exportLocalBackup(MainActivity.this, msg);
            if (!ok) toastUi("导出失败: " + msg);
            return ok ? msg.toString() : "";
        }

        @JavascriptInterface
        public boolean shareLocalBackup() {
            StringBuilder msg = new StringBuilder();
            boolean ok = Store.shareLocalBackup(MainActivity.this, msg);
            if (!ok) toastUi("分享失败: " + msg);
            return ok;
        }

        @JavascriptInterface
        public boolean hasBackupPassword() {
            return Store.hasBackupPassword(MainActivity.this);
        }

        @JavascriptInterface
        public boolean setBackupPassword(String oldPass, String newPass) {
            String cur = Store.getBackupPassword(MainActivity.this);
            if (!cur.isEmpty() && !cur.equals(oldPass == null ? "" : oldPass)) {
                return false;
            }
            Store.saveBackupPassword(MainActivity.this, newPass);
            return true;
        }

        @JavascriptInterface
        public void setAutoBackup(final int hours) {
            Store.scheduleAutoBackup(MainActivity.this, hours);
        }

        @JavascriptInterface
        public String getMeta() {
            JSONObject o = new JSONObject();
            try {
                o.put("lastBackupTime", Store.prefs(MainActivity.this).getLong("lastBackupTime", 0L));
                o.put("interval", Store.readInterval(MainActivity.this));
                o.put("hasBackupPass", Store.hasBackupPassword(MainActivity.this));
                o.put("appLock", new JSONObject(AppLock.getConfigJson(MainActivity.this)));
            } catch (Exception ignored) {}
            return o.toString();
        }

        @JavascriptInterface
        public String setAppPin(String oldPin, String newPin) {
            String err = AppLock.setPin(MainActivity.this, oldPin, newPin);
            if (err == null) unlockedThisSession = true;
            return err == null ? "" : err;
        }

        @JavascriptInterface
        public String clearAppPin(String oldPin) {
            String err = AppLock.clearPin(MainActivity.this, oldPin);
            return err == null ? "" : err;
        }

        @JavascriptInterface
        public void setLockOptions(final boolean flagSecure, final int timeoutSec) {
            AppLock.setFlagSecure(MainActivity.this, flagSecure);
            AppLock.setTimeoutSec(MainActivity.this, timeoutSec);
            ui.post(new Runnable() {
                @Override public void run() { AppLock.applyWindowStyle(MainActivity.this); }
            });
        }

        @JavascriptInterface
        public void pickFile(final String purpose) {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    try {
                        pendingPickPurpose = purpose == null ? "" : purpose;
                        Intent it = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                        it.addCategory(Intent.CATEGORY_OPENABLE);
                        it.setType("*/*");
                        startActivityForResult(it, REQ_PICK_FILE);
                    } catch (Exception e) {
                        toastUi("无法打开文件选择器: " + e.getMessage());
                    }
                }
            });
        }

        @JavascriptInterface
        public String getSessionInfo(String acctId) {
            return SteamClient.sessionInfo(MainActivity.this, acctId);
        }

        @JavascriptInterface
        public void saveSession(String acctId, String sid, String sls) {
            SteamClient.saveSession(MainActivity.this, acctId, sid, sls);
        }

        @JavascriptInterface
        public void clearSession(String acctId) {
            SteamClient.clearSession(MainActivity.this, acctId);
        }

        @JavascriptInterface
        public void startRecovery(final String acctId, final String steamId) {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    Intent it = new Intent(MainActivity.this, RecoveryActivity.class);
                    it.putExtra(RecoveryActivity.EXTRA_ACCT_ID, acctId);
                    it.putExtra(RecoveryActivity.EXTRA_STEAM_ID, steamId == null ? "" : steamId.trim());
                    startActivity(it);
                }
            });
        }

        @JavascriptInterface
        public void startLogin(final String acctId, final String steamId) {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    Intent it = new Intent(MainActivity.this, LoginActivity.class);
                    it.putExtra(LoginActivity.EXTRA_ACCT_ID, acctId);
                    it.putExtra(LoginActivity.EXTRA_STEAM_ID, steamId == null ? "" : steamId.trim());
                    startActivity(it);
                }
            });
        }

        @JavascriptInterface
        public void startBuffLogin() {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    startActivity(new Intent(MainActivity.this, BuffLoginActivity.class));
                }
            });
        }

        @JavascriptInterface
        public void openAetherConsole(final String acctId) {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    Intent it = new Intent(MainActivity.this, AetherConsoleActivity.class);
                    it.putExtra(AetherConsoleActivity.EXTRA_ACCT_ID, acctId == null ? "" : acctId);
                    startActivity(it);
                }
            });
        }

        @JavascriptInterface
        public void startAetherEngine(final String acctId) {
            AetherService.startEngineService(MainActivity.this);
            new Thread(new Runnable() {
                @Override
                public void run() {
                    String res = AetherService.startEngineSync(MainActivity.this);
                    if (acctId != null && !acctId.isEmpty()) {
                        AetherService.syncAccountToAether(MainActivity.this, acctId);
                    }
                    evalJs("window.NativeCallback && window.NativeCallback.onAetherEngine(" + JSONObject.quote(res) + ")");
                }
            }).start();
        }

        @JavascriptInterface
        public void stopAetherEngine() {
            AetherService.stopEngineService(MainActivity.this);
            new Thread(new Runnable() {
                @Override
                public void run() {
                    String res = AetherService.stopEngineSync(MainActivity.this);
                    evalJs("window.NativeCallback && window.NativeCallback.onAetherEngine(" + JSONObject.quote(res) + ")");
                }
            }).start();
        }

        @JavascriptInterface
        public void getAetherOverview() {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    String res = AetherService.getSharedOverview(MainActivity.this);
                    evalJs("window.NativeCallback && window.NativeCallback.onAetherOverview(" + JSONObject.quote(res) + ")");
                }
            }).start();
        }

        @JavascriptInterface
        public void syncToAether(final String acctId) {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    String res = AetherService.syncAccountToAether(MainActivity.this, acctId);
                    evalJs("window.NativeCallback && window.NativeCallback.onAetherSync(" + JSONObject.quote(res) + ")");
                }
            }).start();
        }

        @JavascriptInterface
        public String getBuffSessionInfo() {
            return AetherService.getBuffSessionInfo(MainActivity.this);
        }

        @JavascriptInterface
        public void saveBuffSessionManual(final String cookies, final String ua) {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    String res = AetherService.saveBuffSession(MainActivity.this, cookies, ua);
                    evalJs("window.NativeCallback && window.NativeCallback.onBuffSaved(" + JSONObject.quote(res) + ")");
                }
            }).start();
        }

        @JavascriptInterface
        public void clearBuffSession() {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    AetherService.clearBuffSession(MainActivity.this);
                    evalJs("window.NativeCallback && window.NativeCallback.onBuffSaved(" + JSONObject.quote("{\"ok\":true,\"cleared\":true}") + ")");
                }
            }).start();
        }

        @JavascriptInterface
        public void getAetherDiagnostics() {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    String log = AetherService.getDiagnosticLog(MainActivity.this);
                    evalJs("window.NativeCallback && window.NativeCallback.onAetherDiagnostics(" + JSONObject.quote(log) + ")");
                }
            }).start();
        }

        @JavascriptInterface
        public void saveOfficialApiKeys(final String steamdtKey, final String csqaqToken, final String mode) {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    String res = AetherService.saveOfficialApiKeys(MainActivity.this, steamdtKey, csqaqToken, mode);
                    evalJs("window.NativeCallback && window.NativeCallback.onOfficialApiSaved(" + JSONObject.quote(res) + ")");
                }
            }).start();
        }

        @JavascriptInterface
        public void testOfficialApiKey(final String provider, final String apiKey) {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    String res = AetherService.testOfficialApiKey(MainActivity.this, provider, apiKey);
                    evalJs("window.NativeCallback && window.NativeCallback.onOfficialApiTested("
                            + JSONObject.quote(provider == null ? "" : provider) + ","
                            + JSONObject.quote(res) + ")");
                }
            }).start();
        }

        @JavascriptInterface
        public void bindCsqaqIp(final String csqaqToken) {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    String res = AetherService.bindCsqaqIp(MainActivity.this, csqaqToken);
                    evalJs("window.NativeCallback && window.NativeCallback.onCsqaqIpBound(" + JSONObject.quote(res) + ")");
                }
            }).start();
        }

        @JavascriptInterface
        public void openApiGuide(final String provider) {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    try {
                        Intent i = new Intent(MainActivity.this, ApiGuideActivity.class);
                        i.putExtra(ApiGuideActivity.EXTRA_PROVIDER, provider == null ? "both" : provider);
                        startActivity(i);
                    } catch (Exception e) {
                        toastUi("无法打开 API 引导向导: " + e.getMessage());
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
                        toastUi("无法打开浏览器，请手动访问: " + url);
                    }
                }
            });
        }

        @JavascriptInterface
        public String exportAetherBundle(String payload) {
            StringBuilder msg = new StringBuilder();
            boolean ok = AetherClient.exportBundle(MainActivity.this, payload, msg);
            if (!ok) toastUi("导出失败: " + msg);
            return ok ? msg.toString() : "";
        }

        @JavascriptInterface
        public boolean shareAetherBundle(String payload) {
            StringBuilder msg = new StringBuilder();
            boolean ok = AetherClient.shareBundle(MainActivity.this, payload, msg);
            if (!ok) toastUi("分享失败: " + msg);
            return ok;
        }

        @JavascriptInterface
        public String exportMaFile(String acctJson) {
            StringBuilder msg = new StringBuilder();
            boolean ok = AetherClient.exportMaFile(MainActivity.this, acctJson, msg);
            if (!ok) toastUi("导出失败: " + msg);
            return ok ? msg.toString() : "";
        }

        @JavascriptInterface
        public boolean shareMaFile(String acctJson) {
            StringBuilder msg = new StringBuilder();
            boolean ok = AetherClient.shareMaFile(MainActivity.this, acctJson, msg);
            if (!ok) toastUi("分享失败: " + msg);
            return ok;
        }

        @JavascriptInterface
        public void getConfirmations(String acctId) {
            SteamClient.getConfirmations(MainActivity.this, acctId, new SteamClient.Callback() {
                @Override
                public void onDone(boolean ok, String data) {
                    evalJs("window.NativeCallback && window.NativeCallback.onConfirmations("
                            + ok + "," + JSONObject.quote(data) + ")");
                }
            });
        }

        @JavascriptInterface
        public void handleConfirmation(String acctId, String id, String nonce, boolean accept) {
            SteamClient.handleConfirmation(MainActivity.this, acctId, id, nonce, accept,
                    new SteamClient.Callback() {
                        @Override
                        public void onDone(boolean ok, String msg) {
                            evalJs("window.NativeCallback && window.NativeCallback.onHandleResult("
                                    + ok + "," + JSONObject.quote(msg) + ")");
                        }
                    });
        }

        @JavascriptInterface
        public void handleBatch(String acctId, String items, boolean accept) {
            SteamClient.handleBatch(MainActivity.this, acctId, items, accept,
                    new SteamClient.Callback() {
                        @Override
                        public void onDone(boolean ok, String msg) {
                            evalJs("window.NativeCallback && window.NativeCallback.onBatchResult("
                                    + ok + "," + JSONObject.quote(msg) + ")");
                        }
                    });
        }

        private void binderResult(boolean ok, String json) {
            evalJs("window.NativeCallback && window.NativeCallback.onBindResult("
                    + ok + "," + JSONObject.quote(json) + ")");
        }

        @JavascriptInterface
        public void bindStart(String account, String password) {
            binder = new AccountBinder(new AccountBinder.Callback() {
                @Override
                public void onDone(boolean ok, String json) {
                    binderResult(ok, json);
                }
            });
            binder.login(account, password);
        }

        @JavascriptInterface
        public void bindCode(String code, int codeType) {
            if (binder != null) binder.submitCode(code, codeType);
            else binderResult(false, "会话已失效，请重新开始");
        }

        @JavascriptInterface
        public void bindSms(String smsCode, String sharedSecret) {
            if (binder != null) binder.finalizeWithSms(smsCode, sharedSecret);
            else binderResult(false, "会话已失效，请重新开始");
        }

        @JavascriptInterface
        public void bindRemoveAndRebind(String revocationCode) {
            if (binder != null) binder.removeAuthenticatorAndRebind(revocationCode);
            else binderResult(false, "会话已失效，请重新登录");
        }

        @JavascriptInterface
        public void bindRetryCreate() {
            if (binder != null) binder.retryCreateAuthenticator();
            else binderResult(false, "会话已失效，请重新登录");
        }

        @JavascriptInterface
        public void copyText(final String text) {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    try {
                        ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                        cm.setPrimaryClip(ClipData.newPlainText("code", text));
                        Toast.makeText(MainActivity.this, "已复制", Toast.LENGTH_SHORT).show();
                    } catch (Exception ignored) {}
                }
            });
        }

        @JavascriptInterface
        public void toast(final String s) {
            toastUi(s);
        }

        @JavascriptInterface
        public void logClientError(final String tag, final String msg) {
            AppLogger.log(MainActivity.this, "ERROR", (tag == null || tag.isEmpty()) ? "MainUI" : tag, msg);
        }

        @JavascriptInterface
        public void exportFullErrorLogs() {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    try {
                        final String report = AppLogger.buildFullDiagnosticReport(MainActivity.this);
                        String ts = new SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(new Date());
                        final String fname = "aetherguard_error_report_" + ts + ".txt";
                        ui.post(new Runnable() {
                            @Override
                            public void run() {
                                try {
                                    pendingSaveDiagContent = report;
                                    pendingSaveDiagFilename = fname;
                                    Intent it = new Intent(Intent.ACTION_CREATE_DOCUMENT);
                                    it.addCategory(Intent.CATEGORY_OPENABLE);
                                    it.setType("text/plain");
                                    it.putExtra(Intent.EXTRA_TITLE, fname);
                                    startActivityForResult(it, REQ_SAVE_DIAG);
                                } catch (Exception e) {
                                    pendingSaveDiagContent = null;
                                    toastUi("无法打开文件保存器: " + e.getMessage());
                                }
                            }
                        });
                    } catch (Throwable t) {
                        toastUi("构建错误日志失败: " + t.getMessage());
                    }
                }
            }).start();
        }

        @JavascriptInterface
        public void shareFullErrorLogs() {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    final String report = AppLogger.buildFullDiagnosticReport(MainActivity.this);
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            StringBuilder err = new StringBuilder();
                            if (!AppLogger.shareDiagnosticReport(MainActivity.this, report, err)) {
                                toastUi("分享失败: " + err);
                            }
                        }
                    });
                }
            }).start();
        }

        @JavascriptInterface
        public void copyFullErrorLogs() {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    final String report = AppLogger.buildFullDiagnosticReport(MainActivity.this);
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            try {
                                ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                                cm.setPrimaryClip(ClipData.newPlainText("aetherguard_diag", report));
                                Toast.makeText(MainActivity.this, "已复制完整错误诊断报告（已自动脱敏）", Toast.LENGTH_SHORT).show();
                            } catch (Exception e) {
                                toastUi("复制失败: " + e.getMessage());
                            }
                        }
                    });
                }
            }).start();
        }

        @JavascriptInterface
        public boolean hasNotificationPermission() {
            return isNotificationPermissionGranted();
        }

        @JavascriptInterface
        public void requestNotificationPermission() {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    requestNotificationPermissionIfNeeded(true);
                }
            });
        }

        @JavascriptInterface
        public void openNotificationSettings() {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    openAppNotificationSettings();
                }
            });
        }

        @JavascriptInterface
        public void sendTestNotification() {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    AetherService.postSystemAlert(
                            MainActivity.this,
                            "AetherGuard · 通知测试成功",
                            "系统弹窗通知已就绪！任务完成、报价收货、Steam 令牌确认、7 天保护到期及交易撤回都会第一时间弹窗提醒。",
                            "aetherguard://console"
                    );
                    toastUi("已发送测试通知，请查看顶部通知栏");
                }
            });
        }
    }
}
