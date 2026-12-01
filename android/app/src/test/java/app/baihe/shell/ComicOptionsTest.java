package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.json.JSONObject;
import org.junit.Test;

public class ComicOptionsTest {
    private static final String ANSWER = "{\"can_change\":true,\"options\":["
            + "{\"key\":\"erase\",\"label\":\"Erase with the text model\",\"kind\":\"bool\",\"value\":true,\"choices\":[]},"
            + "{\"key\":\"reader\",\"label\":\"Japanese reader\",\"kind\":\"choice\",\"value\":\"hayai_ocr\",\"choices\":[\"auto\",\"hayai_ocr\",\"manga_ocr\"]},"
            + "{\"key\":\"broken\",\"label\":\"No choices\",\"kind\":\"choice\",\"value\":\"\",\"choices\":[]},"
            + "{\"label\":\"No key\",\"kind\":\"bool\"}]}";

    @Test
    public void readsTheChoicesAndSkipsEntriesItCannotShow() throws Exception {
        ComicOptions parsed = ComicOptions.parse(new JSONObject(ANSWER));
        assertTrue(parsed.canChange);
        assertEquals(2, parsed.options.size());
        assertTrue(parsed.options.get(0).bool && parsed.options.get(0).on);
        assertEquals("hayai_ocr", parsed.options.get(1).value);
        assertEquals(3, parsed.options.get(1).choices.size());
    }

    @Test
    public void anUnreadableAnswerOffersNothing() {
        assertTrue(ComicOptions.parse(null).options.isEmpty());
        assertFalse(ComicOptions.parse(new JSONObject()).canChange);
    }

    @Test
    public void buildsTheBodyThatSetsOneChoiceAndShowsReadableNames() throws Exception {
        assertEquals("{\"values\":{\"reader\":\"manga_ocr\"}}", ComicOptions.change("reader", "manga_ocr").toString());
        assertEquals("hayai ocr", ComicOptions.shown("hayai_ocr"));
    }
}
