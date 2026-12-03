@echo off
setlocal
echo Dang khoi dong lai Apple Mobile Device Service...
powershell.exe -NoProfile -Command "$cmd = { try { $ErrorActionPreference = 'Stop'; $svc = Get-Service -Name 'Apple Mobile Device Service'; Restart-Service -InputObject $svc; $svc.WaitForStatus('Running', [TimeSpan]::FromSeconds(20)); exit 0 } catch { Write-Host $_.Exception.Message; Read-Host 'Nhan Enter de dong'; exit 1 } }; try { $argsText = '-NoProfile -EncodedCommand ' + [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($cmd.ToString())); $p = Start-Process powershell.exe -ArgumentList $argsText -Verb RunAs -Wait -PassThru -ErrorAction Stop; exit $p.ExitCode } catch { Write-Host $_.Exception.Message; exit 1 }"
if errorlevel 1 (
    echo Chua khoi dong lai duoc dich vu Apple.
    pause
    exit /b 1
)
echo Dich vu Apple da chay lai.
timeout /t 3 /nobreak >nul
