package com.laozhu.steamtoken;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** 定期备份闹钟：若已配置 WebDAV 则读取本地数据文件并上传坚果云。 */
public class BackupReceiver extends BroadcastReceiver {

    @Override
    public void onReceive(final Context context, Intent intent) {
        if (!Store.isWebdavConfigured(context)) {
            return;
        }
        final PendingResult pr = goAsync();
        Store.backupNowAsync(context, new Store.BackupCallback() {
            @Override
            public void onDone(boolean ok, String msg) {
                pr.finish();
            }
        });
    }
}
