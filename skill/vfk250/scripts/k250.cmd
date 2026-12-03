@echo off
setlocal
REM Windows front door — same verbs as k250. `py scripts\k250 ...` also works.
if defined K250_PY (
  set "PY=%K250_PY%"
) else if defined VK250_PY (
  set "PY=%VK250_PY%"
) else if exist "%USERPROFILE%\.vfk250\Scripts\python.exe" (
  set "PY=%USERPROFILE%\.vfk250\Scripts\python.exe"
) else (
  set "PY=py"
)
"%PY%" "%~dp0k250" %*
exit /b %ERRORLEVEL%
