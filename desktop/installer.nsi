Unicode true
ManifestDPIAware true
RequestExecutionLevel user
SetCompressor /SOLID zlib

!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"
!include "WordFunc.nsh"

!define APP_NAME "校园消息检索"
!define APP_EXE "校园消息检索.exe"
!define APP_VERSION "0.3.0.0"
!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\CampusStudio"
!define WEBVIEW_KEY "Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

Name "${APP_NAME} Campus Studio"
OutFile "${SETUP_PATH}"
InstallDir "$LOCALAPPDATA\Programs\Campus Studio"
InstallDirRegKey HKCU "${UNINSTALL_KEY}" "InstallLocation"
VIProductVersion "${APP_VERSION}"
VIAddVersionKey /LANG=2052 "ProductName" "${APP_NAME} Campus Studio"
VIAddVersionKey /LANG=2052 "FileDescription" "${APP_NAME} Windows x64 安装程序"
VIAddVersionKey /LANG=2052 "FileVersion" "${APP_VERSION}"
VIAddVersionKey /LANG=2052 "ProductVersion" "${APP_VERSION}"
VIAddVersionKey /LANG=2052 "LegalCopyright" "Campus Studio"

!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP_EXE}"
!define MUI_FINISHPAGE_RUN_TEXT "启动校园消息检索"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

Function .onInit
    ${IfNot} ${IsNativeAMD64}
        MessageBox MB_OK|MB_ICONSTOP "此安装包需要 Windows 10 或 11 的 x64（Intel / AMD）版本。" /SD IDOK
        Abort
    ${EndIf}
    SetRegView 32
FunctionEnd

Function CheckWebView
    ReadRegStr $0 HKCU "${WEBVIEW_KEY}" "pv"
    ${If} $0 == ""
    ${OrIf} $0 == "0.0.0.0"
        ReadRegStr $0 HKLM "${WEBVIEW_KEY}" "pv"
    ${EndIf}
    ${VersionCompare} "$0" "86.0.616.0" $1
FunctionEnd

Section "${APP_NAME}" SEC_APP
    Call CheckWebView
    ${If} $1 == 2
        DetailPrint "正在安装 Microsoft Edge WebView2 运行时（需要联网）…"
        InitPluginsDir
        SetOutPath "$PLUGINSDIR"
        File "${WEBVIEW_BOOTSTRAPPER}"
        ExecWait '"$PLUGINSDIR\MicrosoftEdgeWebview2Setup.exe" /silent /install' $2
        Call CheckWebView
        ${If} $1 == 2
            MessageBox MB_OK|MB_ICONSTOP "WebView2 运行时安装未完成（返回码 $2）。请检查网络或联系设备管理员，然后重试。" /SD IDOK
            SetErrorLevel 1
            Abort
        ${EndIf}
    ${EndIf}

    SetOutPath "$INSTDIR"
    ClearErrors
    File /oname=${APP_EXE} "${APP_BINARY}"
    ${If} ${Errors}
        MessageBox MB_OK|MB_ICONSTOP "无法写入程序文件。若程序正在运行，请在右下角托盘选择退出程序，然后重试。" /SD IDOK
        SetErrorLevel 1
        Abort
    ${EndIf}
    SetOutPath "$INSTDIR\playwright-browsers"
    File /r "${BROWSER_STAGE}\*"

    SetOutPath "$INSTDIR\ThirdPartyNotices"
    File /r "${LICENSE_STAGE}\*"

    SetOutPath "$INSTDIR"
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    CreateDirectory "$SMPROGRAMS\Campus Studio"
    CreateShortcut "$SMPROGRAMS\Campus Studio\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}"
    CreateShortcut "$SMPROGRAMS\Campus Studio\卸载.lnk" "$INSTDIR\Uninstall.exe"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "${APP_NAME} (Campus Studio)"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${APP_VERSION}"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\${APP_EXE}"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
    SectionGetSize ${SEC_APP} $0
    WriteRegDWORD HKCU "${UNINSTALL_KEY}" "EstimatedSize" $0
SectionEnd

Section "Uninstall"
    SetRegView 32
    ClearErrors
    Delete "$INSTDIR\${APP_EXE}"
    ${If} ${Errors}
        MessageBox MB_OK|MB_ICONSTOP "请在右下角托盘退出校园消息检索，再运行卸载程序。" /SD IDOK
        SetErrorLevel 1
        Abort
    ${EndIf}
    RMDir /r "$INSTDIR\playwright-browsers"
    RMDir /r "$INSTDIR\ThirdPartyNotices"
    Delete "$SMPROGRAMS\Campus Studio\${APP_NAME}.lnk"
    Delete "$SMPROGRAMS\Campus Studio\卸载.lnk"
    RMDir "$SMPROGRAMS\Campus Studio"
    DeleteRegKey HKCU "${UNINSTALL_KEY}"
    Delete "$INSTDIR\Uninstall.exe"
    RMDir "$INSTDIR"
SectionEnd
