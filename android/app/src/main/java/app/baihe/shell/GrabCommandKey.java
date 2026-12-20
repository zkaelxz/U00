package app.baihe.shell;

import java.security.SecureRandom;

/**
 * Marks a Grab command as sent by Baihe's own screens. Grab is exported so other apps can share to
 * it, so without this any app could ask it to open a page, start the queue or read a page on the
 * PC's engine. The key lives only in this process: a command sent before a restart is ignored, which
 * leaves Grab open on its own page.
 */
final class GrabCommandKey {
    private static final String KEY = newKey();

    private GrabCommandKey() {}

    private static String newKey() {
        byte[] bytes = new byte[16];
        new SecureRandom().nextBytes(bytes);
        StringBuilder hex = new StringBuilder();
        for (byte b : bytes) hex.append(String.format("%02x", b));
        return hex.toString();
    }

    static String current() {
        return KEY;
    }

    static boolean matches(String key) {
        return KEY.equals(key);
    }
}
