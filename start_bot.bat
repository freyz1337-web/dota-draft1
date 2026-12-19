@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
if not exist bot_loop.py if exist "C:\dota-bot\bot_loop.py" cd /d "C:\dota-bot"
title Dota Draft bot

where python >nul 2>nul
if errorlevel 1 goto nopython
where git >nul 2>nul
if errorlevel 1 goto nogit

if exist bot_token.txt goto run
echo.
echo Первый запуск. Вставь токен Telegram-бота (от BotFather) и нажми Enter.
echo Чтобы вставить в этом окне, нажми правую кнопку мыши.
set /p TOKEN=Токен: 
>bot_token.txt echo %TOKEN%

:run
python -m pip install -q --disable-pip-version-check requests
python bot_loop.py
if %errorlevel%==3 goto run
echo.
echo Бот остановился. Если выше есть ошибка, сделай скриншот и пришли его.
pause
exit /b

:nopython
echo Python не найден. Установи его с python.org и при установке поставь галочку "Add python.exe to PATH".
pause
exit /b

:nogit
echo Git не найден. Установи его с git-scm.com (все настройки по умолчанию).
pause
exit /b
