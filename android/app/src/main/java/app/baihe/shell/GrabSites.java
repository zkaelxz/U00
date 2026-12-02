package app.baihe.shell;

import android.content.Context;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.util.List;
import java.util.function.Consumer;

/** The tappable list of supported sites Grab shows while no page is open. */
final class GrabSites {
    private GrabSites() {}

    static final String KEY_SITES = "sites";

    /** The panel for `sites`; an empty list shows `emptyNote` instead, so the screen is never blank. */
    static View panel(Context c, GrabUi.Palette p, List<GrabSiteList.Site> sites, String emptyNote, Consumer<String> open,
                  Runnable setUp) {
        ScrollView scroll = new ScrollView(c);
        scroll.setBackgroundColor(p.bg);
        LinearLayout list = new LinearLayout(c);
        list.setOrientation(LinearLayout.VERTICAL);
        int pad = GrabUi.dp(c, 16);
        list.setPadding(pad, pad, pad, pad);
        list.addView(text(c, "Sites you can open", 18, p.text, true));
        list.addView(text(c, sites.isEmpty() ? emptyNote : "Tap one to open it, then open a chapter to save or read it.",
                14, p.muted, false), spaced(c, 4, 12));
        if (setUp != null) {
            TextView button = text(c, "Set up Grab", 16, p.onAccent, true);
            button.setGravity(Gravity.CENTER);
            button.setMinHeight(GrabUi.dp(c, 48));
            button.setBackground(GrabUi.box(c, p.accent, p.accent, 8, 1));
            button.setOnClickListener(v -> setUp.run());
            list.addView(button, spaced(c, 0, 12));
        }
        for (GrabSiteList.Group group : GrabSiteList.group(sites)) {
            list.addView(text(c, group.heading, 14, p.muted, true), spaced(c, 8, 6));
            for (GrabSiteList.Site site : group.sites) {
                LinearLayout row = new LinearLayout(c);
                row.setOrientation(LinearLayout.VERTICAL);
                row.setGravity(Gravity.CENTER_VERTICAL);
                row.setMinimumHeight(GrabUi.dp(c, 52));
                int inset = GrabUi.dp(c, 14);
                row.setPadding(inset, GrabUi.dp(c, 8), inset, GrabUi.dp(c, 8));
                row.setBackground(GrabUi.box(c, p.field, p.fieldEdge, 8, 1));
                row.addView(text(c, site.name, 16, p.text, false));
                String labels = GrabSiteList.labelLine(site);
                if (!labels.isEmpty()) row.addView(text(c, labels, 13, p.muted, false));
                row.setContentDescription("Open " + site.name + (labels.isEmpty() ? "" : ", " + labels));
                row.setOnClickListener(v -> open.accept(site.url));
                list.addView(row, spaced(c, 0, 8));
            }
        }
        scroll.addView(list, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        return scroll;
    }

    private static TextView text(Context c, String value, int sp, int color, boolean bold) {
        TextView t = new TextView(c);
        t.setText(value);
        t.setTextSize(sp);
        t.setTextColor(color);
        if (bold) t.setTypeface(null, android.graphics.Typeface.BOLD);
        return t;
    }

    private static LinearLayout.LayoutParams spaced(Context c, int topDp, int bottomDp) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, GrabUi.dp(c, topDp), 0, GrabUi.dp(c, bottomDp));
        return lp;
    }
}
