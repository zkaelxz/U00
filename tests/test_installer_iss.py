"""Step 80b: static checks of the Inno Setup script (installer/baihe.iss)
and the on-demand Windows installer workflow. Inno Setup can't run here, so
these pin the properties that matter: per-user install, user data in a
separate per-user folder that's never in the payload and never deleted
unless asked, no secrets, and a workflow that doesn't run on every PR."""
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ISS_PATH = os.path.join(ROOT, "installer", "baihe.iss")
WORKFLOW_PATH = os.path.join(ROOT, ".github", "workflows", "windows-installer.yml")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


@pytest.fixture(scope="module")
def iss():
    return _read(ISS_PATH)


def _section(text, name):
    m = re.search(rf"^\[{re.escape(name)}\]\s*$(.*?)(?=^\[[A-Za-z]+\]\s*$|\Z)", text, re.M | re.S)
    assert m, f"[{name}] section missing"
    return m.group(1)


def _entries(text, name):
    return [ln.strip() for ln in _section(text, name).splitlines()
            if ln.strip() and not ln.strip().startswith(";")]


def _setup_value(text, key):
    m = re.search(rf"^{key}=(.*)$", _section(text, "Setup"), re.M)
    return m.group(1).strip() if m else None


class TestSetup:
    def test_per_user_install_without_admin(self, iss):
        assert _setup_value(iss, "PrivilegesRequired") == "lowest"
        assert _setup_value(iss, "DefaultDirName") == r"{autopf}\{#AppName}"

    def test_fixed_app_id_for_upgrades(self, iss):
        assert re.fullmatch(r"\{\{[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}\}",
                            _setup_value(iss, "AppId"))

    def test_one_setup_at_a_time(self, iss):
        # The app's Install button opens Setup; a second click must not open
        # a second one (Inno refuses while this mutex exists).
        assert _setup_value(iss, "SetupMutex") == \
            r"BaiheStudioSetupMutex,Global\BaiheStudioSetupMutex"

    def test_64_bit_and_disk_space(self, iss):
        assert _setup_value(iss, "ArchitecturesInstallIn64BitMode") == "x64compatible"
        assert _setup_value(iss, "ExtraDiskSpaceRequired") == "{#ExtraDiskSpace}"


class TestExistingDataWarning:
    def test_setup_warns_about_an_existing_library_or_keys(self, iss):
        # The data-folder page asks before reusing a folder that already
        # holds library\\, .env or model_cache, defaulting to No.
        m = re.search(r"function ExistingDataItems.*?\nend;", iss, re.S)
        assert m
        for name in ("library", ".env", "model_cache"):
            assert f"'{name}'" in m.group(0) or f"'{name}" in m.group(0)
        nb = re.search(r"function NextButtonClick.*?\nend;", iss, re.S).group(0)
        assert "ExistingDataItems(DataDir())" in nb
        assert "keeps them unless you tick" in nb
        warn = nb[nb.index("ExistingDataItems(DataDir())"):]
        assert "MB_DEFBUTTON2" in warn

    def test_deletion_stays_opt_in_and_by_name(self, iss):
        # Uninstall boxes start unticked and a folder Setup didn't create is
        # never removed wholesale.
        assert iss.count("Result.Checked := False;") == 1
        assert "if CleanAll and UninstDataDirCreated then" in iss
        assert "DataDirCreatedBySetup := DataDirIsNew or" in iss


class TestNoSecrets:
    SECRET_PATTERNS = [
        r"sk-ant-[A-Za-z0-9]", r"sk-[A-Za-z0-9]{20,}", r"AIza[0-9A-Za-z_-]{20,}",
        r"\bhf_[A-Za-z0-9]{20,}", r"\bgh[pousr]_[A-Za-z0-9]{20,}", r"\bgsk_[A-Za-z0-9]{20,}",
        r"(?i)(api[_-]?key|token|secret|password)\s*=\s*['\"]?[A-Za-z0-9]{12,}",
        r"BAIHE_[A-Z_]*KEY\s*=",
    ]

    @pytest.mark.parametrize("pattern", SECRET_PATTERNS)
    def test_no_secret_values(self, iss, pattern):
        assert not re.search(pattern, iss)

    def test_files_come_only_from_the_payload(self, iss):
        entries = _entries(iss, "Files")
        assert entries
        for entry in entries:
            source = re.search(r'Source:\s*"([^"]+)"', entry).group(1)
            assert source.startswith("{#PayloadDir}\\"), source
            lower = source.lower()
            for bad in (".env", "library", "model_cache", "tests", "venv"):
                assert bad not in lower, source

    def test_wheels_are_kept_in_the_install_folder_for_an_offline_restore(self, iss):
        # pending_install.kept_wheels_dir looks beside {app}\python; an
        # update replaces the folder so it holds only this Setup's versions.
        wheels = [e for e in _entries(iss, "Files") if "wheels" in e]
        assert wheels and all('DestDir: "{app}\\wheels"' in e and "deleteafterinstall" not in e
                              for e in wheels)
        assert any('"{app}\\wheels"' in e for e in _entries(iss, "InstallDelete"))
        assert "ExpandConstant('{app}\\wheels')" in _func(iss, "RunPostInstall")
        assert "{tmp}\\wheels" not in iss


class TestDataFolder:
    def test_default_is_per_user_localappdata(self, iss):
        assert re.search(r"ExpandConstant\('\{localappdata\}\\\{#AppName\}'\)", iss)

    def test_silent_install_can_choose_it(self, iss):
        assert "{param:DATADIR}" in iss
        assert "GetPreviousData('DataDir'" in iss and "SetPreviousData(" in iss

    def test_validated_for_silent_installs_too(self, iss):
        prepare = re.search(r"function PrepareToInstall.*?^end;", iss, re.M | re.S).group(0)
        assert "DataDirProblem(" in prepare

    def test_rejects_a_data_folder_inside_the_install_folder(self, iss):
        problem = re.search(r"function DataDirProblem.*?^end;", iss, re.M | re.S).group(0)
        assert "inside the install folder" in problem
        assert "not a whole drive" in problem

    def test_writability_checked_before_anything_is_replaced(self, iss):
        prepare = re.search(r"function PrepareToInstall.*?^end;", iss, re.M | re.S).group(0)
        assert "DataDirWriteProblem(" in prepare
        assert prepare.index("DataDirWriteProblem(") < prepare.index("StopRunningServer(")

    def test_failed_package_step_has_its_own_exit_code(self, iss):
        # Not one of Inno Setup's own codes (1-8).
        code = re.search(r"function GetCustomSetupExitCode.*?^end;", iss, re.M | re.S).group(0)
        assert "Result := 100" in code

    def test_install_step_gets_the_data_dir(self, iss):
        assert "postinstall.py" in iss and "--data-dir" in iss and "--wheels" in iss


def _func(iss, name):
    return re.search(rf"(?:function|procedure) {name}\b.*?^end;", iss, re.M | re.S).group(0)


def _is_app_version_name(name):
    """IsAppVersionName in baihe.iss, step for step."""
    s = name
    if s[:4] != "app-":
        return False
    if len(s) > 12 and s[-8:] == ".partial":
        s = s[:-8]
    i, dots, digits = 4, 0, 0
    while i < len(s):
        c = s[i]
        if "0" <= c <= "9":
            digits += 1
        elif c == "." and digits > 0 and dots < 2:
            dots, digits = dots + 1, 0
        else:
            break
        i += 1
    if dots == 0 or digits == 0:
        return False
    if i < len(s):
        if s[i] not in "-+" or i == len(s) - 1:
            return False
        return all(c.isascii() and (c.isalnum() or c in ".+-") for c in s[i:])
    return True


class TestUninstall:
    def test_program_folders_only_when_baihe_put_them_there(self, iss):
        # No [UninstallDelete]: the program folders are removed in code, and
        # only when this install owns them (L5).
        assert "[UninstallDelete]" not in iss
        init = _func(iss, "InitializeUninstall")
        assert "ProgramOwned := IsBaiheInstallDir(ExpandConstant('{app}'))" in init
        step = _func(iss, "CurUninstallStepChanged")
        owned = step[step.index("if ProgramOwned then"):step.index("RemoveDir(ExpandConstant('{app}'))")]
        assert "{app}\\python" in owned and "{app}\\app" in owned

    def test_app_update_leftovers_go_by_name_and_only_from_a_baihe_folder(self, iss):
        # A wildcard would reach any app-* folder of the user's in a chosen
        # folder; the journal folder goes by its own name, the kept versions
        # only through the name check and only from a Baihe Studio install.
        deletes = _entries(iss, "InstallDelete")
        assert not any("app-*" in e for e in deletes)
        assert any('"{app}\\app-update"' in e for e in deletes)
        step = _func(iss, "CurStepChanged")
        assert re.search(r"if \(CurStep = ssInstall\) and IsBaiheInstallDir\(ExpandConstant\('\{app\}'\)\) then\s+"
                         r"DeleteAppVersionFolders\(ExpandConstant\('\{app\}'\)\);", step)
        uninstall = _func(iss, "CurUninstallStepChanged")
        owned = uninstall[uninstall.index("if ProgramOwned then"):uninstall.index("RemoveDir(ExpandConstant('{app}'))")]
        assert "DeleteAppVersionFolders(ExpandConstant('{app}'))" in owned
        assert "{app}\\app-update" in owned
        assert "'app-*'" not in uninstall
        folders = _func(iss, "DeleteAppVersionFolders")
        assert "IsAppVersionName(Rec.Name)" in folders
        assert "$400" in folders and folders.index("$400") < folders.index("DelTreeNoLinks(")
        assert "RemoveDir(Path)" in folders
        # Each delete site is declared before it is used (Pascal Script).
        assert iss.index("function DeleteAppVersionFolders") < iss.index("procedure CurStepChanged")

    @pytest.mark.parametrize("name, ok", [
        ("app-0.2.0", True), ("app-0.2", True), ("app-1.2.3-rc.1", True), ("app-1.2.3+b.5", True),
        ("app-0.2.0.partial", True), ("app-backup", False), ("app-notes", False), ("app-1", False),
        ("app-1.2.3.4", False), ("app-1.2-", False), ("app-1..2", False), ("app-", False),
        ("app-update", False), ("App-0.2.0", False), ("app-1.2 copy", False), ("app-.partial", False)])
    def test_the_version_name_check_matches_the_swap_helper(self, iss, name, ok):
        # A line-by-line Python reading of IsAppVersionName, kept beside the
        # Pascal so both answer the same for names app_swap.prune also sees.
        body = _func(iss, "IsAppVersionName")
        for line in ("if Copy(S, 1, 4) <> 'app-' then",
                     "if (Length(S) > 12) and (Copy(S, Length(S) - 7, 8) = '.partial') then",
                     "else if (C = '.') and (Digits > 0) and (Dots < 2) then",
                     "if (Dots = 0) or (Digits = 0) then",
                     "if ((S[I] <> '-') and (S[I] <> '+')) or (I = Length(S)) then"):
            assert line in body
        assert _is_app_version_name(name) is ok
        import sys
        sys.path.insert(0, os.path.join(ROOT, "installer"))
        import app_swap
        version = name[4:].removesuffix(".partial")
        assert (name.startswith("app-") and app_swap.valid_version(version)) is ok

    def test_the_recovery_entry_name_matches_the_swap_helper(self, iss):
        import sys
        sys.path.insert(0, os.path.join(ROOT, "installer"))
        import app_swap
        (entry,) = [e for e in _entries(iss, "Registry") if "RunOnce" in e]
        assert f'ValueName: "{app_swap.RUNONCE_VALUE}"' in entry
        assert "uninsdeletevalue" in entry

    def test_setup_refuses_a_foreign_python_or_app_folder(self, iss):
        problem = _func(iss, "InstallDirProblem")
        assert "IsBaiheInstallDir(AppDir)" in problem and "'python'" in problem and "'app'" in problem
        # Any other program's manifest.json doesn't count: it must name this
        # product and AppId (build_installer.write_manifest), or this app's
        # own uninstall entry must point at the folder.
        owned = _func(iss, "IsBaiheInstallDir")
        assert '"product": "Baihe Studio"' in owned
        app_id = re.search(r"AppId=\{\{([0-9A-F-]+)\}", iss).group(1)
        assert app_id in owned and app_id in iss.split("UninstallKey =", 1)[1].split("\n", 1)[0]
        assert "InstallLocation" in owned
        import sys
        sys.path.insert(0, os.path.join(ROOT, "installer"))
        import build_installer
        assert build_installer.INSTALLER_APP_ID == app_id
        assert "InstallDirProblem(" in _func(iss, "PrepareToInstall")
        assert "InstallDirProblem(" in _func(iss, "NextButtonClick")

    def test_data_deletion_is_opt_in_and_defaults_off(self, iss):
        assert "Result.Checked := False;" in _func(iss, "AddCheckBox")
        init = _func(iss, "InitializeUninstall")
        for flag in ("DeleteLibrary", "DeleteSettings", "DeleteModels", "CleanAll"):
            assert f"{flag} := False;" in init
        # Silent: nothing is deleted unless /CLEAN is passed.
        silent = init[init.index("if UninstallSilent() then"):init.index("else if (UninstDataDir")]
        assert "if HasCleanSwitch() then" in silent
        assert "CompareText(ParamStr(I), '/CLEAN') = 0" in _func(iss, "HasCleanSwitch")

    def test_clean_uninstall_needs_a_second_confirmation(self, iss):
        ask = _func(iss, "AskWhatToDelete")
        assert "Remove everything (clean uninstall)" in ask
        assert "MB_YESNO or MB_DEFBUTTON2" in ask and "UninstDataDir" in ask
        assert "CleanBox.OnClick := @CleanBoxClick;" in ask
        click = _func(iss, "CleanBoxClick")
        for box in ("LibraryBox", "SettingsBox", "ModelsBox"):
            assert f"{box}.Checked := True;" in click

    def test_each_deletion_is_guarded(self, iss):
        step = _func(iss, "CurUninstallStepChanged")
        # Both the library and the Trash (items cleared from it wait there) go
        # under the same DeleteLibrary guard, and nowhere else.
        assert re.search(r"if DeleteLibrary then\s+begin\s+DeleteTree\(UninstDataDir \+ '\\library'[^\n]*\n"
                         r"\s*(//[^\n]*\n\s*)*DeleteTree\(UninstDataDir \+ '\\baihe_trash'[^\n]*\n\s*end;", step)
        assert step.count("'\\baihe_trash'") == 1
        assert re.search(r"if DeleteSettings and FileExists\(UninstDataDir \+ '\\\.env'\) then\s+"
                         r"if DeleteFile\(UninstDataDir \+ '\\\.env'\) then\s+"
                         r"AddLine\(Removed, 'your settings and API keys \(\.env\)'\)\s+else\s+"
                         r"AddLine\(Left, 'your settings and API keys \(\.env\) - couldn''t be deleted", step)
        assert re.search(r"if DeleteModels then\s+DeleteTree\(UninstDataDir \+ '\\model_cache'", step)
        # The two big app-made folders go only with "Remove everything", never with a single box.
        assert re.search(r"if CleanAll then\s+begin\s+DeleteTree\(UninstDataDir \+ '\\voice_engines'[^\n]*\n"
                         r"\s*DeleteTree\(UninstDataDir \+ '\\playwright_browsers'[^\n]*\n\s*end;", step)
        assert step.count("'\\voice_engines'") == 1 and step.count("'\\playwright_browsers'") == 1
        # The whole data folder only on a clean uninstall of a folder Setup created.
        assert re.search(r"if CleanAll and UninstDataDirCreated then\s+begin\s+(//[^\n]*\s+)*"
                         r"DeleteTree\(UninstDataDir,", step)
        whole = [m.start() for m in re.finditer(r"DeleteTree\(UninstDataDir,", step)]
        assert len(whole) == 1
        # Otherwise the folder and launcher\ go only when empty; the launcher's
        # own files by name.
        assert "RemoveDir(UninstDataDir);" in step
        assert "RemoveDir(UninstDataDir + '\\launcher');" in step
        for name in ("server.pid", "shutdown.token", "starting.lock", "server.lock", "env.lock", "server.log",
                     "install.log"):
            assert f"DeleteFile(UninstDataDir + '\\launcher\\{name}');" in step
        assert "DelTree(UninstDataDir" not in step

    def test_clean_uninstall_keeps_shared_caches_and_lists_them(self, iss):
        step = _func(iss, "CurUninstallStepChanged")
        for shared in ("ms-playwright", "pip\\cache", ".cache\\huggingface", ".cache\\audio-separator-models",
                       ".cache\\modelscope", ".paddlex"):
            assert shared in step
        assert "NoteShared(" in step and "Left on this PC:" in step
        temp = _func(iss, "DeleteOwnTempItems")
        for pattern in ("'baihe_*'", "'baihe_page_*'", "'baihe_tmp_*'", "'baihe_typeset_*'", "'baihe-plan-*'",
                        "'baihe-torch-pins-*'"):
            assert pattern in temp
        matches = _func(iss, "DeleteTempMatches")
        assert "FILE_ATTRIBUTE_DIRECTORY" in matches
        # Renamed before deleting: a folder another running copy uses can't be, so it is kept whole.
        assert "RenameFile(AddBackslash(Temp) + Folders[I], Moved) and DelTreeNoLinks(Moved)" in matches
        assert "DelTreeNoLinks(AddBackslash(Temp) + Rec.Name)" not in matches
        # Renamed only after the search is closed, so a renamed folder is never met again.
        assert matches.index("FindClose(Rec)") < matches.index("RenameFile(")
        assert ".deno" in step

    def test_vtuber_list_goes_on_every_uninstall_by_name_only(self, iss):
        step = _func(iss, "CurUninstallStepChanged")
        # Outside the DeleteLibrary / DeleteSettings / DeleteModels guards, by name, in the data folder only.
        assert "DeleteFile(UninstDataDir + '\\vtuber_names.json')" in step
        assert "DeleteFile(UninstDataDir + '\\vtuber_names.json.part')" in step
        assert step.index("vtuber_names.json') then") < step.index("RemoveDir(UninstDataDir);")
        # The data folder may be one the user picked and shares: no wildcard delete of *.part (or anything else).
        assert "DeletePartFiles" not in iss
        assert not re.search(r"\*\.part", "\n".join(l for l in iss.splitlines() if not l.lstrip().startswith("//")))

    def test_library_neighbours_go_with_the_library_and_never_follow_links(self, iss):
        step = _func(iss, "CurUninstallStepChanged")
        # Only when a library existed before the delete (a pre_restore folder may hold the real library
        # when there is none) and the delete step ran.
        assert "LibraryExisted := DirExists(UninstDataDir + '\\library');" in step
        assert step.index("LibraryExisted :=") < step.index("DeleteTree(UninstDataDir + '\\library'")
        assert re.search(r"if DeleteLibrary and LibraryExisted then\s+begin\s+DeleteLibraryNeighbours\(Removed, Left\);\s+end;", step)
        assert step.count("DeleteLibraryNeighbours(") == 1
        neighbours = _func(iss, "DeleteLibraryNeighbours")
        # Same names a restore makes (db/library_folder.py, library_restore_service.py).
        for name in ("library.restore-lock", "library.pre_restore_*", ".restore_staging_*"):
            assert name in neighbours
        # A reset copy is reported, not deleted.
        assert "pre_reset" not in neighbours.split("// Not deleted")[0]
        # Only after the library itself is gone.
        assert "if DirExists(UninstDataDir + '\\library') then" in neighbours
        folders = _func(iss, "DeleteMatchingFolders")
        # A junction or symlink loses only the link: RemoveDir, never DelTree.
        assert "$400" in folders
        assert folders.index("$400") < folders.index("DelTreeNoLinks(")
        assert "RemoveDir(Path)" in folders

    def test_the_typed_delete_prompt_names_the_restore_copies_and_their_size(self, iss):
        confirm = _func(iss, "ConfirmLibraryDelete")
        for needle in ("library.pre_restore_*", ".restore_staging_*", "library.restore-lock",
                       "MatchingFoldersBytes(", "SizeText(Total)", "HasRestoreCopies()"):
            assert needle in confirm, needle
        # Named only when the library exists.
        assert confirm.index("DirExists(UninstDataDir + '\\library') and HasRestoreCopies()") < confirm.index("AskTypedWord(")
        assert "CompareStr(Typed, 'DELETE') = 0" in confirm

    def test_restore_copies_without_a_library_are_kept_and_flagged(self, iss):
        kept = _func(iss, "NoteKeptData")
        assert "may hold your real library, so none was deleted" in kept

    def test_the_summary_says_what_is_left_on_this_pc(self, iss):
        step = _func(iss, "CurUninstallStepChanged")
        # Shown for every interactive uninstall, not only a clean one.
        assert "if not CleanAll then\n    Exit;" not in step
        assert "'Left on this PC:'" in step and "if not UninstallSilent() then" in step
        kept = _func(iss, "NoteKeptData")
        for needle in ("your library", "(.env)", "model_cache", "library.pre_reset_*", "Ollama"):
            assert needle in kept or needle in step, needle
        # Names and sizes only: the settings file is never opened.
        assert "LoadStringFromFile" not in kept + step and "never shown" in kept

    def test_app_made_data_folders_are_listed_as_kept_and_never_deleted(self, iss):
        kept = _func(iss, "NoteKeptData")
        for name in ("voice_engines", "playwright_browsers", "saved_comics", "baihe_trash", "android",
                     "pending_install"):
            assert f"NoteKeptFolder('{name}'" in kept, name
        # The helper only measures and prints.
        helper = _func(iss, "NoteKeptFolder")
        assert not re.search(r"DelTree|DeleteFile|RemoveDir|DeleteTree", helper)

    def test_declining_the_clean_confirmation_restores_the_boxes(self, iss):
        ask = _func(iss, "AskWhatToDelete")
        declined = ask[ask.index("if not Confirmed then"):]
        for box, prev in (("LibraryBox", "PrevLibrary"), ("SettingsBox", "PrevSettings"),
                          ("ModelsBox", "PrevModels")):
            assert f"{box}.Checked := {prev};" in declined
            assert f"{prev} := {box}.Checked;" in _func(iss, "CleanBoxClick")

    def test_clean_warning_says_the_whole_folder_when_setup_made_it(self, iss):
        ask = _func(iss, "AskWhatToDelete")
        created = ask[ask.index("if UninstDataDirCreated then"):ask.index("  else\n")]
        assert "EVERYTHING in it, including any files you put there yourself" in created

    def test_failed_deletions_are_reported(self, iss):
        tree = _func(iss, "DeleteTree")
        assert "else if DelTreeNoLinks(Path) and not DirExists(Path) then" in tree
        assert "couldn''t be removed" in tree

    def test_no_delete_follows_a_junction_or_symlink(self, iss):
        # Inno's DelTree recurses only from inside DelTreeNoLinks, and there with
        # subfolders off: every folder level is walked here, links removed as links.
        assert re.findall(r"\bDelTree\([^)]*\)", iss) == ["DelTree(Path, True, True, False)"]
        walk = _func(iss, "DelTreeNoLinks")
        # Unreadable attributes fail closed: nothing is deleted.
        assert re.search(r"Result := False;\s+if not PathAttributes\(Path, Attributes\) then\s+Exit;\s+"
                         r"if \(Attributes and \$400\) <> 0 then\s+begin\s+"
                         r"Result := RemoveDir\(Path\) or DeleteFile\(Path\);\s+Exit;", walk)
        assert re.search(r"if \(Rec\.Attributes and \$400\) <> 0 then\s+RemoveDir\(Child\)\s+else\s+DelTreeNoLinks\(Child\);",
                         walk)
        assert "$400" in _func(iss, "IsLink")
        assert iss.index("function DelTreeNoLinks") < iss.index("function DeleteAppVersionFolders")

    def test_a_folder_that_is_itself_a_link_loses_only_the_link_and_says_so(self, iss):
        tree = _func(iss, "DeleteTree")
        assert tree.index("if IsLink(Path) then") < tree.index("DelTreeNoLinks(Path)")
        assert "the folder it points to was kept" in tree

    def test_lockdown_only_for_a_folder_made_now(self, iss):
        assert "DataDirIsNew := not DirExists(DataDir());" in _func(iss, "PrepareToInstall")
        post = _func(iss, "RunPostInstall")
        assert "if DataDirIsNew then" in post and "--data-dir-new" in post

    def test_a_first_install_is_told_from_an_update_before_the_old_marker_goes(self, iss):
        # [InstallDelete] removes {app}\\app, marker included, before the install step runs.
        # A Setup stopped after that step leaves no marker either, but what an earlier run recorded stays.
        prepare = _func(iss, "PrepareToInstall")
        assert prepare.index("OldDir := ReadMarker(") < prepare.index(
            "FirstInstall := (OldDir = '') and (GetPreviousData('DataDir', '') = '');")
        post = _func(iss, "RunPostInstall")
        assert re.search(r"if FirstInstall then\s*Params := Params \+ ' --first-install';", post)

    def test_an_empty_data_folder_left_by_a_stopped_setup_is_removed(self, iss):
        # A rerun that found it would treat it as existing: no lockdown, and
        # not recorded as Setup's for a clean uninstall.
        prepare = _func(iss, "PrepareToInstall")
        assert "NewDataDir := DataDir();" in prepare
        assert re.search(r"else if DataDirIsNew then\s*(//[^\n]*\s*)*RemoveDir\(DataDir\(\)\);",
                         prepare)
        assert "PostInstallStarted := True;" in _func(iss, "CurStepChanged")
        deinit = _func(iss, "DeinitializeSetup")
        assert "DataDirIsNew and not PostInstallStarted" in deinit
        # RemoveDir only: it can't take a folder that holds anything.
        assert "RemoveDir(NewDataDir);" in deinit and "DelTree" not in deinit
        # The wizard's pages are gone by then, so the path is the one kept.
        assert "DataDir()" not in deinit

    def test_a_missing_data_folder_is_not_made_again_unasked(self, iss):
        # Under another name, or on a drive that isn't connected, the real one
        # would stay untouched while the app opened an empty library.
        ask = _func(iss, "NextButtonClick")
        ask = ask[ask.index("if DataDirMissing("):]
        ask = ask[:ask.index("IDYES")]
        assert "can''t be found" in ask and "MB_YESNO or MB_DEFBUTTON2" in ask
        # The question sends people to type the new place, and a typo there is one more empty library.
        assert "(KnownDataDir(WizardDirValue()) <> '') and not DirExists(DataDir())" in ask
        # Nobody can answer a silent run, so it stops before it makes the folder.
        prepare = _func(iss, "PrepareToInstall")
        assert prepare.index("WizardSilent() and DataDirMissing(") < prepare.index("DataDirWriteProblem(")
        # Only for the folder this install used: a first install makes its own.
        known = _func(iss, "KnownDataDir")
        assert "ReadMarker(" in known and "GetPreviousData('DataDir', '')" in known
        assert "KnownDataDir(" in _func(iss, "DataDirMissing")

    def test_a_silent_run_never_waits_for_an_answer(self, iss):
        # Inno "clicks" through the pages of a silent run too, and /SUPPRESSMSGBOXES
        # doesn't reach MsgBox: an unattended update would hang behind a box.
        ask = _func(iss, "NextButtonClick")
        assert re.search(r"Result := True;\s*(//[^\n]*\s*)*if WizardSilent\(\) then\s*Exit;", ask)
        assert ask.index("if WizardSilent() then") < ask.index("MsgBox(")
        prepare = _func(iss, "PrepareToInstall")
        assert "InstallDirProblem(" in prepare and "DataDirProblem(" in prepare and "MsgBox(" not in prepare

    def test_a_folder_with_only_the_service_log_counts_as_missing(self, iss):
        # The folders an older service makes (portable._holds_only_the_service_log).
        missing = _func(iss, "DataDirMissing")
        assert re.findall(r"HoldsOnly\(.*?, '(\w+)'\)", missing) == ["library", "logs", "service"]

    def test_created_flag_round_trip(self, iss):
        assert "CreatedFlagLine = '# created-by-setup';" in iss
        import sys
        sys.path.insert(0, os.path.join(ROOT, "installer"))
        import postinstall
        assert postinstall.CREATED_FLAG_LINE == "# created-by-setup"
        prepare = _func(iss, "PrepareToInstall")
        # Decided before Setup creates the folder (DataDirWriteProblem makes it).
        assert prepare.index("DataDirCreatedBySetup :=") < prepare.index("DataDirWriteProblem(")
        assert "--data-dir-created" in _func(iss, "RunPostInstall")

    def test_existing_folder_outside_the_profile_is_warned_about(self, iss):
        nxt = _func(iss, "NextButtonClick")
        assert "{%USERPROFILE}" in nxt and "API keys" in nxt and "MB_DEFBUTTON2" in nxt
        # ...but not again on an update that keeps the same folder.
        assert "NormDir(OldDir) <> NormDir(DataDir())" in nxt

    def test_stops_the_server_first(self, iss):
        assert any("--stop" in e for e in _entries(iss, "UninstallRun"))


class TestLauncherWiring:
    def test_shortcut_runs_the_launcher_with_the_bundled_python(self, iss):
        icons = _entries(iss, "Icons")
        main = [e for e in icons if e.startswith('Name: "{group}\\{#AppName}"')]
        assert main
        assert r'Filename: "{app}\python\pythonw.exe"' in main[0]
        assert r"launcher.py" in main[0] and "-s " in main[0]

    def test_no_streamlit(self, iss):
        assert "streamlit" not in iss.lower()


class TestBootService:
    """installer/service.py wired into Setup and the uninstaller
    (docs/windows-installer-design.md, "Boot service")."""

    def test_task_off_by_default_and_install_stays_per_user(self, iss):
        # Ticking it is what shows the administrator prompt, so a plain install must not.
        task = [e for e in _entries(iss, "Tasks") if e.startswith('Name: "service"')]
        assert len(task) == 1 and re.search(r"Flags:[^;]*\bunchecked\b", task[0])
        assert "administrator permission" in task[0]
        assert _setup_value(iss, "PrivilegesRequired") == "lowest"

    def test_files_come_from_the_payload_and_update_replaces_them(self, iss):
        sources = [re.search(r'Source:\s*"([^"]+)"', e).group(1) for e in _entries(iss, "Files")]
        assert "{#PayloadDir}\\service\\*" in sources
        assert any("{app}\\service" in e for e in _entries(iss, "InstallDelete"))

    def test_only_the_service_step_is_elevated(self, iss):
        elevate = _func(iss, "RunElevated")
        assert "if IsAdmin() then" in elevate and "ShellExec('runas'" in elevate
        assert "(ResultCode = 0)" in elevate
        assert "-I -S" in _func(iss, "RunServiceHelper")
        assert "RunElevated(" in _func(iss, "RunServiceHelper")
        assert iss.count("'runas'") == 1

    def test_the_install_step_checks_before_it_elevates(self, iss):
        staged = _func(iss, "RunStagedServiceInstall")
        # The script is hashed as loaded and that same text is what runs; the digest
        # of the service files and the staging folder are compiled in or admin-only.
        assert staged.index("GetSHA256OfString(Raw)") < staged.index("RunElevated(")
        assert "{#StageScriptSha256}" in staged and "{#ServiceTreeDigest}" in staged
        assert "-EncodedCommand" in staged and "-File" not in staged
        assert "AdminDir() + '.staging'" in staged
        # Values reach the script as base64, never as quoted text a path could break out of.
        assert "PowerShellQuoted" not in iss and "FromBase64String" in _func(iss, "PowerShellValue")
        assert staged.count("PowerShellValue(") == 5
        assert "#error" in iss and "ServiceTreeDigest is not defined" in iss
        # Nothing but the admin folder's own copy is ever run through RunServiceHelper.
        for call in re.findall(r"RunServiceHelper\((?!const)([^,]+),", iss):
            assert call.strip() == "AdminDir()", call

    def test_the_staging_script_verifies_the_copy_before_running_it(self):
        ps1 = _read(os.path.join(ROOT, "installer", "stage_service.ps1"))
        ps1.encode("ascii")
        assert ps1.index("Get-TreeDigest $Staging") < ps1.index("Start-Process")
        assert "exit 3" in ps1 or "' 3" in ps1
        assert "ReparsePoint" in ps1 and "StringComparer]::Ordinal" in ps1
        # The copy is locked to SYSTEM and Administrators before anything is put in it, and only
        # system modules may load.
        assert ps1.index("icacls.exe") < ps1.index("Copy-Unlinked $Source $Staging")
        assert "$env:PSModulePath = Join-Path $PSHOME 'Modules'" in ps1
        assert "-isnot [int]" in ps1
        # Only the copy is run, never $Source.
        assert "Join-Path $Staging 'helper\\python\\python.exe'" in ps1
        assert "Join-Path $Source" not in ps1

    def test_utf16_base64_steps_match_the_standard_encoding(self, iss):
        """Utf16Base64 in baihe.iss, step for step."""
        import base64
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        assert alphabet in iss

        def encode(text):
            n = len(text) * 2
            data = [0] * (n + 2)
            for i, ch in enumerate(text):
                data[i * 2] = ord(ch) & 255
                data[i * 2 + 1] = (ord(ch) >> 8) & 255
            out, i = "", 0
            while i < n:
                group = (data[i] << 16) | (data[i + 1] << 8)
                if i + 2 < n:
                    group |= data[i + 2]
                out += alphabet[(group >> 18) & 63] + alphabet[(group >> 12) & 63]
                out += alphabet[(group >> 6) & 63] if i + 1 < n else "="
                out += alphabet[group & 63] if i + 2 < n else "="
                i += 3
            return out

        # A user name in another script, and the typographic quotes PowerShell reads as quotes.
        for text in ("", "a", "ab", "abc", "$Root = 'C:\\Program Files'\r\n",
                     "C:\\Users\u674e\u660e\\Baihe", "C:\\Users\\Jo\u2019; calc; \u2018"):
            assert encode(text) == base64.b64encode(text.encode("utf-16-le")).decode(), text

    def test_install_runs_from_a_checked_copy_the_rest_from_the_admin_folder(self, iss):
        conf = _func(iss, "ConfigureService")
        assert "RunStagedServiceInstall(ApiPortArg())" in conf
        assert "{app}\\service" not in conf
        assert "RunServiceHelper(AdminDir(), UninstallServiceArgs())" in conf
        stop = _func(iss, "StopBackgroundService")
        assert "RunServiceHelper(AdminDir(), StopArgs)" in stop
        # Only a locked install's helper knows the option; an older one would refuse it.
        assert "StopArgs := 'stop';" in stop
        assert "Locked := AdminDir() + '\\install-folder-locked.txt';" in stop
        assert "if FileExists(Locked) then" in stop
        assert "StopArgs := StopArgs + ' --for-update';" in stop
        # A locked folder whose service was removed by hand still gets unlocked.
        assert "if not ServiceInstalled() and not FileExists(Locked) then" in stop
        assert "icacls" in stop and "/reset /T /L" in stop
        assert "'\\Baihe Studio Services'" in _func(iss, "AdminDir")

    def test_a_damaged_admin_folder_is_named_instead_of_a_prompt_that_never_showed(self, iss):
        stop = _func(iss, "StopBackgroundService")
        missing = stop.index("if not FileExists(AdminDir() + '\\helper\\python\\python.exe')")
        assert missing < stop.index("RunServiceHelper(AdminDir(), StopArgs)")
        assert "sc delete ' + AppServiceName" in stop[missing:stop.index("RunServiceHelper")]

    def test_set_up_after_the_packages_and_removed_when_unticked(self, iss):
        step = _func(iss, "CurStepChanged")
        assert re.search(r"RunPostInstall\(\);\s+if not PostInstallFailed then\s+begin\s+ConfigureService\(\);", step)
        assert "WizardIsTaskSelected('service')" in _func(iss, "ConfigureService")

    def test_key_writes_box_is_off_by_default_and_under_the_service(self, iss):
        task = [e for e in _entries(iss, "Tasks") if e.startswith('Name: "service\\keywrites"')]
        assert len(task) == 1 and "unchecked" in task[0] and "dontinheritcheck" in task[0]

    def test_key_writes_reach_the_install_step_and_only_undo_setups_own_line(self, iss):
        assert "KeyWritesArg()" in _func(iss, "RunPostInstall")
        arg = _func(iss, "KeyWritesArg")
        assert re.search(r"WizardIsTaskSelected\('service\\keywrites'\) then\s+Result := ' --key-writes on'", arg)
        assert re.search(r"else if SetupOwnsKeyWrites then\s+Result := ' --key-writes off'", arg)
        assert "SetupOwnsKeyWrites := GetPreviousData('KeyWrites', '') <> ''" in _func(iss, "InitializeWizard")
        reg = _func(iss, "RegisterPreviousData")
        # Saved before the install step runs: once owned, it never goes back
        # to '', so a removal that failed is sent again next run.
        assert re.search(r"KeyWrites := '1'\s+else if SetupOwnsKeyWrites then\s+KeyWrites := '0';", reg)
        assert "SetPreviousData(PreviousDataKey, 'KeyWrites', KeyWrites)" in reg

    def test_own_exit_code(self, iss):
        code = _func(iss, "GetCustomSetupExitCode")
        assert "Result := 101" in code and code.index("100") < code.index("101")

    def test_update_stops_the_service_before_replacing_files(self, iss):
        prepare = _func(iss, "PrepareToInstall")
        assert (prepare.index("DataDirWriteProblem(") < prepare.index("StopBackgroundService(")
                < prepare.index("StopRunningServer("))

    def test_uninstall_removes_the_service_first_and_stops_if_it_cant(self, iss):
        # Not in InitializeUninstall: Inno's confirmation comes after it, and
        # a No there must leave the service in place.
        assert "RemoveService()" not in _func(iss, "InitializeUninstall")
        step = _func(iss, "CurUninstallStepChanged")
        assert re.search(r"if CurUninstallStep = usAppMutexCheck then\s*begin\s*"
                         r"if not RemoveService\(\) then\s*Abort;\s*Exit;\s*end;", step)
        # Before anything is deleted, which starts at usPostUninstall.
        assert step.index("usAppMutexCheck") < step.index("usPostUninstall") < step.index("DeleteTree(")
        remove = _func(iss, "RemoveService")
        assert "RunServiceHelper(AdminDir(), UninstallServiceArgs())" in remove
        assert "if not Result then" in remove

    def test_both_service_removals_name_the_install_asking(self, iss):
        # The admin folder is shared by every install on the PC; service.py
        # keeps a service another install owns only when told who asks.
        args = _func(iss, "UninstallServiceArgs")
        assert "'--install-root \"' + ExpandConstant('{app}') + '\" uninstall'" in args
        assert "RunServiceHelper(AdminDir(), UninstallServiceArgs())" in _func(iss, "RemoveService")
        assert "RunServiceHelper(AdminDir(), UninstallServiceArgs())" in _func(iss, "ConfigureService")
        assert "'uninstall')" not in iss

    def test_uninstall_can_be_run_again_over_a_half_removed_service(self, iss):
        present = _func(iss, "ServiceOrAdminDirPresent")
        assert "ServiceInstalled()" in present and "\\helper\\python\\python.exe" in present
        assert "if not ServiceOrAdminDirPresent() or ServiceBelongsToOtherInstall() then" in _func(iss, "RemoveService")
        assert "ServiceOrAdminDirPresent()" in _func(iss, "ConfigureService")

    def test_a_service_another_install_owns_is_never_stopped_or_removed(self, iss):
        # A second Windows account installing per-user on a PC whose owner
        # runs the service: no administrator prompt, and the owner's service
        # keeps running whether the box is ticked or not.
        stop = _func(iss, "StopBackgroundService")
        assert re.search(r"Result := '';\s+if ServiceBelongsToOtherInstall\(\) then\s+Exit;", stop)
        assert stop.index("ServiceBelongsToOtherInstall()") < stop.index("RunServiceHelper(")
        assert re.search(r"else if ServiceOrAdminDirPresent\(\) and not ServiceBelongsToOtherInstall\(\) then\s+"
                         r"ServiceFailed := not RunServiceHelper\(AdminDir\(\), UninstallServiceArgs\(\)\);",
                         _func(iss, "ConfigureService"))
        remove = _func(iss, "RemoveService")
        assert remove.index("ServiceBelongsToOtherInstall()") < remove.index("RunServiceHelper(")
        owner = _func(iss, "ServiceBelongsToOtherInstall")
        assert "(Root <> '') and (CompareText(Root, JsonEscaped(ExpandConstant('{app}'))) <> 0)" in owner
        assert "AdminDir() + '\\helper\\config.json'" in _func(iss, "ServiceConfigRoot")

    def test_setup_reads_the_owner_from_config_json_as_service_py_writes_it(self, iss):
        """JsonEscaped and ServiceConfigRoot in baihe.iss, step for step,
        against the json.dumps service.py writes config.json with."""
        import json
        service_py = _read(os.path.join(ROOT, "installer", "service.py"))
        # Setup compares escaped text; non-ASCII written raw would never match.
        assert "ensure_ascii" not in service_py
        assert '"install_root": str(lay.root)' in service_py

        def escaped(path):
            # Pascal strings are UTF-16, so a character outside the BMP is two units.
            raw = path.encode("utf-16-le")
            out = ""
            for i in range(0, len(raw), 2):
                c = raw[i] | raw[i + 1] << 8
                ch = chr(c)
                if ch == "\\":
                    out += "\\\\"
                elif ch == '"':
                    out += '\\"'
                elif c < 32 or c > 126:
                    out += "\\u" + format(c, "04X").lower()
                else:
                    out += ch
            return out

        def config_root(text):
            key = '"install_root"'
            i = text.find(key)
            if i < 0:
                return ""
            i += len(key)
            while i < len(text) and text[i] in " :\t":
                i += 1
            if i >= len(text) or text[i] != '"':
                return ""
            i += 1
            start = i
            while i < len(text) and text[i] != '"':
                if text[i] == "\\":
                    i += 1
                i += 1
            return text[start:i] if i < len(text) else ""

        owner = "C:\\Users\\Sample\\AppData\\Local\\Programs\\Baihe Studio"
        for root in (owner, "C:\\", "D:\\\u674e\u660e\\Baihe", "E:\\Jo\u2019s \U0001f338 apps\\Baihe",
                     "C:\\Program Files (x86)\\Baihe~1"):
            text = json.dumps({"install_root": root, "data_dir": "C:\\d", "api_port": 8600}, indent=2) + "\n"
            assert config_root(text) == escaped(root), root
        other = "C:\\Users\\Other\\AppData\\Local\\Programs\\Baihe Studio"
        text = json.dumps({"install_root": owner, "data_dir": "C:\\d"}, indent=2)
        assert config_root(text).lower() != escaped(other).lower()
        assert config_root(text).lower() == escaped(owner.upper()).lower()
        assert config_root("{}") == "" and config_root('{"install_root": 5}') == ""
        assert config_root('{"install_root": "C:\\\\x') == ""

    def test_service_menu_runs_the_admin_folders_copy(self, iss):
        menus = [e for e in _entries(iss, "Icons") if "service_menu.ps1" in e]
        assert len(menus) == 1 and menus[0].endswith("Tasks: service")
        assert ('-File ""{commonpf64}\\Baihe Studio Services\\helper\\lib\\installer\\'
                'service_menu.ps1"""') in menus[0]
        assert 'Filename: "{sys}\\WindowsPowerShell\\v1.0\\powershell.exe"' in menus[0]
        assert "{app}\\service" not in menus[0]

    def test_nothing_but_the_service_is_added(self, iss):
        # No firewall, router or second-listener step belongs to the installer.
        for needle in ("netsh", "firewall", "caddy", "upnp"):
            assert needle not in iss.lower(), needle


class TestPascalPitfalls:
    """Two ways the [Code] section has broken the compile before."""

    def test_no_line_starts_with_a_hash(self, iss):
        # ISPP reads a line starting with '#' as a preprocessor directive.
        code = iss.split("[Code]", 1)[1]
        assert not re.search(r"^\s*#\d", code, re.M)

    def test_no_brace_comment_mentions_a_constant(self, iss):
        # A { } comment ends at the first '}', so '{app}' inside one breaks it.
        code = iss.split("[Code]", 1)[1]
        for comment in re.findall(r"\{[^}]*\}", code):
            assert not comment.startswith("{ "), comment


@pytest.fixture(scope="module")
def wf():
    return _read(WORKFLOW_PATH)


class TestWorkflow:
    def test_on_demand_only(self, wf):
        on = re.search(r"^on:\n(.*?)^\S", wf, re.M | re.S).group(1)
        assert "workflow_dispatch:" in on
        assert re.search(r"tags:\s*\n\s*-\s*\"installer-v\*\"", on)
        assert "pull_request" not in on
        assert "branches" not in on

    def test_windows_with_a_timeout(self, wf):
        assert "runs-on: windows-latest" in wf
        assert re.search(r"timeout-minutes: \d+", wf)

    def test_actions_pinned_by_commit_and_no_persisted_token(self, wf):
        uses = re.findall(r"uses:\s*(\S+)", wf)
        assert uses
        for ref in uses:
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), ref
        assert "persist-credentials: false" in wf

    def test_inno_setup_is_pinned_by_hash(self, wf):
        assert re.search(r'INNO_SHA256: "[0-9a-f]{64}"', wf)
        assert "Get-FileHash" in wf

    def test_smoke_test_covers_install_health_and_uninstall(self, wf):
        for needle in ("/VERYSILENT", "/DATADIR=", "--no-browser", "/api/health",
                       "unins000.exe", "library.db", "upload-artifact"):
            assert needle in wf, needle

    def test_smoke_test_covers_stop_and_clean_uninstall(self, wf):
        # Stop ends the server's children (smoke_child.py joins its job);
        # a /CLEAN uninstall removes Baihe's folders and nothing else; only
        # the Setup launch path (breakaway) leaves the server's job.
        for needle in ("--stop", "smoke_child.py", "outlived Stop", '"/CLEAN"',
                       "smoke_child.py --breakaway-check", "breakaway check failed",
                       "notbaihe_smoke_clean", "sentinel.txt",
                       "touched the first install's data folder"):
            assert needle in wf, needle

    def test_launcher_smoke_tests_opt_out_of_the_service(self, wf):
        assert wf.count('"/MERGETASKS=!service"') == 2

    def test_service_steps_cover_boot_start_restart_update_and_removal(self, wf):
        for needle in (
            "Get-Service BaiheStudio", "'Automatic'", "NT SERVICE\\BaiheStudio", "qprivs",
            "SeImpersonatePrivilege", "qfailure", "http://127.0.0.1:8600/api/health",
            "listening beyond 127.0.0.1:8600", "Stop-Process -Id $server.ProcessId",
            "processes left after stopping the service",
            "the update changed .env", '"the $name service is still installed"',
            "the BaiheStudio account still has access to the data folder",
        ):
            assert needle in wf, needle
        # Caddy is installed off. CI only checks that remote access is refused
        # without settings; it never turns it on, opens a port or adds a rule.
        for needle in ("New-NetFirewallRule", "netsh", "add rule", "--household-port"):
            assert needle not in wf, needle
        invocations = re.findall(r"^\s*& .*enable-remote.*$", wf, re.M)
        assert len(invocations) == 1 and invocations[0].rstrip().endswith("enable-remote")
        assert "expected 2 (refused)" in wf

    def test_dispatch_input_goes_through_env(self, wf):
        # Never pasted into a script (injection).
        assert "run: |" in wf
        for block in re.findall(r"run: \|\n(.*?)(?=\n\s*- (?:name|uses):|\Z)", wf, re.S):
            assert "github.event.inputs" not in block


class TestInstallerIdentityDoesNotDrift:
    """The same names are spelled in build_installer.py, baihe.iss,
    portable.py, launcher.py and postinstall.py. Nothing links them at
    runtime, so a rename in one place would only show up on a user's PC."""

    @pytest.fixture()
    def mods(self):
        import importlib
        import sys
        inst = os.path.join(ROOT, "installer")
        if inst not in sys.path:
            sys.path.insert(0, inst)
        return (importlib.import_module("build_installer"), importlib.import_module("postinstall"),
                importlib.import_module("portable"))

    def test_product_name_matches_manifest_and_the_ownership_check(self, iss, mods, tmp_path):
        import json
        bi = mods[0]
        (tmp_path / "wheels").mkdir()
        text = bi.write_manifest(tmp_path, "1.0.0").read_text(encoding="utf-8")
        product = json.loads(text)["product"]
        assert re.search(rf'^#define AppName "{re.escape(product)}"', iss, re.M)
        # The Pascal check matches the manifest's JSON text exactly.
        assert f"Pos('\"product\": \"{product}\"', Manifest)" in iss
        assert f'"product": "{product}"' in text

    def test_installer_file_name_prefix(self, iss):
        src = _read(os.path.join(ROOT, "installer", "build_installer.py"))
        prefix = "BaiheStudio-Setup-"
        assert f'f"{prefix}{{version}}.exe"' in src
        assert _setup_value(iss, "OutputBaseFilename") == prefix + "{#AppVersion}"

    def test_marker_files_agree_with_the_installer_script(self, iss, mods):
        bi, post, portable = mods
        assert post.MARKER_NAME == "INSTALLED"
        assert os.path.basename(portable._INSTALLED_MARKER_PATH) == post.MARKER_NAME
        assert os.path.basename(portable._MARKER_PATH) == "PORTABLE"
        # Never shipped in the payload, and the script reads the same name.
        assert {"INSTALLED", "PORTABLE"} <= set(bi.EXCLUDED_FILE_NAMES)
        assert "app\\INSTALLED" in iss

    def test_launcher_file_names_agree_with_the_installer_script(self, iss, mods):
        launcher_src = _read(os.path.join(ROOT, "installer", "launcher.py"))
        post_src = _read(os.path.join(ROOT, "installer", "postinstall.py"))
        names = {}
        for const in ("PID_FILE_NAME", "TOKEN_FILE_NAME", "START_LOCK_NAME", "SERVER_LOG_NAME"):
            names[const] = re.search(rf'^{const} = "([^"]+)"', launcher_src, re.M).group(1)
        assert names == {"PID_FILE_NAME": "server.pid", "TOKEN_FILE_NAME": "shutdown.token",
                         "START_LOCK_NAME": "starting.lock", "SERVER_LOG_NAME": "server.log"}
        assert mods[1].LOG_NAME == "install.log"
        for name in (*names.values(), os.path.basename(mods[2].server_lock_path()), mods[1].LOG_NAME):
            assert f"\\launcher\\{name}'" in iss, f"uninstaller doesn't delete {name}"
        assert 'Path(portable.data_dir()) / "launcher"' in launcher_src
        assert 'log_dir = data / "launcher"' in post_src
        assert "RemoveDir(UninstDataDir + '\\launcher')" in iss

    def test_wheel_lock_name(self, mods):
        bi, post, _ = mods
        assert post.LOCK_NAME == bi.WHEEL_LOCK.name == "wheels.lock.txt"


class TestUninstallLibraryConfirmation:
    def test_interactive_library_delete_needs_the_typed_word(self, iss):
        confirm = _func(iss, "ConfirmLibraryDelete")
        assert "AskTypedWord(" in confirm and "CompareStr(Typed, 'DELETE') = 0" in confirm
        # Both must hold: the confirming button and the exact word in capitals.
        assert ", Typed) and\n    (CompareStr(Typed, 'DELETE') = 0);" in confirm
        assert "backups are inside it by default" in confirm and "SizeText(" in confirm
        init = _func(iss, "InitializeUninstall")
        assert "if Result and DeleteLibrary and not ConfirmLibraryDelete() then" in init
        declined = init[init.index("not ConfirmLibraryDelete()"):]
        # Keeping the library also cancels "Remove everything", which would take it too.
        assert "CleanAll := False;" in declined and "DeleteLibrary := False;" in declined

    def test_the_typed_word_form_keeps_the_library_unless_confirmed(self, iss):
        # Inno Setup's Pascal Script has no InputQuery: ISCC stops on it.
        assert "InputQuery(" not in iss
        ask = _func(iss, "AskTypedWord")
        # Typed starts empty and is only filled from the box after the confirming
        # button, so Cancel, Esc or closing the window keep the library.
        assert ask.index("Typed := '';") < ask.index("ShowModal()")
        assert "Result := Form.ShowModal() = mrOk;" in ask
        assert "if Result then\n      Typed := Edit.Text;" in ask
        assert "Edit.Text := '';" in ask
        assert "CancelButton.ModalResult := mrCancel;" in ask and "CancelButton.Cancel := True;" in ask
        # What to type has its own line above the box, so a long prompt can't hide it.
        assert "InstructionText.Caption := Instruction;" in ask
        assert ask.index("InstructionText.Caption") < ask.index("Edit := TNewEdit.Create(Form);")
        confirm = _func(iss, "ConfirmLibraryDelete")
        assert "'Type DELETE in capital letters to delete it. Anything else keeps it.', Typed)" in confirm

    def test_silent_uninstall_is_not_prompted(self, iss):
        init = _func(iss, "InitializeUninstall")
        assert init.index("ConfirmLibraryDelete") > init.index("else if (UninstDataDir")

    def test_summary_lists_leftovers_without_deleting_them(self, iss):
        step = _func(iss, "CurUninstallStepChanged")
        for needle in ("HF_HOME", "TORCH_HOME", "OLLAMA_MODELS", "winget"):
            assert needle in step
        assert "DeleteTree(EnvOrDefault" not in step
        assert "DelTree" not in _func(iss, "NoteShared")

    def test_declining_the_word_restores_the_boxes_remove_everything_ticked(self, iss):
        init = _func(iss, "InitializeUninstall")
        declined = init[init.index("not ConfirmLibraryDelete()"):]
        # Without this, Remove everything + Yes + a mistyped word still deletes
        # .env and model_cache (AskWhatToDelete set them from CleanAll).
        restore = re.search(r"if CleanAll then\s+begin\s+DeleteSettings := PrevSettings;\s+"
                            r"DeleteModels := PrevModels;\s+end;\s+CleanAll := False;", declined)
        assert restore


class TestPythonFolderReplacement:
    def test_old_python_minor_is_deleted_only_when_the_new_dll_is_missing(self, iss):
        entries = [e for e in _entries(iss, "InstallDelete") if '"{app}\\python"' in e]
        assert len(entries) == 1 and "Check: PythonIsOtherVersion" in entries[0]
        assert "FileExists(ExpandConstant('{app}\\python\\{#PythonDll}'))" in _func(iss, "PythonIsOtherVersion")

    def test_default_dll_matches_the_bundled_python_and_the_build_passes_it(self, iss):
        import sys
        sys.path.insert(0, os.path.join(ROOT, "installer"))
        import build_installer as bi
        dll = "python" + "".join(bi.PYTHON_VERSION.split(".")[:2]) + ".dll"
        assert f'#define PythonDll "{dll}"' in iss
        assert f"/DPythonDll={dll}" in bi.iscc_command("ISCC.exe", "p", "o", "0.1.0", 1)

    def test_an_older_setup_is_refused_over_a_newer_python_minor(self, iss):
        body = _func(iss, "InstalledPythonIsNewer")
        assert "{app}\\python\\python3*.dll" in body and "'{#PythonDll}'" in body
        assert "Length(FindRec.Name) = Length(Mine)" in body and "FindClose(FindRec)" in body
        prepare = _func(iss, "PrepareToInstall")
        assert prepare.index("InstalledPythonIsNewer()") < prepare.index("StopBackgroundService()")


def test_setup_names_the_same_boot_service_as_service_py(iss):
    # A different name would make ServiceInstalled() false: Setup would skip
    # stopping the service and then hit files it holds open.
    from installer import service_layout
    assert f"AppServiceName = '{service_layout.APP_SERVICE}';" in iss


def test_a_silent_automatic_update_starts_the_app_again_without_a_window(iss):
    from services import update_service
    assert "/RESTARTAPP=1" in update_service.SILENT_SETUP_ARGS
    # Not a [Run] entry: those run before the packages install and before the service is
    # back, so the app took the service's ports and the service crash-looped.
    assert not [e for e in _entries(iss, "Run") if "--no-browser" in e]
    step = _func(iss, "RestartAppAfterSilentUpdate")
    assert "--no-browser" in step and "ewNoWait" in step and "SW_HIDE" in step
    assert "WizardIsTaskSelected('service') and not ServiceFailed" in step
    post = _func(iss, "CurStepChanged")
    assert post.index("RunPostInstall();") < post.index("ConfigureService();") < post.index("RestartAppAfterSilentUpdate();")
    assert re.search(r"function RestartAfterSilentUpdate\(\): Boolean;\s*begin\s*Result := "
                     r"WizardSilent\(\) and \(ExpandConstant\('\{param:RESTARTAPP\|0\}'\) = '1'\)"
                     r" and PackagesInstalled\(\);", iss)
