<#
Puente entre OBS y Realtime Streamer Helper. Lo lanza streamer_helper_obs.lua (oculto, sin consola).

  -Accion servidor  Arranca el servidor si no responde (al abrir OBS).
  -Accion iniciar   Arranca el servidor si hace falta e inicia la sesion del piloto (al empezar el directo).
  -Accion detener   Cierra la sesion y exporta JSON/CSV (al terminar el directo). El servidor sigue vivo.

Registro en logs\obs_hook.log; la salida del servidor en logs\servidor.log.
#>
param(
    [ValidateSet('servidor', 'iniciar', 'detener')]
    [string]$Accion = 'iniciar',
    [ValidatePattern('^[ABab]$')]
    [string]$Condicion = 'B',
    [string]$Url = 'http://127.0.0.1:8000',
    [int]$EsperaMaxSegundos = 120
)

$ErrorActionPreference = 'Stop'
$raiz = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$carpetaLogs = Join-Path $raiz 'logs'
New-Item -ItemType Directory -Force -Path $carpetaLogs | Out-Null
$logHook = Join-Path $carpetaLogs 'obs_hook.log'

function Write-Registro([string]$mensaje) {
    $linea = '[{0}] [{1}] {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Accion, $mensaje
    Add-Content -Path $logHook -Value $linea -Encoding utf8
}

function Test-Servidor {
    try {
        Invoke-RestMethod -Uri "$Url/api/health" -TimeoutSec 3 | Out-Null
        return $true
    } catch {
        return $false
    }
}

# Invoke-RestMethod de PowerShell 5.1 lee el JSON como Latin-1 y rompe las tildes; se decodifica en UTF-8.
function Invoke-Api([string]$ruta, [string]$cuerpo = $null, [int]$espera = 60) {
    $args_ = @{ Uri = "$Url$ruta"; Method = 'Post'; TimeoutSec = $espera; UseBasicParsing = $true }
    if ($cuerpo) { $args_.ContentType = 'application/json'; $args_.Body = [Text.Encoding]::UTF8.GetBytes($cuerpo) }
    $resp = Invoke-WebRequest @args_
    return [Text.Encoding]::UTF8.GetString($resp.RawContentStream.ToArray()) | ConvertFrom-Json
}

function Start-Servidor {
    if (Test-Servidor) { return $true }
    $python = Join-Path $raiz '.venv\Scripts\python.exe'
    if (-not (Test-Path $python)) {
        Write-Registro "No existe $python. Ejecuta iniciar.bat una vez para crear el entorno."
        return $false
    }
    Write-Registro 'Servidor apagado: arrancandolo en segundo plano.'
    $env:PYTHONIOENCODING = 'utf-8'
    $env:PYTHONUTF8 = '1'
    Start-Process -FilePath $python -ArgumentList 'run.py' -WorkingDirectory $raiz -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $carpetaLogs 'servidor.log') `
        -RedirectStandardError (Join-Path $carpetaLogs 'servidor_err.log') | Out-Null
    $limite = (Get-Date).AddSeconds($EsperaMaxSegundos)
    while ((Get-Date) -lt $limite) {
        Start-Sleep -Seconds 1
        if (Test-Servidor) {
            Write-Registro 'Servidor listo.'
            return $true
        }
    }
    Write-Registro "El servidor no respondio en $EsperaMaxSegundos s. Revisa logs\servidor_err.log."
    return $false
}

# Un solo hook a la vez: si el directo se corta mientras el inicio sigue esperando, el detener va despues.
$mutex = New-Object System.Threading.Mutex($false, 'Local\RealtimeStreamerHelperObsHook')
try {
    try { [void]$mutex.WaitOne([TimeSpan]::FromSeconds($EsperaMaxSegundos + 30)) } catch [System.Threading.AbandonedMutexException] { }

    switch ($Accion) {
        'servidor' {
            [void](Start-Servidor)
        }
        'iniciar' {
            if (Start-Servidor) {
                $cuerpo = @{ condicion = $Condicion.ToUpper() } | ConvertTo-Json -Compress
                $r = Invoke-Api '/api/stream/session/start' $cuerpo 60
                Write-Registro ("Sesion {0} (condicion {1}): {2}" -f $r.session_id, $r.condicion, $r.message)
            }
        }
        'detener' {
            if (Test-Servidor) {
                $r = Invoke-Api '/api/stream/session/stop' $null 120
                Write-Registro ("Cierre: {0}" -f ($r | ConvertTo-Json -Compress -Depth 3))
            } else {
                Write-Registro 'El servidor no responde; no hay sesion que cerrar.'
            }
        }
    }
} catch {
    Write-Registro "Error: $($_.Exception.Message)"
} finally {
    try { $mutex.ReleaseMutex() } catch { }
    $mutex.Dispose()
}
