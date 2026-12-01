package app.baihe.shell;

import java.net.InetAddress;
import java.net.URI;
import java.net.UnknownHostException;
import java.util.Locale;

/**
 * Decides whether the app may fetch a picture address that a site's page handed back. The address is untrusted:
 * it must be https and must not lead to this phone, the local network or Baihe itself, now or after a redirect.
 */
final class PicturePolicy {
    interface Resolver {
        InetAddress[] resolve(String host) throws UnknownHostException;
    }

    private final Resolver resolver;

    PicturePolicy(Resolver resolver) {
        this.resolver = resolver;
    }

    static PicturePolicy system() {
        return new PicturePolicy(InetAddress::getAllByName);
    }

    /** True when `url` may be fetched; `baiheAddress` is the saved Baihe origin whose host is never fetched. */
    boolean allows(String url, String baiheAddress) {
        try {
            URI uri = new URI(url);
            if (!"https".equalsIgnoreCase(uri.getScheme()) || uri.getUserInfo() != null) return false;
            String host = uri.getHost();
            if (host == null || host.isEmpty()) return false;
            String h = host.toLowerCase(Locale.ROOT);
            if (h.equals("localhost") || h.endsWith(".localhost") || h.endsWith(".local") || h.endsWith(".lan")
                    || h.endsWith(".internal")) {
                return false;
            }
            if (baiheAddress != null) {
                String own = new URI(baiheAddress).getHost();
                if (own != null && own.equalsIgnoreCase(host)) return false;
            }
            // Every address the name resolves to must be public; one private answer is enough to refuse it.
            InetAddress[] all = resolver.resolve(host);
            if (all == null || all.length == 0) return false;
            for (InetAddress a : all) {
                if (!isPublic(a)) return false;
            }
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    /**
     * True when the two addresses are on one site (same host, or one is a subdomain of the other's last two
     * labels). The site's cookie goes only to its own pictures, not to any host a page names.
     */
    static boolean sameSite(String urlA, String urlB) {
        try {
            String a = new URI(urlA).getHost();
            String b = new URI(urlB).getHost();
            if (a == null || b == null) return false;
            return siteOf(a).equals(siteOf(b));
        } catch (Exception e) {
            return false;
        }
    }

    private static String siteOf(String host) {
        String[] labels = host.toLowerCase(Locale.ROOT).split("\\.");
        if (labels.length <= 2) return String.join(".", labels);
        return labels[labels.length - 2] + "." + labels[labels.length - 1];
    }

    static boolean isPublic(InetAddress a) {
        if (a.isAnyLocalAddress() || a.isLoopbackAddress() || a.isLinkLocalAddress() || a.isSiteLocalAddress()
                || a.isMulticastAddress()) {
            return false;
        }
        byte[] b = a.getAddress();
        if (b.length == 4) {
            int first = b[0] & 0xff, second = b[1] & 0xff;
            // 100.64.0.0/10 (carrier-grade NAT), 198.18.0.0/15 (benchmarking) and 0.0.0.0/8 are not the public internet either.
            boolean benchmark = first == 198 && (second == 18 || second == 19);
            return !(first == 100 && second >= 64 && second <= 127) && first != 0 && !benchmark;
        }
        // fc00::/7 (unique local) is the IPv6 private range.
        return b.length != 16 || (b[0] & 0xfe) != 0xfc;
    }
}
