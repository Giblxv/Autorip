@echo off
REM Gera dist\AutoRIP\AutoRIP.exe (one-file) e, se o Inno Setup 6 estiver instalado, Output\AutoRIP_Setup.exe
python -m pip install -r requirements.txt || goto :err
python tools\generate_mobile_qrs.py || goto :err
pyinstaller --noconfirm --clean --onefile --name AutoRIP --distpath dist\AutoRIP --workpath build\pyinstaller --noconsole --icon installer_assets\autorip.ico --collect-submodules scipy.ndimage --collect-submodules scipy.special --collect-submodules scipy.linalg --collect-submodules scipy._lib --collect-submodules watchdog.observers --collect-all webview --collect-all clr_loader --hidden-import clr --add-data "autorip\ui;autorip\ui" autorip_gui.py || goto :err
if exist "agent\print_agent.py" (
  echo Compilando PrintExpAgent.exe...
  if exist "agent\requirements.txt" python -m pip install -r agent\requirements.txt || goto :err
  pyinstaller --noconfirm --clean --onefile --name PrintExpAgent --paths . --distpath dist\PrintExpAgent --workpath build\pyinstaller-agent --noconsole --icon installer_assets\autorip.ico --exclude-module numpy --exclude-module scipy --exclude-module PIL --add-data "autorip\ui\brand-mark.png;autorip\ui" agent\print_agent.py || goto :err
) else (
  echo AVISO: agent\print_agent.py nao encontrado; o instalador sera gerado sem o agente.
)
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" (
  "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" installer.iss
  if errorlevel 1 goto :err
) else (
  echo Instale o Inno Setup 6 para gerar o AutoRIP_Setup.exe.
)
echo Pronto. Teste: dist\AutoRIP\AutoRIP.exe
exit /b 0
:err
echo Falhou.
exit /b 1
