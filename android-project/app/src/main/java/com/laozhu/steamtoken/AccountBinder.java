package com.laozhu.steamtoken;

import android.util.Base64;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.math.BigInteger;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.security.KeyFactory;
import java.security.interfaces.RSAPublicKey;
import java.security.spec.RSAPublicKeySpec;
import java.util.UUID;

import javax.crypto.Cipher;

/**
 * 账号绑定器：使用 Steam 官方 IAuthenticationService + ITwoFactorService WebAPI，
 * 通过 input_json 规范格式实现「账号+密码 → 令牌全套数据」。
 * 仅适用于尚未绑定手机令牌的账号；密码仅用于加密请求，不落盘、不常驻。
 */
public class AccountBinder {

    public interface Callback {
        void onDone(boolean ok, String json);
    }

    private static final String API = "https://api.steampowered.com/";
    private static final String UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            + "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36";

    private final Callback cb;
    private volatile String accountName;
    private volatile String clientId, requestId, steamid;
    private volatile String accessToken, deviceId;

    public AccountBinder(Callback cb) {
        this.cb = cb;
    }

    /** 第一步：提交账号密码（密码仅在工作线程局部变量内加密后丢弃） */
    public void login(String account, final String rawPassword) {
        final String acct = account == null ? "" : account.trim();
        this.accountName = acct;
        if (acct.isEmpty() || rawPassword == null || rawPassword.isEmpty()) {
            fail("请填写 Steam 登录账号与密码");
            return;
        }
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    // 1) 获取 RSA 公钥（input_json 格式）
                    JSONObject rsaReq = new JSONObject();
                    rsaReq.put("account_name", acct);
                    HttpResp rsaResp = get(API + "IAuthenticationService/GetPasswordRSAPublicKey/v1?input_json="
                            + enc(rsaReq.toString()));
                    checkEresult(rsaResp, "获取登录公钥");
                    JSONObject rsa = new JSONObject(rsaResp.body).optJSONObject("response");
                    if (rsa == null) {
                        fail("Steam 未返回该账号的 RSA 公钥（账号可能不存在）");
                        return;
                    }
                    String modHex = rsa.optString("publickey_mod", "");
                    String expHex = rsa.optString("publickey_exp", "");
                    String timestamp = rsa.optString("timestamp", "");
                    if (modHex.isEmpty() || expHex.isEmpty()) {
                        fail("RSA 公钥字段缺失");
                        return;
                    }

                    RSAPublicKey key = (RSAPublicKey) KeyFactory.getInstance("RSA").generatePublic(
                            new RSAPublicKeySpec(new BigInteger(modHex, 16), new BigInteger(expHex, 16)));
                    Cipher cipher = Cipher.getInstance("RSA/ECB/PKCS1Padding");
                    cipher.init(Cipher.ENCRYPT_MODE, key);
                    String encrypted = Base64.encodeToString(
                            cipher.doFinal(rawPassword.getBytes(StandardCharsets.UTF_8)), Base64.NO_WRAP);

                    // 2) BeginAuthSessionViaCredentials（input_json + device_details）
                    JSONObject dev = new JSONObject();
                    dev.put("device_friendly_name", "SteamToken Android");
                    dev.put("platform_type", 3); // k_EAuthTokenPlatformType_MobileApp

                    JSONObject beginReq = new JSONObject();
                    beginReq.put("account_name", acct);
                    beginReq.put("encrypted_password", encrypted);
                    beginReq.put("encryption_timestamp", Long.parseLong(timestamp));
                    beginReq.put("remember_login", true);
                    beginReq.put("persistence", 1);
                    beginReq.put("website_id", "Mobile");
                    beginReq.put("device_details", dev);

                    HttpResp beginResp = postForm(API + "IAuthenticationService/BeginAuthSessionViaCredentials/v1",
                            "input_json=" + enc(beginReq.toString()));
                    checkEresult(beginResp, "登录验证");
                    JSONObject br = new JSONObject(beginResp.body).optJSONObject("response");
                    if (br == null) {
                        fail("登录请求失败，Steam 未返回会话数据");
                        return;
                    }
                    clientId = br.optString("client_id", "");
                    requestId = br.optString("request_id", "");
                    steamid = br.optString("steamid", "");
                    deviceId = "android:" + UUID.randomUUID().toString();

                    // 解析 allowed_confirmations（跳过 type == 1 即 None）
                    JSONArray confs = br.optJSONArray("allowed_confirmations");
                    JSONObject needConf = null;
                    if (confs != null) {
                        for (int i = 0; i < confs.length(); i++) {
                            JSONObject item = confs.optJSONObject(i);
                            if (item != null && item.optInt("confirmation_type", 0) != 1) {
                                needConf = item;
                                break;
                            }
                        }
                    }
                    if (needConf != null) {
                        int type = needConf.optInt("confirmation_type", 0);
                        String msg = needConf.optString("associated_message", "");
                        JSONObject r = new JSONObject();
                        r.put("needCode", true);
                        r.put("clientId", clientId);
                        r.put("requestId", requestId);
                        r.put("steamid", steamid);
                        r.put("confirmationType", type);
                        r.put("message", msg.isEmpty() ? confirmationHint(type) : msg);
                        ok(r.toString());
                        return;
                    }
                    pollToken();
                } catch (Exception e) {
                    fail(safe(e.getMessage()));
                }
            }
        }).start();
    }

    private static String confirmationHint(int type) {
        if (type == 2) return "请输入发送到邮箱的 Steam Guard 验证码";
        if (type == 3) return "请输入手机令牌动态码（该账号可能已绑定令牌）";
        if (type == 4) return "请在 Steam 手机客户端确认登录";
        return "请输入 Steam 验证信息";
    }

    /** 第二步：提交邮箱或手机验证码 */
    public void submitCode(String code, final int codeType) {
        final String c = code == null ? "" : code.trim();
        if (c.isEmpty()) {
            fail("请输入验证码");
            return;
        }
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    JSONObject req = new JSONObject();
                    req.put("client_id", clientId);
                    req.put("steamid", steamid);
                    req.put("code", c);
                    req.put("code_type", codeType);
                    HttpResp resp = postForm(API + "IAuthenticationService/UpdateAuthSessionWithSteamGuardCode/v1",
                            "input_json=" + enc(req.toString()));
                    checkEresult(resp, "提交验证码");
                    pollToken();
                } catch (Exception e) {
                    fail("验证码提交失败: " + safe(e.getMessage()));
                }
            }
        }).start();
    }

    /** 轮询拿 access_token 并请求 AddAuthenticator */
    private void pollToken() {
        try {
            for (int i = 0; i < 15; i++) {
                JSONObject req = new JSONObject();
                req.put("client_id", clientId);
                req.put("request_id", requestId);
                HttpResp pr = postForm(API + "IAuthenticationService/PollAuthSessionStatus/v1",
                        "input_json=" + enc(req.toString()));
                checkEresult(pr, "轮询登录状态");
                JSONObject p = new JSONObject(pr.body).optJSONObject("response");
                if (p != null) {
                    accessToken = p.optString("access_token", "");
                    if (!accessToken.isEmpty()) {
                        createAuthenticator();
                        return;
                    }
                }
                Thread.sleep(1500);
            }
            fail("等待登录确认超时，请重试");
        } catch (Exception e) {
            fail("获取登录令牌失败: " + safe(e.getMessage()));
        }
    }

    private void emitAlreadyBound(String detail) throws Exception {
        JSONObject r = new JSONObject();
        r.put("alreadyBound", true);
        r.put("eresult", 29);
        r.put("accountName", accountName == null ? "" : accountName);
        r.put("steamid", steamid == null ? "" : steamid);
        r.put("message", detail);
        ok(r.toString());
    }

    /** 第三步：AddAuthenticator，Steam 下发 shared_secret/identity_secret/撤销码/紧急代码 */
    private void createAuthenticator() {
        try {
            long serverTime = SteamClient.fetchServerTimeSync();
            StringBuilder body = new StringBuilder();
            add(body, "access_token", accessToken);
            add(body, "steamid", steamid);
            add(body, "authenticator_time", String.valueOf(serverTime));
            add(body, "authenticator_type", "1");
            add(body, "device_identifier", deviceId);
            add(body, "sms_phone_id", "1");

            HttpResp ar = postForm(API + "ITwoFactorService/AddAuthenticator/v1?access_token=" + enc(accessToken),
                    body.toString());
            if (ar.eresult == 29) {
                emitAlreadyBound("该账号已绑定手机令牌（eresult=29），无法重复绑定。");
                return;
            }
            checkEresult(ar, "申请手机令牌");
            JSONObject a = new JSONObject(ar.body).optJSONObject("response");
            if (a == null) {
                fail("AddAuthenticator 未返回有效响应");
                return;
            }
            int status = a.optInt("status", 0);
            String secret = a.optString("shared_secret", "");
            if (secret.isEmpty()) {
                if (status == 29) {
                    emitAlreadyBound("该账号已绑定手机令牌（status=29），无法重复绑定。");
                } else {
                    fail(mapAuthenticatorStatus(status, a.optString("error_message", "")));
                }
                return;
            }
            JSONObject r = new JSONObject();
            r.put("needSms", true);
            r.put("accountName", accountName);
            r.put("shared_secret", secret);
            r.put("identity_secret", a.optString("identity_secret", ""));
            r.put("revocation_code", a.optString("revocation_code", ""));
            r.put("serial_number", a.optString("serial_number", ""));
            r.put("uri", a.optString("uri", ""));
            r.put("steamid", steamid);
            r.put("device_id", deviceId);
            JSONArray codes = a.optJSONArray("recovery_codes");
            r.put("recovery_codes", codes == null ? new JSONArray() : codes);
            ok(r.toString());
        } catch (Exception e) {
            String msg = safe(e.getMessage());
            if (msg.contains("eresult=29") || msg.contains("status=29")) {
                try {
                    emitAlreadyBound("该账号已绑定手机令牌（eresult=29），无法重复绑定。");
                    return;
                } catch (Exception ignored) {}
            }
            fail("生成令牌失败: " + msg);
        }
    }

    /** 使用原撤销码 Rxxxxx 移除旧手机令牌后自动重新申请绑定（eresult=29 解绑重绑方案）。 */
    public void removeAuthenticatorAndRebind(final String revocationCode) {
        final String rev = revocationCode == null ? "" : revocationCode.trim().toUpperCase(java.util.Locale.US);
        if (accessToken == null || accessToken.isEmpty() || steamid == null || steamid.isEmpty()) {
            fail("登录会话已过期，请返回重新输入账号密码");
            return;
        }
        if (rev.length() < 4) {
            fail("请输入完整的撤销码（格式如 R12345）");
            return;
        }
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    StringBuilder body = new StringBuilder();
                    add(body, "access_token", accessToken);
                    add(body, "steamid", steamid);
                    add(body, "revocation_code", rev);
                    add(body, "revocation_reason", "1");
                    add(body, "steamguard_scheme", "1");

                    HttpResp rr = postForm(
                            API + "ITwoFactorService/RemoveAuthenticator/v1?access_token=" + enc(accessToken),
                            body.toString());
                    checkEresult(rr, "移除旧令牌");
                    JSONObject res = new JSONObject(rr.body).optJSONObject("response");
                    if (res == null || !res.optBoolean("success", false)) {
                        int attemptsRem = res == null ? -1 : res.optInt("revocation_attempts_remaining", -1);
                        String extra = attemptsRem >= 0 ? ("（剩余尝试次数 " + attemptsRem + "）") : "";
                        fail("移除旧令牌失败：请检查撤销码是否正确" + extra + "，或打开 Steam 官方令牌管理页手动移除。");
                        return;
                    }
                    Thread.sleep(1500);
                    createAuthenticator();
                } catch (Exception e) {
                    fail("移除旧令牌异常: " + safe(e.getMessage()));
                }
            }
        }).start();
    }

    /** 用户在 Steam 官方端/网页手动移除旧令牌后，复用当前 accessToken 直接重试申请绑定。 */
    public void retryCreateAuthenticator() {
        if (accessToken == null || accessToken.isEmpty() || steamid == null || steamid.isEmpty()) {
            fail("登录会话已过期，请重新输入账号密码登录");
            return;
        }
        new Thread(new Runnable() {
            @Override
            public void run() {
                createAuthenticator();
            }
        }).start();
    }

    /** 第四步：短信码完成绑定（支持 Steam 返回 want_more 时自动推进时间窗重试） */
    public void finalizeWithSms(String smsCode, final String sharedSecret) {
        final String c = smsCode == null ? "" : smsCode.trim();
        if (c.isEmpty()) {
            fail("请输入短信验证码");
            return;
        }
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    byte[] key = SteamCode.parseSecret(sharedSecret);
                    long time = SteamClient.fetchServerTimeSync();
                    for (int attempt = 0; attempt < 3; attempt++) {
                        String code = SteamCode.generate(key, time);
                        StringBuilder body = new StringBuilder();
                        add(body, "access_token", accessToken);
                        add(body, "steamid", steamid);
                        add(body, "activation_code", c);
                        add(body, "authenticator_code", code);
                        add(body, "authenticator_time", String.valueOf(time));
                        add(body, "validate_sms_code", "1");

                        HttpResp fr = postForm(API + "ITwoFactorService/FinalizeAddAuthenticator/v1?access_token=" + enc(accessToken),
                                body.toString());
                        checkEresult(fr, "完成令牌绑定");
                        JSONObject f = new JSONObject(fr.body).optJSONObject("response");
                        if (f == null) {
                            fail("绑定确认失败：未收到 Steam 响应");
                            return;
                        }
                        boolean success = f.optBoolean("success", false);
                        boolean wantMore = f.optBoolean("want_more", false);
                        if (success) {
                            JSONObject r = new JSONObject();
                            r.put("success", true);
                            r.put("message", "令牌绑定成功");
                            ok(r.toString());
                            return;
                        }
                        if (wantMore && attempt < 2) {
                            time += 30L;
                            continue;
                        }
                        int status = f.optInt("status", 0);
                        String msg = mapAuthenticatorStatus(status, f.optString("message", ""));
                        JSONObject r = new JSONObject();
                        r.put("success", false);
                        r.put("message", msg);
                        ok(r.toString());
                        return;
                    }
                } catch (Exception e) {
                    fail("绑定确认失败: " + safe(e.getMessage()));
                }
            }
        }).start();
    }

    private static String mapAuthenticatorStatus(int status, String rawMsg) {
        if (status == 2) return "绑定失败：该账号未绑定手机号，或手机验证未通过（status=2）";
        if (status == 29) return "该账号已绑定手机令牌，无法重复自动获取（status=29）";
        if (status == 84) return "Steam 请求过于频繁，请稍后再试（status=84）";
        if (status == 88 || status == 89) return "短信验证码或动态码无效，请检查（status=" + status + "）";
        if (rawMsg != null && !rawMsg.isEmpty()) return rawMsg;
        return "Steam 拒绝操作（status=" + status + "），该账号可能已绑定令牌或未绑手机号";
    }

    private static void checkEresult(HttpResp resp, String stage) throws Exception {
        if (resp.eresult <= 0 || resp.eresult == 1) return;
        String detail;
        switch (resp.eresult) {
            case 5: detail = "账号或密码错误"; break;
            case 65: detail = "邮箱验证码错误或已过期"; break;
            case 84: detail = "请求过于频繁，请稍后再试"; break;
            case 88: detail = "手机验证码错误"; break;
            case 112: detail = "验证码无效，请重新检查"; break;
            default: detail = "Steam 返回错误码 eresult=" + resp.eresult; break;
        }
        throw new Exception(stage + "失败：" + detail);
    }

    private void ok(String json) { if (cb != null) cb.onDone(true, json); }
    private void fail(String msg) { if (cb != null) cb.onDone(false, msg); }
    private static String safe(String s) { return (s == null || s.isEmpty()) ? "未知错误" : s; }

    private static void add(StringBuilder b, String k, String v) throws Exception {
        if (b.length() > 0) b.append('&');
        b.append(URLEncoder.encode(k, "UTF-8")).append('=').append(URLEncoder.encode(v == null ? "" : v, "UTF-8"));
    }

    private static String enc(String s) throws Exception {
        return URLEncoder.encode(s == null ? "" : s, "UTF-8");
    }

    private static class HttpResp {
        final String body;
        final int eresult;
        HttpResp(String body, int eresult) { this.body = body; this.eresult = eresult; }
    }

    private static int parseEresult(HttpURLConnection conn) {
        try {
            String h = conn.getHeaderField("X-eresult");
            if (h != null && !h.trim().isEmpty()) return Integer.parseInt(h.trim());
        } catch (Exception ignored) {}
        return -1;
    }

    private static HttpResp get(String url) throws Exception {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(url).openConnection();
            conn.setRequestMethod("GET");
            conn.setRequestProperty("User-Agent", UA);
            conn.setConnectTimeout(12000);
            conn.setReadTimeout(20000);
            int code = conn.getResponseCode();
            int er = parseEresult(conn);
            InputStream is = (code >= 200 && code < 300) ? conn.getInputStream() : conn.getErrorStream();
            String resp = readAll(is);
            if (code < 200 || code >= 300) {
                throw new Exception("HTTP " + code + (er > 0 ? " (eresult=" + er + ")" : ""));
            }
            return new HttpResp(resp, er);
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private static HttpResp postForm(String url, String body) throws Exception {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(url).openConnection();
            conn.setRequestMethod("POST");
            conn.setRequestProperty("User-Agent", UA);
            conn.setRequestProperty("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8");
            conn.setDoOutput(true);
            conn.setConnectTimeout(12000);
            conn.setReadTimeout(20000);
            OutputStream os = conn.getOutputStream();
            os.write(body.getBytes(StandardCharsets.UTF_8));
            os.flush();
            os.close();
            int code = conn.getResponseCode();
            int er = parseEresult(conn);
            InputStream is = (code >= 200 && code < 300) ? conn.getInputStream() : conn.getErrorStream();
            String resp = readAll(is);
            if (code < 200 || code >= 300) {
                throw new Exception("HTTP " + code + " " + resp.substring(0, Math.min(120, resp.length())));
            }
            return new HttpResp(resp, er);
        } finally {
            if (conn != null) conn.disconnect();
        }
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
