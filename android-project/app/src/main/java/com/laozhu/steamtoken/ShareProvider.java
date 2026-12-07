package com.laozhu.steamtoken;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;

import java.io.File;
import java.io.FileNotFoundException;
import java.io.FileOutputStream;

/**
 * 轻量只读 ContentProvider：将待分享文件暂存到应用私有 cache/share/ 目录并通过 content:// 分享，
 * 避免 Android 7+ 使用 file:// 触发 FileUriExposedException，也无需额外引入 AndroidX FileProvider。
 */
public class ShareProvider extends ContentProvider {

    public static final String AUTHORITY = "com.laozhu.steamtoken.share";

    /** 将字节写入私有 cache/share/<fileName> 并返回可授权分享的 content:// URI。 */
    public static Uri stageAndGetUri(Context c, String safeFileName, byte[] data) throws Exception {
        String clean = sanitizeName(safeFileName);
        File dir = new File(c.getCacheDir(), "share");
        if (!dir.exists() && !dir.mkdirs()) {
            throw new Exception("创建分享缓存目录失败");
        }
        File out = new File(dir, clean);
        FileOutputStream fos = new FileOutputStream(out);
        try {
            fos.write(data);
            fos.flush();
        } finally {
            fos.close();
        }
        return new Uri.Builder()
                .scheme("content")
                .authority(AUTHORITY)
                .appendPath(clean)
                .build();
    }

    private static String sanitizeName(String name) {
        String n = name == null ? "export.json" : name.trim();
        n = n.replaceAll("[^A-Za-z0-9._-]", "_");
        if (n.isEmpty() || n.equals(".") || n.equals("..")) {
            n = "export.json";
        }
        return n;
    }

    private File resolveFile(Uri uri) throws FileNotFoundException {
        Context c = getContext();
        if (c == null || uri == null) throw new FileNotFoundException("无效 URI");
        String seg = uri.getLastPathSegment();
        if (seg == null || seg.contains("/") || seg.contains("\\") || seg.contains("..") || seg.isEmpty()) {
            throw new FileNotFoundException("非法文件名");
        }
        File f = new File(new File(c.getCacheDir(), "share"), seg);
        if (!f.exists() || !f.isFile()) {
            throw new FileNotFoundException("文件不存在");
        }
        return f;
    }

    @Override
    public boolean onCreate() {
        return true;
    }

    @Override
    public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        if (mode != null && mode.contains("w")) {
            throw new SecurityException("仅支持只读访问");
        }
        File f = resolveFile(uri);
        return ParcelFileDescriptor.open(f, ParcelFileDescriptor.MODE_READ_ONLY);
    }

    @Override
    public String getType(Uri uri) {
        String seg = uri == null ? "" : String.valueOf(uri.getLastPathSegment());
        if (seg.endsWith(".maFile") || seg.endsWith(".json")) return "application/json";
        if (seg.endsWith(".txt") || seg.endsWith(".log")) return "text/plain";
        return "application/octet-stream";
    }

    @Override
    public Cursor query(Uri uri, String[] projection, String selection, String[] selectionArgs, String sortOrder) {
        try {
            File f = resolveFile(uri);
            String[] cols = projection != null ? projection : new String[]{OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE};
            MatrixCursor mc = new MatrixCursor(cols, 1);
            Object[] row = new Object[cols.length];
            for (int i = 0; i < cols.length; i++) {
                if (OpenableColumns.DISPLAY_NAME.equals(cols[i])) {
                    row[i] = f.getName();
                } else if (OpenableColumns.SIZE.equals(cols[i])) {
                    row[i] = f.length();
                }
            }
            mc.addRow(row);
            return mc;
        } catch (Exception e) {
            return new MatrixCursor(new String[]{OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE}, 0);
        }
    }

    @Override public Uri insert(Uri uri, ContentValues values) { throw new UnsupportedOperationException(); }
    @Override public int delete(Uri uri, String selection, String[] selectionArgs) { throw new UnsupportedOperationException(); }
    @Override public int update(Uri uri, ContentValues values, String selection, String[] selectionArgs) { throw new UnsupportedOperationException(); }
}
