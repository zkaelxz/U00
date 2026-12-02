package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import org.junit.Test;

public class GrabSiteListTest {
    private static GrabSiteList.Site site(String name, String lang, String type, String... labels) {
        return new GrabSiteList.Site(name, "https://" + name.toLowerCase().replace(' ', '-') + ".example/", lang, type, Arrays.asList(labels));
    }

    @Test
    public void aSiteSurvivesSavingAndLoadingWithItsLabels() {
        List<GrabSiteList.Site> back = GrabSiteList.parse(GrabSiteList.serialize(
                Arrays.asList(site("Site A", "ko", "manhwa", "Extension only", "Screenshot only"))));
        assertEquals(1, back.size());
        assertEquals("ko", back.get(0).lang);
        assertEquals("manhwa", back.get(0).type);
        assertEquals(Arrays.asList("Extension only", "Screenshot only"), back.get(0).labels);
    }

    @Test
    public void aListSavedBeforeTheNewFieldsStillLoads() {
        List<GrabSiteList.Site> old = GrabSiteList.parse("Site A\thttps://a.example/\nbad\tfile:///x\nno tab\n");
        assertEquals(1, old.size());
        assertEquals("", old.get(0).lang);
        assertTrue(old.get(0).labels.isEmpty());
    }

    @Test
    public void groupsRunKoreanJapaneseChineseEnglishThenByTypeAndName() {
        List<GrabSiteList.Group> groups = GrabSiteList.group(Arrays.asList(
                site("Zed", "en", "manga"), site("Beta", "ko", "manhwa"), site("Alpha", "ko", "novel"),
                site("Gamma", "zh", "manhua"), site("Delta", "ko", "manhwa"), site("Nowhere", "", "")));
        List<String> headings = new ArrayList<>();
        for (GrabSiteList.Group g : groups) headings.add(g.heading);
        assertEquals(Arrays.asList("Korean · Novels", "Korean · Manhwa", "Chinese · Manhua", "English · Manga", "Other"), headings);
        assertEquals("Beta", groups.get(1).sites.get(0).name);
        assertEquals("Delta", groups.get(1).sites.get(1).name);
    }

    @Test
    public void theLabelLineJoinsTheLabelsAndIsEmptyWithNone() {
        assertEquals("Extension only · Screenshot only", GrabSiteList.labelLine(site("A", "ko", "novel", "Extension only", "Screenshot only")));
        assertEquals("", GrabSiteList.labelLine(site("A", "ko", "novel")));
    }

    @Test
    public void aSeparatorInsideAFieldCannotSplitTheLine() {
        List<GrabSiteList.Site> back = GrabSiteList.parse(GrabSiteList.serialize(
                Arrays.asList(new GrabSiteList.Site("Odd\tname,\nhere", "https://a.example/", "ko", "novel", Arrays.asList("A,B")))));
        assertEquals(1, back.size());
        assertEquals("Odd name, here".replace(",", " ").replaceAll(" +", " "), back.get(0).name.replaceAll(" +", " "));
        assertEquals(Arrays.asList("A B"), back.get(0).labels);
    }
}
