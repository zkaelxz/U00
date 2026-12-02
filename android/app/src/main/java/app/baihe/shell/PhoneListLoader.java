package app.baihe.shell;

import android.content.Context;
import android.view.ViewGroup;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;

/**
 * Loads a site's list page in the phone's web view out of sight (the only client the site's browser check lets
 * through) and reads its title cards. One load at a time: a new one replaces the one still going.
 */
final class PhoneListLoader<T> {
    interface Callback<T> {
        /** What was read, or the empty answer when the load failed or nothing showed up in time. */
        void done(T page);
    }

    /** What one kind of page reads into: the asset that reads it, how its answer parses, and how much it found. */
    interface Reading<T> {
        String asset();

        T parse(String json);

        T empty();

        int count(T page);

        /** How many 0.8 s looks the page gets before whatever was read is taken as the answer. */
        default int maxPolls() { return 20; }

        /** How long a load may take in all before it is answered empty. */
        default long giveUpMs() { return 30_000; }

        /** True while the page is still adding to what it showed, so an unchanged count is not yet the end. */
        default boolean growing(T page) { return false; }

        /** A page that wakes its pictures by scrolling needs a real viewport; a list does not. */
        default boolean fullSize() { return false; }
    }

    static PhoneListLoader<BrowseCards.Page> cards(Context context, ViewGroup parent) throws java.io.IOException {
        return new PhoneListLoader<>(context, parent, new Reading<BrowseCards.Page>() {
            public String asset() { return "browse_cards.js"; }
            public BrowseCards.Page parse(String json) { return BrowseCards.parse(json); }
            public BrowseCards.Page empty() { return new BrowseCards.Page("", new java.util.ArrayList<>()); }
            public int count(BrowseCards.Page page) { return page.cards.size(); }
        });
    }

    static PhoneListLoader<ChapterPages.Pages> chapter(Context context, ViewGroup parent) throws java.io.IOException {
        return new PhoneListLoader<>(context, parent, new Reading<ChapterPages.Pages>() {
            public String asset() { return "chapter_pages.js"; }
            public ChapterPages.Pages parse(String json) { return ChapterPages.parse(json); }
            public ChapterPages.Pages empty() { return ChapterPages.parse(null); }
            // Nothing counts until the script has scrolled to the end, so a chapter is not cut off while pictures still load.
            public int count(ChapterPages.Pages page) { return page.atEnd ? page.urls.size() : 0; }
            public int maxPolls() { return 90; }
            public long giveUpMs() { return 120_000; }
            public boolean fullSize() { return true; }
        });
    }

    static PhoneListLoader<SeriesChapters.Series> series(Context context, ViewGroup parent) throws java.io.IOException {
        return new PhoneListLoader<>(context, parent, new Reading<SeriesChapters.Series>() {
            public String asset() { return "series_page.js"; }
            public SeriesChapters.Series parse(String json) { return SeriesChapters.parse(json); }
            public SeriesChapters.Series empty() { return SeriesChapters.parse(null); }
            public int count(SeriesChapters.Series page) { return page.chapters.size(); }
            public boolean growing(SeriesChapters.Series page) { return page.loading; }
            // A long list is shown in parts, each opened by a button the script presses once per look.
            public int maxPolls() { return 80; }
            public long giveUpMs() { return 90_000; }
        });
    }

    // Sites that draw their list from data files need a few seconds after the page itself has loaded.
    private static final int POLL_MS = 800;

    private final Context context;
    private final ViewGroup parent;
    private final String builtin;
    private String script;
    private final String recipeName;
    private boolean usingRecipe;
    private WebView web;
    private final Reading<T> reading;
    private Callback<T> callback;
    private int polls;
    private int lastCount = -1;
    // A load that is replaced (a tab tapped, a redirect) must not let the older load's polling answer for the new one.
    private int loadId;
    private boolean destroyed;
    private final Runnable pollTask = this::poll;
    private final Runnable giveUp = () -> finish(reading().empty());

    // The field initializers above run before the constructor assigns `reading`, so their lambdas go through this.
    private Reading<T> reading() { return reading; }

    private PhoneListLoader(Context context, ViewGroup parent, Reading<T> reading) throws java.io.IOException {
        this.reading = reading;
        this.context = context;
        this.parent = parent;
        try (InputStream in = context.getAssets().open(reading.asset())) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] chunk = new byte[4096];
            for (int n; (n = in.read(chunk)) > 0; ) out.write(chunk, 0, n);
            builtin = new String(out.toByteArray(), StandardCharsets.UTF_8);
        }
        recipeName = reading.asset().replace(".js", "");
        script = builtin;
    }

    /** The agent the page is loaded with, which a cover request must repeat for the site to accept it. */
    String userAgent() {
        return web == null ? "" : web.getSettings().getUserAgentString();
    }

    /** Must be called on the main thread. */
    void load(String url, Callback<T> next) {
        if (destroyed) return;
        // Picked on every load so a script the PC just handed over is used without restarting the app.
        Recipes recipes = Recipes.shared(context);
        usingRecipe = recipes.hasRecipe(recipeName);
        script = recipes.script(recipeName, builtin);
        Callback<T> replaced = callback;
        callback = next;
        loadId++;
        if (web != null) {
            web.removeCallbacks(pollTask);
            web.removeCallbacks(giveUp);
        }
        if (replaced != null) replaced.done(reading.empty());
        if (web == null) setUp();
        // The host may have replaced its content view since, which drops the hidden page and stops its scripts.
        if (web.getParent() == null) attach();
        web.postDelayed(giveUp, reading.giveUpMs());
        web.loadUrl(url);
    }

    private void attach() {
        if (reading.fullSize()) {
            // Under the app's own page and deaf to touch, focus and screen readers, yet laid out at full size so lazy pictures load.
            web.setFocusable(false);
            web.setOnTouchListener((v, event) -> true);
            web.setImportantForAccessibility(android.view.View.IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS);
            parent.addView(web, 0, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        } else {
            parent.addView(web, new FrameLayout.LayoutParams(1, 1));
        }
    }

    private void setUp() {
        web = new WebView(context);
        // See-through: a web view that is not on screen does not run the page's scripts.
        web.setAlpha(0f);
        attach();
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setSafeBrowsingEnabled(true);
        android.webkit.CookieManager.getInstance().setAcceptThirdPartyCookies(web, true);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                String scheme = request.getUrl().getScheme();
                if (!"https".equals(scheme) && !"http".equals(scheme)) return true;
                return request.isForMainFrame() && AdHosts.blocks(request.getUrl().getHost());
            }

            @Override
            public android.webkit.WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                if (!AdHosts.blocks(request.getUrl().getHost())) return null;
                return new android.webkit.WebResourceResponse("text/plain", "utf-8", new java.io.ByteArrayInputStream(new byte[0]));
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                // Nothing waits once an answer went out (or after the blank page below), so the page is not read again.
                if (destroyed || web != view || callback == null) return;
                polls = 0;
                lastCount = -1;
                view.removeCallbacks(pollTask);
                view.postDelayed(pollTask, POLL_MS);
            }

            // Without this the system ends the whole app when the hidden page's renderer runs out of memory.
            @Override
            public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
                WebView dead = web;
                if (dead != null) {
                    dead.removeCallbacks(pollTask);
                    dead.removeCallbacks(giveUp);
                }
                web = null;
                if (dead != null) {
                    if (dead.getParent() != null) ((ViewGroup) dead.getParent()).removeView(dead);
                    dead.destroy();
                }
                finish(reading.empty());
                return true;
            }
        });
    }

    /** Reads the cards until their number stops growing, since the list may still be drawing after the page loaded. */
    private void poll() {
        if (destroyed || web == null) return;
        int mine = loadId;
        web.evaluateJavascript(script, raw -> {
            if (destroyed || web == null || mine != loadId) return;
            String json = "{}";
            try {
                json = new org.json.JSONTokener(raw == null ? "\"{}\"" : raw).nextValue().toString();
            } catch (org.json.JSONException ignored) {
                // An unreadable answer counts as no cards yet.
            }
            T page = reading.parse(json);
            int count = reading.count(page);
            polls++;
            boolean settled = count > 0 && count == lastCount && !reading.growing(page);
            lastCount = count;
            // Only a script that ran for its whole allowance and read nothing is dropped; a slow or offline page is not its fault.
            if (usingRecipe && count == 0 && polls >= reading.maxPolls()) {
                Recipes.shared(context).markFailed(recipeName);
                usingRecipe = false;
            }
            if (settled || polls >= reading.maxPolls()) {
                finish(page);
            } else {
                web.postDelayed(pollTask, POLL_MS);
            }
        });
    }

    private void finish(T page) {
        if (web != null) {
            web.removeCallbacks(giveUp);
            web.removeCallbacks(pollTask);
        }
        Callback<T> done = callback;
        callback = null;
        // A full-size page would otherwise keep its scripts, ads and network running under the app.
        if (web != null && reading.fullSize()) {
            web.stopLoading();
            web.loadUrl("about:blank");
        }
        if (done != null) done.done(page);
    }

    void destroy() {
        destroyed = true;
        callback = null;
        if (web != null) {
            web.removeCallbacks(pollTask);
            web.removeCallbacks(giveUp);
            web.stopLoading();
            if (web.getParent() != null) ((ViewGroup) web.getParent()).removeView(web);
            web.destroy();
            web = null;
        }
    }
}
