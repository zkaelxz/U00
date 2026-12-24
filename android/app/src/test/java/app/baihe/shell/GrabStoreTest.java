package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertThrows;
import static org.junit.Assert.assertTrue;

import android.content.SharedPreferences;

import org.junit.Test;

import java.lang.reflect.Proxy;
import java.net.ServerSocket;
import java.util.HashMap;
import java.util.Map;

public class GrabStoreTest {
    /** Settings held in memory, for the calls the queue makes. */
    private static SharedPreferences memory() {
        Map<Object, Object> values = new HashMap<>();
        ClassLoader loader = GrabStoreTest.class.getClassLoader();
        Object editor = Proxy.newProxyInstance(loader, new Class<?>[] {SharedPreferences.Editor.class}, (self, method, args) -> {
            if (method.getName().equals("apply")) return null;
            if (!method.getName().equals("putString")) throw new UnsupportedOperationException(method.getName());
            values.put(args[0], args[1]);
            return self;
        });
        return (SharedPreferences) Proxy.newProxyInstance(loader, new Class<?>[] {SharedPreferences.class}, (self, method, args) -> {
            if (method.getName().equals("edit")) return editor;
            if (!method.getName().equals("getString")) throw new UnsupportedOperationException(method.getName());
            return values.getOrDefault(args[0], args[1]);
        });
    }

    private static String waiting(SharedPreferences prefs) {
        StringBuilder out = new StringBuilder();
        for (GrabQueue.Item item : GrabStore.queue(prefs)) out.append(item.name).append('x').append(item.chapters).append(' ');
        return out.toString().trim();
    }

    @Test
    public void aChapterThatFoundThePcOffIsFirstInTheQueueAgain() throws Exception {
        SharedPreferences prefs = memory();
        for (int i = 1; i <= 3; i++) GrabStore.add(prefs, new GrabQueue.Item("https://a.example/" + i, i, "Ch" + i));
        String nobodyListens;
        try (ServerSocket free = new ServerSocket(0)) {
            nobodyListens = "http://127.0.0.1:" + free.getLocalPort();
        }
        GrabQueue.Item taken = GrabStore.take(prefs);
        BaiheClient.BridgeException off = assertThrows(BaiheClient.BridgeException.class,
                () -> new BaiheClient(nobodyListens, "key").health());
        assertTrue(GrabQueue.noConnection(off.status));
        GrabStore.putBack(prefs, taken);
        assertEquals("Ch1x1 Ch2x2 Ch3x3", waiting(prefs));
    }

    @Test
    public void aChapterAddedAgainWhileItRanIsPutBackOnce() {
        SharedPreferences prefs = memory();
        GrabQueue.Item chapter = new GrabQueue.Item("https://a.example/1", 4, "Ch1");
        GrabStore.add(prefs, new GrabQueue.Item("https://a.example/2", 1, "Ch2"));
        GrabStore.add(prefs, chapter);
        GrabStore.putBack(prefs, chapter);
        assertEquals("Ch1x4 Ch2x1", waiting(prefs));
    }
}
