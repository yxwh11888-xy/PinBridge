@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
title PinBridge Studio — 软硬协同硬件开发工作台
cd /d "%~dp0"

echo ============================================================
echo   PinBridge Studio v0.4.0  (JLCEDA Pro 神经符号软硬协同 AI Agent)
echo ============================================================
echo.

REM 1. Choose Python runtime (.venv preferred, else system python / py)
set "PY_EXE=%~dp0.venv\Scripts\python.exe"
if exist "%PY_EXE%" goto :LAUNCH

echo [1/3] 首次运行：正在检测本机 Python 3.11+ 环境...
where python >nul 2>nul
if not errorlevel 1 (
    set "SYS_PY=python"
) else (
    where py >nul 2>nul
    if not errorlevel 1 (
        set "SYS_PY=py -3"
    ) else (
        echo [错误] 未检测到 Python 3.11+，请先从 https://www.python.org/downloads/ 安装 Python 3.11 或以上版本并勾选 Add to PATH。
        pause
        exit /b 1
    )
)
%SYS_PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
    echo [错误] 检测到当前 Python 版本低于 3.11，PinBridge 要求 Python 3.11+。请升级 Python 后重试。
    pause
    exit /b 1
)

echo [2/3] 正在自动创建独立运行环境 (.venv) 并安装依赖（仅首次需要约 30 秒）...
%SYS_PY% -m venv "%~dp0.venv"
if not exist "%PY_EXE%" (
    echo [错误] 创建 .venv 虚拟环境失败，请检查 Python 安装。
    pause
    exit /b 1
)
"%PY_EXE%" -m pip install --upgrade pip >nul 2>nul
if defined PINBRIDGE_PIP_INDEX_URL (
    "%PY_EXE%" -m pip install -e "%~dp0." --index-url "%PINBRIDGE_PIP_INDEX_URL%"
) else (
    "%PY_EXE%" -m pip install -e "%~dp0."
)
if errorlevel 1 (
    echo [提示] 默认 PyPI 源安装失败，正在自动切换国内镜像（清华 TUNA）重试...
    "%PY_EXE%" -m pip install -e "%~dp0." --index-url https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
)
if errorlevel 1 (
    echo [提示] 清华镜像仍失败，正在自动切换国内镜像（阿里云）重试...
    "%PY_EXE%" -m pip install -e "%~dp0." --index-url https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com
)
if errorlevel 1 (
    echo [错误] 依赖安装失败：默认源与国内镜像（清华/阿里云）均不可用，请检查网络连接或代理设置。
    echo        也可以手动指定镜像后重跑本脚本：
    echo        set PINBRIDGE_PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
    pause
    exit /b 1
)

:LAUNCH
echo [3/3] 正在启动 PinBridge Studio（默认 http://127.0.0.1:8765，端口被占用时会给出中文诊断并自动回退空闲端口）...
echo      如需手动指定端口，可执行：PinBridge-一键启动.bat --port 8766
"%PY_EXE%" "%~dp0scripts\pinbridge_launcher.py" %*
if errorlevel 1 (
    echo.
    echo [提示] PinBridge Studio 已退出。若因 8765 端口被占用且需固定 8765（供嘉立创EDA扩展直连），
    echo        请先关闭占用 8765 的其他程序后重新双击本脚本，或加参数 --port 8766 使用备用端口。
    pause >nul
)
