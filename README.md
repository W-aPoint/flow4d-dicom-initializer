# 4D Flow DICOM 初始化工具 · 4D Flow DICOM Initializer

[English](README.en.md)

把 Philips Classic 4D Flow MRI 的 DICOM 图像按幅度 M 和速度方向 AP、FH、RL 分组，生成可供后续处理的初始化副本。

## Windows 桌面版

1. 从 [GitHub Releases](https://github.com/W-aPoint/flow4d-dicom-initializer/releases/latest) 下载 Windows x64 ZIP 并解压。请把两个 EXE 保留在同一个文件夹。
2. 双击 `Flow4D-DICOM-Initializer.exe`。选择原病例目录或其中的 `DICOM` 子目录。
3. 点击 **只读预览** 核对四组数据。点击 **创建初始化副本** 后，默认在原病例旁生成 `原病例名_Initialize`。如需指定其他位置，可填写输出父目录。可勾选批量模式来扫描源目录的下一级病例。

输出目录中仅有 `4D_Qflow_M`、`4D_Qflow_AP`、`4D_Qflow_FH`、`4D_Qflow_RL`。各组按切片和心动时相排序，每组从 `PC00001.dcm` 编号。源文件保留，每张副本用 SHA-256 校验。目标目录已存在时停止。这个版本检查 25 个心动时相，适用于 Philips Classic MR。

## 命令行

```powershell
.\Flow4D-DICOM-Sorter.exe --source 'G:\ExampleCase'
.\Flow4D-DICOM-Sorter.exe --source 'G:\ExampleCase' --copy
.\Flow4D-DICOM-Sorter.exe --source 'G:\' --batch --case ExampleCase --copy
.\Flow4D-DICOM-Sorter.exe --help
```

`--select-series AXIS=UID` 可在单病例存在同方向多套序列时指定所需的序列。`--report-directory` 可把明细报告另存到病例目录之外。报告和预览可能含病例路径与 DICOM UID，请保存在本地。中断时可能留下部分新副本，确认后可选择一个新的输出父目录重新运行。

## 源码、测试和构建

源码要求 Python 3.10+ 和 pydicom 3.x。Windows 打包需带 Tkinter 的 Python。

```powershell
python -m pip install -r requirements-build.txt
python -B -m unittest discover -v
python -B desktop.py
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
```

两个 EXE 构建到 `dist`。也可用 `python -B sort_flow4d.py --help` 直接运行脚本。
