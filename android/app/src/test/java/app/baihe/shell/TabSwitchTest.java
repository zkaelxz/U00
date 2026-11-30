package app.baihe.shell;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class TabSwitchTest {
    @Test
    public void aPlainTabTapKeepsThePage() {
        assertFalse(TabSwitch.reloadsHome(true, null, false, false));
    }

    @Test
    public void anUnmarkedIntentStillOpensHome() {
        assertTrue(TabSwitch.reloadsHome(false, null, false, false));
    }

    @Test
    public void aShareAlertOrSignInStillOpens() {
        assertTrue(TabSwitch.reloadsHome(true, "android.intent.action.SEND", false, false));
        assertTrue(TabSwitch.reloadsHome(true, null, true, false));
        assertTrue(TabSwitch.reloadsHome(true, null, false, true));
    }
}
