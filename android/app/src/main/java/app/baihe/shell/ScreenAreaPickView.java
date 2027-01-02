package app.baihe.shell;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.DashPathEffect;
import android.graphics.Paint;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;

/** A dim layer over the screen where a finger drags the box to read; a tap or a too-small drag cancels. */
final class ScreenAreaPickView extends View {
    interface Listener {
        /** {left, top, width, height} in screen pixels. */
        void onPicked(int[] box);

        void onCancelled();
    }

    private final Listener listener;
    private final Paint scrim = new Paint();
    private final Paint frame = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint hint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final int minPx;
    private float downX, downY, curX, curY;
    private boolean dragging;

    ScreenAreaPickView(Context context, Listener listener) {
        super(context);
        this.listener = listener;
        float density = context.getResources().getDisplayMetrics().density;
        minPx = Math.round(ScreenArea.MIN_DP * density);
        scrim.setColor(0x33000000);
        frame.setStyle(Paint.Style.STROKE);
        frame.setStrokeWidth(2 * density);
        frame.setColor(0xFFFFFFFF);
        frame.setPathEffect(new DashPathEffect(new float[] {12 * density, 8 * density}, 0));
        hint.setColor(0xFFFFFFFF);
        hint.setTextSize(16 * context.getResources().getDisplayMetrics().scaledDensity);
        hint.setTextAlign(Paint.Align.CENTER);
        hint.setShadowLayer(4 * density, 0, 0, 0xFF000000);
        setContentDescription("Drag a box around the text to translate. Tap to cancel.");
    }

    @Override
    public boolean onTouchEvent(MotionEvent e) {
        switch (e.getActionMasked()) {
            case MotionEvent.ACTION_DOWN:
                downX = curX = e.getRawX();
                downY = curY = e.getRawY();
                dragging = true;
                invalidate();
                return true;
            case MotionEvent.ACTION_MOVE:
                curX = e.getRawX();
                curY = e.getRawY();
                invalidate();
                return true;
            case MotionEvent.ACTION_UP:
                dragging = false;
                int[] box = ScreenArea.box(downX, downY, e.getRawX(), e.getRawY(), getWidth(), getHeight(), minPx);
                if (box == null) listener.onCancelled();
                else listener.onPicked(box);
                return true;
            case MotionEvent.ACTION_CANCEL:
                dragging = false;
                listener.onCancelled();
                return true;
            default:
                return true;
        }
    }

    @Override
    protected void onDraw(Canvas canvas) {
        canvas.drawRect(0, 0, getWidth(), getHeight(), scrim);
        if (dragging) {
            canvas.drawRect(Math.min(downX, curX), Math.min(downY, curY), Math.max(downX, curX), Math.max(downY, curY), frame);
        } else {
            canvas.drawText("Drag a box around the text. Tap to cancel.", getWidth() / 2f, getHeight() / 3f, hint);
        }
    }
}
