package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.util.Arrays;
import java.util.HashSet;
import java.util.List;

import org.junit.Test;

public class BaiheClientRetryTest {
    @Test
    public void aProxyTimeoutOrADroppedConnectionIsAskedAgain() {
        assertTrue(BaiheClient.worthRetrying(new BaiheClient.BridgeException(502, "x")));
        assertTrue(BaiheClient.worthRetrying(new BaiheClient.BridgeException(503, "x")));
        assertTrue(BaiheClient.worthRetrying(new BaiheClient.BridgeException(504, "x")));
        assertTrue(BaiheClient.worthRetrying(new BaiheClient.BridgeException(0, "x", true)));
    }

    @Test
    public void refusalsAndCancelAreNotRetried() {
        for (int status : new int[] {400, 401, 403, 422, 429}) {
            assertFalse(BaiheClient.worthRetrying(new BaiheClient.BridgeException(status, "x")));
        }
        assertFalse(BaiheClient.worthRetrying(new BaiheClient.BridgeException(0, "Cancelled.")));
    }

    @Test
    public void aRetryAsksOnlyForPagesThatHaveNotArrived() {
        List<PageImage> batch = Arrays.asList(
                new PageImage("a", "https://example.com/a.jpg", "image/jpeg", ""),
                new PageImage("b", "https://example.com/b.jpg", "image/jpeg", ""),
                new PageImage("c", "https://example.com/c.jpg", "image/jpeg", ""));
        List<PageImage> rest = BaiheClient.notDelivered(batch, new HashSet<>(Arrays.asList("a", "c")));
        assertEquals(1, rest.size());
        assertEquals("b", rest.get(0).key);
    }

    @Test
    public void abortCutsATextTranslationThePcIsStillAnswering() throws Exception {
        try (java.net.ServerSocket silent = new java.net.ServerSocket(0, 5, java.net.InetAddress.getLoopbackAddress())) {
            BaiheClient client = new BaiheClient("http://127.0.0.1:" + silent.getLocalPort(), "token");
            String[] outcome = {"no answer"};
            Thread asking = new Thread(() -> {
                try {
                    client.translateText("text", "zh", "en");
                } catch (BaiheClient.BridgeException e) {
                    outcome[0] = e.getMessage();
                }
            });
            asking.start();
            silent.accept();
            Thread.sleep(200);
            client.abort();
            asking.join(3000);
            assertFalse(asking.isAlive());
            assertEquals("Cancelled.", outcome[0]);
        }
    }

    @Test
    public void theCoverAnswerSurvivesACopyOfThePicture() {
        PageImage cover = new PageImage("p0", "https://example.com/a.jpg", "image/jpeg", "");
        PageImage shrunk = new PageImage("p0", "https://example.com/a.jpg", "image/jpeg", "x");
        PageImage second = new PageImage("p1", "https://example.com/b.jpg", "image/jpeg", "");
        assertTrue(BaiheClient.holdsCover(Arrays.asList(shrunk, second), cover));
        assertFalse(BaiheClient.holdsCover(Arrays.asList(second), cover));
        assertFalse(BaiheClient.holdsCover(Arrays.asList(shrunk), null));
    }
}
