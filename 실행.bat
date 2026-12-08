@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 아파트 경매 조회기
echo 아파트 경매 조회기를 시작합니다. 잠시 후 브라우저가 열립니다.
echo 사용을 마치면 이 창을 닫으세요.
echo.
set PYTHONIOENCODING=utf-8
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 auction.py
) else (
  python auction.py
)
if errorlevel 1 (
  echo.
  echo 실행에 실패했습니다. Python이 설치되어 있는지 확인해 주세요.
  pause
)
