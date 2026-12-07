package com.laozhu.steamtoken;

import android.util.Base64;

import java.net.URLDecoder;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * Steam 动态码与密钥解析（纯 API 21+ 兼容实现，供主令牌同步校验、绑定流程、登录页和恢复页共用）。
 */
public class SteamCode {

    private static final String ALPHA = "23456789BCDFGHJKMNPQRTVWXY";
    private static final String B32_ALPHA = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
    private static final Pattern OTPAUTH_SECRET = Pattern.compile("[?&]secret=([^&]+)", Pattern.CASE_INSENSITIVE);
    private static final Pattern B64_PATTERN = Pattern.compile("^[A-Za-z0-9+/]+={0,2}$");
    private static final Pattern B32_PATTERN = Pattern.compile("^[A-Z2-7]+={0,6}$");

    /** 根据密钥字节和 Unix 秒级时间戳生成 5 位 Steam 令牌动态码。 */
    public static String generate(byte[] key, long time) throws Exception {
        if (key == null || key.length == 0) {
            throw new IllegalArgumentException("密钥为空");
        }
        long counter = floorDiv(time, 30L);
        ByteBuffer msg = ByteBuffer.allocate(8).order(ByteOrder.BIG_ENDIAN);
        msg.putLong(counter);
        Mac mac = Mac.getInstance("HmacSHA1");
        mac.init(new SecretKeySpec(key, "HmacSHA1"));
        byte[] h = mac.doFinal(msg.array());
        int off = h[19] & 0x0f;
        int v = ((h[off] & 0x7f) << 24)
                | ((h[off + 1] & 0xff) << 16)
                | ((h[off + 2] & 0xff) << 8)
                | (h[off + 3] & 0xff);
        int full = (int) ((v & 0x7fffffffL) % 11881376L);
        StringBuilder sb = new StringBuilder(5);
        for (int i = 0; i < 5; i++) {
            sb.append(ALPHA.charAt(full % 26));
            full /= 26;
        }
        return sb.toString();
    }

    /** 计算当前 30 秒周期剩余秒数（1..30），兼容 API 21（不使用 Math.floorMod）。 */
    public static int remainSeconds(long time) {
        int mod = (int) (time % 30L);
        if (mod < 0) mod += 30;
        return 30 - mod;
    }

    /** API 21 兼容的向下取整除法。 */
    public static long floorDiv(long a, long b) {
        long r = a / b;
        if ((a ^ b) < 0 && (r * b != a)) {
            r--;
        }
        return r;
    }

    /**
     * 解析用户配置的 shared_secret：与前端 JS parseSecret() 严格保持同一判定顺序。
     * 支持 otpauth:// URI、20 字节 Base64、标准 Base32、非常规长度 Base64。
     */
    public static byte[] parseSecret(String rawInput) {
        String raw = rawInput == null ? "" : rawInput.trim().replaceAll("\\s+", "");
        if (raw.regionMatches(true, 0, "otpauth://", 0, 10)) {
            Matcher m = OTPAUTH_SECRET.matcher(raw);
            if (m.find()) {
                try {
                    raw = URLDecoder.decode(m.group(1), "UTF-8").trim();
                } catch (Exception ignored) {
                    raw = m.group(1).trim();
                }
            }
        }
        if (raw.isEmpty()) {
            throw new IllegalArgumentException("密钥为空");
        }

        boolean isB64 = B64_PATTERN.matcher(raw).matches() && (raw.length() % 4 == 0);
        String b32NoPad = raw.replaceAll("=+$", "").toUpperCase();
        boolean isB32 = B32_PATTERN.matcher(raw.toUpperCase()).matches() && (b32NoPad.length() % 8 == 0);

        // 1) Steam 原生 shared_secret 是 Base64 编码的 20 字节密钥，优先精确匹配
        if (isB64) {
            try {
                byte[] b = base64DecodeStrict(raw);
                if (b.length == 20) return b;
            } catch (Exception ignored) {}
        }
        // 2) 标准 Base32（otpauth:// 或手动录入）
        if (isB32) {
            byte[] b32 = base32Decode(raw);
            if (b32.length > 0) return b32;
        }
        // 3) 其他长度合法的 Base64
        if (isB64) {
            try {
                byte[] b2 = base64DecodeStrict(raw);
                if (b2.length >= 10 && b2.length <= 64) return b2;
            } catch (Exception ignored) {}
        }
        // 4) 兜底尝试 Base64 / Base32
        try {
            byte[] b3 = base64DecodeStrict(raw);
            if (b3.length >= 10) return b3;
        } catch (Exception ignored) {}
        return base32Decode(raw);
    }

    /** 兼容标准 Base64 解码（同时兼容无 android.util.Base64 的纯 JVM 单元测试）。 */
    static byte[] base64DecodeStrict(String s) {
        try {
            return Base64.decode(s, Base64.DEFAULT);
        } catch (Throwable t) {
            // 纯 JVM 单测回退
            String clean = s.replaceAll("=+$", "");
            int bits = 0, val = 0;
            byte[] tmp = new byte[(clean.length() * 6) / 8 + 1];
            int idxOut = 0;
            String cs = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
            for (int i = 0; i < clean.length(); i++) {
                int c = cs.indexOf(clean.charAt(i));
                if (c < 0) throw new IllegalArgumentException("无效 Base64 字符");
                val = (val << 6) | c;
                bits += 6;
                if (bits >= 8) {
                    bits -= 8;
                    tmp[idxOut++] = (byte) ((val >> bits) & 0xff);
                }
            }
            byte[] out = new byte[idxOut];
            System.arraycopy(tmp, 0, out, 0, idxOut);
            return out;
        }
    }

    /** 纯 Java Base32 解码（RFC 4648，忽略末尾 '=' 填充）。 */
    public static byte[] base32Decode(String input) {
        if (input == null) throw new IllegalArgumentException("Base32 输入为空");
        String s = input.trim().replaceAll("=+$", "").toUpperCase();
        if (s.isEmpty()) throw new IllegalArgumentException("Base32 内容为空");
        int bits = 0;
        int val = 0;
        byte[] tmp = new byte[(s.length() * 5) / 8 + 1];
        int outLen = 0;
        for (int i = 0; i < s.length(); i++) {
            int idx = B32_ALPHA.indexOf(s.charAt(i));
            if (idx < 0) {
                throw new IllegalArgumentException("无效 Base32 字符");
            }
            val = (val << 5) | idx;
            bits += 5;
            if (bits >= 8) {
                bits -= 8;
                tmp[outLen++] = (byte) ((val >> bits) & 0xff);
            }
        }
        byte[] out = new byte[outLen];
        System.arraycopy(tmp, 0, out, 0, outLen);
        return out;
    }
}
