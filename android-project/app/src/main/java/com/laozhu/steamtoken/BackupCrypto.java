package com.laozhu.steamtoken;

import android.util.Base64;

import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;

import javax.crypto.AEADBadTagException;
import javax.crypto.Cipher;
import javax.crypto.SecretKeyFactory;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.PBEKeySpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * 备份加密工具（AES-256-GCM + PBKDF2WithHmacSHA1，兼容 API 21+）。
 * 用于本地备份和坚果云 WebDAV 备份的可选口令加密保护。
 */
public final class BackupCrypto {

    public static final String FORMAT_ENCRYPTED = "steamtoken-encrypted";
    private static final String KDF_ALGO = "PBKDF2WithHmacSHA1";
    private static final int ITERATIONS = 100000;
    private static final int KEY_BITS = 256;
    private static final int SALT_LEN = 16;
    private static final int IV_LEN = 12;
    private static final int TAG_BITS = 128;

    private BackupCrypto() {}

    /** 判断文本是否为本应用生成的加密备份包。 */
    public static boolean isEncrypted(String json) {
        if (json == null || json.trim().isEmpty()) return false;
        try {
            JSONObject o = new JSONObject(json);
            return FORMAT_ENCRYPTED.equals(o.optString("format", ""));
        } catch (Exception e) {
            return false;
        }
    }

    /** 使用用户口令加密明文 JSON，返回包含盐、IV 与密文的信封 JSON。 */
    public static String encrypt(String plainJson, String password) throws Exception {
        if (plainJson == null || plainJson.isEmpty()) {
            throw new IllegalArgumentException("备份数据为空");
        }
        if (password == null || password.isEmpty()) {
            throw new IllegalArgumentException("加密密码不能为空");
        }
        SecureRandom sr = new SecureRandom();
        byte[] salt = new byte[SALT_LEN];
        byte[] iv = new byte[IV_LEN];
        sr.nextBytes(salt);
        sr.nextBytes(iv);

        byte[] keyBytes = deriveKey(password, salt, ITERATIONS, KEY_BITS);
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, new SecretKeySpec(keyBytes, "AES"), new GCMParameterSpec(TAG_BITS, iv));
        byte[] ct = cipher.doFinal(plainJson.getBytes(StandardCharsets.UTF_8));

        JSONObject env = new JSONObject();
        env.put("format", FORMAT_ENCRYPTED);
        env.put("version", 1);
        env.put("kdf", KDF_ALGO);
        env.put("iter", ITERATIONS);
        env.put("salt", b64Encode(salt));
        env.put("iv", b64Encode(iv));
        env.put("ct", b64Encode(ct));
        return env.toString();
    }

    /** 使用口令解密信封 JSON，口令错误或密文损坏时抛出明确异常。 */
    public static String decrypt(String envelopeJson, String password) throws Exception {
        if (password == null || password.isEmpty()) {
            throw new IllegalArgumentException("该备份已加密，请输入解密密码");
        }
        JSONObject env = new JSONObject(envelopeJson);
        if (!FORMAT_ENCRYPTED.equals(env.optString("format", ""))) {
            throw new IllegalArgumentException("不是有效的加密备份格式");
        }
        int iter = env.optInt("iter", ITERATIONS);
        if (iter < 1000 || iter > 1000000) {
            throw new IllegalArgumentException("无效的密钥派生参数");
        }
        byte[] salt = b64Decode(env.getString("salt"));
        byte[] iv = b64Decode(env.getString("iv"));
        byte[] ct = b64Decode(env.getString("ct"));

        byte[] keyBytes = deriveKey(password, salt, iter, KEY_BITS);
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, new SecretKeySpec(keyBytes, "AES"), new GCMParameterSpec(TAG_BITS, iv));
        try {
            byte[] plain = cipher.doFinal(ct);
            return new String(plain, StandardCharsets.UTF_8);
        } catch (AEADBadTagException e) {
            throw new IllegalArgumentException("解密密码错误或备份文件已损坏");
        } catch (javax.crypto.BadPaddingException e) {
            throw new IllegalArgumentException("解密密码错误或备份文件已损坏");
        }
    }

    static byte[] deriveKey(String password, byte[] salt, int iter, int keyBits) throws Exception {
        PBEKeySpec spec = new PBEKeySpec(password.toCharArray(), salt, iter, keyBits);
        try {
            SecretKeyFactory skf = SecretKeyFactory.getInstance(KDF_ALGO);
            return skf.generateSecret(spec).getEncoded();
        } finally {
            spec.clearPassword();
        }
    }

    private static String b64Encode(byte[] data) {
        try {
            return Base64.encodeToString(data, Base64.NO_WRAP);
        } catch (Throwable t) {
            return java.util.Base64.getEncoder().encodeToString(data);
        }
    }

    private static byte[] b64Decode(String s) {
        try {
            return Base64.decode(s, Base64.DEFAULT);
        } catch (Throwable t) {
            return java.util.Base64.getDecoder().decode(s);
        }
    }
}
