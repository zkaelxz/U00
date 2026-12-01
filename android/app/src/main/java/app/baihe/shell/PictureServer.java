package app.baihe.shell;

import android.webkit.CookieManager;
import android.webkit.WebResourceResponse;

import java.io.FilterInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.HashMap;
import java.util.Map;

/**
 * Fetches a chapter picture the registry lists, the way the site's own page would (its cookie, the phone's
 * browser identity, the chapter as referer), and hands it to Baihe's page. Baihe's own cookie is never sent:
 * the picture's host is never Baihe's, and the cookie sent is the one stored for that host.
 */
final class PictureServer {
    static final int MAX_BYTES = 15_000_000;
    private static final int MAX_HOPS = 3;
    private static final java.util.Set<String> RASTER = new java.util.HashSet<>(java.util.Arrays.asList(
            "image/jpeg", "image/png", "image/webp", "image/gif", "image/avif", "image/bmp"));

    private final PictureRegistry registry;
    private final PicturePolicy policy;

    PictureServer(PictureRegistry registry, PicturePolicy policy) {
        this.registry = registry;
        this.policy = policy;
    }

    /** The picture at `/phone-page/<id>/<n>`, or a 404 for anything not listed or not allowed. */
    WebResourceResponse serve(String path, String baiheAddress, String agent) {
        String[] parts = PictureRegistry.parsePath(path);
        if (parts == null) return notFound();
        String[] found = registry.find(parts[0], Integer.parseInt(parts[1]));
        if (found == null) return notFound();
        HttpURLConnection connection = null;
        try {
            String url = found[0];
            for (int hop = 0; hop <= MAX_HOPS; hop++) {
                // Each address, the first and every redirect, is judged again.
                if (!policy.allows(url, baiheAddress)) return notFound();
                connection = open(url, found[1], agent);
                int code = connection.getResponseCode();
                if (code >= 300 && code < 400) {
                    String location = connection.getHeaderField("Location");
                    connection.disconnect();
                    connection = null;
                    if (location == null) return notFound();
                    url = new URL(new URL(url), location).toString();
                    continue;
                }
                String type = connection.getContentType();
                String mime = type == null ? "" : type.split(";")[0].trim().toLowerCase(java.util.Locale.ROOT);
                // Raster pictures only: an SVG served from Baihe's origin could run script if it were ever opened.
                if (code != 200 || !RASTER.contains(mime) || connection.getContentLength() > MAX_BYTES) return notFound();
                Map<String, String> headers = new HashMap<>();
                headers.put("Cache-Control", "no-store");
                headers.put("Content-Security-Policy", "sandbox");
                WebResourceResponse answer = new WebResourceResponse(mime, null, 200, "OK", headers, new Capped(connection));
                // Only now does the stream own the connection; a failure above still disconnects it below.
                connection = null;
                return answer;
            }
        } catch (IOException | RuntimeException e) {
            // A picture that does not load leaves its gap; the page still shows the others.
        } finally {
            if (connection != null) connection.disconnect();
        }
        return notFound();
    }

    private static HttpURLConnection open(String address, String referer, String agent) throws IOException {
        HttpURLConnection connection = (HttpURLConnection) new URL(address).openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(8000);
        connection.setReadTimeout(15000);
        connection.setRequestProperty("Referer", referer);
        if (agent != null && !agent.isEmpty()) connection.setRequestProperty("User-Agent", agent);
        String cookie = CookieManager.getInstance().getCookie(address);
        if (cookie != null && !cookie.isEmpty()) connection.setRequestProperty("Cookie", cookie);
        return connection;
    }

    private static WebResourceResponse notFound() {
        return new WebResourceResponse("text/plain", "utf-8", 404, "Not Found", new HashMap<>(),
                new java.io.ByteArrayInputStream(new byte[0]));
    }

    /** The picture's bytes, cut off at the size limit; closing it ends the connection. */
    private static final class Capped extends FilterInputStream {
        private final HttpURLConnection connection;
        private int total;

        Capped(HttpURLConnection connection) throws IOException {
            super(connection.getInputStream());
            this.connection = connection;
        }

        @Override
        public int read() throws IOException {
            if (total >= MAX_BYTES) return -1;
            int b = super.read();
            if (b >= 0) total++;
            return b;
        }

        @Override
        public int read(byte[] buffer, int offset, int length) throws IOException {
            if (total >= MAX_BYTES) return -1;
            int n = super.read(buffer, offset, Math.min(length, MAX_BYTES - total));
            if (n > 0) total += n;
            return n;
        }

        @Override
        public void close() throws IOException {
            try {
                super.close();
            } finally {
                connection.disconnect();
            }
        }
    }
}
