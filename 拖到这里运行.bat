@echo off
chcp 65001 >nul
where python >nul 2>nul
if errorlevel 1 (
    echo 没找到 Python。请先安装 Python 3.8 以上版本，安装时勾选 Add Python to PATH。
    pause
    exit /b 1
)
python -c "import shapely, PIL" >nul 2>nul
if errorlevel 1 (
    echo 第一次运行，正在安装依赖库 shapely 和 pillow ...
    python -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple shapely pillow
)
python "%~dp0gerber2epro.py" %*
