package app.baihe.shell;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.RectF;
import android.text.Layout;
import android.text.StaticLayout;
import android.text.TextPaint;
import android.view.View;

import java.util.List;

/** Draws the English boxes of a screen read over the screen, each on its balloon's own colour. */
final class ScreenOverlayView extends View {
    private static final float MIN_SP = 9f, MAX_SP = 22f;
    private final List<ScreenRegions.Box> boxes;
    private final Paint fill = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final TextPaint ink = new TextPaint(Paint.ANTI_ALIAS_FLAG);
    private final float sp;
    private final int pad;

    ScreenOverlayView(Context context, List<ScreenRegions.Box> boxes) {
        super(context);
        this.boxes = boxes;
        this.sp = context.getResources().getDisplayMetrics().scaledDensity;
        this.pad = Math.round(4 * context.getResources().getDisplayMetrics().density);
    }

    @Override
    protected void onDraw(Canvas canvas) {
        for (ScreenRegions.Box box : boxes) {
            fill.setColor(box.paper);
            float r = Math.min(box.w, box.h) * 0.2f;
            canvas.drawRoundRect(new RectF(box.x, box.y, box.x + box.w, box.y + box.h), r, r, fill);
            ink.setColor(box.ink);
            StaticLayout layout = fit(box);
            canvas.save();
            // Centred in the box, so the English sits where the source lettering was.
            canvas.translate(box.x + pad, box.y + Math.max(0, (box.h - layout.getHeight()) / 2f));
            canvas.clipRect(0, 0, box.w - 2 * pad, box.h);
            layout.draw(canvas);
            canvas.restore();
        }
    }

    /** The largest size in range whose wrapped text fits the box; the smallest when none does. */
    private StaticLayout fit(ScreenRegions.Box box) {
        int width = Math.max(1, box.w - 2 * pad);
        StaticLayout best = null;
        for (float size = MAX_SP; size >= MIN_SP; size -= 1f) {
            ink.setTextSize(size * sp);
            best = StaticLayout.Builder.obtain(box.text, 0, box.text.length(), ink, width)
                    .setAlignment(Layout.Alignment.ALIGN_CENTER).build();
            if (best.getHeight() <= box.h - pad) break;
        }
        return best;
    }
}
