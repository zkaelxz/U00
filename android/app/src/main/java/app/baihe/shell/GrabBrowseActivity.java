package app.baihe.shell;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.os.Bundle;
import android.util.LruCache;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * A site's list page shown as the app's own screen: the phone's web view loads the page out of sight (it is the
 * only thing the site's browser check lets through), the cards are read off it, and a tap opens a title in Grab.
 */
public class GrabBrowseActivity extends Activity {
    static final String EXTRA_URL = "browse_url";
    private static final int COVER_MAX_BYTES = 2_000_000;
    private static final long MAX_COVER_PIXELS = 40_000_000L;

    private GrabUi.Palette palette;
    private PhoneListLoader<BrowseCards.Page> loader;
    private LinearLayout list;
    private LinearLayout tabs;
    private TextView status;
    private String listUrl = "";
    private String shape = "";
    // A tab tapped while the first load is still going must not let the older answer draw over the newer one.
    private int loadId;
    private final ExecutorService covers = Executors.newFixedThreadPool(3);
    private final LruCache<String, Bitmap> coverCache = new LruCache<>(60);

    @Override
    protected void onCreate(Bundle state) {
        setTheme(GrabUi.Palette.saved(this).themeRes());
        super.onCreate(state);
        palette = GrabUi.Palette.saved(this);
        getWindow().setStatusBarColor(palette.surface);
        getWindow().setNavigationBarColor(palette.surface);
        String open = ServerAddress.browsable(getIntent().getStringExtra(EXTRA_URL));
        if (open == null) {
            finish();
            return;
        }
        listUrl = open;
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(palette.bg);
        ScrollView scroll = new ScrollView(this);
        LinearLayout column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);
        int pad = GrabUi.dp(this, 16);
        column.setPadding(pad, pad, pad, pad);
        column.addView(titleRow());
        tabs = new LinearLayout(this);
        tabs.setOrientation(LinearLayout.HORIZONTAL);
        tabs.setVisibility(View.GONE);
        column.addView(tabs);
        status = text("Loading the list…", 14, false, palette.muted);
        column.addView(status);
        list = new LinearLayout(this);
        list.setOrientation(LinearLayout.VERTICAL);
        column.addView(list);
        scroll.addView(column, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        root.addView(scroll, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        setContentView(root);
        root.setFitsSystemWindows(true);
        try {
            loader = PhoneListLoader.cards(this, root);
        } catch (java.io.IOException e) {
            finish();
            return;
        }
        load(listUrl);
    }

    private void load(String url) {
        loadId++;
        int mine = loadId;
        listUrl = url;
        list.removeAllViews();
        status.setVisibility(View.VISIBLE);
        status.setText("Loading the list\u2026");
        loader.load(url, page -> {
            if (!isFinishing() && !isDestroyed() && mine == loadId) show(page);
        });
    }

    private void show(BrowseCards.Page page) {
        shape = page.shape;
        list.removeAllViews();
        showTabs();
        if (page.cards.isEmpty()) {
            status.setVisibility(View.VISIBLE);
            status.setText("No titles found on this page. Open a site's list page in Grab first, then try again.");
            return;
        }
        status.setVisibility(View.GONE);
        for (BrowseCards.Card card : page.cards) list.addView(cardRow(card));
    }

    /** Only a list whose address takes a sort word can offer more than one order. */
    private void showTabs() {
        tabs.removeAllViews();
        if (!BrowseCards.SHAPE_SERIES.equals(shape)) {
            tabs.setVisibility(View.GONE);
            return;
        }
        tabs.setVisibility(View.VISIBLE);
        String now = BrowseCards.currentSort(listUrl);
        addTab("This week", "", now);
        addTab("All time", "all", now);
        addTab("Latest", "updated", now);
    }

    private void addTab(String label, String sort, String now) {
        boolean on = sort.equals(now);
        TextView tab = text(label, 14, true, on ? palette.bg : palette.text);
        tab.setGravity(Gravity.CENTER);
        tab.setMinHeight(GrabUi.dp(this, 44));
        tab.setBackground(GrabUi.box(this, on ? palette.accent : palette.surface, palette.border, 22, 1));
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        params.setMargins(0, 0, GrabUi.dp(this, 8), GrabUi.dp(this, 8));
        tab.setLayoutParams(params);
        tab.setOnClickListener(v -> {
            if (!on) load(BrowseCards.withSort(listUrl, sort));
        });
        tabs.addView(tab);
    }

    private View cardRow(BrowseCards.Card card) {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setPadding(GrabUi.dp(this, 10), GrabUi.dp(this, 10), GrabUi.dp(this, 10), GrabUi.dp(this, 10));
        row.setBackground(GrabUi.box(this, palette.surface, palette.border, 14, 1));
        LinearLayout.LayoutParams rowParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        rowParams.setMargins(0, 0, 0, GrabUi.dp(this, 10));
        row.setLayoutParams(rowParams);

        ImageView cover = new ImageView(this);
        cover.setScaleType(ImageView.ScaleType.CENTER_CROP);
        cover.setBackground(GrabUi.box(this, palette.border, palette.border, 10, 0));
        row.addView(cover, new LinearLayout.LayoutParams(GrabUi.dp(this, 52), GrabUi.dp(this, 72)));
        loadCover(cover, card.cover, listUrl);

        LinearLayout words = new LinearLayout(this);
        words.setOrientation(LinearLayout.VERTICAL);
        words.setPadding(GrabUi.dp(this, 12), 0, 0, 0);
        words.addView(text(card.title, 16, true, palette.text));
        if (!card.badge.isEmpty()) words.addView(text(card.badge, 13, false, palette.muted));
        row.addView(words, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        row.setMinimumHeight(GrabUi.dp(this, 48));
        row.setOnClickListener(v -> startActivity(new Intent(this, GrabActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP)
                .putExtra(GrabActivity.EXTRA_COMMAND, "open")
                .putExtra(GrabActivity.EXTRA_URL, card.url)));
        return row;
    }

    /** Best effort: the site wants to see which page asks for its pictures, so the list page goes as Referer. */
    private void loadCover(ImageView into, String address, String referer) {
        if (address.isEmpty()) return;
        Bitmap cached = coverCache.get(address);
        if (cached != null) {
            into.setImageBitmap(cached);
            return;
        }
        // The site's browser check is passed by the hidden page's cookie and browser identity; a bare request
        // would be turned away, which left every cover grey.
        String agent = loader.userAgent();
        String cookie = android.webkit.CookieManager.getInstance().getCookie(address);
        covers.execute(() -> {
            HttpURLConnection connection = null;
            try {
                connection = open(address, referer, agent, cookie);
                // The address comes from a page, so a redirect is followed once and only to another web address.
                int code = connection.getResponseCode();
                if (code >= 300 && code < 400) {
                    String next = ServerAddress.browsable(connection.getHeaderField("Location"));
                    connection.disconnect();
                    if (next == null || !next.startsWith("https://")) return;
                    connection = open(next, referer, agent, android.webkit.CookieManager.getInstance().getCookie(next));
                    code = connection.getResponseCode();
                }
                if (code != 200) return;
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                try (InputStream in = connection.getInputStream()) {
                    byte[] chunk = new byte[8192];
                    for (int n; (n = in.read(chunk)) > 0; ) {
                        out.write(chunk, 0, n);
                        if (out.size() > COVER_MAX_BYTES) return;
                    }
                }
                byte[] bytes = out.toByteArray();
                BitmapFactory.Options bounds = new BitmapFactory.Options();
                bounds.inJustDecodeBounds = true;
                BitmapFactory.decodeByteArray(bytes, 0, bytes.length, bounds);
                if (bounds.outWidth <= 0 || bounds.outHeight <= 0
                        || (long) bounds.outWidth * bounds.outHeight > MAX_COVER_PIXELS) return;
                BitmapFactory.Options sample = new BitmapFactory.Options();
                sample.inSampleSize = Math.max(1, Math.max(bounds.outWidth, bounds.outHeight) / 300);
                Bitmap bitmap = BitmapFactory.decodeByteArray(bytes, 0, bytes.length, sample);
                if (bitmap == null) return;
                coverCache.put(address, bitmap);
                runOnUiThread(() -> {
                    if (!isDestroyed()) into.setImageBitmap(bitmap);
                });
            } catch (Exception e) {
                // A cover that does not load leaves its grey box; the title still opens.
            } finally {
                if (connection != null) connection.disconnect();
            }
        });
    }

    private static HttpURLConnection open(String address, String referer, String agent, String cookie) throws java.io.IOException {
        HttpURLConnection connection = (HttpURLConnection) new URL(address).openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(8000);
        connection.setReadTimeout(8000);
        connection.setRequestProperty("Referer", referer);
        if (agent != null && !agent.isEmpty()) connection.setRequestProperty("User-Agent", agent);
        if (cookie != null && !cookie.isEmpty()) connection.setRequestProperty("Cookie", cookie);
        return connection;
    }

    private View titleRow() {
        LinearLayout head = new LinearLayout(this);
        head.setOrientation(LinearLayout.HORIZONTAL);
        head.setGravity(Gravity.CENTER_VERTICAL);
        TextView back = text("‹", 30, true, palette.text);
        back.setGravity(Gravity.CENTER);
        back.setMinWidth(GrabUi.dp(this, 48));
        back.setMinHeight(GrabUi.dp(this, 48));
        back.setContentDescription("Back");
        back.setOnClickListener(v -> finish());
        head.addView(back);
        head.addView(text("Titles", 22, true, palette.text));
        return head;
    }

    private TextView text(String value, int sp, boolean bold, int color) {
        TextView view = new TextView(this);
        view.setText(value);
        view.setTextSize(sp);
        view.setTextColor(color);
        if (bold) view.setTypeface(null, android.graphics.Typeface.BOLD);
        view.setPadding(0, 0, 0, GrabUi.dp(this, 4));
        return view;
    }

    @Override
    protected void onDestroy() {
        covers.shutdownNow();
        if (loader != null) loader.destroy();
        super.onDestroy();
    }
}
