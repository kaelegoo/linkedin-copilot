@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv-build\Scripts\python.exe" (
    echo Criando ambiente de build...
    py -3 -m venv .venv-build 2>nul || python -m venv .venv-build || goto :erro
)
".venv-build\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -r requirements.txt pyinstaller || goto :erro

echo Gerando LinkedInCopilot.exe...
".venv-build\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name LinkedInCopilot --collect-all selenium ^
    --distpath . --workpath build --specpath build main_tkinter.py || goto :erro

echo.
echo Pronto: %CD%\LinkedInCopilot.exe
if not defined SEM_PAUSA pause
exit /b 0

:erro
echo.
echo ERRO: nao foi possivel gerar o executavel. Se ele estiver aberto, feche-o e tente de novo.
if not defined SEM_PAUSA pause
exit /b 1
