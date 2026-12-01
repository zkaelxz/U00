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
final class PhoneListLoader {
    interface Callback {
        /** The cards read, or an empty page when the load failed or nothing showed up in time. */
        void done(BrowseCards.Page page);
    }

    // Sites that draw their list from data files need a few seconds after the page itself has loaded.
    private static final int POLL_MS = 800;
    private static final int POLL_LIMIT = 20;
    private static final int GIVE_UP_MS = 30_000;

    private final Context context;
    private final ViewGroup parent;
    private final String script;
    private WebView web;
    private Callback callback;
    private int polls;
    private int lastCount = -1;
    // A load that is replaced (a tab tapped, a redirect) must not let the older load's polling answer for the new one.
    private int loadId;
    private boolean destroyed;
    private final Runnable pollTask = this::poll;
    private final Runnable giveUp = () -> finish(new BrowseCards.Page("", new java.util.ArrayList<>()));

    PhoneListLoader(Context context, ViewGroup parent) throws java.io.IOException {
        this.context = context;
        this.parent = parent;
        try (InputStream in = context.getAssets().open("browse_cards.js")) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] chunk = new byte[4096];
            for (int n; (n = in.read(chunk)) > 0; ) out.write(chunk, 0, n);
            script = new String(out.toByteArray(), StandardCharsets.UTF_8);
        }
    }

    /** The agent the page is loaded with, which a cover request must repeat for the site to accept it. */
    String userAgent() {
        return web == null ? "" : web.getSettings().getUserAgentString();
    }

    /** Must be called on the main thread. */
    void load(String url, Callback next) {
        if (destroyed) return;
        Callback replaced = callback;
        callback = next;
        loadId++;
        if (web != null) {
            web.removeCallbacks(pollTask);
            web.removeCallbacks(giveUp);
        }
        if (replaced != null) replaced.done(new BrowseCards.Page("", new java.util.ArrayList<>()));
        if (web == null) setUp();
        // The host may have replaced its content view since, which drops the hidden page and stops its scripts.
        if (web.getParent() == null) parent.addView(web, new FrameLayout.LayoutParams(1, 1));
        web.postDelayed(giveUp, GIVE_UP_MS);
        web.loadUrl(url);
    }

    private void setUp() {
        web = new WebView(context);
        // One pixel and see-through: a web view that is not on screen does not run the page's scripts.
        web.setAlpha(0f);
        parent.addView(web, new FrameLayout.LayoutParams(1, 1));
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
                if (destroyed || web != view) return;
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
                finish(new BrowseCards.Page("", new java.util.ArrayList<>()));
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
            BrowseCards.Page page = BrowseCards.parse(json);
            int count = page.cards.size();
            polls++;
            boolean settled = count > 0 && count == lastCount;
            lastCount = count;
            if (settled || polls >= POLL_LIMIT) {
                finish(page);
            } else {
                web.postDelayed(pollTask, POLL_MS);
            }
        });
    }

    private void finish(BrowseCards.Page page) {
        if (web != null) {
            web.removeCallbacks(giveUp);
            web.removeCallbacks(pollTask);
        }
        Callback done = callback;
        callback = null;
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
