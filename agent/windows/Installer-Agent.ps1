<#
.SYNOPSIS
  Installe l'agent ParcInfo sur un poste Windows (à lancer en administrateur, ou par GPO de démarrage).
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File Installer-Agent.ps1 -Serveur https://parcinfo.entreprise.dz -Cle "xxxx" -Entite DR-EST
.EXAMPLE
  Installer-Agent.ps1 -Desinstaller
#>
param(
    [string]$Serveur,
    [string]$Cle,
    [string]$Entite = '',
    [int]$IntervalleMinutes = 5,
    [switch]$Desinstaller,
    [switch]$Forcer   # réenregistre même si l'agent est déjà installé
)
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$NomTache = 'ParcInfo Agent'
$Programme = Join-Path $env:ProgramFiles 'ParcInfo'
$Donnees = Join-Path $env:ProgramData 'ParcInfo'
$Config = Join-Path $Donnees 'agent.json'

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'À lancer en tant qu''administrateur.' }

if ($Desinstaller) {
    Unregister-ScheduledTask -TaskName $NomTache -Confirm:$false -ErrorAction SilentlyContinue
    Remove-Item $Programme, $Donnees -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host 'Agent ParcInfo désinstallé (pensez à révoquer le poste dans ParcInfo).'
    exit 0
}

if ((Test-Path $Config) -and -not $Forcer) {
    Write-Host 'Agent déjà enregistré : mise à jour du programme uniquement (utiliser -Forcer pour réenregistrer).'
} else {
    if (-not $Serveur -or -not $Cle) { throw 'Paramètres -Serveur et -Cle obligatoires pour le premier enregistrement.' }
    if (-not $Serveur.StartsWith('https://') -and -not $Serveur.StartsWith('http://localhost')) {
        throw 'Le serveur doit être en HTTPS : le jeton de l''agent ne doit pas circuler en clair.'
    }
}

# 0. Autorité de certification du serveur (certificat interne), si fournie avec l'agent
$ca = Join-Path $PSScriptRoot 'parcmaster-ca.crt'
if (Test-Path $ca) {
    Import-Certificate -FilePath $ca -CertStoreLocation Cert:\LocalMachine\Root | Out-Null
    Write-Host 'Certificat de l''autorité ParcMaster importé (racines de confiance de l''ordinateur).'
}

# 1. Programme
New-Item -ItemType Directory -Force -Path $Programme, $Donnees | Out-Null
Copy-Item (Join-Path $PSScriptRoot 'ParcInfoAgent.ps1') $Programme -Force

# 2. Dossier de données réservé à SYSTEM et aux administrateurs (il contient le jeton)
$acl = New-Object System.Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true, $false)
foreach ($sid in 'S-1-5-18', 'S-1-5-32-544') {
    $compte = (New-Object System.Security.Principal.SecurityIdentifier $sid)
    $acl.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($compte, 'FullControl',
        'ContainerInherit,ObjectInherit', 'None', 'Allow')))
}
Set-Acl -Path $Donnees -AclObject $acl

# 3. Enregistrement auprès du serveur
if (-not (Test-Path $Config) -or $Forcer) {
    $os = Get-CimInstance Win32_OperatingSystem
    $corps = @{ cle_enrolement = $Cle; hostname = $env:COMPUTERNAME; os = 'WINDOWS'; entite = $Entite
                os_version = "$($os.Caption) $($os.Version)"; version_agent = '1.0.0'
                numero_serie = [string](Get-CimInstance Win32_BIOS).SerialNumber } | ConvertTo-Json
    $r = Invoke-RestMethod -Uri ($Serveur.TrimEnd('/') + '/api/postes/enregistrer/') -Method POST -UseBasicParsing `
        -Body ([Text.Encoding]::UTF8.GetBytes($corps)) -ContentType 'application/json; charset=utf-8'
    @{ serveur = $Serveur.TrimEnd('/'); jeton = $r.jeton; identifiant = $r.identifiant } |
        ConvertTo-Json | Set-Content -Path $Config -Encoding UTF8
    Remove-Item (Join-Path $Donnees 'etat.json') -Force -ErrorAction SilentlyContinue
    Write-Host "Poste enregistré (statut : $($r.statut))."
    if ($r.statut -ne 'ACTIF') { Write-Host 'Il doit être approuvé dans ParcInfo : Administration › Postes supervisés.' }
}

# 4. Tâche planifiée : au démarrage puis toutes les N minutes, en SYSTEM, sans chevauchement
$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" `
    -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Programme\ParcInfoAgent.ps1`""
$declencheurs = @(
    (New-ScheduledTaskTrigger -AtStartup),
    (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes $IntervalleMinutes))
)
$reglages = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 3)
$principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName $NomTache -Action $action -Trigger $declencheurs -Settings $reglages `
    -Principal $principal -Description 'Supervision et administration à distance ParcInfo' -Force | Out-Null
Start-ScheduledTask -TaskName $NomTache
Write-Host "Agent installé : tâche planifiée « $NomTache » toutes les $IntervalleMinutes minutes."
