package com.laozhu.steamtoken;

import android.app.Activity;
import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;
import android.util.Base64;
import android.view.Window;
import android.view.WindowManager;

import org.json.JSONObject;

import java.security.SecureRandom;

/**
 * App 启动保护与隐私防护：
 * 1) 可选 PIN 码解锁（PBKDF2-HMAC-SHA1 加盐哈希存于本机独立 SharedPreferences，不进备份）
 * 2) 可选切后台防截屏/防最近任务预览泄漏（WindowManager.LayoutParams.FLAG_SECURE）
 * 3) 深色系统状态栏/导航栏统一适配
 */
public final class AppLock {

    private static final String PREFS = "steam_app_lock";
    private static final String KEY_HASH = "pin_hash";
    private static final String KEY_SALT = "pin_salt";
    private static final String KEY_SECURE = "flag_secure";
    private static final String KEY_TIMEOUT = "lock_timeout_sec";
    private static final String KEY_FAILS = "pin_fails";
    private static final String KEY_LOCK_UNTIL = "pin_lock_until";

    private static final int PIN_ITER = 32000;
    private static final int MAX_FAILS = 5;
    private static final long COOLDOWN_MS = 30000L;

    private AppLock() {}

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    public static boolean hasPin(Context c) {
        SharedPreferences sp = prefs(c);
        return !sp.getString(KEY_HASH, "").isEmpty() && !sp.getString(KEY_SALT, "").isEmpty();
    }

    public static boolean isFlagSecure(Context c) {
        return prefs(c).getBoolean(KEY_SECURE, false);
    }

    public static void setFlagSecure(Context c, boolean enabled) {
        prefs(c).edit().putBoolean(KEY_SECURE, enabled).apply();
    }

    public static int getTimeoutSec(Context c) {
        return prefs(c).getInt(KEY_TIMEOUT, 60);
    }

    public static void setTimeoutSec(Context c, int sec) {
        prefs(c).edit().putInt(KEY_TIMEOUT, Math.max(0, sec)).apply();
    }

    /** 校验并设置新 PIN 码（已设置过旧 PIN 时必须先验证旧 PIN）。 */
    public static String setPin(Context c, String oldPin, String newPin) {
        if (hasPin(c)) {
            String err = verifyPin(c, oldPin);
            if (err != null) return "原 PIN 码校验失败：" + err;
        }
        String np = newPin == null ? "" : newPin.trim();
        if (!np.matches("^\\d{4,8}$")) {
            return "PIN 码需为 4 至 8 位数字";
        }
        try {
            byte[] salt = new byte[16];
            new SecureRandom().nextBytes(salt);
            byte[] dk = BackupCrypto.deriveKey(np, salt, PIN_ITER, 256);
            prefs(c).edit()
                    .putString(KEY_SALT, Base64.encodeToString(salt, Base64.NO_WRAP))
                    .putString(KEY_HASH, Base64.encodeToString(dk, Base64.NO_WRAP))
                    .putInt(KEY_FAILS, 0)
                    .putLong(KEY_LOCK_UNTIL, 0L)
                    .apply();
            return null;
        } catch (Exception e) {
            return "设置 PIN 码失败: " + e.getMessage();
        }
    }

    /** 关闭 PIN 锁（需校验当前 PIN 码）。 */
    public static String clearPin(Context c, String oldPin) {
        if (!hasPin(c)) return null;
        String err = verifyPin(c, oldPin);
        if (err != null) return err;
        prefs(c).edit()
                .remove(KEY_HASH)
                .remove(KEY_SALT)
                .putInt(KEY_FAILS, 0)
                .putLong(KEY_LOCK_UNTIL, 0L)
                .apply();
        return null;
    }

    /** 校验 PIN 码；返回 null 表示通过，否则返回中文错误原因。 */
    public static String verifyPin(Context c, String pin) {
        SharedPreferences sp = prefs(c);
        long until = sp.getLong(KEY_LOCK_UNTIL, 0L);
        long now = System.currentTimeMillis();
        if (until > now) {
            long sec = (until - now + 999L) / 1000L;
            return "尝试次数过多，请 " + sec + " 秒后再试";
        }
        String saltB64 = sp.getString(KEY_SALT, "");
        String hashB64 = sp.getString(KEY_HASH, "");
        if (saltB64.isEmpty() || hashB64.isEmpty()) return null;

        String p = pin == null ? "" : pin.trim();
        if (p.isEmpty()) return "请输入 PIN 码";

        try {
            byte[] salt = Base64.decode(saltB64, Base64.DEFAULT);
            byte[] expect = Base64.decode(hashB64, Base64.DEFAULT);
            byte[] actual = BackupCrypto.deriveKey(p, salt, PIN_ITER, 256);
            if (constantTimeEquals(expect, actual)) {
                sp.edit().putInt(KEY_FAILS, 0).putLong(KEY_LOCK_UNTIL, 0L).apply();
                return null;
            }
        } catch (Exception ignored) {}

        int fails = sp.getInt(KEY_FAILS, 0) + 1;
        SharedPreferences.Editor ed = sp.edit().putInt(KEY_FAILS, fails);
        if (fails >= MAX_FAILS) {
            ed.putLong(KEY_LOCK_UNTIL, now + COOLDOWN_MS).putInt(KEY_FAILS, 0);
            ed.apply();
            return "PIN 码错误，已锁定 30 秒";
        }
        ed.apply();
        return "PIN 码错误（还可尝试 " + (MAX_FAILS - fails) + " 次）";
    }

    public static boolean constantTimeEquals(byte[] a, byte[] b) {
        if (a == null || b == null || a.length != b.length) return false;
        int diff = 0;
        for (int i = 0; i < a.length; i++) {
            diff |= (a[i] ^ b[i]);
        }
        return diff == 0;
    }

    public static String getConfigJson(Context c) {
        JSONObject o = new JSONObject();
        try {
            o.put("hasPin", hasPin(c));
            o.put("flagSecure", isFlagSecure(c));
            o.put("timeoutSec", getTimeoutSec(c));
        } catch (Exception ignored) {}
        return o.toString();
    }

    /** 为 Activity 应用深色系统栏与防截屏隐私标记。 */
    public static void applyWindowStyle(Activity a) {
        if (a == null) return;
        Window w = a.getWindow();
        if (w == null) return;
        if (isFlagSecure(a)) {
            w.addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        } else {
            w.clearFlags(WindowManager.LayoutParams.FLAG_SECURE);
        }
        if (Build.VERSION.SDK_INT >= 21) {
            w.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
            w.setStatusBarColor(0xFF171A21);
            w.setNavigationBarColor(0xFF171A21);
        }
    }
}
