package com.laozhu.steamtoken;

import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.provider.MediaStore;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/**
 * 离线配置导出与系统分享：
 * 1) AetherSwap「完整导入」兼容包导出与分享；
 * 2) 单个账号标准 .maFile 导出与分享；
 * 3) 公共 Downloads 写入（API 29+ MediaStore 免权限，API 21-28 自动回退私有 Downloads）
 *    与通过 ShareProvider (content://) 全版本兼容的系统分享。
 */
public final class AetherClient {

    private AetherClient() {}

    /** 拼装 AetherSwap 配置包 JSON；Cookie 在 Java 层读取 */
    public static String buildBundleJson(Context c, String payload) throws Exception {
        JSONObject root = new JSONObject(payload);
        JSONObject acc = root.optJSONObject("account");
        if (acc == null) throw new Exception("缺少账号数据");
        JSONObject tx = root.optJSONObject("transactions");
        if (tx == null) tx = new JSONObject();

        String acctId = acc.optString("id", "");
        SharedPreferences sp = c.getSharedPreferences("steam_web_session", Context.MODE_PRIVATE);
        String sid = sp.getString("sid_" + acctId, "");
        String sls = sp.getString("sls_" + acctId, "");
        String cookieStr = "";
        if (!sid.isEmpty() || !sls.isEmpty()) {
            cookieStr = "sessionid=" + sid + "; steamLoginSecure=" + sls;
        }

        JSONObject pkg = new JSONObject();
        pkg.put("format", "aetherswap-import");
        pkg.put("version", 1);
        pkg.put("exported_at", new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).format(new Date()));

        JSONObject appCfg = new JSONObject();
        JSONObject sg = new JSONObject();
        sg.put("shared_secret", acc.optString("secret", ""));
        appCfg.put("steam_guard", sg);
        JSONObject sc = new JSONObject();
        sc.put("enabled", !acc.optString("identity_secret", "").isEmpty());
        sc.put("identity_secret", acc.optString("identity_secret", ""));
        sc.put("device_id", acc.optString("device_id", ""));
        appCfg.put("steam_confirm", sc);
        pkg.put("app_config", appCfg);

        JSONObject creds = new JSONObject();
        if (!cookieStr.isEmpty()) {
            JSONObject steam = new JSONObject();
            steam.put("cookies", cookieStr);
            steam.put("session_id", sid);
            steam.put("steam_id", acc.optString("steamid", ""));
            creds.put("steam", steam);
        }
        pkg.put("credentials", creds);

        JSONObject accounts = new JSONObject();
        JSONArray accArr = new JSONArray();
        JSONObject a = new JSONObject();
        a.put("id", acctId);
        a.put("username", acc.optString("name", "").replaceFirst("^Steam:\\s*", ""));
        a.put("steam_id", acc.optString("steamid", ""));
        a.put("display_name", acc.optString("name", ""));
        accArr.put(a);
        accounts.put("accounts", accArr);
        accounts.put("current_id", acctId);
        pkg.put("accounts", accounts);

        pkg.put("transactions", tx);
        pkg.put("log", new JSONArray());
        return pkg.toString(2);
    }

    /** 拼装标准 SDA/ASF 兼容的 .maFile JSON */
    public static String buildMaFileJson(Context c, String acctJson) throws Exception {
        JSONObject acc = new JSONObject(acctJson);
        String acctId = acc.optString("id", "");
        String name = acc.optString("name", "").replaceFirst("^Steam:\\s*", "").trim();
        String steamid = acc.optString("steamid", "").trim();

        JSONObject ma = new JSONObject();
        ma.put("shared_secret", acc.optString("secret", ""));
        ma.put("identity_secret", acc.optString("identity_secret", ""));
        ma.put("revocation_code", acc.optString("revocation_code", ""));
        ma.put("device_id", acc.optString("device_id", ""));
        ma.put("account_name", name);
        ma.put("steamid", steamid);
        ma.put("fully_enrolled", !acc.optString("secret", "").isEmpty());

        JSONArray rec = new JSONArray();
        JSONArray codes = acc.optJSONArray("codes");
        if (codes != null) {
            for (int i = 0; i < codes.length(); i++) {
                Object item = codes.opt(i);
                if (item instanceof JSONObject) {
                    String val = ((JSONObject) item).optString("c", "");
                    if (!val.isEmpty()) rec.put(val);
                } else if (item != null) {
                    rec.put(String.valueOf(item));
                }
            }
        }
        ma.put("recovery_codes", rec);

        JSONObject session = new JSONObject();
        if (!steamid.isEmpty()) {
            try {
                session.put("SteamID", Long.parseLong(steamid));
            } catch (Exception e) {
                session.put("SteamID", steamid);
            }
        }
        SharedPreferences sp = c.getSharedPreferences("steam_web_session", Context.MODE_PRIVATE);
        String sid = sp.getString("sid_" + acctId, "");
        if (!sid.isEmpty()) session.put("SessionID", sid);
        ma.put("Session", session);
        return ma.toString(2);
    }

    /** 写入公共 Downloads（API 29+ 走 MediaStore；API 21-28 先试公共目录，失败自动回退应用外部 Downloads） */
    public static String writeToPublicDownloads(Context c, String rawFileName, byte[] data) throws Exception {
        String fileName = rawFileName.replaceAll("[^A-Za-z0-9._-]", "_");
        if (Build.VERSION.SDK_INT >= 29) {
            ContentValues cv = new ContentValues();
            cv.put(MediaStore.Downloads.DISPLAY_NAME, fileName);
            cv.put(MediaStore.Downloads.MIME_TYPE, "application/json");
            Uri uri = c.getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, cv);
            if (uri == null) throw new Exception("创建下载文件失败");
            OutputStream os = c.getContentResolver().openOutputStream(uri);
            if (os == null) throw new Exception("打开下载输出流失败");
            try {
                os.write(data);
                os.flush();
            } finally {
                os.close();
            }
            return "Download/" + fileName;
        }
        try {
            File dir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
            if (!dir.exists()) dir.mkdirs();
            File out = new File(dir, fileName);
            FileOutputStream fos = new FileOutputStream(out);
            try {
                fos.write(data);
                fos.flush();
            } finally {
                fos.close();
            }
            return out.getAbsolutePath();
        } catch (Exception e) {
            File fallbackDir = c.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
            if (fallbackDir == null) fallbackDir = c.getFilesDir();
            if (!fallbackDir.exists()) fallbackDir.mkdirs();
            File out = new File(fallbackDir, fileName);
            FileOutputStream fos = new FileOutputStream(out);
            try {
                fos.write(data);
                fos.flush();
            } finally {
                fos.close();
            }
            return out.getAbsolutePath();
        }
    }

    /** 通过 ShareProvider content:// 调起系统分享（兼容 API 21-34，绝不触发 FileUriExposedException） */
    public static void shareBytes(Context c, String fileName, byte[] data, String subject, String text) throws Exception {
        Uri uri = ShareProvider.stageAndGetUri(c, fileName, data);
        Intent send = new Intent(Intent.ACTION_SEND);
        send.setType("application/json");
        send.putExtra(Intent.EXTRA_STREAM, uri);
        send.putExtra(Intent.EXTRA_SUBJECT, subject);
        send.putExtra(Intent.EXTRA_TEXT, text);
        send.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        Intent chooser = Intent.createChooser(send, subject);
        chooser.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        c.startActivity(chooser);
    }

    public static boolean exportBundle(Context c, String payload, StringBuilder msgOut) {
        try {
            JSONObject acc = new JSONObject(payload).optJSONObject("account");
            String acctId = acc == null ? "x" : acc.optString("id", "x").replaceAll("[^A-Za-z0-9_-]", "");
            String json = buildBundleJson(c, payload);
            String where = writeToPublicDownloads(c, "aetherswap_bundle_" + acctId + ".json", json.getBytes(StandardCharsets.UTF_8));
            if (msgOut != null) msgOut.append("已保存到 ").append(where);
            return true;
        } catch (Exception e) {
            if (msgOut != null) msgOut.append(errMsg(e));
            return false;
        }
    }

    public static boolean shareBundle(Context c, String payload, StringBuilder msgOut) {
        try {
            JSONObject acc = new JSONObject(payload).optJSONObject("account");
            if (acc == null) throw new Exception("缺少账号数据");
            String acctId = acc.optString("id", "x").replaceAll("[^A-Za-z0-9_-]", "");
            String json = buildBundleJson(c, payload);
            shareBytes(c, "aetherswap_bundle_" + acctId + ".json", json.getBytes(StandardCharsets.UTF_8),
                    "AetherSwap 配置包 - " + acctId,
                    "AetherSwap 配置包（JSON），电脑端用「完整导入」加载。");
            return true;
        } catch (Exception e) {
            if (msgOut != null) msgOut.append(errMsg(e));
            return false;
        }
    }

    public static boolean exportMaFile(Context c, String acctJson, StringBuilder msgOut) {
        try {
            JSONObject acc = new JSONObject(acctJson);
            String base = maFileBaseName(acc);
            String json = buildMaFileJson(c, acctJson);
            String where = writeToPublicDownloads(c, base + ".maFile", json.getBytes(StandardCharsets.UTF_8));
            if (msgOut != null) msgOut.append("已保存 .maFile 到 ").append(where);
            return true;
        } catch (Exception e) {
            if (msgOut != null) msgOut.append(errMsg(e));
            return false;
        }
    }

    public static boolean shareMaFile(Context c, String acctJson, StringBuilder msgOut) {
        try {
            JSONObject acc = new JSONObject(acctJson);
            String base = maFileBaseName(acc);
            String json = buildMaFileJson(c, acctJson);
            shareBytes(c, base + ".maFile", json.getBytes(StandardCharsets.UTF_8),
                    "Steam 令牌 maFile - " + base,
                    "Steam Desktop Authenticator / ASF 兼容 maFile（含密钥，请勿外泄）");
            return true;
        } catch (Exception e) {
            if (msgOut != null) msgOut.append(errMsg(e));
            return false;
        }
    }

    private static String maFileBaseName(JSONObject acc) {
        String sid = acc.optString("steamid", "").trim();
        if (!sid.isEmpty()) return sid.replaceAll("[^A-Za-z0-9_-]", "");
        String name = acc.optString("name", "account").replaceAll("[^A-Za-z0-9_-]", "");
        return name.isEmpty() ? "account" : name;
    }

    private static String errMsg(Exception e) {
        String m = e.getMessage();
        return (m == null || m.isEmpty()) ? e.getClass().getSimpleName() : m;
    }
}
