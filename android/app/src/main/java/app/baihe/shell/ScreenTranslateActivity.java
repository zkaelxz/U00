package app.baihe.shell;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.media.projection.MediaProjectionConfig;
import android.media.projection.MediaProjectionManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.widget.Toast;

/**
 * Starts the on-screen translator: the "display over other apps" permission, the notification
 * permission (so the Stop entry can be seen), then Android's own screen-capture consent. It has
 * no screen of its own and finishes as soon as the service has the consent.
 */
public class ScreenTranslateActivity extends Activity {
    private static final int ASK_OVERLAY = 1, ASK_NOTIFY = 2, ASK_CAPTURE = 3;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        if (state == null) next();
    }

    private void next() {
        if (!Settings.canDrawOverlays(this)) {
            Toast.makeText(this, "Allow Baihe to display over other apps, then tap Start again.", Toast.LENGTH_LONG).show();
            startActivityForResult(new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                    Uri.parse("package:" + getPackageName())), ASK_OVERLAY);
            return;
        }
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, ASK_NOTIFY);
            return;
        }
        MediaProjectionManager manager = (MediaProjectionManager) getSystemService(MEDIA_PROJECTION_SERVICE);
        // From Android 14 the person may share one app only; the translator reads whatever app is open, so it asks for the whole screen.
        Intent ask = Build.VERSION.SDK_INT >= 34
                ? manager.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
                : manager.createScreenCaptureIntent();
        startActivityForResult(ask, ASK_CAPTURE);
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request == ASK_CAPTURE) {
            if (result == RESULT_OK && data != null) ScreenTranslateService.start(getApplicationContext(), result, data);
            finish();
        } else if (request == ASK_OVERLAY) {
            if (Settings.canDrawOverlays(this)) next();
            else finish();
        }
    }

    @Override
    public void onRequestPermissionsResult(int request, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(request, permissions, results);
        // The service runs either way; without the permission Android hides the Stop entry, so say where to stop it.
        if (request == ASK_NOTIFY && (results.length == 0 || results[0] != PackageManager.PERMISSION_GRANTED)) {
            Toast.makeText(this, "Without notifications, stop it from Grab settings.", Toast.LENGTH_LONG).show();
        }
        next();
    }
}
