package app.baihe.shell;

/** Approximate count of the distinct picture files a reader asks for (covers and thumbnails included, extensionless pages missed): a check on a chapter's length, not the length. */
final class PictureRequestCount {
    private static final java.util.Set<String> SEEN = java.util.Collections.synchronizedSet(new java.util.HashSet<>());
    private static final int CAP = 5000;

    private PictureRequestCount() {}

    static void reset() {
        SEEN.clear();
    }

    /** Whether `path` names a picture file; readers serve pages with an extension, icons and trackers mostly do not. */
    static boolean looksLikePicture(String path) {
        if (path == null) return false;
        String p = path.toLowerCase(java.util.Locale.ROOT);
        return p.endsWith(".jpg") || p.endsWith(".jpeg") || p.endsWith(".png") || p.endsWith(".webp") || p.endsWith(".avif");
    }

    /** Host and path only: the same page asked again with a fresh signed token is one picture. Called on request threads. */
    static void note(String host, String path) {
        if (host == null || !looksLikePicture(path) || SEEN.size() >= CAP) return;
        SEEN.add(host.toLowerCase(java.util.Locale.ROOT) + path);
    }

    static int count() {
        return SEEN.size();
    }

    /** The closing line's part, or empty when the reader asked for no pictures. */
    static String describe() {
        int n = count();
        return n == 0 ? "" : "reader asked for about " + n + (n == 1 ? " picture" : " pictures");
    }
}
