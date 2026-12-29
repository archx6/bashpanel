param([string]$Action, [string]$Port, [string]$PidFile)
$own = "$PidFile.main"
if ($Action -eq 'start') {
  $p = Start-Process -FilePath $env:DUMMY_PY -ArgumentList "`"$PSScriptRoot\service.py`"", $Port, "`"$PidFile`"" -WindowStyle Hidden -PassThru -RedirectStandardOutput "$PidFile.out" -RedirectStandardError "$PidFile.err"
  $p.Id | Set-Content $own
  "Started"
} else {
  Stop-Process -Id ([int](Get-Content $own))
  Remove-Item $own
  "Stop script ran"
}
