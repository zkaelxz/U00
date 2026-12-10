package app.baihe.shell;

import java.util.ArrayList;
import java.util.List;

import org.json.JSONArray;

/** The cover addresses an Online list hands the app to load on the phone: https only, bounded in count and length. */
final class CoverList {
    static final int MAX_COVERS = 300;
    private static final int MAX_LENGTH = 2048;

    private CoverList() {}

    /** The usable addresses of a JSON array, in order; an unusable entry keeps its place as an empty string so numbers still line up. */
    static List<String> parse(String json) {
        List<String> out = new ArrayList<>();
        try {
            JSONArray array = new JSONArray(json);
            for (int i = 0; i < array.length() && i < MAX_COVERS; i++) {
                String url = array.optString(i, "");
                out.add(url.startsWith("https://") && url.length() <= MAX_LENGTH ? url : "");
            }
        } catch (Exception e) {
            return new ArrayList<>();
        }
        return out;
    }

    /** Whether `id` may name a cover list: short, lower-case letters and digits, so it can never shape a path. */
    static boolean validId(String id) {
        return id != null && id.matches("[a-z0-9]{1,32}");
    }
}
