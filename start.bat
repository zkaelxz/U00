@echo off
setlocal enabledelayedexpansion
REM start.bat -- the one-command Windows launcher.
REM
REM Double-click this (or the desktop shortcut make_shortcut.bat creates)
REM to set up and run Baihe Studio with no typed commands: it creates the
REM venv, installs dependencies, runs check_setup.py, starts the app
REM server (`python -m api`) on http://127.0.0.1:8600/ and opens it in its
REM own window once /api/health answers. The server also serves the
REM prebuilt React app (frontend\dist), so no Node.js is needed to run it.
REM Safe to run more than once: if the app is already running, this just
REM opens a window pointed at it instead of starting a second copy.
REM
REM Loopback only (127.0.0.1) on purpose: sign-in is optional and off by
REM default (BAIHE_API_AUTH), and with it off every request is the local
REM owner, so the API must not be reachable from other devices. Household
REM access goes through Caddy and the household listener instead
REM (docs/remote-access-decision.md, docs/household-access.md).
REM This script forces BAIHE_API_HOST=127.0.0.1 even if it is set elsewhere.
REM
REM   start.bat            -- normal launch
REM   start.bat --portable -- also turns on portable mode for this run
REM                            (see portable.py; a PORTABLE marker file
REM                            next to this script does the same thing
REM                            without needing the flag every time)
REM   start.bat --ci       -- non-interactive. Runs the exact
REM                            same bootstrap (venv, deps, dependency
REM                            check, wait for /api/health to answer), but
REM                            skips opening a browser window and never
REM                            calls `pause` -- so it can run unattended
REM                            on a CI runner. Exits 0 once /api/health
REM                            answers (the server keeps running), non-zero
REM                            if it never does. A missing frontend\dist is
REM                            only a warning here (API-only). Same effect
REM                            as setting the BAIHE_CI environment variable.
REM   start.bat --server-only -- same browser-skip/no-pause behavior as
REM                            --ci, for running the server on its own and
REM                            opening http://127.0.0.1:8600/ yourself.
REM                            Still loopback only (no LAN access until the
REM                            API has authentication). Same effect as
REM                            setting BAIHE_SERVER_ONLY.
REM   start.bat --build-frontend -- developers only: always rebuild
REM                            frontend\dist (npm ci, npm run build in
REM                            frontend\), even if one exists. Needs Node.js. The installed
REM                            app ships frontend\dist prebuilt.
REM   start.bat --python-version 3.13 -- pin the Python version
REM                            used to create the venv, via the `py`
REM                            launcher (`py -3.13`), for an optional
REM                            dependency that needs a specific version.
REM                            A PYTHON_VERSION marker file next to this
REM                            script (containing just "3.13") does the
REM                            same thing without needing the flag every
REM                            time -- same pattern as the PORTABLE marker.
REM                            Falls back to plain `python` when neither
REM                            is set, so nothing changes by default.
REM   start.bat --no-update -- skip the automatic update for this run. A
REM                            NOUPDATE marker file next to this script
REM                            (any contents) turns it off for good -- same
REM                            pattern as the PORTABLE marker. Without
REM                            either, a git checkout on the baihe-subtitler
REM                            branch is fast-forwarded to origin before
REM                            launch (see the "Auto-update" section; it
REM                            never touches edited files, other branches,
REM                            or a copy whose app is already running).

cd /d "%~dp0"
REM shift in the loop below moves %0 too, so the relaunch after an update needs this.
set "SELF=%~f0"

:parse_args
if "%~1"=="" goto :args_done
if /i "%~1"=="--portable" set BAIHE_PORTABLE=1
if /i "%~1"=="--ci" set BAIHE_CI=1
if /i "%~1"=="--server-only" set BAIHE_SERVER_ONLY=1
if /i "%~1"=="--build-frontend" set BAIHE_BUILD_FRONTEND=1
if /i "%~1"=="--no-update" set BAIHE_NO_UPDATE=1
if /i "%~1"=="--python-version" (
    set PYTHON_VERSION=%~2
    shift
)
shift
goto :parse_args
:args_done
REM Both unattended modes skip every pause; the flags stay separate because
REM the end-of-run messages differ.
if defined BAIHE_CI set BAIHE_NOPAUSE=1
if defined BAIHE_SERVER_ONLY set BAIHE_NOPAUSE=1

if not defined PYTHON_VERSION if exist PYTHON_VERSION (
    set /p PYTHON_VERSION=<PYTHON_VERSION
)

REM Loopback only until the API has authentication -- never 0.0.0.0.
set BAIHE_API_HOST=127.0.0.1
REM Closing this window must run the app's clean stop, not Intel Fortran's abort.
if not defined FOR_DISABLE_CONSOLE_CTRL_HANDLER set FOR_DISABLE_CONSOLE_CTRL_HANDLER=1
REM Turn on the PC-only API-key form in Settings (decided 2026-09-29).
REM Key writes are still refused unless the request comes from this PC
REM itself (loopback peer and Host, no proxy headers, and Origin, if sent,
REM is loopback;
REM api/routers/settings_routes.py:_require_local_admin). Keys go to .env
REM and their values are never returned. Set BAIHE_API_ALLOW_KEY_WRITES=0
REM before running this script to opt out.
if not defined BAIHE_API_ALLOW_KEY_WRITES set BAIHE_API_ALLOW_KEY_WRITES=1
if not defined BAIHE_API_PORT set BAIHE_API_PORT=8600
set PORT=%BAIHE_API_PORT%
set "APP_URL=http://127.0.0.1:%PORT%/"
set VENV_DIR=venv
set PY="%VENV_DIR%\Scripts\python.exe"

REM The copy start.bat starts after an update continues the first one's output.
if not defined BAIHE_UPDATE_OLD (
    echo ============================================
    echo   Baihe Studio
    echo ============================================
    echo.
)

REM --- Python check -----------------------------------------------------
REM `where python` only confirms a file named python.exe exists somewhere
REM on PATH -- Windows ships a non-functional stub at
REM ...\WindowsApps\python.exe (the Microsoft Store "App execution
REM alias") that satisfies that check even with no real Python installed,
REM or with a real install shadowed by the stub earlier on PATH. Actually
REM running it and checking its exit code/output is the only way to tell
REM a real interpreter from the stub, which prints the Store message and
REM exits non-zero.
if defined PYTHON_VERSION (
    set PYCMD=py -%PYTHON_VERSION%
) else (
    set PYCMD=python
)
%PYCMD% --version >nul 2>nul
if errorlevel 1 (
    if defined PYTHON_VERSION (
        echo Python %PYTHON_VERSION% wasn't found via the "py" launcher.
        echo.
        echo Install Python %PYTHON_VERSION% from https://python.org/downloads/
        echo ^(the "py" launcher is installed automatically with it^), then run
        echo this again.
    ) else (
        where python >nul 2>nul
        if errorlevel 1 (
            echo Python wasn't found on PATH.
            echo.
            echo Install Python 3.13 or newer from https://python.org/downloads/
            echo and make sure to tick "Add python.exe to PATH" during setup,
            echo then run this again.
            echo ^(setup.bat on this PC can check and install what is missing.^)
        ) else (
            echo Python is on PATH but isn't runnable -- this is the
            echo Microsoft Store's non-functional "App execution aliases" stub,
            echo not a real Python install.
            echo.
            echo Fix: Settings -^> Apps -^> Advanced app settings -^> App execution aliases
            echo -^> turn OFF both "App Installer python.exe" and "App Installer python3.exe",
            echo then run this again. If Python genuinely isn't installed, install
            echo it from https://python.org/downloads/ first.
        )
    )
    if not defined BAIHE_NOPAUSE pause
    exit /b 1
)

REM --- Virtual environment ------------------------------------------------
REM A newer Python installed beside an old one often is not first on PATH. Set outside the
REM block below, which expands %PYCMD% before running any of it.
if not defined PYTHON_VERSION if not exist %PY% (
    python -c "import sys; sys.exit(0 if sys.version_info[:3] >= (3, 13, 6) else 1)" >nul 2>nul
    if errorlevel 1 (
        py -3.13 -c "import sys; sys.exit(0 if sys.version_info[:3] >= (3, 13, 6) else 1)" >nul 2>nul
        if not errorlevel 1 set "PYCMD=py -3.13"
    )
)
if not exist %PY% (
    REM Only when making a venv: an existing one keeps running the Python it
    REM was made from, whatever `python` on PATH is now.
    REM Exit 1 = older than 3.13.6 (MIN_PYTHON in diagnostics.py says why). 2 = newer than 3.13:
    REM CI and the installer use 3.13, and PaddleOCR has no wheel for 3.14.
    %PYCMD% -c "import sys; v = sys.version_info[:2]; sys.exit(1 if sys.version_info[:3] < (3, 13, 6) else 2 if v > (3, 13) else 0)" >nul 2>nul
    if errorlevel 2 (
        echo Python is newer than 3.13. Baihe Studio is tested on 3.13, and the optional
        echo PaddleOCR package has no build for this Python yet. Starting anyway; to use
        echo 3.13 instead, install it and run start.bat --python-version 3.13
    ) else if errorlevel 1 (
        echo Python found, but older than 3.13.6.
        echo.
        echo Install or update Python 3.13 from https://python.org/downloads/
        echo and make sure to tick "Add python.exe to PATH" during setup,
        echo then run this again.
        if defined PYTHON_VERSION (
            echo Python %PYTHON_VERSION% was asked for by the PYTHON_VERSION file or
            echo --python-version: delete that file, or use --python-version 3.13.
        )
        echo ^(setup.bat on this PC can check and install what is missing.^)
        if not defined BAIHE_NOPAUSE pause
        exit /b 1
    )
    echo Setting up a virtual environment in "%VENV_DIR%\" ^(first run only^)...
    %PYCMD% -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo.
        echo Could not create the virtual environment. See the error above.
        if not defined BAIHE_NOPAUSE pause
        exit /b 1
    )
)
REM A venv keeps running the Python it was made from; once that Python is
REM upgraded, moved or uninstalled, every step below fails with pip's own
REM error, which doesn't say so. Deleting the venv is left to the owner: it
REM holds every optional package (torch alone is gigabytes).
%PY% -c "import sys" >nul 2>nul
if errorlevel 1 (
    echo The virtual environment in "%VENV_DIR%\" doesn't run any more: the Python it
    echo was made from was upgraded, moved or uninstalled. Delete the "%VENV_DIR%"
    echo folder and run this again to rebuild it ^(optional packages such as torch
    echo then have to be installed again from Diagnostics^).
    if not defined BAIHE_NOPAUSE pause
    exit /b 1
)

REM --- Auto-update (git working copy only) ------------------------------------
REM Fast-forwards a git clone to the newest commit of origin/baihe-subtitler
REM whose Tests run passed, before launch, so
REM nobody has to update by hand. Every skip path below
REM just prints one line (or nothing) and carries on with the version
REM already on disk; nothing here may fail the launch. Only a fast-forward
REM is ever attempted, so edited, committed or untracked files are never
REM overwritten, and no other git command that rewrites the working tree
REM is used.
REM
REM Not while the app is running: Python has already imported the old code
REM and the window is showing the old screens, so changing files under it
REM would only mix versions until the next restart. The "already running"
REM branch further down then just opens the window.
REM
REM cmd.exe re-reads a running .bat from a byte offset, so replacing this
REM very file mid-run can execute garbage. After a successful update this
REM script therefore starts a fresh copy of itself on one line (the whole
REM line is parsed before the merge's result can change the file) and
REM exits; BAIHE_UPDATE_OLD tells that copy to report instead of fetching.
if defined BAIHE_UPDATE_OLD goto :update_report
if defined BAIHE_CI goto :update_done
if defined BAIHE_SERVER_ONLY goto :update_done
if defined BAIHE_NO_UPDATE goto :update_done
if exist NOUPDATE goto :update_done
if exist INSTALLED goto :update_done
if not exist ".git" goto :update_done
where git >nul 2>nul
if errorlevel 1 goto :update_done
call :health_ok
if not errorlevel 1 goto :update_done

set "UPD_BRANCH="
for /f "delims=" %%B in ('git rev-parse --abbrev-ref HEAD 2^>nul') do set "UPD_BRANCH=%%B"
if not defined UPD_BRANCH goto :update_no_git
if not "%UPD_BRANCH%"=="baihe-subtitler" goto :update_other_branch

set "UPD_DIRTY="
for /f "delims=" %%L in ('git status --porcelain --untracked-files=no 2^>nul') do set "UPD_DIRTY=1"
if defined UPD_DIRTY goto :update_dirty

set "UPD_OLD="
for /f %%H in ('git rev-parse HEAD 2^>nul') do set "UPD_OLD=%%H"
if not defined UPD_OLD goto :update_no_git

REM Offline or unreachable: give up after ~15 s of near-zero speed, and never
REM wait on a credential prompt.
set GIT_TERMINAL_PROMPT=0
git -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=15 fetch --quiet origin baihe-subtitler >nul 2>nul
if errorlevel 1 goto :update_fetch_failed
set "GIT_TERMINAL_PROMPT="

set "UPD_NEW="
for /f %%H in ('git rev-parse FETCH_HEAD 2^>nul') do set "UPD_NEW=%%H"
if not defined UPD_NEW goto :update_fetch_failed
if "%UPD_NEW%"=="%UPD_OLD%" goto :update_done
git merge-base --is-ancestor %UPD_OLD% %UPD_NEW% >nul 2>nul
if errorlevel 1 goto :update_not_ff

REM About one push in ten fails its tests: move only as far as the newest
REM commit whose Tests run on GitHub passed.
set "UPD_STATE="
set "UPD_WHY="
for /f "tokens=1,*" %%A in ('%PY% -m tools.update_target %UPD_OLD% %UPD_NEW% 2^>nul') do (
    set "UPD_STATE=%%A"
    set "UPD_WHY=%%B"
)
if not "%UPD_STATE%"=="ok" goto :update_not_green
set "UPD_NEW=!UPD_WHY!"

set "BAIHE_UPDATE_OLD=%UPD_OLD%"
set "UPD_WHY="
(for /f "delims=" %%L in ('git merge --ff-only --quiet %UPD_NEW% 2^>^&1') do set "UPD_WHY=!UPD_WHY! %%L") & git merge-base --is-ancestor %UPD_NEW% HEAD >nul 2>nul && (call "%SELF%" %* & exit /b !errorlevel!)
set "BAIHE_UPDATE_OLD="
if exist ".git\index.lock" (
    echo Not updated: git is busy, or an earlier git command was cut off and left ".git\index.lock" behind. Close other git programs; if none is running, delete that file. Starting the version on this PC.
) else (
    if defined UPD_WHY goto :update_merge_said
    echo Not updated: git could not apply the update. Starting the version on this PC.
)
goto :update_done

:update_merge_said
echo Not updated: git could not apply the update. Git said: !UPD_WHY! Starting the version on this PC.
goto :update_done

:update_no_git
echo Not updated: this folder's git information could not be read. Starting the version on this PC.
goto :update_done

:update_other_branch
echo Not updated: this copy is not on the baihe-subtitler branch. Starting the version on this PC.
goto :update_done

:update_dirty
echo Not updated: some of the program files in this folder were edited, or an earlier update was cut off part way ^(run git status to see which^). Starting the version on this PC.
goto :update_done

:update_fetch_failed
set "GIT_TERMINAL_PROMPT="
echo Not updated: could not reach GitHub ^(offline?^). Starting the version on this PC.
goto :update_done

:update_not_green
if not defined UPD_WHY set "UPD_WHY=Couldn't check which versions passed their tests."
echo Not updated: !UPD_WHY! Starting the version on this PC.
goto :update_done

:update_not_ff
echo Not updated: this copy has changes of its own that the update would not sit on top of. Starting the version on this PC.
goto :update_done

REM Runs only in the fresh copy started after a successful update.
:update_report
set "UPD_OLD=%BAIHE_UPDATE_OLD%"
set "UPD_NEW="
for /f %%H in ('git rev-parse HEAD 2^>nul') do set "UPD_NEW=%%H"
set "UPD_SHORT="
for /f %%H in ('git rev-parse --short HEAD 2^>nul') do set "UPD_SHORT=%%H"
set "UPD_COUNT="
for /f %%N in ('git rev-list --count %UPD_OLD%..%UPD_NEW% 2^>nul') do set "UPD_COUNT=%%N"
if "%UPD_COUNT%"=="1" (
    echo Updated to %UPD_SHORT%: 1 new commit.
) else (
    echo Updated to %UPD_SHORT%: %UPD_COUNT% new commits.
)
REM git prints the subjects itself so that characters cmd treats as special
REM in a commit message are shown as written.
git log -n 5 --format="  - %%s" %UPD_OLD%..%UPD_NEW%

set "UPD_DEPS="
for /f "delims=" %%F in ('git diff --name-only %UPD_OLD% %UPD_NEW% -- requirements-core.txt constraints.txt 2^>nul') do set "UPD_DEPS=1"
if defined UPD_DEPS set BAIHE_FORCE_DEPS=1

REM frontend\dist is not tracked, so the screens only change when rebuilt.
set "UPD_UI="
for /f "delims=" %%F in ('git diff --name-only %UPD_OLD% %UPD_NEW% -- frontend/src frontend/public frontend/index.html frontend/package.json frontend/package-lock.json frontend/vite.config.ts frontend/tsconfig.json frontend/tsconfig.app.json 2^>nul') do set "UPD_UI=1"
if not defined UPD_UI goto :update_done
if defined BAIHE_BUILD_FRONTEND goto :update_done
where npm >nul 2>nul
if errorlevel 1 goto :update_no_npm
set BAIHE_BUILD_FRONTEND=1
set BAIHE_AUTO_BUILD=1
goto :update_done

:update_no_npm
echo The app's screens were not rebuilt because Node.js was not found, so the
echo screens still look like the old version. To get the new ones: install
echo Node.js 22 and run start.bat --build-frontend.
:update_done

REM --- Dependencies --------------------------------------------------------
REM Checks every package requirements-core.txt actually installs, not
REM just one of them -- a stale or partially-installed venv where one
REM package still imports fine but something else is missing used to
REM make this skip the install step entirely and fail later with a much
REM less clear error. Keep the import list in :core_imports_ok in
REM sync with requirements-core.txt's own packages. An update that changed the
REM requirements or constraints files skips the check and installs anyway.
REM If that install fails (offline, say) but the packages already here still
REM import, start anyway: an update from away must not leave the app down.
if defined BAIHE_FORCE_DEPS set "DEPS_RETRY=1"
if defined BAIHE_FORCE_DEPS goto :install_deps
REM The forced install above happens only on the run that updated; if it
REM failed or was closed, the requirement files differ from the last install
REM that finished here (check_setup.py keeps that stamp in the venv).
%PY% check_setup.py --deps-changed >nul 2>nul
if not errorlevel 1 (
    set "DEPS_RETRY=1"
    goto :install_deps
)
call :core_imports_ok
if not errorlevel 1 goto :deps_ready
:install_deps
echo Installing dependencies -- this can take a few minutes the first time...
%PY% -m pip install -r requirements-core.txt -c constraints.txt
if errorlevel 1 goto :install_deps_failed
%PY% check_setup.py --deps-installed >nul 2>nul
echo.
goto :deps_ready

:install_deps_failed
echo.
echo Installing dependencies failed -- see the error above.
REM A retry owed from an earlier update (offline now, say) must not stop a
REM start whose packages still import: before the retry existed it started.
if defined DEPS_RETRY call :core_imports_ok
if defined DEPS_RETRY if not errorlevel 1 (
    echo Starting the version on this PC.
    echo.
    goto :deps_ready
)
echo A common fix: %PY% -m pip install --upgrade pip
if not defined BAIHE_NOPAUSE pause
exit /b 1

:deps_ready

REM --- Plain-words setup check (ffmpeg, JS runtime, CUDA) -----------------
%PY% check_setup.py
echo.

REM --- Prebuilt React app (frontend\dist) -----------------------------------
REM End users never need Node.js: the installed app ships frontend\dist
REM prebuilt (installer/build_installer.py). npm only ever runs
REM here when a developer passes --build-frontend, or in a git checkout whose
REM screens' source is newer than the built copy (edits the updater never saw:
REM a hand-checked-out branch, a dirty tree, --no-update). INSTALLED copies and
REM folders without .git are never rebuilt; a failed rebuild keeps the old screens.
if defined BAIHE_BUILD_FRONTEND goto :build_frontend
if exist INSTALLED goto :stale_check_done
if not exist ".git" goto :stale_check_done
if not exist "frontend\dist\index.html" goto :stale_check_done
where npm >nul 2>nul
if errorlevel 1 goto :stale_check_done
powershell -NoProfile -Command "$d=(Get-Item 'frontend\dist\index.html').LastWriteTime; $f=@(Get-ChildItem 'frontend\src','frontend\public' -Recurse -File -ErrorAction SilentlyContinue)+@('index.html','package.json','package-lock.json','vite.config.ts','tsconfig.json','tsconfig.app.json' | ForEach-Object { Get-Item (Join-Path 'frontend' $_) -ErrorAction SilentlyContinue }); if ($f | Where-Object { $_.LastWriteTime -gt $d }) { exit 1 } else { exit 0 }" >nul 2>nul
if not errorlevel 1 goto :stale_check_done
echo The app's screens are older than their source -- rebuilding frontend\dist.
set BAIHE_BUILD_FRONTEND=1
set BAIHE_AUTO_BUILD=1
goto :build_frontend
:stale_check_done
if exist "frontend\dist\index.html" goto :frontend_ready
if defined BAIHE_CI goto :frontend_missing_noninteractive
if defined BAIHE_SERVER_ONLY goto :frontend_missing_noninteractive
REM A fresh git clone has no frontend\dist (it is not tracked), so build it here
REM instead of making the user find --build-frontend. Not for INSTALLED copies:
REM those ship it prebuilt, so a missing one is a broken install, not a build job.
if exist INSTALLED goto :frontend_missing_stop
if not exist ".git" goto :frontend_missing_stop
where npm >nul 2>nul
if errorlevel 1 goto :frontend_missing_stop
echo The app's screens ^(frontend\dist^) aren't built yet -- building them now.
set BAIHE_BUILD_FRONTEND=1
goto :build_frontend
:frontend_missing_stop
echo The app's screens ^(frontend\dist^) aren't installed yet.
echo.
echo Next step: install Node.js 22 from https://nodejs.org/ ^(setup.bat can do it^),
echo open a NEW window and run start.bat again -- it will build the screens itself.
if not defined BAIHE_NOPAUSE pause
exit /b 1

:frontend_missing_noninteractive
echo WARNING: frontend\dist\index.html is missing -- the server will run API-only.
echo.
goto :frontend_ready

:build_frontend
where npm >nul 2>nul
if errorlevel 1 (
    echo --build-frontend needs Node.js and npm, and they weren't found on PATH.
    echo Install Node.js 22 from https://nodejs.org/, open a NEW window and run
    echo this again.
    echo setup.bat can install Node.js for you.
    if not defined BAIHE_NOPAUSE pause
    exit /b 1
)
set "NODE_V="
for /f "tokens=1-3 delims=v." %%A in ('node -v 2^>nul') do (set "NODE_V=%%A.%%B.%%C" & set /a "NODE_N=%%A*1000000+%%B*1000+%%C")
set "NODE_FLOOR="
if defined NODE_V if "!NODE_V:~0,3!"=="22." set "NODE_FLOOR=22023004"
if defined NODE_V if "!NODE_V:~0,3!"=="24." set "NODE_FLOOR=24022001"
if defined NODE_V if "!NODE_V:~0,3!"=="26." set "NODE_FLOOR=26012001"
if defined NODE_FLOOR if !NODE_N! LSS !NODE_FLOOR! echo WARNING: Node.js !NODE_V! has a known security flaw. Update to 22.23.4, 24.22.1, 26.12.1 or later from https://nodejs.org/
echo Building the React app ^(npm ci, npm run build^) -- a few minutes the first time...
pushd frontend
call npm ci
if errorlevel 1 goto :build_failed
call npm run build
if errorlevel 1 goto :build_failed
popd
if exist "frontend\dist\index.html" goto :frontend_ready
if defined BAIHE_AUTO_BUILD goto :frontend_ready
echo The build finished but frontend\dist\index.html still isn't there.
if not defined BAIHE_NOPAUSE pause
exit /b 1

:build_failed
popd
echo.
echo Building the React app failed -- see the npm error above.
if defined BAIHE_AUTO_BUILD (
    echo Starting with the screens already on this PC.
    goto :frontend_ready
)
if not defined BAIHE_NOPAUSE pause
exit /b 1

:frontend_ready

REM --- Already running? ----------------------------------------------------
call :health_ok
if not errorlevel 1 (
    echo Baihe Studio is already running at %APP_URL% -- opening a window on it.
    goto :open_window
)
call :port_is_open
if not errorlevel 1 (
    echo Something else is already using port %PORT%, and it isn't Baihe Studio
    echo ^(%APP_URL%api/health doesn't answer^). Close that program, or choose
    echo another port first, e.g.:  set BAIHE_API_PORT=8601
    if not defined BAIHE_NOPAUSE pause
    exit /b 1
)

REM --- The data folder ------------------------------------------------------
REM Asked here because the server's own refusal shows only in its minimized
REM window, which closes with it.
%PY% -c "import sys, portable; sys.exit(portable.missing_data_dir_message() or 0)"
if errorlevel 1 (
    if not defined BAIHE_NOPAUSE pause
    exit /b 1
)

REM --- Installs queued from Diagnostics ----------------------------------------
REM Packages whose files the running app had loaded (Windows can't replace
REM those) are installed here, before the server imports anything. It never
REM fails the launch; the outcome shows in Diagnostics > Packages.
%PY% -m pending_install

REM --- Start the server ------------------------------------------------------
REM The server reads this to know it can be restarted through this script
REM (services/source_update_service.py).
set "BAIHE_STARTED_BY_START_BAT=1"
echo Starting Baihe Studio at %APP_URL% ...
if defined BAIHE_CI goto :start_server_noninteractive
if defined BAIHE_SERVER_ONLY goto :start_server_noninteractive
start "Baihe Studio (server -- closing this window stops the app)" /min ^
    %PY% -m api
goto :server_started

:start_server_noninteractive
REM `start`'s own new-console-window creation can
REM fail with "ERROR: Input redirection is not supported, exiting the
REM process immediately." when run from a shell with no real console
REM attached -- exactly how GitHub Actions' Windows `cmd` shell runs this
REM script (a real, confirmed failure on this project's own Windows CI
REM job, not a hypothetical). PowerShell's Start-Process -NoNewWindow
REM launches the same process without ever going through cmd.exe's
REM `start` builtin, sidestepping that failure mode entirely -- used
REM here for --ci/--server-only specifically, since neither one wants or
REM needs a visible window anyway. The child inherits BAIHE_API_HOST/PORT.
powershell -NoProfile -Command ^
    "Start-Process -FilePath '%VENV_DIR%\Scripts\python.exe' -ArgumentList '-m api' -NoNewWindow -RedirectStandardOutput 'api_server.log' -RedirectStandardError 'api_server_err.log'"
:server_started

REM Waits for /api/health to answer before opening a window, so the first
REM thing you see isn't a "can't connect" page. About 60 tries, 1s apart.
set /a _tries=0
:wait_loop
call :health_ok
if not errorlevel 1 goto :open_window
set /a _tries+=1
if %_tries% GEQ 60 (
    echo.
    echo The server didn't answer at %APP_URL%api/health after about a minute --
    echo something went wrong while starting it. Check the "Baihe Studio ^(server^)"
    echo window ^(or api_server_err.log with --ci/--server-only^) for the error.
    if not defined BAIHE_NOPAUSE pause
    exit /b 1
)
REM Not `timeout`: it refuses to run when stdin is redirected, as it is for
REM the restart after Update Baihe, and the loop would then spin with no pause.
REM Two pings to the local machine take about a second.
ping -n 2 127.0.0.1 >nul
goto :wait_loop

REM --- Open its own window (Edge app mode, falling back down) ---------------
:open_window
REM The restart from Update Baihe (tools/restart_after_update.py) sets this: the window
REM that asked for the update is still open and reconnects by itself.
if defined BAIHE_NO_APP_WINDOW (
    echo /api/health is answering at %APP_URL% -- restarted by an update, not opening another window.
    exit /b 0
)
if defined BAIHE_CI (
    echo /api/health is answering at %APP_URL% -- CI mode, not opening a browser window.
    exit /b 0
)
if defined BAIHE_SERVER_ONLY (
    echo /api/health is answering at %APP_URL% -- server-only mode, not opening a browser window.
    exit /b 0
)

set "EDGE_EXE="
for %%P in (
    "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
    "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
    "%LocalAppData%\Microsoft\Edge\Application\msedge.exe"
) do if not defined EDGE_EXE if exist %%P set "EDGE_EXE=%%~P"
if defined EDGE_EXE (
    start "" "%EDGE_EXE%" --app=%APP_URL%
    goto :eof
)
where msedge >nul 2>nul
if not errorlevel 1 (
    start "" msedge --app=%APP_URL%
    goto :eof
)

set "CHROME_EXE="
for %%P in (
    "%ProgramFiles%\Google\Chrome\Application\chrome.exe"
    "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
    "%LocalAppData%\Google\Chrome\Application\chrome.exe"
) do if not defined CHROME_EXE if exist %%P set "CHROME_EXE=%%~P"
if defined CHROME_EXE (
    start "" "%CHROME_EXE%" --app=%APP_URL%
    goto :eof
)
where chrome >nul 2>nul
if not errorlevel 1 (
    start "" chrome --app=%APP_URL%
    goto :eof
)

echo Neither Edge nor Chrome was found in the usual places -- opening your
echo default browser instead ^(it won't look like its own window there^).
start "" %APP_URL%
goto :eof

REM --- Helper: sets errorlevel 0 if something answers on %PORT% ------------
:port_is_open
%PY% -c "import socket,sys; s=socket.socket(); s.settimeout(0.5); sys.exit(0 if s.connect_ex(('127.0.0.1', %PORT%))==0 else 1)" 2>nul
exit /b %errorlevel%

REM --- Helper: sets errorlevel 0 if the core packages import -----------------
:core_imports_ok
%PY% -c "import requests, urllib3, bs4, anthropic, fastapi, multipart, uvicorn, numpy, PIL; assert tuple(int(x) for x in urllib3.__version__.split('.')[:2]) >= (2, 6)" >nul 2>nul
exit /b %errorlevel%

REM --- Helper: sets errorlevel 0 if GET /api/health answers 200 -------------
:health_ok
%PY% -c "import sys,urllib.request as u; r=u.urlopen('http://127.0.0.1:%PORT%/api/health', timeout=1); sys.exit(0 if r.status==200 else 1)" >nul 2>nul
exit /b %errorlevel%
