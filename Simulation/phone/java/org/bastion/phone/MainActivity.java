package org.bastion.phone;

import android.app.Activity;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.view.WindowManager;
import android.widget.ScrollView;
import android.widget.TextView;

/** One screen of text. It stays on, because Android slows down or stops an app that is not visible. */
public final class MainActivity extends Activity {
    private static Server server;       // one per process: it outlives the screen
    private final Handler handler = new Handler(Looper.getMainLooper());
    private TextView text;
    private String version = "?";

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        text = new TextView(this);
        text.setTextSize(18);
        text.setPadding(40, 40, 40, 40);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(text);
        setContentView(scroll);
        try {
            version = "版本：" + getPackageManager().getPackageInfo(getPackageName(), 0).versionName;      // set by build_apk.sh
        } catch (PackageManager.NameNotFoundException impossible) {
            version = "版本：?";
        }
        if (server == null) {
            server = new Server(Build.MANUFACTURER + " " + Build.MODEL);
            new Thread(server, "server").start();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        refresh();
    }

    @Override
    protected void onPause() {
        handler.removeCallbacksAndMessages(null);
        super.onPause();
    }

    private void refresh() {
        text.setText(version + "\n" + server.text() + "\n" + health() + "\n\n" + server.log());
        handler.postDelayed(this::refresh, 500);
    }

    private String health() {
        Intent battery = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        String temperature = battery == null ? "?" : "" + battery.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0) / 10.0;
        return "電池溫度：" + temperature + " °C\n降速等級：" + getSystemService(PowerManager.class).getCurrentThermalStatus() + "（0＝沒有降速）";
    }
}
