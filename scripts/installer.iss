; 語音助教的 Windows 安裝程式（Inno Setup 7）。由 package-windows.sh 編譯：要裝的東西它會先放進 Stage，精靈的圖放在 Art。
; 只裝給目前的使用者，不需要系統管理員。設定、紀錄和金鑰都不在安裝資料夾裡，更新和移除都不會動到。

#define Name "語音助教"
#define Id "assistant-speaker-for-c-desktop"
#define Exe Id + ".exe"
; 角色存成的檔案（.asfcm）在系統裡的代號
#define Model "AssistantSpeakerForC.Model"

[Setup]
; assistant_speaker_for_c/avatar.py 靠 AppId 找到裝在哪裡
AppId={#Id}
AppName={#Name}
AppVersion={#Version}
AppVerName={#Name} {#Version}
VersionInfoVersion={#Version}
VersionInfoDescription={#Name}安裝程式
MinVersion=10.0.17763
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
; 放在家目錄底下、不放 AppData：hook 由 Claude 執行裡面的 Python，有些防毒會攔下從 AppData 執行的程式
DefaultDirName={%USERPROFILE}\.local\share\assistant-speaker-for-c
DisableDirPage=auto
DirExistsWarning=no
DisableProgramGroupPage=yes
DisableReadyPage=yes
Compression=lzma2/max
SolidCompression=yes
SetupIconFile=..\desktop\windows\app\icon.ico
UninstallDisplayName={#Name}
UninstallDisplayIcon={app}\{#Exe}
; 更新時由下面的 PrepareToInstall 請它們自己結束
CloseApplications=no
; 預設會擋掉一般使用者建立的資料夾連結，連從這裡打開的 App 也一起擋；skill 和外掛就是用這種連結掛到 Claude Code 的
RedirectionGuard=no
; 請檔案總管重新讀一次檔案類型，.asfcm 的圖示才會馬上出現
ChangesAssociations=yes
; 外觀跟 App 的「柔光」一樣，不用系統預設的樣子。位置在下面的 InitializeWizard 排
WizardStyle=modern windows11 hidebevels
WizardBackColor=#F1F4FE
WizardBackImageFile={#Art}\back-*.png
WizardImageFile=
WizardSmallImageFile=

[Languages]
Name: "zh"; MessagesFile: "compiler:Languages\ChineseTraditional.isl"

[Messages]
zh.WizardSelectDir=要裝在哪裡？
zh.SelectDirDesc=用預設的位置就可以，C 槽快滿再換到別的磁碟。
zh.SelectDirBrowseLabel=多人共用的電腦請用預設位置，別人才改不到。
zh.DiskSpaceMBLabel=需要 [mb] MB 的空間。
zh.WizardReady=更新到 {#Version}
zh.ReadyLabel1=開著的話會先關掉，更新完再打開。
zh.ReadyLabel2b=人物、設定和紀錄都不會動到。
zh.WizardPreparing=準備安裝
zh.PreparingDesc=正在關掉執行中的程式。
zh.WizardInstalling=正在安裝
zh.InstallingLabel=大約要一分鐘。
zh.StatusExtractFiles=正在放好檔案…
zh.CannotContinue=按「取消」離開，再執行一次安裝檔。
zh.ExitSetupMessage=還沒裝好，現在要離開嗎？
zh.WizardUninstalling=正在移除
zh.UninstallStatusLabel=大約要半分鐘。
zh.UninstalledAll=%1移除好了。
zh.ConfirmUninstall=確定要移除%1嗎？%n%n人物、設定、紀錄和你填的金鑰會留在這台電腦上，之後重裝可以接著用。不要金鑰的話，刪掉使用者資料夾裡的 .config\assistant-speaker-for-c。%n%n用 GitHub 登入過的話，登入也會留著。不要的話，到 GitHub 設定的「Authorized OAuth Apps」撤銷「GitHub CLI」；其他電腦上用它登入的，可能也要重新登入。

[InstallDelete]
; 整個換新，新版已經不用的檔案才不會留著。backend 要最後刪：Upgrading 每一行都重新判斷，要看 backend 裡的檔案
Type: filesandordirs; Name: "{app}\dotnet"; Check: Upgrading
Type: filesandordirs; Name: "{app}\mod"; Check: Upgrading
Type: filesandordirs; Name: "{app}\backend"; Check: Upgrading

[Files]
Source: "{#Art}\*.png"; Excludes: "back-*"; Flags: dontcopy
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#Name}"; Filename: "{app}\{#Exe}"

[Registry]
; 點兩下 .asfcm 就用這個 App 匯入。只登記給目前的使用者，移除時一起拿掉（.asfcm 用誰打開由 CurUninstallStepChanged 拿掉）
Root: HKCU; Subkey: "Software\Classes\{#Model}"; ValueType: string; ValueData: "{#Name}的模型"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\{#Model}\DefaultIcon"; ValueType: string; ValueData: "{app}\{#Exe},0"
Root: HKCU; Subkey: "Software\Classes\{#Model}\shell\open\command"; ValueType: string; ValueData: """{app}\{#Exe}"" ""%1"""
Root: HKCU; Subkey: "Software\Classes\.asfcm"; ValueType: string; ValueData: "{#Model}"; Flags: uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\.asfcm\OpenWithProgids"; ValueType: string; ValueName: "{#Model}"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty

[Run]
Filename: "{app}\{#Exe}"; Description: "打開{#Name}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\backend\.venv\Scripts\python.exe"; Parameters: "-m assistant_speaker_for_c.app_setup uninstall"; WorkingDir: "{app}\backend"; Flags: runhidden; RunOnceId: "take-down"
Filename: "{app}\{#Exe}"; Parameters: "--exit"; Flags: runhidden; RunOnceId: "exit"

[UninstallDelete]
; 執行時 Python 可能多寫了幾個快取檔
Type: filesandordirs; Name: "{app}\backend"
Type: dirifempty; Name: "{app}"

[Code]
const
  Edge = 232; // 右邊內容的左緣和寬度
  Wide = 332;

var
  Go, Stop, Browse: TBitmapButton;
  Track, Filled: TBitmapImage; // 進度條：底和已經完成的部分
  Replacing: Boolean;

{ ---- 裝在哪裡、換掉舊的 ---- }

{ .NET 的檔案不見時，App 會跳視窗請人安裝 .NET，安裝程式就一直等它。設成 1 就不跳，直接結束。 }
function SetEnvironmentVariable(Name, Value: String): Boolean;
external 'SetEnvironmentVariableW@kernel32.dll stdcall';

{ 這裡裝著舊的。不能只看 App 的執行檔：它可能被防毒收走了，重裝就是為了修好它，照樣要先停掉背景服務、清掉舊檔。
  更新到一半失敗時兩個檔案都可能不在，所以也看上次登記裝在哪裡。不能看 unins000.exe：別的軟體也有，會刪到別人的東西。 }
function Ours(Folder: String): Boolean;
var
  Known: String;
begin
  Folder := AddBackslash(Folder);
  Result := FileExists(Folder + '{#Exe}') or FileExists(Folder + 'backend\assistant_speaker_for_c\__init__.py') or
    (DirExists(Folder) and RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#Id}_is1', 'InstallLocation', Known) and
     (CompareText(AddBackslash(Known), Folder) = 0));
end;

function Upgrading: Boolean;
begin
  Result := Ours(ExpandConstant('{app}'));
end;

{ 建模工具 PSD2Live 也放在預設的位置裡，移除時會留著；不略過它，用過建模的人就裝不回去。 }
function Occupied(Folder: String): Boolean;
var
  Item: TFindRec;
begin
  Result := False;
  if not FindFirst(AddBackslash(Folder) + '*', Item) then Exit;
  try
    repeat
      Result := (Item.Name <> '.') and (Item.Name <> '..') and (CompareText(Item.Name, 'psd2live') <> 0);
    until Result or not FindNext(Item);
  finally
    FindClose(Item);
  end;
end;

function NextButtonClick(Page: Integer): Boolean;
begin
  Result := True;
  if (Page <> wpSelectDir) or Ours(WizardDirValue) then Exit;
  if Occupied(WizardDirValue) then
  begin
    // 移除時會刪掉這裡面的資料夾，不能跟別的東西混在一起
    SuppressibleMsgBox('這個資料夾裡已經有別的東西了，請選一個空的資料夾。', mbError, MB_OK, IDOK);
    Result := False;
  end
  else if Pos(Lowercase(ExpandConstant('{localappdata}')), Lowercase(WizardDirValue)) = 1 then
    Result := SuppressibleMsgBox('不建議裝在 AppData 裡：有些防毒軟體會攔下 Claude 從那裡執行的程式，嚴重時會讓電腦當機。' + #13#10#13#10 + '還是要裝在這裡嗎？',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDYES) = IDYES;
end;

{ 有執行檔放不進去，就回傳它的名稱；都可以就是空的。防毒隔離過的檔案，原本的路徑會一直被封住，連空的檔案都放不進去。
  Present 是 True 時看已經在那裡的能不能換掉，False 時看還沒有的能不能放。試完都會恢復原狀。 }
function Refused(Folder: String; Present: Boolean): String;
var
  Names: TArrayOfString;
  Place, Parent: String;
  Item, Round: Integer;
begin
  Result := '';
  Names := StringSplit('{#Exe}|backend\.venv\Scripts\python.exe|backend\.venv\Scripts\pythonw.exe|backend\.venv\Scripts\uv.exe|backend\.venv\Scripts\gh.exe', ['|'], stAll);
  for Item := 0 to GetArrayLength(Names) - 1 do
  begin
    Place := Folder + '\' + Names[Item];
    if FileExists(Place) <> Present then Continue;
    Parent := ExtractFileDir(Place);
    if not Present then ForceDirectories(Parent);
    // 接在後面寫空的內容，原本的檔案不會變。剛結束的程式或防毒可能還開著它，等一下再試
    Round := 0;
    while (Round < 10) and not SaveStringToFile(Place, '', True) do
    begin
      Round := Round + 1;
      Sleep(300);
    end;
    if Round = 10 then Result := ExtractFileName(Place);
    if not Present then
    begin
      if (Round < 10) and not DeleteFile(Place) then
      begin
        Sleep(500);
        DeleteFile(Place);
      end;
      while (Length(Parent) >= Length(Folder)) and RemoveDir(Parent) do Parent := ExtractFileDir(Parent); // 只刪得掉空的
    end;
    if Result <> '' then
    begin
      Log('Cannot write: ' + Place);
      Exit;
    end;
  end;
end;

{ 從這個資料夾執行的 App 和每個對話連著的那支，還有沒有在執行。Force 是 True 就直接結束它們。
  只看這個資料夾裡的：別的地方可能也有同名的。查不到就當作沒有，後面試寫檔案時還會再擋一次。 }
function Running(Exe: String; Force: Boolean): Boolean;
var
  Found, One: Variant;
  Item, Count: Integer;
  Place: String;
begin
  Result := False;
  try
    Found := CreateOleObject('WbemScripting.SWbemLocator');
    Found := Found.ConnectServer('.', 'root\cimv2');
    Found := Found.ExecQuery('SELECT * FROM Win32_Process WHERE Name = "{#Exe}"');
    Count := Found.Count;
    for Item := 0 to Count - 1 do
    begin
      One := Found.ItemIndex(Item);
      if VarIsNull(One.ExecutablePath) then Continue;
      Place := One.ExecutablePath;
      if CompareText(Place, Exe) <> 0 then Continue;
      Result := True;
      if Force then One.Terminate();
    end;
  except
    Log('Win32_Process: ' + GetExceptionMessage);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Folder, Name: String;
  Code, Round: Integer;
begin
  Result := '';
  Folder := ExpandConstant('{app}');
  Replacing := Upgrading;
  // 這之後就會刪掉舊的，再放新的：有放不進去的要現在就停下來，不然新的舊的都沒有。背景服務也還沒停，舊的可以照常用
  Name := Refused(Folder, False);
  if Name <> '' then
  begin
    Result := '「' + Name + '」放不進去，可能被防毒軟體隔離了。先到防毒軟體的隔離區把它還原。' + #13#10#13#10 + '現在什麼都還沒換掉。';
    Exit;
  end;
  if not Replacing then Exit;
  // 執行中的檔案換不掉：先停背景服務，再請 App 和每個對話連著的那支結束
  Exec(Folder + '\backend\.venv\Scripts\python.exe', '-m assistant_speaker_for_c.app_setup stop', Folder + '\backend', SW_HIDE, ewWaitUntilTerminated, Code);
  // 不等這支結束：App 卡住時，舊版的會一直等 App 回答。10 秒後還在執行的就直接結束
  SetEnvironmentVariable('DOTNET_DISABLE_GUI_ERRORS', '1');
  Exec(Folder + '\{#Exe}', '--exit', '', SW_HIDE, ewNoWait, Code);
  SetEnvironmentVariable('DOTNET_DISABLE_GUI_ERRORS', ''); // 裝好之後打開的 App 出錯時，還是要看得到
  Round := 0;
  while (Round < 60) and Running(Folder + '\{#Exe}', Round = 40) do
  begin
    Round := Round + 1;
    Sleep(250);
  end;
  if Round = 60 then
    Result := '{#Name}還在執行，沒辦法更新。請在工作管理員結束它，再試一次。'
  else
  begin
    Name := Refused(Folder, True);
    if Name <> '' then Result := '「' + Name + '」還在使用中，換不掉。等一下再試，還是不行就重新開機。' + #13#10#13#10 + '現在什麼都還沒換掉。';
  end;
end;

{ 移除時也會請 App 結束。 }
function InitializeUninstall: Boolean;
begin
  SetEnvironmentVariable('DOTNET_DISABLE_GUI_ERRORS', '1');
  Result := True;
end;

{ 之後裝的別的程式可能改成由它打開 .asfcm：只拿掉自己登記的。 }
procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Known: String;
begin
  if (Step = usUninstall) and RegQueryStringValue(HKCU, 'Software\Classes\.asfcm', '', Known) and (Known = '{#Model}') then
    RegDeleteValue(HKCU, 'Software\Classes\.asfcm', '');
end;

{ ---- 外觀：左邊是背景圖裡的色塊，內容排在右邊。數字是 100% 縮放時的點數 ---- }

{ 圖片按鈕按下去，等於按原本那一顆：原本的移到看不見的地方，Enter 和 Esc 照樣有用。 }
procedure Press(Sender: TObject);
var
  Button: TNewButton;
begin
  if Sender = Go then Button := WizardForm.NextButton
  else if Sender = Stop then Button := WizardForm.CancelButton
  else Button := WizardForm.DirBrowseButton;
  if Button.Enabled then Button.OnClick(Button);
end;

{ 把適合這台縮放比例的圖解出來，回傳路徑。 }
function Picture(Name: String): String;
var
  Zoom: Integer;
  Size: String;
begin
  Zoom := ScaleY(100);
  if Zoom < 113 then Size := '100'
  else if Zoom < 138 then Size := '125'
  else if Zoom < 175 then Size := '150'
  else if Zoom < 225 then Size := '200'
  else Size := '250';
  Name := Name + '-' + Size + '.png';
  Result := ExpandConstant('{tmp}\') + Name;
  if not FileExists(Result) then ExtractTemporaryFile(Name);
end;

procedure Paint(Button: TBitmapButton; Name, Caption: String);
begin
  Button.PngImage.LoadFromFile(Picture(Name));
  Button.Caption := Caption;
end;

function Pill(Place: TWinControl; Name, Caption: String; Size: Integer): TBitmapButton;
begin
  Result := TBitmapButton.Create(WizardForm);
  Result.Stretch := True;
  Result.Width := ScaleX(Size);
  Result.Height := ScaleY(36);
  Result.Cursor := crHand;
  Result.OnClick := @Press;
  Result.Parent := Place;
  Paint(Result, Name, Caption);
end;

function Bar(Name: String; Size: Integer): TBitmapImage;
begin
  Result := TBitmapImage.Create(WizardForm);
  Result.Stretch := True;
  Result.PngImage.LoadFromFile(Picture(Name));
  Result.SetBounds(0, ScaleY(46), ScaleX(Size), ScaleY(10));
  Result.Parent := WizardForm.InstallingPage;
end;

procedure CurInstallProgressChanged(Now, All: Integer);
var
  Size: Integer;
begin
  if All <= 0 then Exit;
  Size := Filled.Height + (Track.Width - Filled.Height) * Now div All;
  if Size <> Filled.Width then Filled.Width := Size;
end;

procedure Title(Text: TNewStaticText; Left, Top: Integer);
begin
  Text.AutoSize := True;
  Text.Font.Size := 17;
  Text.Font.Style := [fsBold];
  Text.Left := ScaleX(Left);
  Text.Top := ScaleY(Top);
end;

procedure Line(Text: TNewStaticText; Left, Top: Integer);
begin
  Text.Font.Size := 10;
  Text.SetBounds(ScaleX(Left), ScaleY(Top), ScaleX(Wide), ScaleY(20));
end;

procedure InitializeWizard;
begin
  with WizardForm do
  begin
    MainPanel.SetBounds(ScaleX(200), 0, ClientWidth - ScaleX(200), ScaleY(104));
    Title(PageNameLabel, Edge - 200, 40);
    Line(PageDescriptionLabel, Edge - 200, 80);
    InnerNotebook.SetBounds(ScaleX(Edge), ScaleY(106), ScaleX(Wide), ScaleY(236));

    SelectDirBitmapImage.Hide;
    SelectDirLabel.Hide;
    DirEdit.Font.Size := 10;
    DirEdit.SetBounds(0, ScaleY(18), ScaleX(Wide), DirEdit.Height);
    Browse := Pill(SelectDirPage, 'browse', '換位置', 84);
    Browse.Left := ScaleX(Wide - 84);
    Browse.Top := DirEdit.Top + DirEdit.Height + ScaleY(12);
    Line(DiskSpaceLabel, 0, 0);
    DiskSpaceLabel.Width := Browse.Left;
    DiskSpaceLabel.Top := Browse.Top + (Browse.Height - DiskSpaceLabel.Height) div 2;
    Line(SelectDirBrowseLabel, 0, 0);
    SelectDirBrowseLabel.Top := Browse.Top + Browse.Height + ScaleY(12);

    Line(ReadyLabel, 0, 0);
    ReadyMemo.Hide;

    Line(StatusLabel, 0, 16);
    FilenameLabel.Hide;
    ProgressGauge.Hide;
    Track := Bar('track', Wide);
    Filled := Bar('filled', 10);

    Title(FinishedHeadingLabel, Edge, 40);
    RunList.Font.Size := 10;

    Go := Pill(WizardForm, 'install', '安裝', 104);
    Go.Left := ScaleX(Edge + Wide - 104);
    Go.Top := ClientHeight - ScaleY(32) - Go.Height;
    Stop := Pill(WizardForm, 'cancel', '取消', 84);
    Stop.Top := Go.Top;
    BackButton.Left := ScaleX(Edge);
    BackButton.Top := Go.Top + (Go.Height - BackButton.Height) div 2;
    NextButton.Left := -ScaleX(2000);
    CancelButton.Left := -ScaleX(2000);
    DirBrowseButton.Left := -ScaleX(2000);
  end;
end;

procedure InitializeUninstallProgressForm;
begin
  with UninstallProgressForm do
  begin
    ClientHeight := ScaleY(200);
    MainPanel.SetBounds(0, 0, ClientWidth, ScaleY(104));
    Title(PageNameLabel, 40, 40);
    Line(PageDescriptionLabel, 40, 80);
    InnerNotebook.SetBounds(ScaleX(40), ScaleY(106), ClientWidth - ScaleX(80), ScaleY(60));
    StatusLabel.Hide;
    ProgressBar.SetBounds(0, ScaleY(20), InnerNotebook.Width, ScaleY(12));
    CancelButton.Hide;
  end;
end;

procedure CurPageChanged(Page: Integer);
begin
  Go.Visible := WizardForm.NextButton.Visible and WizardForm.NextButton.Enabled; // 準備時出錯，只能取消
  Stop.Visible := WizardForm.CancelButton.Visible;
  Stop.Left := ScaleX(Edge + Wide) - Stop.Width;
  if Go.Visible then Stop.Left := Go.Left - ScaleX(10) - Stop.Width;
  case Page of
    wpSelectDir: WizardForm.ActiveControl := WizardForm.NextButton; // 不然會停在路徑欄，把整段路徑反白
    wpReady: Paint(Go, 'update', '更新');
    wpFinished:
    begin
      Paint(Go, 'finish', '完成');
      // 換到這一頁時它會自己重排，所以字和位置都在這裡才設
      with WizardForm do
      begin
        FinishedHeadingLabel.Caption := '裝好了';
        FinishedLabel.Caption := '打開之後會帶你做第一次設定。';
        if Replacing then FinishedLabel.Caption := '已經更新到 {#Version}。';
        Line(FinishedLabel, Edge, 80);
        RunList.SetBounds(ScaleX(Edge - 4), ScaleY(114), ScaleX(Wide), ScaleY(40));
      end;
    end;
  end;
end;
