package app.baihe.shell;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.graphics.drawable.GradientDrawable;
import android.hardware.display.DisplayManager;
import android.hardware.display.VirtualDisplay;
import android.media.Image;
import android.media.ImageReader;
import android.media.projection.MediaProjection;
import android.media.projection.MediaProjectionManager;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.IBinder;
import android.os.Looper;
import android.util.DisplayMetrics;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowManager;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.nio.ByteBuffer;
import java.util.List;

/**
 * The phone's on-screen translator: a floating button over any app. One tap reads the screen once,
 * the PC answers with the English text boxes, and they are drawn over the screen until the next tap.
 *
 * Nothing of the screen is kept. The picture exists only as memory: a frame from the capture, a
 * bitmap, the JPEG bytes sent to the PC. This class never opens a file or the gallery, and the
 * capture session (with Android's own consent) ends with Stop or a revoked share (newer Android versions also end it when the phone locks).
 */
public class ScreenTranslateService extends Service {
    private static final String CHANNEL = "screen_translate";
    private static final int NOTIFICATION_ID = 21;
    static final String ACTION_START = "app.baihe.shell.SCREEN_START";
    static final String ACTION_STOP = "app.baihe.shell.SCREEN_STOP";
    static final String EXTRA_RESULT_CODE = "result_code";
    static final String EXTRA_DATA = "data";
    /** A new frame after the button is hidden proves the button is not in the picture; this bounds the wait. */
    private static final long FRAME_WAIT_MS = 1500;
    /** Short on purpose: an unreachable PC is a message, not a long wait. */
    private static final int READ_TIMEOUT_MS = 90_000;
    private static final int JPEG_QUALITY = 88;
    static final String KEY_LANGUAGE = "screen_language";
    /** On: a tap asks for a dragged box and only that part of the screen is read. */
    static final String KEY_AREA_MODE = "screen_area_mode";
    /** The reader the PC uses; a screen has no address to learn the language from, so the person picks one. */
    static final String[] LANGUAGES = {"ko", "zh", "ja"};

    private static volatile boolean running;

    private final Handler main = new Handler(Looper.getMainLooper());
    private HandlerThread worker;
    private Handler work;
    private WindowManager windows;
    private MediaProjection projection;
    private VirtualDisplay display;
    private ImageReader reader;
    private int width, height, density;
    private TextView button;
    private WindowManager.LayoutParams buttonParams;
    private ScreenOverlayView overlay;
    private ScreenAreaPickView picker;
    private boolean busy;
    private volatile boolean destroyed;
    private volatile String language = "";
    private volatile BaiheClient client;
    private MediaProjection.Callback stopCallback;

    static boolean isRunning() {
        return running;
    }

    /** Never throws: Android can refuse to start a foreground service. */
    static void start(Context context, int resultCode, Intent data) {
        try {
            Intent intent = new Intent(context, ScreenTranslateService.class).setAction(ACTION_START)
                    .putExtra(EXTRA_RESULT_CODE, resultCode).putExtra(EXTRA_DATA, data);
            context.startForegroundService(intent);
        } catch (RuntimeException ignored) {
            // The person taps Start again.
        }
    }

    static void stop(Context context) {
        try {
            context.stopService(new Intent(context, ScreenTranslateService.class));
        } catch (RuntimeException ignored) {
            // Already stopped.
        }
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            stopSelf();
            return START_NOT_STICKY;
        }
        if (projection != null) return START_NOT_STICKY;
        // The foreground service must be up before the projection is made (Android 14).
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                startForeground(NOTIFICATION_ID, notification(), ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION);
            } else {
                startForeground(NOTIFICATION_ID, notification());
            }
        } catch (RuntimeException e) {
            toast("Screen translate could not start.");
            stopSelf();
            return START_NOT_STICKY;
        }
        Intent data = intent == null ? null : intent.getParcelableExtra(EXTRA_DATA);
        int code = intent == null ? 0 : intent.getIntExtra(EXTRA_RESULT_CODE, 0);
        if (data == null || !begin(code, data)) {
            toast("Screen translate could not start.");
            stopSelf();
            return START_NOT_STICKY;
        }
        running = true;
        return START_NOT_STICKY;
    }

    private boolean begin(int code, Intent data) {
        try {
            windows = (WindowManager) getSystemService(WINDOW_SERVICE);
            MediaProjectionManager manager = (MediaProjectionManager) getSystemService(MEDIA_PROJECTION_SERVICE);
            projection = manager.getMediaProjection(code, data);
            if (projection == null) return false;
            worker = new HandlerThread("screen-translate");
            worker.start();
            work = new Handler(worker.getLooper());
            // Android 14 refuses a projection with no callback; it also ends on a locked phone or a revoked share.
            stopCallback = new MediaProjection.Callback() {
                @Override
                public void onStop() {
                    main.post(() -> {
                        if (destroyed) return;
                        toast("Screen translate stopped.");
                        stopSelf();
                    });
                }
            };
            projection.registerCallback(stopCallback, main);
            measure();
            reader = ImageReader.newInstance(width, height, PixelFormat.RGBA_8888, 2);
            display = projection.createVirtualDisplay("baihe-screen-translate", width, height, density,
                    DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, null, null, null);
            showButton();
            return true;
        } catch (RuntimeException e) {
            return false;
        }
    }

    private void measure() {
        DisplayMetrics metrics = new DisplayMetrics();
        windows.getDefaultDisplay().getRealMetrics(metrics);
        width = metrics.widthPixels;
        height = metrics.heightPixels;
        density = metrics.densityDpi;
    }

    @SuppressWarnings("deprecation")
    private WindowManager.LayoutParams overlayParams(int w, int h, int flags) {
        WindowManager.LayoutParams p = new WindowManager.LayoutParams(w, h,
                WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY, flags, PixelFormat.TRANSLUCENT);
        p.gravity = Gravity.TOP | Gravity.START;
        if (Build.VERSION.SDK_INT >= 28) {
            p.layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_ALWAYS;
        }
        return p;
    }

    private void showButton() {
        button = new TextView(this);
        button.setText("EN");
        button.setTextColor(Color.WHITE);
        button.setTextSize(15);
        button.setGravity(Gravity.CENTER);
        GradientDrawable shape = new GradientDrawable();
        shape.setShape(GradientDrawable.OVAL);
        shape.setColor(0xE62B5CE6);
        button.setBackground(shape);
        int size = (int) (56 * getResources().getDisplayMetrics().density);
        buttonParams = overlayParams(size, size, WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
                | WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL);
        buttonParams.x = width - size - 16;
        buttonParams.y = height / 3;
        button.setOnTouchListener(new View.OnTouchListener() {
            private int startX, startY;
            private float downX, downY;
            private boolean moved;

            @Override
            public boolean onTouch(View v, MotionEvent e) {
                switch (e.getActionMasked()) {
                    case MotionEvent.ACTION_DOWN:
                        startX = buttonParams.x;
                        startY = buttonParams.y;
                        downX = e.getRawX();
                        downY = e.getRawY();
                        moved = false;
                        return true;
                    case MotionEvent.ACTION_MOVE:
                        if (Math.abs(e.getRawX() - downX) > 12 || Math.abs(e.getRawY() - downY) > 12) moved = true;
                        if (moved) {
                            buttonParams.x = startX + (int) (e.getRawX() - downX);
                            buttonParams.y = startY + (int) (e.getRawY() - downY);
                            try {
                                windows.updateViewLayout(button, buttonParams);
                            } catch (RuntimeException ignored) {
                                // The view went away with the service.
                            }
                        }
                        return true;
                    case MotionEvent.ACTION_UP:
                        if (!moved) onTap();
                        return true;
                    default:
                        return true;
                }
            }
        });
        windows.addView(button, buttonParams);
    }

    /** A tap never reads by itself: capture happens only here, once per tap. */
    private void onTap() {
        if (busy) return;
        busy = true;
        SharedPreferences prefs = getSharedPreferences(GrabActivity.PREFS, MODE_PRIVATE);
        String server = prefs.getString(GrabActivity.KEY_SERVER, "");
        String token = prefs.getString(GrabActivity.KEY_TOKEN, "");
        if (server.isEmpty() || token.isEmpty()) {
            busy = false;
            toast("Connect Baihe first: Grab, then Settings.");
            return;
        }
        int chosen = prefs.getInt(KEY_LANGUAGE, 0);
        language = chosen >= 0 && chosen < LANGUAGES.length ? LANGUAGES[chosen] : "";
        // Gone before the capture, so neither the button nor the last English is read as text.
        removeOverlay();
        button.setVisibility(View.INVISIBLE);
        if (prefs.getBoolean(KEY_AREA_MODE, false)) {
            pickArea(server, token);
            return;
        }
        work.post(() -> readOnce(server, token, null));
    }

    /** Asks for a dragged box; the read starts when the finger lifts, and the layer is gone before the capture. */
    private void pickArea(String server, String token) {
        picker = new ScreenAreaPickView(this, new ScreenAreaPickView.Listener() {
            @Override
            public void onPicked(int[] box) {
                removePicker();
                work.post(() -> readOnce(server, token, new android.graphics.Rect(box[0], box[1], box[0] + box[2], box[1] + box[3])));
            }

            @Override
            public void onCancelled() {
                removePicker();
                busy = false;
                if (button != null) button.setVisibility(View.VISIBLE);
            }
        });
        WindowManager.LayoutParams p = overlayParams(width, height, WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
                | WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS | WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN);
        try {
            windows.addView(picker, p);
        } catch (RuntimeException e) {
            picker = null;
            busy = false;
            button.setVisibility(View.VISIBLE);
            toast("Could not draw over this screen.");
        }
    }

    private void removePicker() {
        if (picker == null) return;
        try {
            windows.removeView(picker);
        } catch (RuntimeException ignored) {
            // Already gone.
        }
        picker = null;
    }

    /** `area` is the box to read in screen pixels, or null for the whole screen. */
    private void readOnce(String server, String token, android.graphics.Rect area) {
        byte[] jpeg = null;
        android.graphics.Rect read = area;
        try {
            jpeg = grabFrame(area);
        } catch (RuntimeException | OutOfMemoryError e) {
            // Reported below.
        } finally {
            main.post(() -> {
                if (button != null) button.setVisibility(View.VISIBLE);
            });
        }
        if (jpeg == null) {
            finishRead(null, "Could not capture the screen. Try again.");
            return;
        }
        main.post(() -> {
            if (button != null) button.setText("…");
        });
        if (destroyed) return;
        BaiheClient client = new BaiheClient(server, token);
        client.readTimeoutMs = READ_TIMEOUT_MS;
        this.client = client;
        try {
            JSONObject answer = client.readScreen(jpeg, language);
            List<ScreenRegions.Box> boxes = read == null ? ScreenRegions.parse(answer, width, height)
                    : ScreenRegions.parse(answer, read.width(), read.height(), read.left, read.top);
            finishRead(boxes, boxes.isEmpty() ? "No text found on this screen." : null);
        } catch (BaiheClient.BridgeException e) {
            finishRead(null, e.status == 0 ? "Could not reach the PC. Try again when it is on." : e.getMessage());
        } catch (RuntimeException e) {
            finishRead(null, "The PC's answer could not be read. Try again.");
        } finally {
            // The bytes are dropped here; nothing was written anywhere.
            jpeg = null;
        }
    }

    /**
     * The screen as JPEG bytes, or null. The capture is attached to the reader only for this call, so
     * nothing is mirrored between taps, and the button is already hidden when it is attached.
     */
    private byte[] grabFrame(android.graphics.Rect area) {
        int oldW = width, oldH = height;
        measure();
        if (oldW != width || oldH != height) {
            // Rotated or resized since the session began.
            reader.close();
            reader = ImageReader.newInstance(width, height, PixelFormat.RGBA_8888, 2);
            display.resize(width, height, density);
        }
        try {
            // The hide takes a frame or two to reach the display; attaching after it means every frame is without the button.
            Thread.sleep(200);
            display.setSurface(reader.getSurface());
            long until = System.currentTimeMillis() + FRAME_WAIT_MS;
            while (System.currentTimeMillis() < until) {
                Image image = reader.acquireLatestImage();
                if (image != null) {
                    try {
                        return toJpeg(image, area);
                    } finally {
                        image.close();
                    }
                }
                Thread.sleep(40);
            }
            return null;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return null;
        } finally {
            display.setSurface(null);
        }
    }

    private byte[] toJpeg(Image image, android.graphics.Rect area) {
        int w = image.getWidth(), h = image.getHeight();
        Image.Plane plane = image.getPlanes()[0];
        int pixelStride = plane.getPixelStride(), rowStride = plane.getRowStride();
        // Some phones hand over a buffer shorter than rowStride * height; copy it into a full-size one first.
        ByteBuffer full = ByteBuffer.allocate(rowStride * h);
        full.put(plane.getBuffer());
        full.rewind();
        Bitmap padded = Bitmap.createBitmap(rowStride / pixelStride, h, Bitmap.Config.ARGB_8888);
        Bitmap cropped = null;
        try {
            padded.copyPixelsFromBuffer(full);
            cropped = Bitmap.createBitmap(padded, 0, 0, w, h);
            Bitmap part = null;
            try {
                // Only the dragged box leaves the phone; a screen that rotated since the drag clips it to the new one.
                if (area != null) {
                    android.graphics.Rect inside = new android.graphics.Rect(area);
                    if (!inside.intersect(0, 0, w, h)) return null;
                    part = Bitmap.createBitmap(cropped, inside.left, inside.top, inside.width(), inside.height());
                }
                ByteArrayOutputStream out = new ByteArrayOutputStream(512 * 1024);
                (part != null ? part : cropped).compress(Bitmap.CompressFormat.JPEG, JPEG_QUALITY, out);
                return out.toByteArray();
            } finally {
                if (part != null) part.recycle();
            }
        } finally {
            padded.recycle();
            if (cropped != null && cropped != padded) cropped.recycle();
        }
    }

    private void finishRead(List<ScreenRegions.Box> boxes, String message) {
        main.post(() -> {
            // Stop may have come while the PC was still answering; nothing is drawn after it.
            if (destroyed) return;
            busy = false;
            if (button != null) button.setText("EN");
            if (message != null) toast(message);
            if (boxes != null && !boxes.isEmpty()) showOverlay(boxes);
        });
    }

    private void showOverlay(List<ScreenRegions.Box> boxes) {
        removeOverlay();
        overlay = new ScreenOverlayView(this, boxes);
        // Touchable so a tap anywhere clears it; it sits under the button, which was added first and keeps working.
        overlay.setOnClickListener(v -> removeOverlay());
        WindowManager.LayoutParams p = overlayParams(width, height, WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
                | WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS | WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN);
        try {
            windows.addView(overlay, p);
            try {
                // Re-added so the button stays above the English.
                windows.removeView(button);
                windows.addView(button, buttonParams);
            } catch (RuntimeException ignored) {
                // The English still shows; a tap on it clears it.
            }
        } catch (RuntimeException e) {
            removeOverlay();
            toast("Could not draw over this screen.");
        }
    }

    private void removeOverlay() {
        if (overlay == null) return;
        try {
            windows.removeView(overlay);
        } catch (RuntimeException ignored) {
            // Already gone.
        }
        overlay = null;
    }

    private void toast(String text) {
        main.post(() -> Toast.makeText(getApplicationContext(), text, Toast.LENGTH_SHORT).show());
    }

    private Notification notification() {
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        manager.createNotificationChannel(new NotificationChannel(CHANNEL, "Screen translate",
                NotificationManager.IMPORTANCE_LOW));
        PendingIntent stop = PendingIntent.getService(this, 0,
                new Intent(this, ScreenTranslateService.class).setAction(ACTION_STOP),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        return new Notification.Builder(this, CHANNEL)
                .setSmallIcon(R.drawable.ic_quick)
                .setContentTitle("Screen translate is on")
                .setContentText("Tap the EN button to translate what is on screen. Nothing is saved.")
                .setOngoing(true)
                .addAction(new Notification.Action.Builder(null, "Stop", stop).build())
                .build();
    }

    @Override
    public void onDestroy() {
        destroyed = true;
        running = false;
        BaiheClient inFlight = client;
        // Off the main thread, as abort() requires; the answer of a read in flight is not wanted after Stop.
        if (inFlight != null) new Thread(inFlight::abort, "screen-translate-abort").start();
        removeOverlay();
        removePicker();
        try {
            if (button != null) windows.removeView(button);
        } catch (RuntimeException ignored) {
            // Already gone.
        }
        button = null;
        if (display != null) display.release();
        if (reader != null) reader.close();
        if (projection != null) {
            if (stopCallback != null) projection.unregisterCallback(stopCallback);
            projection.stop();
        }
        if (worker != null) worker.quitSafely();
        super.onDestroy();
    }
}
