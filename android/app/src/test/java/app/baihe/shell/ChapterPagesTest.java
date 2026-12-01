package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class ChapterPagesTest {
    @Test
    public void pagesKeepTheirOrderAndDropWhatIsNotAWebAddress() {
        ChapterPages.Pages pages = ChapterPages.parse(
                "{\"urls\":[\"https://a.example/p1.jpg\",\"javascript:void(0)\",\"file:///x\",\"https://a.example/p2.jpg\"],\"atEnd\":true}");
        assertEquals(2, pages.urls.size());
        assertEquals("https://a.example/p1.jpg", pages.urls.get(0));
        assertEquals("https://a.example/p2.jpg", pages.urls.get(1));
        assertTrue(pages.atEnd);
    }

    @Test
    public void unreadableAnswerIsNoPages() {
        assertTrue(ChapterPages.parse("not json").urls.isEmpty());
        assertTrue(ChapterPages.parse(null).urls.isEmpty());
        assertFalse(ChapterPages.parse("{}").atEnd);
    }

    @Test
    public void thePageGetsACountNotTheAddresses() {
        String answer = ChapterPages.answer(ChapterPages.parse("{\"urls\":[\"https://a.example/p1.jpg\"],\"atEnd\":true}"));
        assertEquals("{\"count\":1,\"complete\":true}", answer);
    }
}
