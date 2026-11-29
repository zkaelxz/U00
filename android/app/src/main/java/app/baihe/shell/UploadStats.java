package app.baihe.shell;

import java.util.Locale;

/** Adds up what a Quick read's requests cost on the phone's link, to show in its closing line. */
final class UploadStats {
    private int batches;
    private long bytes;
    private long waitMs;

    /** One request: its body size and how long until the PC's first byte. */
    synchronized void add(long sentBytes, long firstByteMs) {
        batches++;
        bytes += sentBytes;
        waitMs += firstByteMs;
    }

    /**
     * Empty when nothing was sent. No rate is shown: the send is timed only until the bytes are in
     * the phone's own buffer, so a "KB/s" figure from it is a made-up number on any link.
     */
    synchronized String describe() {
        if (batches == 0) return "";
        double mb = bytes / 1048576.0;
        return String.format(Locale.ROOT, "sent %.1f MB in %d requests, PC first answer %d s after",
                mb, batches, waitMs / batches / 1000);
    }
}
