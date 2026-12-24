package app.baihe.shell;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.text.InputType;
import android.view.KeyEvent;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.ImageView;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

import android.util.Base64;
import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Browse a comic site, press Grab, and the chapter's page images go to Baihe through the
 * household server's device-token bridge (/api/ext-bridge), not the signed-in web session:
 * Google sign-in does not work inside an embedded web view, and a token can be revoked.
 */
public class GrabActivity extends Activity implements GrabBridge.Listener {
    static final String PREFS = "grab";
    static final String KEY_SERVER = "server";
    static final String KEY_TOKEN = "token";
    static final String KEY_READ_AHEAD = "read_ahead";
    static final String KEY_SAVE_ORIGINALS = "save_originals";
    /** On while the owner checks what the phone photographs; the next release turns it off. */
    static final boolean DEFAULT_SAVE_ORIGINALS = false;

    private WebView web;
    private EditText address;
    private GrabUi.Chip chip;
    private GrabUi.BarButton grab;
    private GrabBridge bridge;
    private final ExecutorService sender = Executors.newSingleThreadExecutor();
    private final SecureRandom random = new SecureRandom();
    private GrabUi.BarButton chapters;
    private GrabUi.BarButton quick;
    private GrabUi.Palette palette;
    // This grab is a Quick read: the pages come back typeset and nothing is saved.
    private volatile boolean quickRead;
    private volatile boolean grabbing;
    // Read by the settings screen: clearing the kept pages while a grab writes them would delete them mid-grab.
    static volatile boolean running;
    // Chapters still to follow after the current one; 0 when not following.
    private volatile int chaptersLeft;
    private volatile boolean loadingNext;
    // A Quick read of a chapter split in parts ("(1/2)") follows each part into the same reader.
    private volatile boolean followingParts;
    private volatile boolean partsContinuing;
    private volatile boolean uploading;
    private volatile long progressWatch;
    /** Chapters this phone added to one novel since it last asked the PC to translate it, so the PC adds just those. */
    private volatile long novelAddedTo;
    private volatile int novelAdded;
    // Optional "Translate this page" for reading a raw site; a grab always switches it off first.
    private boolean translateOn;
    private boolean translateRestoring;

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    @Override
    protected void onCreate(Bundle state) {
        setTheme(GrabUi.Palette.saved(this).themeRes());
        super.onCreate(state);
        bridge = new GrabBridge(this);
        // Android 13 hides the "reading in the background" notice until this is allowed; the grab
        // keeps running either way.
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission("android.permission.POST_NOTIFICATIONS")
                != android.content.pm.PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[] {"android.permission.POST_NOTIFICATIONS"}, 1);
        }

        palette = GrabUi.Palette.saved(this);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(palette.bg);
        getWindow().setStatusBarColor(palette.surface);
        getWindow().setNavigationBarColor(palette.surface);
        if (!palette.dark) {
            getWindow().getDecorView().setSystemUiVisibility(android.view.View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
                    | android.view.View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        }

        root.addView(ShellTabs.strip(this, palette, true), new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        address = new EditText(this);
        address.setSingleLine(true);
        address.setHint("Enter a comic site address");
        address.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        address.setImeOptions(EditorInfo.IME_ACTION_GO);
        address.setSelectAllOnFocus(true);
        address.setOnEditorActionListener((v, actionId, event) -> {
            go();
            return true;
        });
        address.setTextColor(palette.text);
        address.setHintTextColor(palette.muted);
        address.setTextSize(16);
        address.setBackground(GrabUi.box(this, palette.field, palette.fieldEdge, 8, 1));
        int inset = GrabUi.dp(this, 12);
        address.setPadding(inset, 0, inset, 0);
        ImageView go = new ImageView(this);
        go.setImageResource(R.drawable.ic_go);
        go.setImageTintList(android.content.res.ColorStateList.valueOf(palette.accent));
        go.setScaleType(ImageView.ScaleType.CENTER);
        go.setContentDescription("Go");
        go.setOnClickListener(v -> go());
        LinearLayout addressRow = new LinearLayout(this);
        addressRow.setOrientation(LinearLayout.HORIZONTAL);
        addressRow.setGravity(android.view.Gravity.CENTER_VERTICAL);
        addressRow.setBackgroundColor(palette.surface);
        int gap = GrabUi.dp(this, 8);
        addressRow.setPadding(gap, gap, gap, gap);
        addressRow.addView(address, new LinearLayout.LayoutParams(0, GrabUi.dp(this, 48), 1f));
        addressRow.addView(go, new LinearLayout.LayoutParams(GrabUi.dp(this, 48), GrabUi.dp(this, 48)));
        root.addView(addressRow, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        root.addView(divider(), new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, GrabUi.dp(this, 1)));

        web = new WebView(this);
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setSafeBrowsingEnabled(true);
        // Pinch to zoom out (or in) on the site; without the built-in controls the page cannot be pinched at all.
        settings.setBuiltInZoomControls(true);
        settings.setDisplayZoomControls(false);
        // With multiple windows off, a pop-up replaces the page being read; on, onCreateWindow decides.
        settings.setSupportMultipleWindows(true);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        AdHosts.setExtra(prefs().getString(KEY_EXTRA_ADS, ""));
        // Sign-in on YouTube, Twitch and similar sites sets cookies from a second site, which a WebView drops by default.
        android.webkit.CookieManager.getInstance().setAcceptThirdPartyCookies(web, true);
        web.setWebChromeClient(new android.webkit.WebChromeClient() {
            @Override
            public boolean onCreateWindow(WebView view, boolean dialog, boolean userGesture, android.os.Message resultMsg) {
                // A tap on a real link may open a new window; anything a script opens by itself is a pop-up.
                if (!userGesture || !(resultMsg.obj instanceof WebView.WebViewTransport)) return false;
                WebView catcher = new WebView(GrabActivity.this);
                catcher.setWebViewClient(new WebViewClient() {
                    private boolean handled;

                    @Override
                    public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest request) {
                        take(v, request.getUrl());
                        return true;
                    }

                    @Override
                    public void onPageStarted(WebView v, String url, Bitmap favicon) {
                        take(v, Uri.parse(url));
                    }

                    private void take(WebView v, Uri uri) {
                        if (handled) return;
                        handled = true;
                        boolean web = "https".equals(uri.getScheme()) || "http".equals(uri.getScheme());
                        if (web && !AdHosts.blocks(uri.getHost())) GrabActivity.this.web.loadUrl(uri.toString());
                        v.stopLoading();
                        v.post(v::destroy);
                    }
                });
                ((WebView.WebViewTransport) resultMsg.obj).setWebView(catcher);
                resultMsg.sendToTarget();
                return true;
            }
        });
        web.addJavascriptInterface(bridge, "Baihe");
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                String scheme = request.getUrl().getScheme();
                if (!"https".equals(scheme) && !"http".equals(scheme)) return true;
                // A redirect to an ad network is cut off, so the page stays where it is.
                return request.isForMainFrame() && AdHosts.blocks(request.getUrl().getHost());
            }

            @Override
            public android.webkit.WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                String host = request.getUrl().getHost();
                if (!AdHosts.blocks(host)) {
                    PictureRequestCount.note(host, request.getUrl().getPath());
                    return null;
                }
                return new android.webkit.WebResourceResponse("text/plain", "utf-8",
                        new java.io.ByteArrayInputStream(new byte[0]));
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                rememberPlace(url, view.getTitle());
                noteVisit(url, view.getTitle());
                if (translateOn && !translateRestoring) web.evaluateJavascript(PageTranslate.ON, null);
                if (browsingIdle() && !quickAfterLoad) closePopupAds();
                if (quickAfterLoad) {
                    quickAfterLoad = false;
                    quickStarting = true;
                    web.postDelayed(() -> {
                        quickStarting = false;
                        if (!grabbing) startGrab(true);
                    }, 2500);
                    return;
                }
                // The next chapter has loaded; the delay lets its reader start drawing pages.
                if (!loadingNext) return;
                loadingNext = false;
                if (fromQueue && pageNotReached) {
                    finishGrab("The page did not load.", false, true);
                    return;
                }
                web.postDelayed(() -> {
                    if (chaptersLeft > 0 && !grabbing) {
                        startGrab(followingParts);
                        // A grab that could not start would leave the open reader waiting for pages.
                        if (!grabbing && followingParts) cancelGrab();
                    }
                }, 2500);
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, android.webkit.WebResourceError error) {
                if (request.isForMainFrame() && GrabQueue.pageNotReached(error.getErrorCode())) pageNotReached = true;
            }

            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                // A site whose phone reader cannot be walked is read through its desktop page; the
                // switch costs one reload, and leaving the site restores the phone's own agent.
                String desktop = DesktopSite.rewrite(url);
                if (desktop != null && (!desktopAgent || !desktop.equals(url))) {
                    desktopAgent = true;
                    view.getSettings().setUserAgentString(DesktopSite.AGENT);
                    fitDesktopPage(view, true);
                    view.stopLoading();
                    view.loadUrl(desktop);
                    return;
                }
                if (desktop == null && desktopAgent) {
                    desktopAgent = false;
                    view.getSettings().setUserAgentString(null);
                    fitDesktopPage(view, false);
                    view.stopLoading();
                    view.loadUrl(url);
                    return;
                }
                // After the agent switches above, which reload the page and would otherwise be counted twice.
                PictureRequestCount.reset();
                address.setText(url);
                sitesHolder.setVisibility(android.view.View.GONE);
                // Leaving the page ends a grab that is still reading it, or Grab would stay
                // disabled. A grab already uploading finishes on its own.
                if (grabbing && !uploading) finishGrab("");
            }
        });
        android.widget.FrameLayout stage = new android.widget.FrameLayout(this);
        stage.addView(web, new android.widget.FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        sitesHolder = new android.widget.FrameLayout(this);
        stage.addView(sitesHolder, new android.widget.FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        root.addView(stage, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        chip = new GrabUi.Chip(this, palette);
        LinearLayout.LayoutParams chipParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        chipParams.setMargins(gap, gap, gap, gap);
        root.addView(chip, chipParams);

        root.addView(divider(), new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, GrabUi.dp(this, 1)));
        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(android.view.Gravity.CENTER_VERTICAL);
        bar.setBackgroundColor(palette.surface);
        bar.setPadding(gap, gap, gap, gap);
        grab = new GrabUi.BarButton(this, palette, R.drawable.ic_grab, "Save", false);
        grab.setOnClickListener(v -> startGrab());
        chapters = new GrabUi.BarButton(this, palette, R.drawable.ic_chapters, "Save chapters", false);
        chapters.setOnClickListener(v -> toggleChapters());
        quick = new GrabUi.BarButton(this, palette, R.drawable.ic_quick, "Read now", true);
        quick.setOnClickListener(v -> {
            if (QuickReadSession.isDetached()) openReader();
            else if ((grabbing && runId != null) || (followingParts && chaptersLeft > 0)) cancelGrab();
            else startGrab(true);
        });
        ImageView more = new ImageView(this);
        more.setImageResource(R.drawable.ic_more);
        more.setImageTintList(android.content.res.ColorStateList.valueOf(palette.muted));
        more.setScaleType(ImageView.ScaleType.CENTER);
        more.setContentDescription("More");
        more.setOnClickListener(v -> showMore(v));
        int tall = GrabUi.dp(this, 48);
        bar.addView(grab, new LinearLayout.LayoutParams(0, GrabUi.dp(this, 56), 1f));
        bar.addView(chapters, new LinearLayout.LayoutParams(0, GrabUi.dp(this, 56), 1f));
        LinearLayout.LayoutParams quickParams = new LinearLayout.LayoutParams(0, tall, 1.6f);
        quickParams.setMargins(gap, 0, gap, 0);
        bar.addView(quick, quickParams);
        bar.addView(more, new LinearLayout.LayoutParams(tall, tall));
        root.addView(bar, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        setContentView(root);
        root.setFitsSystemWindows(true);
        if (state != null) {
            web.restoreState(state);
            if (web.getUrl() == null) showSites();
        } else {
            showSites();
            say(OPEN_FIRST);
            handleShare(getIntent());
            handleCommand(getIntent());
        }
    }

    /**
     * A desktop layout is wider than the phone: without the wide viewport it shows zoomed in with a
     * sideways scrollbar, and Grab skips its pages as wider than the screen.
     */
    private static void fitDesktopPage(WebView view, boolean fit) {
        WebSettings settings = view.getSettings();
        settings.setUseWideViewPort(fit);
        settings.setLoadWithOverviewMode(fit);
    }

    private android.widget.FrameLayout sitesHolder;

    /** Until a page opens the web view is a black rectangle, so the supported sites are listed there instead. */
    private void showSites() {
        sitesHolder.setVisibility(android.view.View.VISIBLE);
        String saved = prefs().getString(GrabSites.KEY_SITES, "");
        String server = prefs().getString(KEY_SERVER, "");
        String token = prefs().getString(KEY_TOKEN, "");
        boolean setUp = !server.isEmpty() && !token.isEmpty();
        drawSites(GrabSiteList.parse(saved), setUp ? SITES_LOADING : SITES_NOT_SET_UP);
        if (!setUp) return;
        sender.execute(() -> {
            try {
                List<GrabSiteList.Site> fresh = new BaiheClient(server, token).sites();
                if (fresh.isEmpty()) {
                    if (saved.isEmpty()) runOnUiThread(() -> drawSites(fresh, SITES_EMPTY));
                    return;
                }
                prefs().edit().putString(GrabSites.KEY_SITES, GrabSiteList.serialize(fresh)).apply();
                runOnUiThread(() -> drawSites(fresh, SITES_EMPTY));
            } catch (BaiheClient.BridgeException e) {
                // The saved list stays; with none saved, say why instead of showing a bare empty list.
                if (saved.isEmpty()) runOnUiThread(() -> drawSites(new ArrayList<>(), SITES_UNREACHABLE));
            }
        });
    }

    private static final String SITES_NOT_SET_UP =
            "Enter a comic site address above, or set up Grab to see the sites Baihe supports.";
    private static final String SITES_LOADING = "Loading the list from your PC…";
    private static final String SITES_EMPTY = "Your PC has no sites to list yet. Enter a comic site address above.";
    // An older server has no /sites route, so a build of the app ahead of the PC lands here.
    private static final String SITES_UNREACHABLE = "Couldn't load the list from your PC: it may be off, or need updating "
            + "to a newer Baihe. You can still enter a comic site address above.";

    private void drawSites(List<GrabSiteList.Site> sites, String emptyNote) {
        sitesHolder.removeAllViews();
        sitesHolder.addView(GrabSites.panel(this, palette, sites, emptyNote, url -> web.loadUrl(url),
                emptyNote == SITES_NOT_SET_UP ? this::showSettings : null));
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleShare(intent);
        handleCommand(intent);
    }

    /** What the history and bookmark pages ask for: go back to a page, read it again, start the queue, or bookmark the open page. */
    static final String EXTRA_COMMAND = "grab_command";
    static final String EXTRA_URL = "grab_url";
    static final String EXTRA_COMMAND_KEY = "grab_command_key";

    /** A command for Grab from another Baihe screen; `url` may be null. */
    static Intent command(Context context, String command, String url) {
        return new Intent(context, GrabActivity.class)
                .putExtra(EXTRA_COMMAND, command)
                .putExtra(EXTRA_URL, url)
                .putExtra(EXTRA_COMMAND_KEY, GrabCommandKey.current());
    }

    private void handleCommand(Intent intent) {
        String command = intent == null ? null : intent.getStringExtra(EXTRA_COMMAND);
        if (command == null) return;
        intent.removeExtra(EXTRA_COMMAND);
        if (!GrabCommandKey.matches(intent.getStringExtra(EXTRA_COMMAND_KEY))) return;
        String url = ServerAddress.browsable(intent.getStringExtra(EXTRA_URL));
        if ("start".equals(command)) {
            startQueue();
        } else if ("reader".equals(command)) {
            if (QuickReadSession.hasPages() || QuickReadSession.isDetached()) openReader();
        } else if ("bookmark".equals(command)) {
            // The Bookmarks screen's button only adds: there, Remove is on each card.
            String open = ServerAddress.browsable(web.getUrl());
            if (open != null && GrabBookmarks.has(GrabBookmarks.parse(prefs().getString(KEY_BOOKMARKS, "")), open)) {
                say("This page is already bookmarked.");
            } else {
                toggleBookmark();
            }
        } else if (url != null && ("open".equals(command) || "read".equals(command))) {
            if ("read".equals(command)) {
                if (grabbing || loadingNext || chaptersLeft > 0) {
                    say("Wait for the current grab to finish.");
                    return;
                }
                // The PC remembers a page it already translated, so this costs no tokens while it does.
                quickAfterLoad = true;
            }
            web.loadUrl(url);
        }
    }

    static final String KEY_EXTRA_ADS = "extra_ad_hosts";

    private static final int REQUEST_GALLERY = 41;

    private void pickGallery() {
        Intent pick = new Intent(Intent.ACTION_GET_CONTENT).setType("image/*")
                .addCategory(Intent.CATEGORY_OPENABLE).putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
        startActivityForResult(Intent.createChooser(pick, "Pictures to translate"), REQUEST_GALLERY);
    }

    /** Picked pictures take the same road as ones shared from the gallery, so the title prompt and limits are shared. */
    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request != REQUEST_GALLERY || result != RESULT_OK || data == null) return;
        ArrayList<Uri> picked = new ArrayList<>();
        if (data.getClipData() != null) {
            for (int i = 0; i < data.getClipData().getItemCount(); i++) picked.add(data.getClipData().getItemAt(i).getUri());
        } else if (data.getData() != null) {
            picked.add(data.getData());
        }
        if (picked.isEmpty()) return;
        Intent shared = new Intent(Intent.ACTION_SEND_MULTIPLE).setType("image/*")
                .putParcelableArrayListExtra(Intent.EXTRA_STREAM, picked);
        shareImages(shared);
    }

    /** What another app shared: a link opens in the browser, images go straight to Baihe. */
    private void handleShare(Intent intent) {
        if (intent == null) return;
        String action = intent.getAction();
        String type = intent.getType();
        if (!Intent.ACTION_SEND.equals(action) && !Intent.ACTION_SEND_MULTIPLE.equals(action)) return;
        if (SharedImages.isImageType(type)) {
            shareImages(intent);
        } else if (type != null && type.startsWith("text/")) {
            String link = ShareLink.firstLink(intent.getStringExtra(Intent.EXTRA_TEXT));
            String url = link == null ? null : ServerAddress.browsable(link);
            if (url == null) say("No web link found in what was shared.");
            else askOpenOrQueue(url);
        }
    }

    @SuppressWarnings("deprecation")
    private List<Uri> sharedUris(Intent intent) {
        List<Uri> uris = new ArrayList<>();
        if (Intent.ACTION_SEND_MULTIPLE.equals(intent.getAction())) {
            ArrayList<Uri> many = Build.VERSION.SDK_INT >= 33
                    ? intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri.class)
                    : intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
            if (many != null) uris.addAll(many);
        } else {
            Uri one = Build.VERSION.SDK_INT >= 33
                    ? intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri.class)
                    : intent.getParcelableExtra(Intent.EXTRA_STREAM);
            if (one != null) uris.add(one);
        }
        List<Uri> readable = new ArrayList<>();
        for (Uri uri : uris) {
            if (uri != null && SharedImages.isReadableScheme(uri.getScheme())) readable.add(uri);
        }
        return readable;
    }

    private void shareImages(Intent intent) {
        if (grabbing) {
            say("Wait for the current grab to finish.");
            return;
        }
        String server = prefs().getString(KEY_SERVER, "");
        String token = prefs().getString(KEY_TOKEN, "");
        if (server.isEmpty() || token.isEmpty()) {
            say("Set the server and key in Settings, then share again.");
            showSettings();
            return;
        }
        List<Uri> all = sharedUris(intent);
        if (all.isEmpty()) {
            say("Could not read the shared images.");
            return;
        }
        boolean cut = all.size() > SharedImages.MAX_IMAGES;
        List<Uri> uris = SharedImages.limit(all);
        String subject = intent.getStringExtra(Intent.EXTRA_SUBJECT);
        EditText name = new EditText(this);
        name.setHint("Title name");
        name.setSingleLine(true);
        if (subject != null) name.setText(subject.length() > 200 ? subject.substring(0, 200) : subject);
        new AlertDialog.Builder(this)
                .setTitle("Send to which title?")
                .setView(name)
                .setPositiveButton("Send", (d, w) -> {
                    String title = name.getText().toString().trim();
                    if (title.isEmpty()) {
                        say("Enter a title name.");
                        return;
                    }
                    sendShared(uris, title, cut, server, token, false);
                })
                // A screenshot of a page to read now: translated and shown, nothing saved, no title needed.
                .setNeutralButton("Read now", (d, w) -> sendShared(uris, "", cut, server, token, true))
                .setNegativeButton("Cancel", null)
                .show();
    }

    private void sendShared(List<Uri> uris, String title, boolean cut, String server, String token, boolean read) {
        grabbing = true;
        running = true;
        uploading = true;
        quickRead = read;
        if (read) {
            runName = "Shared pictures";
            runUrl = "";
            cancelRequested = false;
        }
        runOnUiThread(() -> {
            grab.setBusy(true);
            quick.setBusy(true);
        });
        say("Reading shared images");
        sender.execute(() -> {
            List<PageImage> images = new ArrayList<>();
            long used = 0;
            int unreadable = 0;
            boolean truncated = cut;
            for (Uri uri : uris) {
                PageImage image = readShared(uri, images.size());
                if (image == null) {
                    unreadable++;
                } else if (!SharedImages.fitsTotal(used, image.base64.length())) {
                    truncated = true;
                    break;
                } else {
                    used += image.base64.length();
                    images.add(image);
                }
            }
            if (images.isEmpty()) {
                finishGrab("Could not read the shared images.");
                return;
            }
            BaiheClient client = new BaiheClient(server, token);
            client.coverPage = askFirstPageCover(images);
            // A cancel or a closed screen while the question was up is not an answer; sending on would treat a cover as a page.
            if (cancelRequested || isFinishing() || isDestroyed()) return;
            if (read) {
                client.typesetMaxWidth = getResources().getDisplayMetrics().widthPixels;
                client.textStyle = textStyle(prefs());
                read(client, "", images, unreadable, truncated);
                return;
            }
            upload(client, "", java.util.Collections.singletonList(title), null, images, unreadable, truncated);
        });
    }

    /** The first of `images` when the person says it is a cover (left as drawn), else null. Waits for the answer on the sender thread. */
    private PageImage askFirstPageCover(List<PageImage> images) {
        if (images.isEmpty()) return null;
        java.util.concurrent.CountDownLatch answered = new java.util.concurrent.CountDownLatch(1);
        java.util.concurrent.atomic.AtomicBoolean cover = new java.util.concurrent.atomic.AtomicBoolean();
        runOnUiThread(() -> {
            if (isFinishing() || isDestroyed()) {
                answered.countDown();
                return;
            }
            coverDialog = new AlertDialog.Builder(this)
                .setTitle("Is page 1 a cover?")
                .setMessage("A cover is left as it is: no cleaning, no translation.")
                .setPositiveButton("Yes", (d, w) -> { cover.set(true); answered.countDown(); })
                .setNegativeButton("No", (d, w) -> answered.countDown())
                .setCancelable(false)
                .show();
        });
        try {
            while (!answered.await(500, java.util.concurrent.TimeUnit.MILLISECONDS)) {
                if (cancelRequested) {
                    runOnUiThread(this::dismissCoverDialog);
                    return null;
                }
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return null;
        }
        return cover.get() ? images.get(0) : null;
    }

    private AlertDialog coverDialog;

    private void dismissCoverDialog() {
        if (coverDialog != null) {
            coverDialog.dismiss();
            coverDialog = null;
        }
    }

    /** One shared image as base64, or null when it is not an image or is too large to send. */
    private PageImage readShared(Uri uri, int index) {
        try {
            String type = getContentResolver().getType(uri);
            if (!SharedImages.isImageType(type)) return null;
            try (InputStream in = getContentResolver().openInputStream(uri)) {
                if (in == null) return null;
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buffer = new byte[8192];
                int n;
                while ((n = in.read(buffer)) > 0) {
                    if (out.size() + n > Batches.MAX_IMAGE_BYTES) return null;
                    out.write(buffer, 0, n);
                }
                String base64 = Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP);
                return new PageImage("share-" + index, "", type, base64);
            }
        } catch (Exception e) {
            return null;
        }
    }

    private android.view.View divider() {
        android.view.View line = new android.view.View(this);
        line.setBackgroundColor(palette.border);
        return line;
    }

    /** Sections put what a reader needs on this page first; Settings sits last. */
    private void showMore(android.view.View anchor) {
        List<GrabBookmarks.Mark> marks = GrabBookmarks.parse(prefs().getString(KEY_BOOKMARKS, ""));
        String here = ServerAddress.browsable(web.getUrl());
        int savedCount = SavedChapters.list(SavedChapters.root(this)).size();
        int waiting = GrabStore.queue(prefs()).size();
        GrabMenu menu = new GrabMenu(this, palette).section("This page");
        menu.item(translateOn ? "Show original page" : "Translate this page", () -> setTranslate(!translateOn));
        if (QuickReadSession.isDetached()) menu.item("Stop translating", this::cancelGrab);
        else if (QuickReadSession.hasPages()) {
            menu.item("Open reader (" + QuickReadSession.snapshot().size() + " pages)", this::openReader);
            // Leaving the reader keeps a finished chapter so Back never loses it; this is the way to let it go.
            menu.item("Close reader for good", this::closeReaderForGood);
        }
        menu.item(here != null && GrabBookmarks.has(marks, here) ? "Remove bookmark" : "Bookmark this page", this::toggleBookmark);
        menu.item("Save this chapter fresh", this::saveFresh);
        menu.section("This series");
        menu.item("Track this series", this::followSeries);
        menu.item("Save whole series", this::askWholeSeries);
        menu.section("My lists");
        menu.item("Site list", this::openSiteList);
        menu.item("Show this page as titles", this::openBrowse);
        menu.item(marks.isEmpty() ? "Recent and bookmarks" : "Recent and bookmarks (" + marks.size() + ")",
                () -> startActivity(new Intent(this, GrabBookmarksActivity.class)));
        menu.item(savedCount == 0 ? "Saved chapters" : "Saved chapters (" + savedCount + ")", this::showSaved);
        menu.item(waiting == 0 ? "Queue and history" : "Queue and history (" + waiting + " waiting)",
                () -> startActivity(new Intent(this, GrabHistoryActivity.class)));
        menu.section("Send to Baihe");
        menu.item("Pictures from my gallery", this::pickGallery);
        menu.item("Send video to Baihe", this::sendVideo);
        menu.item("Start Live here", this::askStartLive);
        menu.section("App");
        menu.item("Settings", this::showSettings);
        menu.item("Report a problem", () -> ProblemReportDialog.show(this, "Grab", web.getUrl(), web));
        menu.item("Save this page's data to Downloads", this::capturePageData);
        menu.show();
    }

    private String lastRemembered = "";

    /** Saves the open page's markup and same-site scripts to Downloads, so a site's real list data can be inspected. */
    private void capturePageData() {
        String url = web.getUrl();
        if (url == null || ServerAddress.browsable(url) == null) {
            say(OPEN_FIRST);
            return;
        }
        String script;
        try (InputStream in = getAssets().open("capture_page.js")) {
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            byte[] chunk = new byte[4096];
            for (int n; (n = in.read(chunk)) > 0; ) out.write(chunk, 0, n);
            script = new String(out.toByteArray(), StandardCharsets.UTF_8);
        } catch (Exception e) {
            say("Could not read the capture script.");
            return;
        }
        web.evaluateJavascript(script, raw -> {
            String text = "";
            try {
                text = new org.json.JSONTokener(raw == null ? "\"\"" : raw).nextValue().toString();
            } catch (org.json.JSONException ignored) {
                // Nothing readable is reported below.
            }
            if (text.isEmpty()) {
                say("Nothing could be read from this page.");
                return;
            }
            String json = text;
            // Writing the file is slow disk work, so it stays off the main thread like the bridge's saveFile.
            sender.execute(() -> {
                String base64 = android.util.Base64.encodeToString(json.getBytes(StandardCharsets.UTF_8), android.util.Base64.NO_WRAP);
                boolean saved = SaveDownload.saveBytes(this, "baihe-page-data-" + System.currentTimeMillis() + ".json", "application/json", base64);
                runOnUiThread(() -> say(saved ? "Saved to Downloads." : "Could not save to Downloads."));
            });
        });
    }

    /** Tells the PC which page of a public site is open, so this account's other phones can go on from it. */
    private void rememberPlace(String url, String title) {
        String server = prefs().getString(KEY_SERVER, "");
        String token = prefs().getString(KEY_TOKEN, "");
        // No query: it can hold a login token, and this goes to the PC and into its backups.
        String link = ServerAddress.publicSourceUrl(url);
        if (server.isEmpty() || token.isEmpty() || link.isEmpty() || link.equals(lastRemembered)
                || GrabBookmarks.isSite(link) || ServerAddress.sameOrigin(server, link)) return;
        lastRemembered = link;
        sender.execute(() -> {
            try {
                new BaiheClient(server, token).rememberPage(link, title);
            } catch (BaiheClient.BridgeException e) {
                // Only a convenience: a missed save is not worth interrupting the reader.
            }
        });
    }

    /** Chapters saved for offline reading: tap to read, hold to delete. */
    private void showSaved() {
        List<SavedChapters.Saved> saved = SavedChapters.list(SavedChapters.root(this));
        if (saved.isEmpty()) {
            say("No saved chapters. In Quick read, hold a page and choose Save to phone.");
            return;
        }
        String[] names = new String[saved.size()];
        for (int i = 0; i < names.length; i++) names[i] = saved.get(i).title + " (" + saved.get(i).pages + " pages)";
        AlertDialog dialog = new AlertDialog.Builder(this)
                .setTitle("Saved chapters (hold one to delete it)")
                .setItems(names, (d, which) -> startActivity(new Intent(this, QuickReadActivity.class)
                        .putExtra(QuickReadActivity.EXTRA_SAVED, saved.get(which).dir.getName())))
                .setNegativeButton("Close", null)
                .create();
        dialog.getListView().setOnItemLongClickListener((parent, view, which, id) -> {
            SavedChapters.delete(saved.get(which).dir);
            dialog.dismiss();
            say("Deleted from this phone.");
            return true;
        });
        dialog.show();
    }

    static TextStyle textStyle(android.content.SharedPreferences p) {
        return new TextStyle(p.getInt("text_size", 0), p.getBoolean("text_outline", false), p.getInt("text_font", 0));
    }

    static final String KEY_RECENT = "recent_pages";
    private static final int MAX_RECENT = 30;

    /** Keeps the pages opened here on the phone only, so a page can be found again; nothing is sent anywhere. */
    private void noteVisit(String url, String title) {
        String link = ServerAddress.publicSourceUrl(url);
        if (link.isEmpty()) return;
        List<GrabBookmarks.Mark> recent = GrabBookmarks.parse(prefs().getString(KEY_RECENT, ""));
        recent = GrabBookmarks.with(recent, title, link, MAX_RECENT);
        prefs().edit().putString(KEY_RECENT, GrabBookmarks.serialize(recent)).apply();
    }

    static final String KEY_BOOKMARKS = "bookmarks";

    private void toggleBookmark() {
        String link = ServerAddress.browsable(web.getUrl());
        if (link == null) {
            say("Open a page first.");
            return;
        }
        List<GrabBookmarks.Mark> marks = GrabBookmarks.parse(prefs().getString(KEY_BOOKMARKS, ""));
        boolean had = GrabBookmarks.has(marks, link);
        marks = had ? GrabBookmarks.without(marks, link) : GrabBookmarks.with(marks, web.getTitle(), link);
        prefs().edit().putString(KEY_BOOKMARKS, GrabBookmarks.serialize(marks)).apply();
        say(had ? "Bookmark removed." : "Bookmarked.", had ? GrabUi.Kind.INFO : GrabUi.Kind.OK);
    }

    /** Has the PC watch this site's series for new chapters; the phone then pings when one arrives. */
    private void followSeries() {
        String link = ServerAddress.publicSourceUrl(web.getUrl());
        String server = prefs().getString(KEY_SERVER, "");
        String token = prefs().getString(KEY_TOKEN, "");
        if (link == null || !link.startsWith("http")) {
            say("Open a series or chapter page first.");
            return;
        }
        if (server.isEmpty() || token.isEmpty()) {
            say("Set up Grab first: enter your server address and a key.");
            showSettings();
            return;
        }
        say("Asking Baihe to track this series...");
        sender.execute(() -> {
            try {
                String title = new BaiheClient(server, token).follow(link);
                say("Tracking " + (title.isEmpty() ? "this series" : title)
                        + ". With alerts on and the Studio tab signed in, your phone tells you when a new chapter comes out.", GrabUi.Kind.OK);
            } catch (BaiheClient.BridgeException e) {
                say(e.getMessage(), GrabUi.Kind.BAD);
            }
        });
    }

    /**
     * Sends this page's link to Quick video translate on the PC, which downloads and subtitles it.
     * Only the link goes: the phone's logins stay here, so a video that needs one will not download.
     */
    private void sendVideo() {
        String link = ServerAddress.videoLink(web.getUrl());
        if (link.isEmpty()) {
            say("Open a video page on a public website first.");
            return;
        }
        String server = prefs().getString(KEY_SERVER, "");
        String token = prefs().getString(KEY_TOKEN, "");
        if (server.isEmpty() || token.isEmpty()) {
            say("Set up Grab first: enter your server address and a key.");
            showSettings();
            return;
        }
        say("Sending the video link to Baihe...");
        sender.execute(() -> {
            try {
                new BaiheClient(server, token).sendVideo(link);
                say("Sent. Baihe is downloading and subtitling it; follow it in Baihe's Jobs.", GrabUi.Kind.OK);
            } catch (BaiheClient.BridgeException e) {
                say(e.getMessage(), GrabUi.Kind.BAD);
            }
        });
    }

    /** Asks which language the stream speaks, then starts Live captions on it from the PC. */
    private void askStartLive() {
        String link = ServerAddress.videoLink(web.getUrl());
        if (link.isEmpty()) {
            say("Open a live stream page on a public website first.");
            return;
        }
        String server = prefs().getString(KEY_SERVER, "");
        String token = prefs().getString(KEY_TOKEN, "");
        if (server.isEmpty() || token.isEmpty()) {
            say("Set up Grab first: enter your server address and a key.");
            showSettings();
            return;
        }
        String[] codes = {"zh", "ja", "ko"};
        new AlertDialog.Builder(this)
                .setTitle("Start Live: what language is spoken?")
                .setItems(new String[] {"Chinese", "Japanese", "Korean"}, (d, which) -> {
                    say("Starting Live...");
                    sender.execute(() -> {
                        try {
                            new BaiheClient(server, token).startLive(link, codes[which]);
                            say("Live started on the PC. Watch it in Baihe's Live page.", GrabUi.Kind.OK);
                        } catch (BaiheClient.BridgeException e) {
                            say(e.getMessage(), GrabUi.Kind.BAD);
                        }
                    });
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    private void setTranslate(boolean on) {
        translateOn = on;
        web.evaluateJavascript(on ? PageTranslate.ON : PageTranslate.OFF, null);
        if (on) say("Translating this page to English with Google Translate. Save and Read now still use the original page.");
    }

    /** While a grab runs the main button is its Cancel; Quick read comes back when it ends. */
    private void showCancel(boolean running) {
        runOnUiThread(() -> {
            quick.setDanger(running);
            if (running) quick.setLabel("Cancel", palette.onAccent, R.drawable.ic_stop);
            else {
                quick.setLabel("Read now", palette.onAccent, R.drawable.ic_quick);
                quick.setBusy(false);
            }
        });
    }

    /** Stops this grab on the phone and tells the server to drop the pages it has not started. */
    private void cancelGrab() {
        boolean betweenParts = !grabbing && followingParts && chaptersLeft > 0;
        if (!grabbing && !betweenParts) return;
        cancelRequested = true;
        queueRunning = false;
        fromQueue = false;
        chaptersLeft = 0;
        loadingNext = false;
        followingParts = false;
        if (betweenParts) {
            // The next part is only loading: nothing is running on the server to stop.
            partsContinuing = false;
            QuickReadSession.onCancel(null);
            QuickReadSession.finish();
            showCancel(false);
            say("Cancelled.");
            return;
        }
        String id = runId;
        String server = prefs().getString(KEY_SERVER, "");
        String token = prefs().getString(KEY_TOKEN, "");
        BaiheClient running = activeClient;
        if (running != null || (id != null && uploading)) {
            new Thread(() -> {
                if (running != null) running.abort();
                if (id == null || !uploading) return;
                try {
                    new BaiheClient(server, token).cancelRun(id);
                } catch (BaiheClient.BridgeException ignored) {
                    // The phone side has already stopped; the server only finishes its page in flight.
                }
            }, "grab-cancel").start();
        }
        QuickReadSession.finish();
        if (uploading) say("Cancelling...", GrabUi.Kind.BUSY);
        else finishGrab("Cancelled.");
    }

    private void recordDone(String message) {
        if (message == null || message.isEmpty()) return;
        GrabStore.record(prefs(), new GrabQueue.Done(System.currentTimeMillis(),
                runName.isEmpty() ? "Page" : runName, message, runUrl, quickRead));
    }

    /** The next waiting chapter while the queue is running, or null (which also ends the run). */
    private GrabQueue.Item takeQueued() {
        if (!queueRunning) return null;
        GrabQueue.Item item = GrabStore.take(prefs());
        if (item == null) queueRunning = false;
        return item;
    }

    /** Stops the queue with the chapter in hand, and the ones still to follow it, first in it again. */
    private void backToQueue() {
        GrabStore.putBack(prefs(), new GrabQueue.Item(pageUrl, Math.max(1, chaptersLeft), runName));
        queueRunning = false;
        fromQueue = false;
    }

    /** Opens a waiting chapter; the page-finished hook starts the grab, as it does for the next chapter of a series. */
    private void launchQueued(GrabQueue.Item item) {
        runName = item.name;
        runUrl = item.url;
        pageUrl = item.url;
        fromQueue = true;
        chaptersLeft = item.chapters;
        loadingNext = true;
        pageNotReached = false;
        int load = ++queueLoads;
        GrabKeepAlive.start(getApplicationContext());
        showChapterState();
        int more = GrabStore.queue(prefs()).size();
        say("Next in the queue: " + item.name + (more > 0 ? " (" + more + " more after it)" : ""), GrabUi.Kind.BUSY);
        web.loadUrl(item.url);
        // A page that never finishes loading must not hold the rest of the queue.
        web.postDelayed(() -> {
            if (loadingNext && !grabbing && load == queueLoads) {
                loadingNext = false;
                finishGrab("The page did not load.");
            }
        }, QUEUE_PAGE_LOAD_MS);
    }

    private void addCountToQueue(int n) {
        String url = web.getUrl();
        if (url == null || ServerAddress.browsable(url) == null) {
            say(OPEN_FIRST);
            return;
        }
        addToQueue(url, n);
    }

    /** Reads the chapter list on the open series page and, after a warning, queues every chapter not yet done. */
    private void askWholeSeries() {
        String url = web.getUrl();
        if (url == null || ServerAddress.browsable(url) == null) {
            say(OPEN_FIRST);
            return;
        }
        web.evaluateJavascript(SeriesRun.LINKS_JS, raw -> {
            // evaluateJavascript hands back the script's string as a JSON string literal.
            String json = "[]";
            try {
                json = new org.json.JSONTokener(raw == null ? "\"[]\"" : raw).nextValue().toString();
            } catch (org.json.JSONException ignored) {
                // Nothing readable lists no chapters.
            }
            List<GrabQueue.Item> links = SeriesRun.parseLinks(json, url);
            if (links.size() < SeriesRun.MIN_LIST) {
                say("Open the series page, the one that lists its chapters, first.");
                return;
            }
            SeriesRun.Plan plan = SeriesRun.plan(links, GrabStore.doneChapters(prefs()), GrabStore.doneHistory(prefs()), GrabStore.queue(prefs()));
            int room = GrabQueue.MAX_QUEUED - GrabStore.queue(prefs()).size();
            if (plan.fresh.isEmpty() || room <= 0) {
                say(plan.fresh.isEmpty() ? "Every chapter listed here is already done or waiting." : "The queue is full.");
                return;
            }
            new AlertDialog.Builder(this)
                    .setTitle("Save the whole series?")
                    .setMessage(SeriesRun.warning(plan, room))
                    .setPositiveButton("Add " + Math.min(plan.fresh.size(), room) + " chapters", (d, w) -> addSeries(plan, room))
                    .setNegativeButton("Cancel", null)
                    .show();
        });
    }

    private void addSeries(SeriesRun.Plan plan, int room) {
        boolean idle = !grabbing && !loadingNext && chaptersLeft == 0;
        int added = 0;
        for (GrabQueue.Item item : plan.fresh) {
            if (added >= room || !GrabStore.add(prefs(), item)) break;
            added++;
        }
        if (idle && added > 0) startQueue();
        else say("Added " + added + " chapters to the queue (" + GrabStore.queue(prefs()).size() + " waiting).");
    }

    /** A link from another app can wait for its turn, whatever site it is on, instead of replacing the page being grabbed. */
    private void askOpenOrQueue(String url) {
        // A read that has not started yet counts as busy: it reads whatever page is open when it starts,
        // and a link another app shares must not become that page without the person choosing it.
        if (!grabbing && !loadingNext && chaptersLeft == 0 && !quickAfterLoad && !quickStarting) {
            web.loadUrl(url);
            return;
        }
        new AlertDialog.Builder(this)
                .setTitle("A save is running")
                .setMessage("Add " + GrabQueue.siteOf(url) + " to the queue, or open it now (that cuts the grab short)?")
                .setPositiveButton("Add to queue", (d, w) -> addToQueue(url, 1, GrabQueue.nameFor(null, url)))
                .setNegativeButton("Open now", (d, w) -> web.loadUrl(url))
                .setNeutralButton("Cancel", null)
                .show();
    }

    private void addToQueue(String url, int chapters) {
        addToQueue(url, chapters, GrabQueue.nameFor(web.getTitle(), url));
    }

    private void addToQueue(String url, int chapters, String name) {
        GrabQueue.Item item = new GrabQueue.Item(url, chapters, name);
        boolean idle = !grabbing && !loadingNext && chaptersLeft == 0;
        if (!GrabStore.add(prefs(), item)) {
            say(GrabStore.queue(prefs()).size() >= GrabQueue.MAX_QUEUED
                    ? "The queue is full." : "That chapter is already in the queue.");
            return;
        }
        if (idle) {
            startQueue();
        } else {
            // finishGrab only takes a waiting page while the queue is running, so adding during a grab starts it.
            queueRunning = true;
            say("Added to the queue (" + GrabStore.queue(prefs()).size() + " waiting). It runs when this grab is done.");
        }
    }

    /** Starts working through the queue from the first waiting chapter; does nothing while a grab is running. */
    private void startQueue() {
        if (grabbing || loadingNext) {
            say("Wait for the current grab to finish.");
            return;
        }
        queueRunning = true;
        GrabQueue.Item first = takeQueued();
        if (first == null) {
            say("The queue is empty.");
            return;
        }
        launchQueued(first);
    }

    private void showChapterState() {
        if (chaptersLeft > 0 && !followingParts) chapters.setLabel(
                GrabQueue.untilEnd(chaptersLeft) ? "Stop (to the end)" : "Stop (" + chaptersLeft + " left)", palette.bad, R.drawable.ic_stop);
        else {
            chapters.setLabel("Save chapters", palette.muted, R.drawable.ic_chapters);
            chapters.resetTint();
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        web.saveState(outState);
    }

    @Override
    protected void onStart() {
        super.onStart();
        shownNow = true;
        // The reader is destroyed after this screen is shown again, so it reports being left.
        QuickReadSession.onDetach(() -> runOnUiThread(this::showReaderLeft));
        showReaderLeft();
        showReaderKept();
    }

    /** A finished chapter whose reader was closed can be opened again from here and from More. */
    private void showReaderKept() {
        if (grabbing || uploading || QuickReadSession.isDetached() || !QuickReadSession.hasPages()) return;
        chip.showTappable("Last Quick read: " + QuickReadSession.snapshot().size() + " pages. Tap here to open it.",
                GrabUi.Kind.OK, this::openReader);
    }

    /** True only when no grab, chapter hop or Quick read is under way, so a pop-up click never lands mid-run. */
    private boolean browsingIdle() {
        return !grabbing && !loadingNext && chaptersLeft == 0 && !QuickReadSession.isDetached();
    }

    /** Ads often appear a moment after load, so the script is tried three times, and a clicked pop-up ends that try. */
    private void closePopupAds() {
        String script;
        try (InputStream in = getAssets().open("popup_close.js")) {
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            byte[] chunk = new byte[4096];
            for (int n; (n = in.read(chunk)) > 0; ) out.write(chunk, 0, n);
            script = new String(out.toByteArray(), StandardCharsets.UTF_8);
        } catch (Exception e) {
            return;
        }
        for (int delay : new int[] {800, 2500, 5000}) {
            web.postDelayed(() -> {
                if (browsingIdle()) web.evaluateJavascript(script, null);
            }, delay);
        }
    }

    /** A reader left mid-grab: the grab shows it is still working, and Quick read opens the reader again. */
    private void showReaderLeft() {
        if (!QuickReadSession.isDetached()) return;
        quick.setDanger(false);
        quick.setLabel("Open reader", palette.onAccent, R.drawable.ic_quick);
        say(backgroundLine(QuickReadSession.snapshot().size()));
    }

    private static String backgroundLine(int ready) {
        int total = QuickReadSession.total();
        String count = total > ready ? ready + " of " + total + " ready" : ready + " pages ready";
        return "Reading: " + count + ". Tap here to open the reader. More > Stop translating cancels it.";
    }

    private void closeReaderForGood() {
        QuickReadSession.abandon();
        QuickReadActivity.clear(this);
        say("Reader closed. Its pages are gone from this phone.");
    }

    private void openReader() {
        startActivity(new Intent(this, QuickReadActivity.class));
    }

    @Override
    protected void onStop() {
        super.onStop();
        shownNow = false;
        // Android writes cookies to disk on its own schedule; a login made just before the app is killed would be lost.
        android.webkit.CookieManager.getInstance().flush();
    }

    @Override
    protected void onDestroy() {
        dismissCoverDialog();
        QuickReadSession.onDetach(null);
        running = false;
        GrabKeepAlive.stop(getApplicationContext());
        bridge.cancel();
        sender.shutdownNow();
        web.destroy();
        super.onDestroy();
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        // The list opened from the menu sits over a page that is still loaded; Back closes it first.
        if (keyCode == KeyEvent.KEYCODE_BACK && sitesHolder.getVisibility() == android.view.View.VISIBLE
                && ServerAddress.browsable(web.getUrl()) != null) {
            sitesHolder.setVisibility(android.view.View.GONE);
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_BACK && web.canGoBack()) {
            web.goBack();
            return true;
        }
        // Closing this screen would stop a running grab; Back brings Studio forward and leaves it going.
        if (keyCode == KeyEvent.KEYCODE_BACK && (grabbing || QuickReadSession.isDetached())) {
            ShellTabs.show(this, MainActivity.class);
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    private SharedPreferences prefs() {
        return getSharedPreferences(PREFS, MODE_PRIVATE);
    }

    /** The open page, if it is a site's list page, shown as the app's own list of titles. */
    private void openBrowse() {
        String url = ServerAddress.browsable(web.getUrl());
        if (url == null) {
            say("Open a site's list page first, such as its popular or latest list.");
            return;
        }
        startActivity(new Intent(this, GrabBrowseActivity.class).putExtra(GrabBrowseActivity.EXTRA_URL, url));
    }

    /** The list covers a page a running grab is still reading, so it waits for the grab. */
    private void openSiteList() {
        if (grabbing) say("Wait for the current grab to finish.");
        else showSites();
    }

    private void go() {
        // Go on an empty box is the way back to the list of sites.
        if (address.getText().toString().trim().isEmpty()) {
            openSiteList();
            return;
        }
        String url = ServerAddress.browsable(address.getText().toString());
        if (url != null) web.loadUrl(url);
    }

    private void say(String text) {
        // The bar for a Quick read the reader was left on: a tap goes back to it.
        if (text.startsWith("Reading: ")) {
            runOnUiThread(() -> chip.showTappable(text, GrabUi.Kind.BUSY, this::openReader));
            return;
        }
        boolean busy = text.startsWith("Reading ") || text.startsWith("Redrawing ") || text.startsWith("Sending ")
                || text.startsWith("Still translating");
        say(text, busy ? GrabUi.Kind.BUSY : GrabUi.Kind.INFO);
    }

    private void say(String text, GrabUi.Kind kind) {
        runOnUiThread(() -> chip.show(text, kind));
    }

    private void showSettings() {
        startActivity(new Intent(this, GrabSettingsActivity.class));
    }

    private void startGrab() {
        startGrab(false);
    }

    /** Forgets this chapter on the PC and here, then saves it, so the pages cannot come from a cache. */
    private boolean clearingForFresh;
    // Shown at the end of the grab: a status chip would be replaced by the grab's own first message.
    private String freshNote = "";

    private void saveFresh() {
        if (grabbing || translateRestoring || clearingForFresh) {
            say("Wait for the current grab to finish.");
            return;
        }
        String server = prefs().getString(KEY_SERVER, "");
        String token = prefs().getString(KEY_TOKEN, "");
        String current = web.getUrl();
        if (server.isEmpty() || token.isEmpty() || current == null || current.isEmpty() || current.startsWith("about:")) {
            startGrab();
            return;
        }
        clearingForFresh = true;
        new Thread(() -> {
            try {
                // The PC goes first: a phone that forgot the chapter while the PC still answered from its cache would redo nothing.
                java.util.List<String> none = new java.util.ArrayList<>();
                new BaiheClient(server, token).clearQuickReadCache(java.util.Collections.singletonList(current), none);
                GrabStore.forget(prefs(), GrabClear.keysToForget(java.util.Collections.singletonList(current), false,
                        GrabStore.doneChapters(prefs()), GrabStore.history(prefs())));
                runOnUiThread(() -> {
                    clearingForFresh = false;
                    // Another chapter on screen by now was not cleared, so it must not be saved as if it were.
                    if (current.equals(web.getUrl())) startGrab();
                    else say("The page changed while clearing, so nothing was saved. Tap Save this chapter fresh again.");
                });
            } catch (BaiheClient.BridgeException e) {
                // A PC too old to know the clear still saves; the closing line then comes from a plain Save.
                boolean saveAnyway = BaiheClient.clearMayBeUnknown(e.status);
                if (saveAnyway) {
                    try {
                        GrabStore.forget(prefs(), GrabClear.keysToForget(java.util.Collections.singletonList(current), false,
                                GrabStore.doneChapters(prefs()), GrabStore.history(prefs())));
                    } catch (RuntimeException ignored) {
                        // The phone's marks are a convenience; the save below still runs.
                    }
                }
                runOnUiThread(() -> {
                    clearingForFresh = false;
                    if (saveAnyway && current.equals(web.getUrl())) {
                        freshNote = " Could not clear the PC's saved pages (it may need a new Baihe release), so pages may have come from its cache.";
                        android.widget.Toast.makeText(this, "The PC cannot clear saved pages; saving without clearing.", android.widget.Toast.LENGTH_LONG).show();
                        startGrab();
                    } else {
                        say("The PC did not answer, so nothing was cleared and nothing was saved: " + e.getMessage());
                    }
                });
            }
        }).start();
    }

    private void startGrab(boolean readOnly) {
        if (translateRestoring) return;
        if (grabbing) {
            say("Wait for the current grab to finish.");
            return;
        }
        // Following chapters saves each one, so a Quick read never starts inside that run.
        if (readOnly && chaptersLeft > 0 && !followingParts) {
            say("Stop saving chapters first.");
            return;
        }
        String server = prefs().getString(KEY_SERVER, "");
        String token = prefs().getString(KEY_TOKEN, "");
        if (server.isEmpty() || token.isEmpty()) {
            say("Set up Grab first: enter your server address and a key.");
            showSettings();
            return;
        }
        String current = web.getUrl();
        if (current == null || current.isEmpty() || current.startsWith("about:")) {
            say(OPEN_FIRST);
            return;
        }
        if (translateOn) {
            // The widget rewrites the page's text; the grab must read the site's own page.
            translateOn = false;
            translateRestoring = true;
            web.evaluateJavascript(PageTranslate.OFF, null);
            web.postDelayed(() -> {
                translateRestoring = false;
                startGrab(readOnly);
            }, 800);
            return;
        }
        grabbing = true;
        running = true;
        holdZoom(true);
        GrabKeepAlive.start(getApplicationContext());
        if (!loadingNext && !queueRunning) {
            runName = GrabQueue.nameFor(web.getTitle(), current);
            runUrl = current;
        }
        quickRead = readOnly;
        grabStartedAt = System.currentTimeMillis();
        runId = "grab-" + newNonce().substring(0, 16);
        cancelRequested = false;
        grab.setBusy(true);
        showCancel(true);
        say("Reading pages");
        String nonce = newNonce();
        bridge.start(nonce);
        pageUrl = web.getUrl() == null ? "" : web.getUrl();
        pageAgent = web.getSettings().getUserAgentString();
        runningGrab = nonce;
        awayStartedAt = 0;
        awayTotal = 0;
        awayCounted = 0;
        photoNoticeShown = false;
        web.postDelayed(new Runnable() {
            @Override public void run() {
                if (!grabbing || uploading || !nonce.equals(runningGrab)) return;
                // Time spent waiting for the person to come back is not the page's fault.
                long away = awayTotal + (awayStartedAt > 0 ? System.currentTimeMillis() - awayStartedAt : 0);
                if (away > awayCounted) {
                    long extra = away - awayCounted;
                    awayCounted = away;
                    web.postDelayed(this, extra);
                    return;
                }
                finishGrab("The page did not finish.");
            }
        }, GRAB_TIMEOUT_MS);
        try (InputStream in = getAssets().open("grab.js")) {
            // InputStream.readAllBytes needs API 33; the app runs on API 26.
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            byte[] chunk = new byte[8192];
            for (int n; (n = in.read(chunk)) > 0; ) out.write(chunk, 0, n);
            String script = new String(out.toByteArray(), StandardCharsets.UTF_8).replace("__NONCE__", nonce);
            web.evaluateJavascript(script, null);
        } catch (Exception e) {
            finishGrab("Could not start the grab.");
        }
    }

    private String newNonce() {
        byte[] bytes = new byte[16];
        random.nextBytes(bytes);
        StringBuilder out = new StringBuilder();
        for (byte b : bytes) out.append(String.format("%02x", b));
        return out.toString();
    }

    /** Pressing Chapters asks how many to follow; pressing it again while following stops. */
    private void toggleChapters() {
        if (chaptersLeft > 0) {
            // A page that is still loading is off the queue with nothing of it saved.
            if (fromQueue && !grabbing) backToQueue();
            chaptersLeft = 0;
            loadingNext = false;
            queueRunning = false;
            runOnUiThread(this::showChapterState);
            say(grabbing ? "Stopped after this chapter." : "Stopped.");
            return;
        }
        // A save that is running only blocks Start now; a chapter can still be queued behind it.
        askChapterCount("Save this chapter and the next ones", "How many chapters in all (up to " + MAX_CHAPTERS + ")?",
                "3", "Start now", n -> {
                    if (grabbing) {
                        say("Wait for the current save to finish, or add it to the queue.");
                        return;
                    }
                    chaptersLeft = n;
                    showChapterState();
                    startGrab();
                }, this::addCountToQueue);
    }

    /** A run to the last chapter can be hundreds of chapters, so the size and cost are shown before it starts. */
    private void confirmUntilEnd(java.util.function.IntConsumer onChosen) {
        new AlertDialog.Builder(this)
                .setTitle("Keep going to the last chapter?")
                .setMessage("This can run up to " + GrabQueue.UNTIL_END + " chapters, one after another, while this phone "
                        + "stays on and Grab stays open (roughly 2 to 5 minutes each). It stops by itself when the site has "
                        + "no next chapter or the next one was grabbed before. With a billed engine every page of every "
                        + "chapter is billed until your PC's monthly cap stops it. Stop ends it at any time.")
                .setPositiveButton("Keep going", (d, w) -> onChosen.accept(GrabQueue.UNTIL_END))
                .setNegativeButton("Cancel", null)
                .show();
    }

    /** A chapter count, or the last chapter of the series, handed to onChosen; the same question wherever chapters are followed. */
    private void askChapterCount(String title, String message, String defaultCount, String confirm,
                                  java.util.function.IntConsumer onChosen) {
        askChapterCount(title, message, defaultCount, confirm, onChosen, null);
    }

    /** With onQueue, the dialog also offers Add to queue: the same count, saved later instead of now. */
    private void askChapterCount(String title, String message, String defaultCount, String confirm,
                                  java.util.function.IntConsumer onChosen, java.util.function.IntConsumer onQueue) {
        LinearLayout form = new LinearLayout(this);
        form.setOrientation(LinearLayout.VERTICAL);
        int pad = (int) (20 * getResources().getDisplayMetrics().density);
        form.setPadding(pad, 0, pad, 0);
        EditText count = new EditText(this);
        count.setInputType(InputType.TYPE_CLASS_NUMBER);
        count.setText(defaultCount);
        android.widget.CheckBox toEnd = new android.widget.CheckBox(this);
        toEnd.setText("Keep going until the last chapter");
        toEnd.setOnCheckedChangeListener((box, on) -> count.setEnabled(!on));
        form.addView(count);
        form.addView(toEnd);
        new AlertDialog.Builder(this)
                .setTitle(title)
                .setMessage(message)
                .setView(form)
                .setPositiveButton(confirm, (d, w) -> choose(count, toEnd, onChosen))
                .setNeutralButton(onQueue == null ? null : "Add to queue", (d, w) -> choose(count, toEnd, onQueue))
                .setNegativeButton("Cancel", null)
                .show();
    }

    private void choose(EditText count, android.widget.CheckBox toEnd, java.util.function.IntConsumer onChosen) {
        if (toEnd.isChecked()) {
            confirmUntilEnd(onChosen);
            return;
        }
        int n = 0;
        try {
            n = Integer.parseInt(count.getText().toString().trim());
        } catch (NumberFormatException ignored) {
            // Falls through to the range message below.
        }
        if (n < 1 || n > MAX_CHAPTERS) {
            say("Enter a number from 1 to " + MAX_CHAPTERS + ".");
            return;
        }
        onChosen.accept(n);
    }

    /**
     * A pinched-in page makes the page's measurements disagree with the photo of it, so a grab
     * un-pinches the page and refuses pinching until it ends.
     */
    private void holdZoom(boolean hold) {
        runOnUiThread(() -> {
            if (web == null) return;
            web.getSettings().setBuiltInZoomControls(!hold);
            if (!hold) return;
            web.evaluateJavascript("window.visualViewport ? document.documentElement.clientWidth / window.visualViewport.width : 1", value -> {
                try {
                    float scale = Float.parseFloat(value.replace("\"", ""));
                    if (scale > 1.02f && scale < 50f) web.zoomBy(1f / scale);
                } catch (RuntimeException ignored) {
                    // No scale to undo: the page is left as it is.
                }
            });
        });
    }

    /** Ends one grab; when following chapters and this one went through, opens the next. */
    private void finishGrab(String message) {
        finishGrab(message, false);
    }

    private void finishGrab(String message, boolean sent) {
        finishGrab(message, sent, false);
    }

    private void finishGrab(String message, boolean sent, boolean noConnection) {
        grabbing = false;
        awayStartedAt = 0;
        GrabKeepAlive.clearWaiting(getApplicationContext());
        running = false;
        // A later Cancel must not cut the request of a grab that has already ended.
        activeClient = null;
        holdZoom(false);
        uploading = false;
        bridge.cancel();
        strips.clear();
        boolean phoneOffline = fromQueue && !sent && offline();
        if (fromQueue && (noConnection || phoneOffline)) {
            // Every later chapter would end the same way, and each start takes one off the queue.
            backToQueue();
            message = GrabQueue.keptMessage(message, phoneOffline);
        }
        String next = null;
        if (chaptersLeft > 0) {
            boolean toEnd = GrabQueue.untilEnd(chaptersLeft);
            chaptersLeft--;
            if (sent && chaptersLeft > 0) {
                next = ServerAddress.nextChapterUrl(pageUrl, pageNext);
                if (next == null) {
                    message = message + (toEnd ? ". That was the last chapter." : ". No next chapter link was found.");
                } else if (toEnd && SeriesRun.stopsBefore(next, pageUrl, GrabStore.doneChapters(prefs()), GrabStore.doneHistory(prefs()))) {
                    // An earlier run already sent everything from here on; going further would only repeat it.
                    next = null;
                    message = message + ". The next chapter was grabbed before, so it stopped here.";
                }
            }
            if (next == null) chaptersLeft = 0;
        }
        if (chaptersLeft == 0) {
            if (partsContinuing) {
                // The chain ended with the reader still waiting for a next part that will not come.
                QuickReadSession.onCancel(null);
                QuickReadSession.finish();
            }
            followingParts = false;
            partsContinuing = false;
        }
        GrabQueue.Item queued = null;
        if (next == null && chaptersLeft == 0) {
            recordDone(message);
            fromQueue = false;
            queued = takeQueued();
        }
        if (next == null && queued == null) GrabKeepAlive.stop(getApplicationContext());
        String shown = message;
        String go = next;
        GrabQueue.Item following = queued;
        runOnUiThread(() -> {
            grab.setBusy(false);
            if (!(go != null && followingParts)) showCancel(false);
            showChapterState();
            chip.show(shown, GrabUi.kindOf(shown, sent));
            if (go != null) {
                loadingNext = true;
                queueLoads++;
                pageNotReached = false;
                pageUrl = go;
                web.loadUrl(go);
            } else if (following != null) {
                launchQueued(following);
            }
        });
    }

    // Chapters waiting to be grabbed one after another; queueRunning is true while the phone is working through them.
    private volatile String runUrl = "";
    private volatile boolean quickAfterLoad;
    private volatile boolean quickStarting;
    private volatile boolean queueRunning;
    // The chapter in hand was taken off the queue, so it goes back there when it finds no connection.
    private volatile boolean fromQueue;
    // Tells one queued page load from a later one, of the same chapter too, when its timeout fires. Main thread only.
    private int queueLoads;
    // The page being loaded for a run never arrived; its browser error page has no chapter to save. Main thread only.
    private boolean pageNotReached;
    private volatile String runName = "";
    private static final long QUEUE_PAGE_LOAD_MS = 2 * 60 * 1000;
    private static final int MAX_CHAPTERS = GrabQueue.MAX_CHAPTERS;
    private static final String OPEN_FIRST = "Open a comic chapter first: enter its site address above and tap Go.";
    private static final int QUICK_READ_BATCH = 2;
    // With the PC joining slices, a request carries a few more so a chunk has something to join.
    private static final int QUICK_READ_STITCH_BATCH = 4;
    // Batches in flight at once: the PC reads two pages at a time, so one stream leaves it waiting on uploads.
    private static final int QUICK_READ_STREAMS = 3;
    private volatile String pageNext = "";
    private volatile String pageLanguage = "";
    private JSONArray pageChapters = new JSONArray();

    private static final long GRAB_TIMEOUT_MS = 9 * 60 * 1000;
    // Photographing needs Baihe on screen; the time the person spends elsewhere is added to the limit.
    private long awayStartedAt;
    private long awayTotal;
    private long awayCounted;
    private boolean photoNoticeShown;
    // This screen itself, not just any Baihe screen: another Baihe screen on top hides the page being photographed.
    private volatile boolean shownNow;
    private volatile String runningGrab = "";
    // Names this grab's batches on the server so Cancel can stop the pages it has not started.
    private volatile String runId;
    private volatile BaiheClient activeClient;
    private volatile long grabStartedAt;
    private volatile boolean cancelRequested;
    // From the web view, not the page: a page can claim any address.
    private volatile String pageUrl = "";
    private volatile String pageAgent = "";
    private static final java.util.concurrent.atomic.AtomicInteger readCounter = new java.util.concurrent.atomic.AtomicInteger();
    private List<String> pageTitles = new ArrayList<>();

    // A site that keeps its comic canvases from being read gets its pages from what the web view
    // shows on screen: strips are cropped here, joined here, and filed as the page. Nothing leaves
    // the app except to the running grab, by its secret callback name.
    private final PageStrips<Bitmap> strips = new PageStrips<>();
    // Why pages the phone could not photograph were left out, for the closing summary.
    private volatile String notPhotographed = "";
    private boolean desktopAgent;

    @Override
    public void onSnap(String id, String key, double left, double top, double width, double height, double viewWidth, boolean accept) {
        final String run = runningGrab;
        runOnUiThread(() -> {
            if (web == null || run.isEmpty() || !grabbing || web.getWidth() <= 0 || web.getHeight() <= 0) {
                answerSnap(run, id, 0);
                return;
            }
            // The screen cannot be photographed from another app: the page waits and asks again.
            if (!shownNow) {
                if (awayStartedAt == 0) {
                    awayStartedAt = System.currentTimeMillis();
                    GrabKeepAlive.notifyWaiting(getApplicationContext());
                }
                answerSnap(run, id, 4);
                return;
            }
            if (!photoNoticeShown) {
                photoNoticeShown = true;
                say("Photographing pages: keep Baihe open on screen until it finishes.");
            }
            if (awayStartedAt > 0) {
                awayTotal += System.currentTimeMillis() - awayStartedAt;
                awayStartedAt = 0;
                GrabKeepAlive.clearWaiting(getApplicationContext());
            }
            int[] at = new int[2];
            web.getLocationInWindow(at);
            Bitmap shot = Bitmap.createBitmap(web.getWidth(), web.getHeight(), Bitmap.Config.ARGB_8888);
            android.graphics.Rect area = new android.graphics.Rect(at[0], at[1], at[0] + web.getWidth(), at[1] + web.getHeight());
            try {
                android.view.PixelCopy.request(getWindow(), area, shot, result -> {
                    int code = 0;
                    if (result == android.view.PixelCopy.SUCCESS) {
                        double scale = shot.getWidth() / viewWidth;
                        int x = Math.max(0, (int) Math.round(left * scale));
                        int y = Math.max(0, (int) Math.round(top * scale));
                        int wantedW = (int) Math.round(width * scale);
                        int wantedH = (int) Math.round(height * scale);
                        int w = Math.min(shot.getWidth() - x, wantedW);
                        int h = Math.min(shot.getHeight() - y, wantedH);
                        if (w > 0 && h > 0 && StripCheck.clipped(left, wantedW, wantedH, w, h, scale)) {
                            code = 3;
                        } else if (w > 0 && h > 0) {
                            // A grab that ended while the picture was taken must not leave a strip behind.
                            if (grabbing && run.equals(runningGrab)) {
                                Bitmap strip = Bitmap.createBitmap(shot, x, y, w, h);
                                if (!accept && StripCheck.looksBlank(brightnessSamples(strip))) {
                                    // The reader has not drawn this page yet: nothing is kept and the page asks again.
                                    strip.recycle();
                                    code = 2;
                                } else {
                                    strips.add(key, strip);
                                    code = 1;
                                }
                            }
                        }
                    }
                    shot.recycle();
                    answerSnap(run, id, code);
                }, new android.os.Handler(android.os.Looper.getMainLooper()));
            } catch (RuntimeException e) {
                shot.recycle();
                answerSnap(run, id, 0);
            }
        });
    }

    @Override
    public void onDropStrip(String id, String key) {
        final String run = runningGrab;
        Bitmap removed = strips.removeLast(key);
        if (removed != null) removed.recycle();
        final boolean ok = removed != null;
        runOnUiThread(() -> answerSnap(run, id, ok ? 1 : 0));
    }

    @Override
    public void onStitch(String id, String key) {
        final String run = runningGrab;
        final String title = runName;
        List<Bitmap> taken = strips.take(key);
        sender.execute(() -> {
            boolean ok = false;
            if (!taken.isEmpty() && grabbing && run.equals(runningGrab)) {
                int width = 0;
                int height = 0;
                for (Bitmap strip : taken) {
                    width = Math.max(width, strip.getWidth());
                    height += strip.getHeight();
                }
                Bitmap page = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888);
                android.graphics.Canvas canvas = new android.graphics.Canvas(page);
                int top = 0;
                for (Bitmap strip : taken) {
                    canvas.drawBitmap(strip, 0, top, null);
                    top += strip.getHeight();
                }
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                bridge.pageJoined(key, width, height);
                int[] rowPixels = new int[width];
                int[] rows = new int[height];
                for (int y = 0; y < height; y++) {
                    page.getPixels(rowPixels, 0, width, 0, y, width, 1);
                    rows[y] = PageSeams.rowHash(rowPixels, width);
                }
                bridge.pageRows(key, rows);
                page.compress(Bitmap.CompressFormat.JPEG, 90, out);
                page.recycle();
                byte[] jpeg = out.toByteArray();
                bridge.markPhotographed(key);
                bridge.image(run, key, "", "image/jpeg", Base64.encodeToString(jpeg, Base64.NO_WRAP));
                ok = true;
                // After the page is on its way, and only for a grab still running: a slow gallery write must not hold
                // the page back, and a cancelled grab leaves nothing behind.
                if (grabbing && run.equals(runningGrab)) saveOriginal(run, title, key, jpeg);
            }
            for (Bitmap strip : taken) strip.recycle();
            final boolean filed = ok;
            runOnUiThread(() -> answerSnap(run, id, filed ? 1 : 0));
        });
    }

    private String originalsRun = "";
    private String originalsFolder = "";
    private final java.util.Map<String, android.net.Uri> originalsSaved = new java.util.HashMap<>();

    /** Keeps the photo of a page in the gallery, in page order, so what the phone captured can be looked at. */
    private void saveOriginal(String run, String title, String key, byte[] jpeg) {
        try {
            if (!prefs().getBoolean(KEY_SAVE_ORIGINALS, DEFAULT_SAVE_ORIGINALS) || !key.matches("p[0-9]{1,5}")) return;
            if (!run.equals(originalsRun)) {
                originalsRun = run;
                originalsSaved.clear();
                originalsFolder = GallerySave.folderName(title,
                        new java.text.SimpleDateFormat("yyyy-MM-dd HH.mm.ss", java.util.Locale.ROOT).format(new java.util.Date()));
            }
            android.net.Uri saved = GallerySave.save(getApplicationContext(), originalsFolder,
                    GallerySave.fileName(Integer.parseInt(key.substring(1)) + 1), jpeg);
            // A page taken again replaces its earlier photo, which would otherwise be renamed beside it.
            android.net.Uri earlier = saved == null ? null : originalsSaved.put(key, saved);
            if (earlier != null) GallerySave.remove(getApplicationContext(), earlier);
        } catch (RuntimeException ignored) {
            // The gallery copy is only for checking; the grab goes on without it.
        }
    }

    /**
     * Keeps a copy of a picture the PC left out, named "not-a-page", beside the page photos, so a real page
     * thrown out by the PC's filter can be looked at. A repeat of an earlier page is not worth a copy.
     */
    private void saveNotAPage(String run, List<PageImage> pages, String key, String reason) {
        try {
            if (!prefs().getBoolean(KEY_SAVE_ORIGINALS, DEFAULT_SAVE_ORIGINALS) || !run.equals(originalsRun)
                    || !key.matches("p[0-9]{1,5}") || reason.startsWith("same picture")) return;
            for (PageImage image : pages) {
                if (!key.equals(image.key) || image.base64.isEmpty()) continue;
                GallerySave.save(getApplicationContext(), originalsFolder, GallerySave.notAPageName(Integer.parseInt(key.substring(1)) + 1),
                        Base64.decode(image.base64, Base64.DEFAULT));
                return;
            }
        } catch (RuntimeException ignored) {
            // The copy is only for checking; the grab goes on without it.
        }
    }

    /** 0 failed, 1 kept, 2 looked undrawn and was not kept. */
    private void answerSnap(String run, String id, int code) {
        if (web == null || run.isEmpty() || !run.equals(runningGrab)) return;
        String callback = "window['__baiheSnap" + run + "']";
        web.evaluateJavascript(callback + "&&" + callback + "('" + id + "'," + code + ")", null);
    }

    private static int[] brightnessSamples(Bitmap bitmap) {
        int grid = 16;
        int[] out = new int[grid * grid];
        for (int row = 0; row < grid; row++) {
            for (int col = 0; col < grid; col++) {
                int px = bitmap.getPixel(col * (bitmap.getWidth() - 1) / (grid - 1), row * (bitmap.getHeight() - 1) / (grid - 1));
                out[row * grid + col] = (android.graphics.Color.red(px) * 299 + android.graphics.Color.green(px) * 587
                        + android.graphics.Color.blue(px) * 114) / 1000;
            }
        }
        return out;
    }

    @Override
    public void onLanguage(String language) {
        pageLanguage = language;
    }

    @Override
    public void onBegin(List<String> titles, int count, JSONArray chapterLinks, String next) {
        pageTitles = titles;
        pageChapters = chapterLinks;
        pageNext = next;
        if (count == 0) say("Reading pages");
    }

    @Override
    public void onDone(List<PageImage> images, int unreadable, boolean truncated) {
        String reasons = bridge.skipReasons();
        String left = bridge.leftOutNote();
        String shapeCheck = bridge.pageShapeNote();
        String repeats = bridge.seamRepeats();
        notPhotographed = (reasons.isEmpty() ? "" : ". Not photographed: " + reasons)
                + (left.isEmpty() ? "" : ". Not counted: " + left)
                + (shapeCheck.isEmpty() ? "" : ". Page shape check: " + shapeCheck)
                + (repeats.isEmpty() ? "" : ". Rows repeated across page seams: " + repeats);
        if (images.isEmpty()) {
            finishGrab(unreadable > 0
                    ? "Found " + unreadable + " pictures but the site would not let Baihe read them." + notPhotographed
                    : "No page images were found on this page.");
            return;
        }
        String url = pageUrl;
        String agent = pageAgent;
        List<String> titles = pageTitles;
        JSONArray chapterLinks = pageChapters;
        String language = pageLanguage;
        GrabBridge.PageMeta meta = bridge.meta();
        String server = prefs().getString(KEY_SERVER, "");
        String token = prefs().getString(KEY_TOKEN, "");
        uploading = true;
        boolean readOnly = quickRead;
        if (readOnly && chaptersLeft == 0) {
            int[] part = ServerAddress.partOf(titles);
            if (part != null && part[0] < part[1] && ServerAddress.nextChapterUrl(url, pageNext) != null) {
                chaptersLeft = part[1] - part[0] + 1;
                followingParts = true;
                partsContinuing = false;
            }
        }
        sender.execute(() -> {
            // Pictures the page would not hand over are downloaded here, in page order.
            List<PageImage> ready = new ArrayList<>();
            int bad = unreadable;
            boolean cut = truncated;
            long used = 0;
            long downloadDeadline = System.currentTimeMillis() + 5 * 60_000L;
            for (PageImage image : images) {
                if (cancelRequested) {
                    finishGrab("Cancelled.");
                    return;
                }
                PageImage got = image;
                // A Quick read asks the PC to download first; the phone downloads only what it could not.
                if (image.needsDownload() && !(readOnly && PcFetch.mark(java.util.Collections.singletonList(image)) != null)) {
                    got = System.currentTimeMillis() > downloadDeadline ? null
                            : ImageFetch.download(image, url, android.webkit.CookieManager.getInstance()::getCookie, agent);
                }
                if (got == null) {
                    bad++;
                } else if (!SharedImages.fitsTotal(used, got.base64.length())) {
                    cut = true;
                    break;
                } else {
                    used += got.base64.length();
                    ready.add(got);
                }
            }
            if (ready.isEmpty()) {
                finishGrab("Found " + bad + " pictures but the site would not let Baihe read them.");
                return;
            }
            BaiheClient client = new BaiheClient(server, token);
            client.runId = runId;
            activeClient = client;
            client.typesetMaxWidth = getResources().getDisplayMetrics().widthPixels;
            client.textStyle = textStyle(prefs());
            client.stats = new UploadStats();
            client.fetchUserAgent = agent;
            client.sourceLanguage = language;
            client.pageMeta = meta;
            client.coverPage = askFirstPageCover(ready);
            if (cancelRequested || isFinishing() || isDestroyed()) return;
            if (readOnly) read(client, url, ready, bad, cut);
            else upload(client, url, titles, chapterLinks, ready, bad, cut);
        });
    }

    /** A page with no comic pictures but a chapter's prose: Quick read translates it into the text reader, Grab saves it. */
    @Override
    public void onText(String text) {
        String language = NovelText.languageOf(text);
        if (language.isEmpty()) {
            finishGrab("The page's text is not Chinese, Japanese or Korean, so there is nothing to translate.");
            return;
        }
        String server = prefs().getString(KEY_SERVER, "");
        String token = prefs().getString(KEY_TOKEN, "");
        uploading = true;
        BaiheClient client = new BaiheClient(server, token);
        client.pageMeta = bridge.meta();
        // Cancel cuts the request in flight; without this it waited out a translation the PC was still running.
        activeClient = client;
        if (!quickRead) {
            String url = pageUrl;
            List<String> titles = pageTitles;
            JSONArray chapterLinks = pageChapters;
            sender.execute(() -> saveNovel(client, url, titles, chapterLinks, text));
            return;
        }
        String nextPage = ServerAddress.nextChapterUrl(pageUrl, pageNext);
        sender.execute(() -> readNovel(client, text, language, nextPage));
    }

    /** Grab on a text chapter: its raw text is saved into a novel title, where the PC's novel tools translate it. */
    private void saveNovel(BaiheClient client, String url, List<String> titles, JSONArray chapterLinks, String text) {
        long translate = 0;
        int translateCount = 0;
        String translateName = "";
        try {
            say("Saving the chapter");
            JSONObject title = client.resolveTitle(url, titles, chapterLinks, "novel");
            // The page's own heading (last of the candidates) names the chapter; the first is the browser tab title.
            String heading = client.pageMeta.chapterHeading(titles.isEmpty() ? "" : titles.get(titles.size() - 1));
            JSONObject answer = client.saveNovelChapter(title.getLong("drama_id"), url, heading, text);
            String where = title.optString("title", "Baihe");
            boolean added = answer.optBoolean("saved", false);
            long dramaId = title.getLong("drama_id");
            if (dramaId != novelAddedTo) {
                novelAddedTo = dramaId;
                novelAdded = 0;
            }
            if (added) novelAdded++;
            if (!cancelRequested) GrabStore.markDone(prefs(), url);
            finishGrab((added ? "Saved the chapter to " : "Already saved in ") + where, true);
            // Translating waits for the last chapter of this run, and a run that saved nothing new asks for nothing.
            if (!cancelRequested && chaptersLeft == 0 && !loadingNext && novelAdded > 0) {
                translate = dramaId;
                translateCount = novelAdded;
                translateName = where;
                novelAdded = 0;
            }
        } catch (BaiheClient.BridgeException e) {
            endSend(cancelRequested ? "Cancelled." : e.getMessage(), false, GrabQueue.refusesTheRest(e.status), GrabQueue.noConnection(e.status));
        } catch (Exception e) {
            finishGrab("Could not save the chapter.");
        }
        // Outside the try: a failure here must not run finishGrab a second time.
        if (translate > 0) translateOnPc(client, translate, translateCount, translateName);
    }

    /** Asks the PC to translate the novel just saved to (or the chapters this phone added to it), then follows it.
     * A refusal (no spending limit set, an app too old) is shown and not retried; a 409 (another step already
     * waiting, a full queue, or nothing new) is left unsaid. */
    private void translateOnPc(BaiheClient client, long dramaId, int newChapters, String name) {
        try {
            client.titleTranslate(dramaId, newChapters);
        } catch (BaiheClient.BridgeException e) {
            if (e.status != 409) say(e.getMessage(), GrabUi.Kind.INFO);
            return;
        }
        watchTranslating(dramaId, name);
    }

    private void readNovel(BaiheClient client, String text, String language, String nextPage) {
        List<String> parts = NovelText.split(text, NovelText.PART_CHARS);
        NovelReadSession.begin(parts.size());
        // The page is opened and read the way Quick read always starts, once it has loaded.
        // A chapter run or the queue owns the page; loading under it would cut that run short.
        if (nextPage != null) NovelReadSession.setNext(() -> runOnUiThread(() -> {
            if (loadingNext || chaptersLeft > 0 || queueRunning) {
                say("Stop the chapter run first.");
                return;
            }
            quickAfterLoad = true;
            web.loadUrl(nextPage);
        }));
        NovelReadSession.onCancel(this::cancelGrab);
        runOnUiThread(() -> startActivity(new Intent(this, NovelReadActivity.class)));
        // Two parts at a time, shown in order: the next part is usually ready by the time the last is read.
        ExecutorService pool = Executors.newFixedThreadPool(2);
        List<java.util.concurrent.Future<String>> results = new ArrayList<>();
        for (String part : parts) results.add(pool.submit(() -> client.translateText(part, language, "en")));
        int done = 0;
        String stoppedBy = "";
        try {
            for (int i = 0; i < results.size(); i++) {
                if (cancelRequested || NovelReadSession.isStopped()) break;
                try {
                    NovelReadSession.add(results.get(i).get());
                    done++;
                } catch (java.util.concurrent.ExecutionException e) {
                    // An aborted request is the person's Cancel, not a part that failed.
                    if (cancelRequested || NovelReadSession.isStopped()) break;
                    Throwable cause = e.getCause();
                    String why = cause instanceof BaiheClient.BridgeException ? cause.getMessage() : "the part could not be translated";
                    NovelReadSession.add("(Part " + (i + 1) + " was not translated: " + why + ")");
                    // A token the server refused, or a spent limit, would refuse every later part too.
                    if (cause instanceof BaiheClient.BridgeException) {
                        int status = ((BaiheClient.BridgeException) cause).status;
                        if (GrabQueue.refusesTheRest(status)) {
                            stoppedBy = why;
                            break;
                        }
                    }
                }
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        } finally {
            pool.shutdownNow();
        }
        boolean cancelled = cancelRequested || NovelReadSession.isStopped();
        String closing = (cancelled ? "Cancelled. " : stoppedBy.isEmpty() ? "" : stoppedBy + " ")
                + "Translated " + done + " of " + parts.size() + " parts"
                + (!cancelled && stoppedBy.isEmpty() && done < parts.size() ? "; the ones that failed are marked." : ".");
        NovelReadSession.finish(closing);
        finishGrab(closing, !cancelled && stoppedBy.isEmpty() && done == parts.size());
    }

    /**
     * Quick read: send the pages without saving. Two batches are in flight at once so the PC is
     * not idle while the next one uploads, but pages are shown in page order: a later batch's
     * pages wait until the earlier ones are done. The reader opens on the first finished page and
     * the rest are added as the server streams them.
     */
    private void read(BaiheClient client, String url, List<PageImage> images, int unreadable, boolean truncated) {
        boolean continuing = partsContinuing;
        boolean moreParts = followingParts && chaptersLeft > 1;
        if (!continuing) {
            QuickReadSession.begin();
            QuickReadSession.setTitle(runName);
        }
        QuickReadSession.onCancel(this::cancelGrab);
        long readStarted = System.currentTimeMillis();
        java.util.concurrent.ExecutorService pool = Executors.newFixedThreadPool(QUICK_READ_STREAMS);
        java.util.concurrent.ExecutorService originals = Executors.newSingleThreadExecutor();
        // A new read clears the folder and reuses page names, so a queued download from this one must not write into it.
        final int readNumber = continuing ? readCounter.get() : readCounter.incrementAndGet();
        try {
            // A typeset answer is large, so the batch stays small however many the server allows.
            JSONObject health = client.health();
            client.stitch = health.optBoolean("stitch_slices", false);
            int max = Math.min(client.stitch ? QUICK_READ_STITCH_BATCH : QUICK_READ_BATCH,
                    health.optInt("max_images_per_request", 12));
            if (!continuing) QuickReadActivity.clear(this);
            // Clear non-pages stay home: on a slow link each one costs real time to upload.
            List<PageImage> pages = PageFilter.pagesOnly(images);
            List<List<PageImage>> batches = Batches.plan(pages, max, 1);
            int n = batches.size();
            QuickReadSession.addTotal(pages.size());
            Object lock = new Object();
            // A page's report text, found again by the very array that shows it.
            java.util.Map<byte[], String> metaOf = new java.util.IdentityHashMap<>();
            // The picture as the phone sent it, kept beside the redraw so a tap can show the original art.
            java.util.Map<byte[], byte[]> originalOf = new java.util.IdentityHashMap<>();
            // A redraw whose picture only the PC downloaded: the phone fetches the art itself, after the page shows.
            java.util.Map<byte[], List<PageImage>> addressOf = new java.util.IdentityHashMap<>();
            List<List<byte[]>> held = new ArrayList<>();
            boolean[] finished = new boolean[n];
            for (int i = 0; i < n; i++) held.add(new ArrayList<>());
            int[] frontier = {0};
            int[] shown = {continuing ? QuickReadSession.snapshot().size() : 0};
            int shownBefore = shown[0];
            long[] firstPageAt = {0};
            boolean[] opened = {continuing};
            String[] firstError = {""};
            // Every page the PC failed, by its number in this read, so the summary names each one.
            java.util.SortedMap<Integer, String> failedPages = new java.util.TreeMap<>();
            // For the closing line's page account: pictures the PC left out, and slices it joined into a chunk.
            int[] leftOutByPc = new int[1];
            // The PC's own answer for a batch was lost, so the page count cannot be balanced honestly.
            boolean[] accountUnsure = new boolean[1];
            int[] joinedSlices = new int[1];
            boolean[] errorIsFailedPage = {false};
            // Set only when the PC stopped the run or a batch failed: those leave pages unattempted, unlike a page the PC left out.
            boolean[] runBroke = {false};
            java.util.Map<String, Integer> pageNumber = new java.util.HashMap<>();
            for (int i = 0; i < pages.size(); i++) pageNumber.put(pages.get(i).key, i + 1);
            boolean[] refused = {false};
            // Cleared when the PC turns out not to download pictures (an older Baihe): bytes go up instead.
            // Older Baihe versions omit the flag, so they never get addresses to fetch.
            boolean[] pcFetch = {health.optBoolean("picture_addresses", false)};
            java.util.concurrent.atomic.AtomicInteger refusedByAddress = new java.util.concurrent.atomic.AtomicInteger();

            // Pages that finished but wait for an earlier batch count as ready, so the counter moves
            // with the PC and not only with the order the reader shows them in.
            java.util.function.Supplier<String> readyLine = () -> {
                int waiting = 0;
                for (List<byte[]> batchHeld : held) waiting += batchHeld.size();
                String line = "Redrawing " + pages.size() + " pictures: " + (shown[0] + waiting) + " ready";
                return waiting > 0 ? line + ", showing " + shown[0] : line;
            };

            // Called with `lock` held: writes a page and, the first time, opens the reader.
            java.util.function.Consumer<byte[]> show = jpeg -> {
                String name = String.format(java.util.Locale.ROOT, "page-%03d.jpg", shown[0]);
                try (java.io.FileOutputStream out = new java.io.FileOutputStream(
                        new java.io.File(QuickReadActivity.quickReadDir(this), name))) {
                    out.write(jpeg);
                } catch (IOException e) {
                    return;
                }
                String meta = metaOf.remove(jpeg);
                if (meta != null) QuickReadActivity.writeReportText(this, name, meta);
                byte[] originalArt = originalOf.remove(jpeg);
                if (originalArt != null) QuickReadActivity.writeOriginal(this, name, originalArt);
                List<PageImage> wanted = addressOf.remove(jpeg);
                if (wanted != null) fetchOriginal(originals, wanted, url, name, readNumber);
                shown[0]++;
                QuickReadSession.add(name);
                say(QuickReadSession.isDetached() ? backgroundLine(shown[0]) : readyLine.get());
                if (!opened[0]) {
                    opened[0] = true;
                    firstPageAt[0] = System.currentTimeMillis();
                    Intent open = new Intent(this, QuickReadActivity.class);
                    runOnUiThread(() -> startActivity(open));
                }
            };

            // The PC reads a batch's pictures in parallel and answers as each finishes; the reader gets them in sent order.
            List<BatchOrder<Runnable>> orders = new ArrayList<>();
            for (int i = 0; i < n; i++) {
                List<String> sentKeys = new ArrayList<>();
                for (PageImage sent : batches.get(i)) sentKeys.add(sent.key);
                orders.add(new BatchOrder<>(sentKeys));
            }
            List<java.util.concurrent.Future<?>> running = new ArrayList<>();
            for (int i = 0; i < n; i++) {
                final int index = i;
                running.add(pool.submit(() -> {
                    if (refused[0] || cancelRequested || QuickReadSession.isAbandoned()) {
                        synchronized (lock) {
                            finished[index] = true;
                            advance(frontier, finished, held, show);
                        }
                        return;
                    }
                    say(QuickReadSession.isDetached() ? backgroundLine(shown[0]) : readyLine.get());
                    try {
                        BaiheClient.PageListener onPage = page -> {
                            JSONObject wrapped;
                            try {
                                wrapped = new JSONObject().put("pages", new JSONArray().put(page));
                            } catch (org.json.JSONException e) {
                                return;
                            }
                            List<byte[]> jpegs = QuickRead.typesetPages(wrapped);
                            String meta = PageReport.meta(page, QuickRead.sourceUrl(batches.get(index), page.optString("key", "")),
                                    url, runName);
                            boolean redrawn = !jpegs.isEmpty();
                            // A chunk's redraw covers every slice the server joined, so its art is stacked from all of
                            // them; done before the lock, since stacking decodes and re-encodes pictures.
                            byte[] originalArt = redrawn
                                    ? QuickRead.originalOfChunk(batches.get(index), page.optString("key", ""), mergedKeys(page)) : null;
                            synchronized (lock) {
                                if (jpegs.isEmpty()) {
                                    if (firstError[0].isEmpty()) firstError[0] = QuickRead.firstWarning(wrapped);
                                    byte[] original = QuickRead.original(batches.get(index), page.optString("key", ""));
                                    if (original == null) {
                                        // Nothing to show for this page: say so, never leave the hole silent.
                                        if (firstError[0].isEmpty()) firstError[0] = "A page came back without a picture.";
                                        for (Runnable ready : orders.get(index).arrive(page.optString("key", ""), mergedKeys(page), null)) ready.run();
                                        return;
                                    }
                                    jpegs = java.util.Collections.singletonList(original);
                                }
                                List<PageImage> byAddress = redrawn && originalArt == null
                                        ? QuickRead.addressSlices(batches.get(index), page.optString("key", ""), mergedKeys(page)) : null;
                                final List<byte[]> placing = jpegs;
                                final byte[] placedArt = originalArt;
                                final List<PageImage> placedAddress = byAddress;
                                Runnable place = () -> {
                                    for (byte[] jpeg : placing) {
                                        metaOf.put(jpeg, meta);
                                        if (placedArt != null) originalOf.put(jpeg, placedArt);
                                        if (placedAddress != null) addressOf.put(jpeg, placedAddress);
                                        if (index == frontier[0]) show.accept(jpeg);
                                        else held.get(index).add(jpeg);
                                    }
                                    if (index != frontier[0] && !QuickReadSession.isDetached()) say(readyLine.get());
                                };
                                for (Runnable ready : orders.get(index).arrive(page.optString("key", ""), mergedKeys(page), place)) ready.run();
                            }
                        };
                        // A batch that lost the PC for longer than the stream's own retries is asked again,
                        // for the pages not yet delivered only, so nothing is dropped or shown twice.
                        java.util.Set<String> got = new java.util.HashSet<>();
                        BaiheClient.PageListener counted = page -> {
                            got.add(page.optString("key", ""));
                            // A joined chunk answers for its slices, so a resend must not ask for them again.
                            got.addAll(mergedKeys(page));
                            synchronized (lock) {
                                joinedSlices[0] += mergedKeys(page).size();
                            }
                            onPage.onPage(page);
                        };
                        List<PageImage> todo = batches.get(index);
                        JSONObject done;
                        int attempt = 0;
                        while (true) {
                            boolean fetchedBefore = pcFetch[0];
                            try {
                                done = sendBatch(client, url, todo, counted, pcFetch, refusedByAddress);
                                // Pages the PC never streams back (failed, repeats) make a retry look like an
                                // older Baihe; that guess is only trusted on the first ask.
                                if (attempt > 0) pcFetch[0] = fetchedBefore;
                                break;
                            } catch (BaiheClient.BridgeException e) {
                                boolean stopped = cancelRequested || refused[0] || QuickReadSession.isAbandoned();
                                if (attempt >= BATCH_RETRY_WAITS_MS.length || stopped || !BaiheClient.worthRetrying(e)) throw e;
                                todo = BaiheClient.notDelivered(batches.get(index), got);
                                if (todo.isEmpty()) {
                                    done = new JSONObject();
                                    accountUnsure[0] = true;
                                    break;
                                }
                                try {
                                    // In short slices so Cancel is not held up by a long wait.
                                    long until = System.currentTimeMillis() + BATCH_RETRY_WAITS_MS[attempt++];
                                    while (System.currentTimeMillis() < until && !cancelRequested && !QuickReadSession.isAbandoned()) {
                                        Thread.sleep(500);
                                    }
                                } catch (InterruptedException interrupted) {
                                    Thread.currentThread().interrupt();
                                    throw e;
                                }
                                if (cancelRequested || QuickReadSession.isAbandoned()) throw e;
                            }
                        }
                        synchronized (lock) {
                            JSONArray failed = done.optJSONArray("failed");
                            // Dropped on the PC (from Jobs, or by a newer read): say so instead of a bare page count.
                            if (firstError[0].isEmpty() && !cancelRequested && done.optString("stopped").startsWith("Stopped on the PC")) {
                                firstError[0] = done.optString("stopped");
                                runBroke[0] = true;
                            }
                            for (int f = 0; failed != null && f < failed.length(); f++) {
                                JSONObject entry = failed.optJSONObject(f);
                                Integer number = entry == null ? null : pageNumber.get(entry.optString("key", ""));
                                if (number != null) failedPages.put(number, entry.optString("error", ""));
                            }
                            if (firstError[0].isEmpty() && failed != null && failed.length() > 0) {
                                firstError[0] = failed.optJSONObject(0) == null ? "" : failed.optJSONObject(0).optString("error", "");
                                errorIsFailedPage[0] = !failedPages.isEmpty();
                            }
                            JSONArray skipped = done.optJSONArray("skipped");
                            if (skipped != null) leftOutByPc[0] += skipped.length();
                            for (int k = 0; skipped != null && k < skipped.length(); k++) {
                                JSONObject left = skipped.optJSONObject(k);
                                if (left != null) saveNotAPage(runningGrab, pages, left.optString("key", ""), left.optString("reason", ""));
                            }
                            if (firstError[0].isEmpty() && skipped != null && skipped.length() > 0) {
                                JSONObject firstLeftOut = skipped.optJSONObject(0);
                                Integer leftOutNumber = firstLeftOut == null ? null : pageNumber.get(firstLeftOut.optString("key", ""));
                                firstError[0] = skipped.length() + " pictures were not pages ("
                                        + (leftOutNumber == null ? "" : "picture " + leftOutNumber + ": ")
                                        + (firstLeftOut == null ? "" : firstLeftOut.optString("reason", "")) + ")";
                            }
                        }
                    } catch (BaiheClient.BridgeException e) {
                        synchronized (lock) {
                            if (firstError[0].isEmpty()) firstError[0] = e.getMessage();
                            runBroke[0] = true;
                            // A token the server refused, or a spent limit, would refuse every later batch too.
                            if (GrabQueue.refusesTheRest(e.status)) refused[0] = true;
                        }
                    }
                    synchronized (lock) {
                        for (Runnable ready : orders.get(index).flush()) ready.run();
                        finished[index] = true;
                        advance(frontier, finished, held, show);
                    }
                }));
            }
            for (java.util.concurrent.Future<?> f : running) {
                try {
                    f.get();
                } catch (InterruptedException | java.util.concurrent.ExecutionException e) {
                    // A batch that threw is counted as nothing shown; the others carry on.
                }
            }
            int thisPart = shown[0] - shownBefore;
            // A run that ended on an error leaves batches the PC is still queueing; they would hold
            // up the next Quick read, so the pages it has not started are dropped.
            if (!cancelRequested && !firstError[0].isEmpty() && thisPart < pages.size() && runId != null) {
                String stale = runId;
                new Thread(() -> {
                    try {
                        client.cancelRun(stale);
                    } catch (BaiheClient.BridgeException ignored) {
                        // The PC is unreachable or already done; nothing more to stop.
                    }
                }, "grab-cancel").start();
            }
            // A part of a split chapter hands over to the next one with the reader still open.
            boolean carryOn = moreParts && !cancelRequested && !QuickReadSession.isAbandoned() && thisPart > 0;
            partsContinuing = carryOn;
            long ended = System.currentTimeMillis();
            String timing = firstPageAt[0] == 0 ? "" : String.format(java.util.Locale.ROOT,
                    " (found %d s, first page %d s, all %d s)", (readStarted - grabStartedAt) / 1000,
                    (firstPageAt[0] - readStarted) / 1000, (ended - readStarted) / 1000);
            String link = client.stats == null ? "" : client.stats.describe();
            String loaded = PictureRequestCount.describe();
            if (!loaded.isEmpty()) link = link.isEmpty() ? loaded : link + "; " + loaded;
            if (!link.isEmpty()) timing = timing.isEmpty() ? " (" + link + ")" : timing.substring(0, timing.length() - 1) + "; " + link + ")";
            String lost = cancelRequested ? "" : QuickRead.incomplete(thisPart, pages.size() + unreadable,
                    bridge.missingPages(), unreadable, bridge.missingReasons());
            // A stopped, refused or partly sent run leaves unstarted pages that would read as unaccounted for.
            boolean balanced = QuickRead.accountAddsUp(cancelRequested || QuickReadSession.isAbandoned(), truncated,
                    accountUnsure[0], refused[0], runBroke[0]);
            String account = !balanced ? "" : QuickRead.pageAccount(pages.size() + unreadable, leftOutByPc[0], thisPart,
                    joinedSlices[0], bridge.missingPages().size() + unreadable, failedPages.size());
            String message = cancelRequested && thisPart == 0 ? "Cancelled."
                    : (cancelRequested ? "Cancelled. " : lost.isEmpty() ? "" : lost + " ")
                    + QuickRead.summary(thisPart, pages.size() + unreadable,
                            QuickRead.withFailedPages(errorIsFailedPage[0] ? "" : firstError[0], failedPages))
                    + (account.isEmpty() ? "" : ". " + account) + arrivedOutOfOrder(orders) + (truncated ? ". Some pages were left out." : "") + notPhotographed + freshNote + timing;
            freshNote = "";
            boolean awayFromReader = QuickReadSession.isDetached() || !BaiheApp.inFront();
            if (!carryOn) QuickReadSession.finish(message);
            if (!carryOn) QuickReadSession.onCancel(null);
            if (!carryOn && !cancelRequested && firstError[0].isEmpty() && lost.isEmpty() && awayFromReader && !QuickReadSession.isAbandoned()) {
                GrabKeepAlive.notifyReady(getApplicationContext(), runName);
            }
            // A refusal (a spent limit, a bad token) would refuse the next chapter too, so none is offered.
            String ahead = carryOn || cancelRequested || refused[0] || thisPart == 0 || queueRunning
                    || !prefs().getBoolean(KEY_READ_AHEAD, true) ? null : ServerAddress.nextChapterUrl(url, pageNext);
            finishGrab(message, carryOn);
            // After finishGrab, so a reader already at the end finds this grab over when it asks.
            if (ahead != null) QuickReadSession.offerNext(() -> runOnUiThread(() -> readAhead(ahead)));
        } catch (BaiheClient.BridgeException e) {
            QuickReadSession.onCancel(null);
            QuickReadSession.finish(e.getMessage());
            finishGrab(e.getMessage());
        } catch (Exception e) {
            QuickReadSession.onCancel(null);
            QuickReadSession.finish("Could not read the pages.");
            finishGrab("Could not read the pages.");
        } finally {
            pool.shutdown();
            originals.shutdown();
        }
    }

    /**
     * Downloads the site's picture for a page whose redraw is already showing, so a tap can flip to the
     * art. The page file is checked again before writing: a new read reuses the names.
     */
    private void fetchOriginal(java.util.concurrent.ExecutorService originals, List<PageImage> wanted, String pageUrl,
                               String name, int readNumber) {
        String agent = pageAgent;
        android.content.Context app = getApplicationContext();
        originals.execute(() -> {
            List<byte[]> pictures = new ArrayList<>();
            for (PageImage slice : wanted) {
                if (QuickReadSession.isAbandoned() || readCounter.get() != readNumber) return;
                // A slice sent as bytes needs no download.
                PageImage got = slice.base64.isEmpty()
                        ? ImageFetch.download(slice, pageUrl, android.webkit.CookieManager.getInstance()::getCookie, agent) : slice;
                if (got == null) return;
                try {
                    pictures.add(android.util.Base64.decode(got.base64, android.util.Base64.DEFAULT));
                } catch (IllegalArgumentException notBase64) {
                    return;
                }
            }
            byte[] art = QuickRead.stack(pictures);
            if (art == null || QuickReadSession.isAbandoned() || readCounter.get() != readNumber) return;
            QuickReadActivity.writeOriginal(app, name, art);
        });
    }

    /**
     * Fetches the chapter after the one being read, into the open reader. It goes through the
     * same hand-over as the parts of a split chapter, so the server's limits apply as they do
     * to any Quick read.
     */
    private void readAhead(String next) {
        if (grabbing || loadingNext || queueRunning || chaptersLeft > 0 || QuickReadSession.isAbandoned()) return;
        chaptersLeft = 1;
        followingParts = true;
        partsContinuing = true;
        QuickReadSession.onCancel(this::cancelGrab);
        QuickReadSession.resume();
        loadingNext = true;
        int load = ++aheadLoads;
        web.loadUrl(next);
        web.postDelayed(() -> {
            // A page that never finishes loading would leave the reader waiting for good.
            if (loadingNext && !grabbing && load == aheadLoads) cancelGrab();
        }, QUEUE_PAGE_LOAD_MS);
    }

    // Tells one read-ahead page load from a later one when its timeout fires. Main thread only.
    private int aheadLoads;
    /** Waits before asking again for a batch the PC could not be reached for. */
    private static final long[] BATCH_RETRY_WAITS_MS = {5_000, 20_000, 45_000};
    /** Batches in a row the PC fetched by address and refused as no pages before it stops fetching. */
    private static final int PLACEHOLDER_REFUSALS = 2;

    /**
     * One request of a Quick read. The PC is asked to download the pictures first; any it could
     * not get (and a whole batch, when the PC is too old to know the field) go up as bytes.
     */
    private JSONObject sendBatch(BaiheClient client, String pageUrl, List<PageImage> batch,
                                 BaiheClient.PageListener onPage, boolean[] pcFetch,
                                 java.util.concurrent.atomic.AtomicInteger refusedByAddress) throws BaiheClient.BridgeException {
        if (pcFetch[0]) {
            List<PageImage> asked = PcFetch.mark(batch);
            if (asked != null) {
                boolean byAddress = true;
                try {
                    int[] delivered = {0};
                    JSONObject done = client.streamPages(pageUrl, asked, page -> {
                        delivered[0]++;
                        onPage.onPage(page);
                    });
                    refusedByAddress.set(0);
                    // An older Baihe ignores fetch_url and finds an empty picture: nothing comes back and no
                    // "unfetched" list either. That is told apart from a stop by the user.
                    boolean stopped = cancelRequested || QuickReadSession.isAbandoned();
                    if (delivered[0] == 0 && !done.has("unfetched") && !stopped) {
                        pcFetch[0] = false;
                        return sendBytes(client, pageUrl, batch, onPage);
                    }
                    List<PageImage> again = PcFetch.unfetched(batch, done.optJSONArray("unfetched"));
                    if (again.isEmpty()) return done;
                    List<PageImage> bytes = withBytes(again, pageUrl);
                    if (bytes.isEmpty()) return done;
                    byAddress = false;
                    return client.streamPages(pageUrl, ImageShrink.forUpload(bytes, ImageShrink.onWifi(this)), onPage);
                } catch (BaiheClient.BridgeException e) {
                    if (e.status != 400 && e.status != 422) throw e;
                    if (!BaiheClient.NO_PAGES_CODE.equals(e.code)) {
                        pcFetch[0] = false;   // an older Baihe that cannot fetch by address
                    } else if (byAddress && refusedByAddress.incrementAndGet() >= PLACEHOLDER_REFUSALS) {
                        // One batch of banners is normal; batch after batch of "no pages" from the PC's
                        // own downloads means the site hands it stand-ins, so later batches go up as bytes.
                        pcFetch[0] = false;
                    }
                }
            }
        }
        return sendBytes(client, pageUrl, batch, onPage);
    }

    private JSONObject sendBytes(BaiheClient client, String pageUrl, List<PageImage> batch,
                                 BaiheClient.PageListener onPage) throws BaiheClient.BridgeException {
        List<PageImage> bytes = withBytes(batch, pageUrl);
        if (bytes.isEmpty()) throw new BaiheClient.BridgeException(0, "The site would not let Baihe read those pictures.");
        return client.streamPages(pageUrl, ImageShrink.forUpload(bytes, ImageShrink.onWifi(this)), onPage);
    }

    /** The pictures with their bytes, downloading on the phone those that have only an address; unreadable ones are left out. */
    private List<PageImage> withBytes(List<PageImage> batch, String pageUrl) {
        List<PageImage> out = new ArrayList<>(batch.size());
        for (PageImage image : batch) {
            PageImage got = image.base64.isEmpty()
                    ? ImageFetch.download(image, pageUrl, android.webkit.CookieManager.getInstance()::getCookie, pageAgent)
                    : image;
            if (got != null) out.add(got);
        }
        return out;
    }

    private static List<String> mergedKeys(JSONObject page) {
        List<String> keys = new ArrayList<>();
        JSONArray merged = page.optJSONArray("merged_keys");
        for (int i = 0; merged != null && i < merged.length(); i++) keys.add(merged.optString(i, ""));
        return keys;
    }

    private static String arrivedOutOfOrder(List<BatchOrder<Runnable>> orders) {
        int total = 0;
        for (BatchOrder<Runnable> order : orders) total += order.outOfOrder();
        return total == 0 ? "" : ". Pages came back from the PC out of order " + total + " times (shown in page order)";
    }

    /** With the read lock held: shows what earlier batches held back, moving on past each finished batch. */
    private static void advance(int[] frontier, boolean[] finished, List<List<byte[]>> held,
                                java.util.function.Consumer<byte[]> show) {
        while (frontier[0] < finished.length) {
            List<byte[]> waiting = held.get(frontier[0]);
            for (byte[] jpeg : waiting) show.accept(jpeg);
            waiting.clear();
            if (!finished[frontier[0]]) break;
            frontier[0]++;
        }
    }

    /**
     * Follows the PC's translating of the title just saved to on the status line, until it settles. A
     * new grab or a newer watch ends this one, so its lines never overwrite a grab's own.
     */
    private void watchTranslating(long dramaId, String name) {
        long mine = ++progressWatch;
        String server = prefs().getString(KEY_SERVER, "");
        String token = prefs().getString(KEY_TOKEN, "");
        new Thread(() -> {
            long end = System.currentTimeMillis() + TitleProgress.GIVE_UP_MS;
            int quiet = 0;
            String lastLine = null;
            while (System.currentTimeMillis() < end) {
                try {
                    Thread.sleep(TitleProgress.POLL_MS);
                } catch (InterruptedException e) {
                    return;
                }
                if (!ownsStatusLine(mine)) return;
                try {
                    JSONObject now = new BaiheClient(server, token).titleProgress(dramaId);
                    String state = now.optString("state", "idle");
                    String line = TitleProgress.line(state, now.optString("step", ""), name,
                            now.isNull("reason") ? "" : now.optString("reason", ""));
                    // The run was queued a moment ago; a few idle answers in a row mean it is gone.
                    if (line == null) {
                        if (++quiet < 3) continue;
                        // A run cleared from the PC's queue leaves nothing to report, so its busy line goes.
                        if (lastLine != null && ownsStatusLine(mine)) say("", GrabUi.Kind.INFO);
                        return;
                    }
                    quiet = 0;
                    if (!line.equals(lastLine)) {
                        lastLine = line;
                        say(line, TitleProgress.settled(state) ? ("done".equals(state) ? GrabUi.Kind.OK : GrabUi.Kind.INFO) : GrabUi.Kind.BUSY);
                    }
                    if (TitleProgress.settled(state)) return;
                } catch (BaiheClient.BridgeException | RuntimeException e) {
                    // The status is only a convenience; a refused or unreachable server ends it quietly.
                    break;
                }
            }
            // Any line still showing is a waiting or running one, whose spinner would otherwise turn for good.
            if (lastLine != null && ownsStatusLine(mine)) say(TitleProgress.leftToPc(name), GrabUi.Kind.INFO);
        }, "grab-progress").start();
    }

    /** False once a grab, the queue or a newer watch has the status line, so this watch must not write to it. */
    private boolean ownsStatusLine(long watch) {
        return watch == progressWatch && !grabbing && !loadingNext && !queueRunning && !isDestroyed();
    }

    private void upload(BaiheClient client, String url, List<String> titles, JSONArray chapterLinks,
                        List<PageImage> images, int unreadable, boolean truncated) {
        try {
            int max = client.health().optInt("max_images_per_request", 12);
            JSONObject title = client.resolveTitle(url, titles, chapterLinks);
            long dramaId = title.getLong("drama_id");
            List<List<PageImage>> batches = Batches.plan(images, max);
            int stored = 0;
            int failed = 0;
            int noEnglish = 0;
            String firstError = "";
            String englishProblem = "";
            boolean refused = false;
            boolean pcGone = false;
            for (int i = 0; i < batches.size() && !cancelRequested; i++) {
                say("Sending " + (i + 1) + " of " + batches.size());
                try {
                    JSONObject answer = client.sendPages(dramaId, url, batches.get(i));
                    stored += answer.optInt("stored", 0) + answer.optInt("already_stored", 0);
                    failed += answer.optJSONArray("failed") == null ? 0 : answer.optJSONArray("failed").length();
                    noEnglish += BaiheClient.pagesWithoutEnglish(answer);
                    if (englishProblem.isEmpty()) englishProblem = BaiheClient.englishProblem(answer);
                } catch (BaiheClient.BridgeException e) {
                    // Cancel cuts the batch in flight; that is the person's stop, not a failed send.
                    if (cancelRequested) break;
                    failed += batches.get(i).size();
                    if (firstError.isEmpty()) firstError = e.getMessage();
                    if (GrabQueue.refusesTheRest(e.status)) {
                        refused = true;
                        break;
                    }
                    if (fromQueue && GrabQueue.noConnection(e.status) && !answers(client)) {
                        pcGone = true;
                        break;
                    }
                }
            }
            failed += unreadable;
            StringBuilder out = new StringBuilder((cancelRequested ? "Cancelled. " : "") + "Sent " + stored + " pages to " + title.optString("title", "Baihe"));
            if (failed > 0 || truncated) out.append(". Not sent: ").append(failed + (truncated ? " or more" : ""));
            if (noEnglish > 0) {
                out.append(". ").append(noEnglish).append(noEnglish == 1 ? " page" : " pages").append(" saved without English");
                if (!englishProblem.isEmpty()) out.append(" (").append(englishProblem).append(")");
            }
            if (!firstError.isEmpty()) out.append(". ").append(firstError);
            if (stored > 0 && failed == 0 && noEnglish == 0 && !truncated && !cancelRequested) {
                GrabStore.markDone(prefs(), url);
            }
            // A chapter where every page was refused must not send the chain on to the next.
            endSend(out.toString(), stored > 0, refused, pcGone);
        } catch (BaiheClient.BridgeException e) {
            endSend(e.getMessage(), false, GrabQueue.refusesTheRest(e.status), GrabQueue.noConnection(e.status));
        } catch (Exception e) {
            finishGrab("Could not send the pages.");
        }
    }

    /** Tells a PC that is gone from one that is only slow with a batch. */
    private static boolean answers(BaiheClient client) {
        try {
            client.health();
            return true;
        } catch (BaiheClient.BridgeException e) {
            return !GrabQueue.noConnection(e.status);
        }
    }

    private boolean offline() {
        try {
            return getSystemService(android.net.ConnectivityManager.class).getActiveNetwork() == null;
        } catch (RuntimeException e) {
            return false;
        }
    }

    private void endSend(String message, boolean sent, boolean refused, boolean pcGone) {
        boolean moreDue = chaptersLeft > 1 || (queueRunning && !GrabStore.queue(prefs()).isEmpty());
        GrabQueue.AfterSend end = GrabQueue.afterSend(message, sent, refused, queueRunning, moreDue);
        queueRunning = end.queueRunning;
        finishGrab(end.message, end.goOn && !pcGone, pcGone);
    }
}
