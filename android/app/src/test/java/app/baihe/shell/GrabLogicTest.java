package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import org.json.JSONArray;
import org.junit.Test;

import java.util.ArrayList;
import java.util.List;

public class GrabLogicTest {
    @Test
    public void serverFieldStartsWithGrabsOwnAddressElseStudiosHttpsOne() {
        assertEquals("https://grab.example.com", ServerAddress.serverFieldStart("https://grab.example.com", "https://studio.example.com"));
        assertEquals("https://studio.example.com", ServerAddress.serverFieldStart("", "https://Studio.example.com/some/page"));
        assertEquals("https://studio.example.com", ServerAddress.serverFieldStart(null, "studio.example.com"));
        // Grab sends its key over https only, so a plain-http Studio address is not offered.
        assertEquals("", ServerAddress.serverFieldStart("", "http://192.168.1.5:8600"));
        assertEquals("", ServerAddress.serverFieldStart("", null));
    }

    @Test
    public void serverMustBeHttpsAndKeepsOnlyTheOrigin() {
        assertEquals("https://baihe.example.com", ServerAddress.normalizeServer("baihe.example.com"));
        assertEquals("https://baihe.example.com:8443",
                ServerAddress.normalizeServer("https://Baihe.Example.com:8443/api?x=1"));
        assertNull(ServerAddress.normalizeServer("http://baihe.example.com"));
        assertNull(ServerAddress.normalizeServer("https://user:pw@baihe.example.com"));
        assertNull(ServerAddress.normalizeServer("javascript:alert(1)"));
        assertNull(ServerAddress.normalizeServer("  "));
    }

    @Test
    public void shellAddressAllowsCleartextOnlyOnPrivateHosts() {
        assertEquals("https://baihe.example.com", ServerAddress.shellAddress("baihe.example.com/x?y=1"));
        assertEquals("http://192.168.1.5:8600", ServerAddress.shellAddress("http://192.168.1.5:8600/"));
        assertEquals("http://100.101.2.3:8600", ServerAddress.shellAddress("http://100.101.2.3:8600"));
        assertNull(ServerAddress.shellAddress("http://baihe.example.com"));
        assertNull(ServerAddress.shellAddress("http://8.8.8.8"));
        assertNull(ServerAddress.shellAddress("http://172.32.0.1"));
        assertNull(ServerAddress.shellAddress("https://user:pw@192.168.1.5"));
        assertNull(ServerAddress.shellAddress("javascript:alert(1)"));
    }

    @Test
    public void onlyTheSavedOriginStaysInTheShell() {
        assertTrue(ServerAddress.sameOrigin("https://b.example", "https://B.example/#/sources"));
        assertFalse(ServerAddress.sameOrigin("https://b.example", "https://accounts.google.com/o/oauth2"));
        assertFalse(ServerAddress.sameOrigin("https://b.example", "http://b.example/"));
        assertFalse(ServerAddress.sameOrigin("https://b.example", "https://b.example:8443/"));
    }

    @Test
    public void addressBarLoadsOnlyWebPages() {
        assertEquals("https://site.example/a", ServerAddress.browsable("site.example/a"));
        assertEquals("http://site.example", ServerAddress.browsable("http://site.example"));
        assertNull(ServerAddress.browsable("file:///sdcard/x"));
        assertNull(ServerAddress.browsable("intent://x#Intent;end"));
        assertNull(ServerAddress.browsable("two words"));
    }

    @Test
    public void sourceLinkIsPublicHttpsWithoutQuery() {
        assertEquals("https://site.example/c/1", ServerAddress.publicSourceUrl("https://site.example/c/1?t=secret#x"));
        assertEquals("", ServerAddress.publicSourceUrl("http://site.example/c/1"));
        assertEquals("", ServerAddress.publicSourceUrl("https://192.168.1.5/c"));
        assertEquals("", ServerAddress.publicSourceUrl("https://nas.local/c"));
        assertEquals("", ServerAddress.publicSourceUrl("https://nas/c"));
        assertEquals("", ServerAddress.publicSourceUrl(null));
    }

    @Test
    public void sourceLinkAndCleartextShareOnePrivateNameList() {
        for (String suffix : new String[]{".local", ".lan", ".internal"}) {
            String host = "nas" + suffix;
            assertEquals("", ServerAddress.publicSourceUrl("https://" + host + "/c"));
            assertEquals("http://" + host, ServerAddress.shellAddress("http://" + host));
        }
        assertNull(ServerAddress.shellAddress("http://site.example"));
    }

    private static PageImage image(int n, int chars) {
        return new PageImage("p" + n, "", "image/png", "A".repeat(chars));
    }

    @Test
    public void batchesKeepOrderAndRespectTheServersCount() {
        List<PageImage> all = new ArrayList<>();
        for (int i = 0; i < 25; i++) all.add(image(i, 10));
        List<List<PageImage>> batches = Batches.plan(all, 12);
        assertEquals(3, batches.size());
        assertEquals(12, batches.get(0).size());
        assertEquals(1, batches.get(2).size());
        assertEquals("p24", batches.get(2).get(0).key);
    }

    @Test
    public void batchesCloseOnTheByteBudgetWithoutSplittingAnImage() {
        List<PageImage> all = new ArrayList<>();
        all.add(image(0, 30 * 1024 * 1024));
        all.add(image(1, 30 * 1024 * 1024));
        assertEquals(2, Batches.plan(all, 12).size());
        assertTrue(Batches.plan(new ArrayList<>(), 12).isEmpty());
    }

    @Test
    public void oversizedImagesAreRecognised() {
        assertTrue(Batches.tooLarge("A".repeat(17 * 1024 * 1024)));
        assertFalse(Batches.tooLarge("A".repeat(1024)));
    }

    @Test
    public void aSavedSendCountsPagesThatCameBackWithoutEnglish() throws Exception {
        org.json.JSONObject answer = new org.json.JSONObject("{\"pages\":["
                + "{\"untranslated_lines\":0,\"regions\":[{\"untranslated\":true,\"left_alone\":true}],\"notes\":[]},"
                + "{\"untranslated_lines\":2,\"notes\":[[\"info\",\"cover page\"],"
                + "[\"warning\",\"translation failed (the key was refused); the source text below was still read\"]]},"
                + "{\"regions\":[],\"notes\":[[\"warning\",\"no text found\"]]},"
                + "{\"untranslated_lines\":1},"
                + "{\"already_stored\":true,\"regions\":[{\"untranslated\":true}]},"
                + "{\"already_stored\":true,\"regions\":[{\"untranslated\":true,\"left_alone\":true},{}]}]}");
        assertEquals(3, BaiheClient.pagesWithoutEnglish(answer));
        assertEquals("translation failed (the key was refused); the source text below was still read",
                BaiheClient.englishProblem(answer));
        org.json.JSONObject fine = new org.json.JSONObject("{\"pages\":[{\"regions\":[{}]}],\"stored\":1}");
        assertEquals(0, BaiheClient.pagesWithoutEnglish(fine));
        assertEquals("", BaiheClient.englishProblem(fine));
        assertEquals(0, BaiheClient.pagesWithoutEnglish(new org.json.JSONObject()));
    }

    @Test
    public void refusalShowsTheServersTextNotTheRawBody() {
        assertEquals("no such drama", BaiheClient.refusalText(404, "{\"error\":\"no such drama\"}"));
        assertEquals(BaiheClient.TOKEN_HELP, BaiheClient.refusalText(401, "<html>secret</html>"));
        assertEquals(BaiheClient.TOKEN_HELP, BaiheClient.refusalText(401,
                "{\"error\":{\"code\":\"unauthenticated\",\"message\":\"Authentication required.\"}}"));
        assertEquals("Not allowed.", BaiheClient.refusalText(403,
                "{\"error\":{\"code\":\"forbidden\",\"message\":\"Not allowed.\"}}"));
        assertEquals("Baihe refused the request (500).", BaiheClient.refusalText(500, ""));
    }

    @Test
    public void bridgeIgnoresImagesWithoutTheGrabSecret() {
        final List<PageImage> got = new ArrayList<>();
        GrabBridge bridge = new GrabBridge(new GrabBridge.Listener() {
            public void onBegin(List<String> titles, int count, JSONArray chapters, String next) {}

            public void onDone(List<PageImage> images, int unreadable, boolean truncated) {
                got.addAll(images);
            }

            public void onText(String text) {}
        });
        bridge.start("secret");
        bridge.begin("secret", "{\"titles\":[\"T\"],\"count\":2}");
        bridge.image("wrong", "p0", "", "image/png", "AAAA");
        bridge.image("secret", "p1", "", "text/html", "BBBB");
        bridge.done("wrong");
        assertTrue(got.isEmpty());
        bridge.done("secret");
        assertEquals(1, got.size());
        assertEquals("image/jpeg", got.get(0).contentType);
        bridge.image("secret", "p2", "", "image/png", "CCCC");
        bridge.done("secret");
        assertEquals(1, got.size());
    }

    @Test
    public void bridgeAnswersSnapshotRequestsOnlyForTheRunningGrabAndSaneValues() {
        final List<String> asked = new ArrayList<>();
        GrabBridge bridge = new GrabBridge(new GrabBridge.Listener() {
            public void onBegin(List<String> titles, int count, JSONArray chapters, String next) {}

            public void onDone(List<PageImage> images, int unreadable, boolean truncated) {}

            public void onText(String text) {}

            public void onSnap(String id, String key, double left, double top, double width, double height, double viewWidth, boolean accept) {
                asked.add("snap " + id + " " + key);
            }

            public void onStitch(String id, String key) {
                asked.add("stitch " + id + " " + key);
            }
        });
        bridge.start("secret");
        bridge.snap("secret", "s1", "p1", 0, 0, 400, 800, 412, false);
        assertTrue(asked.isEmpty());
        bridge.begin("secret", "{\"titles\":[\"T\"],\"count\":2}");
        bridge.snap("wrong", "s2", "p1", 0, 0, 400, 800, 412, false);
        bridge.snap("secret", "x'); steal();//", "p1", 0, 0, 400, 800, 412, false);
        bridge.snap("secret", "s3", "p1", 0, 0, 400, 800, 0, false);
        bridge.snap("secret", "s4", "p1", 0, 0, 400, 800, 412, false);
        bridge.stitch("secret", "s5", "p7");
        bridge.stitch("secret", "s6", "p7'); x(");
        bridge.stitch("wrong", "s7", "p7");
        assertEquals(java.util.Arrays.asList("snap s4 p1", "stitch s5 p7"), asked);
    }

    @Test
    public void stripsLeftByAFailedPageAreNeverJoinedOntoTheNextOne() {
        PageStrips<String> strips = new PageStrips<>();
        strips.add("p1", "a");
        strips.add("p1", "b");
        // Page p1 failed before it was joined; p2 starts with its own first strip.
        strips.add("p2", "c");
        assertEquals(java.util.Collections.singletonList("c"), strips.take("p2"));
        assertTrue(strips.take("p2").isEmpty());
        // A join for a page other than the one held gets nothing, and empties the buffer.
        strips.add("p3", "d");
        assertTrue(strips.take("p4").isEmpty());
        assertTrue(strips.take("p3").isEmpty());
        // A finished or cancelled grab clears whatever was held.
        strips.add("p5", "e");
        strips.clear();
        assertTrue(strips.take("p5").isEmpty());
    }

    @Test
    public void whyPagesWereNotPhotographedIsCountedAndOnlyShortWordsAreKept() {
        GrabBridge bridge = new GrabBridge(new GrabBridge.Listener() {
            public void onBegin(List<String> titles, int count, JSONArray links, String next) {}
            public void onDone(List<PageImage> images, int unreadable, boolean truncated) {}
            public void onText(String text) {}
        });
        bridge.start("secret");
        bridge.why("secret", "off screen");
        bridge.why("secret", "off screen");
        bridge.why("secret", "kept moving");
        bridge.why("secret", "x'); evil(");
        bridge.why("wrong", "photo failed");
        assertEquals("kept moving 1, off screen 2", bridge.skipReasons());
    }

    @Test
    public void picturesLeftOutBeforeReadingAreNamedAndBadCountsAreIgnored() {
        GrabBridge bridge = new GrabBridge(new GrabBridge.Listener() {
            public void onBegin(List<String> titles, int count, JSONArray links, String next) {}
            public void onDone(List<PageImage> images, int unreadable, boolean truncated) {}
            public void onText(String text) {}
        });
        bridge.start("secret");
        assertEquals("", bridge.leftOutNote());
        bridge.leftOut("wrong", 5, 5);
        bridge.leftOut("secret", -1, 2);
        assertEquals("", bridge.leftOutNote());
        bridge.leftOut("secret", 28, 3);
        assertEquals("28 not drawn yet, 3 dropped by shape", bridge.leftOutNote());
        bridge.shapeSizes("wrong", "1x1");
        bridge.shapeSizes("secret", "<script>");
        assertEquals("28 not drawn yet, 3 dropped by shape", bridge.leftOutNote());
        bridge.shapeSizes("secret", "1152x1152, ?");
        assertEquals("28 not drawn yet, 3 dropped by shape (1152x1152, ?)", bridge.leftOutNote());
        bridge.start("secret");
        assertEquals("", bridge.leftOutNote());
    }

    @Test
    public void aStripTakenWhileThePageMovedCanBeRemovedAlone() {
        PageStrips<String> strips = new PageStrips<>();
        strips.add("p1", "a");
        strips.add("p1", "b");
        assertEquals("b", strips.removeLast("p1"));
        assertNull(strips.removeLast("p2"));
        assertEquals(java.util.Collections.singletonList("a"), strips.take("p1"));
        assertNull(strips.removeLast("p1"));
    }

    @Test
    public void aPageNotDrawnYetIsToldFromARealOne() {
        int[] flat = new int[256];
        java.util.Arrays.fill(flat, 255);
        assertTrue(StripCheck.looksBlank(flat));
        flat[100] = 249;
        assertTrue(StripCheck.looksBlank(flat));
        flat[101] = 120;
        assertFalse(StripCheck.looksBlank(flat));
        assertFalse(StripCheck.looksBlank(new int[0]));
        assertFalse(StripCheck.looksBlank(null));
    }

    @Test
    public void bilibiliMangaOpensAsItsDesktopPage() {
        assertEquals("https://manga.bilibili.com/mc1234/567890?from=x",
                DesktopSite.rewrite("https://manga.bilibili.com/m/mc1234/567890?from=x"));
        assertEquals("https://manga.bilibili.com/mc1/2", DesktopSite.rewrite("https://manga.bilibili.com/mc1/2"));
        assertEquals("https://manga.bilibili.com/detail/mc5", DesktopSite.rewrite("https://manga.bilibili.com/detail/mc5"));
        assertEquals(null, DesktopSite.rewrite("https://example.com/m/mc1/2"));
        assertEquals(null, DesktopSite.rewrite("https://manga.bilibili.com.evil.example/m/mc1/2"));
        assertEquals(null, DesktopSite.rewrite(null));
    }

    @Test
    public void hostShownIsTheOneTheTokenWillGoTo() {
        assertEquals("baihe.example.com:8443", ServerAddress.hostOf("https://baihe.example.com:8443"));
        assertEquals("baihe.example.com", ServerAddress.hostOf(ServerAddress.normalizeServer("https://baihe.example.com/x")));
    }

    @Test
    public void grabFollowsStudioOnlyWithAKeyToAnHttpsAddressItIsNotAlreadyOn() {
        assertEquals("https://new.example", ServerAddress.grabMoveTarget("https://new.example", "https://old.example", "key"));
        assertNull(ServerAddress.grabMoveTarget("https://new.example", "https://old.example", ""));
        assertNull(ServerAddress.grabMoveTarget("https://new.example", "https://old.example", null));
        assertNull(ServerAddress.grabMoveTarget("https://old.example", "https://old.example", "key"));
        assertNull(ServerAddress.grabMoveTarget("http://192.168.1.5:8600", "https://old.example", "key"));
    }

    @Test
    public void aSavedTokenIsNeverCarriedToAnotherServer() {
        assertEquals("new", ServerAddress.tokenToCheck(" new ", "old", "https://a.example", "https://a.example"));
        assertEquals("old", ServerAddress.tokenToCheck("", "old", "https://a.example", "https://a.example"));
        assertEquals("", ServerAddress.tokenToCheck("", "old", "https://evil.example", "https://a.example"));
        assertEquals("", ServerAddress.tokenToCheck(null, null, "https://a.example", ""));
    }

    @Test
    public void capsKeepThePhoneInsideItsMemory() {
        assertEquals(24L * 1024 * 1024, GrabBridge.MAX_TOTAL_BASE64_CHARS);
        assertEquals(16L * 1024 * 1024, Batches.MAX_BATCH_BASE64_CHARS);
        // The largest allowed image still fits one batch on its own.
        assertTrue(Batches.MAX_IMAGE_BYTES * 4 / 3 <= Batches.MAX_BATCH_BASE64_CHARS);
        List<PageImage> all = new ArrayList<>();
        for (int i = 0; i < 3; i++) all.add(image(i, 10 * 1024 * 1024));
        assertEquals(3, Batches.plan(all, 12).size());
    }

    @Test
    public void bridgeStopsCollectingPastTheTotalCap() {
        final boolean[] cut = {false};
        final int[] kept = {0};
        GrabBridge bridge = new GrabBridge(new GrabBridge.Listener() {
            public void onBegin(List<String> titles, int count, JSONArray chapters, String next) {}

            public void onDone(List<PageImage> images, int unreadable, boolean truncated) {
                kept[0] = images.size();
                cut[0] = truncated;
            }

            public void onText(String text) {}
        });
        bridge.start("n");
        bridge.begin("n", "{\"titles\":[],\"count\":3}");
        String big = "A".repeat(10 * 1024 * 1024);
        for (int i = 0; i < 3; i++) bridge.image("n", "p" + i, "", "image/png", big);
        bridge.done("n");
        assertEquals(2, kept[0]);
        assertTrue(cut[0]);
    }

    @Test
    public void onlyImagesFromContentUrisAreAccepted() {
        assertTrue(SharedImages.isImageType("image/jpeg"));
        assertTrue(SharedImages.isImageType("IMAGE/PNG"));
        assertFalse(SharedImages.isImageType("text/plain"));
        assertFalse(SharedImages.isImageType(null));
        assertTrue(SharedImages.isReadableScheme("content"));
        assertFalse(SharedImages.isReadableScheme("file"));
        assertFalse(SharedImages.isReadableScheme(null));
    }

    @Test
    public void sharedImagesAreCappedByCountAndTotalSize() {
        List<Integer> many = new ArrayList<>();
        for (int i = 0; i < 150; i++) many.add(i);
        assertEquals(SharedImages.MAX_IMAGES, SharedImages.limit(many).size());
        assertEquals(0, (int) SharedImages.limit(many).get(0));
        assertTrue(SharedImages.fitsTotal(0, SharedImages.MAX_TOTAL_BASE64_CHARS));
        assertFalse(SharedImages.fitsTotal(SharedImages.MAX_TOTAL_BASE64_CHARS, 1));
    }

    @Test
    public void nextChapterStaysOnTheSameSite() {
        String here = "https://www.site.example/c/1";
        assertEquals("https://site.example/c/2", ServerAddress.nextChapterUrl(here, "https://site.example/c/2"));
        assertNull(ServerAddress.nextChapterUrl(here, "https://other.example/c/2"));
        assertNull(ServerAddress.nextChapterUrl(here, "https://site.example/c/1"));
        assertNull(ServerAddress.nextChapterUrl(here, "javascript:alert(1)"));
        assertNull(ServerAddress.nextChapterUrl(here, "https://u:p@site.example/c/2"));
        assertNull(ServerAddress.nextChapterUrl(here, ""));
        assertNull(ServerAddress.nextChapterUrl("", "https://site.example/c/2"));
    }

    @Test
    public void linksFromTheShellOpenInGrabExceptGoogle() {
        assertTrue(ServerAddress.opensInGrab("https://comic.example/c/1"));
        assertFalse(ServerAddress.opensInGrab("https://accounts.google.com/o/oauth2"));
        assertFalse(ServerAddress.opensInGrab("file:///sdcard/x"));
        assertFalse(ServerAddress.opensInGrab("intent://x#Intent;end"));
    }

    @Test
    public void quickReadKeepsOnlyServerJpegPagesInOrder() throws Exception {
        String jpeg = "data:image/jpeg;base64,/9j/";
        org.json.JSONObject answer = new org.json.JSONObject()
                .put("pages", new org.json.JSONArray()
                        .put(new org.json.JSONObject().put("typeset_image", jpeg))
                        .put(new org.json.JSONObject().put("typeset", false))
                        .put(new org.json.JSONObject().put("typeset_image", "data:text/html;base64,AAAA"))
                        .put(new org.json.JSONObject().put("typeset_image", "data:image/jpeg;base64,!!!"))
                        .put(new org.json.JSONObject().put("typeset_image", jpeg)));
        List<byte[]> pages = QuickRead.typesetPages(answer);
        assertEquals(2, pages.size());
        assertEquals((byte) 0xFF, pages.get(0)[0]);
        assertEquals(0, QuickRead.typesetPages(new org.json.JSONObject()).size());
    }

    @Test
    public void quickReadSummaryNamesWhatHappened() {
        assertEquals("Opened 3 of 4 pages", QuickRead.summary(3, 4, ""));
        assertEquals("Nothing could be translated and redrawn on this page. The monthly cap is spent.",
                QuickRead.summary(0, 2, "The monthly cap is spent."));
    }

    @Test
    public void quickReadSummaryNamesEveryFailedPage() {
        java.util.SortedMap<Integer, String> failed = new java.util.TreeMap<>();
        assertEquals("Cancelled", QuickRead.withFailedPages("Cancelled", failed));
        failed.put(7, "the page could not be processed");
        failed.put(3, "the page was blank (the reader had not drawn it yet)");
        assertEquals("Pages not opened: 3 (the page was blank (the reader had not drawn it yet)); "
                + "7 (the page could not be processed)", QuickRead.withFailedPages("", failed));
        for (int i = 10; i < 22; i++) failed.put(i, "x");
        assertTrue(QuickRead.withFailedPages("", failed).endsWith("; and 4 more"));
    }

    @Test
    public void aPagesGapsAreItsUntranslatedRegionsAndWarnings() throws Exception {
        org.json.JSONArray regions = new org.json.JSONArray()
                .put(new org.json.JSONObject().put("untranslated", true))
                .put(new org.json.JSONObject().put("untranslated", false));
        org.json.JSONArray notes = new org.json.JSONArray()
                .put(new org.json.JSONArray().put("info").put("fine"))
                .put(new org.json.JSONArray().put("warning").put("the redraw failed"));
        assertEquals(2, QuickRead.gaps(new org.json.JSONObject().put("regions", regions).put("notes", notes)));
        assertEquals(0, QuickRead.gaps(new org.json.JSONObject().put("regions", new org.json.JSONArray())));
        // An old sidecar ("{}") gives nothing to compare a redo with.
        assertEquals(-1, QuickRead.gaps(new org.json.JSONObject()));
    }

    @Test
    public void aPictureWithOnlyAnAddressNeedsDownloading() {
        assertTrue(new PageImage("p0", "https://cdn.example/1.jpg", "image/jpeg", "").needsDownload());
        assertFalse(new PageImage("p1", "https://cdn.example/2.jpg", "image/jpeg", "AAAA").needsDownload());
        assertFalse(new PageImage("p2", "", "image/png", "").needsDownload());
    }

    @Test
    public void quickReadNamesTheFirstWarningOfAPageWithNothingToShow() throws Exception {
        org.json.JSONObject answer = new org.json.JSONObject().put("pages", new org.json.JSONArray()
                .put(new org.json.JSONObject().put("notes", new org.json.JSONArray()
                        .put(new org.json.JSONArray().put("info").put("fine"))
                        .put(new org.json.JSONArray().put("warning").put("no translation engine is set")))));
        assertEquals("no translation engine is set", QuickRead.firstWarning(answer));
        assertEquals("", QuickRead.firstWarning(new org.json.JSONObject()));
    }

    @Test
    public void imageFetchRefusesPrivateAddressesAndScopesCookiesAndReferer() throws Exception {
        for (String ip : new String[] {"127.0.0.1", "192.168.1.5", "10.0.0.2", "169.254.169.254", "100.64.0.1", "0.0.0.0", "fd00::1"}) {
            assertFalse(ip, ImageFetch.isPublic(java.net.InetAddress.getByName(ip)));
        }
        assertTrue(ImageFetch.isPublic(java.net.InetAddress.getByName("93.184.216.34")));
        assertTrue(ImageFetch.sameSite("www.site.com", "cdn.site.com"));
        assertFalse(ImageFetch.sameSite("www.site.com", "evil.example"));
        java.net.URL page = new java.net.URL("https://www.site.com/ch/1?x=2#top");
        assertEquals("https://www.site.com/ch/1?x=2", ImageFetch.refererFor(page, new java.net.URL("https://www.site.com/a.jpg")));
        assertEquals("https://www.site.com/", ImageFetch.refererFor(page, new java.net.URL("https://cdn.other.net/a.jpg")));
        assertNull(ImageFetch.refererFor(page, new java.net.URL("http://cdn.other.net/a.jpg")));
    }

    @Test
    public void onlyACleanSuccessFadesAndFailuresStayOnScreen() {
        assertEquals(GrabUi.Kind.OK, GrabUi.kindOf("Sent 12 pages", true));
        assertEquals(GrabUi.Kind.OK, GrabUi.kindOf("Opened 5 of 5 pages", false));
        assertEquals(GrabUi.Kind.INFO, GrabUi.kindOf("Sent 9 pages. Not sent: 3", true));
        assertEquals(GrabUi.Kind.INFO, GrabUi.kindOf("Sent 9 pages to Owl. 9 pages saved without English", true));
        assertEquals(GrabUi.Kind.BAD, GrabUi.kindOf("Could not read the pages.", false));
    }


    @Test
    public void quickReadSessionGrowsAndStopsWhenTheReaderCloses() {
        QuickReadSession.begin();
        assertFalse(QuickReadSession.isComplete());
        QuickReadSession.add("page-000.jpg");
        QuickReadSession.add("page-001.jpg");
        assertEquals(2, QuickReadSession.snapshot().size());
        QuickReadSession.finish();
        assertTrue(QuickReadSession.isComplete());
        QuickReadSession.abandon();
        assertTrue(QuickReadSession.isAbandoned());
        assertEquals(0, QuickReadSession.snapshot().size());
    }

    @Test
    public void cancellingKeepsReadPagesAndTellsTheGrabToStop() {
        QuickReadSession.begin();
        QuickReadSession.add("page-000.jpg");
        boolean[] stopped = {false};
        QuickReadSession.onCancel(() -> stopped[0] = true);
        QuickReadSession.cancel();
        assertTrue(stopped[0]);
        assertTrue(QuickReadSession.isAbandoned());
        assertTrue(QuickReadSession.isComplete());
        assertEquals(1, QuickReadSession.snapshot().size());
        QuickReadSession.onCancel(null);
    }

    @Test
    public void aChapterSplitInPartsIsRecognisedFromItsTitle() {
        int[] part = ServerAddress.partOf(java.util.Arrays.asList("A", "第112話(1/2)"));
        assertEquals(1, part[0]);
        assertEquals(2, part[1]);
        assertEquals(2, ServerAddress.partOf(java.util.Arrays.asList("第5話（2／3）"))[0]);
        assertNull(ServerAddress.partOf(java.util.Arrays.asList("Chapter 5", "Title 2024/05")));
    }

    @Test
    public void aPageWithNoRedrawFallsBackToThePictureThePhoneSent() {
        String data = java.util.Base64.getEncoder().encodeToString(new byte[] {1, 2, 3});
        List<PageImage> batch = new ArrayList<>();
        batch.add(new PageImage("a", "u1", "image/png", data));
        batch.add(new PageImage("b", "u2", "image/png", ""));
        assertEquals(3, QuickRead.original(batch, "a").length);
        assertNull(QuickRead.original(batch, "b"));
        assertNull(QuickRead.original(batch, "missing"));
        assertNull(QuickRead.original(batch, ""));
    }

    @Test
    public void aPictureOnlyThePcDownloadedIsFetchedByAddressForItsOriginal() {
        List<PageImage> batch = new ArrayList<>();
        batch.add(new PageImage("a", "https://img.example/a.jpg", "image/jpeg", "", true));
        batch.add(new PageImage("b", "https://img.example/b.jpg", "image/jpeg", "AQID"));
        batch.add(new PageImage("c", "", "image/jpeg", ""));
        List<String> none = new ArrayList<>();
        assertEquals("https://img.example/a.jpg", QuickRead.addressSlices(batch, "a", none).get(0).url);
        assertNull(QuickRead.addressSlices(batch, "b", none));
        assertNull(QuickRead.addressSlices(batch, "c", none));
        assertNull(QuickRead.addressSlices(batch, "missing", none));
    }

    @Test
    public void aJoinedChunksArtCoversEverySliceTheServerJoinedIntoIt() {
        List<PageImage> batch = new ArrayList<>();
        batch.add(new PageImage("s1", "https://img.example/1.jpg", "image/jpeg", "AQID"));
        batch.add(new PageImage("s2", "https://img.example/2.jpg", "image/jpeg", ""));
        batch.add(new PageImage("s3", "https://img.example/3.jpg", "image/jpeg", ""));
        batch.add(new PageImage("s4", "", "image/jpeg", ""));
        List<String> merged = java.util.Arrays.asList("s3", "s2");
        List<PageImage> slices = QuickRead.slices(batch, "s1", merged);
        assertEquals(3, slices.size());
        // The server's own order: the chunk's key, then the merged keys as listed.
        assertEquals("s1", slices.get(0).key);
        assertEquals("s3", slices.get(1).key);
        assertEquals("s2", slices.get(2).key);
        assertEquals(3, QuickRead.addressSlices(batch, "s1", merged).size());
        // A slice with neither bytes nor an address would shift the art against the redraw.
        assertNull(QuickRead.addressSlices(batch, "s1", java.util.Arrays.asList("s2", "s4")));
        assertNull(QuickRead.addressSlices(batch, "s1", java.util.Arrays.asList("s2", "gone")));
    }

    @Test
    public void theClosingLineSaysWhatTheLinkCostWithoutAMadeUpSpeed() {
        UploadStats stats = new UploadStats();
        assertEquals("", stats.describe());
        stats.add(2L * 1048576, 4_000);
        stats.add(2L * 1048576, 8_000);
        assertEquals("sent 4.0 MB in 2 requests, PC first answer 6 s after", stats.describe());
        assertFalse(stats.describe().contains("KB/s"));
    }

    private static java.util.SortedSet<Integer> pages(Integer... numbers) {
        return new java.util.TreeSet<>(java.util.Arrays.asList(numbers));
    }

    @Test
    public void aChapterThatLostPagesIsNeverReportedAsAQuietSuccess() {
        String line = QuickRead.incomplete(35, 53, pages(3, 9, 10), 18);
        assertTrue(line, line.startsWith("INCOMPLETE: 35 of 53 pages"));
        assertTrue(line, line.contains("pictures 3, 9, 10"));
    }

    @Test
    public void aChapterWithEveryPageSaysNothingIsMissing() {
        assertEquals("", QuickRead.incomplete(53, 53, pages(), 0));
    }

    @Test
    public void unreadablePicturesWithNoNamedPageStillMakeItIncomplete() {
        String line = QuickRead.incomplete(4, 5, pages(), 1);
        assertTrue(line, line.startsWith("INCOMPLETE: 4 of 5 pages"));
        assertTrue(line, line.contains("1 picture could not be read"));
    }

    @Test
    public void aLongMissingListNamesTheFirstFewAndCountsTheRest() {
        Integer[] many = new Integer[20];
        for (int i = 0; i < many.length; i++) many[i] = i + 1;
        String line = QuickRead.incomplete(0, 20, pages(many), 20);
        assertTrue(line, line.contains("and 8 more"));
    }

    @Test
    public void theBridgeNamesEverySkippedPageByItsNumberAndForgetsThemOnTheNextGrab() {
        GrabBridge bridge = new GrabBridge(new GrabBridge.Listener() {
            public void onBegin(List<String> titles, int count, JSONArray chapters, String next) {}

            public void onDone(List<PageImage> images, int unreadable, boolean truncated) {}

            public void onText(String text) {}
        });
        bridge.start("secret");
        bridge.begin("secret", "{\"titles\":[\"T\"],\"count\":5}");
        bridge.skipped("secret", "p2");
        bridge.skipped("secret", "p0");
        bridge.skipped("wrong", "p4");
        bridge.skipped("secret", "bad key");
        assertEquals(pages(1, 3), bridge.missingPages());
        bridge.start("again");
        bridge.begin("again", "{\"titles\":[\"T\"],\"count\":1}");
        assertTrue(bridge.missingPages().isEmpty());
    }

    @Test
    public void onlyWidePicturesAreScaledDownBeforeAnUpload() {
        assertEquals(ImageShrink.MAX_WIDTH, ImageShrink.targetWidth(3000));
        assertEquals(0, ImageShrink.targetWidth(ImageShrink.MAX_WIDTH));
        assertEquals(0, ImageShrink.targetWidth(900));
    }

    @Test
    public void wifiUploadsSendThePicturesUntouched() {
        List<PageImage> batch = java.util.Collections.singletonList(
                new PageImage("k", "u", "image/png", "A".repeat(ImageShrink.SMALL_BASE64_CHARS + 1)));
        assertTrue(ImageShrink.forUpload(batch, true) == batch);
    }

    @Test
    public void smallPicturesAreSentAsTheyAre() {
        PageImage small = new PageImage("k", "u", "image/png", "AAAA");
        assertFalse(ImageShrink.worthShrinking(small));
        assertTrue(ImageShrink.forUpload(small) == small);
    }

    @Test
    public void onlyClearNonPagesAreLeftOutOfAnUpload() {
        int[] w = {844, 844, 844, 844, 844, 300, 1600, 0};
        int[] h = {1200, 1200, 1200, 1200, 1200, 420, 1200, 0};
        boolean[] keep = PageFilter.keep(w, h);
        assertTrue(keep[0] && keep[4]);
        assertFalse(keep[5]);
        assertTrue(keep[6]);
        assertTrue(keep[7]);
        boolean[] few = PageFilter.keep(new int[] {844, 300}, new int[] {1200, 420});
        assertTrue(few[0] && few[1]);
    }

    @Test
    public void theFirstRequestCarriesOnePicture() {
        List<PageImage> images = new ArrayList<>();
        for (int i = 0; i < 5; i++) images.add(new PageImage("k" + i, "u", "image/png", "AAAA"));
        List<List<PageImage>> plan = Batches.plan(images, 2, 1);
        assertEquals(1, plan.get(0).size());
        assertEquals(2, plan.get(1).size());
        assertEquals(5, plan.get(0).size() + plan.get(1).size() + plan.get(2).size());
    }

    @Test
    public void onlyPicturesWithAWebAddressAreLeftToThePcToDownload() {
        List<PageImage> batch = new ArrayList<>();
        batch.add(new PageImage("a", "https://cdn.example/1.jpg", "image/jpeg", ""));
        batch.add(new PageImage("b", "", "image/png", "AAAA"));
        List<PageImage> marked = PcFetch.mark(batch);
        assertTrue(marked.get(0).fetchFirst);
        assertFalse(marked.get(1).fetchFirst);
        List<PageImage> none = new ArrayList<>();
        none.add(new PageImage("c", "data:image/png;base64,AAAA", "image/png", "AAAA"));
        assertNull(PcFetch.mark(none));
    }

    @Test
    public void picturesThePcCouldNotFetchAreTheOnesSentFromThePhone() throws Exception {
        List<PageImage> batch = new ArrayList<>();
        batch.add(new PageImage("a", "https://cdn.example/1.jpg", "image/jpeg", ""));
        batch.add(new PageImage("b", "https://cdn.example/2.jpg", "image/jpeg", ""));
        batch.add(new PageImage("c", "https://cdn.example/3.jpg", "image/jpeg", ""));
        JSONArray unfetched = new JSONArray("[{\"key\":\"c\",\"reason\":\"blocked\"},{\"key\":\"a\",\"reason\":\"missing\"}]");
        List<PageImage> again = PcFetch.unfetched(batch, unfetched);
        assertEquals(2, again.size());
        assertEquals("a", again.get(0).key);
        assertEquals("c", again.get(1).key);
        assertTrue(PcFetch.unfetched(batch, null).isEmpty());
    }

    @Test
    public void bridgeHandsOverANovelChapterOnlyWhenNoPicturesCame() {
        final List<String> texts = new ArrayList<>();
        final int[] pictureRuns = {0};
        GrabBridge bridge = new GrabBridge(new GrabBridge.Listener() {
            public void onBegin(List<String> titles, int count, JSONArray chapters, String next) {}

            public void onDone(List<PageImage> images, int unreadable, boolean truncated) {
                pictureRuns[0]++;
            }

            public void onText(String text) {
                texts.add(text);
            }
        });
        bridge.start("n");
        bridge.begin("n", "{\"titles\":[],\"count\":0}");
        bridge.text("wrong", "ignored");
        bridge.text("n", "第一章\n正文");
        bridge.done("n");
        assertEquals(1, texts.size());
        assertEquals("第一章\n正文", texts.get(0));
        assertEquals(0, pictureRuns[0]);
        bridge.start("m");
        bridge.begin("m", "{\"titles\":[],\"count\":1}");
        bridge.text("m", "prose");
        bridge.image("m", "p0", "", "image/png", "AAAA");
        bridge.done("m");
        assertEquals(1, texts.size());
        assertEquals(1, pictureRuns[0]);
    }

    @Test
    public void aRunCanAskForTheLastChapterInsteadOfANumber() {
        assertFalse(GrabQueue.untilEnd(GrabQueue.MAX_CHAPTERS));
        assertTrue(GrabQueue.untilEnd(GrabQueue.UNTIL_END));
        // Counting down from the sentinel still reads as "to the end" for hundreds of chapters.
        assertTrue(GrabQueue.untilEnd(GrabQueue.UNTIL_END - 100));
        assertEquals("to the last chapter", GrabQueue.chaptersLabel(GrabQueue.UNTIL_END));
        assertEquals("1 chapter", GrabQueue.chaptersLabel(1));
        assertEquals("5 chapters", GrabQueue.chaptersLabel(5));
    }

    @Test
    public void aQueuedRunToTheEndSurvivesBeingSavedAndReloaded() {
        List<GrabQueue.Item> queue = new ArrayList<>();
        queue.add(new GrabQueue.Item("https://a.example.com/c/1", GrabQueue.UNTIL_END, "A"));
        queue.add(new GrabQueue.Item("https://www.b.example.org/c/9", 2, "B"));
        List<GrabQueue.Item> back = GrabQueue.parseQueue(GrabQueue.queueJson(queue));
        assertEquals(GrabQueue.UNTIL_END, back.get(0).chapters);
        assertEquals("b.example.org", GrabQueue.siteOf(back.get(1).url));
        assertEquals("a.example.com", GrabQueue.siteOf(back.get(0).url));
    }

    @Test
    public void aRunToTheEndStopsAtAChapterAnEarlierRunSent() {
        List<GrabQueue.Done> history = new ArrayList<>();
        history.add(new GrabQueue.Done(1, "Ch 5", "Sent 12 pages", "https://a.example.com/c/5/", false));
        history.add(new GrabQueue.Done(2, "Ch 6", "Cancelled.", "https://a.example.com/c/6", false));
        java.util.Set<String> done = SeriesRun.doneKeys(SeriesRun.withDone("", "https://a.example.com/c/7"));
        assertTrue(SeriesRun.alreadyDone("https://www.a.example.com/c/5?x=1", done, history));
        assertFalse(SeriesRun.alreadyDone("https://a.example.com/c/6", done, history));
        assertTrue(SeriesRun.alreadyDone("https://a.example.com/c/7", done, history));
        assertFalse(SeriesRun.alreadyDone("https://a.example.com/c/8", done, history));
        assertFalse(SeriesRun.alreadyDone("", done, history));
    }

    @Test
    public void novelHeadingPrefersOneThatNamesAChapterNumber() {
        List<String> titles = new ArrayList<>();
        titles.add("Book");
        titles.add("第12章 重逢");
        titles.add("Book 第12章");
        assertEquals("第12章 重逢", new GrabBridge.PageMeta(titles, "", "", "").chapterHeading("Book"));
        List<String> plain = new ArrayList<>();
        plain.add("Book");
        plain.add("Night rain");
        assertEquals("Night rain", new GrabBridge.PageMeta(plain, "", "", "").chapterHeading("Night rain"));
        assertEquals("fallback", GrabBridge.PageMeta.NONE.chapterHeading("fallback"));
    }

    @Test
    public void aStripSmallerThanAskedOrStartingLeftOfTheScreenIsClipped() {
        assertFalse(StripCheck.clipped(0, 800, 1600, 800, 1600, 2.0));
        assertFalse(StripCheck.clipped(0, 800, 1600, 799, 1598, 2.0));
        assertFalse(StripCheck.clipped(0, 1080, 2400, 1080, 2388, 2.628));
        assertFalse(StripCheck.clipped(0, 400, 800, 400, 799, 0.5));
        assertFalse(StripCheck.clipped(0, 1080, 2400, 1074, 2400, 2.628));
        assertTrue(StripCheck.clipped(0, 1080, 2400, 1080, 2300, 2.628));
        assertTrue(StripCheck.clipped(0, 800, 1600, 800, 1500, 2.0));
        assertTrue(StripCheck.clipped(0, 800, 1600, 700, 1600, 2.0));
        assertTrue(StripCheck.clipped(-10, 800, 1600, 800, 1600, 2.0));
    }

    @Test
    public void pageShapeNoteNamesOnlyPagesWhoseJoinedShapeDiffersFromTheirCanvas() {
        PageShapeNote note = new PageShapeNote();
        assertEquals("", note.text());
        note.record("p0", "411,1150,760,2.63,2.63|0+760,0+390", 1081, 3025);
        assertEquals("all 1 photographed pages match their canvas", note.text());
        note.record("p1", "411,1150,760,2.63,2.60|0+760,0+390", 1081, 2840);
        note.record("p2", "411,1150,760,2.63,2.63|0+760", 1081, 3300);
        note.record("p3", "garbage", 1081, 3025);
        note.record("p4", "0,1150,760,2.63,2.63|", 1081, 3025);
        String text = note.text();
        assertTrue(text, text.startsWith("2 of 3 off ("));
        assertTrue(text, text.contains("p1 short 6%: canvas 411x1150, screen 760, scale 2.63>2.60, strips 0+760,0+390, got 1081x2840"));
        assertTrue(text, text.contains("p2 tall 9%"));
        assertTrue(text, text.indexOf("p2 tall") < text.indexOf("p1 short"));
        note.reset();
        assertEquals("", note.text());
    }

    @Test
    public void bridgeJudgesTheJoinedPageOnlyAgainstItsOwnPageInfo() {
        GrabBridge bridge = new GrabBridge(new GrabBridge.Listener() {
            public void onBegin(List<String> titles, int count, JSONArray links, String next) {}
            public void onDone(List<PageImage> images, int unreadable, boolean truncated) {}
            public void onText(String text) {}
        });
        bridge.start("secret");
        bridge.pageInfo("wrong", "p0", "411,1150,760,2.63,2.63|0+760");
        bridge.pageInfo("secret", "p0", "<script>");
        bridge.pageJoined("p0", 1081, 3025);
        assertEquals("", bridge.pageShapeNote());
        bridge.pageInfo("secret", "p1", "411,1150,760,2.63,2.63|0+760,0+390");
        bridge.pageJoined("p2", 1081, 1000);
        assertEquals("", bridge.pageShapeNote());
        bridge.pageInfo("secret", "p1", "411,1150,760,2.63,2.63|0+760,0+390");
        bridge.pageJoined("p1", 1081, 3025);
        assertEquals("all 1 photographed pages match their canvas", bridge.pageShapeNote());
    }

    @Test
    public void rowsRepeatedAcrossASeamAreFoundButFlatOrDifferentEndsAreNot() {
        int[] prev = new int[100];
        for (int i = 0; i < 100; i++) prev[i] = i * 7;
        int[] next = new int[60];
        for (int i = 0; i < 60; i++) next[i] = i < 20 ? prev[80 + i] : 1000 + i;
        assertEquals(20, PageSeams.repeatedRows(prev, next));
        int[] other = new int[60];
        for (int i = 0; i < 60; i++) other[i] = 5000 + i;
        assertEquals(0, PageSeams.repeatedRows(prev, other));
        int[] flatPrev = new int[100];
        int[] flatNext = new int[60];
        assertEquals(0, PageSeams.repeatedRows(flatPrev, flatNext));
        PageSeams seams = new PageSeams();
        seams.add(13, prev);
        seams.add(14, next);
        seams.add(16, next);
        assertEquals("p13-p14 20 rows", seams.text());
        assertEquals(0, PageSeams.rowHash(new int[] {0xFFFFFF, 0xFFFFFF}, 2) - PageSeams.rowHash(new int[] {0xFFFFFE, 0xFFFFFF}, 2));
    }

    @Test
    public void galleryFoldersAndFileNamesAreSafeAndSortInPageOrder() {
        assertEquals("Night Owl 11-29 16.30", GallerySave.folderName("Night Owl", "11-29 16.30"));
        assertEquals("a_b_c 11-29 16.30", GallerySave.folderName("a/b:c", "11-29 16.30"));
        assertEquals("grab 11-29 16.30", GallerySave.folderName("", "11-29 16.30"));
        assertEquals("grab 11-29 16.30", GallerySave.folderName("..", "11-29 16.30"));
        assertEquals("hidden 11-29 16.30", GallerySave.folderName(".hidden", "11-29 16.30"));
        assertEquals(40 + " 11-29 16.30".length(), GallerySave.folderName("x".repeat(80), "11-29 16.30").length());
        assertEquals("relative_path LIKE 'Pictures/Baihe/%'", GallerySave.deleteSelection());
        assertEquals("Pictures/Baihe/Night Owl 11-29 16.30", GallerySave.relativePath("Night Owl 11-29 16.30"));
        assertEquals("page-007.jpg", GallerySave.fileName(7));
        assertEquals("page-123.jpg", GallerySave.fileName(123));
        assertEquals("not-a-page-007.jpg", GallerySave.notAPageName(7));
    }

    @Test
    public void aBatchReleasesItsPagesInSentOrderWhateverOrderTheyComeBack() {
        BatchOrder<String> order = new BatchOrder<>(java.util.Arrays.asList("p1", "p2", "p3", "p4"));
        assertEquals(java.util.Collections.emptyList(), order.arrive("p3", java.util.Collections.emptyList(), "three"));
        assertEquals(java.util.Collections.emptyList(), order.arrive("p2", java.util.Collections.emptyList(), "two"));
        assertEquals(java.util.Arrays.asList("one", "two", "three"), order.arrive("p1", java.util.Collections.emptyList(), "one"));
        assertEquals(java.util.Arrays.asList("four"), order.arrive("p4", java.util.Collections.emptyList(), "four"));
        assertEquals(2, order.outOfOrder());
    }

    @Test
    public void aJoinedChunkAndAPageWithNothingToShowDoNotHoldTheRest() {
        BatchOrder<String> order = new BatchOrder<>(java.util.Arrays.asList("p1", "p2", "p3", "p4"));
        assertEquals(java.util.Arrays.asList("chunk"), order.arrive("p1", java.util.Arrays.asList("p2"), "chunk"));
        assertEquals(java.util.Collections.emptyList(), order.arrive("p3", java.util.Collections.emptyList(), null));
        assertEquals(java.util.Arrays.asList("four"), order.arrive("p4", java.util.Collections.emptyList(), "four"));
        assertEquals(java.util.Arrays.asList("unsent"), order.arrive("p9", java.util.Collections.emptyList(), "unsent"));
    }

    @Test
    public void aPageThatNeverComesBackIsSkippedWhenTheBatchEnds() {
        BatchOrder<String> order = new BatchOrder<>(java.util.Arrays.asList("p1", "p2", "p3"));
        assertEquals(java.util.Collections.emptyList(), order.arrive("p3", java.util.Collections.emptyList(), "three"));
        assertEquals(java.util.Arrays.asList("one"), order.arrive("p1", java.util.Collections.emptyList(), "one"));
        assertEquals(java.util.Arrays.asList("three"), order.flush());
        assertEquals(java.util.Collections.emptyList(), order.flush());
    }

    @Test
    public void anAnswerRepeatedForAnAlreadyShownSlotIsNotShownAgainAndARepeatedKeyDoesNotBlock() {
        BatchOrder<String> order = new BatchOrder<>(java.util.Arrays.asList("p1", "p2", "p3", "p2"));
        assertEquals(java.util.Arrays.asList("chunk"), order.arrive("p1", java.util.Arrays.asList("p2"), "chunk"));
        assertEquals(java.util.Collections.emptyList(), order.arrive("p2", java.util.Collections.emptyList(), "again"));
        assertEquals(java.util.Arrays.asList("three"), order.arrive("p3", java.util.Collections.emptyList(), "three"));
        assertEquals(0, order.outOfOrder());
    }

    @Test
    public void theClosingLineAccountsForEveryPictureAndNamesWhyAPageWasMissed() {
        java.util.Map<Integer, String> why = new java.util.HashMap<>();
        why.put(49, "off screen above");
        why.put(50, "photo failed");
        String line = QuickRead.incomplete(62, 67, pages(49, 50), 2, why);
        assertTrue(line, line.contains("never photographed: pictures 49 (off screen above), 50 (photo failed)"));
        assertEquals("Pages: 66 real (67 pictures, 1 left out by the PC); opened 62 plus 2 joined into a neighbouring picture;"
                + " never photographed 2",
                QuickRead.pageAccount(67, 1, 62, 2, 2, 0));
        assertEquals("Pages: 66 real (67 pictures, 1 left out by the PC); opened 62; never photographed 2; 2 unaccounted for",
                QuickRead.pageAccount(67, 1, 62, 0, 2, 0));
        assertEquals("", QuickRead.pageAccount(66, 0, 66, 0, 0, 0));
        assertEquals("", QuickRead.pageAccount(0, 0, 0, 0, 0, 0));
        assertEquals("Pages: 5 real (5 pictures); opened 3; failed on the PC 2", QuickRead.pageAccount(5, 0, 3, 0, 0, 2));
        assertEquals("Pages: 5 real (5 pictures); opened 6; 1 more than expected", QuickRead.pageAccount(5, 0, 6, 0, 0, 0));
        assertEquals("Pages: 5 real (5 pictures); opened 3 plus 2 joined into a neighbouring picture", QuickRead.pageAccount(5, 0, 3, 2, 0, 0));
    }

    @Test
    public void aRefusedClearIsBlamedOnAnOldPcNotOnTheKey() {
        assertTrue(BaiheClient.clearMayBeUnknown(401));
        assertTrue(BaiheClient.clearMayBeUnknown(404));
        assertFalse(BaiheClient.clearMayBeUnknown(500));
        assertFalse(BaiheClient.clearMayBeUnknown(0));
        assertTrue(BaiheClient.CLEAR_NOT_KNOWN.contains("too old"));
    }

    @Test
    public void aPictureThePcLeftOutDoesNotHideThePageAccount() {
        assertTrue(QuickRead.accountAddsUp(false, false, false, false, false));
        assertFalse(QuickRead.accountAddsUp(false, false, false, false, true));
        assertFalse(QuickRead.accountAddsUp(true, false, false, false, false));
        assertFalse(QuickRead.accountAddsUp(false, true, false, false, false));
        assertFalse(QuickRead.accountAddsUp(false, false, true, false, false));
        assertFalse(QuickRead.accountAddsUp(false, false, false, true, false));
        assertEquals("Pages: 66 real (67 pictures, 1 left out by the PC); opened 64 plus 2 joined into a neighbouring picture",
                QuickRead.pageAccount(67, 1, 64, 2, 0, 0));
    }

    @Test
    public void theBridgePairsEachSkippedPageWithTheReasonJustBeforeIt() {
        GrabBridge bridge = new GrabBridge(new GrabBridge.Listener() {
            public void onBegin(List<String> titles, int count, JSONArray links, String next) {}
            public void onDone(List<PageImage> images, int unreadable, boolean truncated) {}
            public void onText(String text) {}
        });
        bridge.start("secret");
        bridge.why("secret", "off screen above");
        bridge.skipped("secret", "p48");
        bridge.skipped("secret", "p49");
        assertEquals("off screen above", bridge.missingReasons().get(49));
        assertEquals("", bridge.missingReasons().get(50));
        bridge.start("secret");
        assertTrue(bridge.missingReasons().isEmpty());
    }
}
