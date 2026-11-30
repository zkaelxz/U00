package app.baihe.shell;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Bundle;
import android.text.format.DateUtils;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.util.List;

/**
 * Grab's queue and history as a screen of their own. Each row can go back to the page it came
 * from, and a Quick read can be read again: the PC remembers a page it translated for a while,
 * so that costs no tokens, and nothing is kept on the phone.
 */
public class GrabHistoryActivity extends Activity {
    private GrabUi.Palette palette;
    private LinearLayout list;
    /** Quick reads still working on the PC, filled in once the PC answers. */
    private LinearLayout pcRuns;

    @Override
    protected void onCreate(Bundle state) {
        setTheme(GrabUi.Palette.saved(this).themeRes());
        super.onCreate(state);
        palette = GrabUi.Palette.saved(this);
        getWindow().setStatusBarColor(palette.surface);
        getWindow().setNavigationBarColor(palette.surface);
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(palette.bg);
        list = new LinearLayout(this);
        list.setOrientation(LinearLayout.VERTICAL);
        int pad = GrabUi.dp(this, 16);
        list.setPadding(pad, pad, pad, pad);
        scroll.addView(list, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        setContentView(scroll);
        scroll.setFitsSystemWindows(true);
    }

    @Override
    protected void onResume() {
        super.onResume();
        refresh();
    }

    private SharedPreferences prefs() {
        return getSharedPreferences(GrabActivity.PREFS, MODE_PRIVATE);
    }

    private void refresh() {
        list.removeAllViews();
        List<GrabQueue.Item> waiting = GrabStore.queue(prefs());
        List<GrabQueue.Done> done = GrabStore.history(prefs());

        list.addView(titleRow(waiting.isEmpty()));
        if (undoHistory != null) list.addView(undoBar());

        pcRuns = new LinearLayout(this);
        pcRuns.setOrientation(LinearLayout.VERTICAL);
        list.addView(pcRuns);
        loadPcRuns();

        list.addView(section(waiting.isEmpty() ? "Waiting: nothing" : "Waiting"));
        for (GrabQueue.Item item : waiting) {
            list.addView(plainRow(item.name, GrabQueue.siteOf(item.url) + " - " + GrabQueue.chaptersLabel(item.chapters)
                    + ", saved to your library", item.url, "\u2715", "Remove " + item.name, palette.muted, () -> {
                GrabStore.remove(prefs(), item.url);
                refresh();
            }));
        }

        LinearLayout historyHead = new LinearLayout(this);
        historyHead.setGravity(Gravity.CENTER_VERTICAL);
        historyHead.addView(section(done.isEmpty() ? "History: nothing yet" : "History, newest first"),
                new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        if (!done.isEmpty()) {
            historyHead.addView(button("Clear history", palette.bad, v -> {
                GrabStore.clearHistory(prefs());
                undoHistory = done;
                int mine = ++undoToken;
                list.postDelayed(() -> {
                    if (undoToken != mine || undoHistory == null) return;
                    undoHistory = null;
                    refresh();
                }, UNDO_MS);
                refresh();
            }));
        }
        list.addView(historyHead);
        for (GrabQueue.Done entry : done) {
            CharSequence when = DateUtils.getRelativeTimeSpanString(
                    entry.at, System.currentTimeMillis(), DateUtils.MINUTE_IN_MILLIS);
            String detail = when + ": " + entry.message;
            if (entry.url.isEmpty()) {
                list.addView(plainRow(entry.name, detail + " No page address was saved for this one.", null, null, null, 0, null));
            } else {
                list.addView(plainRow(entry.name, detail, entry.url, "Read again", null, palette.accent,
                        () -> command("read", entry.url)));
            }
        }
        if (done.isEmpty() && waiting.isEmpty()) {
            list.addView(text("Add a chapter from Grab's More menu, or save a chapter: it shows up here.", 14, false, palette.muted));
        } else {
            list.addView(text("Read again asks the PC for a Quick read of that page. A Quick read page is remembered "
                    + "on the PC for 14 days, so reading it again costs nothing while it is. A page saved to a title "
                    + "is translated again and costs like any page. Nothing is kept on this phone.",
                    13, false, palette.muted));
        }
        int finished = SeriesRun.finished(GrabStore.doneChapters(prefs()), GrabStore.doneHistory(prefs())).size();
        if (finished > 0) {
            list.addView(section("Finished chapters"));
            list.addView(text("Save whole series and Keep going skip the " + finished
                    + (finished == 1 ? " chapter" : " chapters") + " this phone already sent in full.", 13, false, palette.muted));
            LinearLayout actions = row();
            actions.addView(button("Forget finished chapters", palette.bad, v -> new android.app.AlertDialog.Builder(this)
                    .setTitle("Forget finished chapters?")
                    .setMessage("Save whole series and Keep going will offer these chapters again. Nothing in your library changes.")
                    .setPositiveButton("Forget", (d, w) -> {
                        GrabStore.forgetDone(prefs());
                        refresh();
                    })
                    .setNegativeButton("Cancel", null)
                    .show()));
            list.addView(actions);
        }
    }

    private void loadPcRuns() {
        LinearLayout target = pcRuns;
        String server = prefs().getString(GrabActivity.KEY_SERVER, "");
        String token = prefs().getString(GrabActivity.KEY_TOKEN, "");
        if (server.isEmpty() || token.isEmpty()) return;
        new Thread(() -> {
            org.json.JSONArray runs;
            try {
                runs = new BaiheClient(server, token).quickReadRuns();
            } catch (BaiheClient.BridgeException e) {
                return; // The PC is not reachable: the lists below still work.
            }
            runOnUiThread(() -> {
                if (target != pcRuns || isFinishing() || runs.length() == 0) return;
                target.addView(section("Reading on the PC"));
                for (int i = 0; i < runs.length(); i++) {
                    org.json.JSONObject run = runs.optJSONObject(i);
                    if (run == null) continue;
                    String where = (run.optString("site") + " " + run.optString("chapter")).trim();
                    LinearLayout card = card(where.isEmpty() ? "A Quick read" : where,
                            run.optInt("pages_left") + " of " + run.optInt("pages_received") + " pages left");
                    String id = run.optString("run_id");
                    card.addView(button("Drop", palette.bad, v -> dropRun(id)));
                    target.addView(card);
                }
                if (runs.length() > 1) target.addView(button("Drop all", palette.bad, v -> dropRun(null)));
            });
        }, "grab-pc-runs").start();
    }

    private void dropRun(String id) {
        String server = prefs().getString(GrabActivity.KEY_SERVER, "");
        String token = prefs().getString(GrabActivity.KEY_TOKEN, "");
        new Thread(() -> {
            try {
                new BaiheClient(server, token).dropQuickRead(id);
            } catch (BaiheClient.BridgeException ignored) {
                // Still listed after the refresh if the PC did not drop it.
            }
            runOnUiThread(this::refresh);
        }, "grab-pc-drop").start();
    }

    /** Back to Grab with a request for it; Grab is the one place that opens pages and works the queue. */
    private void command(String command, String url) {
        Intent back = new Intent(this, GrabActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP)
                .putExtra(GrabActivity.EXTRA_COMMAND, command)
                .putExtra(GrabActivity.EXTRA_URL, url);
        startActivity(back);
    }

    private static final long UNDO_MS = 5000;
    private List<GrabQueue.Done> undoHistory;
    private int undoToken;

    private View undoBar() {
        LinearLayout bar = row();
        bar.addView(text("History cleared.", 14, false, palette.muted));
        bar.addView(button("Undo", palette.accent, v -> {
            GrabStore.restoreHistory(prefs(), undoHistory);
            undoHistory = null;
            refresh();
        }));
        return bar;
    }

    /** A back arrow beside the title, with Start the queue at the right while something is waiting. */
    private View titleRow(boolean nothingWaiting) {
        LinearLayout head = row();
        TextView back = text("\u2039", 30, true, palette.text);
        back.setGravity(Gravity.CENTER);
        back.setMinWidth(GrabUi.dp(this, 48));
        back.setMinHeight(GrabUi.dp(this, 48));
        back.setContentDescription("Back");
        back.setOnClickListener(v -> finish());
        head.addView(back);
        head.addView(text("Queue and history", 22, true, palette.text),
                new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        if (!nothingWaiting) head.addView(button("Start the queue", palette.accent, v -> command("start", "")));
        return head;
    }

    /**
     * A plain line: the whole row opens the page when it has an address, the name wraps in full, and the
     * action (a small cross or Read again) sits at the right.
     */
    private View plainRow(String name, String detail, String url, String actionLabel, String actionDescription,
                          int actionColor, Runnable action) {
        LinearLayout line = new LinearLayout(this);
        line.setOrientation(LinearLayout.VERTICAL);
        LinearLayout row = row();
        row.setMinimumHeight(GrabUi.dp(this, 48));
        if (url != null) row.setOnClickListener(v -> command("open", url));
        LinearLayout words = new LinearLayout(this);
        words.setOrientation(LinearLayout.VERTICAL);
        words.addView(text(name, 16, true, palette.text));
        words.addView(text(detail, 13, false, palette.muted));
        row.addView(words, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        if (actionLabel != null) {
            TextView act = text(actionLabel, 15, true, actionColor);
            act.setGravity(Gravity.CENTER);
            act.setMinWidth(GrabUi.dp(this, 48));
            act.setMinHeight(GrabUi.dp(this, 48));
            if (actionDescription != null) act.setContentDescription(actionDescription);
            act.setOnClickListener(v -> action.run());
            row.addView(act);
        }
        line.addView(row);
        View rule = new View(this);
        rule.setBackgroundColor(palette.border);
        line.addView(rule, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 1));
        return line;
    }

    private TextView text(String value, int sp, boolean bold, int color) {
        TextView view = new TextView(this);
        view.setText(value);
        view.setTextSize(sp);
        view.setTextColor(color);
        if (bold) view.setTypeface(null, android.graphics.Typeface.BOLD);
        view.setPadding(0, GrabUi.dp(this, 4), 0, GrabUi.dp(this, 4));
        return view;
    }

    private TextView section(String value) {
        TextView view = text(value, 15, true, palette.muted);
        view.setPadding(0, GrabUi.dp(this, 16), 0, GrabUi.dp(this, 4));
        return view;
    }

    private LinearLayout row() {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        return row;
    }

    private LinearLayout card(String name, String detail) {
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        int pad = GrabUi.dp(this, 12);
        card.setPadding(pad, pad, pad, pad);
        card.setBackground(GrabUi.box(this, palette.surface, palette.border, 12, 1));
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.setMargins(0, 0, 0, GrabUi.dp(this, 8));
        card.setLayoutParams(params);
        TextView heading = text(name, 16, true, palette.text);
        heading.setMaxLines(2);
        heading.setEllipsize(android.text.TextUtils.TruncateAt.END);
        card.addView(heading);
        card.addView(text(detail, 14, false, palette.muted));
        return card;
    }

    private TextView button(String label, int color, View.OnClickListener onClick) {
        TextView view = text(label, 15, true, color);
        view.setGravity(Gravity.CENTER);
        view.setMinHeight(GrabUi.dp(this, 48));
        view.setPadding(GrabUi.dp(this, 14), 0, GrabUi.dp(this, 14), 0);
        view.setBackground(GrabUi.box(this, palette.surface, palette.border, 10, 1));
        LinearLayout.LayoutParams gap = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        gap.setMargins(0, 0, GrabUi.dp(this, 8), 0);
        view.setLayoutParams(gap);
        view.setOnClickListener(onClick);
        return view;
    }
}
