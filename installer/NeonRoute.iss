; NeonRoute Inno Setup Installer Script
; Compiles lightweight portable dist\NeonRoute_v<AppVersion> into Setup.exe (~25-30 MB).
; Python dependencies and optional engines are installed silently via scripts\setup_environment.py.
;
; CLI usage:
;   iscc /DAppVersion=0.9.9.9-beta /DSourceDir=..\dist\NeonRoute_v0.9.9.9-beta /O..\dist installer\NeonRoute.iss

#ifndef AppVersion
  #define AppVersion "0.9.9.9-beta"
#endif

#ifndef SourceDir
  #define SourceDir "..\dist\NeonRoute_v" + AppVersion
#endif

#define AppName "NeonRoute"
#define AppPublisher "NeonRoute"
#define AppURL "https://github.com/ZabotaOblizkih/NeonRoute"
#define AppExePython "runtime\python\pythonw.exe"
#define AppUserModelID "NeonRoute.Desktop.App.1"

[Setup]
AppId={{8E9A7C3D-4F1B-4A2E-9D6C-1B5E3F7A9C2D}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} v{#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}
AppUpdatesURL={#AppURL}/releases
DefaultDirName={sd}\NeonRoute
DefaultGroupName={#AppName}
AllowNoIcons=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=NeonRoute_v{#AppVersion}_Setup
SetupIconFile=..\assets\neonroute.ico
UninstallDisplayIcon={app}\assets\neonroute.ico
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
russian.TaskDesktopIcon=Создать ярлык на Рабочем столе
english.TaskDesktopIcon=Create a desktop shortcut
russian.TaskDownloadLlama=Скачать движок llama-server.exe (для локальных LLM)
english.TaskDownloadLlama=Download llama-server.exe engine (for local LLMs)
russian.TaskDownloadVoice=Установить голосовой контур (CPU PyTorch, Silero TTS v5, Whisper, FFmpeg)
english.TaskDownloadVoice=Install voice stack (CPU PyTorch, Silero TTS v5, Whisper, FFmpeg)
russian.TaskDownloadDsh=Установить CLI @deepseek-ai/dsh (режим «Инженер»)
english.TaskDownloadDsh=Install @deepseek-ai/dsh CLI (Engineer mode)
russian.StatusInstallDeps=Этап 1/4: Установка зависимостей Python (requirements.txt)...
english.StatusInstallDeps=Step 1/4: Installing Python dependencies (requirements.txt)...
russian.StatusDownloadLlama=Этап 2/4: Загрузка движка llama-server.exe...
english.StatusDownloadLlama=Step 2/4: Downloading llama-server.exe engine...
russian.StatusDownloadVoice=Этап 3/4: Загрузка голосового стека и моделей (Silero TTS v5 / Whisper / FFmpeg)...
english.StatusDownloadVoice=Step 3/4: Downloading voice stack & models (Silero TTS v5 / Whisper / FFmpeg)...
russian.StatusDownloadDsh=Этап 4/4: Установка CLI @deepseek-ai/dsh...
english.StatusDownloadDsh=Step 4/4: Installing @deepseek-ai/dsh CLI...
russian.StatusCanceling=Отмена установки и остановка процессов...
english.StatusCanceling=Canceling installation and stopping background processes...
russian.StepErrBody=Не удалось выполнить шаг:%n%1%n%nКод возврата: %2%nЛог установки: %3%n%nПоследние строки лога:%n%4%n%nНажмите «Повтор», чтобы повторить шаг, «Пропустить», чтобы продолжить без этого компонента, или «Прервать» для отмены.
english.StepErrBody=Failed to execute step:%n%1%n%nExit code: %2%nInstall log: %3%n%nLast log lines:%n%4%n%nChoose Retry to try again, Ignore to skip this step, or Abort to cancel.
russian.WarnNonAsciiPath=Выбранный путь содержит не-ASCII символы (например, кириллицу). Внешние C++/CUDA-движки (llama-server, Forge) могут работать нестабильно с такими путями. Продолжить установку в эту папку?
english.WarnNonAsciiPath=The selected path contains non-ASCII characters. External C++/CUDA engines (llama-server, Forge) may behave unpredictably with such paths. Continue anyway?
russian.ErrProgramFiles=Установка в Program Files не поддерживается, так как NeonRoute хранит конфиги, логи и базы данных в папке приложения. Выберите путь, доступный для записи (например, C:\NeonRoute).
english.ErrProgramFiles=Installing into Program Files is not supported because NeonRoute stores configs, logs, and databases inside the application directory. Please choose a writable path (e.g., C:\NeonRoute).
russian.SummaryHeader=Установка NeonRoute завершена. Итоги по компонентам:
english.SummaryHeader=NeonRoute setup finished. Component summary:
russian.SummaryDepsLabel=Зависимости Python (requirements.txt)
english.SummaryDepsLabel=Python dependencies (requirements.txt)
russian.SummaryLlamaLabel=Движок LLM (llama-server.exe)
english.SummaryLlamaLabel=LLM Engine (llama-server.exe)
russian.SummaryVoiceLabel=Голосовой контур (Silero / Whisper / FFmpeg)
english.SummaryVoiceLabel=Voice stack (Silero / Whisper / FFmpeg)
russian.SummaryDshLabel=CLI @deepseek-ai/dsh (режим «Инженер»)
english.SummaryDshLabel=@deepseek-ai/dsh CLI (Engineer mode)
russian.StateOk=Установлено / Загружено
english.StateOk=Installed / Downloaded
russian.StateNotSelected=Не выбрано
english.StateNotSelected=Not selected
russian.StateSkipped=Пропущено / Ошибка сети
english.StateSkipped=Skipped / Network error
russian.SummaryHintSkipped=Некоторые компоненты не были установлены или были пропущены. Вы можете докачать их позже в настройках NeonRoute («Параметры и настройки -> Движок LLM / Голос»).%nПолный лог установки: %1
english.SummaryHintSkipped=Some components were not installed or were skipped. You can download them later in NeonRoute settings.%nFull install log: %1
russian.SummaryHintLog=Полный лог установки: %1
english.SummaryHintLog=Full install log: %1

[Tasks]
Name: "desktopicon"; Description: "{cm:TaskDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "download_llama"; Description: "{cm:TaskDownloadLlama}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "download_voice"; Description: "{cm:TaskDownloadVoice}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "download_dsh"; Description: "{cm:TaskDownloadDsh}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; Clean code and embedded runtime before upgrading over an existing installation.
; User data (config.json, server_config.ini, data/, models/, bin/, history/, etc.) is preserved.
Type: filesandordirs; Name: "{app}\runtime\python"
Type: filesandordirs; Name: "{app}\core"
Type: filesandordirs; Name: "{app}\services"
Type: filesandordirs; Name: "{app}\ui"
Type: filesandordirs; Name: "{app}\mobile_server"
Type: filesandordirs; Name: "{app}\utils"
Type: filesandordirs; Name: "{app}\scripts"

[Files]
; Core application, lightweight embedded runtime, assets, and default directories
Source: "{#SourceDir}\*"; DestDir: "{app}"; Excludes: "server_config.ini,data\user_personas.json,characters\Серафина*"; Flags: ignoreversion recursesubdirs createallsubdirs

; User-editable files: never overwrite existing user configuration or personas on upgrade,
; and never remove them on uninstall.
Source: "{#SourceDir}\server_config.ini"; DestDir: "{app}"; Flags: ignoreversion onlyifdoesntexist uninsneveruninstall skipifsourcedoesntexist
Source: "{#SourceDir}\data\user_personas.json"; DestDir: "{app}\data"; Flags: ignoreversion onlyifdoesntexist uninsneveruninstall skipifsourcedoesntexist
Source: "{#SourceDir}\characters\Серафина*"; DestDir: "{app}\characters"; Flags: ignoreversion onlyifdoesntexist uninsneveruninstall skipifsourcedoesntexist

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExePython}"; Parameters: """{app}\main.py"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\neonroute.ico"; AppUserModelID: "{#AppUserModelID}"
Name: "{group}\{cm:UninstallProgram,{#AppName}}"; Filename: "{uninstallexe}"; IconFilename: "{app}\assets\neonroute.ico"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExePython}"; Parameters: """{app}\main.py"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\neonroute.ico"; AppUserModelID: "{#AppUserModelID}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExePython}"; Parameters: """{app}\main.py"""; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[Code]
type
  TMsg = record
    hwnd: HWND;
    message: UINT;
    wParam: Longint;
    lParam: Longint;
    time: DWORD;
    pt: TPoint;
  end;

const
  PM_REMOVE = 1;
  QS_ALLINPUT = $04FF;

function PeekMessage(var lpMsg: TMsg; hWnd: HWND; wMsgFilterMin, wMsgFilterMax, wRemoveMsg: UINT): BOOL;
  external 'PeekMessageW@user32.dll stdcall';
function TranslateMessage(const lpMsg: TMsg): BOOL;
  external 'TranslateMessage@user32.dll stdcall';
function DispatchMessage(const lpMsg: TMsg): Longint;
  external 'DispatchMessageW@user32.dll stdcall';
function MsgWaitForMultipleObjects(nCount: DWORD; pHandles: Longint; bWaitAll: BOOL; dwMilliseconds: DWORD; dwWakeMask: DWORD): DWORD;
  external 'MsgWaitForMultipleObjects@user32.dll stdcall';
function GetTickCount: DWORD;
  external 'GetTickCount@kernel32.dll stdcall';

procedure PumpWindowMessages;
var
  Msg: TMsg;
begin
  while PeekMessage(Msg, 0, 0, 0, PM_REMOVE) do
  begin
    TranslateMessage(Msg);
    DispatchMessage(Msg);
  end;
end;

var
  // 0 = not selected, 1 = ok, 2 = skipped/error
  DepsStatus: Integer;
  LlamaStatus: Integer;
  VoiceStatus: Integer;
  DshStatus: Integer;
  DepsNote: string;
  LlamaNote: string;
  VoiceNote: string;
  DshNote: string;
  IsFreshInstall: Boolean;
  HadTargetDir: Boolean;
  IsRunningPostStep: Boolean;
  CancelRequested: Boolean;
  StepAbortedByUser: Boolean;
  OrigCancelOnClick: TNotifyEvent;

procedure CustomCancelButtonClick(Sender: TObject);
begin
  if IsRunningPostStep then
  begin
    if not CancelRequested then
    begin
      if MsgBox(SetupMessage(msgExitSetupMessage), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        CancelRequested := True;
        WizardForm.CancelButton.Enabled := False;
        WizardForm.StatusLabel.Caption := CustomMessage('StatusCanceling');
        WizardForm.FilenameLabel.Caption := '';
        WizardForm.Repaint;
      end;
    end;
    Exit;
  end;
  if OrigCancelOnClick <> nil then
    OrigCancelOnClick(Sender);
end;

procedure InitializeWizard;
begin
  DepsStatus := 0;
  LlamaStatus := 0;
  VoiceStatus := 0;
  DshStatus := 0;
  DepsNote := '';
  LlamaNote := '';
  VoiceNote := '';
  DshNote := '';
  IsFreshInstall := False;
  HadTargetDir := False;
  IsRunningPostStep := False;
  CancelRequested := False;
  StepAbortedByUser := False;
  OrigCancelOnClick := WizardForm.CancelButton.OnClick;
  WizardForm.CancelButton.OnClick := @CustomCancelButtonClick;
end;

function HasNonAscii(const S: string): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to Length(S) do
  begin
    if Ord(S[I]) > 127 then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

function IsProtectedProgramFiles(const DirPath: string): Boolean;
var
  LowerDir, Pf86, Pf64: string;
begin
  LowerDir := LowerCase(RemoveBackslashUnlessRoot(DirPath));
  Pf86 := LowerCase(RemoveBackslashUnlessRoot(ExpandConstant('{commonpf32}')));
  Pf64 := LowerCase(RemoveBackslashUnlessRoot(ExpandConstant('{commonpf64}')));
  Result := (Pos(Pf86, LowerDir) = 1) or (Pos(Pf64, LowerDir) = 1);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  SelectedDir: string;
begin
  Result := True;
  if CurPageID = wpSelectDir then
  begin
    SelectedDir := WizardDirValue;
    if IsProtectedProgramFiles(SelectedDir) then
    begin
      MsgBox(CustomMessage('ErrProgramFiles'), mbError, MB_OK);
      Result := False;
      Exit;
    end;
    if HasNonAscii(SelectedDir) then
    begin
      if MsgBox(CustomMessage('WarnNonAsciiPath'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDNO then
      begin
        Result := False;
        Exit;
      end;
    end;
  end;
end;

function ReadLastLogLines(const LogFile: string; MaxLines: Integer): string;
var
  Lines: TArrayOfString;
  NonEmpty: array of string;
  Count, I, StartIdx: Integer;
begin
  Result := '(log is empty)';
  if not FileExists(LogFile) then
    Exit;
  if not LoadStringsFromFile(LogFile, Lines) then
    Exit;

  Count := 0;
  SetArrayLength(NonEmpty, GetArrayLength(Lines));
  for I := 0 to GetArrayLength(Lines) - 1 do
  begin
    if Trim(Lines[I]) <> '' then
    begin
      NonEmpty[Count] := Lines[I];
      Count := Count + 1;
    end;
  end;

  if Count = 0 then
    Exit;

  StartIdx := Count - MaxLines;
  if StartIdx < 0 then
    StartIdx := 0;

  Result := '';
  for I := StartIdx to Count - 1 do
  begin
    if Result <> '' then
      Result := Result + #13#10;
    Result := Result + NonEmpty[I];
  end;
end;

function ReadSingleLineUtf8(const FilePath: string): string;
var
  Lines: TArrayOfString;
  I: Integer;
begin
  Result := '';
  if not FileExists(FilePath) then
    Exit;
  if not LoadStringsFromFile(FilePath, Lines) then
    Exit;
  for I := GetArrayLength(Lines) - 1 downto 0 do
  begin
    if Trim(Lines[I]) <> '' then
    begin
      Result := Trim(Lines[I]);
      Exit;
    end;
  end;
end;

procedure KillProcessTreeByPidFile(const PidFile: string);
var
  PidText: string;
  KillCode: Integer;
begin
  PidText := ReadSingleLineUtf8(PidFile);
  if PidText <> '' then
  begin
    Exec('taskkill.exe', '/F /T /PID ' + PidText, '', SW_HIDE, ewWaitUntilTerminated, KillCode);
    Sleep(300);
  end;
end;

procedure CleanupPartialDownloads(const AppDir: string);
begin
  DelTree(AppDir + '\bin\*.part', False, True, False);
  DelTree(AppDir + '\bin\*.tmp', False, True, False);
  DelTree(AppDir + '\models\voice\*.part', False, True, False);
  DelTree(AppDir + '\models\voice\*.tmp', False, True, False);
end;

procedure RollbackAfterCancel(const AppDir: string);
var
  DesktopLnk, StartGroup: string;
begin
  CleanupPartialDownloads(AppDir);
  if not IsFreshInstall then
    Exit;

  DesktopLnk := ExpandConstant('{autodesktop}\{#AppName}.lnk');
  if FileExists(DesktopLnk) then
    DeleteFile(DesktopLnk);

  StartGroup := ExpandConstant('{group}');
  if DirExists(StartGroup) then
    DelTree(StartGroup, True, True, True);

  RegDeleteKeyIncludingSubkeys(
    HKEY_CURRENT_USER,
    'Software\Microsoft\Windows\CurrentVersion\Uninstall\{8E9A7C3D-4F1B-4A2E-9D6C-1B5E3F7A9C2D}_is1'
  );

  if HadTargetDir then
    DelTree(AppDir + '\*', False, True, True)
  else
    DelTree(AppDir, True, True, True);
end;

function RunSetupStep(
  const StepName: string;
  const StepTitle: string;
  const ProgressPct: Integer;
  const PythonExe: string;
  const SetupScript: string;
  const AppDir: string;
  const LogFile: string;
  var StepStatus: Integer;
  var StepNote: string
): Boolean;
var
  CmdParams, ProgressFile, DoneFile, PidFile, ProgressText, LastProgressText, DoneText: string;
  ResultCode, DummyCode: Integer;
  Choice: Integer;
  TailText, ErrMsg, LastLine: string;
  LastPollTick, NowTick: DWORD;
begin
  Result := True;
  StepStatus := 0;
  StepNote := '';
  StepAbortedByUser := False;
  ProgressFile := AppDir + '\logs\install_progress.txt';
  DoneFile := AppDir + '\logs\install_done.txt';
  PidFile := AppDir + '\logs\install_pid.txt';

  while True do
  begin
    DeleteFile(ProgressFile);
    DeleteFile(DoneFile);
    DeleteFile(PidFile);
    LastProgressText := '';
    CancelRequested := False;

    WizardForm.StatusLabel.Caption := StepTitle;
    WizardForm.FilenameLabel.Visible := True;
    WizardForm.FilenameLabel.Caption := '';
    WizardForm.ProgressGauge.Style := npbstMarquee;
    WizardForm.CancelButton.Enabled := True;
    IsRunningPostStep := True;
    WizardForm.Repaint;

    SaveStringToFile(LogFile, #13#10 + '=== ' + StepTitle + ' ===' + #13#10, True);
    CmdParams :=
      '/D /C ""' + PythonExe + '" "' + SetupScript + '" --step ' + StepName +
      ' --base-dir "' + AppDir + '" --progress-file "' + ProgressFile +
      '" --done-file "' + DoneFile + '" --pid-file "' + PidFile +
      '" >> "' + LogFile + '" 2>&1"';

    if not Exec('cmd.exe', CmdParams, AppDir, SW_HIDE, ewNoWait, DummyCode) then
    begin
      ResultCode := -1;
    end
    else
    begin
      LastPollTick := 0;
      while not FileExists(DoneFile) do
      begin
        if CancelRequested then
        begin
          KillProcessTreeByPidFile(PidFile);
          SaveStringToFile(LogFile, #13#10 + '[CANCELED] Installation canceled by user.' + #13#10, True);
          DeleteFile(ProgressFile);
          DeleteFile(DoneFile);
          DeleteFile(PidFile);
          IsRunningPostStep := False;
          WizardForm.ProgressGauge.Style := npbstNormal;
          WizardForm.CancelButton.Enabled := False;
          WizardForm.FilenameLabel.Caption := '';
          StepStatus := 2;
          StepNote := 'Отменено пользователем';
          Result := False;
          Exit;
        end;

        NowTick := GetTickCount;
        if (LastPollTick = 0) or ((NowTick - LastPollTick) >= 150) then
        begin
          LastPollTick := NowTick;
          ProgressText := ReadSingleLineUtf8(ProgressFile);
          if (ProgressText <> '') and (ProgressText <> LastProgressText) then
          begin
            LastProgressText := ProgressText;
            WizardForm.FilenameLabel.Caption := ProgressText;
            WizardForm.Repaint;
          end;
        end;

        PumpWindowMessages;
        MsgWaitForMultipleObjects(0, 0, False, 100, QS_ALLINPUT);
        PumpWindowMessages;
      end;

      DoneText := ReadSingleLineUtf8(DoneFile);
      ResultCode := StrToIntDef(DoneText, 1);
    end;

    IsRunningPostStep := False;
    WizardForm.ProgressGauge.Style := npbstNormal;
    WizardForm.ProgressGauge.Min := 0;
    WizardForm.ProgressGauge.Max := 100;
    WizardForm.ProgressGauge.Position := ProgressPct;
    WizardForm.CancelButton.Enabled := False;
    DeleteFile(ProgressFile);
    DeleteFile(DoneFile);
    DeleteFile(PidFile);
    WizardForm.FilenameLabel.Caption := '';

    if ResultCode = 0 then
    begin
      StepStatus := 1;
      StepNote := '';
      Exit;
    end;

    TailText := ReadLastLogLines(LogFile, 8);
    LastLine := ReadLastLogLines(LogFile, 1);
    if Length(LastLine) > 140 then
      LastLine := Copy(LastLine, 1, 137) + '...';

    ErrMsg := FmtMessage(CustomMessage('StepErrBody'), [StepTitle, IntToStr(ResultCode), LogFile, TailText]);

    if WizardSilent then
    begin
      Log('Silent install step failed: ' + StepTitle + ' (code ' + IntToStr(ResultCode) + ')');
      StepStatus := 2;
      StepNote := LastLine;
      Result := False;
      Exit;
    end;

    Choice := MsgBox(ErrMsg, mbError, MB_ABORTRETRYIGNORE);
    if Choice = IDRETRY then
      Continue
    else if Choice = IDIGNORE then
    begin
      StepStatus := 2;
      StepNote := LastLine;
      Result := True;
      Exit;
    end
    else
    begin
      StepStatus := 2;
      StepNote := LastLine;
      StepAbortedByUser := True;
      Result := False;
      Exit;
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  AppDir, PythonExe, SetupScript, LogFile: string;
begin
  AppDir := ExpandConstant('{app}');

  if CurStep = ssInstall then
  begin
    HadTargetDir := DirExists(AppDir);
    IsFreshInstall := not (
      FileExists(AppDir + '\unins000.exe') or
      FileExists(AppDir + '\config.json') or
      FileExists(AppDir + '\data\memory.db')
    );
    Exit;
  end;

  if CurStep <> ssPostInstall then
    Exit;

  PythonExe := AppDir + '\runtime\python\python.exe';
  SetupScript := AppDir + '\scripts\setup_environment.py';
  LogFile := AppDir + '\logs\install.log';
  ForceDirectories(AppDir + '\logs');

  // Step 1: Mandatory Python dependencies (requirements.txt)
  if not RunSetupStep('deps', CustomMessage('StatusInstallDeps'), 35, PythonExe, SetupScript, AppDir, LogFile, DepsStatus, DepsNote) then
  begin
    if CancelRequested then
      RollbackAfterCancel(AppDir);
    Abort;
  end;

  // Step 2: Optional llama-server.exe download
  if WizardIsTaskSelected('download_llama') then
  begin
    if not RunSetupStep('llama', CustomMessage('StatusDownloadLlama'), 65, PythonExe, SetupScript, AppDir, LogFile, LlamaStatus, LlamaNote) then
    begin
      if CancelRequested then
        RollbackAfterCancel(AppDir);
      Abort;
    end;
  end
  else
  begin
    LlamaStatus := 0;
  end;

  // Step 3: Optional voice stack (CPU PyTorch + requirements-voice.txt + models + ffmpeg)
  if WizardIsTaskSelected('download_voice') then
  begin
    if not RunSetupStep('voice', CustomMessage('StatusDownloadVoice'), 90, PythonExe, SetupScript, AppDir, LogFile, VoiceStatus, VoiceNote) then
    begin
      if CancelRequested then
        RollbackAfterCancel(AppDir);
      Abort;
    end;
  end
  else
  begin
    VoiceStatus := 0;
  end;

  // Step 4: Optional DeepSeek Harness CLI (@deepseek-ai/dsh) for Engineer mode.
  // Unlike llama/voice, a failure here is non-fatal (parity with install.bat):
  // the installation continues and the summary reports the component as skipped.
  if WizardIsTaskSelected('download_dsh') then
  begin
    if not RunSetupStep('dsh', CustomMessage('StatusDownloadDsh'), 100, PythonExe, SetupScript, AppDir, LogFile, DshStatus, DshNote) then
    begin
      if CancelRequested then
      begin
        RollbackAfterCancel(AppDir);
        Abort;
      end;
      if StepAbortedByUser then
        Abort;
      DshStatus := 2;
    end;
  end
  else
  begin
    DshStatus := 0;
  end;

  WizardForm.ProgressGauge.Position := 100;
  WizardForm.Repaint;
end;

function FormatComponentLine(const LabelText: string; StatusCode: Integer; const NoteText: string): string;
var
  StateText: string;
begin
  if StatusCode = 1 then
    StateText := CustomMessage('StateOk')
  else if StatusCode = 2 then
  begin
    StateText := CustomMessage('StateSkipped');
    if NoteText <> '' then
      StateText := StateText + ' (' + NoteText + ')';
  end
  else
    StateText := CustomMessage('StateNotSelected');

  Result := '• ' + LabelText + ': ' + StateText;
end;

procedure CurPageChanged(CurPageID: Integer);
var
  AppDir, LogFile, SummaryText: string;
  HasMissingOrSkipped: Boolean;
begin
  if CurPageID = wpFinished then
  begin
    AppDir := ExpandConstant('{app}');
    LogFile := AppDir + '\logs\install.log';
    HasMissingOrSkipped := (DepsStatus = 2) or (LlamaStatus <> 1) or (VoiceStatus <> 1) or (DshStatus <> 1);

    SummaryText :=
      CustomMessage('SummaryHeader') + #13#10 + #13#10 +
      FormatComponentLine(CustomMessage('SummaryDepsLabel'), DepsStatus, DepsNote) + #13#10 +
      FormatComponentLine(CustomMessage('SummaryLlamaLabel'), LlamaStatus, LlamaNote) + #13#10 +
      FormatComponentLine(CustomMessage('SummaryVoiceLabel'), VoiceStatus, VoiceNote) + #13#10 +
      FormatComponentLine(CustomMessage('SummaryDshLabel'), DshStatus, DshNote);

    if HasMissingOrSkipped then
      SummaryText := SummaryText + #13#10 + #13#10 + FmtMessage(CustomMessage('SummaryHintSkipped'), [LogFile])
    else
      SummaryText := SummaryText + #13#10 + #13#10 + FmtMessage(CustomMessage('SummaryHintLog'), [LogFile]);

    WizardForm.FinishedLabel.Caption := SummaryText;
    WizardForm.FinishedLabel.AdjustHeight;
  end;
end;
