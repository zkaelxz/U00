package app.baihe.shell;

/** Tells a tab tap on the Studio | Grab strip apart from the intents that really ask Studio to open something. */
final class TabSwitch {
    static final String EXTRA = "tab_switch";

    private TabSwitch() {}

    /** Only an unmarked plain intent reloads Studio's home; a tab tap must keep the page the person was on. */
    static boolean reloadsHome(boolean marked, String action, boolean hasData, boolean hasRoute) {
        return !marked || action != null || hasData || hasRoute;
    }
}
