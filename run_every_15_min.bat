@echo off
rem Runs every 15 minutes from Task Scheduler: fresh prices, then alerts and the data feed.
cd /d C:\Users\mrdyl\Downloads\Rules.checker
C:\Users\mrdyl\miniconda3\python.exe scanner.py --prices-only >> scanner_log.txt 2>&1
C:\Users\mrdyl\miniconda3\python.exe alerts.py >> alerts_log.txt 2>&1
C:\Users\mrdyl\miniconda3\python.exe feed.py >> alerts_log.txt 2>&1
