package com.laozhu.steamtoken;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;
import android.util.Base64;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;

import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicLong;

/**
 * 数据文件原子读写 + 全量/加密备份打包 + 坚果云 WebDAV 上传下载 + 本地备份导入导出。
 */
public class Store {

    static final String DATA_FILE = "steam_tokens.json";
    static final String PREFS = "steam_token_prefs";
    private static final String KEY_BACKUP_PASS = "backup_enc_pass";
    private static final AtomicLong DATA_VERSION = new AtomicLong(0L);

    public interface BackupCallback {
        void onDone(boolean ok, String msg);
    }

    static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    public static long getDataVersion() {
        return DATA_VERSION.get();
    }

    public static long bumpDataVersion() {
        return DATA_VERSION.incrementAndGet();
    }

    static String readDataFile(Context c) {
        try {
            File f = new File(c.getFilesDir(), DATA_FILE);
            if (!f.exists()) return "{}";
            FileInputStream fis = new FileInputStream(f);
            try {
                ByteArrayOutputStream bos = new ByteArrayOutputStream();
                byte[] buf = new byte[4096];
                int n;
                while ((n = fis.read(buf)) > 0) bos.write(buf, 0, n);
                return bos.toString("UTF-8");
            } finally {
                fis.close();
            }
        } catch (Exception e) {
            return "{}";
        }
    }

    static boolean writeDataFile(Context c, String json) {
        File dir = c.getFilesDir();
        File target = new File(dir, DATA_FILE);
        File tmp = new File(dir, DATA_FILE + ".tmp");
        try {
            FileOutputStream fos = new FileOutputStream(tmp);
            try {
                fos.write(json.getBytes(StandardCharsets.UTF_8));
                fos.flush();
                try { fos.getFD().sync(); } catch (Exception ignored) {}
            } finally {
                fos.close();
            }
            if (!tmp.renameTo(target)) {
                return false;
            }
            DATA_VERSION.incrementAndGet();
            return true;
        } catch (Exception e) {
            try { tmp.delete(); } catch (Exception ignored) {}
            return false;
        }
    }

    static int readInterval(Context c) {
        try {
            JSONObject o = new JSONObject(readDataFile(c));
            JSONObject s = o.optJSONObject("settings");
            return s == null ? 0 : s.optInt("backupIntervalHours", 0);
        } catch (Exception e) {
            return 0;
        }
    }

    static void saveLastBackupTime(Context c) {
        prefs(c).edit().putLong("lastBackupTime", System.currentTimeMillis()).apply();
    }

    public static boolean hasBackupPassword(Context c) {
        return !prefs(c).getString(KEY_BACKUP_PASS, "").isEmpty();
    }

    public static String getBackupPassword(Context c) {
        return prefs(c).getString(KEY_BACKUP_PASS, "");
    }

    public static void saveBackupPassword(Context c, String pass) {
        String p = pass == null ? "" : pass;
        if (p.isEmpty()) {
            prefs(c).edit().remove(KEY_BACKUP_PASS).apply();
        } else {
            prefs(c).edit().putString(KEY_BACKUP_PASS, p).apply();
        }
    }

    /** 注册或取消定期备份闹钟（同时供 MainActivity 与 BootReceiver 调用）。 */
    public static void scheduleAutoBackup(Context c, int hours) {
        AlarmManager am = (AlarmManager) c.getSystemService(Context.ALARM_SERVICE);
        if (am == null) return;
        Intent it = new Intent(c, BackupReceiver.class);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= 23) flags |= PendingIntent.FLAG_IMMUTABLE;
        PendingIntent pi = PendingIntent.getBroadcast(c, 1001, it, flags);
        am.cancel(pi);
        if (hours > 0) {
            long interval = hours * 3600000L;
            am.setInexactRepeating(AlarmManager.RTC_WAKEUP, System.currentTimeMillis() + interval, interval, pi);
        }
    }

    /** 把路径段规范化为 ASCII（支持中文目录名/空格）；解析失败时原样返回。 */
    static String encodeUrl(String url) {
        try {
            int idx = url.indexOf("://");
            if (idx < 0) return url;
            String head = url.substring(0, idx + 3);
            String rest = url.substring(idx + 3);
            int slash = rest.indexOf('/');
            if (slash < 0) return url;
            String host = rest.substring(0, slash);
            StringBuilder sb = new StringBuilder();
            for (String seg : rest.substring(slash).split("/", -1)) {
                if (seg.length() == 0) {
                    sb.append('/');
                    continue;
                }
                if (seg.indexOf('%') >= 0) {
                    sb.append(seg).append('/');
                    continue;
                }
                sb.append(URLEncoder.encode(seg, "UTF-8").replace("+", "%20")).append('/');
            }
            String path = sb.toString();
            if (path.length() > 1 && path.endsWith("/")) path = path.substring(0, path.length() - 1);
            return head + host + path;
        } catch (Exception e) {
            return url;
        }
    }

    static String davBase(Context c) {
        try {
            JSONObject s = new JSONObject(readDataFile(c)).optJSONObject("settings");
            String u = s == null ? "" : s.optString("webdavUrl", "").trim();
            return u;
        } catch (Exception ignored) {
            return "";
        }
    }

    static String[] davCred(Context c) {
        try {
            JSONObject s = new JSONObject(readDataFile(c)).optJSONObject("settings");
            if (s != null) {
                String u = s.optString("webdavUser", "").trim();
                String p = s.optString("webdavPass", "").trim();
                if (!u.isEmpty() && !p.isEmpty()) return new String[]{u, p};
            }
        } catch (Exception ignored) {}
        return null;
    }

    public static boolean isWebdavConfigured(Context c) {
        String base = davBase(c);
        String[] cred = davCred(c);
        return base.startsWith("https://") && cred != null;
    }

    static String basicAuth(String[] cr) {
        return "Basic " + Base64.encodeToString((cr[0] + ":" + cr[1]).getBytes(StandardCharsets.UTF_8), Base64.NO_WRAP);
    }

    /** 取 URL 的父目录；路径里没有有效目录层级时返回 null。 */
    static String parentOf(String url) {
        try {
            int scheme = url.indexOf("://");
            if (scheme < 0) return null;
            int start = url.indexOf('/', scheme + 3);
            if (start < 0) return null;
            int slash = url.lastIndexOf('/');
            if (slash <= start) return null;
            return url.substring(0, slash);
        } catch (Exception e) {
            return null;
        }
    }

    /** 逐级列出需要 MKCOL 的父目录列表（从浅到深）。 */
    static List<String> ancestorDirs(String fileUrl) {
        List<String> dirs = new ArrayList<String>();
        String cur = parentOf(fileUrl);
        while (cur != null) {
            dirs.add(0, cur);
            cur = parentOf(cur);
        }
        return dirs;
    }

    static void mkcolRecursive(String fileUrl, String auth) {
        List<String> dirs = ancestorDirs(fileUrl);
        for (int i = 0; i < dirs.size(); i++) {
            String d = dirs.get(i);
            // 跳过坚果云根挂载点 /dav 避免无谓请求
            if (d.endsWith("/dav")) continue;
            mkcol(d, auth);
        }
    }

    /** 上传到 WebDAV。返回 2xx 视为成功；409/404 时逐级 MKCOL 父目录再重试。 */
    static boolean davUpload(Context c, byte[] data, StringBuilder msgOut) {
        String rawBase = davBase(c);
        String[] cred = davCred(c);
        if (!rawBase.startsWith("https://") || cred == null) {
            msgOut.append("请先填写完整有效的 https:// WebDAV 地址、账号和应用密码");
            return false;
        }
        try {
            String base = encodeUrl(rawBase);
            String auth = basicAuth(cred);
            int code = put(base, auth, data);
            if (code == 409 || code == 404) {
                mkcolRecursive(base, auth);
                code = put(base, auth, data);
            }
            if (code >= 200 && code < 300) return true;
            String errTxt = "HTTP " + code + httpHint(code);
            msgOut.append(errTxt);
            AppLogger.log(c, "ERROR", "WebDAV", "上传失败: " + errTxt);
            return false;
        } catch (Exception e) {
            String em = e.getMessage() == null ? "网络错误" : e.getMessage();
            msgOut.append(em);
            AppLogger.error(c, "WebDAV", "上传异常", e);
            return false;
        }
    }

    private static int probeHttpMethod(String urlStr, String method, String auth) throws Exception {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(urlStr).openConnection();
            conn.setRequestMethod(method);
            conn.setRequestProperty("Authorization", auth);
            conn.setRequestProperty("User-Agent", "AetherGuard-WebDAV/1.0");
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(15000);
            return conn.getResponseCode();
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    /** 测试 WebDAV 连通性与账号权限（使用 Android HttpURLConnection 原生支持的 HEAD/OPTIONS，兼容坚果云）。 */
    public static void testWebdavConnection(final Context c, final BackupCallback cb) {
        new Thread(new Runnable() {
            @Override public void run() {
                String rawBase = davBase(c);
                String[] cred = davCred(c);
                if (!rawBase.startsWith("https://") || cred == null) {
                    if (cb != null) cb.onDone(false, "请先保存有效的 https:// 地址、账号和应用密码");
                    return;
                }
                try {
                    String target = encodeUrl(rawBase);
                    String auth = basicAuth(cred);
                    int code = probeHttpMethod(target, "HEAD", auth);
                    if (code >= 200 && code < 300) {
                        if (cb != null) cb.onDone(true, "连接成功，云端备份文件已存在（HTTP " + code + "）");
                        return;
                    }
                    if (code == 401 || code == 403) {
                        String msg = "认证失败（HTTP " + code + "），请检查坚果云账号和应用密码";
                        AppLogger.log(c, "WARN", "WebDAV", msg);
                        if (cb != null) cb.onDone(false, msg);
                        return;
                    }
                    if (code == 404 || code == 405) {
                        String parent = parentOf(target);
                        List<String> probes = new ArrayList<String>();
                        if (code == 405) probes.add(target);
                        if (parent != null) {
                            probes.add(parent.endsWith("/") ? parent : (parent + "/"));
                            String grand = parentOf(parent);
                            if (grand != null) probes.add(grand.endsWith("/") ? grand : (grand + "/"));
                        }
                        for (int i = 0; i < probes.size(); i++) {
                            int pCode = probeHttpMethod(probes.get(i), "OPTIONS", auth);
                            if (pCode >= 200 && pCode < 300) {
                                String note = (i == 0 && code == 405)
                                        ? "连接认证正常（HTTP " + pCode + "）"
                                        : (i == 0 && parent != null
                                            ? "连接认证正常，目录已就绪（备份文件将在首次备份时自动创建）"
                                            : "账号认证通过，目录将在首次备份时自动创建");
                                if (cb != null) cb.onDone(true, note);
                                return;
                            }
                            if (pCode == 401 || pCode == 403) {
                                String msg = "认证失败（HTTP " + pCode + "），请检查坚果云账号和应用密码";
                                AppLogger.log(c, "WARN", "WebDAV", msg);
                                if (cb != null) cb.onDone(false, msg);
                                return;
                            }
                        }
                        if (cb != null) cb.onDone(true, "服务器可达，路径将在首次备份时自动创建");
                        return;
                    }
                    String msg = "连接异常：HTTP " + code;
                    AppLogger.log(c, "ERROR", "WebDAV", msg);
                    if (cb != null) cb.onDone(false, msg);
                } catch (Exception e) {
                    String msg = "连接失败: " + (e.getMessage() == null ? "网络异常" : e.getMessage());
                    AppLogger.error(c, "WebDAV", "连接测试失败", e);
                    if (cb != null) cb.onDone(false, msg);
                }
            }
        }).start();
    }

    private static String httpHint(int code) {
        if (code == 401 || code == 403) return "（账号或应用密码错误）";
        if (code == 404) return "（云端路径不存在）";
        if (code == 409) return "（父目录不存在或冲突）";
        return "";
    }

    static int put(String url, String auth, byte[] data) throws Exception {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(url).openConnection();
            conn.setRequestMethod("PUT");
            conn.setRequestProperty("Authorization", auth);
            conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(30000);
            conn.setDoOutput(true);
            OutputStream os = conn.getOutputStream();
            os.write(data);
            os.close();
            return conn.getResponseCode();
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    /** Android HttpURLConnection 不支持 MKCOL，使用原生 Socket/SSLSocket 发送标准 WebDAV MKCOL 请求。 */
    static void mkcol(String urlStr, String auth) {
        Socket sock = null;
        try {
            URL u = new URL(urlStr);
            boolean isHttps = "https".equalsIgnoreCase(u.getProtocol());
            String host = u.getHost();
            int port = u.getPort();
            if (port <= 0) port = isHttps ? 443 : 80;
            String path = u.getPath();
            if (path == null || path.isEmpty()) path = "/";
            String hostHeader = ((isHttps && port == 443) || (!isHttps && port == 80)) ? host : (host + ":" + port);

            if (isHttps) {
                sock = SSLSocketFactory.getDefault().createSocket();
                sock.connect(new InetSocketAddress(host, port), 12000);
                sock.setSoTimeout(15000);
                if (sock instanceof SSLSocket) {
                    ((SSLSocket) sock).startHandshake();
                }
            } else {
                sock = new Socket();
                sock.connect(new InetSocketAddress(host, port), 12000);
                sock.setSoTimeout(15000);
            }
            String req = "MKCOL " + path + " HTTP/1.1\r\n"
                    + "Host: " + hostHeader + "\r\n"
                    + "Authorization: " + auth + "\r\n"
                    + "User-Agent: AetherGuard-WebDAV/1.0\r\n"
                    + "Content-Length: 0\r\n"
                    + "Connection: close\r\n\r\n";
            OutputStream os = sock.getOutputStream();
            os.write(req.getBytes(StandardCharsets.UTF_8));
            os.flush();
            BufferedReader br = new BufferedReader(new InputStreamReader(sock.getInputStream(), StandardCharsets.UTF_8));
            br.readLine();
        } catch (Exception ignored) {
        } finally {
            if (sock != null) {
                try { sock.close(); } catch (Exception ignored) {}
            }
        }
    }

    /** 从 WebDAV 下载数据，失败返回 null 并把错误写入 msgOut。 */
    static String davDownload(Context c, StringBuilder msgOut) {
        String rawBase = davBase(c);
        String[] cred = davCred(c);
        if (!rawBase.startsWith("https://") || cred == null) {
            msgOut.append("请先填写完整有效的 https:// WebDAV 地址、账号和应用密码");
            return null;
        }
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(encodeUrl(rawBase)).openConnection();
            conn.setRequestMethod("GET");
            conn.setRequestProperty("Authorization", basicAuth(cred));
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(30000);
            int code = conn.getResponseCode();
            if (code >= 200 && code < 300) {
                InputStream is = conn.getInputStream();
                try {
                    ByteArrayOutputStream bos = new ByteArrayOutputStream();
                    byte[] buf = new byte[4096];
                    int n;
                    while ((n = is.read(buf)) > 0) bos.write(buf, 0, n);
                    return bos.toString("UTF-8");
                } finally {
                    is.close();
                }
            }
            String errTxt = "HTTP " + code + httpHint(code);
            msgOut.append(errTxt);
            AppLogger.log(c, "ERROR", "WebDAV", "下载失败: " + errTxt);
            return null;
        } catch (Exception e) {
            msgOut.append(e.getMessage() == null ? "网络错误" : e.getMessage());
            AppLogger.error(c, "WebDAV", "下载异常", e);
            return null;
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    static void backupNowAsync(final Context c, final BackupCallback cb) {
        new Thread(new Runnable() {
            @Override public void run() {
                String data = readDataFile(c);
                if (!looksValid(data)) {
                    if (cb != null) cb.onDone(false, "备份已中止：本地数据异常，未覆盖云端备份");
                    return;
                }
                if (!isWebdavConfigured(c)) {
                    if (cb != null) cb.onDone(false, "未配置坚果云 WebDAV 地址或账号密码");
                    return;
                }
                StringBuilder msg = new StringBuilder();
                String payload = buildBackupPayload(c, data, msg);
                if (payload == null) {
                    if (cb != null) cb.onDone(false, "打包备份失败: " + msg);
                    return;
                }
                boolean ok = davUpload(c, payload.getBytes(StandardCharsets.UTF_8), msg);
                if (ok) saveLastBackupTime(c);
                boolean enc = hasBackupPassword(c);
                String tag = enc ? "加密备份" : "明文备份";
                if (cb != null) cb.onDone(ok, ok ? ("备份成功（" + tag + "）") : ("备份失败: " + msg));
            }
        }).start();
    }

    /** 构建完整备份字符串；若设置了备份密码则自动进行 AES-256-GCM 加密。 */
    static String buildBackupPayload(Context c, String data, StringBuilder errOut) {
        try {
            String full = buildFullBackup(c, data);
            String pass = getBackupPassword(c);
            if (!pass.isEmpty()) {
                return BackupCrypto.encrypt(full, pass);
            }
            return full;
        } catch (Exception e) {
            if (errOut != null) errOut.append(e.getMessage() == null ? "加密异常" : e.getMessage());
            return null;
        }
    }

    /** 把 DATA 与（可选）所有账号的登录会话打包成一个 JSON。 */
    static String buildFullBackup(Context c, String data) {
        try {
            JSONObject dataObj = new JSONObject(data);
            JSONObject settings = dataObj.optJSONObject("settings");
            boolean includeSessions = settings == null || settings.optBoolean("backupIncludeSessions", true);

            JSONObject root = new JSONObject();
            root.put("format", "steamtoken-full");
            root.put("version", 2);
            root.put("exportedAt", System.currentTimeMillis());
            root.put("data", dataObj);
            if (includeSessions) {
                JSONObject sessions = new JSONObject();
                SharedPreferences sp = c.getSharedPreferences("steam_web_session", Context.MODE_PRIVATE);
                JSONArray accounts = dataObj.optJSONArray("accounts");
                if (accounts != null) {
                    for (int i = 0; i < accounts.length(); i++) {
                        JSONObject a = accounts.optJSONObject(i);
                        if (a == null) continue;
                        String id = a.optString("id", "");
                        if (id.isEmpty()) continue;
                        String sid = sp.getString("sid_" + id, "");
                        String sls = sp.getString("sls_" + id, "");
                        if (!sid.isEmpty() || !sls.isEmpty()) {
                            JSONObject s = new JSONObject();
                            s.put("sid", sid);
                            s.put("sls", sls);
                            sessions.put(id, s);
                        }
                    }
                }
                root.put("sessions", sessions);
            }
            try {
                String snap = AetherService.exportSnapshot(c, includeSessions);
                if (snap != null && !snap.trim().isEmpty() && !snap.equals("{}")) {
                    root.put("aetherSnapshot", new JSONObject(snap));
                }
            } catch (Throwable ignored) {}
            return root.toString();
        } catch (Exception e) {
            return data;
        }
    }

    /**
     * 恢复备份包（支持加密包、全量包 v2、老版本纯 data JSON）。
     * 若加密且未提供密码（本机也无缓存密码），在 errOut 写入 "NEED_PASSWORD" 并返回 null。
     */
    static String restoreFullBackup(Context c, String rawJson, String password, StringBuilder errOut) {
        if (rawJson == null || rawJson.trim().isEmpty()) {
            if (errOut != null && errOut.length() == 0) errOut.append("备份内容为空");
            return null;
        }
        String json = rawJson;
        if (BackupCrypto.isEncrypted(json)) {
            String pass = (password != null && !password.isEmpty()) ? password : getBackupPassword(c);
            if (pass == null || pass.isEmpty()) {
                if (errOut != null) errOut.append("NEED_PASSWORD");
                return null;
            }
            try {
                json = BackupCrypto.decrypt(json, pass);
            } catch (Exception e) {
                if (errOut != null) errOut.append(e.getMessage() == null ? "解密失败" : e.getMessage());
                return null;
            }
        }
        try {
            JSONObject root = new JSONObject(json);
            if ("steamtoken-full".equals(root.optString("format", ""))) {
                JSONObject sessions = root.optJSONObject("sessions");
                if (sessions != null) {
                    SharedPreferences.Editor e = c.getSharedPreferences("steam_web_session", Context.MODE_PRIVATE).edit();
                    Iterator<String> it = sessions.keys();
                    while (it.hasNext()) {
                        String id = it.next();
                        JSONObject s = sessions.optJSONObject(id);
                        if (s == null) continue;
                        String sid = s.optString("sid", "").trim();
                        String sls = s.optString("sls", "").trim();
                        if (!sid.isEmpty() || !sls.isEmpty()) {
                            e.putString("sid_" + id, sid);
                            e.putString("sls_" + id, sls);
                        }
                    }
                    e.apply();
                }
                JSONObject data = root.optJSONObject("data");
                if (data == null) {
                    if (errOut != null) errOut.append("备份格式损坏：缺少 data 字段");
                    return null;
                }
                JSONObject aetherSnap = root.optJSONObject("aetherSnapshot");
                if (aetherSnap != null) {
                    try {
                        AetherService.importSnapshot(c, aetherSnap.toString());
                    } catch (Throwable ignored) {}
                }
                return data.toString();
            }
            if (root.has("accounts")) {
                return root.toString();
            }
            if (errOut != null) errOut.append("无法识别的备份文件格式");
            return null;
        } catch (Exception e) {
            if (errOut != null) errOut.append("JSON 解析失败: " + e.getMessage());
            return null;
        }
    }

    /** 导出全量（或加密）备份到本地 Downloads 目录。 */
    public static boolean exportLocalBackup(Context c, StringBuilder msgOut) {
        try {
            String data = readDataFile(c);
            if (!looksValid(data)) throw new Exception("本地账号数据为空或异常");
            StringBuilder err = new StringBuilder();
            String payload = buildBackupPayload(c, data, err);
            if (payload == null) throw new Exception(err.toString());
            String ts = new SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(new Date());
            String fileName = "steam_tokens_backup_" + ts + ".json";
            String where = AetherClient.writeToPublicDownloads(c, fileName, payload.getBytes(StandardCharsets.UTF_8));
            if (msgOut != null) {
                msgOut.append("已保存").append(hasBackupPassword(c) ? "加密" : "明文")
                        .append("备份（").append(where).append("）");
            }
            return true;
        } catch (Exception e) {
            if (msgOut != null) msgOut.append(e.getMessage() == null ? "导出失败" : e.getMessage());
            return false;
        }
    }

    /** 打包并调起系统分享面板分享本地备份文件。 */
    public static boolean shareLocalBackup(Context c, StringBuilder msgOut) {
        try {
            String data = readDataFile(c);
            if (!looksValid(data)) throw new Exception("本地账号数据为空或异常");
            StringBuilder err = new StringBuilder();
            String payload = buildBackupPayload(c, data, err);
            if (payload == null) throw new Exception(err.toString());
            String ts = new SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(new Date());
            String fileName = "steam_tokens_backup_" + ts + ".json";
            AetherClient.shareBytes(c, fileName, payload.getBytes(StandardCharsets.UTF_8),
                    "Steam令牌备份 - " + ts,
                    hasBackupPassword(c) ? "Steam令牌加密备份文件" : "Steam令牌明文备份文件（请勿泄露）");
            if (msgOut != null) msgOut.append("已调起分享");
            return true;
        } catch (Exception e) {
            if (msgOut != null) msgOut.append(e.getMessage() == null ? "分享失败" : e.getMessage());
            return false;
        }
    }

    /** 数据结构完整性校验：必须是含 accounts 数组的对象。 */
    static boolean looksValid(String data) {
        if (data == null || data.length() < 10) return false;
        try {
            JSONObject o = new JSONObject(data);
            return o.optJSONArray("accounts") != null;
        } catch (Exception e) {
            return false;
        }
    }
}
