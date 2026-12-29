Unicode true
!include "MUI2.nsh"
!include "x64.nsh"
!define MUI_ICON "..\frontend\app.ico"
!define MUI_UNICON "..\frontend\app.ico"
!define REGPATH "Software\Microsoft\Windows\CurrentVersion\Uninstall\QuarkDriveWebDAV"
Name "夸克 WebDAV 管理器"
OutFile "${OUTPUT}\QuarkDrive-WebDAV-1.0.1-x64-Setup.exe"
InstallDir "$LOCALAPPDATA\Programs\QuarkDriveWebDAV"
InstallDirRegKey HKCU "${REGPATH}" "InstallLocation"
RequestExecutionLevel user
SetCompressor /SOLID lzma
VIProductVersion "1.0.1.0"
VIAddVersionKey "ProductName" "QuarkDrive WebDAV"
VIAddVersionKey "FileDescription" "夸克 WebDAV 管理器安装程序"
VIAddVersionKey "FileVersion" "1.0.1"
VIAddVersionKey "LegalCopyright" "djksza0721-ctrl"
!define MUI_WELCOMEPAGE_TITLE "安装夸克 WebDAV 管理器"
!define MUI_WELCOMEPAGE_TEXT "随附 Python 运行时、WebDAV 内核、rclone 与 WinFsp 离线安装包。$\r$\n$\r$\n登录窗口使用系统 Edge 或 Chrome。升级前请先退出托盘程序。"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\QuarkDrive.exe"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "仅支持 Windows 64 位系统。"
    Abort
  ${EndIf}
FunctionEnd

Section "桌面管理器与运行环境" Main
  SectionIn RO
  SetShellVarContext current
  SetRegView 64
  SetOutPath "$INSTDIR"
  File /r "${WORK}\dist\QuarkDrive\*"
  File "${WORK}\winfsp-2.2.26323.msi"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  ClearErrors
  CreateShortcut "$SMPROGRAMS\夸克 WebDAV 管理器.lnk" "$INSTDIR\QuarkDrive.exe"
  WriteRegStr HKCU "${REGPATH}" "DisplayName" "夸克 WebDAV 管理器"
  WriteRegStr HKCU "${REGPATH}" "DisplayVersion" "1.0.1"
  WriteRegStr HKCU "${REGPATH}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${REGPATH}" "DisplayIcon" "$INSTDIR\QuarkDrive.exe"
  WriteRegStr HKCU "${REGPATH}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${REGPATH}" "NoModify" 1
  WriteRegDWORD HKCU "${REGPATH}" "NoRepair" 1
  IfErrors 0 +2
    MessageBox MB_ICONINFORMATION "当前用户的快捷方式或系统卸载项未能完整写入，可从安装目录运行 QuarkDrive.exe 或 Uninstall.exe。" /SD IDOK
SectionEnd
Section "桌面快捷方式" Desktop
  ClearErrors
  CreateShortcut "$DESKTOP\夸克 WebDAV 管理器.lnk" "$INSTDIR\QuarkDrive.exe"
  IfErrors 0 +2
    MessageBox MB_ICONINFORMATION "无法写入桌面，请从安装目录打开 QuarkDrive.exe。" /SD IDOK
SectionEnd
Section "安装 WinFsp 驱动（如缺少）" Driver
  IfSilent done
  IfFileExists "$PROGRAMFILES32\WinFsp\bin\winfsp-x64.dll" done
  IfFileExists "$PROGRAMFILES64\WinFsp\bin\winfsp-x64.dll" done
  ExecWait '"$SYSDIR\msiexec.exe" /i "$INSTDIR\winfsp-2.2.26323.msi" /norestart' $0
  StrCmp $0 0 done
  StrCmp $0 3010 reboot
  MessageBox MB_ICONINFORMATION "WinFsp 未安装。可稍后在安装目录运行 WinFsp 安装包，或使用 WebClient。"
  Goto done
  reboot:
  SetRebootFlag true
  done:
SectionEnd
!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${Main} "安装当前用户使用的主程序。个人配置单独保存，卸载时保留。"
  !insertmacro MUI_DESCRIPTION_TEXT ${Desktop} "在当前用户桌面添加快捷方式。"
  !insertmacro MUI_DESCRIPTION_TEXT ${Driver} "使用 rclone 流式映射需要 WinFsp。未检测到时打开官方安装向导，可能需要管理员权限。"
!insertmacro MUI_FUNCTION_DESCRIPTION_END
Section "Uninstall"
  SetShellVarContext current
  SetRegView 64
  ReadRegStr $0 HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "QuarkDriveWebDAVGUI"
  StrCmp $0 '"$INSTDIR\QuarkDrive.exe" --silent-start' 0 +2
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "QuarkDriveWebDAVGUI"
  DeleteRegKey HKCU "${REGPATH}"
  Delete "$SMPROGRAMS\夸克 WebDAV 管理器.lnk"
  Delete "$DESKTOP\夸克 WebDAV 管理器.lnk"
  !include "${WORK}\uninstall.nsh"
  Delete "$INSTDIR\winfsp-2.2.26323.msi"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
