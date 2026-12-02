package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.util.List;

import org.junit.Test;

public class CoverListTest {
    @Test
    public void keepsHttpsAddressesAndBlanksTheRestInPlace() {
        List<String> got = CoverList.parse("[\"https://a.example/1.jpg\",\"http://a.example/2.jpg\",\"\",\"https://a.example/3.jpg\"]");
        assertEquals(4, got.size());
        assertEquals("https://a.example/1.jpg", got.get(0));
        assertEquals("", got.get(1));
        assertEquals("", got.get(2));
        assertEquals("https://a.example/3.jpg", got.get(3));
    }

    @Test
    public void cutsAListAtTheLimitAndRefusesJunk() {
        StringBuilder many = new StringBuilder("[");
        for (int i = 0; i < 400; i++) many.append(i == 0 ? "" : ",").append("\"https://a.example/").append(i).append("\"");
        assertEquals(CoverList.MAX_COVERS, CoverList.parse(many.append("]").toString()).size());
        assertTrue(CoverList.parse("not json").isEmpty());
        assertTrue(CoverList.parse("{\"a\":1}").isEmpty());
    }

    @Test
    public void idsCannotShapeAPath() {
        assertTrue(CoverList.validId("cv12ab"));
        assertFalse(CoverList.validId("../x"));
        assertFalse(CoverList.validId("a/b"));
        assertFalse(CoverList.validId(""));
        assertFalse(CoverList.validId(null));
    }
}
