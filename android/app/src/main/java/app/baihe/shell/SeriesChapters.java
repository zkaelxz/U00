package app.baihe.shell;

import java.util.ArrayList;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** A title's page read off a site: its details and the chapters the page lists. */
final class SeriesChapters {
    static final class Chapter {
        final String url;
        final String title;
        final String badge;

        Chapter(String url, String title, String badge) {
            this.url = url;
            this.title = title;
            this.badge = badge;
        }
    }

    static final class Series {
        final String title;
        final String cover;
        final String summary;
        /** How many chapters the site says it has; 0 when it does not say. */
        final int total;
        final List<Chapter> chapters;
        /** True when the script just pressed the page's "Load more" button, so more chapters are about to appear. */
        final boolean loading;

        Series(String title, String cover, String summary, int total, List<Chapter> chapters, boolean loading) {
            this.title = title;
            this.cover = cover;
            this.summary = summary;
            this.total = total;
            this.chapters = chapters;
            this.loading = loading;
        }
    }

    private SeriesChapters() {}

    /** Reads series_page.js's answer; anything unreadable is an empty series, never an error. */
    static Series parse(String json) {
        List<Chapter> chapters = new ArrayList<>();
        try {
            JSONObject root = new JSONObject(json == null ? "{}" : json);
            JSONArray list = root.optJSONArray("chapters");
            for (int i = 0; list != null && i < list.length(); i++) {
                JSONObject item = list.optJSONObject(i);
                if (item == null) continue;
                String url = ServerAddress.browsable(item.optString("url", ""));
                String title = item.optString("title", "").trim();
                if (url == null || title.isEmpty()) continue;
                chapters.add(new Chapter(url, title, item.optString("badge", "").trim()));
            }
            // A cover is fetched by the app itself, so only a web address is kept.
            String cover = ServerAddress.browsable(root.optString("cover", ""));
            return new Series(root.optString("title", "").trim(), cover == null ? "" : cover,
                    root.optString("summary", "").trim(), Math.max(0, root.optInt("total", 0)), chapters, root.optBoolean("loading", false));
        } catch (JSONException e) {
            return new Series("", "", "", 0, new ArrayList<>(), false);
        }
    }

    /** What a Baihe page is handed back: the series in the shape series_page.js produced it. */
    static String toJson(Series series) {
        try {
            JSONArray chapters = new JSONArray();
            for (Chapter c : series.chapters) {
                chapters.put(new JSONObject().put("url", c.url).put("title", c.title).put("badge", c.badge));
            }
            return new JSONObject().put("title", series.title).put("cover", series.cover)
                    .put("summary", series.summary).put("total", series.total).put("chapters", chapters).toString();
        } catch (JSONException e) {
            return "{\"title\":\"\",\"cover\":\"\",\"summary\":\"\",\"total\":0,\"chapters\":[]}";
        }
    }
}
