@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem 투자 점검 시연: 예시 기록만 담은 임시 폴더로 켠다. 외장 SSD와 실제 기록을 쓰지 않는다 (journal/demo.py)

python -X utf8 -m journal.demo
pause
