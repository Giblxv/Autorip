; AutoRIP - instalador (Inno Setup 6). Compile com: ISCC installer.iss  (build_windows.bat ja faz isso)
#define AppName "AutoRIP"
#define AppVersion "0.8.118"
#define AppExe "AutoRIP.exe"

[Setup]
AppId={{6B1F2D7C-4A0E-4C57-9E53-A07A4B1D0C11}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=AutoRIP
DefaultDirName={localappdata}\Programs\{#AppName}
DisableDirPage=yes
DisableReadyPage=yes
UsePreviousTasks=yes
DirExistsWarning=yes
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableWelcomePage=no
WizardStyle=modern
WizardSizePercent=130
WizardImageFile=installer_assets\side.bmp
WizardSmallImageFile=installer_assets\small.bmp
WizardImageBackColor=$1A070D
SetupIconFile=installer_assets\autorip.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
OutputBaseFilename=AutoRIP_Setup
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=lowest
CloseApplications=yes

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Messages]
brazilianportuguese.WelcomeLabel1=Bem-vindo ao [name]!
brazilianportuguese.WelcomeLabel2=O [name] automatiza etapas de pré-impressão para DTF e DTF UV: converte a arte com ICC (se configurado), prepara o branco e gera um arquivo .PRT.%n%nO PRT deve ser validado no PrintExp e na sua impressora antes de produção. O processamento local funciona offline.%n%nClique em Avançar para começar.
brazilianportuguese.FinishedHeadingLabel=É isso aí, pessoal!
brazilianportuguese.FinishedLabel=O [name] foi instalado. Jogue uma arte na pasta de entrada e deixe o resto com ele.

[CustomMessages]
brazilianportuguese.TaskDesktop=Criar um atalho na área de trabalho
brazilianportuguese.TaskAutoStart=Iniciar o AutoRIP junto com o Windows (modo automático sempre ligado)
brazilianportuguese.TaskAgentAutoStart=Iniciar o agente de automação do PrintExp junto com o Windows
brazilianportuguese.SelectDirLabel3=Escolha onde os arquivos do programa serão instalados. As pastas de entrada, saída, concluídos, erros e impressos são configuradas separadamente abaixo.
brazilianportuguese.PgFoldersTitle=Configuração inicial
brazilianportuguese.PgFoldersDesc=Pastas de trabalho, perfil de cor e PrintExp em uma única etapa.
brazilianportuguese.PgFoldersSub=As sugestões já funcionam; altere depois em Configurações se precisar.
brazilianportuguese.PgIn=Pasta de ENTRADA (hot folder com artes PNG, TIFF ou JPEG):
brazilianportuguese.PgOut=Pasta de SAÍDA (arquivos .PRT para o PrintExp):
brazilianportuguese.PgIcc=Perfil ICC da impressora (opcional):
brazilianportuguese.PgPrintExp=PrintExp.exe para o agente (opcional):
brazilianportuguese.PgBrowse=Procurar...
brazilianportuguese.PgTemp=Pasta temporária do RIP (opcional; vazio = pasta de saída):
brazilianportuguese.PgTempPrompt=Escolha a pasta para os arquivos temporários do RIP:
brazilianportuguese.PgTempInvalid=A pasta temporária não pode ficar dentro (nem conter) as pastas de entrada, impressos, concluídos ou erros. Escolha outra pasta, por exemplo um SSD exclusivo, ou deixe em branco.
brazilianportuguese.RunApp=Abrir o AutoRIP agora

[Tasks]
Name: "desktopicon"; Description: "{cm:TaskDesktop}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "autostart"; Description: "{cm:TaskAutoStart}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "agentautostart"; Description: "{cm:TaskAgentAutoStart}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "installer_assets\mobile-android.bmp"; DestName: "mobile-android.bmp"; Flags: dontcopy noencryption
Source: "installer_assets\mobile-ios-guide.bmp"; DestName: "mobile-ios-guide.bmp"; Flags: dontcopy noencryption
Source: "dist\AutoRIP\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion createallsubdirs
Source: "dist\PrintExpAgent\PrintExpAgent.exe"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist
Source: "vendor\PrintExpSetup.exe"; DestDir: "{app}\vendor"; Flags: ignoreversion skipifsourcedoesntexist

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Agente PrintExp"; Filename: "{app}\PrintExpAgent.exe"; Parameters: "--gui"; Check: AgentExecutableExists
Name: "{group}\{#AppName} (modo direto, sem navegador)"; Filename: "{app}\{#AppExe}"; Parameters: "--direct"
Name: "{group}\Desinstalar {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon
Name: "{autodesktop}\{#AppName} (modo direto)"; Filename: "{app}\{#AppExe}"; Parameters: "--direct"
Name: "{userstartup}\{#AppName}"; Filename: "{app}\{#AppExe}"; Parameters: "--direct"; Tasks: autostart

[Run]
Filename: "{sys}\schtasks.exe"; Parameters: "/Create /TN ""AutoRIP PrintExp Agent"" /TR """"{app}\PrintExpAgent.exe"""" /SC ONLOGON /RL LIMITED /IT /F"; Tasks: agentautostart; Check: AgentExecutableExists; Flags: runhidden waituntilterminated
Filename: "{app}\vendor\PrintExpSetup.exe"; Description: "Instalar o PrintExp"; Check: PrintExpSetupExists; Flags: postinstall waituntilterminated skipifsilent
Filename: "{app}\{#AppExe}"; Description: "{cm:RunApp}"; Flags: postinstall nowait skipifsilent
; Atualização aceita no painel: o AutoRIP roda o instalador em silêncio com /RELAUNCH=1 e ele abre o programa de novo no fim.
; Outras instalações silenciosas (CI, implantação) não abrem nada.
Filename: "{app}\{#AppExe}"; Flags: nowait runasoriginaluser; Check: RelaunchRequested

[Code]
var
  FoldersPage: TInputDirWizardPage;
  IccEdit, PrintExpEdit, TempEdit: TNewEdit;
  MobileAppsPage: TWizardPage;
  AndroidQrImage, IosQrImage: TBitmapImage;
  AndroidQrLabel, IosQrLabel, MobileAppsNote: TNewStaticText;
  GoogleDriveRoot: String;
  ExistingPage: TWizardPage;
  UpdateRadio, CleanRadio: TNewRadioButton;
  WipeConfigCheck: TNewCheckBox;
  ExistingVersion, ExistingUninstaller: String;

function GetDriveType(lpRootPathName: String): Cardinal;
  external 'GetDriveTypeW@kernel32.dll stdcall';

const
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{6B1F2D7C-4A0E-4C57-9E53-A07A4B1D0C11}_is1';

{ Instalação anterior registrada pelo próprio Inno Setup (por usuário ou por máquina). }
function FindExistingInstall(var Version, Uninstaller: String): Boolean;
begin
  Version := '';
  Uninstaller := '';
  if not RegQueryStringValue(HKCU, UninstallKey, 'UninstallString', Uninstaller) then
    RegQueryStringValue(HKLM, UninstallKey, 'UninstallString', Uninstaller);
  if not RegQueryStringValue(HKCU, UninstallKey, 'DisplayVersion', Version) then
    RegQueryStringValue(HKLM, UninstallKey, 'DisplayVersion', Version);
  Uninstaller := RemoveQuotes(Uninstaller);
  Result := (Uninstaller <> '') and FileExists(Uninstaller);
end;

{ Também pela linha de comando (instalação silenciosa e smoke do CI):
  /CLEANINSTALL=1 remove a versão anterior; /WIPECONFIG=1 apaga a configuração. }
function CleanInstallChosen: Boolean;
begin
  Result := (ExistingPage <> nil) and (CleanRadio.Checked or (ExpandConstant('{param:CLEANINSTALL|0}') = '1'));
end;

function WipeConfigChosen: Boolean;
begin
  Result := CleanInstallChosen() and (WipeConfigCheck.Checked or (ExpandConstant('{param:WIPECONFIG|0}') = '1'));
end;

function IsUpgrade: Boolean;
begin
  { Começar do zero apagando a configuração: refaça a configuração inicial. }
  Result := (not WipeConfigChosen()) and FileExists(ExpandConstant('{userappdata}\AutoRIP\autorip.json'));
end;

procedure UpdateExistingChoice(Sender: TObject);
begin
  WipeConfigCheck.Enabled := CleanRadio.Checked;
  if not CleanRadio.Checked then
    WipeConfigCheck.Checked := False;
end;

procedure CreateExistingPage;
var
  Info, Note: TNewStaticText;
  Caption: String;
begin
  if not FindExistingInstall(ExistingVersion, ExistingUninstaller) then
    Exit;
  if ExistingVersion = '' then
    Caption := 'O AutoRIP já está instalado neste computador.'
  else
    Caption := 'O AutoRIP ' + ExistingVersion + ' já está instalado neste computador.';
  Caption := Caption + ' Esta é a versão {#AppVersion}.';
  ExistingPage := CreateCustomPage(wpWelcome, 'AutoRIP já instalado', 'Escolha como instalar a versão {#AppVersion}.');

  Info := TNewStaticText.Create(ExistingPage);
  Info.Parent := ExistingPage.Surface;
  Info.Left := 0;
  Info.Top := 0;
  Info.Width := ExistingPage.SurfaceWidth;
  Info.AutoSize := False;
  Info.WordWrap := True;
  Info.Height := ScaleY(32);
  Info.Caption := Caption;

  UpdateRadio := TNewRadioButton.Create(ExistingPage);
  UpdateRadio.Parent := ExistingPage.Surface;
  UpdateRadio.Left := 0;
  UpdateRadio.Top := Info.Top + Info.Height + ScaleY(8);
  UpdateRadio.Width := ExistingPage.SurfaceWidth;
  UpdateRadio.Height := ScaleY(20);
  UpdateRadio.Caption := 'Atualizar (recomendado): mantém configurações, senha, pastas e atalhos';
  UpdateRadio.Font.Style := [fsBold];
  UpdateRadio.Checked := True;
  UpdateRadio.OnClick := @UpdateExistingChoice;

  CleanRadio := TNewRadioButton.Create(ExistingPage);
  CleanRadio.Parent := ExistingPage.Surface;
  CleanRadio.Left := 0;
  CleanRadio.Top := UpdateRadio.Top + UpdateRadio.Height + ScaleY(10);
  CleanRadio.Width := ExistingPage.SurfaceWidth;
  CleanRadio.Height := ScaleY(20);
  CleanRadio.Caption := 'Remover a versão instalada e instalar a nova do zero';
  CleanRadio.Font.Style := [fsBold];
  CleanRadio.OnClick := @UpdateExistingChoice;

  WipeConfigCheck := TNewCheckBox.Create(ExistingPage);
  WipeConfigCheck.Parent := ExistingPage.Surface;
  WipeConfigCheck.Left := ScaleX(20);
  WipeConfigCheck.Top := CleanRadio.Top + CleanRadio.Height + ScaleY(6);
  WipeConfigCheck.Width := ExistingPage.SurfaceWidth - ScaleX(20);
  WipeConfigCheck.Height := ScaleY(20);
  WipeConfigCheck.Caption := 'Também apagar configurações, contas de acesso, senhas e integrações';
  WipeConfigCheck.Enabled := False;

  Note := TNewStaticText.Create(ExistingPage);
  Note.Parent := ExistingPage.Surface;
  Note.Left := ScaleX(20);
  Note.Top := WipeConfigCheck.Top + WipeConfigCheck.Height + ScaleY(6);
  Note.Width := ExistingPage.SurfaceWidth - ScaleX(20);
  Note.AutoSize := False;
  Note.WordWrap := True;
  Note.Height := ScaleY(60);
  Note.Caption := 'O AutoRIP precisa estar fechado. Artes e arquivos .PRT nas pastas de entrada, saída, impressos, concluídos e erros nunca são apagados.';
end;

{ Configuração e estado do AutoRIP; as pastas de artes ficam intactas. }
procedure WipeConfigFiles;
var
  Dir: String;
  Names: array of String;
  I: Integer;
begin
  Dir := ExpandConstant('{userappdata}\AutoRIP\');
  SetArrayLength(Names, 23);
  Names[0] := 'autorip.json';
  Names[1] := 'auth.json';
  Names[2] := 'hot_folders.json';
  Names[3] := 'outbox.json';
  Names[4] := 'trello_seen.json';
  Names[5] := 'window.json';
  Names[6] := 'panel.json';
  Names[7] := 'print-agent.json';
  Names[8] := 'logo.png';
  Names[9] := 'watermark.png';
  Names[10] := 'accounts.json';
  Names[11] := 'brand\logo.png';
  Names[12] := 'brand\watermark.png';
  Names[13] := 'update_state.json';
  Names[14] := 'artes_recentes.json';
  Names[15] := 'printexp_overlay.json';
  Names[16] := 'autorip.json.copia';
  Names[17] := 'registro.log';
  Names[18] := 'registro.log.1';
  Names[19] := 'folha.json';
  Names[20] := 'rolo.json';
  Names[21] := 'primeiros-passos.json';
  Names[22] := 'notas-da-entrada.json';
  Log('AutoRIP-clean-install: removing configuration files from ' + Dir);
  for I := 0 to GetArrayLength(Names) - 1 do
    DeleteFile(Dir + Names[I]);
  DelTree(Dir + 'autorip.json.danificado-*', False, True, False);
end;

{ Desinstala a versão anterior sem perguntas e espera terminar. O desinstalador
  do Inno se copia para a pasta temporária e sai, então espere o registro sumir. }
function RunPreviousUninstaller: String;
var
  ResultCode, Waited: Integer;
  Version, Uninstaller: String;
begin
  Result := '';
  Log('AutoRIP-clean-install: uninstalling previous version ' + ExistingVersion + ': ' + ExistingUninstaller);
  if not Exec(ExistingUninstaller, '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '', SW_HIDE,
      ewWaitUntilTerminated, ResultCode) then
  begin
    Result := 'Não foi possível executar o desinstalador da versão anterior (' + SysErrorMessage(ResultCode) + ').';
    Exit;
  end;
  Waited := 0;
  { O desinstalador apaga o próprio unins*.exe por último. }
  while (FindExistingInstall(Version, Uninstaller) or FileExists(ExistingUninstaller)) and (Waited < 240) do
  begin
    Sleep(500);
    Waited := Waited + 1;
  end;
  if FindExistingInstall(Version, Uninstaller) or FileExists(ExistingUninstaller) then
    Result := 'A versão anterior não foi removida. Feche o AutoRIP (e o agente do PrintExp) e execute o instalador de novo.';
end;

function ProcessRunning(const ExeName: String): Boolean;
var
  ResultCode: Integer;
begin
  Result := Exec(ExpandConstant('{cmd}'), '/C tasklist /FI "IMAGENAME eq ' + ExeName + '" /NH | find /I "' + ExeName + '"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if CleanInstallChosen() then
  begin
    while ProcessRunning('{#AppExe}') or ProcessRunning('PrintExpAgent.exe') do
      if WizardSilent() or (MsgBox('Feche o AutoRIP e o agente do PrintExp (inclusive o ícone perto do relógio) e clique em Repetir.',
          mbError, MB_RETRYCANCEL) <> IDRETRY) then
      begin
        Result := 'Instalação cancelada: o AutoRIP continua aberto. Nada foi removido.';
        Exit;
      end;
    Result := RunPreviousUninstaller();
    if (Result = '') and WipeConfigChosen() then
      WipeConfigFiles();
  end;
end;

function FindPrintExp: String;
var
  Candidates: array of String;
  I: Integer;
begin
  Result := '';
  SetArrayLength(Candidates, 5);
  Candidates[0] := ExpandConstant('{commonpf64}\PrintExp\PrintExp.exe');
  Candidates[1] := ExpandConstant('{commonpf32}\PrintExp\PrintExp.exe');
  Candidates[2] := ExpandConstant('{sd}\PrintExp\PrintExp.exe');
  Candidates[3] := ExpandConstant('{commonpf32}\PrintExp_V5\PrintExp.exe');
  Candidates[4] := ExpandConstant('{sd}\PrintExp_V5\PrintExp.exe');
  for I := 0 to GetArrayLength(Candidates) - 1 do
    if FileExists(Candidates[I]) then
    begin
      Result := Candidates[I];
      Exit;
    end;
end;

{ Pasta "Meu Drive" do app Google Drive para computador; vazio se não houver.
  Só olha unidades locais/removíveis: unidade de rede desconectada pode travar. }
function FindGoogleDrive: String;
var
  Letter: Integer;
  Root: String;
  Names: array of String;
  I: Integer;
begin
  Result := '';
  SetArrayLength(Names, 3);
  Names[0] := 'Meu Drive';
  Names[1] := 'My Drive';
  Names[2] := 'Mi unidad';
  for Letter := Ord('C') to Ord('Z') do
  begin
    Root := Chr(Letter) + ':\';
    if (GetDriveType(Root) = 2) or (GetDriveType(Root) = 3) then
      for I := 0 to GetArrayLength(Names) - 1 do
        if DirExists(Root + Names[I]) then
        begin
          Result := Root + Names[I];
          Exit;
        end;
  end;
  for I := 0 to GetArrayLength(Names) - 1 do
    if DirExists(ExpandConstant('{%USERPROFILE}\') + Names[I]) then
    begin
      Result := ExpandConstant('{%USERPROFILE}\') + Names[I];
      Exit;
    end;
end;

procedure UseGoogleDrive(Sender: TObject);
begin
  FoldersPage.Values[0] := GoogleDriveRoot + '\AutoRIP\Entrada';
end;

procedure BrowseIcc(Sender: TObject);
var
  FileName: String;
begin
  FileName := IccEdit.Text;
  if GetOpenFileName('', FileName, '', 'Perfis ICC (*.icc;*.icm)|*.icc;*.icm|Todos os arquivos|*.*', 'icc') then
    IccEdit.Text := FileName;
end;

procedure BrowseTemp(Sender: TObject);
var
  Dir: String;
begin
  Dir := TempEdit.Text;
  if BrowseForFolder(CustomMessage('PgTempPrompt'), Dir, True) then
    TempEdit.Text := Dir;
end;

procedure BrowsePrintExp(Sender: TObject);
var
  FileName: String;
begin
  FileName := PrintExpEdit.Text;
  if GetOpenFileName('', FileName, '', 'Executável (*.exe)|*.exe|Todos os arquivos|*.*', 'exe') then
    PrintExpEdit.Text := FileName;
end;

function AddFileRow(Page: TInputDirWizardPage; Top: Integer; const Caption: String; Kind: Integer): TNewEdit;
var
  Lbl: TNewStaticText;
  Button: TNewButton;
begin
  Lbl := TNewStaticText.Create(Page);
  Lbl.Parent := Page.Surface;
  Lbl.Caption := Caption;
  Lbl.Left := 0;
  Lbl.Top := Top;
  Lbl.Width := Page.SurfaceWidth;
  Lbl.AutoSize := False;
  Lbl.WordWrap := True;
  Lbl.Height := ScaleY(16);

  Result := TNewEdit.Create(Page);
  Result.Parent := Page.Surface;
  Result.Left := 0;
  Result.Top := Lbl.Top + Lbl.Height + ScaleY(3);
  Result.Width := Page.Edits[0].Width;

  Button := TNewButton.Create(Page);
  Button.Parent := Page.Surface;
  Button.Caption := CustomMessage('PgBrowse');
  Button.Left := Page.Buttons[0].Left;
  Button.Width := Page.Buttons[0].Width;
  Button.Height := Page.Buttons[0].Height;
  Button.Top := Result.Top - ((Button.Height - Result.Height) div 2);
  if Kind = 1 then
    Button.OnClick := @BrowseIcc
  else if Kind = 3 then
    Button.OnClick := @BrowseTemp
  else
    Button.OnClick := @BrowsePrintExp;
end;

procedure InitializeWizard;
var
  DriveButton: TNewButton;
begin
  { cores e fonte no estilo do programa }
  WizardForm.Color := $E1F8FF;
  WizardForm.MainPanel.Color := $1A1A1A;
  WizardForm.PageNameLabel.Font.Color := $00D8FF;
  WizardForm.PageNameLabel.Font.Style := [fsBold];
  WizardForm.PageDescriptionLabel.Font.Color := clWhite;
  WizardForm.WelcomeLabel1.Font.Name := 'Comic Sans MS';
  WizardForm.WelcomeLabel1.Font.Size := 16;
  WizardForm.FinishedHeadingLabel.Font.Name := 'Comic Sans MS';
  WizardForm.FinishedHeadingLabel.Font.Size := 16;

  CreateExistingPage();

  FoldersPage := CreateInputDirPage(wpSelectTasks, CustomMessage('PgFoldersTitle'), CustomMessage('PgFoldersDesc'),
    CustomMessage('PgFoldersSub'), False, '');
  FoldersPage.Add(CustomMessage('PgIn'));
  FoldersPage.Add(CustomMessage('PgOut'));
  FoldersPage.Values[0] := ExpandConstant('{userdocs}\AutoRIP\Entrada');
  FoldersPage.Values[1] := ExpandConstant('{userdocs}\AutoRIP\Saida');

  IccEdit := AddFileRow(FoldersPage, FoldersPage.Edits[1].Top + FoldersPage.Edits[1].Height + ScaleY(14),
    CustomMessage('PgIcc'), 1);
  PrintExpEdit := AddFileRow(FoldersPage, IccEdit.Top + IccEdit.Height + ScaleY(10), CustomMessage('PgPrintExp'), 2);
  PrintExpEdit.Text := FindPrintExp();
  TempEdit := AddFileRow(FoldersPage, PrintExpEdit.Top + PrintExpEdit.Height + ScaleY(10), CustomMessage('PgTemp'), 3);

  GoogleDriveRoot := FindGoogleDrive();
  if GoogleDriveRoot <> '' then
  begin
    DriveButton := TNewButton.Create(FoldersPage);
    DriveButton.Parent := FoldersPage.Surface;
    DriveButton.Caption := 'Usar o Google Drive como entrada (' + GoogleDriveRoot + '\AutoRIP\Entrada)';
    DriveButton.Left := 0;
    DriveButton.Top := TempEdit.Top + TempEdit.Height + ScaleY(10);
    DriveButton.Width := FoldersPage.SurfaceWidth;
    DriveButton.Height := FoldersPage.Buttons[0].Height;
    DriveButton.OnClick := @UseGoogleDrive;
  end;

  ExtractTemporaryFile('mobile-android.bmp');
  ExtractTemporaryFile('mobile-ios-guide.bmp');
  MobileAppsPage := CreateCustomPage(FoldersPage.ID, 'Aplicativos móveis', 'Escaneie um QR para baixar o APK Android ou consultar as instruções para iPhone/iPad.');

  AndroidQrLabel := TNewStaticText.Create(WizardForm);
  AndroidQrLabel.Parent := MobileAppsPage.Surface;
  AndroidQrLabel.SetBounds(10, 6, (MobileAppsPage.SurfaceWidth div 2) - 20, 28);
  AndroidQrLabel.Caption := 'Android - baixar APK';
  AndroidQrLabel.Alignment := taCenter;
  AndroidQrLabel.Font.Style := [fsBold];
  AndroidQrLabel.Font.Color := $1A1A1A;

  IosQrLabel := TNewStaticText.Create(WizardForm);
  IosQrLabel.Parent := MobileAppsPage.Surface;
  IosQrLabel.SetBounds((MobileAppsPage.SurfaceWidth div 2) + 10, 6, (MobileAppsPage.SurfaceWidth div 2) - 20, 28);
  IosQrLabel.Caption := 'iPhone/iPad - instruções';
  IosQrLabel.Alignment := taCenter;
  IosQrLabel.Font.Style := [fsBold];
  IosQrLabel.Font.Color := $1A1A1A;

  AndroidQrImage := TBitmapImage.Create(WizardForm);
  AndroidQrImage.Parent := MobileAppsPage.Surface;
  AndroidQrImage.SetBounds((MobileAppsPage.SurfaceWidth div 4) - 90, 38, 180, 180);
  AndroidQrImage.Stretch := True;
  AndroidQrImage.Center := True;
  AndroidQrImage.Bitmap.LoadFromFile(ExpandConstant('{tmp}\mobile-android.bmp'));

  IosQrImage := TBitmapImage.Create(WizardForm);
  IosQrImage.Parent := MobileAppsPage.Surface;
  IosQrImage.SetBounds((MobileAppsPage.SurfaceWidth * 3 div 4) - 90, 38, 180, 180);
  IosQrImage.Stretch := True;
  IosQrImage.Center := True;
  IosQrImage.Bitmap.LoadFromFile(ExpandConstant('{tmp}\mobile-ios-guide.bmp'));

  MobileAppsNote := TNewStaticText.Create(WizardForm);
  MobileAppsNote.Parent := MobileAppsPage.Surface;
  MobileAppsNote.SetBounds(10, 226, MobileAppsPage.SurfaceWidth - 20, 54);
  MobileAppsNote.Caption := 'Android 0.2.2: prévia assinada com chave de teste; APK otimizado instala separado. iPhone/iPad: o QR abre o guia; ainda não há IPA assinado para distribuição.';
  MobileAppsNote.Alignment := taCenter;
  MobileAppsNote.WordWrap := True;
  MobileAppsNote.Font.Color := $1A1A1A;
end;

function PathInside(const Child, Parent: String): Boolean;
var
  C, P: String;
begin
  C := Lowercase(AddBackslash(Trim(Child)));
  P := Lowercase(AddBackslash(Trim(Parent)));
  Result := (Length(C) >= Length(P)) and (Copy(C, 1, Length(P)) = P);
end;

function OverlapsFolder(const Temp, Folder: String): Boolean;
begin
  Result := PathInside(Temp, Folder) or PathInside(Folder, Temp);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Home: String;
begin
  Result := True;
  if (CurPageID = FoldersPage.ID) and (Trim(TempEdit.Text) <> '') then
  begin
    { Mesmas regras do AutoRIP: entrada, impressos, concluídos e erros (estes três
      ficam por padrão na pasta de dados do AutoRIP). }
    Home := ExpandConstant('{userappdata}\AutoRIP');
    if OverlapsFolder(TempEdit.Text, FoldersPage.Values[0])
        or OverlapsFolder(TempEdit.Text, Home + '\impressos')
        or OverlapsFolder(TempEdit.Text, Home + '\feito')
        or OverlapsFolder(TempEdit.Text, Home + '\erro') then
    begin
      MsgBox(CustomMessage('PgTempInvalid'), mbError, MB_OK);
      Result := False;
    end;
  end;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  { Atualização: a configuração existente é preservada; não pergunte de novo. }
  Result := IsUpgrade() and ((PageID = wpSelectTasks) or (PageID = FoldersPage.ID) or (PageID = MobileAppsPage.ID));
end;

function JsonEscape(const S: String): String;
var R: String;
begin
  R := S;
  StringChangeEx(R, '\', '\\', True);
  StringChangeEx(R, '"', '\"', True);
  StringChangeEx(R, #13#10, '\n', True);
  StringChangeEx(R, #13, '\n', True);
  StringChangeEx(R, #10, '\n', True);
  Result := R;
end;

function AgentExecutableExists: Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\PrintExpAgent.exe'));
end;

function RelaunchRequested: Boolean;
begin
  Result := WizardSilent() and (ExpandConstant('{param:RELAUNCH|0}') = '1');
end;

function PrintExpSetupExists: Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\vendor\PrintExpSetup.exe'));
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Dir, Cfg, AgentCfg, J: String;
begin
  if CurStep = ssPostInstall then
  begin
    ForceDirectories(FoldersPage.Values[0]);
    ForceDirectories(FoldersPage.Values[1]);
    Dir := ExpandConstant('{userappdata}\AutoRIP');
    ForceDirectories(Dir);
    Cfg := Dir + '\autorip.json';
    if not FileExists(Cfg) then   { nao sobrescreve a configuracao em atualizacoes }
    begin
      J := '{' + #13#10 +
           '  "hot_folder": "' + JsonEscape(FoldersPage.Values[0]) + '",' + #13#10 +
           '  "output_folder": "' + JsonEscape(FoldersPage.Values[1]) + '"';
      if Trim(IccEdit.Text) <> '' then
        J := J + ',' + #13#10 + '  "icc_path": "' + JsonEscape(Trim(IccEdit.Text)) + '"';
      if Trim(TempEdit.Text) <> '' then
      begin
        ForceDirectories(Trim(TempEdit.Text));
        J := J + ',' + #13#10 + '  "temp_folder": "' + JsonEscape(Trim(TempEdit.Text)) + '"';
      end;
      J := J + #13#10 + '}';
      SaveStringToFile(Cfg, J, False);
    end;

    AgentCfg := Dir + '\print-agent.json';
    if not FileExists(AgentCfg) then
    begin
      J := '{' + #13#10 +
           '  "program_dir": "' + JsonEscape(ExpandConstant('{app}')) + '",' + #13#10 +
           '  "agent_exe": "' + JsonEscape(ExpandConstant('{app}\PrintExpAgent.exe')) + '",' + #13#10 +
           '  "printexp_exe": "' + JsonEscape(Trim(PrintExpEdit.Text)) + '",' + #13#10 +
           '  "auto_print": false,' + #13#10 +
           '  "uipi_guard": true,' + #13#10 +
           '  "dry_run": false,' + #13#10 +
           '  "hot_folder": "' + JsonEscape(FoldersPage.Values[0]) + '",' + #13#10 +
           '  "output_folder": "' + JsonEscape(FoldersPage.Values[1]) + '",' + #13#10 +
           '  "printed_folder": "' + JsonEscape(ExpandConstant('{userdocs}\AutoRIP\Impressos')) + '",' + #13#10 +
           '  "done_folder": "' + JsonEscape(ExpandConstant('{userdocs}\AutoRIP\Feito')) + '",' + #13#10 +
           '  "error_folder": "' + JsonEscape(ExpandConstant('{userdocs}\AutoRIP\Erro')) + '"' + #13#10 +
           '}';
      SaveStringToFile(AgentCfg, J, False);
    end;
  end;
end;
