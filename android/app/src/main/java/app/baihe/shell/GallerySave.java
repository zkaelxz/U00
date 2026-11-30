package app.baihe.shell;

import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.net.Uri;
import android.os.Build;
import android.provider.MediaStore;
import java.io.IOException;
import java.io.OutputStream;

/** Saves a grabbed page's photo into the phone's gallery under Pictures/Baihe, one folder per grab. */
final class GallerySave {
    private GallerySave() {}

    static final String ROOT = "Pictures/Baihe/";

    /** A folder name the media store accepts: the grab's name and start time, with anything odd replaced. */
    static String folderName(String runName, String stamp) {
        // No leading dot: a folder starting with one is hidden from the gallery.
        String name = runName == null ? "" : runName.replaceAll("[^A-Za-z0-9 ._-]", "_").replaceAll("^[ .]+", "").trim();
        if (name.length() > 40) name = name.substring(0, 40).trim();
        if (name.isEmpty()) name = "grab";
        return name + " " + stamp.replaceAll("[^0-9. -]", "_");
    }

    static String relativePath(String folder) {
        return ROOT + folder;
    }

    /** Matches only entries under the Baihe folder: the trailing slash keeps a sibling like "Baihe 2" out. */
    static String deleteSelection() {
        return MediaStore.Images.Media.RELATIVE_PATH + " LIKE '" + ROOT + "%'";
    }

    /**
     * Deletes every photo saved under Pictures/Baihe. Android lets an app delete only entries it created, so a
     * photo left by an earlier install may stay; the count is what was actually removed, or -1 when Android refused.
     */
    static int removeAll(Context context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return 0;
        try {
            return context.getContentResolver().delete(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, deleteSelection(), null);
        } catch (RuntimeException e) {
            return -1;
        }
    }

    /** The file's name for the picture sent as page {@code number} (from 1), so a gallery sorts them in page order. */
    static String fileName(int number) {
        return String.format(java.util.Locale.ROOT, "page-%03d.jpg", number);
    }

    /** The copy of a picture the PC left out, numbered like the page photo it duplicates. */
    static String notAPageName(int number) {
        return String.format(java.util.Locale.ROOT, "not-a-page-%03d.jpg", number);
    }

    /**
     * Writes {@code jpeg} to Pictures/Baihe/{@code folder}. Needs no permission from Android 10 on;
     * older phones would need storage access, so nothing is saved there. The entry's address, or null
     * when it could not be saved: a failure here must never stop the page being sent.
     */
    static Uri save(Context context, String folder, String name, byte[] jpeg) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return null;
        try {
            return write(context.getContentResolver(), folder, name, jpeg);
        } catch (RuntimeException e) {
            return null;
        }
    }

    /** Removes an entry saved earlier, so a page taken again replaces its photo instead of sitting beside it. */
    static void remove(Context context, Uri uri) {
        try {
            context.getContentResolver().delete(uri, null, null);
        } catch (RuntimeException ignored) {
            // The old photo stays beside the new one; nothing more can be done.
        }
    }

    private static Uri write(ContentResolver resolver, String folder, String name, byte[] jpeg) {
        ContentValues values = new ContentValues();
        values.put(MediaStore.Images.Media.DISPLAY_NAME, name);
        values.put(MediaStore.Images.Media.MIME_TYPE, "image/jpeg");
        values.put(MediaStore.Images.Media.RELATIVE_PATH, relativePath(folder));
        Uri uri = resolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values);
        if (uri == null) return null;
        try (OutputStream out = resolver.openOutputStream(uri)) {
            if (out == null) return null;
            out.write(jpeg);
            return uri;
        } catch (IOException | RuntimeException e) {
            try {
                resolver.delete(uri, null, null);
            } catch (RuntimeException ignored) {
                // The half-written entry stays; nothing more can be done about it.
            }
            return null;
        }
    }
}
