package app.baihe.shell;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNull;

import org.json.JSONObject;
import org.junit.Test;

import java.util.List;

public class ScreenAreaTest {
    @Test
    public void aDragInEitherDirectionGivesTheSameBox() {
        assertArrayEquals(new int[] {100, 200, 300, 150}, ScreenArea.box(400, 350, 100, 200, 1080, 2000, 40));
    }

    @Test
    public void aBoxIsKeptInsideTheScreen() {
        assertArrayEquals(new int[] {900, 1800, 180, 200}, ScreenArea.box(900, 1800, 1500, 2500, 1080, 2000, 40));
    }

    @Test
    public void aTapOrSliverIsNotABox() {
        assertNull(ScreenArea.box(100, 100, 105, 103, 1080, 2000, 40));
        assertNull(ScreenArea.box(100, 100, 600, 110, 1080, 2000, 40));
    }

    @Test
    public void englishOfABoxIsPlacedBackAtTheBoxOnTheScreen() throws Exception {
        JSONObject answer = new JSONObject("{\"pages\":[{\"width\":300,\"height\":150,\"regions\":["
                + "{\"x\":30,\"y\":15,\"w\":150,\"h\":60,\"translated_text\":\"Hello\",\"reading_order\":0,\"paper\":\"#ffffff\"}]}]}");
        // The 300 by 150 crop was cut at (100, 200) and was 300 by 150 on the screen, so no scaling.
        List<ScreenRegions.Box> boxes = ScreenRegions.parse(answer, 300, 150, 100, 200);
        assertEquals(1, boxes.size());
        assertEquals(130, boxes.get(0).x);
        assertEquals(215, boxes.get(0).y);
    }
}
