# Bambu LAN connection

A plugin for [Vela Slicer.NET](https://github.com/blivenwei/VELA-SLICER). Bambu Lab printers on your local network, read-only: find them, connect with the access code, see temperatures, progress and AMS. Uses Bambu Lab's own network plug-in, downloaded from Bambu Lab when needed.

The release packages of Vela Slicer.NET already include this plugin. Use this repository for a newer version, or to put the plugin back after removing it.

## Install

1. Download `bambu-lan-<version>.zip` from this repository's **Releases** (right-hand side of the page).
2. In Vela Slicer.NET open the **plugin manager**, click the gear button (**More**), choose **Install plugin from disk…** and pick the zip.

Or by hand, from the source:

1. Download this repository (**Code → Download ZIP**) and unpack it.
2. In Vela Slicer.NET open the **plugin manager**, click the gear button (**More**) and choose **Open plugin folder**.
3. Create a folder named `bambu-lan` there and copy everything from this repository into it, so that you get `…\plugins\bambu-lan\plugin.json`. If a `bambu-lan` folder is already there, delete it first.
4. Restart Vela Slicer.NET. The plugin shows up in the plugin manager switched off; turn it on there.

The plugin folder is normally `%APPDATA%\Vela Slicer.NET\plugins`; with a `data_dir` folder next to the program (portable use) it is `data_dir\plugins`.

## Notes

Parts of this plugin are ported from OrcaSlicer; it is licensed under the GNU AGPL v3.0 (`LICENSE.txt`). `bridge/bambu-bridge.exe` is built from `bridge/bambu_bridge.cpp` with `bridge/build-bambu-bridge.ps1` (MSVC). The certificates in `bridge/cert/` come from OrcaSlicer (see `SOURCE.md` there).

---

# Bambu 局域网连接

[Vela Slicer.NET](https://github.com/blivenwei/VELA-SLICER) 的插件。局域网里的拓竹打印机（只读）：扫描发现、用访问码连接、查看温度、进度和 AMS。使用拓竹自己的网络插件，需要时从拓竹下载。

Vela Slicer.NET 的安装包和绿色包已经带了这个插件。想换新版本、或者删掉后装回来时才需要这个仓库。

## 安装

1. 在本仓库页面右侧的 **Releases** 里下载 `bambu-lan-<版本>.zip`。
2. 在 Vela Slicer.NET 里打开**插件管理器**，点齿轮按钮（**更多**），选**从磁盘安装插件…**，选中这个 zip。

也可以从源码手动安装：

1. 下载这个仓库（**Code → Download ZIP**）并解压。
2. 在 Vela Slicer.NET 里打开**插件管理器**，点齿轮按钮（**更多**），选**打开插件文件夹**。
3. 在里面新建一个叫 `bambu-lan` 的文件夹，把仓库里的全部内容复制进去，复制后应是 `…\plugins\bambu-lan\plugin.json`。如果已经有 `bambu-lan` 文件夹，先删掉它。
4. 重启 Vela Slicer.NET。插件管理器里会出现这个插件，默认是关的，在那里打开即可。

插件文件夹一般是 `%APPDATA%\Vela Slicer.NET\plugins`；程序旁边有 `data_dir` 文件夹（绿色用法）时是 `data_dir\plugins`。

## 说明

本插件部分代码移植自 OrcaSlicer，按 GNU AGPL v3.0 授权（`LICENSE.txt`）。`bridge/bambu-bridge.exe` 由 `bridge/bambu_bridge.cpp` 用 `bridge/build-bambu-bridge.ps1`（MSVC）编译。`bridge/cert/` 里的证书来自 OrcaSlicer（见该目录的 `SOURCE.md`）。
