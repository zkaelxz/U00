package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import java.net.InetAddress;
import java.util.Arrays;
import org.junit.Test;

public class PicturePolicyTest {
    private static InetAddress ip(String text) throws Exception {
        return InetAddress.getByName(text);
    }

    private static PicturePolicy answering(String... addresses) {
        return new PicturePolicy(host -> {
            InetAddress[] out = new InetAddress[addresses.length];
            for (int i = 0; i < out.length; i++) {
                try {
                    out[i] = InetAddress.getByName(addresses[i]);
                } catch (Exception e) {
                    throw new java.net.UnknownHostException(host);
                }
            }
            return out;
        });
    }

    @Test
    public void aPublicHttpsPictureIsAllowed() {
        assertTrue(answering("93.184.216.34").allows("https://cdn.example/p1.jpg", "https://studio.example/"));
    }

    @Test
    public void onlyHttpsIsAllowed() {
        assertFalse(answering("93.184.216.34").allows("http://cdn.example/p1.jpg", null));
        assertFalse(answering("93.184.216.34").allows("file:///etc/hosts", null));
        assertFalse(answering("93.184.216.34").allows("https://user:pw@cdn.example/p1.jpg", null));
    }

    @Test
    public void thisPhoneTheLocalNetworkAndLinkLocalAreRefused() {
        for (String bad : Arrays.asList("127.0.0.1", "10.0.0.5", "192.168.1.20", "172.16.4.4", "169.254.169.254",
                "0.0.0.0", "100.64.0.1", "198.18.0.1", "::1", "fe80::1", "fd00::1")) {
            assertFalse(bad, answering(bad).allows("https://cdn.example/p1.jpg", null));
        }
    }

    @Test
    public void aNameThatAlsoResolvesToAPrivateAddressIsRefused() {
        assertFalse(answering("93.184.216.34", "10.0.0.5").allows("https://cdn.example/p1.jpg", null));
    }

    @Test
    public void localNamesAndBaihesOwnHostAreRefusedWithoutAsking() {
        PicturePolicy neverAsked = new PicturePolicy(host -> {
            throw new AssertionError("should not resolve " + host);
        });
        assertFalse(neverAsked.allows("https://localhost/p1.jpg", null));
        assertFalse(neverAsked.allows("https://printer.local/p1.jpg", null));
        assertFalse(neverAsked.allows("https://studio.example/p1.jpg", "https://studio.example/"));
    }

    @Test
    public void aNameThatDoesNotResolveIsRefused() {
        PicturePolicy unresolved = new PicturePolicy(host -> {
            throw new java.net.UnknownHostException(host);
        });
        assertFalse(unresolved.allows("https://cdn.example/p1.jpg", null));
    }

    @Test
    public void aSitesCookieGoesOnlyToItsOwnPictures() {
        assertTrue(PicturePolicy.sameSite("https://img.site.example/p.jpg", "https://www.site.example/ch/1"));
        assertTrue(PicturePolicy.sameSite("https://site.example/p.jpg", "https://site.example/ch/1"));
        assertFalse(PicturePolicy.sameSite("https://other.example/p.jpg", "https://www.site.example/ch/1"));
        assertFalse(PicturePolicy.sameSite("https://site.example.evil.test/p.jpg", "https://www.site.example/ch/1"));
        assertFalse(PicturePolicy.sameSite("not a url", "https://site.example/"));
    }

    @Test
    public void publicAddressesPass() throws Exception {
        assertTrue(PicturePolicy.isPublic(ip("8.8.8.8")));
        assertFalse(PicturePolicy.isPublic(ip("192.168.0.1")));
    }

    @Test
    public void registryServesOnlyWhatWasRegisteredForThatId() {
        PictureRegistry registry = new PictureRegistry();
        registry.put("a", "https://site.example/ch1", Arrays.asList("https://cdn.example/1.jpg", "https://cdn.example/2.jpg"));
        assertEquals("https://cdn.example/2.jpg", registry.find("a", 1)[0]);
        assertEquals("https://site.example/ch1", registry.find("a", 0)[1]);
        assertNull(registry.find("a", 2));
        assertNull(registry.find("b", 0));
        assertNull(registry.find("a", -1));
    }

    @Test
    public void registryKeepsOnlyTheLatestChapters() {
        PictureRegistry registry = new PictureRegistry();
        for (int i = 0; i < 10; i++) registry.put("c" + i, "r", Arrays.asList("https://cdn.example/x.jpg"));
        assertNull(registry.find("c0", 0));
        assertNotNull(registry.find("c9", 0));
    }

    @Test
    public void onlyTheInternalPathIsParsed() {
        assertEquals("abc", PictureRegistry.parsePath("/phone-page/abc/12")[0]);
        assertEquals("12", PictureRegistry.parsePath("/phone-page/abc/12")[1]);
        assertNull(PictureRegistry.parsePath("/phone-page/abc/12/extra"));
        assertNull(PictureRegistry.parsePath("/phone-page/abc/x"));
        assertNull(PictureRegistry.parsePath("/api/phone-page/abc/1"));
        assertNull(PictureRegistry.parsePath(null));
    }
}
