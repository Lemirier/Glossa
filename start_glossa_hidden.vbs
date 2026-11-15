Option Explicit

Dim shell, fso, project, pyw, launcher, command

Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

project = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = project & "\.venv\Scripts\pythonw.exe"
launcher = project & "\glossa_launcher.py"

If Not fso.FileExists(pyw) Then
    pyw = "pythonw.exe"
End If

shell.CurrentDirectory = project
command = """" & pyw & """ """ & launcher & """"
shell.Run command, 0, False
