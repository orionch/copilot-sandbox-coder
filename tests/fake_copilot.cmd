@echo off
rem No parenthesised blocks: an argument containing ")" would break the block
set "FAKEPY=python"
"%FAKEPY%" -X utf8 "%~dp0fake_copilot.py" %*
exit /b %ERRORLEVEL%
