; Makes the installer from dist\Revocamen, with Inno Setup 6:
;     iscc packaging\revocamen.iss
; It installs for the current user only, so it needs no administrator.

#define Version "1.0.1"

[Setup]
AppId={{6C1B4B0E-6D0C-4E55-9C0B-6B0C7A1D9E52}
AppName=Revocamen
AppVersion={#Version}
AppPublisher=Extinxi
DefaultDirName={autopf}\Revocamen
DefaultGroupName=Revocamen
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
; No AppMutex: it is looked at when the installer starts, before PrepareToInstall can ask
; the app to quit. The code below looks at the same name and says the same words.
OutputDir=..\dist
OutputBaseFilename=Revocamen-{#Version}-setup
SetupIconFile=..\docs\assets\raven.ico
UninstallDisplayIcon={app}\Revocamen.exe
WizardStyle=modern
; Makes Windows look at the icon again, or a pinned one keeps the old picture after an update.
ChangesAssociations=yes
Compression=lzma2
SolidCompression=yes

[Tasks]
Name: desktopicon; Description: "Make a shortcut on the desktop"; Flags: unchecked

[InstallDelete]
; Files of an older version that the new one doesn't have.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\Revocamen\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Revocamen"; Filename: "{app}\Revocamen.exe"
Name: "{autodesktop}\Revocamen"; Filename: "{app}\Revocamen.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Revocamen.exe"; Description: "Open Revocamen"; Flags: postinstall nowait skipifsilent

[Code]
// The app may be running in the background, where nobody sees it. It ends when it is asked
// to, unless it is saving files. Versions before 1.0 don't know --quit, and would take it
// for the name of a folder.
procedure AskToQuit;
var
  Code: Integer;
  App: String;
  VersionMS, VersionLS: Cardinal;
begin
  App := ExpandConstant('{app}\Revocamen.exe');
  if CheckForMutexes('RevocamenIsRunning') and GetVersionNumbers(App, VersionMS, VersionLS) then
    if (VersionMS shr 16) >= 1 then
      Exec(App, '--quit', '', SW_SHOW, ewWaitUntilTerminated, Code);
end;

// Whether the app has ended. If not, the person is asked to close it, as AppMutex would.
// Without anybody to ask, the answer is no.
function HasEnded(Words: String): Boolean;
begin
  AskToQuit;
  Result := True;
  while Result and CheckForMutexes('RevocamenIsRunning') do
  begin
    Result := SuppressibleMsgBox(Words, mbError, MB_OKCANCEL, IDCANCEL) = IDOK;
    if Result then
      AskToQuit;  // closing the window may only have hidden it
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Words: String;
begin
  Words := FmtMessage(SetupMessage(msgSetupAppRunningError), ['Revocamen']);
  if HasEnded(Words) then
    Result := ''
  else
    Result := Words;
end;

function InitializeUninstall(): Boolean;
begin
  Result := HasEnded(FmtMessage(SetupMessage(msgUninstallAppRunningError), ['Revocamen']));
end;

// Before any file goes: --disconnect takes our lines out of Claude Code's settings, or it
// would try to start a program that isn't there at every request. It also takes away the
// value that starts Revocamen with Windows. Then ask about the saved copies.
procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Code: Integer;
  App: String;
begin
  if Step <> usUninstall then
    exit;
  App := ExpandConstant('{app}\Revocamen.exe');
  if not Exec(App, '--disconnect', '', SW_SHOW, ewWaitUntilTerminated, Code) or (Code <> 0) then
    SuppressibleMsgBox('Claude Code''s settings could not be changed. Open settings.json in your ' +
      '.claude folder and take out the entries with "revocamen.hook".', mbError, MB_OK, IDOK);
  // Without anybody to ask, the copies stay.
  if SuppressibleMsgBox('Do you also want to delete all saved copies of your files?' + #13#10#13#10 +
      'You can then not undo anything any more. Your own files are not touched.',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
    Exec(App, '--remove-copies', '', SW_SHOW, ewWaitUntilTerminated, Code);
end;
