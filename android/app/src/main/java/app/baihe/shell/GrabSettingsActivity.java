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
        LinearLayout titleRow = new LinearLayout(this);
        titleRow.setOrientation(LinearLayout.HORIZONTAL);
        titleRow.setGravity(Gravity.CENTER_VERTICAL);
        TextView back = text("\u2039", 30, true, palette.muted, 0);
        back.setGravity(Gravity.CENTER);
        back.setMinWidth(GrabUi.dp(this, 48));
        back.setMinHeight(GrabUi.dp(this, 48));
        back.setContentDescription("Back");
        back.setOnClickListener(v -> finish());
        titleRow.addView(back);
        titleRow.addView(text("Settings", 22, true, palette.text, 0));
        list.addView(titleRow);

        list.addView(section("Connection"));
        LinearLayout card = card();
        String savedServer = prefs().getString(GrabActivity.KEY_SERVER, "");
        boolean connected = !savedServer.isEmpty() && !prefs().getString(GrabActivity.KEY_TOKEN, "").isEmpty();
        EditText server = field("Server address", ServerAddress.serverFieldStart(savedServer,
                ShellSettings.prefs(this).getString("address", "")), false);
        // The saved token is never shown again; an empty field keeps the one already saved.
        boolean keySaved = !prefs().getString(GrabActivity.KEY_TOKEN, "").isEmpty();
        EditText token = field(keySaved ? "Key saved. Leave empty to keep it" : "Key (starts with baihe_dt_)", "", true);
        connectionStatus = text(connected ? "Connected to " + ServerAddress.hostOf(savedServer) : "Not set up", 14, false, palette.muted, 4);
        card.addView(connectionStatus);
        LinearLayout fields = new LinearLayout(this);
        fields.setOrientation(LinearLayout.VERTICAL);
        // Once connected the two fields fold into the status row; Change opens them again.
        fields.setVisibility(connected ? View.GONE : View.VISIBLE);
        if (connected) {
            TextView change = button("Change", palette.accent, v -> {
                fields.setVisibility(View.VISIBLE);
                v.setVisibility(View.GONE);
            });
            card.addView(change);
        }
        card.addView(fields);
        fields.addView(server);
        fields.addView(token);
        fields.addView(text("Make a key in Baihe: Settings > My account and look > Extension and Grab devices, then paste it here. An admin account's key must be made at the main PC: use \"Add a computer for the admin account\", copy the key before tapping Done.", 13, false, palette.muted, 8));
        fields.addView(button("Save and connect", palette.accent, v -> saveConnection(server, token)));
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

        list.addView(section("Screen translate"));
        LinearLayout screen = card();
        screen.addView(text("A floating EN button over any app. Tap it to translate what is on screen; the English is drawn over it "
                + "until you tap the screen. It reads only when you tap, and nothing is saved: no screenshot, no gallery, no Library, "
                + "no translated-page cache. The whole screen, including notifications and other apps, goes to your PC for the read, and from there to your hosted engine if you use one. Android asks to display over other apps and to share your screen each time you start it. "
                + "With \"A box I drag\", a tap dims the screen and you drag a box around the text; only that part goes to your PC. Stop it here or from its notification. A page an app hides from screen capture comes out blank.",
                13, false, palette.muted, 0));
        screen.addView(text("Language on screen", 14, true, palette.text, 12));
        screen.addView(segmented(new String[] {"Korean", "Chinese", "Japanese"}, prefs().getInt(ScreenTranslateService.KEY_LANGUAGE, 0),
                i -> prefs().edit().putInt(ScreenTranslateService.KEY_LANGUAGE, i).apply()));
        screen.addView(text("What a tap reads", 14, true, palette.text, 12));
        screen.addView(segmented(new String[] {"The whole screen", "A box I drag"},
                prefs().getBoolean(ScreenTranslateService.KEY_AREA_MODE, false) ? 1 : 0,
                i -> prefs().edit().putBoolean(ScreenTranslateService.KEY_AREA_MODE, i == 1).apply()));
        screen.addView(button("Start screen translate", palette.accent, v -> startActivity(
                new android.content.Intent(this, ScreenTranslateActivity.class))));
        screen.addView(button("Stop screen translate", palette.accent, v -> ScreenTranslateService.stop(this)));
        list.addView(screen);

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
        anew.addView(text("Forgets the cleaned and translated pages of chapters you pick, here and on the PC, so the next save "
                + "reads them again from the start. The original pictures stay unless you ask for them to go. "
                + "Nothing is redone until you save the chapter or series again. Titles saved in Studio are not touched.",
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
        style.addView(segmented(new String[] {"Fit", "A little larger", "Larger", "Largest"}, now.size,
                i -> prefs().edit().putInt("text_size", i).apply()));
        style.addView(text("Typeface", 14, true, palette.text, 12));
        style.addView(segmented(new String[] {"Normal", "Comic"}, now.font,
                i -> prefs().edit().putInt("text_font", i).apply()));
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
        pendingHosts = hosts;
        // Saved when you leave the box or the screen, so there is no Save button to forget.
        hosts.setOnFocusChangeListener((v, focused) -> {
            if (!focused) saveHosts();
        });
        list.addView(ads);
        addComicOptions();
    }

    /** Comic cleaning choices from the PC. Shown only once it answers with some, so an older PC or no connection shows nothing. */
    private void addComicOptions() {
        String server = prefs().getString(GrabActivity.KEY_SERVER, "");
        String token = prefs().getString(GrabActivity.KEY_TOKEN, "");
        if (server.isEmpty() || token.isEmpty()) return;
        new Thread(() -> {
            ComicOptions found;
            try {
                found = ComicOptions.parse(new BaiheClient(server, token).comicOptions());
            } catch (BaiheClient.BridgeException e) {
                return;
            }
            if (found.options.isEmpty()) return;
            runOnUiThread(() -> { if (!isFinishing() && !isDestroyed()) showComicOptions(server, token, found); });
        }, "grab-comic-options").start();
    }

    private void showComicOptions(String server, String token, ComicOptions found) {
        list.addView(section("Comic cleaning"));
        LinearLayout box = card();
        TextView status = text(found.canChange ? "These apply to everyone using this Baihe." : "Set on the PC or from the owner's phone.", 13, false, palette.muted, 8);
        for (ComicOptions.Option option : found.options) {
            if (option.bool && found.canChange) {
                box.addView(toggle(option.label, option.on, on -> sendComicOption(server, token, option.key, on, status)));
            } else if (option.bool) {
                box.addView(optionRow(option.label + ": " + (option.on ? "on" : "off")));
            } else if (found.canChange) {
                box.addView(text(option.label, 14, false, palette.text, 8));
                String[] names = new String[option.choices.size()];
                for (int i = 0; i < names.length; i++) names[i] = ComicOptions.shown(option.choices.get(i));
                box.addView(segmented(names, option.choices.indexOf(option.value),
                        i -> sendComicOption(server, token, option.key, option.choices.get(i), status)));
            } else {
                box.addView(optionRow(option.label + ": " + ComicOptions.shown(option.value)));
            }
        }
        for (String note : found.notes) box.addView(text(note, 13, false, palette.muted, 8));
        box.addView(status);
        list.addView(box);
    }

    private void sendComicOption(String server, String token, String key, Object value, TextView status) {
        status.setText("Saving...");
        new Thread(() -> {
            String message;
            try {
                new BaiheClient(server, token).setComicOption(key, value);
                message = "Saved.";
            } catch (BaiheClient.BridgeException e) {
                message = "Not saved: " + (e.getMessage() == null ? "Baihe did not accept it." : e.getMessage());
            }
            String shown = message;
            runOnUiThread(() -> status.setText(shown));
        }, "grab-comic-option").start();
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

    private EditText pendingHosts;

    @Override
    protected void onPause() {
        saveHosts();
        super.onPause();
    }

    private void saveHosts() {
        if (pendingHosts == null) return;
        String saved = String.join("\n", AdHosts.parseExtra(pendingHosts.getText().toString()));
        if (saved.equals(prefs().getString(GrabActivity.KEY_EXTRA_ADS, ""))) return;
        prefs().edit().putString(GrabActivity.KEY_EXTRA_ADS, saved).apply();
        AdHosts.setExtra(saved);
        adStatus.setText("Blocking " + AdHosts.parseExtra(saved).size() + " more sites. Reload the page to see it.");
    }

    private interface IntChange { void on(int value); }
    private interface BoolChange { void on(boolean value); }

    /** One row of options side by side, saved the moment one is chosen. */
    private LinearLayout segmented(String[] options, int selected, IntChange change) {
        LinearLayout group = new LinearLayout(this);
        group.setOrientation(LinearLayout.HORIZONTAL);
        group.setBackground(GrabUi.box(this, palette.surface, palette.border, 10, 1));
        TextView[] cells = new TextView[options.length];
        for (int i = 0; i < options.length; i++) {
            int index = i;
            cells[i] = text(options[i], 14, false, palette.text, 0);
            cells[i].setGravity(Gravity.CENTER);
            cells[i].setMinHeight(GrabUi.dp(this, 48));
            cells[i].setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            cells[i].setOnClickListener(v -> {
                for (int j = 0; j < cells.length; j++) shade(cells[j], j == index);
                change.on(index);
            });
            shade(cells[i], i == selected);
            group.addView(cells[i]);
        }
        return group;
    }

    private void shade(TextView cell, boolean on) {
        cell.setBackground(on ? GrabUi.box(this, palette.accent, palette.accent, 10, 0) : null);
        cell.setTextColor(on ? palette.onAccent : palette.text);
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
        flip(row, on);
        row.setOnClickListener(v -> {
            state[0] = !state[0];
            flip(row, state[0]);
            change.on(state[0]);
        });
        return row;
    }

    /** The switch sits at the end of its row, whatever the length of the text. */
    private void flip(TextView row, boolean on) {
        GrabSwitch mark = new GrabSwitch(on, palette);
        mark.setBounds(0, 0, GrabUi.dp(this, 44), GrabUi.dp(this, 26));
        row.setCompoundDrawablesRelative(null, null, mark, null);
        row.setCompoundDrawablePadding(GrabUi.dp(this, 12));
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

    /** A grey heading under a thin line, in place of a bordered box around each group. */
    private View section(String value) {
        LinearLayout head = new LinearLayout(this);
        head.setOrientation(LinearLayout.VERTICAL);
        View line = new View(this);
        line.setBackgroundColor(palette.border);
        LinearLayout.LayoutParams thin = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, GrabUi.dp(this, 1));
        thin.setMargins(0, GrabUi.dp(this, 16), 0, 0);
        head.addView(line, thin);
        head.addView(text(value.toUpperCase(java.util.Locale.ROOT), 13, true, palette.muted, 8));
        return head;
    }

    private LinearLayout card() {
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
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
                                    + "The site is read again on the next save.")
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
                        + (withOriginals ? "deleted." : "kept.") + kept + " Nothing is redone until you save again.";
            } catch (BaiheClient.BridgeException e) {
                line = "The PC did not answer, so nothing was cleared: " + e.getMessage();
            }
            String shown = line;
            runOnUiThread(() -> {
                // The PC can take a while to answer, and a dialog on a closed screen crashes the app.
                if (isFinishing() || isDestroyed()) toast(shown);
                else new android.app.AlertDialog.Builder(this).setMessage(shown).setPositiveButton("OK", null).show();
            });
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
