package app.baihe.shell;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** The sites Grab lists while no page is open, with the language, type and labels the PC gives each, grouped for display. */
final class GrabSiteList {
    private GrabSiteList() {}

    static final int MAX = 200;
    /** Korean, Japanese and Chinese first (what most titles are read in), then English; others after. */
    private static final List<String> LANG_ORDER = Arrays.asList("ko", "ja", "zh", "en");
    private static final List<String> TYPE_ORDER = Arrays.asList("novel", "manga", "manhua", "manhwa", "webtoon", "video", "audio_drama");

    static final class Site {
        final String name;
        final String url;
        final String lang;
        final String type;
        final List<String> labels;

        Site(String name, String url, String lang, String type, List<String> labels) {
            this.name = name;
            this.url = url;
            this.lang = lang == null ? "" : lang;
            this.type = type == null ? "" : type;
            this.labels = labels == null ? new ArrayList<>() : labels;
        }
    }

    static final class Group {
        final String heading;
        final List<Site> sites = new ArrayList<>();

        Group(String heading) {
            this.heading = heading;
        }
    }

    /** Tab, comma and line breaks are the separators, so none may sit inside a field. */
    static String flat(String text) {
        return text == null ? "" : text.replaceAll("[\\t\\r\\n,]+", " ").trim();
    }

    static String language(String code) {
        switch (code) {
            case "ko": return "Korean";
            case "ja": return "Japanese";
            case "zh": return "Chinese";
            case "en": return "English";
            default: return "Other";
        }
    }

    static String typeName(String type) {
        switch (type) {
            case "novel": return "Novels";
            case "manga": return "Manga";
            case "manhua": return "Manhua";
            case "manhwa": return "Manhwa";
            case "webtoon": return "Webtoons";
            case "video": return "Video";
            case "audio_drama": return "Audio dramas";
            default: return "Other";
        }
    }

    /** One line per site: name, address, language, type, labels. A list saved before these fields has two columns and still loads. */
    static List<Site> parse(String saved) {
        List<Site> out = new ArrayList<>();
        if (saved == null) return out;
        for (String line : saved.split("\n")) {
            String[] part = line.split("\t", -1);
            if (part.length < 2) continue;
            String url = ServerAddress.browsable(part[1]);
            if (url == null || flat(part[0]).isEmpty()) continue;
            List<String> labels = new ArrayList<>();
            if (part.length > 4) for (String label : part[4].split(",")) if (!flat(label).isEmpty()) labels.add(flat(label));
            out.add(new Site(flat(part[0]), url, part.length > 2 ? flat(part[2]) : "", part.length > 3 ? flat(part[3]) : "", labels));
            if (out.size() >= MAX) break;
        }
        return out;
    }

    static String serialize(List<Site> sites) {
        StringBuilder out = new StringBuilder();
        for (Site s : sites) {
            StringBuilder labels = new StringBuilder();
            for (String label : s.labels) labels.append(labels.length() == 0 ? "" : ",").append(flat(label));
            out.append(flat(s.name)).append('\t').append(flat(s.url)).append('\t').append(flat(s.lang)).append('\t')
                    .append(flat(s.type)).append('\t').append(labels).append('\n');
        }
        return out.toString();
    }

    private static int rank(List<String> order, String value) {
        int i = order.indexOf(value);
        return i < 0 ? order.size() : i;
    }

    /** Sites grouped by language then type ("Korean · Manhwa"), each group's sites by name; sites with neither land in one last group. */
    static List<Group> group(List<Site> sites) {
        List<Site> sorted = new ArrayList<>(sites);
        sorted.sort((a, b) -> {
            int c = Integer.compare(rank(LANG_ORDER, a.lang), rank(LANG_ORDER, b.lang));
            if (c == 0) c = a.lang.compareTo(b.lang);
            if (c == 0) c = Integer.compare(rank(TYPE_ORDER, a.type), rank(TYPE_ORDER, b.type));
            if (c == 0) c = a.type.compareTo(b.type);
            return c != 0 ? c : a.name.compareToIgnoreCase(b.name);
        });
        Map<String, Group> groups = new LinkedHashMap<>();
        for (Site s : sorted) {
            String heading = s.lang.isEmpty() && s.type.isEmpty() ? "Other" : language(s.lang) + " · " + typeName(s.type);
            Group g = groups.get(heading);
            if (g == null) {
                g = new Group(heading);
                groups.put(heading, g);
            }
            g.sites.add(s);
        }
        return new ArrayList<>(groups.values());
    }

    /** The muted line under a site's name: its labels joined, or empty. */
    static String labelLine(Site s) {
        StringBuilder out = new StringBuilder();
        for (String label : s.labels) out.append(out.length() == 0 ? "" : " · ").append(label);
        return out.toString();
    }
}
