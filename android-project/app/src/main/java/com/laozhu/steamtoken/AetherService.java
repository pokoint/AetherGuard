package com.laozhu.steamtoken;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.content.res.AssetManager;
import android.net.Uri;
import android.os.Build;
import android.os.IBinder;
import android.util.Log;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;

/**
 * 内嵌 AetherSwap 引擎前台常驻服务 + Chaquopy 进程内双向同步门面。
 * - 负责初始化 Python 运行时与释放 web/flags/images 静态资源
 * - 后台运行 uvicorn (127.0.0.1:28472) 并维护 ForegroundService 通知栏
 * - 将 AetherSwap 付款/成交提醒转成原生 Android 通知
 * - 提供进程内同步/快照导出导入方法供 MainActivity、LoginActivity、BuffLoginActivity、Store 调用
 */
public class AetherService extends Service {

    public static final String ACTION_START = "com.laozhu.steamtoken.AETHER_START";
    public static final String ACTION_STOP = "com.laozhu.steamtoken.AETHER_STOP";
    public static final int PORT = 28472;

    private static final String CH_SERVICE = "aether_service";
    private static final String CH_ALERT = "aether_alert_v2";
    private static final String PREFS_BUFF = "buff_web_session";
    private static final String PREFS_STEAM = "steam_web_session";
    private static final String ASSET_VER_PREF = "aether_static_ver";
    private static final int STATIC_VERSION = 15;
    private static final java.util.concurrent.atomic.AtomicInteger ALERT_NOTIF_SEQ =
            new java.util.concurrent.atomic.AtomicInteger(4000);

    private static final Object PY_LOCK = new Object();
    private static final Object DIAG_LOCK = new Object();
    private static final List<String> DIAG_LOGS = new ArrayList<>();
    private static final int MAX_DIAG_LOGS = 60;
    private static volatile boolean notifierRegistered = false;
    private static volatile boolean cookieSyncRegistered = false;

    public interface NotifyCallback {
        void onNotify(String title, String body, String url);
    }

    public interface CookieSyncCallback {
        void onCookiesUpdated();
    }

    public static void appendDiag(String msg) {
        if (msg == null || msg.trim().isEmpty()) return;
        String ts = new SimpleDateFormat("HH:mm:ss", Locale.US).format(new Date());
        String line = "[" + ts + "] " + msg.trim();
        synchronized (DIAG_LOCK) {
            DIAG_LOGS.add(line);
            while (DIAG_LOGS.size() > MAX_DIAG_LOGS) {
                DIAG_LOGS.remove(0);
            }
        }
    }

    public static String getDiagnosticLog(Context c) {
        StringBuilder sb = new StringBuilder();
        sb.append("=== Java 侧日志 ===\n");
        synchronized (DIAG_LOCK) {
            if (DIAG_LOGS.isEmpty()) {
                sb.append("(暂无异常记录)\n");
            } else {
                for (String s : DIAG_LOGS) {
                    sb.append(s).append('\n');
                }
            }
        }
        sb.append("\n=== Python 侧日志 ===\n");
        try {
            if (Python.isStarted()) {
                PyObject mod = Python.getInstance().getModule("android_bridge");
                sb.append(mod.callAttr("get_diagnostics").toString()).append('\n');
            } else {
                sb.append("(Python 运行时尚未启动)\n");
            }
        } catch (Throwable t) {
            sb.append("读取 Python 日志失败: ").append(formatThrowable(t)).append('\n');
        }
        return sb.toString();
    }

    public static boolean isJsonOk(String json) {
        if (json == null || json.trim().isEmpty()) return false;
        try {
            return new JSONObject(json).optBoolean("ok", false);
        } catch (Exception e) {
            return false;
        }
    }

    public static String extractJsonError(String json) {
        if (json == null || json.trim().isEmpty()) return "返回为空";
        try {
            JSONObject jo = new JSONObject(json);
            String err = jo.optString("error", "");
            if (!err.isEmpty()) return err;
        } catch (Exception ignored) {}
        return json;
    }

    private static String formatThrowable(Throwable t) {
        if (t == null) return "Unknown error";
        String msg = t.getMessage();
        String cls = t.getClass().getSimpleName();
        return (msg == null || msg.trim().isEmpty()) ? cls : (cls + ": " + msg.trim());
    }

    private static String failJson(Throwable t) {
        String err = formatThrowable(t);
        appendDiag(err + "\n" + Log.getStackTraceString(t));
        try {
            return new JSONObject().put("ok", false).put("error", err).toString();
        } catch (Exception e) {
            return "{\"ok\":false,\"error\":" + JSONObject.quote(err) + "}";
        }
    }

    public static void startEngineService(Context c) {
        try {
            Intent it = new Intent(c, AetherService.class);
            it.setAction(ACTION_START);
            if (Build.VERSION.SDK_INT >= 26) {
                c.startForegroundService(it);
            } else {
                c.startService(it);
            }
        } catch (Throwable t) {
            appendDiag("startEngineService error: " + formatThrowable(t));
        }
    }

    public static void stopEngineService(Context c) {
        Intent it = new Intent(c, AetherService.class);
        it.setAction(ACTION_STOP);
        c.startService(it);
    }

    public static File getDataDir(Context c) {
        File d = new File(c.getFilesDir(), "aetherswap_data");
        if (!d.exists()) d.mkdirs();
        return d;
    }

    public static File getStaticDir(Context c) {
        File d = new File(c.getFilesDir(), "aetherswap_static");
        if (!d.exists()) d.mkdirs();
        return d;
    }

    private static void ensureStaticExtracted(Context c) {
        SharedPreferences sp = Store.prefs(c);
        File staticDir = getStaticDir(c);
        File indexFile = new File(staticDir, "web/index.html");
        if (sp.getInt(ASSET_VER_PREF, 0) == STATIC_VERSION && indexFile.exists()) {
            return;
        }
        try {
            copyAssetDir(c.getAssets(), "aether_static", staticDir);
            if (indexFile.exists()) {
                sp.edit().putInt(ASSET_VER_PREF, STATIC_VERSION).apply();
                appendDiag("aether_static extracted ok");
            } else {
                appendDiag("ensureStaticExtracted warning: web/index.html missing after copy");
            }
        } catch (Exception e) {
            appendDiag("ensureStaticExtracted error: " + formatThrowable(e) + "\n" + Log.getStackTraceString(e));
        }
    }

    private static void copyAssetDir(AssetManager am, String assetPath, File dstDir) throws Exception {
        String[] list = am.list(assetPath);
        if (list == null || list.length == 0) {
            // 文件
            File parent = dstDir.getParentFile();
            if (parent != null && !parent.exists()) parent.mkdirs();
            InputStream is = am.open(assetPath);
            try {
                FileOutputStream fos = new FileOutputStream(dstDir);
                try {
                    byte[] buf = new byte[8192];
                    int n;
                    while ((n = is.read(buf)) > 0) fos.write(buf, 0, n);
                    fos.flush();
                } finally {
                    fos.close();
                }
            } finally {
                is.close();
            }
            return;
        }
        if (!dstDir.exists()) dstDir.mkdirs();
        for (String child : list) {
            copyAssetDir(am, assetPath + "/" + child, new File(dstDir, child));
        }
    }

    private static PyObject bridge(final Context c) {
        synchronized (PY_LOCK) {
            ensureStaticExtracted(c);
            if (!Python.isStarted()) {
                Python.start(new AndroidPlatform(c.getApplicationContext()));
                appendDiag("Chaquopy Python started");
            }
            PyObject mod = Python.getInstance().getModule("android_bridge");
            mod.callAttr("configure_env",
                    getDataDir(c).getAbsolutePath(),
                    getStaticDir(c).getAbsolutePath());
            if (!notifierRegistered) {
                notifierRegistered = true;
                final Context appCtx = c.getApplicationContext();
                try {
                    mod.callAttr("register_android_notifier", new NotifyCallback() {
                        @Override
                        public void onNotify(String title, String body, String url) {
                            postAlertNotification(appCtx, title, body, url);
                        }
                    });
                } catch (Exception e) {
                    appendDiag("register_android_notifier error: " + formatThrowable(e));
                }
            }
            if (!cookieSyncRegistered) {
                cookieSyncRegistered = true;
                final Context appCtx = c.getApplicationContext();
                try {
                    mod.callAttr("register_cookie_sync_callback", new CookieSyncCallback() {
                        @Override
                        public void onCookiesUpdated() {
                            syncCookiesFromAether(appCtx);
                        }
                    });
                } catch (Exception e) {
                    appendDiag("register_cookie_sync_callback error: " + formatThrowable(e));
                }
            }
            return mod;
        }
    }

    public static String startEngineSync(Context c) {
        try {
            PyObject r = bridge(c).callAttr("start_server",
                    getDataDir(c).getAbsolutePath(),
                    getStaticDir(c).getAbsolutePath(),
                    PORT);
            String out = r.toString();
            if (!isJsonOk(out)) {
                appendDiag("startEngineSync failed: " + out);
            }
            return out;
        } catch (Throwable t) {
            return failJson(t);
        }
    }

    public static String stopEngineSync(Context c) {
        try {
            if (!Python.isStarted()) return "{\"ok\":true}";
            return bridge(c).callAttr("stop_server").toString();
        } catch (Throwable t) {
            return failJson(t);
        }
    }

    public static boolean isEngineRunning() {
        try {
            if (!Python.isStarted()) return false;
            return Python.getInstance().getModule("android_bridge").callAttr("is_running").toBoolean();
        } catch (Throwable t) {
            return false;
        }
    }

    public static String getSharedOverview(Context c) {
        try {
            return bridge(c).callAttr("get_shared_overview",
                    getDataDir(c).getAbsolutePath(),
                    getStaticDir(c).getAbsolutePath()).toString();
        } catch (Throwable t) {
            String err = formatThrowable(t);
            appendDiag("getSharedOverview error: " + err + "\n" + Log.getStackTraceString(t));
            try {
                return new JSONObject()
                        .put("ok", false)
                        .put("running", false)
                        .put("port", PORT)
                        .put("error", err)
                        .toString();
            } catch (Exception e) {
                return "{\"ok\":false,\"running\":false,\"error\":" + JSONObject.quote(err) + "}";
            }
        }
    }

    /** 将 Steam令牌里某个账号的密钥/Steam会话/本机BUFF会话一键同步进内嵌 AetherSwap */
    public static String syncAccountToAether(Context c, String acctId) {
        try {
            JSONObject acct = findAccountById(c, acctId);
            if (acct == null) acct = findFirstAccount(c);
            if (acct == null) return "{\"ok\":false,\"error\":\"请先在令牌页添加一个账号\"}";

            String realId = acct.optString("id", "");
            SharedPreferences spSteam = c.getSharedPreferences(PREFS_STEAM, Context.MODE_PRIVATE);
            String sid = spSteam.getString("sid_" + realId, "").trim();
            String sls = spSteam.getString("sls_" + realId, "").trim();
            String steamCountry = spSteam.getString("sc_" + realId, "").trim();
            String storeSls = spSteam.getString("store_sls_" + realId, "").trim();
            String refreshSls = spSteam.getString("refresh_" + realId, "").trim();

            SharedPreferences spBuff = c.getSharedPreferences(PREFS_BUFF, Context.MODE_PRIVATE);
            String buffCk = spBuff.getString("cookies", "").trim();
            String buffUa = spBuff.getString("ua", "").trim();

            String out = bridge(c).callAttr("sync_from_steamtoken",
                    getDataDir(c).getAbsolutePath(),
                    getStaticDir(c).getAbsolutePath(),
                    acct.toString(), sid, sls, buffCk, buffUa, steamCountry, storeSls, refreshSls).toString();
            if (!isJsonOk(out)) {
                appendDiag("syncAccountToAether failed: " + out);
            }
            return out;
        } catch (Throwable t) {
            return failJson(t);
        }
    }

    /** 将内嵌 AetherSwap 中最新刷新/手填的 Steam & BUFF Cookie 反向同步回 Steam令牌 SharedPreferences */
    public static String syncCookiesFromAether(Context c) {
        try {
            if (!Python.isStarted()) {
                return "{\"ok\":false,\"error\":\"Python 未启动\"}";
            }
            PyObject mod = Python.getInstance().getModule("android_bridge");
            String raw = mod.callAttr("export_active_cookies",
                    getDataDir(c).getAbsolutePath(),
                    getStaticDir(c).getAbsolutePath()).toString();
            JSONObject jo = new JSONObject(raw);
            if (!jo.optBoolean("ok", false)) return raw;

            String steamId = jo.optString("steam_id", "").trim();
            String sid = jo.optString("session_id", "").trim();
            String sls = jo.optString("steam_login_secure", "").trim();
            String sc = jo.optString("steam_country", "").trim();
            String stSls = jo.optString("store_steam_login_secure", "").trim();
            String refreshSls = jo.optString("steam_refresh_token", "").trim();
            String buffCk = jo.optString("buff_cookies", "").trim();
            String buffUa = jo.optString("buff_ua", "").trim();

            if (!sid.isEmpty() && !sls.isEmpty()) {
                JSONObject acct = null;
                try {
                    JSONArray arr = new JSONObject(Store.readDataFile(c)).optJSONArray("accounts");
                    if (arr != null && arr.length() > 0) {
                        for (int i = 0; i < arr.length(); i++) {
                            JSONObject a = arr.optJSONObject(i);
                            if (a != null && !steamId.isEmpty() && steamId.equals(a.optString("steamid", "").trim())) {
                                acct = a;
                                break;
                            }
                        }
                        if (acct == null) acct = arr.optJSONObject(0);
                    }
                } catch (Exception ignored) {}
                if (acct != null) {
                    String realId = acct.optString("id", "").trim();
                    if (!realId.isEmpty()) {
                        SharedPreferences spSteam = c.getSharedPreferences(PREFS_STEAM, Context.MODE_PRIVATE);
                        String prevSls = spSteam.getString("sls_" + realId, "").trim();
                        long newExp = jwtExpSeconds(sls);
                        long oldExp = jwtExpSeconds(prevSls);
                        SharedPreferences.Editor ed = spSteam.edit();
                        if (prevSls.isEmpty() || newExp <= 0 || oldExp <= 0 || newExp >= oldExp) {
                            ed.putString("sid_" + realId, sid);
                            ed.putString("sls_" + realId, sls);
                        }
                        if (!sc.isEmpty()) ed.putString("sc_" + realId, sc);
                        if (!stSls.isEmpty()) ed.putString("store_sls_" + realId, stSls);
                        if (!refreshSls.isEmpty()) ed.putString("refresh_" + realId, refreshSls);
                        ed.apply();
                    }
                }
            }

            if (!buffCk.isEmpty() && buffCk.contains("session=")) {
                SharedPreferences.Editor bed = c.getSharedPreferences(PREFS_BUFF, Context.MODE_PRIVATE).edit();
                bed.putString("cookies", buffCk);
                if (!buffUa.isEmpty()) bed.putString("ua", buffUa);
                bed.apply();
            }
            return "{\"ok\":true}";
        } catch (Throwable t) {
            return failJson(t);
        }
    }

    private static long jwtExpSeconds(String token) {
        if (token == null || token.trim().isEmpty()) return 0L;
        try {
            String raw = token.trim();
            if (raw.contains("%7C") || raw.contains("%7c")) {
                raw = java.net.URLDecoder.decode(raw, "UTF-8");
            }
            int sep = raw.indexOf("||");
            if (sep >= 0) raw = raw.substring(sep + 2);
            String[] parts = raw.split("\\.");
            if (parts.length < 2) return 0L;
            String payload = parts[1].replace('-', '+').replace('_', '/');
            while (payload.length() % 4 != 0) payload += "=";
            byte[] bytes = android.util.Base64.decode(payload, android.util.Base64.DEFAULT);
            return new JSONObject(new String(bytes, java.nio.charset.StandardCharsets.UTF_8)).optLong("exp", 0L);
        } catch (Exception e) {
            return 0L;
        }
    }

    public static void updateForegroundNotification(Context c, String title, String body) {
        try {
            ensureChannels(c);
            Intent consoleIt = new Intent(c, AetherConsoleActivity.class);
            consoleIt.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP);
            int piFlags = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= 23) piFlags |= PendingIntent.FLAG_IMMUTABLE;
            PendingIntent pi = PendingIntent.getActivity(c, 3001, consoleIt, piFlags);

            Notification.Builder nb = Build.VERSION.SDK_INT >= 26
                    ? new Notification.Builder(c, CH_SERVICE)
                    : new Notification.Builder(c);
            nb.setSmallIcon(R.mipmap.ic_launcher)
                    .setContentTitle(title == null || title.isEmpty() ? "AetherSwap 本地引擎运行中" : title)
                    .setContentText(body == null ? "" : body)
                    .setContentIntent(pi)
                    .setOngoing(true)
                    .setOnlyAlertOnce(true);
            NotificationManager nm = (NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) nm.notify(101, nb.build());
        } catch (Exception ignored) {}
    }

    public static String saveBuffSession(Context c, String cookies, String ua) {
        c.getSharedPreferences(PREFS_BUFF, Context.MODE_PRIVATE).edit()
                .putString("cookies", cookies == null ? "" : cookies.trim())
                .putString("ua", ua == null ? "" : ua.trim())
                .apply();
        try {
            String out = bridge(c).callAttr("save_buff_cookies",
                    getDataDir(c).getAbsolutePath(),
                    getStaticDir(c).getAbsolutePath(),
                    cookies == null ? "" : cookies.trim(),
                    ua == null ? "" : ua.trim()).toString();
            if (!isJsonOk(out)) {
                appendDiag("saveBuffSession failed: " + out);
            }
            return out;
        } catch (Throwable t) {
            return failJson(t);
        }
    }

    public static String clearBuffSession(Context c) {
        c.getSharedPreferences(PREFS_BUFF, Context.MODE_PRIVATE).edit().clear().apply();
        try {
            return bridge(c).callAttr("clear_buff_cookies",
                    getDataDir(c).getAbsolutePath(),
                    getStaticDir(c).getAbsolutePath()).toString();
        } catch (Throwable t) {
            return "{\"ok\":true}";
        }
    }

    public static String getBuffSessionInfo(Context c) {
        SharedPreferences sp = c.getSharedPreferences(PREFS_BUFF, Context.MODE_PRIVATE);
        String ck = sp.getString("cookies", "");
        JSONObject o = new JSONObject();
        try {
            o.put("hasSession", ck.contains("session="));
            o.put("hasCsrf", ck.contains("csrf_token="));
        } catch (Exception ignored) {}
        return o.toString();
    }

    public static String saveOfficialApiKeys(Context c, String steamdtKey, String csqaqToken, String mode) {
        try {
            String out = bridge(c).callAttr("save_official_api_keys",
                    getDataDir(c).getAbsolutePath(),
                    getStaticDir(c).getAbsolutePath(),
                    steamdtKey == null ? "" : steamdtKey.trim(),
                    csqaqToken == null ? "" : csqaqToken.trim(),
                    mode == null ? "load_balance" : mode.trim()).toString();
            if (!isJsonOk(out)) {
                appendDiag("saveOfficialApiKeys failed: " + out);
            }
            return out;
        } catch (Throwable t) {
            return failJson(t);
        }
    }

    public static String testOfficialApiKey(Context c, String provider, String apiKey) {
        try {
            return bridge(c).callAttr("test_official_api_key",
                    getDataDir(c).getAbsolutePath(),
                    getStaticDir(c).getAbsolutePath(),
                    provider == null ? "" : provider.trim(),
                    apiKey == null ? "" : apiKey.trim()).toString();
        } catch (Throwable t) {
            return failJson(t);
        }
    }

    public static String bindCsqaqIp(Context c, String csqaqToken) {
        try {
            return bridge(c).callAttr("bind_csqaq_ip",
                    getDataDir(c).getAbsolutePath(),
                    getStaticDir(c).getAbsolutePath(),
                    csqaqToken == null ? "" : csqaqToken.trim()).toString();
        } catch (Throwable t) {
            return failJson(t);
        }
    }

    public static String exportSnapshot(Context c, boolean includeSessions) {
        try {
            return bridge(c).callAttr("export_aether_snapshot",
                    getDataDir(c).getAbsolutePath(),
                    getStaticDir(c).getAbsolutePath(),
                    includeSessions).toString();
        } catch (Throwable t) {
            return "{}";
        }
    }

    public static void importSnapshot(Context c, String snapshotJson) {
        try {
            if (snapshotJson == null || snapshotJson.trim().isEmpty()) return;
            bridge(c).callAttr("import_aether_snapshot",
                    getDataDir(c).getAbsolutePath(),
                    getStaticDir(c).getAbsolutePath(),
                    snapshotJson);
            // 同步恢复本机 buff_web_session SharedPreferences 保持双向一致
            JSONObject snap = new JSONObject(snapshotJson);
            JSONObject creds = snap.optJSONObject("credentials");
            if (creds != null) {
                JSONObject buff = creds.optJSONObject("buff");
                if (buff != null && !buff.optString("cookies", "").isEmpty()) {
                    c.getSharedPreferences(PREFS_BUFF, Context.MODE_PRIVATE).edit()
                            .putString("cookies", buff.optString("cookies", ""))
                            .putString("ua", buff.optString("user_agent", ""))
                            .apply();
                }
            }
        } catch (Throwable ignored) {}
    }

    private static JSONObject findAccountById(Context c, String acctId) {
        if (acctId == null || acctId.isEmpty()) return null;
        try {
            JSONArray arr = new JSONObject(Store.readDataFile(c)).optJSONArray("accounts");
            if (arr == null) return null;
            for (int i = 0; i < arr.length(); i++) {
                JSONObject a = arr.optJSONObject(i);
                if (a != null && acctId.equals(a.optString("id", ""))) return a;
            }
        } catch (Exception ignored) {}
        return null;
    }

    private static JSONObject findFirstAccount(Context c) {
        try {
            JSONArray arr = new JSONObject(Store.readDataFile(c)).optJSONArray("accounts");
            return (arr != null && arr.length() > 0) ? arr.optJSONObject(0) : null;
        } catch (Exception ignored) {
            return null;
        }
    }

    private static void ensureChannels(Context c) {
        if (Build.VERSION.SDK_INT < 26) return;
        NotificationManager nm = (NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;
        if (nm.getNotificationChannel(CH_SERVICE) == null) {
            NotificationChannel ch = new NotificationChannel(CH_SERVICE, "AetherSwap 后台引擎", NotificationManager.IMPORTANCE_LOW);
            nm.createNotificationChannel(ch);
        }
        try {
            if (nm.getNotificationChannel("aether_alert") != null) {
                nm.deleteNotificationChannel("aether_alert");
            }
        } catch (Throwable ignored) {}
        if (nm.getNotificationChannel(CH_ALERT) == null) {
            NotificationChannel ch2 = new NotificationChannel(CH_ALERT, "AetherGuard 关键交易与令牌提醒", NotificationManager.IMPORTANCE_HIGH);
            ch2.setDescription("任务完成、报价收货、Steam 令牌确认、7 天保护到期与交易撤回弹窗提醒");
            ch2.enableVibration(true);
            ch2.enableLights(true);
            ch2.setShowBadge(true);
            ch2.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
            nm.createNotificationChannel(ch2);
        }
    }

    public static void postSystemAlert(Context c, String title, String body, String targetUrl) {
        if (c == null) return;
        postAlertNotification(c.getApplicationContext(), title, body, targetUrl);
    }

    private static void postAlertNotification(Context c, String title, String body, String payUrl) {
        try {
            ensureChannels(c);
            String u = payUrl == null ? "" : payUrl.trim();
            Intent target;
            if ("aetherguard://confirm".equalsIgnoreCase(u)) {
                target = new Intent(c, MainActivity.class);
                target.putExtra("openTab", "confirm");
                target.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                        | Intent.FLAG_ACTIVITY_SINGLE_TOP
                        | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            } else if (u.startsWith("http://") || u.startsWith("https://")) {
                target = new Intent(Intent.ACTION_VIEW, Uri.parse(u));
                target.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            } else {
                target = new Intent(c, AetherConsoleActivity.class);
                target.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
            }
            int notifId = ALERT_NOTIF_SEQ.incrementAndGet();
            if (notifId > 900000) {
                ALERT_NOTIF_SEQ.set(4000);
                notifId = ALERT_NOTIF_SEQ.incrementAndGet();
            }
            int flags = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= 23) flags |= PendingIntent.FLAG_IMMUTABLE;
            PendingIntent pi = PendingIntent.getActivity(c, notifId, target, flags);

            String safeTitle = (title == null || title.trim().isEmpty()) ? "AetherGuard 提醒" : title.trim();
            String safeBody = body == null ? "" : body.trim();

            Notification.Builder b = Build.VERSION.SDK_INT >= 26
                    ? new Notification.Builder(c, CH_ALERT)
                    : new Notification.Builder(c);
            b.setSmallIcon(R.mipmap.ic_launcher)
                    .setContentTitle(safeTitle)
                    .setContentText(safeBody)
                    .setStyle(new Notification.BigTextStyle().bigText(safeBody))
                    .setContentIntent(pi)
                    .setAutoCancel(true)
                    .setWhen(System.currentTimeMillis())
                    .setShowWhen(true)
                    .setVisibility(Notification.VISIBILITY_PUBLIC);
            if (Build.VERSION.SDK_INT >= 21) {
                b.setCategory(Notification.CATEGORY_MESSAGE);
            }
            if (Build.VERSION.SDK_INT < 26) {
                b.setPriority(Notification.PRIORITY_HIGH);
                b.setDefaults(Notification.DEFAULT_ALL);
            }
            NotificationManager nm = (NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) {
                nm.notify(notifId, b.build());
            }
        } catch (Throwable e) {
            AppLogger.log(c, "WARN", "Notify", "发送系统通知失败: " + e.getMessage());
        }
    }

    @Override
    public void onCreate() {
        super.onCreate();
        AppLogger.init(this);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String act = intent == null ? ACTION_START : intent.getAction();
        if (ACTION_STOP.equals(act)) {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    stopEngineSync(AetherService.this);
                    stopForeground(true);
                    stopSelf();
                }
            }).start();
            return START_NOT_STICKY;
        }

        ensureChannels(this);
        Intent consoleIt = new Intent(this, AetherConsoleActivity.class);
        int piFlags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= 23) piFlags |= PendingIntent.FLAG_IMMUTABLE;
        PendingIntent pi = PendingIntent.getActivity(this, 3001, consoleIt, piFlags);

        Notification.Builder nb = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(this, CH_SERVICE)
                : new Notification.Builder(this);
        Notification n = nb.setSmallIcon(R.mipmap.ic_launcher)
                .setContentTitle("AetherGuard 本地引擎运行中")
                .setContentText("监听 127.0.0.1:" + PORT + " · 点击打开控制台")
                .setContentIntent(pi)
                .setOngoing(true)
                .build();

        try {
            if (Build.VERSION.SDK_INT >= 29) {
                startForeground(101, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
            } else {
                startForeground(101, n);
            }
        } catch (Throwable t) {
            appendDiag("onStartCommand startForeground error: " + formatThrowable(t));
        }

        new Thread(new Runnable() {
            @Override
            public void run() {
                startEngineSync(AetherService.this);
            }
        }).start();
        return START_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
