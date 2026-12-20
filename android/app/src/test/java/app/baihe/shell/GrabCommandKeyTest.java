package app.baihe.shell;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class GrabCommandKeyTest {
    @Test
    public void onlyThisProcessKeyMatches() {
        assertTrue(GrabCommandKey.matches(GrabCommandKey.current()));
        assertFalse(GrabCommandKey.matches(null));
        assertFalse(GrabCommandKey.matches(""));
        assertFalse(GrabCommandKey.matches("start"));
        assertFalse(GrabCommandKey.matches(GrabCommandKey.current().toUpperCase()));
    }

    @Test
    public void theKeyIsTooLongToGuess() {
        assertTrue(GrabCommandKey.current().matches("[0-9a-f]{32}"));
    }
}
