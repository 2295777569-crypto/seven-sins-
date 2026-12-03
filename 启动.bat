@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo 找不到项目的 .venv\Scripts\python.exe，请先安装项目依赖。
    pause
    popd
    exit /b 1
)
set "PATH=%CD%\.venv\Scripts;%PATH%"
REM DeepSeek 是国内服务，绕过系统代理直连；避免 Clash 未启动时检测报 ProxyError
set "NO_PROXY=localhost,127.0.0.1,::1,api.deepseek.com"
set "no_proxy=localhost,127.0.0.1,::1,api.deepseek.com"
".venv\Scripts\python.exe" start.py %*
set "result=%errorlevel%"
if not "%result%"=="0" pause
popd
exit /b %result%
