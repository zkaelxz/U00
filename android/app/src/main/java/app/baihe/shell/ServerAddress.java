package app.baihe.shell;

import java.net.URI;
import java.util.List;
import java.util.Locale;

/** Which addresses the app will talk to: the saved Baihe server and the pages it browses. */
final class ServerAddress {
    private ServerAddress() {}

    /**
     * The Baihe server as an https origin, or null. https only, because the device token
     * rides every request; a path, query or login in the text is dropped so the token can
     * only ever be sent to that one host.
     */
    static String normalizeServer(String text) {
        String raw = text == null ? "" : text.trim();
        if (raw.isEmpty()) return null;
        if (!raw.contains("://")) raw = "https://" + raw;
        try {
            URI uri = new URI(raw);
            if (!"https".equalsIgnoreCase(uri.getScheme())) return null;
            if (uri.getRawUserInfo() != null || uri.getHost() == null) return null;
            String origin = "https://" + uri.getHost().toLowerCase(Locale.ROOT);
            return uri.getPort() > 0 ? origin + ":" + uri.getPort() : origin;
        } catch (Exception e) {
            return null;
        }
    }

    /**
     * What Grab's server field starts with: its own saved address, else Studio's when Grab can use it
     * (https only), so a phone already signed in to Studio has one long field less to type.
     */
    static String serverFieldStart(String grabSaved, String studioAddress) {
        if (grabSaved != null && !grabSaved.isEmpty()) return grabSaved;
        String origin = normalizeServer(studioAddress);
        return origin == null ? "" : origin;
    }

    /** What the address bar loads: http(s) only (a bare name gets https://), else null. */
    static String browsable(String text) {
        String raw = text == null ? "" : text.trim();
        if (raw.isEmpty() || raw.matches(".*\\s.*")) return null;
        if (!raw.contains("://")) raw = "https://" + raw;
        try {
            URI uri = new URI(raw);
            String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
            if (!scheme.equals("http") && !scheme.equals("https")) return null;
            return uri.getHost() == null ? null : raw;
        } catch (Exception e) {
            return null;
        }
    }

    /**
     * The page address that may be kept as a title's source link: public https only. An
     * address on this phone's network or an IP literal is left out, as the browser
     * extension does for its pages.
     */
    static String publicSourceUrl(String url) {
        try {
            URI uri = new URI(url == null ? "" : url);
            String host = uri.getHost();
            if (!"https".equalsIgnoreCase(uri.getScheme()) || host == null) return "";
            String h = host.toLowerCase(Locale.ROOT);
            if (!h.contains(".") || hasPrivateNameSuffix(h) || h.matches("[0-9.]+") || h.contains(":")) {
                return "";
            }
            return new URI("https", null, h, uri.getPort(), uri.getRawPath(), null, null).toString();
        } catch (Exception e) {
            return "";
        }
    }

    /**
     * A video page's address for Send video: public https only, but the query stays because
     * a video id usually lives there (watch?v=...). A login and the fragment are dropped.
     */
    static String videoLink(String url) {
        try {
            URI uri = new URI(url == null ? "" : url);
            String host = uri.getHost();
            if (publicSourceUrl(url).isEmpty()) return "";
            return new URI("https", null, host.toLowerCase(Locale.ROOT), uri.getPort(),
                    uri.getRawPath(), uri.getRawQuery(), null).toString();
        } catch (Exception e) {
            return "";
        }
    }

    /**
     * The Baihe address the shell may keep: https, or http only for a host on a private
     * network (this phone's LAN, Tailscale, localhost), because cleartext is allowed
     * app-wide and must not reach a public host. A path, query or login is dropped.
     */
    static String shellAddress(String text) {
        String raw = text == null ? "" : text.trim();
        if (raw.isEmpty() || raw.matches(".*\\s.*")) return null;
        if (!raw.contains("://")) raw = "https://" + raw;
        try {
            URI uri = new URI(raw);
            String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
            if (uri.getRawUserInfo() != null || uri.getHost() == null) return null;
            if (!scheme.equals("https") && !(scheme.equals("http") && isPrivateHost(uri.getHost()))) return null;
            String origin = scheme + "://" + uri.getHost().toLowerCase(Locale.ROOT);
            return uri.getPort() > 0 ? origin + ":" + uri.getPort() : origin;
        } catch (Exception e) {
            return null;
        }
    }

    /** One list of private-network name suffixes, so a host kept out of source links is also the host http may reach. */
    private static boolean hasPrivateNameSuffix(String lowerHost) {
        return lowerHost.endsWith(".local") || lowerHost.endsWith(".lan") || lowerHost.endsWith(".internal");
    }

    /** True for localhost, a .local/.lan/.internal name, or an IPv4 literal in a private range. */
    static boolean isPrivateHost(String host) {
        String h = host == null ? "" : host.toLowerCase(Locale.ROOT);
        if (h.equals("localhost") || hasPrivateNameSuffix(h)) return true;
        String[] p = h.split("\\.");
        if (p.length != 4) return false;
        int[] n = new int[4];
        for (int i = 0; i < 4; i++) {
            if (!p[i].matches("\\d{1,3}")) return false;
            n[i] = Integer.parseInt(p[i]);
            if (n[i] > 255) return false;
        }
        return n[0] == 10 || n[0] == 127
                || (n[0] == 192 && n[1] == 168)
                || (n[0] == 172 && n[1] >= 16 && n[1] <= 31)
                || (n[0] == 100 && n[1] >= 64 && n[1] <= 127);
    }

    /** True when `url` is on the same scheme, host and port as the saved Baihe address. */
    static boolean sameOrigin(String address, String url) {
        try {
            URI a = new URI(address);
            URI u = new URI(url);
            return a.getScheme() != null && a.getScheme().equalsIgnoreCase(u.getScheme())
                    && a.getHost() != null && a.getHost().equalsIgnoreCase(u.getHost())
                    && a.getPort() == u.getPort();
        } catch (Exception e) {
            return false;
        }
    }

    /** The host (and port) to show for a normalized origin. */
    static String hostOf(String origin) {
        return origin.substring("https://".length());
    }

    /**
     * The token to test for a Save: the typed one, or the saved one when the server is
     * unchanged. A saved token is never carried over to a different server.
     */
    static String tokenToCheck(String typed, String saved, String newOrigin, String savedOrigin) {
        String token = typed == null ? "" : typed.trim();
        if (!token.isEmpty()) return token;
        return newOrigin != null && newOrigin.equals(savedOrigin) && saved != null ? saved : "";
    }

    /**
     * The origin Grab should move to when Studio's address changes, or null when Grab has no key,
     * is already there, or the new address is not one Grab can use (https only). Only the owner's
     * confirmation and a health check with the key decide whether the key really goes there.
     */
    static String grabMoveTarget(String studioAddress, String grabServer, String grabToken) {
        if (grabToken == null || grabToken.isEmpty()) return null;
        String origin = normalizeServer(studioAddress);
        return origin == null || origin.equals(grabServer) ? null : origin;
    }

    /**
     * The "next chapter" address a page offered, if it stays on the page's own site over
     * http(s) and is a different page. The page's script can claim anything, so a link to
     * another site is refused rather than followed with the grab chain.
     */
    static String nextChapterUrl(String current, String candidate) {
        try {
            if (candidate == null || candidate.length() > 2000) return null;
            URI next = new URI(candidate.trim());
            URI here = new URI(current == null ? "" : current);
            String scheme = next.getScheme() == null ? "" : next.getScheme().toLowerCase(Locale.ROOT);
            if (!scheme.equals("http") && !scheme.equals("https")) return null;
            if (next.getHost() == null || here.getHost() == null) return null;
            if (!bareHost(next.getHost()).equals(bareHost(here.getHost()))) return null;
            if (next.getRawUserInfo() != null) return null;
            String a = next.getRawPath() + "?" + next.getRawQuery();
            String b = here.getRawPath() + "?" + here.getRawQuery();
            return a.equals(b) ? null : next.toString();
        } catch (Exception e) {
            return null;
        }
    }

    private static String bareHost(String host) {
        String h = host.toLowerCase(Locale.ROOT);
        return h.startsWith("www.") ? h.substring(4) : h;
    }

    /**
     * Whether a link tapped in the Baihe shell opens in Baihe Grab's own browser. Google's
     * sign-in pages refuse embedded web views, so those stay in the system browser.
     */
    static boolean opensInGrab(String url) {
        String link = browsable(url);
        if (link == null) return false;
        try {
            String host = bareHost(new URI(link).getHost());
            return !(host.equals("google.com") || host.endsWith(".google.com")
                    || host.equals("accounts.youtube.com"));
        } catch (Exception e) {
            return false;
        }
    }

    /**
     * "(1/2)" in a title: a chapter a site splits across several web pages, as {this part, parts},
     * or null. Only a part before the last one has a next part to follow.
     */
    static int[] partOf(List<String> titles) {
        java.util.regex.Pattern pattern = java.util.regex.Pattern.compile("[(（]\\s*(\\d{1,3})\\s*[/／]\\s*(\\d{1,3})\\s*[)）]");
        for (String title : titles) {
            java.util.regex.Matcher m = pattern.matcher(title);
            if (!m.find()) continue;
            int part = Integer.parseInt(m.group(1));
            int parts = Integer.parseInt(m.group(2));
            if (part >= 1 && parts >= part && parts <= 50) return new int[] {part, parts};
        }
        return null;
    }
}
