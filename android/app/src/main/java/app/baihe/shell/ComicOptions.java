package app.baihe.shell;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/** The comic cleaning choices the PC offers on Grab's settings: what it sent, and the body that changes one. */
final class ComicOptions {
    static final class Option {
        final String key;
        final String label;
        final boolean bool;
        final boolean on;
        final String value;
        final List<String> choices;

        Option(String key, String label, boolean bool, boolean on, String value, List<String> choices) {
            this.key = key;
            this.label = label;
            this.bool = bool;
            this.on = on;
            this.value = value;
            this.choices = choices;
        }
    }

    final List<Option> options;
    /** True only for an admin account's device; others see the values but cannot change them. */
    final boolean canChange;

    private ComicOptions(List<Option> options, boolean canChange) {
        this.options = options;
        this.canChange = canChange;
    }

    /** Anything unreadable is "nothing offered", never an error: the screen simply shows no group. */
    static ComicOptions parse(JSONObject answer) {
        List<Option> out = new ArrayList<>();
        JSONArray list = answer == null ? null : answer.optJSONArray("options");
        for (int i = 0; list != null && i < list.length(); i++) {
            JSONObject o = list.optJSONObject(i);
            if (o == null || o.optString("key").isEmpty()) continue;
            boolean bool = "bool".equals(o.optString("kind"));
            List<String> choices = new ArrayList<>();
            JSONArray raw = o.optJSONArray("choices");
            for (int j = 0; raw != null && j < raw.length(); j++) choices.add(raw.optString(j));
            if (!bool && choices.isEmpty()) continue;
            out.add(new Option(o.optString("key"), o.optString("label", o.optString("key")), bool,
                    bool && o.optBoolean("value"), bool ? "" : o.optString("value"), choices));
        }
        return new ComicOptions(out, answer != null && answer.optBoolean("can_change"));
    }

    /** The request body that sets one choice. */
    static JSONObject change(String key, Object value) throws JSONException {
        return new JSONObject().put("values", new JSONObject().put(key, value));
    }

    /** "hayai_ocr" shown as "hayai ocr". */
    static String shown(String choice) {
        return choice.replace('_', ' ');
    }
}
