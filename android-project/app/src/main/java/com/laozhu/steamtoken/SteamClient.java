package com.laozhu.steamtoken;

import android.content.Context;
import android.content.SharedPreferences;
import android.util.Base64;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * Steam 确认授权：参考 ArchiSteamFarm MobileAuthenticator 实现，
 * 本地生成确认码并直连 steamcommunity.com/mobileconf。
 */
public class SteamClient {

    private static final String PREFS = "steam_web_session";
    private static final String UA = "Mozilla/5.0 (Linux; Android 10; Mobile) AppleWebKit/537.36 "
            + "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36";

    public interface Callback {
        void onDone(boolean ok, String data);
    }

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    /** Web 会话按账号隔离保存；留空字段不覆盖原有值 */
    static void saveSession(Context c, String acctId, String sid, String sls) {
        saveSession(c, acctId, sid, sls, "", "", "");
    }

    static void saveSession(Context c, String acctId, String sid, String sls, String steamCountry) {
        saveSession(c, acctId, sid, sls, steamCountry, "", "");
    }

    static void saveSession(Context c, String acctId, String sid, String sls, String steamCountry, String storeSls) {
        saveSession(c, acctId, sid, sls, steamCountry, storeSls, "");
    }

    static void saveSession(Context c, String acctId, String sid, String sls, String steamCountry, String storeSls, String refreshSls) {
        if (acctId == null || acctId.trim().isEmpty()) return;
        SharedPreferences.Editor ed = prefs(c).edit();
        if (sid != null && !sid.trim().isEmpty()) {
            ed.putString("sid_" + acctId, sid.trim());
        }
        if (sls != null && !sls.trim().isEmpty()) {
            ed.putString("sls_" + acctId, sls.trim());
        }
        if (steamCountry != null && !steamCountry.trim().isEmpty()) {
            ed.putString("sc_" + acctId, steamCountry.trim());
        }
        if (storeSls != null && !storeSls.trim().isEmpty()) {
            ed.putString("store_sls_" + acctId, storeSls.trim());
        }
        if (refreshSls != null && !refreshSls.trim().isEmpty()) {
            ed.putString("refresh_" + acctId, refreshSls.trim());
        }
        ed.apply();
    }

    /** 清除指定账号的本机登录会话 */
    static void clearSession(Context c, String acctId) {
        if (acctId == null || acctId.trim().isEmpty()) return;
        prefs(c).edit()
                .remove("sid_" + acctId)
                .remove("sls_" + acctId)
                .remove("sc_" + acctId)
                .remove("store_sls_" + acctId)
                .remove("refresh_" + acctId)
                .apply();
    }

    /** 只回传是否设置，不回显明文 Cookie */
    static String sessionInfo(Context c, String acctId) {
        JSONObject o = new JSONObject();
        try {
            o.put("sidSet", sessionValue(c, acctId, "sid_").length() > 0);
            o.put("slsSet", sessionValue(c, acctId, "sls_").length() > 0);
        } catch (Exception ignored) {}
        return o.toString();
    }

    private static String sessionValue(Context c, String acctId, String prefix) {
        if (acctId == null || acctId.isEmpty()) return "";
        return prefs(c).getString(prefix + acctId, "").trim();
    }

    /**
     * 确认码：Base64(HMAC-SHA1(identity_secret, UInt64BE(time) + tag))
     */
    public static String confirmationHash(String identityB64, long time, String tag) throws Exception {
        byte[] key = Base64.decode(identityB64.trim(), Base64.DEFAULT);
        byte[] tagBytes = tag.getBytes(StandardCharsets.UTF_8);
        ByteBuffer buf = ByteBuffer.allocate(8 + tagBytes.length);
        buf.order(ByteOrder.BIG_ENDIAN);
        buf.putLong(time);
        buf.put(tagBytes);
        Mac mac = Mac.getInstance("HmacSHA1");
        mac.init(new SecretKeySpec(key, "HmacSHA1"));
        return Base64.encodeToString(mac.doFinal(buf.array()), Base64.NO_WRAP);
    }

    private static JSONObject findAccount(Context c, String acctId) {
        if (acctId == null || acctId.isEmpty()) return null;
        try {
            JSONObject root = new JSONObject(Store.readDataFile(c));
            JSONArray arr = root.optJSONArray("accounts");
            if (arr == null) return null;
            for (int i = 0; i < arr.length(); i++) {
                JSONObject a = arr.optJSONObject(i);
                if (a != null && acctId.equals(a.optString("id", ""))) return a;
            }
        } catch (Exception ignored) {}
        return null;
    }

    private static String validateAccountFields(JSONObject a) {
        if (a == null) return "找不到账号配置";
        if (a.optString("identity_secret", "").trim().isEmpty()) {
            return "该账号缺少 identity_secret，无法生成确认码";
        }
        if (a.optString("device_id", "").trim().isEmpty()) {
            return "该账号缺少 device_id";
        }
        if (a.optString("steamid", "").trim().isEmpty()) {
            return "该账号缺少 steamid";
        }
        return null;
    }

    static void getConfirmations(final Context c, final String acctId, final Callback cb) {
        getServerTime(new Callback() {
            @Override
            public void onDone(boolean ok, String timeStr) {
                if (!ok) { cb.onDone(false, timeStr); return; }
                try {
                    long time = Long.parseLong(timeStr);
                    JSONObject a = findAccount(c, acctId);
                    String err = validateAccountFields(a);
                    if (err != null) { cb.onDone(false, err); return; }

                    String identity = a.optString("identity_secret", "").trim();
                    String deviceId = a.optString("device_id", "").trim();
                    String steamid = a.optString("steamid", "").trim();

                    String hash = confirmationHash(identity, time, "conf");
                    String url = "https://steamcommunity.com/mobileconf/getlist?a=" + enc(steamid)
                            + "&k=" + enc(hash)
                            + "&l=schinese&m=react&p=" + enc(deviceId)
                            + "&t=" + time + "&tag=conf";
                    httpGet(c, acctId, url, cb, false);
                } catch (Exception e) {
                    cb.onDone(false, "生成确认码失败: " + e.getMessage());
                }
            }
        });
    }

    static void handleConfirmation(final Context c, final String acctId, final String id, final String nonce,
                                   final boolean accept, final Callback cb) {
        getServerTime(new Callback() {
            @Override
            public void onDone(boolean ok, String timeStr) {
                if (!ok) { cb.onDone(false, timeStr); return; }
                try {
                    long time = Long.parseLong(timeStr);
                    JSONObject a = findAccount(c, acctId);
                    String err = validateAccountFields(a);
                    if (err != null) { cb.onDone(false, err); return; }

                    String identity = a.optString("identity_secret", "").trim();
                    String deviceId = a.optString("device_id", "").trim();
                    String steamid = a.optString("steamid", "").trim();
                    String opTag = accept ? "allow" : "cancel";
                    String hash = confirmationHash(identity, time, opTag);
                    String url = "https://steamcommunity.com/mobileconf/ajaxop?a=" + enc(steamid)
                            + "&cid=" + enc(id)
                            + "&ck=" + enc(nonce)
                            + "&k=" + enc(hash)
                            + "&l=schinese&m=react"
                            + "&op=" + opTag
                            + "&p=" + enc(deviceId)
                            + "&t=" + time + "&tag=" + opTag;
                    httpGet(c, acctId, url, cb, true);
                } catch (Exception e) {
                    cb.onDone(false, "生成确认码失败: " + e.getMessage());
                }
            }
        });
    }

    /**
     * 批量确认：优先走 POST /mobileconf/multiajaxop 一次提交 cid[]/ck[]；
     * 若批量接口失败（含网络/HTTP 异常），自动降级为逐条 ajaxop。
     */
    static void handleBatch(final Context c, final String acctId, final String itemsJson,
                            final boolean accept, final Callback cb) {
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    JSONArray items = new JSONArray(itemsJson);
                    if (items.length() == 0) { cb.onDone(false, "没有待确认项"); return; }
                    JSONObject a = findAccount(c, acctId);
                    String err = validateAccountFields(a);
                    if (err != null) { cb.onDone(false, err); return; }

                    String identity = a.optString("identity_secret", "").trim();
                    String deviceId = a.optString("device_id", "").trim();
                    String steamid = a.optString("steamid", "").trim();
                    String sid = sessionValue(c, acctId, "sid_");
                    String sls = sessionValue(c, acctId, "sls_");
                    if (sid.isEmpty() || sls.isEmpty()) {
                        cb.onDone(false, "请先登录获取会话");
                        return;
                    }

                    long time = fetchServerTimeSync();
                    String opTag = accept ? "allow" : "cancel";
                    String hash = confirmationHash(identity, time, opTag);

                    StringBuilder body = new StringBuilder();
                    addField(body, "a", steamid);
                    addField(body, "k", hash);
                    addField(body, "m", "react");
                    addField(body, "op", opTag);
                    addField(body, "p", deviceId);
                    addField(body, "t", String.valueOf(time));
                    addField(body, "tag", opTag);
                    int valid = 0;
                    for (int i = 0; i < items.length(); i++) {
                        JSONObject it = items.optJSONObject(i);
                        if (it == null) continue;
                        String id = it.optString("id", "");
                        String nonce = it.optString("nonce", "");
                        if (id.isEmpty() || nonce.isEmpty()) continue;
                        addField(body, "cid[]", id);
                        addField(body, "ck[]", nonce);
                        valid++;
                    }
                    if (valid == 0) { cb.onDone(false, "没有有效的确认项"); return; }

                    // 1) 官方批量接口（捕获自身异常，确保可进入降级分支）
                    String multiErr = "";
                    try {
                        String resp = httpPostSync("https://steamcommunity.com/mobileconf/multiajaxop",
                                body.toString(), sid, sls);
                        if (isSuccess(resp)) {
                            JSONObject result = new JSONObject();
                            result.put("ok", valid);
                            result.put("fail", 0);
                            cb.onDone(true, result.toString());
                            return;
                        }
                        multiErr = extractErrorMsg(resp);
                    } catch (Exception ex) {
                        multiErr = ex.getMessage() == null ? "批量请求异常" : ex.getMessage();
                    }

                    // 2) 逐个降级处理
                    int ok = 0, fail = 0;
                    StringBuilder errors = new StringBuilder();
                    for (int i = 0; i < items.length(); i++) {
                        JSONObject it = items.optJSONObject(i);
                        if (it == null) { fail++; continue; }
                        String id = it.optString("id", "");
                        String nonce = it.optString("nonce", "");
                        if (id.isEmpty() || nonce.isEmpty()) { fail++; continue; }
                        long itemTime = fetchServerTimeSync();
                        String itemHash = confirmationHash(identity, itemTime, opTag);
                        String single = "a=" + enc(steamid) + "&cid=" + enc(id) + "&ck=" + enc(nonce)
                                + "&k=" + enc(itemHash) + "&l=schinese&m=react"
                                + "&op=" + opTag
                                + "&p=" + enc(deviceId) + "&t=" + itemTime + "&tag=" + opTag;
                        try {
                            String r = httpGetSync("https://steamcommunity.com/mobileconf/ajaxop?" + single, sid, sls);
                            if (isSuccess(r)) ok++;
                            else {
                                fail++;
                                if (errors.length() < 200) errors.append(" ").append(id);
                            }
                        } catch (Exception e) {
                            fail++;
                            if (errors.length() < 200) errors.append(" ").append(id);
                        }
                        if (i < items.length() - 1) Thread.sleep(350);
                    }
                    JSONObject result = new JSONObject();
                    result.put("ok", ok);
                    result.put("fail", fail);
                    String errSummary = errors.toString().trim();
                    if (errSummary.isEmpty() && fail > 0 && !multiErr.isEmpty()) {
                        errSummary = multiErr;
                    }
                    if (!errSummary.isEmpty()) result.put("errors", errSummary);
                    cb.onDone(fail == 0, result.toString());
                } catch (Exception e) {
                    cb.onDone(false, "批量确认失败: " + e.getMessage());
                }
            }
        }).start();
    }

    private static void addField(StringBuilder b, String key, String value) throws Exception {
        if (b.length() > 0) b.append('&');
        b.append(enc(key)).append('=').append(enc(value));
    }

    static boolean isSuccess(String resp) {
        if (resp == null || resp.trim().isEmpty()) return false;
        try {
            JSONObject o = new JSONObject(resp);
            return o.optBoolean("success", false);
        } catch (Exception ignored) {
            String r = resp.trim().toLowerCase();
            return r.equals("true") || r.contains(">success<");
        }
    }

    private static String extractErrorMsg(String resp) {
        if (resp == null) return "";
        try {
            JSONObject o = new JSONObject(resp);
            return o.optString("message", "");
        } catch (Exception ignored) {
            return resp.length() > 100 ? resp.substring(0, 100) : resp;
        }
    }

    private static String httpPostSync(String url, String body, String sid, String sls) throws Exception {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(url).openConnection();
            conn.setRequestMethod("POST");
            conn.setRequestProperty("Cookie", "sessionid=" + sid + "; steamLoginSecure=" + sls);
            conn.setRequestProperty("User-Agent", UA);
            conn.setRequestProperty("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8");
            conn.setRequestProperty("Accept", "application/json, text/plain, */*");
            conn.setRequestProperty("Referer", "https://steamcommunity.com/");
            conn.setDoOutput(true);
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(20000);
            OutputStream os = conn.getOutputStream();
            os.write(body.getBytes(StandardCharsets.UTF_8));
            os.flush();
            os.close();
            int code = conn.getResponseCode();
            InputStream is = (code >= 200 && code < 300) ? conn.getInputStream() : conn.getErrorStream();
            String resp = readAll(is);
            if (code < 200 || code >= 300) {
                throw new Exception("HTTP " + code + " " + resp.substring(0, Math.min(100, resp.length())));
            }
            return resp;
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    /** 同步取 Steam 服务器时间（秒），失败回退本机时间。 */
    public static long fetchServerTimeSync() {
        HttpURLConnection conn = null;
        try {
            URL u = new URL("https://api.steampowered.com/ISteamWebAPIUtil/GetServerInfo/v2/");
            conn = (HttpURLConnection) u.openConnection();
            conn.setConnectTimeout(6000);
            conn.setReadTimeout(6000);
            if (conn.getResponseCode() == 200) {
                JSONObject o = new JSONObject(readAll(conn.getInputStream()));
                long st = o.optLong("servertime", 0L);
                if (st > 0) return st;
            }
        } catch (Exception ignored) {
        } finally {
            if (conn != null) conn.disconnect();
        }
        return System.currentTimeMillis() / 1000L;
    }

    private static String httpGetSync(String url, String sid, String sls) throws Exception {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(url).openConnection();
            conn.setRequestMethod("GET");
            conn.setRequestProperty("Cookie", "sessionid=" + sid + "; steamLoginSecure=" + sls);
            conn.setRequestProperty("User-Agent", UA);
            conn.setRequestProperty("Accept", "application/json, text/plain, */*");
            conn.setRequestProperty("Referer", "https://steamcommunity.com/");
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(20000);
            int code = conn.getResponseCode();
            InputStream is = (code >= 200 && code < 300) ? conn.getInputStream() : conn.getErrorStream();
            String resp = readAll(is);
            if (code < 200 || code >= 300) {
                throw new Exception("HTTP " + code + " " + resp.substring(0, Math.min(80, resp.length())));
            }
            return resp;
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    /** Steam 服务器时间异步接口；网络失败时回退本机时间且不误报错。 */
    public static void getServerTime(final Callback cb) {
        new Thread(new Runnable() {
            @Override
            public void run() {
                long t = fetchServerTimeSync();
                if (cb != null) cb.onDone(true, String.valueOf(t));
            }
        }).start();
    }

    private static void httpGet(final Context c, final String acctId, final String url,
                                final Callback cb, final boolean isOp) {
        new Thread(new Runnable() {
            @Override
            public void run() {
                HttpURLConnection conn = null;
                try {
                    String sid = sessionValue(c, acctId, "sid_");
                    String sls = sessionValue(c, acctId, "sls_");
                    if (sid.isEmpty() || sls.isEmpty()) {
                        cb.onDone(false, "请先填写或登录获取该账号的 sessionid 和 steamLoginSecure");
                        return;
                    }
                    conn = (HttpURLConnection) new URL(url).openConnection();
                    conn.setRequestMethod("GET");
                    conn.setRequestProperty("Cookie", "sessionid=" + sid + "; steamLoginSecure=" + sls);
                    conn.setRequestProperty("User-Agent", UA);
                    conn.setRequestProperty("Accept", "application/json, text/plain, */*");
                    conn.setRequestProperty("Referer", "https://steamcommunity.com/");
                    conn.setConnectTimeout(10000);
                    conn.setReadTimeout(20000);

                    int code = conn.getResponseCode();
                    InputStream is = (code >= 200 && code < 300) ? conn.getInputStream() : conn.getErrorStream();
                    String resp = readAll(is);

                    if (code >= 200 && code < 300) {
                        if (isOp) {
                            String out = resp.isEmpty() ? "{\"success\":true}" : resp;
                            if (!isSuccess(out)) {
                                String m = extractErrorMsg(out);
                                cb.onDone(false, m.isEmpty() ? "Steam 拒绝了本次确认操作" : m);
                            } else {
                                cb.onDone(true, out);
                            }
                        } else {
                            cb.onDone(true, stringifyIds(resp));
                        }
                    } else {
                        String detail = extractErrorMsg(resp);
                        if (code == 403 || code == 401) detail = "Steam 拒绝访问：Cookie 可能已过期，请重新登录";
                        cb.onDone(false, "HTTP " + code + (detail.isEmpty() ? "" : " " + detail));
                    }
                } catch (Exception e) {
                    String m = e.getMessage();
                    cb.onDone(false, (m == null || m.length() == 0) ? "连接失败" : m);
                } finally {
                    if (conn != null) conn.disconnect();
                }
            }
        }).start();
    }

    /** Steam 的 ID 是 19 位 ulong，JS 只有 53 位精度；先转字符串再交给 WebView，同时保留详情字段。 */
    static String stringifyIds(String json) {
        try {
            JSONObject root = new JSONObject(json);
            JSONArray arr = root.optJSONArray("conf");
            if (arr == null) return root.toString();
            for (int i = 0; i < arr.length(); i++) {
                JSONObject item = arr.optJSONObject(i);
                if (item == null) continue;
                forceString(item, "id");
                forceString(item, "nonce");
                forceString(item, "creator_id");
            }
            return root.toString();
        } catch (Exception e) {
            return json;
        }
    }

    private static void forceString(JSONObject o, String key) {
        try {
            if (o.has(key) && !(o.get(key) instanceof String)) {
                o.put(key, String.valueOf(o.get(key)));
            }
        } catch (Exception ignored) {}
    }

    private static String enc(String s) throws Exception {
        return URLEncoder.encode(s, "UTF-8");
    }

    private static String readAll(InputStream is) throws Exception {
        if (is == null) return "";
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        byte[] buf = new byte[4096];
        int n;
        while ((n = is.read(buf)) > 0) bos.write(buf, 0, n);
        is.close();
        return bos.toString("UTF-8");
    }
}
