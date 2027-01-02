package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

import org.json.JSONObject;
import org.junit.Test;

import java.util.List;

public class ScreenRegionsTest {
    private static JSONObject answer(String regions) throws Exception {
        return new JSONObject("{\"pages\":[{\"width\":500,\"height\":1000,\"regions\":" + regions + "}]}");
    }

    @Test
    public void boxesAreScaledToTheScreenAndKeepReadingOrder() throws Exception {
        List<ScreenRegions.Box> boxes = ScreenRegions.parse(answer("["
                + "{\"x\":100,\"y\":200,\"w\":50,\"h\":40,\"translated_text\":\"second\",\"reading_order\":1,\"paper\":\"#000000\"},"
                + "{\"x\":10,\"y\":20,\"w\":50,\"h\":40,\"translated_text\":\"first\",\"reading_order\":0,\"paper\":\"#ffffff\"}]"),
                1000, 2000);
        assertEquals(2, boxes.size());
        assertEquals("first", boxes.get(0).text);
        assertEquals(20, boxes.get(0).x);
        assertEquals(40, boxes.get(0).y);
        assertEquals(100, boxes.get(0).w);
        assertEquals(0xFF000000, boxes.get(0).ink);
        assertEquals(0xFFFFFFFF, boxes.get(1).ink);
    }

    @Test
    public void textLeftAloneOrUntranslatedOrEmptyIsNotDrawnOver() throws Exception {
        List<ScreenRegions.Box> boxes = ScreenRegions.parse(answer("["
                + "{\"x\":1,\"y\":1,\"w\":50,\"h\":40,\"translated_text\":\"sign\",\"left_alone\":true},"
                + "{\"x\":1,\"y\":1,\"w\":50,\"h\":40,\"translated_text\":\"\"},"
                + "{\"x\":1,\"y\":1,\"w\":50,\"h\":40,\"translated_text\":\"x\",\"untranslated\":true},"
                + "{\"x\":1,\"y\":1,\"w\":2,\"h\":2,\"translated_text\":\"tiny\"}]"), 500, 1000);
        assertTrue(boxes.isEmpty());
    }

    @Test
    public void anAnswerWithoutAPageGivesNothing() throws Exception {
        assertTrue(ScreenRegions.parse(new JSONObject("{\"pages\":[]}"), 500, 1000).isEmpty());
        assertTrue(ScreenRegions.parse(null, 500, 1000).isEmpty());
    }

    @Test
    public void aBadPaperColourFallsBackToWhite() {
        assertEquals(0xFFFFFFFF, ScreenRegions.parseColour("red"));
        assertEquals(0xFF102030, ScreenRegions.parseColour("#102030"));
    }
}
