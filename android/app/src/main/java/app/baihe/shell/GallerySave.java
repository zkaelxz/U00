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

    /** A folder name the media store accepts: the grab's name and start time, with anything odd replaced. */
    static String folderName(String runName, String stamp) {
        String name = runName == null ? "" : runName.replaceAll("[^A-Za-z0-9 ._-]", "_").trim();
        if (name.length() > 40) name = name.substring(0, 40).trim();
        if (name.isEmpty()) name = "grab";
        return name + " " + stamp.replaceAll("[^0-9. -]", "_");
    }

    /** The file's name for the picture sent as page {@code number} (from 1), so a gallery sorts them in page order. */
    static String fileName(int number) {
        return String.format(java.util.Locale.ROOT, "page-%03d.jpg", number);
    }

    /**
     * Writes {@code jpeg} to Pictures/Baihe/{@code folder}. Needs no permission from Android 10 on;
     * older phones would need storage access, so nothing is saved there. False when it could not be saved.
     */
    static boolean save(Context context, String folder, String name, byte[] jpeg) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return false;
        ContentResolver resolver = context.getContentResolver();
        ContentValues values = new ContentValues();
        values.put(MediaStore.Images.Media.DISPLAY_NAME, name);
        values.put(MediaStore.Images.Media.MIME_TYPE, "image/jpeg");
        values.put(MediaStore.Images.Media.RELATIVE_PATH, "Pictures/Baihe/" + folder);
        Uri uri = resolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values);
        if (uri == null) return false;
        try (OutputStream out = resolver.openOutputStream(uri)) {
            if (out == null) return false;
            out.write(jpeg);
            return true;
        } catch (IOException | RuntimeException e) {
            try {
                resolver.delete(uri, null, null);
            } catch (RuntimeException ignored) {
                // The half-written entry stays; nothing more can be done about it.
            }
            return false;
        }
    }
}
