' Run a scheduler .bat without showing a console window.
' Task Scheduler calls: wscript.exe //B //Nologo run_hidden.vbs "<path>\run_xxx.bat"
' Waits until the .bat finishes and passes its exit code back, so Task Scheduler's
' "Last Run Result" still shows failures. Logs are written by the .bat as before.
If WScript.Arguments.Count < 1 Then WScript.Quit 2
WScript.Quit CreateObject("WScript.Shell").Run("cmd /c """"" & WScript.Arguments(0) & """""", 0, True)
