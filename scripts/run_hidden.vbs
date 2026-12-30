' 后台无窗口运行指定批处理/命令
Set shell = CreateObject("WScript.Shell")
If WScript.Arguments.Count = 0 Then WScript.Quit 2
cmd = ""
For Each a In WScript.Arguments
  If Len(cmd) > 0 Then cmd = cmd & " "
  cmd = cmd & """" & a & """"
Next
shell.Run cmd, 0, False
