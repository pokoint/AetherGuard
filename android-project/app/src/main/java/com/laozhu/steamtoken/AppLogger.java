package com.laozhu.steamtoken;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.net.Uri;
import android.os.Build;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Arrays;
import java.util.Comparator;
import java.util.Date;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.regex.Pattern;

/**
 * 全应用统一错误收集与诊断日志打包器：
 * 收集 Android 原生异常、WebView 前端报错、WebDAV/令牌操作错误及 AetherSwap Python 引擎日志，
 * 并在导出前执行凭证与密钥脱敏处理。
 */
public final class AppLogger {

    private static final String LOG_FILE = "app_error_log.txt";
    private static final long MAX_LOG_BYTES = 512L * 1024L;
    private static final Object FILE_LOCK = new Object();
    private static final AtomicBoolean HANDLER_INSTALLED = new AtomicBoolean(false);

    private static final Pattern COOKIE_VAL_RE = Pattern.compile(
            "(?i)(steamLoginSecure|sessionid|session|csrf_token|steamMachineAuth\\d+)=([^;\\s\"'&]+)");
    private static final Pattern JSON_SECRET_RE = Pattern.compile(
            "(?i)(\"(?:shared_secret|identity_secret|revocation_code|webdavPass|api_key|apiKey|ApiToken|csqaq_api_token|steamdt_api_key|password|token|cookies|pass)\"\\s*:\\s*\")([^\"]+)(\")");
    private static final Pattern AUTH_HEADER_RE = Pattern.compile(
            "(?i)(Authorization\\s*[:=]\\s*(?:Basic|Bearer)\\s+)([A-Za-z0-9+/=._-]+)");

    private AppLogger() {}

    public static void init(final Context c) {
        if (c == null) return;
        final Context appCtx = c.getApplicationContext();
        if (HANDLER_INSTALLED.compareAndSet(false, true)) {
            final Thread.UncaughtExceptionHandler prev = Thread.getDefaultUncaughtExceptionHandler();
            Thread.setDefaultUncaughtExceptionHandler(new Thread.UncaughtExceptionHandler() {
                @Override
                public void uncaughtException(Thread t, Throwable e) {
                    try {
                        error(appCtx, "CRASH/" + (t != null ? t.getName() : "?"), "Uncaught exception", e);
                    } catch (Throwable ignored) {}
                    if (prev != null) prev.uncaughtException(t, e);
                }
            });
            log(appCtx, "INFO", "Lifecycle", "App initialized (" + deviceSummary(appCtx) + ")");
        }
    }

    public static void log(Context c, String level, String tag, String msg) {
        if (c == null) return;
        String cleanMsg = sanitize(msg == null ? "" : msg);
        String ts = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(new Date());
        String line = ts + " [" + (level == null ? "INFO" : level.toUpperCase(Locale.US)) + "] ["
                + (tag == null ? "App" : tag) + "] " + cleanMsg + "\n";
        synchronized (FILE_LOCK) {
            try {
                File f = new File(c.getFilesDir(), LOG_FILE);
                if (f.exists() && f.length() > MAX_LOG_BYTES) {
                    trimHalfLocked(f);
                }
                FileOutputStream fos = new FileOutputStream(f, true);
                try {
                    fos.write(line.getBytes(StandardCharsets.UTF_8));
                    fos.flush();
                } finally {
                    fos.close();
                }
            } catch (Throwable ignored) {}
        }
    }

    public static void error(Context c, String tag, String msg, Throwable t) {
        StringBuilder sb = new StringBuilder();
        if (msg != null && !msg.isEmpty()) sb.append(msg);
        if (t != null) {
            if (sb.length() > 0) sb.append(" | ");
            sb.append(t.getClass().getSimpleName());
            if (t.getMessage() != null) sb.append(": ").append(t.getMessage());
            sb.append('\n').append(Log.getStackTraceString(t));
        }
        log(c, "ERROR", tag, sb.toString());
    }

    private static void trimHalfLocked(File f) {
        try {
            byte[] all = readBytes(f);
            if (all.length <= MAX_LOG_BYTES) return;
            int start = all.length / 2;
            while (start < all.length && all[start] != '\n') start++;
            if (start < all.length - 1) start++;
            FileOutputStream fos = new FileOutputStream(f, false);
            try {
                fos.write("--- [truncated older logs] ---\n".getBytes(StandardCharsets.UTF_8));
                fos.write(all, start, all.length - start);
                fos.flush();
            } finally {
                fos.close();
            }
        } catch (Throwable ignored) {}
    }

    public static String sanitize(String raw) {
        if (raw == null || raw.isEmpty()) return "";
        String out = COOKIE_VAL_RE.matcher(raw).replaceAll("$1=[REDACTED]");
        out = JSON_SECRET_RE.matcher(out).replaceAll("$1[REDACTED]$3");
        out = AUTH_HEADER_RE.matcher(out).replaceAll("$1[REDACTED]");
        return out;
    }

    private static String deviceSummary(Context c) {
        String ver = "unknown";
        int code = 0;
        try {
            PackageInfo pi = c.getPackageManager().getPackageInfo(c.getPackageName(), 0);
            ver = String.valueOf(pi.versionName);
            code = pi.versionCode;
        } catch (Throwable ignored) {}
        return "ver=" + ver + "(" + code + "), Android " + Build.VERSION.RELEASE
                + " (SDK " + Build.VERSION.SDK_INT + "), " + Build.MANUFACTURER + " " + Build.MODEL;
    }

    public static String buildFullDiagnosticReport(Context c) {
        StringBuilder sb = new StringBuilder();
        String now = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(new Date());
        sb.append("============================================================\n");
        sb.append("AetherGuard 诊断与错误日志报告（已自动脱敏敏感凭证）\n");
        sb.append("生成时间: ").append(now).append('\n');
        sb.append("设备环境: ").append(deviceSummary(c)).append('\n');
        sb.append("AetherSwap 引擎运行状态: ").append(AetherService.isEngineRunning() ? "运行中" : "未启动").append('\n');
        sb.append("============================================================\n\n");

        sb.append("[1/3] Android 原生 / WebView / WebDAV 错误日志\n");
        sb.append("------------------------------------------------------------\n");
        synchronized (FILE_LOCK) {
            File f = new File(c.getFilesDir(), LOG_FILE);
            if (f.exists() && f.length() > 0) {
                try {
                    sb.append(new String(readBytes(f), StandardCharsets.UTF_8)).append('\n');
                } catch (Throwable t) {
                    sb.append("(读取本地日志文件失败: ").append(t.getMessage()).append(")\n");
                }
            } else {
                sb.append("(暂无原生/WebView 错误记录)\n");
            }
        }

        sb.append("\n[2/3] AetherService 启动与桥接诊断\n");
        sb.append("------------------------------------------------------------\n");
        try {
            sb.append(AetherService.getDiagnosticLog(c)).append('\n');
        } catch (Throwable t) {
            sb.append("(读取桥接诊断失败: ").append(t.getMessage()).append(")\n");
        }

        sb.append("\n[3/3] AetherSwap Python 引擎运行日志与异常摘要\n");
        sb.append("------------------------------------------------------------\n");
        appendAetherBackendLogs(c, sb);

        return sanitize(sb.toString());
    }

    private static void appendAetherBackendLogs(Context c, StringBuilder sb) {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL("http://127.0.0.1:" + AetherService.PORT + "/api/log?since=0").openConnection();
            conn.setConnectTimeout(1500);
            conn.setReadTimeout(2000);
            if (conn.getResponseCode() == 200) {
                ByteArrayOutputStream bos = new ByteArrayOutputStream();
                InputStream is = conn.getInputStream();
                try {
                    byte[] buf = new byte[4096];
                    int n;
                    while ((n = is.read(buf)) > 0) bos.write(buf, 0, n);
                } finally {
                    is.close();
                }
                JSONObject jo = new JSONObject(bos.toString("UTF-8"));
                JSONArray lines = jo.optJSONArray("lines");
                if (lines != null && lines.length() > 0) {
                    StringBuilder errs = new StringBuilder();
                    StringBuilder tail = new StringBuilder();
                    SimpleDateFormat fmt = new SimpleDateFormat("HH:mm:ss", Locale.US);
                    int startTail = Math.max(0, lines.length() - 350);
                    for (int i = 0; i < lines.length(); i++) {
                        JSONObject item = lines.optJSONObject(i);
                        if (item == null) continue;
                        String lvl = item.optString("level", "info").toLowerCase(Locale.US);
                        String msg = item.optString("msg", "");
                        double tsVal = item.optDouble("t", 0.0);
                        String tStr = tsVal > 0 ? fmt.format(new Date((long) (tsVal * 1000L))) : "--:--:--";
                        String line = tStr + " [" + lvl + "] " + msg + "\n";
                        if ("error".equals(lvl) || "warn".equals(lvl) || "warning".equals(lvl)) {
                            errs.append(line);
                        }
                        if (i >= startTail) {
                            tail.append(line);
                        }
                    }
                    sb.append("--- 错误与警告汇总 ---\n");
                    sb.append(errs.length() > 0 ? errs.toString() : "(本轮运行无 error/warn)\n");
                    sb.append("\n--- 最近日志（最多 350 行） ---\n");
                    sb.append(tail.toString());
                    return;
                }
            }
        } catch (Throwable ignored) {
        } finally {
            if (conn != null) conn.disconnect();
        }

        // 回退：从持久化目录读取最新的已导出日志
        try {
            File logsDir = new File(new File(AetherService.getDataDir(c), "config"), "logs");
            File[] files = logsDir.exists() ? logsDir.listFiles() : null;
            if (files != null && files.length > 0) {
                Arrays.sort(files, new Comparator<File>() {
                    @Override
                    public int compare(File a, File b) {
                        return Long.compare(b.lastModified(), a.lastModified());
                    }
                });
                sb.append("(引擎当前未监听端口，已读取最近持久化日志: ").append(files[0].getName()).append(")\n");
                sb.append(new String(readBytes(files[0]), StandardCharsets.UTF_8)).append('\n');
                return;
            }
        } catch (Throwable ignored) {}
        sb.append("(引擎尚未运行且无持久化后端日志)\n");
    }

    private static byte[] readBytes(File f) throws Exception {
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        FileInputStream fis = new FileInputStream(f);
        try {
            byte[] buf = new byte[4096];
            int n;
            while ((n = fis.read(buf)) > 0) bos.write(buf, 0, n);
            return bos.toByteArray();
        } finally {
            fis.close();
        }
    }

    public static boolean shareDiagnosticReport(Activity act, String report, StringBuilder errOut) {
        try {
            String ts = new SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(new Date());
            String fname = "aetherguard_error_report_" + ts + ".txt";
            Uri uri = ShareProvider.stageAndGetUri(act, fname, report.getBytes(StandardCharsets.UTF_8));
            Intent send = new Intent(Intent.ACTION_SEND);
            send.setType("text/plain");
            send.putExtra(Intent.EXTRA_STREAM, uri);
            send.putExtra(Intent.EXTRA_SUBJECT, "AetherGuard 诊断与错误日志 " + ts);
            send.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            act.startActivity(Intent.createChooser(send, "分享错误诊断日志"));
            return true;
        } catch (Throwable t) {
            if (errOut != null) errOut.append(t.getMessage() == null ? "分享失败" : t.getMessage());
            return false;
        }
    }
}
