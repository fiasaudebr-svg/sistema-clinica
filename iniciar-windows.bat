@echo off
chcp 65001 >nul
REM Inicia o sistema no Windows. Na primeira vez instala tudo sozinho.
cd /d "%~dp0"

set PY=
where py >nul 2>nul && set PY=py -3
if not defined PY (where python >nul 2>nul && set PY=python)
if not defined PY (
  echo Python nao encontrado. Instale em https://www.python.org/downloads/
  echo IMPORTANTE: na instalacao marque "Add Python to PATH".
  pause
  exit /b 1
)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)"
if errorlevel 1 (
  echo Seu Python e muito antigo. Instale o 3.12 ou mais novo em https://www.python.org/downloads/
  pause
  exit /b 1
)

if not exist .venv (
  echo ^>^> Primeira vez: preparando o ambiente ^(leva alguns minutos^)...
  %PY% -m venv .venv || (pause & exit /b 1)
)
call .venv\Scripts\activate.bat
python -m pip install -q --disable-pip-version-check -r requirements.txt || (echo Falha ao instalar. Confira sua internet. & pause & exit /b 1)

set PRIMEIRA=0
if not exist db.sqlite3 set PRIMEIRA=1
python manage.py migrate --noinput -v0 || (pause & exit /b 1)
if "%PRIMEIRA%"=="1" (
  echo ^>^> Criando usuarios e dados de demonstracao...
  python manage.py dados_exemplo --demonstracao
)

echo.
echo ==============================================================
echo   Sistema rodando em:  http://localhost:8000/entrar/
echo   Pagina do paciente:  http://localhost:8000/agendar/
echo   Usuarios de teste (senha clinica123):
echo      admin, recepcao, faturamento, ana.fisio, bruno.psi
echo   Para parar: feche esta janela
echo ==============================================================
start "" http://localhost:8000/entrar/
python manage.py runserver 8000
pause
