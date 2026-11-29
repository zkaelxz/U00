package app.baihe.shell;

/** One grabbed page image: base64 body as the bridge expects it. */
final class PageImage {
    final String key;
    final String url;
    final String contentType;
    final String base64;
    /** Quick read: ask the PC to download this picture itself instead of receiving its bytes. */
    final boolean fetchFirst;
    /** Photographed from the screen: its shape was already checked against its canvas, so the PC must not second-guess it. */
    final boolean photographed;

    PageImage(String key, String url, String contentType, String base64) {
        this(key, url, contentType, base64, false);
    }

    PageImage(String key, String url, String contentType, String base64, boolean fetchFirst) {
        this(key, url, contentType, base64, fetchFirst, false);
    }

    private PageImage(String key, String url, String contentType, String base64, boolean fetchFirst, boolean photographed) {
        this.photographed = photographed;
        this.key = key;
        this.url = url;
        this.contentType = contentType;
        this.base64 = base64;
        this.fetchFirst = fetchFirst;
    }

    PageImage withFetch() {
        return new PageImage(key, url, contentType, base64, true, photographed);
    }

    PageImage asPhotographed() {
        return new PageImage(key, url, contentType, base64, fetchFirst, true);
    }

    /** `smaller` is this picture re-encoded: it keeps what this one is. */
    PageImage carriedTo(PageImage smaller) {
        return photographed ? smaller.asPhotographed() : smaller;
    }

    /** True for a picture the page would not hand over: only its address is known. */
    boolean needsDownload() {
        return base64.isEmpty() && !url.isEmpty();
    }
}
