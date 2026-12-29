<p align="center"><img src="frontend/app.svg" width="96" alt="QuarkDrive"></p>

# 夸克 WebDAV 管理器

Windows x64 桌面工具。通过独立的浏览器窗口登录夸克网盘，启动本地 WebDAV 服务，按需映射为资源管理器中的盘符。支持托盘、开机启动、会话验证、日志和深浅色界面。非夸克官方客户端。

[下载最新安装包](https://github.com/djksza0721-ctrl/quarkdrive-webdav-gui/releases/latest) · [第三方组件许可](notices/)

## 安装与首次使用

1. 在 Windows 10/11 x64 上退出旧版托盘程序。运行 Release 中的 `QuarkDrive-WebDAV-1.0.2-x64-Setup.exe`，不需要预装 Python、pip 或 rclone。安装包未作代码签名，下载后可用 `Get-FileHash` 对照 `SHA256SUMS.txt`。
2. 如果要映射本地磁盘，建议勾选 WinFsp。未检测到驱动时会打开内置的官方 MSI 安装向导，驱动安装可能需要管理员权限。静默安装 `/S` 只复制 MSI。只用 WebDAV 地址时可以跳过驱动。
3. 打开管理器，点击“弹出登录并自动挂载”，在系统 Edge 或 Chrome 中自行完成登录。首次登录需联网。没有这两个浏览器时，可用默认浏览器打开本机界面并在账号页手动导入自己的 Cookie。
4. WebDAV 首次仅监听 `127.0.0.1:8080`，用户名 `admin`，密码按用户随机生成，可在账号页点击眼睛查看或修改。若开启局域网访问，请使用强密码。HTTP 不加密传输，仅在可信网络中使用。
5. 选择空闲盘符后点击“映射磁盘”。切换模式或盘符前先卸载。WinFsp 使用 rclone VFS 本地缓存，目标上限 4 GiB，使用中的文件可能超过此值。请等写入完成后再停止服务或切换账号。备选 WebClient 受 Windows 文件大小及认证设置限制。修复功能会更改系统 WebClient 配置并重启服务。
6. 关闭管理窗口后程序在托盘运行。双击图标重新打开，右键可停止挂载并退出。卸载可通过系统设置或安装目录中的 `Uninstall.exe` 完成。共享驱动及个人资料保留。

## 数据和运行方式

- 安装版数据位于 `%LOCALAPPDATA%\QuarkDriveWebDAV`，源码模式使用项目下的 `data`。两者不自动迁移账号。凭据文件 `vault.bin` 使用当前 Windows 用户的 DPAPI 加密。浏览器会话、缓存与日志位于独立文件中，请勿上传或共享数据目录。
- 本机管理端口默认为 `18680`。支持 `--port`、`--no-tray`、`--no-window` 和 `--silent-start`。自定义 `QUARK_GUI_DATA_DIR` 可隔离测试数据。
- 本机控制面板包含凭据查看功能。同一 Windows 用户下仅运行可信程序，避免将管理端口转发给其他设备。

## 开发与构建

使用 Python 3.14 x64、PowerShell 7 和 Unicode NSIS 3。仓库不保存本机可执行文件。可从本版本安装目录的 `_internal\bin` 取出 `quarkdrive-webdav.exe` 1.4.0 和 `rclone.exe` 1.76.1，放入项目 `bin`。将随附的 `winfsp-2.2.26323.msi` 放入 `build`。构建脚本会比较三者的 SHA-256。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe run.py
# 退出程序后构建，makensis.exe 应在 PATH 中或通过 -MakeNSIS 指定
.\packaging\build.ps1 -Work "$PWD\build" -OutputDir "$PWD\dist" -Python "$PWD\.venv\Scripts\python.exe"
.\.venv\Scripts\python.exe tests\smoke.py .\build\dist\QuarkDrive\QuarkDrive.exe
```

图标源文件为 `frontend/app.svg`。已提交多尺寸 ICO，需要重绘时先安装 Node.js 的 `@resvg/resvg-js`，再执行 `node packaging/icon.cjs preview.png`。

## 组件

[quarkdrive-webdav](https://github.com/chenqimiao/quarkdrive-webdav) · [rclone](https://github.com/rclone/rclone) · [WinFsp 2.2 及源代码](https://github.com/winfsp/winfsp/releases/tag/v2.2)。随附内核和 rclone 沿用原项目的二进制版本。Python 和相关依赖的许可文件在安装目录 `_internal\notices`，WinFsp 由独立的官方安装包提供。
