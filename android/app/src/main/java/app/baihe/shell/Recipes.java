package app.baihe.shell;

import android.content.Context;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.util.HashSet;
import java.util.Set;

/**
 * Reader scripts the PC hands this phone in place of the copies built into the app, so a site-layout fix needs no
 * app build. A stored script is hash-checked again each time it is read, and any doubt means the built-in copy.
 */
final class Recipes {
    static final String[] NAMES = {"series_page", "chapter_pages", "browse_cards"};
    static final int MAX_BODY_BYTES = 64 * 1024;
    /** The whole list the PC sends: three scripts of at most 64 KB, plus their wrapping. */
    static final int MAX_LIST_CHARS = 300_000;

    private static Recipes shared;

    private final File dir;
    // A script that read nothing is not trusted again until the app restarts, so a broken one cannot leave a site unreadable.
    private final Set<String> failed = new HashSet<>();

    Recipes(File dir) {
        this.dir = dir;
    }

    static synchronized Recipes shared(Context context) {
        if (shared == null) shared = new Recipes(new File(context.getFilesDir(), "recipes"));
        return shared;
    }

    private static boolean known(String name) {
        for (String n : NAMES) if (n.equals(name)) return true;
        return false;
    }

    static String sha256(String text) {
        try {
            byte[] sum = MessageDigest.getInstance("SHA-256").digest(text.getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder();
            for (byte b : sum) hex.append(String.format("%02x", b));
            return hex.toString();
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    /**
     * Takes the PC's list, [{name, version, sha256, body}]. A script is stored when its hash and size are right and
     * its version differs from the stored one; one missing from the list is removed, so an empty list puts every
     * built-in copy back. Returns how many were stored.
     */
    synchronized int accept(String json) {
        if (json == null || json.length() > MAX_LIST_CHARS) return 0;
        JSONArray list;
        try {
            list = new JSONArray(json);
        } catch (JSONException e) {
            return 0;
        }
        Set<String> listed = new HashSet<>();
        int stored = 0;
        for (int i = 0; i < list.length(); i++) {
            JSONObject o = list.optJSONObject(i);
            if (o == null) continue;
            String name = o.optString("name", "");
            String body = o.optString("body", "");
            int version = o.optInt("version", 0);
            if (!known(name) || version < 1) continue;
            listed.add(name);
            if (body.getBytes(StandardCharsets.UTF_8).length > MAX_BODY_BYTES || !sha256(body).equals(o.optString("sha256", ""))) {
                remove(name);
                continue;
            }
            // A deleted-then-replaced script can reuse a version number, so the hash is compared too.
            if (version == storedVersion(name) && o.optString("sha256", "").equals(storedSha(name))) continue;
            if (write(name, version, body)) {
                stored++;
                failed.remove(name);
            }
        }
        for (String n : NAMES) if (!listed.contains(n)) remove(n);
        return stored;
    }

    /** The script to run: the PC's copy when it is stored, intact and has not failed, otherwise `builtin`. */
    synchronized String script(String name, String builtin) {
        if (!known(name) || failed.contains(name)) return builtin;
        try {
            String[] meta = new String(Files.readAllBytes(new File(dir, name + ".meta").toPath()), StandardCharsets.UTF_8).split("\n");
            String body = new String(Files.readAllBytes(new File(dir, name + ".js").toPath()), StandardCharsets.UTF_8);
            return meta.length == 2 && sha256(body).equals(meta[1]) ? body : builtin;
        } catch (IOException | RuntimeException e) {
            return builtin;
        }
    }

    synchronized boolean hasRecipe(String name) {
        return known(name) && !failed.contains(name) && new File(dir, name + ".meta").exists();
    }

    synchronized void markFailed(String name) {
        failed.add(name);
    }

    private String storedSha(String name) {
        try {
            String[] meta = new String(Files.readAllBytes(new File(dir, name + ".meta").toPath()), StandardCharsets.UTF_8).split("\n");
            return meta.length == 2 ? meta[1] : "";
        } catch (IOException | RuntimeException e) {
            return "";
        }
    }

    private int storedVersion(String name) {
        try {
            String[] meta = new String(Files.readAllBytes(new File(dir, name + ".meta").toPath()), StandardCharsets.UTF_8).split("\n");
            return Integer.parseInt(meta[0].trim());
        } catch (IOException | RuntimeException e) {
            return 0;
        }
    }

    private boolean write(String name, int version, String body) {
        try {
            if (!dir.isDirectory() && !dir.mkdirs()) return false;
            File js = new File(dir, name + ".js");
            File tmp = new File(dir, name + ".js.tmp");
            Files.write(tmp.toPath(), body.getBytes(StandardCharsets.UTF_8));
            Files.move(tmp.toPath(), js.toPath(), StandardCopyOption.REPLACE_EXISTING);
            // The meta file goes last: a script without one is never used.
            Files.write(new File(dir, name + ".meta").toPath(), (version + "\n" + sha256(body)).getBytes(StandardCharsets.UTF_8));
            return true;
        } catch (IOException e) {
            return false;
        }
    }

    private void remove(String name) {
        new File(dir, name + ".meta").delete();
        new File(dir, name + ".js").delete();
    }
}
