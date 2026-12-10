package app.baihe.shell;

import android.content.Context;
import android.content.SharedPreferences;
import android.webkit.JavascriptInterface;

/** The phone app's own switches; Baihe's Settings page reads and sets them through {@link Bridge}. */
final class ShellSettings {
    static final String ALERTS = "alerts_on";
    static final String CLIPBOARD = "clipboard_offer_on";
    static final String PIP = "pip_on";
    static final String DIAG = "pip_diag_on";
    static final String DEV_FIELDS = "dev_fields_on";

    private ShellSettings() {}

    static SharedPreferences prefs(Context context) {
        return context.getSharedPreferences("baihe", Context.MODE_PRIVATE);
    }

    /** The switches start on, so a person who never opens Settings still gets what the app is for; the diagnostics and developer fields start off. */
    static boolean isOn(Context context, String name) {
        return prefs(context).getBoolean(name, !DIAG.equals(name) && !DEV_FIELDS.equals(name));
    }

    static boolean known(String name) {
        return ALERTS.equals(name) || CLIPBOARD.equals(name) || PIP.equals(name) || DIAG.equals(name) || DEV_FIELDS.equals(name);
    }

    /** What the app does when a Baihe page asks. */
    interface Host {
        void alertsSwitchedOn();

        /** A Live session's picture is on screen (true) or gone (false). */
        void liveWatching(boolean watching);

        /** Shrinks the app to a small floating window now. */
        void popOut();

        /** Baihe is showing a dark (true) or light (false) look, whatever the phone's own setting. */
        void themeChanged(String look);

        /** Looks for a newer app build now and says what it found. */
        void checkForUpdates();

        /** Opens the Baihe address dialog, filled in with the current one. */
        void changeAddress();

        /** Hides (true) or shows the Studio | Grab strip, for a reader that wants the whole screen. */
        void setBarsHidden(boolean hidden);

        /** The Watch page's player changed (MediaState's JSON), for the lock-screen controls. */
        void mediaState(String json);

        /** Loads a site's list page out of sight and answers the page with its cards, under the page's own id. */
        void fetchList(String id, String url);

        /** Loads a series page out of sight and answers the page with its details and chapters. */
        void fetchSeries(String id, String url);

        /** Loads a chapter out of sight and answers the page with how many pages it has; the pictures stay in the app. */
        void fetchChapter(String id, String url);

        /** Lists the cover addresses of an Online list so the page can show them from this phone (`/phone-page/<id>/<n>`). */
        void registerCovers(String id, String referer, java.util.List<String> urls);
    }

    /** What Baihe's own pages can call as `BaiheShell`; only Baihe's address ever loads in the WebView. */
    static final class Bridge {
        private final Context context;
        private final Host host;

        Bridge(Context context, Host host) {
            this.context = context;
            this.host = host;
        }

        @JavascriptInterface
        public boolean get(String name) {
            return known(name) && isOn(context, name);
        }

        private volatile boolean liveWatching;

        @JavascriptInterface
        public void setLiveWatching(boolean watching) {
            liveWatching = watching;
            host.liveWatching(watching);
        }

        @JavascriptInterface
        public void setDark(boolean dark) {
            host.themeChanged(dark ? "dark" : "light");
        }

        /** Baihe's look by name (light, dark, sepia or oled); newer pages send this in place of setDark. */
        @JavascriptInterface
        public void setLook(String look) {
            host.themeChanged(look);
        }

        /** The build line and the kept crash text as JSON, for Baihe's own "Report a problem" dialog; "{}" if it cannot be built. */
        @JavascriptInterface
        public String diagnostics() {
            try {
                return new org.json.JSONObject()
                        .put("phone", ProblemReport.phoneInfo(BuildConfig.VERSION_CODE,
                                android.os.Build.VERSION.SDK_INT, android.os.Build.MODEL))
                        .put("crash", CrashLog.recent(context)).toString();
            } catch (org.json.JSONException | RuntimeException e) {
                return "{}";
            }
        }

        private volatile String saveKey = "";

        /**
         * A new key for saveFile, handed only to Baihe's own top page: the bridge object also reaches every
         * iframe (Live's players and their ads), which must not be able to write files into Downloads.
         */
        String newSaveKey() {
            byte[] random = new byte[24];
            new java.security.SecureRandom().nextBytes(random);
            saveKey = android.util.Base64.encodeToString(random, android.util.Base64.NO_WRAP | android.util.Base64.URL_SAFE);
            return saveKey;
        }

        /** Saves a file the page built itself into Downloads; false when it could not (the phone said why). */
        @JavascriptInterface
        public boolean saveFile(String key, String name, String mimeType, String base64) {
            if (!keyMatches(key)) {
                SaveDownload.refused(context);
                return false;
            }
            return SaveDownload.saveBytes(context, name, mimeType, base64);
        }

        private boolean keyMatches(String key) {
            String expected = saveKey;
            return !expected.isEmpty() && key != null && java.security.MessageDigest.isEqual(
                    expected.getBytes(java.nio.charset.StandardCharsets.UTF_8), key.getBytes(java.nio.charset.StandardCharsets.UTF_8));
        }

        /**
         * Asks the phone to read a site's list page and answer through window.__baiheListDone(id, json). It needs
         * the page key, so an iframe on Baihe's page cannot make the phone browse for it.
         */
        @JavascriptInterface
        public void fetchList(String key, String id, String url) {
            if (!keyMatches(key) || id == null || id.length() > 64) return;
            String address = ServerAddress.browsable(url);
            if (address != null) host.fetchList(id, address);
        }

        /**
         * Hands over the PC's reader scripts (a JSON list). It needs the page key, so only Baihe's own page can change
         * what the hidden web view runs, and every script is hash-checked before it is stored.
         */
        @JavascriptInterface
        public void setRecipes(String key, String json) {
            if (!keyMatches(key)) return;
            Recipes.shared(context).accept(json);
        }

        /** Same guards as fetchList: the page key, a short id and a web address. */
        @JavascriptInterface
        public void fetchSeries(String key, String id, String url) {
            if (!keyMatches(key) || id == null || id.length() > 64) return;
            String address = ServerAddress.browsable(url);
            if (address != null) host.fetchSeries(id, address);
        }

        /** Same guards as fetchList: the page key, a short id and a web address. */
        @JavascriptInterface
        public void fetchChapter(String key, String id, String url) {
            if (!keyMatches(key) || id == null || id.length() > 64) return;
            String address = ServerAddress.browsable(url);
            if (address != null) host.fetchChapter(id, address);
        }

        /** The page key, a short id, the site's address as referer and a JSON list of cover addresses (never fetched here until asked for by number). */
        @JavascriptInterface
        public void registerCovers(String key, String id, String referer, String urlsJson) {
            if (!keyMatches(key) || !CoverList.validId(id)) return;
            String site = ServerAddress.browsable(referer);
            if (site == null || !site.startsWith("https://")) return;
            java.util.List<String> urls = CoverList.parse(urlsJson);
            if (!urls.isEmpty()) host.registerCovers(id, site, urls);
        }

        /** True when Android itself blocks the alerts, whatever the switch says, so Settings can say so. */
        @JavascriptInterface
        public boolean notificationsBlocked() {
            android.app.NotificationManager manager = context.getSystemService(android.app.NotificationManager.class);
            if (manager == null) return false;
            if (!manager.areNotificationsEnabled()) return true;
            android.app.NotificationChannel channel = manager.getNotificationChannel(AlertPoller.CHANNEL);
            return channel != null && channel.getImportance() == android.app.NotificationManager.IMPORTANCE_NONE;
        }

        @JavascriptInterface
        public void checkForUpdates() {
            host.checkForUpdates();
        }

        /** Needs the page key too, so a frame cannot keep opening the dialog. */
        @JavascriptInterface
        public void changeAddress(String key) {
            if (keyMatches(key)) host.changeAddress();
        }

        @JavascriptInterface
        public void setBarsHidden(boolean hidden) {
            host.setBarsHidden(hidden);
        }

        /** Needs the page key too, so a Live player's frame cannot put its own controls on the lock screen. */
        @JavascriptInterface
        public void mediaState(String key, String json) {
            if (keyMatches(key)) host.mediaState(json);
        }

        @JavascriptInterface
        public void popOut() {
            host.popOut();
        }

        @JavascriptInterface
        public void set(String name, boolean on) {
            if (!known(name)) return;
            prefs(context).edit().putBoolean(name, on).apply();
            if (ALERTS.equals(name) && on) host.alertsSwitchedOn();
            if (PIP.equals(name)) host.liveWatching(liveWatching);
            if (ALERTS.equals(name)) AlertSchedule.ensure(context);
        }
    }
}
