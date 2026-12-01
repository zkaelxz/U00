package app.baihe.shell;

import java.util.ArrayList;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** The page pictures of one chapter, in reading order, as read off the chapter's page. */
final class ChapterPages {
    static final class Pages {
        final List<String> urls;
        /** True once the page was scrolled to its end, so no more pictures are coming. */
        final boolean atEnd;

        Pages(List<String> urls, boolean atEnd) {
            this.urls = urls;
            this.atEnd = atEnd;
        }
    }

    private ChapterPages() {}

    /** Reads chapter_pages.js's answer; only web addresses are kept, and anything unreadable is no pages. */
    static Pages parse(String json) {
        List<String> urls = new ArrayList<>();
        try {
            JSONObject root = new JSONObject(json == null ? "{}" : json);
            JSONArray list = root.optJSONArray("urls");
            for (int i = 0; list != null && i < list.length(); i++) {
                String url = ServerAddress.browsable(list.optString(i, ""));
                if (url != null) urls.add(url);
            }
            return new Pages(urls, root.optBoolean("atEnd", false));
        } catch (JSONException e) {
            return new Pages(new ArrayList<>(), false);
        }
    }

    /** What a Baihe page is handed back: how many pages there are. The addresses stay in the app. */
    static String answer(Pages pages) {
        try {
            return new JSONObject().put("count", pages.urls.size()).put("complete", pages.atEnd).toString();
        } catch (JSONException e) {
            return "{\"count\":0,\"complete\":false}";
        }
    }
}
