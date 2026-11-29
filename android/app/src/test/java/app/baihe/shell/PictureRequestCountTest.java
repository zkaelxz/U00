package app.baihe.shell;

import static org.junit.Assert.assertEquals;

import org.junit.Test;

public class PictureRequestCountTest {
    @Test
    public void countsEachPicturePathOnceAndIgnoresOtherFiles() {
        PictureRequestCount.reset();
        PictureRequestCount.note("img.example.com", "/a/001.jpg");
        PictureRequestCount.note("IMG.example.com", "/a/001.jpg");
        PictureRequestCount.note("img.example.com", "/a/002.webp");
        PictureRequestCount.note("img.example.com", "/static/app.js");
        PictureRequestCount.note(null, "/a/003.png");
        assertEquals(2, PictureRequestCount.count());
        assertEquals("reader loaded 2 pictures", PictureRequestCount.describe());
    }

    @Test
    public void saysNothingWhenNoPictureWasRequested() {
        PictureRequestCount.reset();
        assertEquals("", PictureRequestCount.describe());
    }
}
