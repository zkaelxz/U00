; installer/baihe.iss -- Baihe Studio's Windows installer (Step 80b).
; Design: docs/windows-installer-design.md. Build it with
; installer/build_installer.py, which assembles the payload and passes the
; /D defines below to ISCC (Inno Setup 6).
;
; What goes where:
;   {app}\python\   the bundled embeddable Python (plus whatever pip installs)
;   {app}\app\      the app's code and the prebuilt React app (frontend\dist)
;   data folder     library, .env (settings and API keys), model_cache --
;                   per user, chosen on the "Where to keep your library" page,
;                   default %LOCALAPPDATA%\Baihe Studio, and never part of the
;                   payload. The install step writes it into {app}\app\INSTALLED.
;
; Per-user install (no admin rights): {autopf} is %LOCALAPPDATA%\Programs here,
; so Diagnostics' Install buttons can add optional packages to {app}\python.
;
; Boot service (the "service" task, off by default so a plain install on a PC
; without the service shows no administrator prompt; an update keeps the choice made before):
; ticking it makes Setup ask for
; administrator permission once, after the files are copied, and
; {app}\service\helper\lib\installer\service.py creates the BaiheStudio
; service (python -m api on 127.0.0.1 and nothing else, started with
; Windows), on the default port or the user's BAIHE_API_PORT if set (a
; fresh install only: an update keeps the service's stored port). Once the
; service exists, the launcher uses the service's stored port, and the
; Start-menu item "Baihe Studio service" changes it (service.py set-port).
; An update stops it first,
; and uninstalling removes it. Unticking the task (or /MERGETASKS="!service")
; keeps the Start-menu launcher only.
;
; Silent install (CI, power users):
;   BaiheStudio-Setup-<v>.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /DIR="..." /DATADIR="..."
; Setup exits with code 100 if the files were copied but the Python packages
; didn't install (details in <data>\launcher\install.log), and 101 if the
; background service couldn't be set up (%ProgramFiles%\Baihe Studio Services\service.log).
; Silent uninstall ({app}\unins000.exe /VERYSILENT) keeps all user data; add /CLEAN
; to remove everything Baihe Studio made (clean uninstall).

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef AppVersionNumeric
  #define AppVersionNumeric "0.1.0.0"
#endif
#ifndef PayloadDir
  #define PayloadDir "..\build\installer\payload"
#endif
#ifndef OutputDir
  #define OutputDir "..\build\installer\output"
#endif
#ifndef ExtraDiskSpace
  #define ExtraDiskSpace "600000000"
#endif
#ifndef PythonDll
  #define PythonDll "python313.dll"
#endif
; No default for these two: a build without them would have nothing to check the
; elevated service step against (build_installer.py passes both).
#ifndef ServiceTreeDigest
  #error ServiceTreeDigest is not defined; build with installer/build_installer.py.
#endif
#ifndef StageScriptSha256
  #error StageScriptSha256 is not defined; build with installer/build_installer.py.
#endif
#define AppName "Baihe Studio"

[Setup]
AppId={{973BDBB4-4ADC-4E54-973B-682E2A04362F}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppName}
VersionInfoVersion={#AppVersionNumeric}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutputDir}
OutputBaseFilename=BaiheStudio-Setup-{#AppVersion}
SetupIconFile=..\assets\app_icon.ico
UninstallDisplayIcon={app}\app\assets\app_icon.ico
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; pip unpacks the bundled wheels after the file copy, so Inno's own
; free-space check has to count them (build_installer.py measures it).
ExtraDiskSpaceRequired={#ExtraDiskSpace}
SetupLogging=yes
CloseApplications=yes
RestartApplications=no
; One Setup at a time: a second click on "Install" in the app (or a second
; double-click) finds this mutex and Setup says it is already running.
SetupMutex=BaiheStudioSetupMutex,Global\BaiheStudioSetupMutex

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked
Name: "service"; Description: "Run Baihe Studio in the &background from startup (a Windows service; Setup asks for administrator permission)"; GroupDescription: "Startup:"; Flags: unchecked
; Off by default: other Windows accounts on this PC can reach the service's
; port, so saving keys through it is the owner's choice (it writes
; BAIHE_API_ALLOW_KEY_WRITES=1 to the data folder's .env).
Name: "service\keywrites"; Description: "Allow saving API keys in Settings (other accounts on this PC could change them too)"; Flags: unchecked dontinheritcheck

[InstallDelete]
; An upgrade replaces the code wholesale (so a deleted module can't linger).
; {app}\python goes too, but only when it isn't already this Setup's Python
; minor version: its site-packages holds wheels built for the previous minor
; (3.12 -> 3.13), which the new interpreter can't load. Later upgrades on the
; same minor keep the packages Diagnostics added (torch and the like).
Type: filesandordirs; Name: "{app}\python"; Check: PythonIsOtherVersion
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\service"
; The app-only update's journal (installer/app_swap.py): a full install
; replaces whatever state it describes. The kept app-<version> folders go in
; CurStepChanged, by name and only from a Baihe Studio install folder.
Type: filesandordirs; Name: "{app}\app-update"
; The kept core wheels are this Setup's, never an earlier one's: a restore
; picks them by the versions this Setup installs.
Type: filesandordirs; Name: "{app}\wheels"

[Registry]
; The sign-in recovery an interrupted app-only update registers; a full
; install or an uninstall leaves nothing for it to recover.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\RunOnce"; ValueName: "!BaiheStudioAppUpdate"; ValueType: none; Flags: deletevalue uninsdeletevalue

[Files]
Source: "{#PayloadDir}\python\*"; DestDir: "{app}\python"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#PayloadDir}\app\*"; DestDir: "{app}\app"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#PayloadDir}\service\*"; DestDir: "{app}\service"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#PayloadDir}\manifest.json"; DestDir: "{app}"; Flags: ignoreversion
; Kept after the install: a Diagnostics install that fails puts these core
; packages back from here when the network is down (pending_install.restore_commands).
Source: "{#PayloadDir}\wheels\*"; DestDir: "{app}\wheels"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "-s ""{app}\app\installer\launcher.py"""; WorkingDir: "{app}\app"; IconFilename: "{app}\app\assets\app_icon.ico"; Comment: "Start Baihe Studio and open it in its own window"
Name: "{group}\Stop {#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "-s ""{app}\app\installer\launcher.py"" --stop"; WorkingDir: "{app}\app"; IconFilename: "{app}\app\assets\app_icon.ico"; Comment: "Stop Baihe Studio's server"
; The service menu (installer/service_menu.ps1) asks for administrator
; rights, so the shortcut runs the admin-only folder's copy, never {app}'s.
Name: "{group}\{#AppName} service"; Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{commonpf64}\Baihe Studio Services\helper\lib\installer\service_menu.ps1"""; WorkingDir: "{sys}"; IconFilename: "{app}\app\assets\app_icon.ico"; Comment: "Baihe Studio's background service: status, ports, remote access, logs"; Tasks: service
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "-s ""{app}\app\installer\launcher.py"""; WorkingDir: "{app}\app"; IconFilename: "{app}\app\assets\app_icon.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-s ""{app}\app\installer\launcher.py"""; WorkingDir: "{app}\app"; Description: "Start Baihe Studio now"; Flags: postinstall nowait skipifsilent; Check: PackagesInstalled

[UninstallRun]
Filename: "{app}\python\python.exe"; Parameters: "-s ""{app}\app\installer\launcher.py"" --stop"; WorkingDir: "{app}\app"; Flags: runhidden waituntilterminated; RunOnceId: "StopServer"

[Code]
var
  DataDirPage: TInputDirWizardPage;
  PostInstallFailed, ServiceFailed: Boolean;
  DataDirCreatedBySetup, DataDirIsNew, FirstInstall, PostInstallStarted: Boolean;
  // Kept for DeinitializeSetup, which runs after the wizard's pages are gone.
  NewDataDir: String;
  // Uninstall state, read in InitializeUninstall while the files still exist.
  UninstDataDir: String;
  UninstDataDirCreated: Boolean;
  ProgramOwned: Boolean;
  DeleteLibrary, DeleteSettings, DeleteModels, CleanAll: Boolean;
  LibraryBox, SettingsBox, ModelsBox, CleanBox: TNewCheckBox;
  PrevLibrary, PrevSettings, PrevModels: Boolean;
  // True once any earlier Setup run had the key-writes task ticked, read
  // before this run's RegisterPreviousData overwrites it.
  SetupOwnsKeyWrites: Boolean;

const
  // Inno Setup's Pascal Script rejects a const section inside a function, so this lives here.
  Alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  CreatedFlagLine = '# created-by-setup';
  AppServiceName = 'BaiheStudio';
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{973BDBB4-4ADC-4E54-973B-682E2A04362F}_is1';

function DefaultDataDir(): String;
begin
  Result := ExpandConstant('{localappdata}\{#AppName}');
end;

function NormDir(const Dir: String): String;
begin
  Result := Lowercase(AddBackslash(RemoveBackslashUnlessRoot(Trim(Dir))));
end;

function IsInsideOrSame(const Path, Dir: String): Boolean;
begin
  Result := (Dir <> '') and (Pos(NormDir(Dir), NormDir(Path)) = 1);
end;

// '' if Dir is a usable data folder, otherwise why not. Mirrors
// postinstall.validate_data_dir: a full path, not a whole drive, and not
// inside the install folder (upgrades and uninstalling replace that).
function DataDirProblem(const Dir, AppDir: String): String;
var
  D: String;
begin
  Result := '';
  D := RemoveBackslashUnlessRoot(Trim(Dir));
  if not (((Length(D) >= 3) and (D[2] = ':') and (D[3] = '\')) or (Copy(D, 1, 2) = '\\')) then
    Result := 'Choose a full folder path for your data, for example ' + DefaultDataDir() + '.'
  else if (Length(D) = 3) or (NormDir(D) = NormDir(ExtractFileDrive(D))) then
    Result := 'Choose a folder for your data, not a whole drive.'
  else if IsInsideOrSame(D, AppDir) then
    Result := 'Your data folder can''t be inside the install folder (' + AppDir +
      '): updates and uninstalling replace that folder.';
end;

// True if AppDir is a Baihe Studio install: its manifest.json names the
// product and this installer's AppId (build_installer.write_manifest), or
// this app's own uninstall entry says it's installed there. A folder that
// merely has some other program's manifest.json doesn't count.
function IsBaiheInstallDir(const AppDir: String): Boolean;
var
  Manifest: AnsiString;
  Location: String;
begin
  Result := False;
  if LoadStringFromFile(AddBackslash(AppDir) + 'manifest.json', Manifest) then
    Result := (Pos('"product": "Baihe Studio"', Manifest) > 0) and
      (Pos('973BDBB4-4ADC-4E54-973B-682E2A04362F', Manifest) > 0);
  if (not Result) and RegQueryStringValue(HKCU, UninstallKey, 'InstallLocation', Location) then
    Result := NormDir(Location) = NormDir(AppDir);
end;

// '' unless the install folder already holds a python or app folder that
// Baihe Studio didn't put there: updating would overwrite it, and
// uninstalling would delete it.
function InstallDirProblem(const AppDir: String): String;
begin
  Result := '';
  if (DirExists(AddBackslash(AppDir) + 'python') or DirExists(AddBackslash(AppDir) + 'app'))
     and not IsBaiheInstallDir(AppDir) then
    Result := 'The folder ' + AppDir + ' already has a "python" or "app" folder that Baihe Studio ' +
      'didn''t install. Choose an empty folder, or a new one.';
end;

// True for the folder names installer/app_swap.py gives the versions it
// keeps and its unfinished unpacks: app-<n>.<n>[.<n>], an optional -/+ tail
// of letters, digits, '.', '+' and '-', and an optional '.partial'. Anything
// else that starts with "app-" may be the user's and is never deleted.
function IsAppVersionName(const FolderName: String): Boolean;
var
  S: String;
  I, Dots, Digits: Integer;
  C: Char;
begin
  Result := False;
  S := FolderName;
  if Copy(S, 1, 4) <> 'app-' then
    Exit;
  if (Length(S) > 12) and (Copy(S, Length(S) - 7, 8) = '.partial') then
    S := Copy(S, 1, Length(S) - 8);
  I := 5;
  Dots := 0;
  Digits := 0;
  while I <= Length(S) do
  begin
    C := S[I];
    if (C >= '0') and (C <= '9') then
      Digits := Digits + 1
    else if (C = '.') and (Digits > 0) and (Dots < 2) then
    begin
      Dots := Dots + 1;
      Digits := 0;
    end
    else
      Break;
    I := I + 1;
  end;
  if (Dots = 0) or (Digits = 0) then
    Exit;
  if I <= Length(S) then
  begin
    if ((S[I] <> '-') and (S[I] <> '+')) or (I = Length(S)) then
      Exit;
    while I <= Length(S) do
    begin
      C := S[I];
      if not (((C >= '0') and (C <= '9')) or ((C >= 'A') and (C <= 'Z')) or
              ((C >= 'a') and (C <= 'z')) or (C = '.') or (C = '+') or (C = '-')) then
        Exit;
      I := I + 1;
    end;
  end;
  Result := True;
end;

// Path's own attributes (a link's, not its target's). False when they
// can't be read.
function PathAttributes(const Path: String; var Attributes: DWord): Boolean;
var
  Rec: TFindRec;
begin
  Result := FindFirst(RemoveBackslashUnlessRoot(Path), Rec);
  if Result then
  try
    Attributes := Rec.Attributes;
  finally
    FindClose(Rec);
  end;
end;

// True when Path is a junction or a symbolic link (FILE_ATTRIBUTE_REPARSE_POINT).
function IsLink(const Path: String): Boolean;
var
  Attributes: DWord;
begin
  Result := PathAttributes(Path, Attributes) and ((Attributes and $400) <> 0);
end;

// Deletes Path and everything in it, removing every junction or symbolic
// link as a link only: following one could delete what it points to, outside
// the folder being removed. Inno's DelTree doesn't promise that for links
// nested inside, so it only ever deletes the files of one plain folder here.
function DelTreeNoLinks(const Path: String): Boolean;
var
  Rec: TFindRec;
  Child: String;
  Attributes: DWord;
begin
  // A folder whose own attributes can't be read might be a link: leave it,
  // and the caller reports it as not removed.
  Result := False;
  if not PathAttributes(Path, Attributes) then
    Exit;
  if (Attributes and $400) <> 0 then
  begin
    Result := RemoveDir(Path) or DeleteFile(Path);
    Exit;
  end;
  if FindFirst(AddBackslash(Path) + '*', Rec) then
  try
    repeat
      Child := AddBackslash(Path) + Rec.Name;
      if (Rec.Name <> '.') and (Rec.Name <> '..') and ((Rec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0) then
      begin
        if (Rec.Attributes and $400) <> 0 then
          RemoveDir(Child)
        else
          DelTreeNoLinks(Child);
      end;
    until not FindNext(Rec);
  finally
    FindClose(Rec);
  end;
  Result := DelTree(Path, True, True, False);
end;

// Deletes the earlier app versions app-only updates kept directly in AppDir,
// matched by IsAppVersionName. A junction or symlink is removed as a link
// only. Returns how many.
function DeleteAppVersionFolders(const AppDir: String): Integer;
var
  Rec: TFindRec;
  Path: String;
begin
  Result := 0;
  if FindFirst(AddBackslash(AppDir) + 'app-*', Rec) then
  try
    repeat
      Path := AddBackslash(AppDir) + Rec.Name;
      if ((Rec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0) and IsAppVersionName(Rec.Name) then
      begin
        if (Rec.Attributes and $400) <> 0 then // FILE_ATTRIBUTE_REPARSE_POINT
        begin
          if RemoveDir(Path) then
            Result := Result + 1;
        end
        else if DelTreeNoLinks(Path) then
          Result := Result + 1;
      end;
    until not FindNext(Rec);
  finally
    FindClose(Rec);
  end;
end;

// The data folder named in an INSTALLED marker (postinstall.py writes it,
// UTF-8 with a BOM, which LoadStringsFromFile reads correctly), and
// whether Setup created that folder. '' if there's no usable marker.
function ReadMarker(const MarkerPath, AppDir: String; var Created: Boolean): String;
var
  Lines: TArrayOfString;
  I: Integer;
  Line: String;
begin
  Result := '';
  Created := False;
  if not LoadStringsFromFile(MarkerPath, Lines) then
    Exit;
  for I := 0 to GetArrayLength(Lines) - 1 do
  begin
    Line := Trim(Lines[I]);
    if Line = CreatedFlagLine then
      Created := True
    else if (Result = '') and (Line <> '') and (Line[1] <> '#') then
      Result := RemoveBackslashUnlessRoot(Line);
  end;
  if (Result <> '') and (DataDirProblem(Result, AppDir) <> '') then
  begin
    Result := '';
    Created := False;
  end;
end;

function DataDir(): String;
begin
  Result := RemoveBackslashUnlessRoot(Trim(DataDirPage.Values[0]));
end;

// The data folder this install already uses: from its marker, or as the
// last Setup run stored it when the marker can't be read. '' on a first install.
function KnownDataDir(const AppDir: String): String;
var
  Created: Boolean;
begin
  Result := ReadMarker(AddBackslash(AppDir) + 'app\INSTALLED', AppDir, Created);
  if Result = '' then
    Result := GetPreviousData('DataDir', '');
end;

// True when Name is the only thing in Dir.
function HoldsOnly(const Dir, Name: String): Boolean;
var
  Rec: TFindRec;
  Others: Boolean;
begin
  Result := False;
  Others := False;
  if FindFirst(AddBackslash(Dir) + '*', Rec) then
  try
    repeat
      if CompareText(Rec.Name, Name) = 0 then
        Result := True
      else if (Rec.Name <> '.') and (Rec.Name <> '..') then
        Others := True;
    until not FindNext(Rec);
  finally
    FindClose(Rec);
  end;
  Result := Result and not Others;
end;

// True when the chosen data folder is the one this install already uses, but
// it isn't there: renamed, moved, or on a drive that isn't connected. Making
// it again would open an empty library while the real one is untouched. A
// background service set up before its log moved out of the data folder makes
// library\logs\service there on its own, so that alone still counts as
// missing (portable._holds_only_the_service_log).
function DataDirMissing(const AppDir: String): Boolean;
var
  Dir: String;
begin
  Dir := DataDir();
  Result := (NormDir(KnownDataDir(AppDir)) = NormDir(Dir)) and
    (not DirExists(Dir) or
     (HoldsOnly(Dir, 'library') and HoldsOnly(Dir + '\library', 'logs') and
      HoldsOnly(Dir + '\library\logs', 'service')));
end;

// The Baihe Studio items already in Dir, by the names an uninstall that
// ticks "delete" removes (library, .env, model_cache), as a bullet list;
// '' if none.
function ExistingDataItems(const Dir: String): String;
begin
  Result := '';
  if DirExists(AddBackslash(Dir) + 'library') then
    Result := Result + #13#10 + '  - library (projects, backups)';
  if FileExists(AddBackslash(Dir) + '.env') then
    Result := Result + #13#10 + '  - .env (settings and API keys)';
  if DirExists(AddBackslash(Dir) + 'model_cache') then
    Result := Result + #13#10 + '  - model_cache (downloaded AI models)';
end;

procedure InitializeWizard();
var
  Initial: String;
begin
  DataDirPage := CreateInputDirPage(wpSelectDir,
    'Where to keep your library',
    'Your projects, settings and API keys, and downloaded AI models are kept in one folder, separate from the program.',
    'Baihe Studio keeps your data in the folder below. Updates never touch it, and uninstalling only deletes it if you tick the box for that.' + #13#10#13#10 +
    'API keys you enter in Settings are saved here, on this PC only.',
    False, '');
  DataDirPage.Add('');
  Initial := ExpandConstant('{param:DATADIR}');
  if Initial = '' then
    Initial := GetPreviousData('DataDir', DefaultDataDir());
  DataDirPage.Values[0] := Initial;
  SetupOwnsKeyWrites := GetPreviousData('KeyWrites', '') <> '';
end;

procedure RegisterPreviousData(PreviousDataKey: Integer);
var
  KeyWrites: String;
begin
  SetPreviousData(PreviousDataKey, 'DataDir', DataDir());
  // Stored before the install step runs, so '0' (not '') keeps a failed
  // removal pending: the next run sends off again.
  KeyWrites := '';
  if WizardIsTaskSelected('service\keywrites') then
    KeyWrites := '1'
  else if SetupOwnsKeyWrites then
    KeyWrites := '0';
  SetPreviousData(PreviousDataKey, 'KeyWrites', KeyWrites);
end;

// Ticked: the .env turns key writes on. Unticked once the box has ever been
// ticked: the line goes, on every run. Otherwise the .env is left alone, so a
// line the owner added by hand before this box existed survives an upgrade.
function KeyWritesArg(): String;
begin
  Result := '';
  if WizardIsTaskSelected('service\keywrites') then
    Result := ' --key-writes on'
  else if SetupOwnsKeyWrites then
    Result := ' --key-writes off';
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Problem, OldDir, Existing: String;
  OldCreated: Boolean;
begin
  Result := True;
  // Setup "clicks" through the pages of a silent run as well, where nobody
  // can answer a box; PrepareToInstall checks there instead.
  if WizardSilent() then
    Exit;
  if CurPageID = wpSelectDir then
  begin
    Problem := InstallDirProblem(WizardDirValue());
    if Problem <> '' then
    begin
      MsgBox(Problem, mbError, MB_OK);
      Result := False;
    end;
  end
  else if CurPageID = DataDirPage.ID then
  begin
    Problem := DataDirProblem(DataDir(), WizardDirValue());
    if Problem <> '' then
    begin
      MsgBox(Problem, mbError, MB_OK);
      Result := False;
    end
    // Asked about another folder than before too: it may be a mistyped one.
    else if DataDirMissing(WizardDirValue()) or
       ((KnownDataDir(WizardDirValue()) <> '') and not DirExists(DataDir())) then
      Result := MsgBox('The folder ' + DataDir() + ' can''t be found, so your library isn''t there.' + #13#10#13#10 +
        'If you moved or renamed your data folder, choose No and enter the folder it is in now. If it is on ' +
        'a USB, external or network drive, choose No and connect the drive first.' + #13#10#13#10 +
        'Start with a new, empty library in that place instead?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES
    // An existing folder outside the user's own profile keeps whatever
    // permissions it has, which may let other accounts on this PC read
    // the API keys saved there. (A new folder there is limited to this
    // account by the install step.) Not asked again when an update keeps
    // the folder the previous install already used.
    else
    begin
      OldDir := ReadMarker(AddBackslash(WizardDirValue()) + 'app\INSTALLED', WizardDirValue(), OldCreated);
      if DirExists(DataDir()) and (NormDir(OldDir) <> NormDir(DataDir()))
         and not IsInsideOrSame(DataDir(), ExpandConstant('{%USERPROFILE}')) then
        Result := MsgBox('The folder ' + DataDir() + ' already exists outside your user folder, so other ' +
        'accounts on this PC may be able to read what''s in it, including the API keys Baihe Studio ' +
        'saves there.' + #13#10#13#10 + 'Use it anyway?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
      // A folder that already holds data this install didn't put there
      // (an earlier install's own folder is not asked about). Installing
      // and updating never delete it; only uninstalling can, and only the
      // ticked items by name. The folder itself is never removed, because
      // Setup didn't create it.
      if Result then
      begin
        Existing := ExistingDataItems(DataDir());
        if (Existing <> '') and (NormDir(OldDir) <> NormDir(DataDir())) then
          Result := MsgBox('The folder ' + DataDir() + ' already has:' + Existing + #13#10#13#10 +
            'Baihe Studio will use these as they are, so an existing library and API keys will show ' +
            'up in the app. Installing and updating never delete them.' + #13#10#13#10 +
            'Uninstalling keeps them unless you tick "delete" for them in the uninstaller. If you ' +
            'do, the ticked items above are permanently deleted, including anything you put in them ' +
            'yourself. Other files in the folder are never deleted.' + #13#10#13#10 +
            'Use this folder?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
      end;
    end;
  end;
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo,
  MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: String): String;
begin
  Result := MemoDirInfo + NewLine + NewLine +
    'Your data (library, settings and API keys, downloaded models):' + NewLine + Space + DataDir();
  if MemoGroupInfo <> '' then
    Result := Result + NewLine + NewLine + MemoGroupInfo;
  if MemoTasksInfo <> '' then
    Result := Result + NewLine + NewLine + MemoTasksInfo;
end;

// Stops a server this install's launcher started (and everything it
// started), so its files can be replaced or removed. Harmless when
// nothing is running or installed.
procedure StopRunningServer(const AppDir: String);
var
  ResultCode: Integer;
begin
  if FileExists(AppDir + '\python\python.exe') and FileExists(AppDir + '\app\installer\launcher.py') then
    Exec(AppDir + '\python\python.exe', '-s "' + AppDir + '\app\installer\launcher.py" --stop',
      AppDir + '\app', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

// Where service.py keeps everything it runs with administrator rights.
function AdminDir(): String;
begin
  Result := ExpandConstant('{commonpf64}') + '\Baihe Studio Services';
end;

// True if the BaiheStudio Windows service exists. Reading that needs no
// administrator rights; sc.exe exits 1060 when there's no such service.
function ServiceInstalled(): Boolean;
var
  ResultCode: Integer;
begin
  Result := Exec(ExpandConstant('{sys}\sc.exe'), 'query ' + AppServiceName, '', SW_HIDE,
    ewWaitUntilTerminated, ResultCode) and (ResultCode = 0);
end;

// True if the BaiheStudio service or its admin folder is still there: a
// half-finished uninstall leaves one without the other, and uninstall can be
// run again over either.
function ServiceOrAdminDirPresent(): Boolean;
begin
  Result := ServiceInstalled() or FileExists(AdminDir() + '\helper\python\python.exe');
end;

// A path escaped as service.py's json.dumps writes it (ASCII only), so
// Setup can compare it with config.json's text: Pascal Script has no JSON
// reader. Paths never hold the control characters json gives short escapes.
function JsonEscaped(const S: String): String;
var
  I, C: Integer;
begin
  Result := '';
  for I := 1 to Length(S) do
  begin
    C := Ord(S[I]);
    if S[I] = '\' then
      Result := Result + '\\'
    else if S[I] = '"' then
      Result := Result + '\"'
    else if (C < 32) or (C > 126) then
      Result := Result + '\u' + Lowercase(Format('%.4x', [C]))
    else
      Result := Result + S[I];
  end;
end;

// The install_root service.py recorded in the admin folder's config.json
// (which users can read), still escaped; '' when there's none to read.
function ServiceConfigRoot(): String;
var
  Raw: AnsiString;
  Json: String;
  Start, I: Integer;
begin
  Result := '';
  if not LoadStringFromFile(AdminDir() + '\helper\config.json', Raw) then
    Exit;
  Json := Raw;
  I := Pos('"install_root"', Json);
  if I = 0 then
    Exit;
  I := I + Length('"install_root"');
  while (I <= Length(Json)) and ((Json[I] = ' ') or (Json[I] = ':') or (Json[I] = #9)) do
    I := I + 1;
  if (I > Length(Json)) or (Json[I] <> '"') then
    Exit;
  I := I + 1;
  Start := I;
  while (I <= Length(Json)) and (Json[I] <> '"') do
  begin
    if Json[I] = '\' then
      I := I + 1;
    I := I + 1;
  end;
  if I > Length(Json) then
    Exit;
  Result := Copy(Json, Start, I - Start);
end;

// True when the service was set up by another Baihe Studio install on this
// PC: another Windows account's, or this account's in another folder. The
// admin folder and the service are machine-wide, so without this a second
// account's Setup would stop (or, unticked, remove) the owner's service and
// ask that account for an administrator password first. Stopping or
// removing it is the owning install's job; service.py refuses to take it
// over too. With no readable config.json (a damaged or older admin folder),
// the service is treated as this install's, as before.
function ServiceBelongsToOtherInstall(): Boolean;
var
  Root: String;
begin
  Root := ServiceConfigRoot();
  Result := (Root <> '') and (CompareText(Root, JsonEscaped(ExpandConstant('{app}'))) <> 0);
  if Result then
    Log('The background service belongs to another Baihe Studio install on this PC; left alone.');
end;

// The one place Setup elevates. When Setup already has administrator rights
// the program runs directly, otherwise through the Windows permission prompt
// (only the service step is elevated; the install itself stays per-user).
function RunElevated(const Exe, Params: String): Boolean;
var
  ResultCode: Integer;
begin
  if IsAdmin() then
    Result := Exec(Exe, Params, ExpandConstant('{sys}'), SW_HIDE, ewWaitUntilTerminated, ResultCode)
  else
    Result := ShellExec('runas', Exe, Params, ExpandConstant('{sys}'), SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Log('Service step result: ' + IntToStr(ResultCode));
  Result := Result and (ResultCode = 0);
end;

// Runs service.py from the admin folder with administrator rights. The
// install step is the exception, because the admin folder doesn't exist yet:
// it goes through RunStagedServiceInstall, never from a per-user folder.
// False if it couldn't run or didn't succeed.
function RunServiceHelper(const Base, Args: String): Boolean;
var
  Exe, Params: String;
begin
  Exe := Base + '\helper\python\python.exe';
  Params := '-I -S "' + Base + '\helper\lib\installer\service.py" ' + Args;
  Log('Running the service step: python.exe ' + Params);
  if not FileExists(Exe) then
  begin
    Log('Service step: ' + Exe + ' is missing.');
    Result := False;
    Exit;
  end;
  Result := RunElevated(Exe, Params);
end;

// Base64 of S as UTF-16LE, the form powershell.exe's -EncodedCommand takes.
function Utf16Base64(const S: String): String;
var
  Bytes: array of Integer;
  I, N, Group: Integer;
begin
  N := Length(S) * 2;
  SetLength(Bytes, N + 2);
  for I := 1 to Length(S) do
  begin
    Bytes[(I - 1) * 2] := Ord(S[I]) and 255;
    Bytes[(I - 1) * 2 + 1] := (Ord(S[I]) shr 8) and 255;
  end;
  Bytes[N] := 0;
  Bytes[N + 1] := 0;
  Result := '';
  I := 0;
  while I < N do
  begin
    Group := (Bytes[I] shl 16) or (Bytes[I + 1] shl 8);
    if I + 2 < N then
      Group := Group or Bytes[I + 2];
    Result := Result + Alphabet[((Group shr 18) and 63) + 1] + Alphabet[((Group shr 12) and 63) + 1];
    if I + 1 < N then
      Result := Result + Alphabet[((Group shr 6) and 63) + 1]
    else
      Result := Result + '=';
    if I + 2 < N then
      Result := Result + Alphabet[(Group and 63) + 1]
    else
      Result := Result + '=';
    I := I + 3;
  end;
end;

// A value as PowerShell code that decodes it. Quoting would not do: a path may hold
// characters PowerShell treats as quotes (U+2018 and its kin are legal in a Windows
// folder name), and base64 has none of them.
function PowerShellValue(const S: String): String;
begin
  Result := '[System.Text.Encoding]::Unicode.GetString([System.Convert]::FromBase64String(''' +
    Utf16Base64(S) + '''))';
end;

// The service step of a fresh install or an update, run from files the user
// account can change ({app}\service), so nothing there is trusted: the
// elevated script is checked here against a hash compiled into Setup and is
// handed to PowerShell as text (not as a path someone could swap), and it
// copies the service files into an admin-only folder and checks that copy
// against the digest compiled into Setup before running anything from it
// (installer/stage_service.ps1).
function RunStagedServiceInstall(const Extra: String): Boolean;
var
  Raw: AnsiString;
  Body, Script: String;
  I: Integer;
begin
  Result := False;
  if not LoadStringFromFile(ExpandConstant('{app}\service\stage_service.ps1'), Raw) then
  begin
    Log('Service step: stage_service.ps1 is missing.');
    Exit;
  end;
  if CompareText(GetSHA256OfString(Raw), '{#StageScriptSha256}') <> 0 then
  begin
    Log('Service step: stage_service.ps1 does not match this installer.');
    Exit;
  end;
  Body := Raw;
  for I := 1 to Length(Body) do
    if Ord(Body[I]) > 127 then
    begin
      Log('Service step: stage_service.ps1 is not ASCII.');
      Exit;
    end;
  Script := '$Source = ' + PowerShellValue(ExpandConstant('{app}\service')) + #13#10 +
    '$Staging = ' + PowerShellValue(AdminDir() + '.staging') + #13#10 +
    '$Digest = ''{#ServiceTreeDigest}''' + #13#10 +
    '$Root = ' + PowerShellValue(ExpandConstant('{app}')) + #13#10 +
    '$Data = ' + PowerShellValue(DataDir()) + #13#10 +
    '$Extra = ' + PowerShellValue(Extra) + #13#10 + Body;
  Log('Running the staged service step.');
  Result := RunElevated(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -NonInteractive -EncodedCommand ' + Utf16Base64(Script));
end;

// The admin folder is shared by every install on this PC: naming this one
// lets service.py leave alone a service another install still owns.
function UninstallServiceArgs(): String;
begin
  Result := '--install-root "' + ExpandConstant('{app}') + '" uninstall';
end;

// An update replaces files the service holds open, so it stops first,
// through the admin copy of the install being replaced. '' when done or
// when there's nothing to stop.
function StopBackgroundService(): String;
var
  StopArgs, Locked: String;
begin
  Result := '';
  if ServiceBelongsToOtherInstall() then
    Exit;
  // --for-update unlocks the admin-owned install folder, which only a locked
  // install has (an older helper doesn't know the option).
  Locked := AdminDir() + '\install-folder-locked.txt';
  StopArgs := 'stop';
  if FileExists(Locked) then
    StopArgs := StopArgs + ' --for-update';
  // The service can be gone (removed by hand) while its folder stays locked:
  // Setup, running as the user, couldn't replace or delete anything then.
  if not ServiceInstalled() and not FileExists(Locked) then
    Exit;
  // Without its helper no prompt is ever shown, and the service stays
  // installed whatever the owner stops, so every rerun would fail the same way.
  if not FileExists(AdminDir() + '\helper\python\python.exe') then
    Result := 'Setup couldn''t stop Baihe Studio''s background service, so its files can''t be ' +
      'replaced: ' + AdminDir() + ' was damaged. An administrator can remove the service ' +
      'with: sc stop ' + AppServiceName + ', then sc delete ' + AppServiceName +
      ', then, in the same administrator prompt, unlock the install folder with: icacls "' +
      ExpandConstant('{app}') + '" /reset /T /L, then run Setup again.'
  else if not RunServiceHelper(AdminDir(), StopArgs) then
    Result := 'Setup couldn''t stop Baihe Studio''s background service, so its files can''t be ' +
      'replaced. Allow the administrator prompt, or stop the "Baihe Studio" service in ' +
      'Services, then run Setup again.';
end;

// '' if Setup can create the data folder and write to it (an unplugged
// drive or a folder this user can't write is caught before any file is
// replaced, not after).
function DataDirWriteProblem(const Dir: String): String;
var
  Probe: String;
begin
  Result := '';
  Probe := AddBackslash(Dir) + 'baihe-setup-write-check.tmp';
  if not ForceDirectories(Dir) then
    Result := 'Setup couldn''t create your data folder ' + Dir + '. Choose a folder you can write to.'
  else if not SaveStringToFile(Probe, 'ok', False) then
    Result := 'Setup can''t write to your data folder ' + Dir + '. Choose a folder you can write to.'
  else
    DeleteFile(Probe);
end;

// An older Setup over a newer Python minor would put its interpreter next to
// site-packages built for the newer one: pip calls them satisfied and the
// import check then fails. python3.dll (the stable-ABI stub) is skipped by the
// length test; same-length names order by minor version.
function InstalledPythonIsNewer(): Boolean;
var
  FindRec: TFindRec;
  Mine: String;
begin
  Result := False;
  Mine := '{#PythonDll}';
  if FindFirst(ExpandConstant('{app}\python\python3*.dll'), FindRec) then
  begin
    try
      repeat
        if (Length(FindRec.Name) = Length(Mine)) and (CompareStr(LowerCase(FindRec.Name), Mine) > 0) then
          Result := True;
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  OldDir: String;
  OldCreated: Boolean;
begin
  // Checked here too: NextButtonClick asks nothing in a silent run.
  Result := InstallDirProblem(ExpandConstant('{app}'));
  if Result = '' then
    Result := DataDirProblem(DataDir(), ExpandConstant('{app}'));
  // Asked on the data folder page; a silent run has nobody to ask.
  if (Result = '') and WizardSilent() and DataDirMissing(ExpandConstant('{app}')) then
    Result := 'Your data folder ' + DataDir() + ' can''t be found, so nothing was changed. Connect the drive ' +
      'it is on, or put the folder back, then run Setup again.';
  if (Result = '') and InstalledPythonIsNewer() then
    Result := 'This Setup is older than the Baihe Studio already installed here, so nothing was changed. Use a newer Setup.';
  if Result <> '' then
    Exit;
  // Whether Baihe Studio owns the data folder (Setup is about to create
  // it, or an earlier install did): only then may a clean uninstall
  // remove the folder itself. Read before the old marker is replaced.
  OldDir := ReadMarker(ExpandConstant('{app}\app\INSTALLED'), ExpandConstant('{app}'), OldCreated);
  // A Setup stopped halfway has removed the marker, but not what an earlier run recorded.
  FirstInstall := (OldDir = '') and (GetPreviousData('DataDir', '') = '');
  DataDirIsNew := not DirExists(DataDir());
  if DataDirIsNew then
    NewDataDir := DataDir();
  DataDirCreatedBySetup := DataDirIsNew or
    (OldCreated and (NormDir(OldDir) = NormDir(DataDir())));
  Result := DataDirWriteProblem(DataDir());
  if Result = '' then
    Result := StopBackgroundService();
  if Result = '' then
    StopRunningServer(ExpandConstant('{app}'))
  else if DataDirIsNew then
    // The write check made it; left behind, the next run would find it
    // already there and skip limiting it to this account.
    RemoveDir(DataDir());
end;

function PythonIsOtherVersion(): Boolean;
begin
  Result := not FileExists(ExpandConstant('{app}\python\{#PythonDll}'));
end;

function PackagesInstalled(): Boolean;
begin
  Result := not PostInstallFailed;
end;

function RestartAfterSilentUpdate(): Boolean;
begin
  Result := WizardSilent() and (ExpandConstant('{param:RESTARTAPP|0}') = '1') and PackagesInstalled();
end;

procedure RunPostInstall();
var
  ResultCode: Integer;
  Params: String;
begin
  WizardForm.StatusLabel.Caption := 'Installing Baihe Studio''s Python packages (this can take a few minutes)...';
  WizardForm.FilenameLabel.Caption := '';
  Params := '-s "' + ExpandConstant('{app}\app\installer\postinstall.py') + '"' +
    ' --wheels "' + ExpandConstant('{app}\wheels') + '"' +
    ' --data-dir "' + DataDir() + '"' + KeyWritesArg();
  if DataDirCreatedBySetup then
    Params := Params + ' --data-dir-created';
  // Only a folder made just now is limited to this account; an update
  // leaves the permissions the user may have adjusted since.
  if DataDirIsNew then
    Params := Params + ' --data-dir-new';
  // An update deleted the old marker by now, so the install step can't tell.
  if FirstInstall then
    Params := Params + ' --first-install';
  Log('Running the install step: python.exe ' + Params);
  if not Exec(ExpandConstant('{app}\python\python.exe'), Params, ExpandConstant('{app}\app'),
      SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    ResultCode := -1;
  Log('Install step exit code: ' + IntToStr(ResultCode));
  if ResultCode <> 0 then
  begin
    PostInstallFailed := True;
    SuppressibleMsgBox('Setup copied Baihe Studio''s files, but installing its Python packages failed (code ' +
      IntToStr(ResultCode) + ').' + #13#10#13#10 + 'Details are in ' + DataDir() + '\launcher\install.log.' + #13#10#13#10 +
      'Run Setup again to retry. Your data was not touched.', mbError, MB_OK, IDOK);
  end;
end;

// The port the owner chose for Baihe Studio: the user's BAIHE_API_PORT. '' when
// it isn't set (the default port). service.py uses it only on a fresh install:
// an update keeps the service's stored port and ignores it. Once the service
// exists the launcher follows that stored port, which the "Baihe Studio
// service" menu (service.py set-port) changes. Only digits are passed on the
// elevated command line; anything else is passed as a word service.py
// refuses on a fresh install (and ignores on an update).
function ApiPortArg(): String;
var
  Port: String;
  I: Integer;
  Digits: Boolean;
begin
  Result := '';
  Port := Trim(GetEnv('BAIHE_API_PORT'));
  if Port = '' then
    Exit;
  Digits := Length(Port) <= 5;
  for I := 1 to Length(Port) do
    if (Port[I] < '0') or (Port[I] > '9') then
      Digits := False;
  if not Digits then
    Port := 'not-a-number';
  Result := ' --port ' + Port;
end;

// With the "service" task: create or refresh the service and start it.
// Without it: remove a service an earlier install made. The app still
// works either way, from the Start menu.
procedure ConfigureService();
begin
  if WizardIsTaskSelected('service') then
  begin
    WizardForm.StatusLabel.Caption := 'Setting up Baihe Studio''s background service...';
    ServiceFailed := not RunStagedServiceInstall(ApiPortArg());
  end
  else if ServiceOrAdminDirPresent() and not ServiceBelongsToOtherInstall() then
    ServiceFailed := not RunServiceHelper(AdminDir(), UninstallServiceArgs());
  if ServiceFailed then
    SuppressibleMsgBox('Baihe Studio is installed, but its background service couldn''t be set up ' +
      'or removed (the administrator prompt may have been declined).' + #13#10#13#10 +
      'You can still start Baihe Studio from the Start menu. Run Setup again to retry; details ' +
      'are in ' + AdminDir() + '\service.log.', mbError, MB_OK, IDOK);
end;

// The app's automatic update runs Setup with /VERYSILENT /RESTARTAPP=1: the app it
// stopped starts again, without a window, since nobody may be at the PC. It starts
// here, after the service step, not from a [Run] entry: [Run] ran before the service
// came back, so the app took the ports and the service then crash-looped. A running
// service already is the app again; only without one (or if it failed) is it started here.
procedure RestartAppAfterSilentUpdate();
var
  ResultCode: Integer;
begin
  if not RestartAfterSilentUpdate() then
    Exit;
  if WizardIsTaskSelected('service') and not ServiceFailed then
    Exit;
  Exec(ExpandConstant('{app}\python\pythonw.exe'),
    '-s "' + ExpandConstant('{app}\app\installer\launcher.py') + '" --no-browser',
    ExpandConstant('{app}\app'), SW_HIDE, ewNoWait, ResultCode);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  // A full install replaces the versions an app-only update kept; checked
  // here, before the new manifest.json is copied in.
  if (CurStep = ssInstall) and IsBaiheInstallDir(ExpandConstant('{app}')) then
    DeleteAppVersionFolders(ExpandConstant('{app}'));
  if CurStep = ssPostInstall then
  begin
    PostInstallStarted := True;
    RunPostInstall();
    if not PostInstallFailed then
    begin
      ConfigureService();
      RestartAppAfterSilentUpdate();
    end;
  end;
end;

procedure DeinitializeSetup();
begin
  // Cancelled while copying files: the data folder PrepareToInstall made is
  // still empty (RemoveDir takes only an empty one), and a rerun must see it
  // as new to limit it to this account.
  if DataDirIsNew and not PostInstallStarted and (NewDataDir <> '') then
    RemoveDir(NewDataDir);
end;

function GetCustomSetupExitCode(): Integer;
begin
  // 100 and 101: outside the codes Inno Setup itself uses (1-8).
  if PostInstallFailed then
    Result := 100
  else if ServiceFailed then
    Result := 101
  else
    Result := 0;
end;

// ---------------- Uninstall ----------------

function AddCheckBox(Form: TSetupForm; const Caption: String; Top: Integer): TNewCheckBox;
begin
  Result := TNewCheckBox.Create(Form);
  Result.Parent := Form;
  Result.Left := ScaleX(16);
  Result.Top := Top;
  Result.Width := Form.ClientWidth - ScaleX(32);
  Result.Height := ScaleY(20);
  Result.Caption := Caption;
  Result.Checked := False;
end;

// "Remove everything" ticks the three boxes above it; unticking it puts
// them back the way they were.
procedure CleanBoxClick(Sender: TObject);
begin
  if CleanBox.Checked then
  begin
    PrevLibrary := LibraryBox.Checked;
    PrevSettings := SettingsBox.Checked;
    PrevModels := ModelsBox.Checked;
    LibraryBox.Checked := True;
    SettingsBox.Checked := True;
    ModelsBox.Checked := True;
  end
  else
  begin
    LibraryBox.Checked := PrevLibrary;
    SettingsBox.Checked := PrevSettings;
    ModelsBox.Checked := PrevModels;
  end;
end;

// Asks what, beyond the program, to delete. Every box starts unticked;
// "Remove everything" needs a second confirmation naming the data folder.
// Returns False if the user cancels the uninstall.
function AskWhatToDelete(): Boolean;
var
  Form: TSetupForm;
  Intro: TNewStaticText;
  OkButton, CancelButton: TNewButton;
  Confirmed: Boolean;
  CleanCaption, CleanWarning: String;
begin
  PrevLibrary := False;
  PrevSettings := False;
  PrevModels := False;
  if UninstDataDirCreated then
  begin
    // Setup made this folder, so a clean uninstall removes all of it --
    // including anything the user has since put there themselves.
    CleanCaption := 'Remove everything (clean uninstall): all of the above and the whole data folder';
    CleanWarning := 'This permanently deletes the folder' + #13#10 + UninstDataDir + #13#10 +
      'and EVERYTHING in it, including any files you put there yourself, as well as your ' +
      'library, settings and API keys, and downloaded models.';
  end
  else
  begin
    CleanCaption := 'Remove everything (clean uninstall): all of the above and the rest of Baihe Studio''s files';
    CleanWarning := 'This permanently deletes your library, settings and API keys, downloaded models ' +
      'downloaded voice engines and browser, and Baihe Studio''s other files in' + #13#10 + UninstDataDir + #13#10 +
      '(anything else in that folder is left alone).';
  end;
  Form := CreateCustomForm(ScaleX(500), ScaleY(290), False, False);
  try
    Form.Caption := 'Uninstall {#AppName}';

    Intro := TNewStaticText.Create(Form);
    Intro.Parent := Form;
    Intro.Left := ScaleX(16);
    Intro.Top := ScaleY(14);
    Intro.Width := Form.ClientWidth - ScaleX(32);
    Intro.AutoSize := False;
    Intro.Height := ScaleY(64);
    Intro.WordWrap := True;
    Intro.Caption := 'The program will be removed. Your data in ' + UninstDataDir +
      ' is kept unless you tick a box below. Ticked items are deleted for good.';

    LibraryBox := AddCheckBox(Form, 'Also delete my library (all projects, translations, audio/video, backups)', ScaleY(84));
    SettingsBox := AddCheckBox(Form, 'Also delete my saved settings and API keys (.env)', ScaleY(112));
    ModelsBox := AddCheckBox(Form, 'Also delete downloaded AI models (model_cache)', ScaleY(140));
    CleanBox := AddCheckBox(Form, CleanCaption, ScaleY(178));
    CleanBox.OnClick := @CleanBoxClick;

    OkButton := TNewButton.Create(Form);
    OkButton.Parent := Form;
    OkButton.Caption := 'Uninstall';
    OkButton.Width := ScaleX(96);
    OkButton.Height := ScaleY(28);
    OkButton.Left := Form.ClientWidth - ScaleX(16 + 96 + 8 + 96);
    OkButton.Top := Form.ClientHeight - ScaleY(16 + 28);
    OkButton.ModalResult := mrOk;
    OkButton.Default := True;

    CancelButton := TNewButton.Create(Form);
    CancelButton.Parent := Form;
    CancelButton.Caption := 'Cancel';
    CancelButton.Width := ScaleX(96);
    CancelButton.Height := ScaleY(28);
    CancelButton.Left := Form.ClientWidth - ScaleX(16 + 96);
    CancelButton.Top := Form.ClientHeight - ScaleY(16 + 28);
    CancelButton.ModalResult := mrCancel;
    CancelButton.Cancel := True;

    repeat
      Result := Form.ShowModal() = mrOk;
      Confirmed := True;
      if Result and CleanBox.Checked then
      begin
        Confirmed := MsgBox('Remove everything?' + #13#10#13#10 + CleanWarning + #13#10#13#10 +
          'It can''t be undone.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
        if not Confirmed then
        begin
          // Back to what the user had ticked before "Remove everything"
          // (explicitly: whether or not unticking fires OnClick).
          CleanBox.Checked := False;
          LibraryBox.Checked := PrevLibrary;
          SettingsBox.Checked := PrevSettings;
          ModelsBox.Checked := PrevModels;
        end;
      end;
    until Confirmed;
    if Result then
    begin
      CleanAll := CleanBox.Checked;
      DeleteLibrary := LibraryBox.Checked or CleanAll;
      DeleteSettings := SettingsBox.Checked or CleanAll;
      DeleteModels := ModelsBox.Checked or CleanAll;
    end;
  finally
    Form.Free();
  end;
end;

function HasCleanSwitch(): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/CLEAN') = 0 then
      Result := True;
end;

// The service runs from the admin folder and is pointed at the program
// folder, so it goes before the program does (administrator rights, through
// service.py, which also takes the service's permissions off the program and
// data folders). If that can't be done the uninstall stops, rather than
// leave a service pointing at deleted files.
function RemoveService(): Boolean;
begin
  Result := True;
  if not ServiceOrAdminDirPresent() or ServiceBelongsToOtherInstall() then
    Exit;
  Result := RunServiceHelper(AdminDir(), UninstallServiceArgs());
  if not Result then
  begin
    Log('Couldn''t remove the Baihe Studio service; uninstall stopped.');
    if not UninstallSilent() then
      MsgBox('Baihe Studio''s background service couldn''t be removed (the administrator ' +
        'prompt may have been declined), so nothing was uninstalled.' + #13#10#13#10 +
        'Run the uninstaller again and allow the prompt. If ' + AdminDir() + ' was damaged, ' +
        'an administrator can remove the service with: sc delete ' + AppServiceName, mbError, MB_OK);
  end;
end;

// Total size of the files under Dir, for the "how much am I about to lose"
// text; unreadable entries count as zero.
function FolderBytes(const Dir: String): Int64;
var
  Rec: TFindRec;
  Path: String;
  Size: Int64;
begin
  Result := 0;
  if FindFirst(AddBackslash(Dir) + '*', Rec) then
  try
    repeat
      if (Rec.Name = '.') or (Rec.Name = '..') then
        Continue;
      Path := AddBackslash(Dir) + Rec.Name;
      if (Rec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
      begin
        // A junction or symlink could lead outside the folder or loop.
        if (Rec.Attributes and $400) = 0 then // FILE_ATTRIBUTE_REPARSE_POINT
          Result := Result + FolderBytes(Path);
      end
      else if FileSize64(Path, Size) then
        Result := Result + Size;
    until not FindNext(Rec);
  finally
    FindClose(Rec);
  end;
end;

function SizeText(Bytes: Int64): String;
begin
  if Bytes >= 1073741824 then
    Result := Format('%d.%d GB', [Bytes div 1073741824, (Bytes mod 1073741824) * 10 div 1073741824])
  else
    Result := Format('%d MB', [Bytes div 1048576]);
end;

function AnyFolderMatches(const Dir, Pattern: String): Boolean;
var
  Rec: TFindRec;
begin
  Result := False;
  if FindFirst(AddBackslash(Dir) + Pattern, Rec) then
  try
    repeat
      if (Rec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
        Result := True;
    until Result or not FindNext(Rec);
  finally
    FindClose(Rec);
  end;
end;

// Size of the folders directly in Dir whose names match Pattern; a junction
// or symlink counts as zero because it is never followed.
function MatchingFoldersBytes(const Dir, Pattern: String): Int64;
var
  Rec: TFindRec;
begin
  Result := 0;
  if FindFirst(AddBackslash(Dir) + Pattern, Rec) then
  try
    repeat
      if ((Rec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0) and ((Rec.Attributes and $400) = 0) then
        Result := Result + FolderBytes(AddBackslash(Dir) + Rec.Name);
    until not FindNext(Rec);
  finally
    FindClose(Rec);
  end;
end;

function HasRestoreCopies(): Boolean;
begin
  Result := AnyFolderMatches(UninstDataDir, 'library.pre_restore_*') or
    AnyFolderMatches(UninstDataDir, '.restore_staging_*') or
    FileExists(UninstDataDir + '\library.restore-lock');
end;

// Inno Setup's Pascal Script has no InputQuery (ISCC rejects it as an unknown
// identifier), so the typed confirmation is its own form. Returns True only
// for the button that confirms, with the text as typed; Cancel, Esc or
// closing the window give False and an empty Typed. Instruction gets its own
// line right above the box: in the wrapped Prompt it could be clipped by a
// long path and leave the user not knowing what to type.
function AskTypedWord(const Title, Prompt, Instruction: String; var Typed: String): Boolean;
var
  Form: TSetupForm;
  PromptText, InstructionText: TNewStaticText;
  Edit: TNewEdit;
  OkButton, CancelButton: TNewButton;
begin
  Typed := '';
  Form := CreateCustomForm(ScaleX(460), ScaleY(300), False, False);
  try
    Form.Caption := Title;

    PromptText := TNewStaticText.Create(Form);
    PromptText.Parent := Form;
    PromptText.Left := ScaleX(16);
    PromptText.Top := ScaleY(14);
    PromptText.Width := Form.ClientWidth - ScaleX(32);
    PromptText.AutoSize := False;
    PromptText.Height := ScaleY(144);
    PromptText.WordWrap := True;
    PromptText.Caption := Prompt;

    InstructionText := TNewStaticText.Create(Form);
    InstructionText.Parent := Form;
    InstructionText.Left := ScaleX(16);
    InstructionText.Top := ScaleY(164);
    InstructionText.Width := Form.ClientWidth - ScaleX(32);
    InstructionText.AutoSize := False;
    InstructionText.Height := ScaleY(32);
    InstructionText.WordWrap := True;
    InstructionText.Caption := Instruction;

    Edit := TNewEdit.Create(Form);
    Edit.Parent := Form;
    Edit.Left := ScaleX(16);
    Edit.Top := ScaleY(200);
    Edit.Width := Form.ClientWidth - ScaleX(32);
    Edit.Text := '';

    OkButton := TNewButton.Create(Form);
    OkButton.Parent := Form;
    OkButton.Caption := 'OK';
    OkButton.Width := ScaleX(96);
    OkButton.Height := ScaleY(28);
    OkButton.Left := Form.ClientWidth - ScaleX(16 + 96 + 8 + 96);
    OkButton.Top := Form.ClientHeight - ScaleY(16 + 28);
    OkButton.ModalResult := mrOk;
    OkButton.Default := True;

    CancelButton := TNewButton.Create(Form);
    CancelButton.Parent := Form;
    CancelButton.Caption := 'Cancel';
    CancelButton.Width := ScaleX(96);
    CancelButton.Height := ScaleY(28);
    CancelButton.Left := Form.ClientWidth - ScaleX(16 + 96);
    CancelButton.Top := Form.ClientHeight - ScaleY(16 + 28);
    CancelButton.ModalResult := mrCancel;
    CancelButton.Cancel := True;

    Form.ActiveControl := Edit;
    Result := Form.ShowModal() = mrOk;
    if Result then
      Typed := Edit.Text;
  finally
    Form.Free();
  end;
end;

// Deleting the library takes its backups with it (they are inside it by
// default), so a ticked box alone is not enough: the exact word, in capitals,
// must be typed. Anything else, including Cancel, keeps it.
function ConfirmLibraryDelete(): Boolean;
var
  Typed, Copies: String;
  Total: Int64;
begin
  Typed := '';
  Copies := '';
  Total := FolderBytes(UninstDataDir + '\library');
  // Only named when the library exists: the copies are deleted with it, and
  // without it they may be the only good copy (see DeleteLibraryNeighbours).
  if DirExists(UninstDataDir + '\library') and HasRestoreCopies() then
  begin
    Total := Total + MatchingFoldersBytes(UninstDataDir, 'library.pre_restore_*') +
      MatchingFoldersBytes(UninstDataDir, '.restore_staging_*');
    Copies := #13#10#13#10 + 'It also deletes the copies a library restore left beside it ' +
      '(library.pre_restore_*, .restore_staging_*, library.restore-lock). Together: ' + SizeText(Total) + '.';
  end;
  Result := AskTypedWord('Delete your library?',
    'Your library (' + UninstDataDir + '\library) is ' + SizeText(FolderBytes(UninstDataDir + '\library')) +
    '. It holds your projects, translations, audio and video, and your backups too - ' +
    'backups are inside it by default. This can''t be undone.' + Copies,
    'Type DELETE in capital letters to delete it. Anything else keeps it.', Typed) and
    (CompareStr(Typed, 'DELETE') = 0);
end;

function InitializeUninstall(): Boolean;
var
  Extra: String;
begin
  Result := True;
  DeleteLibrary := False;
  DeleteSettings := False;
  DeleteModels := False;
  CleanAll := False;
  // Only folders Baihe Studio put there are ever removed (see InstallDirProblem).
  ProgramOwned := IsBaiheInstallDir(ExpandConstant('{app}')) and
    FileExists(ExpandConstant('{app}\app\installer\launcher.py'));
  UninstDataDir := ReadMarker(ExpandConstant('{app}\app\INSTALLED'), ExpandConstant('{app}'),
    UninstDataDirCreated);
  if UninstallSilent() then
  begin
    // A silent uninstall keeps all user data unless /CLEAN is passed.
    if HasCleanSwitch() then
    begin
      CleanAll := True;
      DeleteLibrary := True;
      DeleteSettings := True;
      DeleteModels := True;
    end;
  end
  else if (UninstDataDir <> '') and DirExists(UninstDataDir) then
  begin
    Result := AskWhatToDelete();
    if Result and DeleteLibrary and not ConfirmLibraryDelete() then
    begin
      // "Remove everything" would delete the whole data folder, library
      // included, so it can't stand once the library is kept. The settings
      // and models it ticked go back to what the user had chosen themselves,
      // as when they answer No to its own confirmation.
      if CleanAll then
      begin
        DeleteSettings := PrevSettings;
        DeleteModels := PrevModels;
      end;
      CleanAll := False;
      DeleteLibrary := False;
      Extra := '';
      if DeleteSettings then
        Extra := Extra + #13#10 + '  - your settings and API keys (.env)';
      if DeleteModels then
        Extra := Extra + #13#10 + '  - downloaded AI models (model_cache)';
      if Extra = '' then
        MsgBox('Your library was kept: you did not type DELETE. Nothing else of yours will be deleted.',
          mbInformation, MB_OK)
      else
        MsgBox('Your library was kept: you did not type DELETE. These will still be deleted, ' +
          'because you ticked them:' + Extra, mbInformation, MB_OK);
    end;
  end;
end;

procedure AddLine(var List: String; const Line: String);
begin
  List := List + #13#10 + '  - ' + Line;
end;

procedure DeleteTree(const Path, Name: String; var Removed, Left: String);
begin
  if DirExists(Path) then
  begin
    if IsLink(Path) then
    begin
      if RemoveDir(Path) then
        AddLine(Removed, Name + ' - only the link at ' + Path + '; the folder it points to was kept')
      else
        AddLine(Left, Name + ' - a link at ' + Path + ' that couldn''t be removed; the folder it points to was kept');
    end
    else if DelTreeNoLinks(Path) and not DirExists(Path) then
      AddLine(Removed, Name)
    else
      AddLine(Left, Name + ' - couldn''t be removed completely (a file may be in use)');
  end;
end;

// Deletes the %TEMP% items matching Pattern (folders, or files when
// Files is set). Returns how many. A folder is renamed first: Windows refuses
// that while another running Baihe copy has a file open or works in it, and
// such a folder is skipped whole instead of being half deleted. (An open file
// can't be deleted either, so loose files need no such check.) The folders are
// listed before any is renamed: a renamed one still matches baihe_*, and the
// search could meet it again and rename it once more.
function DeleteTempMatches(const Pattern: String; Files: Boolean): Integer;
var
  Temp: String;
  Rec: TFindRec;
  IsDir: Boolean;
  Moved: String;
  Folders: array of String;
  I: Integer;
begin
  Result := 0;
  Temp := GetEnv('TEMP');
  if Temp = '' then
    Exit;
  if FindFirst(AddBackslash(Temp) + Pattern, Rec) then
  try
    repeat
      IsDir := (Rec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0;
      if IsDir and not Files then
      begin
        SetArrayLength(Folders, GetArrayLength(Folders) + 1);
        Folders[GetArrayLength(Folders) - 1] := Rec.Name;
      end
      else if Files and not IsDir then
      begin
        if DeleteFile(AddBackslash(Temp) + Rec.Name) then
          Result := Result + 1;
      end;
    until not FindNext(Rec);
  finally
    FindClose(Rec);
  end;
  for I := 0 to GetArrayLength(Folders) - 1 do
  begin
    Moved := AddBackslash(Temp) + Folders[I] + '.uninstall';
    if RenameFile(AddBackslash(Temp) + Folders[I], Moved) and DelTreeNoLinks(Moved) then
      Result := Result + 1;
  end;
end;

// Baihe Studio's own named leftovers in %TEMP%: work folders named
// baihe_*, and the loose files its code makes there: extension page files
// baihe_page_*, scratch audio/images baihe_tmp_* and baihe_typeset_*, pip
// dry-run reports baihe-plan-*, and torch pin lists baihe-torch-pins-*.
// (Temporary folders Python names itself, tmp*, can't be told apart from
// other programs' and are left alone.) Returns how many.
function DeleteOwnTempItems(): Integer;
begin
  Result := DeleteTempMatches('baihe_*', False) + DeleteTempMatches('baihe_page_*', True) +
    DeleteTempMatches('baihe_tmp_*', True) + DeleteTempMatches('baihe_typeset_*', True) +
    DeleteTempMatches('baihe-plan-*', True) + DeleteTempMatches('baihe-torch-pins-*', True);
end;

function EnvOrDefault(const Name, Fallback: String): String;
begin
  Result := GetEnv(Name);
  if Result = '' then
    Result := Fallback;
end;

procedure NoteShared(const Path, Name: String; var Left: String);
begin
  if DirExists(Path) then
    AddLine(Left, Name + ' (' + Path + ', ' + SizeText(FolderBytes(Path)) + ') - shared with other programs, never deleted here');
end;

// Deletes the folders directly in Dir whose names match Pattern. A junction
// or symlink is removed as a link only: recursing into it could leave Dir and
// delete what it points to. Returns how many.
function DeleteMatchingFolders(const Dir, Pattern: String): Integer;
var
  Rec: TFindRec;
  Path: String;
begin
  Result := 0;
  if FindFirst(AddBackslash(Dir) + Pattern, Rec) then
  try
    repeat
      Path := AddBackslash(Dir) + Rec.Name;
      if (Rec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
      begin
        if (Rec.Attributes and $400) <> 0 then // FILE_ATTRIBUTE_REPARSE_POINT
        begin
          if RemoveDir(Path) then
            Result := Result + 1;
        end
        else if DelTreeNoLinks(Path) then
          Result := Result + 1;
      end;
    until not FindNext(Rec);
  finally
    FindClose(Rec);
  end;
end;

// What a library restore leaves beside the library: its lock file, the
// previous library and an unfinished staging folder (db/library_folder.py,
// services/library_restore_service.py). Called only when the library is being
// deleted, and does nothing unless it is gone: until then a pre_restore
// folder may be the only good copy of it.
procedure DeleteLibraryNeighbours(var Removed, Left: String);
var
  Count: Integer;
begin
  if DirExists(UninstDataDir + '\library') then
    Exit;
  if FileExists(UninstDataDir + '\library.restore-lock') then
  begin
    if DeleteFile(UninstDataDir + '\library.restore-lock') then
      AddLine(Removed, 'the library restore lock (library.restore-lock)')
    else
      AddLine(Left, 'library.restore-lock - couldn''t be deleted; remove it by hand');
  end;
  Count := DeleteMatchingFolders(UninstDataDir, 'library.pre_restore_*') +
    DeleteMatchingFolders(UninstDataDir, '.restore_staging_*');
  if Count > 0 then
    AddLine(Removed, IntToStr(Count) + ' folder(s) a library restore left beside it (library.pre_restore_*, .restore_staging_*)');
  // Not deleted: a copy kept before a Reset library (library.pre_reset_*) is
  // outside what the owner asked this to remove; NoteKeptData reports it.
end;

procedure NoteKeptFolder(const Name, Caption: String; var Left: String);
begin
  if DirExists(UninstDataDir + '\' + Name) then
    AddLine(Left, Caption + ' (' + UninstDataDir + '\' + Name + ', ' +
      SizeText(FolderBytes(UninstDataDir + '\' + Name)) + ')');
end;

// What is still in the data folder once the steps above have run, by name
// and size only. No file is opened, so the settings file's keys are never
// shown.
procedure NoteKeptData(var Left: String);
begin
  if DirExists(UninstDataDir + '\library') then
    AddLine(Left, 'your library (' + UninstDataDir + '\library, ' +
      SizeText(FolderBytes(UninstDataDir + '\library')) + ')');
  if FileExists(UninstDataDir + '\.env') then
    AddLine(Left, 'your settings and API keys (.env) in ' + UninstDataDir + ' (contents are never shown)');
  if DirExists(UninstDataDir + '\model_cache') then
    AddLine(Left, 'downloaded AI models (' + UninstDataDir + '\model_cache, ' +
      SizeText(FolderBytes(UninstDataDir + '\model_cache')) + ')');
  if FileExists(UninstDataDir + '\vtuber_names.json') then
    AddLine(Left, 'vtuber_names.json - couldn''t be deleted; remove it by hand');
  // Folders the app makes in the data folder after Setup. No uninstall box
  // deletes them, so they are named here instead of silently surviving a
  // "remove everything" in a folder Setup didn't create.
  NoteKeptFolder('voice_engines', 'downloaded voice engines', Left);
  NoteKeptFolder('playwright_browsers', 'the downloaded browser', Left);
  NoteKeptFolder('saved_comics', 'comics you saved', Left);
  NoteKeptFolder('baihe_trash', 'items you moved to Trash (kept unless you delete the library)', Left);
  NoteKeptFolder('android', 'the Android app update file', Left);
  NoteKeptFolder('browser-extension', 'the browser extension folder', Left);
  NoteKeptFolder('content_packs', 'the downloaded data update', Left);
  NoteKeptFolder('pending_install', 'a queued Diagnostics install', Left);
  if HasRestoreCopies() then
  begin
    if DirExists(UninstDataDir + '\library') then
      AddLine(Left, 'library copies a restore left beside it (library.pre_restore_*, .restore_staging_*, library.restore-lock); they go when you delete the library')
    else
      AddLine(Left, 'library copies a restore left beside it (library.pre_restore_*, .restore_staging_*, library.restore-lock) and no library folder: one of them may hold your real library, so none was deleted');
  end;
  if AnyFolderMatches(UninstDataDir, 'library.pre_reset_*') then
    AddLine(Left, 'a copy of the library kept before a reset (library.pre_reset_*); delete it by hand if you no longer need it');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Removed, Left, Summary: String;
  Temps: Integer;
  LibraryExisted: Boolean;
begin
  // After Inno's own "Are you sure" (InitializeUninstall runs before it, so
  // answering No there would have kept the program without its service);
  // Abort here still stops the uninstall before anything is removed.
  if CurUninstallStep = usAppMutexCheck then
  begin
    if not RemoveService() then
      Abort;
    Exit;
  end;
  if CurUninstallStep <> usPostUninstall then
    Exit;
  Removed := '';
  Left := '';

  // The program: pip-installed packages and .pyc files aren't in Inno's own
  // file list, so the two program folders go explicitly -- but only when
  // Baihe Studio put them there.
  if ProgramOwned then
  begin
    DeleteTree(ExpandConstant('{app}\python'), 'the bundled Python and its packages', Removed, Left);
    DeleteTree(ExpandConstant('{app}\app'), 'the program files', Removed, Left);
    DeleteTree(ExpandConstant('{app}\service'), 'the background service''s files', Removed, Left);
    DeleteTree(ExpandConstant('{app}\app-update'), 'the app update''s work folder', Removed, Left);
    if DeleteAppVersionFolders(ExpandConstant('{app}')) > 0 then
      AddLine(Removed, 'earlier app versions kept by app updates');
  end;
  RemoveDir(ExpandConstant('{app}'));

  if UninstDataDir <> '' then
  begin
    if CleanAll and UninstDataDirCreated then
    begin
      // Setup created this folder, so everything in it is Baihe Studio's.
      DeleteTree(UninstDataDir, 'the data folder ' + UninstDataDir + ' and everything in it', Removed, Left);
    end
    else
    begin
      // Only these named items, never the folder's other contents: the
      // folder may be one the user picked and shares with other files.
      LibraryExisted := DirExists(UninstDataDir + '\library');
      if DeleteLibrary then
      begin
        DeleteTree(UninstDataDir + '\library', 'your library (projects, backups, logs, caches, browser profiles)', Removed, Left);
        // Items cleared from the library wait here until deleted from Trash.
        DeleteTree(UninstDataDir + '\baihe_trash', 'items you moved to Trash', Removed, Left);
      end;
      // Only when a library existed and is now gone: with none, a
      // library.pre_restore_* folder may hold the real library.
      if DeleteLibrary and LibraryExisted then
      begin
        DeleteLibraryNeighbours(Removed, Left);
      end;
      if DeleteSettings and FileExists(UninstDataDir + '\.env') then
        if DeleteFile(UninstDataDir + '\.env') then
          AddLine(Removed, 'your settings and API keys (.env)')
        else
          AddLine(Left, 'your settings and API keys (.env) - couldn''t be deleted; remove it by hand');
      if DeleteModels then
        DeleteTree(UninstDataDir + '\model_cache', 'downloaded AI models', Removed, Left);
      // Only "Remove everything": big, app-made and downloaded again on demand,
      // but not among the three boxes, so a plain tick never reaches them.
      if CleanAll then
      begin
        DeleteTree(UninstDataDir + '\voice_engines', 'downloaded voice engines', Removed, Left);
        DeleteTree(UninstDataDir + '\playwright_browsers', 'the downloaded browser', Removed, Left);
      end;
      // Baihe's downloaded VTuber name list and its half-written download:
      // these two names only, never a *.part pattern, on every uninstall. The
      // folder may be one the user picked and shares with other files.
      if FileExists(UninstDataDir + '\vtuber_names.json') then
        if not DeleteFile(UninstDataDir + '\vtuber_names.json') then
          AddLine(Left, 'vtuber_names.json - couldn''t be deleted; remove it by hand');
      DeleteFile(UninstDataDir + '\vtuber_names.json.part');
      // The launcher's own files (not user data), by name, then its folder
      // only if that leaves it empty.
      DeleteFile(UninstDataDir + '\launcher\server.pid');
      DeleteFile(UninstDataDir + '\launcher\shutdown.token');
      DeleteFile(UninstDataDir + '\launcher\starting.lock');
      DeleteFile(UninstDataDir + '\launcher\server.lock');
      DeleteFile(UninstDataDir + '\launcher\env.lock');
      DeleteFile(UninstDataDir + '\launcher\server.log');
      DeleteFile(UninstDataDir + '\launcher\install.log');
      RemoveDir(UninstDataDir + '\launcher');
      // Removed only if nothing else is left in it.
      RemoveDir(UninstDataDir);
      if CleanAll and DirExists(UninstDataDir) then
        AddLine(Left, 'other files in ' + UninstDataDir + ' that Baihe Studio didn''t make');
    end;
  end;

  if (UninstDataDir <> '') and DirExists(UninstDataDir) then
    NoteKeptData(Left);

  if CleanAll then
  begin
    Temps := DeleteOwnTempItems();
    if Temps > 0 then
      AddLine(Removed, IntToStr(Temps) + ' of Baihe Studio''s temporary items in %TEMP% (baihe_*)');
  end
  else
    AddLine(Left, 'Baihe Studio''s temporary items in %TEMP% (baihe_*), deleted only by a clean uninstall');
  AddLine(Removed, 'the Start menu and desktop shortcuts, and the Apps entry');
  NoteShared(ExpandConstant('{localappdata}\ms-playwright'), 'Playwright browsers', Left);
  NoteShared(ExpandConstant('{localappdata}\pip\cache'), 'pip''s download cache', Left);
  NoteShared(EnvOrDefault('HF_HOME', ExpandConstant('{%USERPROFILE}\.cache\huggingface')), 'Hugging Face''s model cache', Left);
  NoteShared(EnvOrDefault('TORCH_HOME', ExpandConstant('{%USERPROFILE}\.cache\torch')), 'PyTorch''s cache', Left);
  NoteShared(EnvOrDefault('OLLAMA_MODELS', ExpandConstant('{%USERPROFILE}\.ollama\models')), 'Ollama models', Left);
  NoteShared(ExpandConstant('{%USERPROFILE}\.cache\audio-separator-models'), 'The vocal separator''s models', Left);
  NoteShared(ExpandConstant('{%USERPROFILE}\.cache\modelscope'), 'ModelScope''s model cache', Left);
  NoteShared(ExpandConstant('{%USERPROFILE}\.paddlex'), 'PaddleOCR''s models', Left);
  NoteShared(ExpandConstant('{%USERPROFILE}\.deno'), 'Deno (the JavaScript runtime Diagnostics can install)', Left);
  AddLine(Left, 'Ollama itself, if you use it (Baihe Studio never installed it)');
  AddLine(Left, 'Python, Git, ffmpeg and Node.js, if you installed them with winget (remove them in Settings > Apps)');
  AddLine(Left, 'temporary files other programs could also have made (%TEMP%\tmp*)');
  AddLine(Left, 'automatic backups you pointed at a folder outside the data folder, if any');

  if CleanAll then
    Summary := 'Clean uninstall finished.'
  else
    Summary := 'Uninstall finished.';
  Summary := Summary + #13#10#13#10 + 'Removed:' + Removed;
  if Left <> '' then
    Summary := Summary + #13#10#13#10 + 'Left on this PC:' + Left;
  Log(Summary);
  if not UninstallSilent() then
    MsgBox(Summary, mbInformation, MB_OK);
end;
