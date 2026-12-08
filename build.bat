@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
REM ============================================================
REM  CAN 总线录制分析工具 - 本地一键打包
REM  双击运行，产出 dist\CANBusStudio.exe
REM  流程：装依赖 -> 跑单元测试 -> 无界面自检 -> 打包 -> exe 自检
REM  注意：exe 只能在 Windows 上生成（macOS/Linux 请用 GitHub Actions）
REM ============================================================
title CAN 录制分析工具本地打包
cd /d "%~dp0"

echo [1/6] 检查 Python ...
python --version >nul 2>&1
if errorlevel 1 (
    echo 错误：未找到 Python，请先安装 Python 3.9~3.12 并勾选 Add to PATH
    pause
    exit /b 1
)
python -c "import sys; print('Python', sys.version.split()[0])"

echo [2/6] 安装依赖 ...
python -m pip install --upgrade pip >nul
python -m pip install -r requirements-build.txt
if errorlevel 1 (
    echo 错误：依赖安装失败，请检查网络后重试
    pause
    exit /b 1
)

echo [3/6] 运行单元测试 ...
python -m unittest discover -s tests -v
if errorlevel 1 (
    echo 错误：单元测试未通过，已中止打包
    pause
    exit /b 1
)

echo [4/6] 运行无界面自检 ...
python tools\selftest.py --out selftest.json
if errorlevel 1 (
    echo 错误：自检未通过，已中止打包
    pause
    exit /b 1
)

echo [5/6] 打包 exe（使用 can_recorder.spec）...
if exist dist rmdir /s /q dist
if exist build rmdir /s /q build
python -m PyInstaller --clean --noconfirm can_recorder.spec
if errorlevel 1 (
    echo 打包失败，请查看上方错误信息
    pause
    exit /b 1
)

echo [6/6] 验证 exe（自检写入 dist\selftest.json）...
if not exist "dist\CANBusStudio.exe" (
    echo 错误：exe 未生成
    pause
    exit /b 1
)
"dist\CANBusStudio.exe" --selftest --with-ui --out "dist\selftest.json"
if errorlevel 1 (
    echo 错误：exe 自检未通过，请查看 dist\selftest.json
    pause
    exit /b 1
)

echo.
echo ============================================================
echo  打包完成：%~dp0dist\CANBusStudio.exe
echo  自检结果：%~dp0dist\selftest.json
echo  可直接拷到任意 Windows 电脑双击运行。
echo ============================================================
pause
