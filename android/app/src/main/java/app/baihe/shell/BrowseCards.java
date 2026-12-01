package app.baihe.shell;

import java.util.ArrayList;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** The title cards read off a site's list page, and the list address for each ordering the site offers. */
final class BrowseCards {
    /** The one list markup whose address takes a sort word; the other draws every order in one page. */
    static final String SHAPE_SERIES = "series";
    static final String SHAPE_TOON = "toon";

    static final class Card {
        final String url;
        final String title;
        final String cover;
        final String badge;

        Card(String url, String title, String cover, String badge) {
            this.url = url;
            this.title = title;
            this.cover = cover;
            this.badge = badge;
        }
    }

    static final class Page {
        final String shape;
        final List<Card> cards;

        Page(String shape, List<Card> cards) {
            this.shape = shape;
            this.cards = cards;
        }
    }

    private BrowseCards() {}

    /** Reads browse_cards.js's answer; anything unreadable is an empty page, never an error. */
    static Page parse(String json) {
        List<Card> cards = new ArrayList<>();
        String shape = "";
        try {
            JSONObject root = new JSONObject(json == null ? "{}" : json);
            shape = root.optString("shape", "");
            JSONArray list = root.optJSONArray("cards");
            for (int i = 0; list != null && i < list.length(); i++) {
                JSONObject item = list.optJSONObject(i);
                if (item == null) continue;
                String url = ServerAddress.browsable(item.optString("url", ""));
                String title = item.optString("title", "").trim();
                if (url == null || title.isEmpty()) continue;
                // A cover is fetched by the app itself, so only a web address is kept.
                String cover = ServerAddress.browsable(item.optString("cover", ""));
                cards.add(new Card(url, title, cover == null ? "" : cover, item.optString("badge", "")));
            }
        } catch (JSONException e) {
            return new Page("", new ArrayList<>());
        }
        return new Page(shape, cards);
    }

    /** What a Baihe page is handed back: the cards in the same shape browse_cards.js produced them. */
    static String toJson(Page page) {
        try {
            JSONArray cards = new JSONArray();
            for (Card card : page.cards) {
                cards.put(new JSONObject().put("url", card.url).put("title", card.title)
                        .put("cover", card.cover).put("badge", card.badge));
            }
            return new JSONObject().put("shape", page.shape).put("cards", cards).toString();
        } catch (JSONException e) {
            return "{\"shape\":\"\",\"cards\":[]}";
        }
    }

    /** The list address with its sort word replaced; an empty word gives the site's default order. */
    static String withSort(String url, String sort) {
        // Plain text editing keeps the address byte for byte; rebuilding it through URI would encode "%" again.
        int hash = url.indexOf('#');
        String bare = hash >= 0 ? url.substring(0, hash) : url;
        int mark = bare.indexOf('?');
        String base = mark >= 0 ? bare.substring(0, mark) : bare;
        StringBuilder query = new StringBuilder();
        if (mark >= 0) {
            for (String pair : bare.substring(mark + 1).split("&")) {
                if (pair.isEmpty() || pair.equals("sort") || pair.startsWith("sort=")) continue;
                if (query.length() > 0) query.append('&');
                query.append(pair);
            }
        }
        if (sort != null && !sort.isEmpty()) {
            if (query.length() > 0) query.append('&');
            query.append("sort=").append(sort);
        }
        return query.length() > 0 ? base + "?" + query : base;
    }

    /** The sort word the open list address already carries, "" for the default order. */
    static String currentSort(String url) {
        int hash = url.indexOf('#');
        String bare = hash >= 0 ? url.substring(0, hash) : url;
        int mark = bare.indexOf('?');
        if (mark < 0) return "";
        for (String pair : bare.substring(mark + 1).split("&")) {
            if (pair.startsWith("sort=")) return pair.substring(5);
        }
        return "";
    }
}
