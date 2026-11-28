@echo off
rem Builds dist\MHURSkinSwapper\ on Windows (needs Python 3.12 and the .NET 10 SDK)
python -m pip install -r requirements.txt pyinstaller || exit /b 1
pyinstaller --noconfirm --windowed --name MHURSkinSwapper --icon assets\icon.ico ^
  --add-data "assets;assets" ^
  --add-data "mhur_swapper\blender_fbx.py;mhur_swapper" ^
  --add-data "mhur_swapper\ue_cook\ue_import.py;mhur_swapper\ue_cook" ^
  --collect-submodules scipy.spatial ^
  run_app.py || exit /b 1
dotnet publish exporter -c Release -r win-x64 --self-contained -p:PublishSingleFile=true -o dist\MHURSkinSwapper\tools\MhurExport || exit /b 1
xcopy /E /I /Y data dist\MHURSkinSwapper\data
copy README.md dist\MHURSkinSwapper\
echo Done: dist\MHURSkinSwapper\MHURSkinSwapper.exe
