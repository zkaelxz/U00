package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class BrowseCardsTest {
    @Test
    public void cardsKeepTheirOrderAndDropWhatIsNotAWebAddressOrHasNoTitle() {
        String json = "{\"shape\":\"series\",\"cards\":["
                + "{\"url\":\"https://a.example/series/one\",\"title\":\" One \",\"cover\":\"https://a.example/c1.png\",\"badge\":\"\"},"
                + "{\"url\":\"javascript:void(0)\",\"title\":\"Bad\",\"cover\":\"\",\"badge\":\"\"},"
                + "{\"url\":\"https://a.example/series/blank\",\"title\":\"  \",\"cover\":\"\",\"badge\":\"\"},"
                + "{\"url\":\"https://a.example/series/two\",\"title\":\"Two\",\"cover\":\"file:///x\",\"badge\":\"today\"}]}";
        BrowseCards.Page page = BrowseCards.parse(json);
        assertEquals(BrowseCards.SHAPE_SERIES, page.shape);
        assertEquals(2, page.cards.size());
        assertEquals("One", page.cards.get(0).title);
        assertEquals("https://a.example/c1.png", page.cards.get(0).cover);
        assertEquals("Two", page.cards.get(1).title);
        assertEquals("", page.cards.get(1).cover);
        assertEquals("today", page.cards.get(1).badge);
    }

    @Test
    public void unreadableAnswerIsAnEmptyPage() {
        assertTrue(BrowseCards.parse("not json").cards.isEmpty());
        assertTrue(BrowseCards.parse(null).cards.isEmpty());
        assertEquals("", BrowseCards.parse("{}").shape);
    }

    @Test
    public void sortWordIsReplacedWithoutTouchingTheRestOfTheAddress() {
        assertEquals("https://a.example/search?sort=updated",
                BrowseCards.withSort("https://a.example/search", "updated"));
        assertEquals("https://a.example/search?q=a%20b&sort=all",
                BrowseCards.withSort("https://a.example/search?sort=updated&q=a%20b#top", "all"));
        assertEquals("https://a.example/search?q=x", BrowseCards.withSort("https://a.example/search?sort=all&q=x", ""));
        assertEquals("https://a.example/search", BrowseCards.withSort("https://a.example/search?sort=all", ""));
    }

    @Test
    public void currentSortReadsTheWordOrEmpty() {
        assertEquals("updated", BrowseCards.currentSort("https://a.example/search?x=1&sort=updated#t"));
        assertEquals("", BrowseCards.currentSort("https://a.example/search"));
        assertEquals("", BrowseCards.currentSort("https://a.example/search?x=1"));
    }

    @Test
    public void cardsSurviveTheTripBackToAPage() {
        String json = "{\"shape\":\"toon\",\"cards\":[{\"url\":\"https://a.example/t/1\",\"title\":\"One\",\"cover\":\"https://a.example/c.png\",\"badge\":\"Updated today\"}]}";
        BrowseCards.Page back = BrowseCards.parse(BrowseCards.toJson(BrowseCards.parse(json)));
        assertEquals("toon", back.shape);
        assertEquals(1, back.cards.size());
        assertEquals("Updated today", back.cards.get(0).badge);
        assertEquals("https://a.example/c.png", back.cards.get(0).cover);
    }
}
