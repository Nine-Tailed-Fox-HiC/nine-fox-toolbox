$ErrorActionPreference='Continue'
$log='A:\工作区\photoshop\logs\register-task.log'
function L($m){ "$(Get-Date -Format 'HH:mm:ss') $m" | Add-Content $log }
L '---- register v2 ----'
try {
  Import-Module ScheduledTasks -ErrorAction Stop
  $act = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument '/c "A:\工作区\photoshop\tools\restart-agent.cmd"'
  $prn = New-ScheduledTaskPrincipal -UserId $env:USERNAME -RunLevel Highest -LogonType Interactive
  $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
  Register-ScheduledTask -TaskName 'YG-PSAgent' -Action $act -Principal $prn -Settings $set -Force | Out-Null
  L 'register OK'
} catch { L "register ERR: $($_.Exception.Message)" }
$t = Get-ScheduledTask -TaskName 'YG-PSAgent' -ErrorAction SilentlyContinue
if ($t) { L ("task: " + $t.TaskName + " state=" + $t.State + " runlevel=" + $t.Principal.RunLevel) } else { L 'task 不存在' }
L '---- done ----'