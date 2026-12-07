package com.laozhu.steamtoken;

import android.content.Context;

import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Steam 动态令牌辅助类：统一维护服务器时间偏移，供主界面同步校时、登录页和恢复页使用。
 */
public class TokenHelper {

    private static volatile long serverDiff = 0L;
    private static volatile long lastSyncMs = 0L;

    /** 异步拉取 Steam 服务器时间差并回调最新 offset（秒）。 */
    public static void syncServerTime(final SteamClient.Callback cb) {
        SteamClient.getServerTime(new SteamClient.Callback() {
            @Override
            public void onDone(boolean ok, String data) {
                if (ok) {
                    try {
                        long serverSec = Long.parseLong(data);
                        long localSec = System.currentTimeMillis() / 1000L;
                        serverDiff = serverSec - localSec;
                        lastSyncMs = System.currentTimeMillis();
                    } catch (Exception ignored) {}
                }
                if (cb != null) {
                    cb.onDone(ok, String.valueOf(serverDiff));
                }
            }
        });
    }

    public static void refreshServerDiff() {
        syncServerTime(null);
    }

    public static long getServerDiff() {
        return serverDiff;
    }

    public static long getLastSyncMs() {
        return lastSyncMs;
    }

    /** 计算指定密钥（支持 Base64 / Base32 / otpauth://）当前时刻的 5 位动态码。 */
    public static String currentCode(String rawSecret) {
        if (rawSecret == null || rawSecret.trim().isEmpty()) return "------";
        try {
            long t = System.currentTimeMillis() / 1000L + serverDiff;
            byte[] key = SteamCode.parseSecret(rawSecret);
            return SteamCode.generate(key, t);
        } catch (Exception e) {
            return "密钥错误";
        }
    }

    public static int remainSeconds() {
        long t = System.currentTimeMillis() / 1000L + serverDiff;
        return SteamCode.remainSeconds(t);
    }

    /** 从本地数据文件按账号 ID 获取 shared_secret。 */
    public static String secretOf(Context c, String acctId) {
        JSONObject a = findAccountJson(c, acctId);
        return a == null ? "" : a.optString("secret", "");
    }

    /** 从本地数据文件按账号 ID 获取显示名称。 */
    public static String nameOf(Context c, String acctId) {
        JSONObject a = findAccountJson(c, acctId);
        return a == null ? "" : a.optString("name", "");
    }

    private static JSONObject findAccountJson(Context c, String acctId) {
        if (acctId == null || acctId.isEmpty()) return null;
        try {
            JSONObject root = new JSONObject(Store.readDataFile(c));
            JSONArray arr = root.optJSONArray("accounts");
            if (arr == null) return null;
            for (int i = 0; i < arr.length(); i++) {
                JSONObject a = arr.optJSONObject(i);
                if (a != null && acctId.equals(a.optString("id", ""))) {
                    return a;
                }
            }
        } catch (Exception ignored) {}
        return null;
    }
}
