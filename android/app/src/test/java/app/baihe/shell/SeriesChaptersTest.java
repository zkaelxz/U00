package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class SeriesChaptersTest {
    @Test
    public void chaptersKeepTheirOrderAndDropWhatIsNotAWebAddressOrHasNoTitle() {
        String json = "{\"title\":\" Owl \",\"cover\":\"file:///x\",\"summary\":\"About\",\"total\":3,\"chapters\":["
                + "{\"url\":\"https://a.example/s/1\",\"title\":\"Ch. 2\",\"badge\":\"1 day ago\"},"
                + "{\"url\":\"javascript:void(0)\",\"title\":\"Bad\",\"badge\":\"\"},"
                + "{\"url\":\"https://a.example/s/0\",\"title\":\"  \",\"badge\":\"\"},"
                + "{\"url\":\"https://a.example/s/2\",\"title\":\"Ch. 1\",\"badge\":\"\"}]}";
        SeriesChapters.Series series = SeriesChapters.parse(json);
        assertEquals("Owl", series.title);
        assertEquals("", series.cover);
        assertEquals(3, series.total);
        assertEquals(2, series.chapters.size());
        assertEquals("Ch. 2", series.chapters.get(0).title);
        assertEquals("1 day ago", series.chapters.get(0).badge);
        assertEquals("Ch. 1", series.chapters.get(1).title);
    }

    @Test
    public void unreadableAnswerIsAnEmptySeries() {
        assertTrue(SeriesChapters.parse("not json").chapters.isEmpty());
        assertTrue(SeriesChapters.parse(null).chapters.isEmpty());
        assertEquals("", SeriesChapters.parse("{}").title);
    }

    @Test
    public void seriesSurvivesTheTripBackToAPage() {
        String json = "{\"title\":\"Owl\",\"cover\":\"https://a.example/c.png\",\"summary\":\"S\",\"total\":1,\"chapters\":[{\"url\":\"https://a.example/s/1\",\"title\":\"Ch. 1\",\"badge\":\"new\"}]}";
        SeriesChapters.Series back = SeriesChapters.parse(SeriesChapters.toJson(SeriesChapters.parse(json)));
        assertEquals("Owl", back.title);
        assertEquals("https://a.example/c.png", back.cover);
        assertEquals(1, back.chapters.size());
        assertEquals("new", back.chapters.get(0).badge);
    }
}
