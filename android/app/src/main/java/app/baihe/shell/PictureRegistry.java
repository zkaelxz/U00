package app.baihe.shell;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * The picture addresses found for the chapters a Baihe page asked about. Only an address listed here for the
 * page's own id can be fetched, so the app never acts as an open proxy for an address the page makes up.
 */
final class PictureRegistry {
    static final class Listed {
        final String referer;
        final List<String> urls;

        Listed(String referer, List<String> urls) {
            this.referer = referer;
            this.urls = urls;
        }
    }

    private static final int KEEP = 4;

    private final Map<String, Listed> entries = new LinkedHashMap<String, Listed>(8, 0.75f, false) {
        @Override
        protected boolean removeEldestEntry(Map.Entry<String, Listed> eldest) {
            return size() > KEEP;
        }
    };

    synchronized void put(String id, String referer, List<String> urls) {
        entries.remove(id);
        entries.put(id, new Listed(referer, new ArrayList<>(urls)));
    }

    /** The registered address and referer for page `index` of chapter `id`, or null. */
    synchronized String[] find(String id, int index) {
        Listed entry = entries.get(id);
        if (entry == null || index < 0 || index >= entry.urls.size()) return null;
        return new String[] {entry.urls.get(index), entry.referer};
    }

    /** `/phone-page/<id>/<n>` split into its id and number, or null for any other path. */
    static String[] parsePath(String path) {
        if (path == null || !path.startsWith("/phone-page/")) return null;
        String[] parts = path.substring("/phone-page/".length()).split("/");
        if (parts.length != 2 || parts[0].isEmpty() || parts[0].length() > 64 || !parts[1].matches("[0-9]{1,5}")) {
            return null;
        }
        return parts;
    }
}
