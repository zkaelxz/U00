package app.baihe.shell;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/**
 * The translated text boxes of one screen read, placed on the screen. The PC answers in pixels of
 * the picture it was sent, so each box is scaled to the screen it came from.
 */
final class ScreenRegions {
    private ScreenRegions() {}

    static final class Box {
        final int x, y, w, h;
        final String text;
        /** The balloon's own colour, so the English covers the source lettering without a white patch. */
        final int paper;
        /** Black or white, whichever reads on {@link #paper}. */
        final int ink;

        Box(int x, int y, int w, int h, String text, int paper) {
            this.x = x;
            this.y = y;
            this.w = w;
            this.h = h;
            this.text = text;
            this.paper = paper;
            this.ink = luminance(paper) > 140 ? 0xFF000000 : 0xFFFFFFFF;
        }
    }

    /** Boxes with English to show, in reading order; text the PC left as drawn or could not translate is skipped. */
    static List<Box> parse(JSONObject answer, int screenW, int screenH) {
        return parse(answer, screenW, screenH, 0, 0);
    }

    /** The same for a read of one box of the screen: the picture sent was `screenW` by `screenH` pixels of the screen, starting at (offsetX, offsetY). */
    static List<Box> parse(JSONObject answer, int screenW, int screenH, int offsetX, int offsetY) {
        List<Box> boxes = new ArrayList<>();
        JSONArray pages = answer == null ? null : answer.optJSONArray("pages");
        JSONObject page = pages == null ? null : pages.optJSONObject(0);
        if (page == null) return boxes;
        int sentW = page.optInt("width", 0), sentH = page.optInt("height", 0);
        JSONArray regions = page.optJSONArray("regions");
        if (regions == null || sentW <= 0 || sentH <= 0) return boxes;
        double sx = (double) screenW / sentW, sy = (double) screenH / sentH;
        List<JSONObject> ordered = new ArrayList<>();
        for (int i = 0; i < regions.length(); i++) {
            JSONObject r = regions.optJSONObject(i);
            if (r != null) ordered.add(r);
        }
        ordered.sort((a, b) -> Integer.compare(a.optInt("reading_order", 0), b.optInt("reading_order", 0)));
        for (JSONObject r : ordered) {
            String text = r.optString("translated_text", "").trim();
            if (text.isEmpty() || r.optBoolean("left_alone", false) || r.optBoolean("untranslated", false)) continue;
            if (r.optBoolean("caps", false)) text = text.toUpperCase(java.util.Locale.ROOT);
            int w = (int) Math.round(r.optInt("w", 0) * sx), h = (int) Math.round(r.optInt("h", 0) * sy);
            if (w < 8 || h < 8) continue;
            boxes.add(new Box(offsetX + (int) Math.round(r.optInt("x", 0) * sx), offsetY + (int) Math.round(r.optInt("y", 0) * sy),
                    w, h, text, parseColour(r.optString("paper", ""))));
        }
        return boxes;
    }

    static int parseColour(String hex) {
        if (hex != null && hex.matches("#[0-9a-fA-F]{6}")) return 0xFF000000 | Integer.parseInt(hex.substring(1), 16);
        return 0xFFFFFFFF;
    }

    private static int luminance(int argb) {
        int r = (argb >> 16) & 0xFF, g = (argb >> 8) & 0xFF, b = argb & 0xFF;
        return (r * 299 + g * 587 + b * 114) / 1000;
    }
}
