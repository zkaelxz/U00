package app.baihe.shell;

import android.graphics.Canvas;
import android.graphics.ColorFilter;
import android.graphics.Paint;
import android.graphics.PixelFormat;
import android.graphics.RectF;
import android.graphics.drawable.Drawable;

/** The on/off switch Grab's settings draw in the page's theme colours, so a row of switches matches the web app. */
final class GrabSwitch extends Drawable {
    private final boolean on;
    private final int accent;
    private final int edge;
    private final int knob;
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);

    GrabSwitch(boolean on, GrabUi.Palette p) {
        this.on = on;
        this.accent = p.accent;
        this.edge = p.fieldEdge;
        this.knob = p.onAccent;
    }

    @Override
    public void draw(Canvas canvas) {
        float w = getBounds().width();
        float h = getBounds().height();
        RectF track = new RectF(getBounds().left, getBounds().top, getBounds().left + w, getBounds().top + h);
        paint.setStyle(Paint.Style.FILL);
        paint.setColor(on ? accent : edge);
        canvas.drawRoundRect(track, h / 2f, h / 2f, paint);
        float radius = h * 0.38f;
        float cx = on ? track.right - h / 2f : track.left + h / 2f;
        // An off knob stays light on the grey track, as in the web app.
        paint.setColor(knob);
        canvas.drawCircle(cx, track.centerY(), radius, paint);
    }

    @Override
    public void setAlpha(int alpha) {
        paint.setAlpha(alpha);
    }

    @Override
    public void setColorFilter(ColorFilter filter) {
        paint.setColorFilter(filter);
    }

    @Override
    public int getOpacity() {
        return PixelFormat.TRANSLUCENT;
    }
}
