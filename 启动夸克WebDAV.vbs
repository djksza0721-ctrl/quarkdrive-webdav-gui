Set WshShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
WshShell.CurrentDirectory = scriptDir

pyw = "pythonw.exe"
If Not fso.FileExists(pyw) Then
  pyw = "pythonw.exe"
End If

WshShell.Run """" & pyw & """ """ & scriptDir & "\run.py""", 0, False
