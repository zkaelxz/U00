package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.json.JSONArray;
import org.json.JSONObject;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

import java.io.File;

public class RecipesTest {
    @Rule public TemporaryFolder tmp = new TemporaryFolder();

    private static String list(String name, int version, String body, String sha) throws Exception {
        return new JSONArray().put(new JSONObject().put("name", name).put("version", version).put("body", body).put("sha256", sha)).toString();
    }

    private Recipes recipes() throws Exception {
        return new Recipes(new File(tmp.newFolder(), "recipes"));
    }

    @Test
    public void aStoredScriptIsUsedAndTheBuiltInOneIsTheFallback() throws Exception {
        Recipes r = recipes();
        assertEquals("built-in", r.script("series_page", "built-in"));
        assertEquals(1, r.accept(list("series_page", 1, "new()", Recipes.sha256("new()"))));
        assertEquals("new()", r.script("series_page", "built-in"));
        assertEquals("built-in", r.script("chapter_pages", "built-in"));
    }

    @Test
    public void aWrongHashUnknownNameOrBigBodyIsRefused() throws Exception {
        Recipes r = recipes();
        assertEquals(0, r.accept(list("series_page", 1, "new()", "0".repeat(64))));
        assertEquals(0, r.accept(list("grab", 1, "new()", Recipes.sha256("new()"))));
        String big = "x".repeat(Recipes.MAX_BODY_BYTES + 1);
        assertEquals(0, r.accept(list("series_page", 1, big, Recipes.sha256(big))));
        assertFalse(r.hasRecipe("series_page"));
        assertEquals(0, r.accept("not json"));
    }

    @Test
    public void aScriptMissingFromTheListIsRemovedSoAnEmptyListRestoresTheBuiltInOnes() throws Exception {
        Recipes r = recipes();
        r.accept(list("series_page", 1, "new()", Recipes.sha256("new()")));
        assertEquals(0, r.accept("[]"));
        assertEquals("built-in", r.script("series_page", "built-in"));
    }

    @Test
    public void aSameVersionIsNotWrittenAgainAndANewOneReplaces() throws Exception {
        Recipes r = recipes();
        r.accept(list("series_page", 1, "a()", Recipes.sha256("a()")));
        assertEquals(0, r.accept(list("series_page", 1, "a()", Recipes.sha256("a()"))));
        assertEquals(1, r.accept(list("series_page", 2, "b()", Recipes.sha256("b()"))));
        assertEquals("b()", r.script("series_page", "built-in"));
    }

    @Test
    public void aReusedVersionWithAnotherBodyIsStillTaken() throws Exception {
        Recipes r = recipes();
        r.accept(list("series_page", 1, "a()", Recipes.sha256("a()")));
        assertEquals(1, r.accept(list("series_page", 1, "b()", Recipes.sha256("b()"))));
        assertEquals("b()", r.script("series_page", "built-in"));
    }

    @Test
    public void aTamperedFileFallsBackAndAFailedScriptIsSkippedUntilTheNextList() throws Exception {
        File dir = new File(tmp.newFolder(), "recipes");
        Recipes r = new Recipes(dir);
        r.accept(list("series_page", 1, "a()", Recipes.sha256("a()")));
        r.markFailed("series_page");
        assertEquals("built-in", r.script("series_page", "built-in"));
        assertFalse(r.hasRecipe("series_page"));
        assertEquals(1, r.accept(list("series_page", 2, "b()", Recipes.sha256("b()"))));
        assertTrue(r.hasRecipe("series_page"));
        java.nio.file.Files.write(new File(dir, "series_page.js").toPath(), "evil()".getBytes());
        assertEquals("built-in", r.script("series_page", "built-in"));
    }
}
