package app.baihe.shell;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Base64;
import java.util.List;

/**
 * Reads the pages of a no-save bridge answer for Quick read. Nothing here touches the phone's
 * storage; the reader writes the images it gets.
 */
final class QuickRead {
    private static final String JPEG_PREFIX = "data:image/jpeg;base64,";

    private QuickRead() {}

    /**
     * The JPEG bytes of each page the server typeset, in page order. A page with no typeset
     * image (nothing to translate, or the redraw failed) is left out and counted by the caller
     * from the difference, because there is no plain-boxes view to fall back to here.
     */
    static List<byte[]> typesetPages(JSONObject answer) {
        List<byte[]> out = new ArrayList<>();
        JSONArray pages = answer.optJSONArray("pages");
        if (pages == null) return out;
        for (int i = 0; i < pages.length(); i++) {
            JSONObject page = pages.optJSONObject(i);
            byte[] jpeg = page == null ? null : decode(page.optString("typeset_image", ""));
            if (jpeg != null) out.add(jpeg);
        }
        return out;
    }

    /**
     * The picture the phone itself sent under `key`, shown for a page the PC returned without a
     * redraw (no text to translate, or the redraw failed), so the chapter has no holes.
     */
    static byte[] original(List<PageImage> batch, String key) {
        if (key == null || key.isEmpty()) return null;
        for (PageImage image : batch) {
            if (!key.equals(image.key) || image.base64.isEmpty()) continue;
            try {
                byte[] bytes = Base64.getMimeDecoder().decode(image.base64);
                return bytes.length == 0 ? null : bytes;
            } catch (IllegalArgumentException e) {
                return null;
            }
        }
        return null;
    }

    /** The pictures the phone sent for a chunk, top to bottom: its own key, then each slice the server joined into it. */
    static List<PageImage> slices(List<PageImage> batch, String key, List<String> merged) {
        List<String> keys = new ArrayList<>();
        keys.add(key);
        keys.addAll(merged);
        List<PageImage> out = new ArrayList<>();
        for (String k : keys) {
            if (k == null || k.isEmpty()) continue;
            for (PageImage image : batch) {
                if (k.equals(image.key)) {
                    out.add(image);
                    break;
                }
            }
        }
        return out;
    }

    /**
     * The original art of a redrawn chunk: every slice joined into it, stacked as the server stacked
     * them, so it is as tall as the redraw. Null when any slice's bytes are not at hand.
     */
    static byte[] originalOfChunk(List<PageImage> batch, String key, List<String> merged) {
        if (merged.isEmpty()) return original(batch, key);
        List<PageImage> slices = slices(batch, key, merged);
        if (slices.size() != merged.size() + 1) return null;
        List<byte[]> pictures = new ArrayList<>();
        for (PageImage slice : slices) {
            byte[] bytes = original(batch, slice.key);
            if (bytes == null) return null;
            pictures.add(bytes);
        }
        return stack(pictures);
    }

    /**
     * Every slice of a chunk, when some were never sent as bytes (the PC downloaded them) and each can
     * be fetched by address; else null. One slice left out would put the art out of line with the redraw.
     */
    static List<PageImage> addressSlices(List<PageImage> batch, String key, List<String> merged) {
        List<PageImage> slices = slices(batch, key, merged);
        if (slices.size() != merged.size() + 1) return null;
        boolean anyAddressOnly = false;
        for (PageImage slice : slices) {
            if (!slice.base64.isEmpty()) continue;
            if (!slice.url.startsWith("http")) return null;
            anyAddressOnly = true;
        }
        return anyAddressOnly ? slices : null;
    }

    /** The pictures top to bottom as one JPEG, as wide as the first; null when one cannot be decoded. */
    static byte[] stack(List<byte[]> pictures) {
        if (pictures.size() == 1) return pictures.get(0);
        List<android.graphics.Bitmap> parts = new ArrayList<>();
        android.graphics.Bitmap joined = null;
        try {
            int height = 0;
            for (byte[] bytes : pictures) {
                android.graphics.Bitmap part = android.graphics.BitmapFactory.decodeByteArray(bytes, 0, bytes.length);
                if (part == null) return null;
                parts.add(part);
                height += part.getHeight();
            }
            joined = android.graphics.Bitmap.createBitmap(parts.get(0).getWidth(), height, android.graphics.Bitmap.Config.ARGB_8888);
            android.graphics.Canvas canvas = new android.graphics.Canvas(joined);
            // The server's join paints on white too, so a transparent slice looks the same in both.
            canvas.drawColor(0xFFFFFFFF);
            int top = 0;
            for (android.graphics.Bitmap part : parts) {
                canvas.drawBitmap(part, 0, top, null);
                top += part.getHeight();
            }
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            return joined.compress(android.graphics.Bitmap.CompressFormat.JPEG, 90, out) ? out.toByteArray() : null;
        } catch (OutOfMemoryError tooBig) {
            return null;
        } finally {
            for (android.graphics.Bitmap part : parts) part.recycle();
            if (joined != null) joined.recycle();
        }
    }

    /** The address the phone grabbed the picture under `key` from, for a report; empty when unknown. */
    static String sourceUrl(List<PageImage> batch, String key) {
        if (key == null || key.isEmpty()) return "";
        for (PageImage image : batch) if (key.equals(image.key)) return image.url;
        return "";
    }

    /** Only the server's own jpeg data: URL is accepted; anything else is ignored, never written. */
    static byte[] decode(String dataUrl) {
        if (dataUrl == null || !dataUrl.startsWith(JPEG_PREFIX)) return null;
        try {
            byte[] bytes = Base64.getDecoder().decode(dataUrl.substring(JPEG_PREFIX.length()));
            return bytes.length == 0 ? null : bytes;
        } catch (IllegalArgumentException e) {
            return null;
        }
    }

    /**
     * The first warning the PC attached to any page (no translation engine set, a failed
     * translation, a failed redraw), so a page that comes back with nothing to show says why.
     */
    static String firstWarning(JSONObject answer) {
        JSONArray pages = answer.optJSONArray("pages");
        for (int i = 0; pages != null && i < pages.length(); i++) {
            JSONObject page = pages.optJSONObject(i);
            JSONArray notes = page == null ? null : page.optJSONArray("notes");
            for (int j = 0; notes != null && j < notes.length(); j++) {
                JSONArray note = notes.optJSONArray(j);
                if (note == null || note.length() < 2 || !"warning".equals(note.optString(0))) continue;
                String text = note.optString(note.length() - 1, "");
                if (!text.isEmpty()) return text.length() > 200 ? text.substring(0, 200) : text;
            }
        }
        return "";
    }

    static String summary(int shown, int received, String firstError) {
        StringBuilder out = new StringBuilder();
        if (shown == 0) out.append("Nothing could be translated and redrawn on this page");
        else out.append("Opened ").append(shown).append(" of ").append(received).append(" pages");
        if (firstError != null && !firstError.isEmpty()) out.append(". ").append(firstError);
        return out.toString();
    }

    private static final int MISSING_PAGES_NAMED = 12;

    /**
     * Pictures are numbered down the reader page, so a repeated or unreadable picture shifts them
     * from the PC's own page numbers. Empty when every picture was photographed. Otherwise the line that must lead the
     * closing summary: a chapter that lost pages is a failure to read in full, never a quiet success.
     */
    static String incomplete(int shown, int found, java.util.SortedSet<Integer> missing, int unreadable) {
        return incomplete(shown, found, missing, unreadable, java.util.Collections.emptyMap());
    }

    /** As above, naming why each missing picture could not be photographed. */
    static String incomplete(int shown, int found, java.util.SortedSet<Integer> missing, int unreadable,
                             java.util.Map<Integer, String> reasons) {
        if (missing.isEmpty() && unreadable <= 0) return "";
        StringBuilder out = new StringBuilder("INCOMPLETE: ").append(shown).append(" of ").append(found).append(" pages");
        if (!missing.isEmpty()) {
            out.append(", never photographed: picture");
            if (missing.size() > 1) out.append('s');
            out.append(' ');
            int named = 0;
            for (int page : missing) {
                if (named == MISSING_PAGES_NAMED) {
                    out.append(" and ").append(missing.size() - named).append(" more");
                    break;
                }
                if (named++ > 0) out.append(", ");
                out.append(page);
                String why = reasons.get(page);
                if (why != null && !why.isEmpty()) out.append(" (").append(why).append(')');
            }
        } else if (unreadable > 0) out.append(", ").append(unreadable).append(unreadable == 1 ? " picture" : " pictures").append(" could not be read");
        return out.append(". Save the chapter again to fill the gaps.").toString();
    }

    /**
     * Where every picture went: the pictures found less those the PC left out are the real pages, which
     * were opened (a joined picture answers for the slices it holds), never photographed, or failed.
     * Anything else is named as unaccounted for. Empty when every picture simply opened.
     */
    /**
     * Whether the page count can balance: false once the run was cancelled, cut short, refused, stopped by the PC
     * or lost an answer. A picture the PC merely left out does not count: pageAccount lists those itself.
     */
    static boolean accountAddsUp(boolean cancelled, boolean truncated, boolean lostAnswer, boolean refused, boolean runBroke) {
        return !(cancelled || truncated || lostAnswer || refused || runBroke);
    }

    static String pageAccount(int pictures, int leftOut, int opened, int joined, int neverPhotographed, int failed) {
        int real = pictures - leftOut;
        int unaccounted = real - opened - joined - neverPhotographed - failed;
        if (pictures <= 0 || (leftOut == 0 && joined == 0 && neverPhotographed == 0 && failed == 0 && unaccounted == 0)) return "";
        StringBuilder out = new StringBuilder("Pages: ").append(real).append(" real (").append(pictures).append(" pictures");
        if (leftOut > 0) out.append(", ").append(leftOut).append(" left out by the PC");
        out.append("); opened ").append(opened);
        if (joined > 0) out.append(" plus ").append(joined).append(" joined into a neighbouring picture");
        if (neverPhotographed > 0) out.append("; never photographed ").append(neverPhotographed);
        if (failed > 0) out.append("; failed on the PC ").append(failed);
        if (unaccounted != 0) out.append("; ").append(Math.abs(unaccounted)).append(unaccounted > 0 ? " unaccounted for" : " more than expected");
        return out.toString();
    }

    private static final int FAILED_PAGES_NAMED = 10;

    /** `why` followed by each failed page (by number) and the PC's reason for it. */
    static String withFailedPages(String why, java.util.SortedMap<Integer, String> failed) {
        if (failed.isEmpty()) return why;
        StringBuilder out = new StringBuilder(why == null ? "" : why);
        if (out.length() > 0) out.append(". ");
        out.append(failed.size() == 1 ? "Page not opened: " : "Pages not opened: ");
        int named = 0;
        for (java.util.Map.Entry<Integer, String> entry : failed.entrySet()) {
            if (named == FAILED_PAGES_NAMED) {
                out.append("; and ").append(failed.size() - named).append(" more");
                break;
            }
            if (named++ > 0) out.append("; ");
            out.append(entry.getKey()).append(" (").append(entry.getValue().isEmpty() ? "no reason given" : entry.getValue()).append(")");
        }
        return out.toString();
    }

    /**
     * Untranslated regions plus warning notes of a page; fewer is a better read. It reads the
     * regions rather than `untranslated_lines` so a PC answer and the reader's saved sidecar
     * (PageReport.meta) count alike. -1 when the page holds no regions to judge by.
     */
    static int gaps(JSONObject page) {
        JSONArray regions = page.optJSONArray("regions");
        if (regions == null) return -1;
        int count = 0;
        for (int i = 0; i < regions.length(); i++) {
            JSONObject region = regions.optJSONObject(i);
            if (region != null && region.optBoolean("untranslated", false)) count++;
        }
        JSONArray notes = page.optJSONArray("notes");
        for (int i = 0; notes != null && i < notes.length(); i++) {
            JSONArray note = notes.optJSONArray(i);
            if (note != null && "warning".equals(note.optString(0))) count++;
        }
        return count;
    }
}
