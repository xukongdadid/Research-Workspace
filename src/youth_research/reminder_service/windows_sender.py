from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from youth_research.reminder_service.service import NotificationMessage

# Content is passed as JSON on stdin, never interpolated into PowerShell code.
SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
    [Console]::InputEncoding = [Text.Encoding]::UTF8
    $payload = [Console]::In.ReadToEnd() | ConvertFrom-Json
    $appId = 'YouthResearch.Workbench'
    $key = 'HKCU:\Software\Classes\AppUserModelId\' + $appId
    New-Item -Path $key -Force | Out-Null
    New-ItemProperty -Path $key -Name DisplayName -Value '科研工作站' -PropertyType String -Force | Out-Null
    $shortcutPath = Join-Path ([Environment]::GetFolderPath('Programs')) '科研工作站提醒.lnk'
    if (-not (Test-Path -LiteralPath $shortcutPath)) {
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut($shortcutPath)
        $shortcut.TargetPath = [string]$payload.executable
        $shortcut.Arguments = [string]$payload.arguments
        $shortcut.WorkingDirectory = [string]$payload.directory
        $shortcut.Description = '科研工作站'
        $shortcut.Save()
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
[ComImport, Guid("00021401-0000-0000-C000-000000000046")]
class YouthShellLink { }
[StructLayout(LayoutKind.Sequential)]
struct YouthPropertyKey { public Guid format; public uint id; }
[StructLayout(LayoutKind.Explicit)]
struct YouthPropVariant { [FieldOffset(0)] public ushort type; [FieldOffset(8)] public IntPtr value; }
[ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface YouthPropertyStore {
  void GetCount(out uint count);
  void GetAt(uint index, out YouthPropertyKey key);
  void GetValue(ref YouthPropertyKey key, out YouthPropVariant value);
  void SetValue(ref YouthPropertyKey key, ref YouthPropVariant value);
  void Commit();
}
public static class YouthShortcut {
  public static void Register(string path, string appId) {
    object link = new YouthShellLink();
    var file = (IPersistFile)link;
    file.Load(path, 2);
    var store = (YouthPropertyStore)link;
    var key = new YouthPropertyKey { format = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), id = 5 };
    var value = new YouthPropVariant { type = 31, value = Marshal.StringToCoTaskMemUni(appId) };
    try { store.SetValue(ref key, ref value); store.Commit(); file.Save(path, true); }
    finally { Marshal.FreeCoTaskMem(value.value); Marshal.FinalReleaseComObject(link); }
  }
}
'@
        [YouthShortcut]::Register($shortcutPath, $appId)
    }
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    [Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    [Windows.UI.Notifications.ToastNotifier, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    [Windows.UI.Notifications.NotificationSetting, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
    $notifier = [Windows.UI.Notifications.ToastNotifier][Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId)
    $notificationSetting = $null
    try { $notificationSetting = $notifier.get_Setting() }
    catch {
        # Windows can lack a notification setting until an app's first toast.
        if ($_.Exception.InnerException.HResult -ne -2147023728) { throw }
    }
    if ($null -ne $notificationSetting -and $notificationSetting.ToString() -ne 'Enabled') {
        throw ('Windows notifications unavailable: ' + $notificationSetting.ToString())
    }
    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
    $xml.LoadXml('<toast><visual><binding template="ToastGeneric"><text/><text/></binding></visual></toast>')
    $nodes = $xml.GetElementsByTagName('text')
    $nodes.Item(0).AppendChild($xml.CreateTextNode([string]$payload.title)) | Out-Null
    $nodes.Item(1).AppendChild($xml.CreateTextNode([string]$payload.body)) | Out-Null
    $toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
    $toast.Tag = [string]$payload.tag
    $toast.Group = 'YouthResearch'
    $notifier.Show($toast)
    [Console]::Out.Write('accepted')
    exit 0
} catch {
    [Console]::Error.Write($_.Exception.Message + ' ' + $_.ScriptStackTrace)
    exit 1
}
"""


class WindowsNotificationSender:
    """Submit a real local Windows toast; acceptance does not imply it was read."""
    def send(self, message: NotificationMessage) -> None:
        if os.name != "nt":
            raise RuntimeError("Windows 通知仅在 Windows 上可用")
        import hashlib
        import sys
        python = Path(sys.executable)
        if python.name.lower() == 'python.exe' and python.with_name('pythonw.exe').exists():
            python = python.with_name('pythonw.exe')
        payload = dict(title=message.title, body=message.body,
                       tag=hashlib.sha256(message.notification_key.encode()).hexdigest()[:16],
                       executable=str(python), directory=str(Path(__file__).resolve().parents[3]),
                       arguments='' if getattr(sys, 'frozen', False) else '-m youth_research')
        executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run(
            [str(executable), "-NoProfile", "-NonInteractive", "-EncodedCommand",
             base64.b64encode(SCRIPT.encode("utf-16-le")).decode("ascii")],
            input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode or result.stdout.strip() != b"accepted":
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(detail or "Windows 未接受通知")

    def send_error(self, title: str, body: str) -> None:
        from youth_research.reminder_service.service import NotificationMessage
        self.send(NotificationMessage(title, body, "service-error"))
