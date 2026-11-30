package app.baihe.shell;

import android.app.Activity;
import android.content.SharedPreferences;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

/** Grab's settings as a screen of their own: connection, Quick read, English lettering and extra ad blocking. */
public class GrabSettingsActivity extends Activity {
    private GrabUi.Palette palette;
    private LinearLayout list;
    private TextView connectionStatus;
    private TextView adStatus;

    @Override
    protected void onCreate(Bundle state) {
        setTheme(GrabUi.Palette.saved(this).themeRes());
        super.onCreate(state);
        palette = GrabUi.Palette.saved(this);
        getWindow().setStatusBarColor(palette.surface);
        getWindow().setNavigationBarColor(palette.surface);
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(palette.bg);
        scroll.setFillViewport(true);
        list = new LinearLayout(this);
        list.setOrientation(LinearLayout.VERTICAL);
        int pad = GrabUi.dp(this, 16);
        list.setPadding(pad, pad, pad, pad);
        scroll.addView(list, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        setContentView(scroll);
        scroll.setFitsSystemWindows(true);
        build();
    }

    private SharedPreferences prefs() {
        return getSharedPreferences(GrabActivity.PREFS, MODE_PRIVATE);
    }

    private void build() {
        list.addView(text("Settings", 22, true, palette.text, 4));
        list.addView(button("Back", palette.muted, v -> finish()));

        list.addView(section("Connection"));
        LinearLayout card = card();
        EditText server = field("Server address", prefs().getString(GrabActivity.KEY_SERVER, ""), false);
        // The saved token is never shown again; an empty field keeps the one already saved.
        boolean keySaved = !prefs().getString(GrabActivity.KEY_TOKEN, "").isEmpty();
        EditText token = field(keySaved ? "Key saved. Leave empty to keep it" : "Key (starts with baihe_dt_)", "", true);
        card.addView(server);
        card.addView(token);
        card.addView(text("Make a key in Baihe: Settings > My account and look > Extension and Grab devices, then paste it here. An admin account's key must be made at the main PC: use \"Add a computer for the admin account\", copy the key before tapping Done.", 13, false, palette.muted, 8));
        connectionStatus = text("", 14, false, palette.muted, 4);
        card.addView(connectionStatus);
        card.addView(button("Save and connect", palette.accent, v -> saveConnection(server, token)));
        list.addView(card);

        list.addView(section("Quick read"));
        LinearLayout reading = card();
        reading.addView(toggle("Translate the next chapter before I reach it",
                prefs().getBoolean(GrabActivity.KEY_READ_AHEAD, true),
                on -> prefs().edit().putBoolean(GrabActivity.KEY_READ_AHEAD, on).apply()));
        reading.addView(text("Starts once you are halfway through a chapter, or three pages from its end if that is sooner. "
                + "It uses your engine and spending limit like a saved Grab: with a billed engine, the next chapter is paid for even if you stop reading.",
                13, false, palette.muted, 8));
        list.addView(reading);

        list.addView(section("Check what Grab photographs"));
        LinearLayout originals = card();
        originals.addView(toggle("Save the photo of each page to the gallery",
                prefs().getBoolean(GrabActivity.KEY_SAVE_ORIGINALS, GrabActivity.DEFAULT_SAVE_ORIGINALS),
                on -> prefs().edit().putBoolean(GrabActivity.KEY_SAVE_ORIGINALS, on).apply()));
        originals.addView(text("For sites that block reading their pictures, Grab photographs the screen. This keeps each photo, "
                + "before it goes to the PC, in Pictures/Baihe with the grab's name, in page order, so a page that came out "
                + "cut or wrong can be compared with what was captured. They take space; delete the folder when you are done.",
                13, false, palette.muted, 8));
        originals.addView(button("Delete all Grab photos", palette.accent, v -> {
            int removed = GallerySave.removeAll(this);
            toast(removed < 0 ? "Android did not allow deleting them. Delete the Baihe folder in your gallery."
                    : removed == 0 ? "No Grab photos found."
                    : "Deleted " + removed + (removed == 1 ? " photo." : " photos."));
        }));
        list.addView(originals);

        list.addView(section("Clear cache (start anew)"));
        LinearLayout anew = card();
        anew.addView(text("Forgets the cleaned and translated pages of chapters you pick, here and on the PC, so the next grab "
                + "reads them again from the start. The original pictures stay unless you ask for them to go. "
                + "Nothing is redone until you grab the chapter or series again. Titles saved in Studio are not touched.",
                13, false, palette.muted, 0));
        anew.addView(button("Choose chapters", palette.accent, v -> pickToClear()));
        cacheMeter = text("Checking the PC cache…", 13, false, palette.muted, 12);
        anew.addView(cacheMeter);
        anew.addView(button("Clear now", palette.accent, v -> clearPages(null)));
        EditText olderDays = field("Days", "7", false);
        olderDays.setInputType(InputType.TYPE_CLASS_NUMBER);
        anew.addView(olderDays);
        anew.addView(button("Clear pages older than these days", palette.accent, v -> {
            int days = GrabClear.parseDays(olderDays.getText().toString());
            if (days < 0) toast("Type a whole number of days, 0 to 3650.");
            else clearPages(days);
        }));
        list.addView(anew);
        refreshCacheMeter();

        list.addView(section("English lettering"));
        LinearLayout style = card();
        TextStyle now = GrabActivity.textStyle(prefs());
        style.addView(text("Size", 14, true, palette.text, 0));
        style.addView(choices(TextStyle.SIZES, now.size, i -> prefs().edit().putInt("text_size", i).apply()));
        style.addView(text("Typeface", 14, true, palette.text, 12));
        style.addView(choices(TextStyle.FONTS, now.font, i -> prefs().edit().putInt("text_font", i).apply()));
        style.addView(toggle("Outline the letters", now.outline, on -> prefs().edit().putBoolean("text_outline", on).apply()));
        style.addView(text("Larger text can get tight in small bubbles. Applies to pages you read with Read now from now on; "
                + "pages saved into Baihe with Save use the title's own lettering on the PC.", 13, false, palette.muted, 8));
        list.addView(style);

        list.addView(section("Block more sites"));
        LinearLayout ads = card();
        EditText hosts = field("One site per line, like ads.example.com", prefs().getString(GrabActivity.KEY_EXTRA_ADS, ""), false);
        hosts.setSingleLine(false);
        hosts.setMinLines(4);
        hosts.setGravity(Gravity.TOP);
        hosts.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_VARIATION_URI);
        ads.addView(hosts);
        adStatus = text("Blocking one of these stops its pop-ups and its requests from loading.", 13, false, palette.muted, 8);
        ads.addView(adStatus);
        ads.addView(button("Save list", palette.accent, v -> {
            String saved = String.join("\n", AdHosts.parseExtra(hosts.getText().toString()));
            prefs().edit().putString(GrabActivity.KEY_EXTRA_ADS, saved).apply();
            AdHosts.setExtra(saved);
            adStatus.setText("Blocking " + AdHosts.parseExtra(saved).size() + " more sites. Reload the page to see it.");
        }));
        list.addView(ads);
    }

    /**
     * Nothing is saved until the server answers /health with this token, and the host it
     * answered from is shown, so a lookalike address is visible before the token is trusted.
     */
    private void saveConnection(EditText server, EditText token) {
        String origin = ServerAddress.normalizeServer(server.getText().toString());
        if (origin == null) {
            connectionStatus.setText("The server address must start with https://.");
            return;
        }
        String candidate = ServerAddress.tokenToCheck(token.getText().toString(),
                prefs().getString(GrabActivity.KEY_TOKEN, ""), origin, prefs().getString(GrabActivity.KEY_SERVER, ""));
        if (candidate.isEmpty()) {
            connectionStatus.setText(prefs().getString(GrabActivity.KEY_TOKEN, "").isEmpty()
                    ? "Enter the key." : "Enter the key again: a saved key is not sent to a new address.");
            return;
        }
        connectionStatus.setText("Checking...");
        new Thread(() -> {
            String message;
            try {
                new BaiheClient(origin, candidate).health();
                prefs().edit().putString(GrabActivity.KEY_SERVER, origin).putString(GrabActivity.KEY_TOKEN, candidate).apply();
                message = "Connected to " + ServerAddress.hostOf(origin);
            } catch (BaiheClient.BridgeException e) {
                message = e.getMessage();
            }
            String shown = message;
            runOnUiThread(() -> connectionStatus.setText(shown));
        }, "grab-settings-check").start();
    }

    private interface IntChange { void on(int value); }
    private interface BoolChange { void on(boolean value); }

    /** One tappable row per option, saved the moment it is chosen. */
    private LinearLayout choices(String[] options, int selected, IntChange change) {
        LinearLayout group = new LinearLayout(this);
        group.setOrientation(LinearLayout.VERTICAL);
        TextView[] rows = new TextView[options.length];
        for (int i = 0; i < options.length; i++) {
            int index = i;
            rows[i] = optionRow(options[i]);
            mark(rows[i], true, i == selected);
            rows[i].setOnClickListener(v -> {
                for (int j = 0; j < rows.length; j++) mark(rows[j], true, j == index);
                change.on(index);
            });
            group.addView(rows[i]);
        }
        return group;
    }

    /** Puts a themed radio or check mark before the row's text. */
    private void mark(TextView row, boolean radio, boolean on) {
        int size = GrabUi.dp(this, 22);
        GrabMark mark = new GrabMark(radio, on, palette);
        mark.setBounds(0, 0, size, size);
        row.setCompoundDrawablesRelative(mark, null, null, null);
        row.setCompoundDrawablePadding(GrabUi.dp(this, 12));
    }

    private TextView optionRow(String shown) {
        TextView row = text(shown, 15, false, palette.text, 0);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setMinHeight(GrabUi.dp(this, 48));
        return row;
    }

    private TextView toggle(String label, boolean on, BoolChange change) {
        boolean[] state = {on};
        TextView row = optionRow(label);
        mark(row, false, on);
        row.setOnClickListener(v -> {
            state[0] = !state[0];
            mark(row, false, state[0]);
            change.on(state[0]);
        });
        return row;
    }

    private EditText field(String hint, String value, boolean secret) {
        EditText view = new EditText(this);
        view.setHint(hint);
        view.setHintTextColor(palette.muted);
        view.setTextColor(palette.text);
        view.setSingleLine(true);
        view.setText(value);
        view.setInputType(secret
                ? InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD
                : InputType.TYPE_TEXT_VARIATION_URI);
        int pad = GrabUi.dp(this, 12);
        view.setPadding(pad, pad, pad, pad);
        view.setBackground(GrabUi.box(this, palette.field, palette.fieldEdge, 10, 1));
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.setMargins(0, 0, 0, GrabUi.dp(this, 8));
        view.setLayoutParams(params);
        return view;
    }

    private TextView text(String value, int sp, boolean bold, int color, int topDp) {
        TextView view = new TextView(this);
        view.setText(value);
        view.setTextSize(sp);
        view.setTextColor(color);
        if (bold) view.setTypeface(null, android.graphics.Typeface.BOLD);
        view.setPadding(0, GrabUi.dp(this, topDp), 0, GrabUi.dp(this, 4));
        return view;
    }

    private TextView section(String value) {
        return text(value, 15, true, palette.muted, 16);
    }

    private LinearLayout card() {
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        int pad = GrabUi.dp(this, 12);
        card.setPadding(pad, pad, pad, pad);
        card.setBackground(GrabUi.box(this, palette.surface, palette.border, 12, 1));
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.setMargins(0, 0, 0, GrabUi.dp(this, 8));
        card.setLayoutParams(params);
        return card;
    }

    private TextView button(String label, int color, View.OnClickListener onClick) {
        TextView view = text(label, 15, true, color, 0);
        view.setGravity(Gravity.CENTER);
        view.setMinHeight(GrabUi.dp(this, 48));
        view.setPadding(GrabUi.dp(this, 14), 0, GrabUi.dp(this, 14), 0);
        view.setBackground(GrabUi.box(this, palette.surface, palette.border, 10, 1));
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.setMargins(0, GrabUi.dp(this, 8), 0, 0);
        view.setLayoutParams(params);
        view.setOnClickListener(onClick);
        return view;
    }

    private void pickToClear() {
        java.util.List<GrabClear.Choice> choices = GrabClear.choices(GrabStore.history(prefs()));
        if (choices.isEmpty()) {
            toast("Nothing finished on this phone yet.");
            return;
        }
        String[] names = new String[choices.size()];
        boolean[] on = new boolean[choices.size()];
        for (int i = 0; i < names.length; i++) names[i] = choices.get(i).name;
        new android.app.AlertDialog.Builder(this)
                .setTitle("Which chapters?")
                .setMultiChoiceItems(names, on, (d, which, checked) -> on[which] = checked)
                .setPositiveButton("Next", (d, w) -> {
                    java.util.List<String> urls = new java.util.ArrayList<>();
                    for (int i = 0; i < on.length; i++) if (on[i]) urls.add(choices.get(i).url);
                    if (urls.isEmpty()) toast("Nothing chosen.");
                    else chooseHowMuch(urls);
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    private void chooseHowMuch(java.util.List<String> urls) {
        String[] how = {"Just these chapters", "The whole series of each", "The whole series, and delete the original pictures too"};
        new android.app.AlertDialog.Builder(this)
                .setTitle("Start anew")
                .setItems(how, (d, which) -> {
                    boolean whole = which >= 1;
                    if (which < 2) {
                        clearNow(urls, whole, false);
                        return;
                    }
                    new android.app.AlertDialog.Builder(this)
                            .setTitle("Delete the original pictures too?")
                            .setMessage("The pictures this phone kept of the original pages are deleted and cannot come back. "
                                    + "The site is read again on the next grab.")
                            .setPositiveButton("Delete", (d2, w) -> clearNow(urls, true, true))
                            .setNegativeButton("Cancel", null)
                            .show();
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    private void clearNow(java.util.List<String> urls, boolean wholeSeries, boolean withOriginals) {
        String server = prefs().getString(GrabActivity.KEY_SERVER, "");
        String token = prefs().getString(GrabActivity.KEY_TOKEN, "");
        if (server.isEmpty() || token.isEmpty()) {
            toast("Set the server and key above first.");
            return;
        }
        new Thread(() -> {
            String line;
            try {
                // The PC goes first: forgetting the phone's marks while the PC still answers from its cache would redo nothing.
                java.util.List<String> none = new java.util.ArrayList<>();
                int pages = new BaiheClient(server, token).clearQuickReadCache(wholeSeries ? none : urls, wholeSeries ? urls : none);
                java.util.Set<String> keys = GrabClear.keysToForget(urls, wholeSeries, GrabStore.doneChapters(prefs()),
                        GrabStore.history(prefs()));
                GrabStore.forget(prefs(), keys);
                String kept = "";
                if (GrabActivity.running) kept = " A save is running: clear again when it has finished to remove its pages here.";
                else if (QuickReadSession.hasPages()) kept = " A chapter is still open in the reader: close it to clear its pages here.";
                else { QuickReadActivity.clearKept(this, withOriginals); kept = " The pages kept for the reader here are cleared too."; }
                line = "Cleared " + pages + (pages == 1 ? " page" : " pages") + " on the PC and forgot " + keys.size()
                        + (keys.size() == 1 ? " chapter" : " chapters") + " here. Originals "
                        + (withOriginals ? "deleted." : "kept.") + kept + " Nothing is redone until you grab again.";
            } catch (BaiheClient.BridgeException e) {
                line = "The PC did not answer, so nothing was cleared: " + e.getMessage();
            }
            String shown = line;
            runOnUiThread(() -> new android.app.AlertDialog.Builder(this).setMessage(shown)
                    .setPositiveButton("OK", null).show());
        }).start();
    }

    private TextView cacheMeter;

    private void refreshCacheMeter() {
        String server = prefs().getString(GrabActivity.KEY_SERVER, "");
        String token = prefs().getString(GrabActivity.KEY_TOKEN, "");
        if (server.isEmpty() || token.isEmpty()) {
            cacheMeter.setText("Set the server and key above to see the PC cache.");
            return;
        }
        new Thread(() -> {
            String line;
            try {
                org.json.JSONObject s = new BaiheClient(server, token).quickReadCacheStats();
                line = GrabClear.cacheLine(s.optLong("bytes", 0), s.optInt("pages", 0), s.optInt("oldest_days", 0));
            } catch (BaiheClient.BridgeException e) {
                line = "The PC did not answer: " + e.getMessage();
            }
            String shown = line;
            runOnUiThread(() -> cacheMeter.setText(shown));
        }).start();
    }

    /** No confirmation: pages are rebuilt on the next read, and the choice was the owner's. */
    private void clearPages(Integer olderThanDays) {
        String server = prefs().getString(GrabActivity.KEY_SERVER, "");
        String token = prefs().getString(GrabActivity.KEY_TOKEN, "");
        if (server.isEmpty() || token.isEmpty()) {
            toast("Set the server and key above first.");
            return;
        }
        new Thread(() -> {
            String line;
            try {
                int pages = new BaiheClient(server, token).clearQuickReadPages(olderThanDays);
                line = "Cleared " + pages + (pages == 1 ? " page" : " pages") + " on the PC.";
            } catch (BaiheClient.BridgeException e) {
                line = "The PC did not answer, so nothing was cleared: " + e.getMessage();
            }
            String shown = line;
            runOnUiThread(() -> { toast(shown); refreshCacheMeter(); });
        }).start();
    }

    private void toast(String message) {
        android.widget.Toast.makeText(this, message, android.widget.Toast.LENGTH_SHORT).show();
    }
}
