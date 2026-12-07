package com.laozhu.steamtoken;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** 设备重启后重新注册定期备份闹钟。 */
public class BootReceiver extends BroadcastReceiver {

    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null || !Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())) {
            return;
        }
        int hours = Store.readInterval(context);
        if (hours > 0) {
            Store.scheduleAutoBackup(context, hours);
        }
    }
}
