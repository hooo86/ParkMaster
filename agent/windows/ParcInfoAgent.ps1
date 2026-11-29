<#
  Agent ParcInfo pour Windows (PowerShell 5.1+, aucune dépendance).
  Exécuté par une tâche planifiée en tant que SYSTEM toutes les N minutes (voir Installer-Agent.ps1) :
    - envoie les mesures (CPU, RAM, disques, services surveillés) et, une fois par jour, l'inventaire ;
    - exécute les tâches reçues (installation, désinstallation, script, redémarrage, message) ;
    - renvoie le résultat de chaque tâche.
  Configuration : C:\ProgramData\ParcInfo\agent.json (accès réservé à SYSTEM et aux administrateurs).
#>
$ErrorActionPreference = 'Stop'
$VERSION = '1.2.0'
$Dossier = Join-Path $env:ProgramData 'ParcInfo'
$FichierConfig = Join-Path $Dossier 'agent.json'
$FichierEtat = Join-Path $Dossier 'etat.json'
$FichierLog = Join-Path $Dossier 'agent.log'
$Temp = Join-Path $Dossier 'temp'

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Write-Journal([string]$Texte) {
    if ((Test-Path $FichierLog) -and (Get-Item $FichierLog).Length -gt 1MB) {
        Move-Item $FichierLog "$FichierLog.1" -Force
    }
    Add-Content -Path $FichierLog -Value ("{0:yyyy-MM-dd HH:mm:ss}  {1}" -f (Get-Date), $Texte) -Encoding UTF8
}

function Read-Json([string]$Chemin) {
    if (Test-Path $Chemin) { return Get-Content $Chemin -Raw -Encoding UTF8 | ConvertFrom-Json }
    return $null
}

function Save-Json($Objet, [string]$Chemin) {
    $Objet | ConvertTo-Json -Depth 6 | Set-Content -Path $Chemin -Encoding UTF8
}

function Invoke-Api([string]$Methode, [string]$Chemin, $Corps) {
    $params = @{ Uri = ($Config.serveur.TrimEnd('/') + $Chemin); Method = $Methode; UseBasicParsing = $true
                 Headers = @{ Authorization = "Agent $($Config.jeton)" }; TimeoutSec = 120 }
    if ($null -ne $Corps) {
        $params.Body = [Text.Encoding]::UTF8.GetBytes(($Corps | ConvertTo-Json -Depth 8 -Compress))
        $params.ContentType = 'application/json; charset=utf-8'
    }
    return Invoke-RestMethod @params
}

# --------------------------------------------------------------------------- mesures
function Get-Mesures($Services) {
    $os = Get-CimInstance Win32_OperatingSystem
    $cpu = (Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'").PercentProcessorTime
    $ram = [math]::Round(100 * (1 - $os.FreePhysicalMemory / $os.TotalVisibleMemorySize), 1)
    $disques = @(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Where-Object { $_.Size -gt 0 } | ForEach-Object {
        @{ volume = $_.DeviceID; total_go = [math]::Round($_.Size / 1GB, 1); libre_go = [math]::Round($_.FreeSpace / 1GB, 1)
           pct = [math]::Round(100 * (1 - $_.FreeSpace / $_.Size), 1) } })
    $etatServices = @{}
    foreach ($nom in @($Services)) {
        if (-not $nom) { continue }
        $s = Get-Service -Name $nom -ErrorAction SilentlyContinue
        $etatServices[$nom] = if ($s) { [string]$s.Status } else { 'Absent' }
    }
    return @{ cpu = $cpu; ram = $ram; disques = $disques; services = $etatServices }
}

function Get-Disques {
    # Disques internes avec leur type (SSD, NVMe, HDD) ; les disques USB / cartes mémoire sont ignorés
    try {
        return @(Get-PhysicalDisk -ErrorAction Stop | Where-Object { $_.BusType -notin @('USB', 'SD', 'MMC', 'File Backed Virtual') } |
            Sort-Object DeviceId | ForEach-Object {
                $type = if ([string]$_.BusType -eq 'NVMe') { 'NVMe' } elseif ([string]$_.MediaType -eq 'SSD') { 'SSD' }
                        elseif ([string]$_.MediaType -eq 'HDD') { 'HDD' } elseif ($_.FriendlyName -match 'SSD|NVMe') { 'SSD' } else { '' }
                @{ modele = [string]$_.FriendlyName; taille_go = [math]::Round($_.Size / 1GB); type = $type } })
    } catch {
        return @(Get-CimInstance Win32_DiskDrive | Where-Object { $_.InterfaceType -ne 'USB' -and $_.MediaType -notmatch 'Removable' } |
            ForEach-Object { @{ modele = $_.Model; taille_go = [math]::Round($_.Size / 1GB); type = $(if ($_.Model -match 'NVMe') { 'NVMe' } elseif ($_.Model -match 'SSD') { 'SSD' } else { '' }) } })
    }
}

function Get-Inventaire {
    $cs = Get-CimInstance Win32_ComputerSystem
    $bios = Get-CimInstance Win32_BIOS
    $os = Get-CimInstance Win32_OperatingSystem
    $cles = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
            'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
    $logiciels = @(Get-ItemProperty $cles -ErrorAction SilentlyContinue | Where-Object {
            $_.DisplayName -and $_.SystemComponent -ne 1 -and -not $_.ParentKeyName -and
            $_.ReleaseType -notin @('Update', 'Hotfix', 'Security Update') } |
        Sort-Object DisplayName, DisplayVersion -Unique | ForEach-Object {
            @{ nom = [string]$_.DisplayName; version = [string]$_.DisplayVersion; editeur = [string]$_.Publisher } })
    return @{
        fabricant = $cs.Manufacturer; modele = $cs.Model; numero_serie = $bios.SerialNumber
        bios = $bios.SMBIOSBIOSVersion; domaine = $cs.Domain
        processeur = (@(Get-CimInstance Win32_Processor)[0].Name).Trim()
        ram_go = [math]::Round($cs.TotalPhysicalMemory / 1GB)
        os = "$($os.Caption) $($os.Version)"; architecture = $os.OSArchitecture
        disques = @(Get-Disques)
        reseau = @(Get-CimInstance Win32_NetworkAdapterConfiguration -Filter 'IPEnabled=True' | ForEach-Object {
                @{ carte = $_.Description; mac = $_.MACAddress; ip = (@($_.IPAddress) -join ', ') } })
        logiciels = $logiciels
    }
}

function Get-Rapport([bool]$AvecInventaire) {
    $os = Get-CimInstance Win32_OperatingSystem
    $cs = Get-CimInstance Win32_ComputerSystem
    $r = @{ version_agent = $VERSION; os_version = "$($os.Caption) $($os.Version)"
            utilisateur_connecte = [string]$cs.UserName; demarrage = $os.LastBootUpTime.ToString('o')
            mesures = Get-Mesures $Etat.services_surveilles; acces_distant = Get-EtatAcces }
    if ($AvecInventaire) { $r.inventaire = Get-Inventaire }
    return $r
}

# --------------------------------------------------------------------------- accès distant
# Assistance à distance « proposée » (msra /offerRA) : le technicien autorisé se connecte à la session ouverte,
# l'utilisateur doit accepter à chaque fois. Bureau à distance (RDP, avec NLA) : seulement si demandé pour ce poste.
$CleRA = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services'
$CleTS = 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server'

function Get-Valeur([string]$Cle, [string]$Nom) {
    try { return (Get-ItemProperty -Path $Cle -Name $Nom -ErrorAction Stop).$Nom } catch { return $null }
}

function Test-RdpDisponible {
    # Les éditions Famille de Windows n'ont pas de serveur Bureau à distance
    return -not ((Get-CimInstance Win32_OperatingSystem).Caption -match 'Home|Famille')
}

function Get-EtatAcces {
    return @{ assistance = ((Get-Valeur $CleRA 'fAllowUnsolicited') -eq 1)
              rdp = ((Get-Valeur $CleTS 'fDenyTSConnections') -eq 0)
              rdp_disponible = (Test-RdpDisponible); erreur = [string]$Etat.erreur_acces }
}

function Get-AdminsDuDomaine {
    # « Admins du domaine » (RID 512) résolu par SID : indépendant de la langue et du nom NetBIOS du domaine
    if (-not (Get-CimInstance Win32_ComputerSystem).PartOfDomain) { return $null }
    $compte = New-Object Security.Principal.NTAccount("$env:COMPUTERNAME`$")
    $domaine = $compte.Translate([Security.Principal.SecurityIdentifier]).AccountDomainSid
    $sid = New-Object Security.Principal.SecurityIdentifier("$($domaine.Value)-512")
    return $sid.Translate([Security.Principal.NTAccount]).Value
}

function Set-Regles([string]$Prefixe, [bool]$Actif) {
    $regles = @(Get-NetFirewallRule -Name "$Prefixe*" -ErrorAction SilentlyContinue)
    if ($Actif) { $regles | Where-Object { $_.Enabled -ne 'True' } | Enable-NetFirewallRule }
    else { $regles | Where-Object { $_.Enabled -eq 'True' } | Disable-NetFirewallRule }
}

function Set-AccesDistant($Souhait) {
    if (-not $Souhait) { return }
    $erreurs = @()
    # Assistance à distance
    try {
        $actuel = (Get-Valeur $CleRA 'fAllowUnsolicited') -eq 1
        if ($Souhait.assistance) {
            $groupes = @(@(Get-AdminsDuDomaine) + @($Souhait.groupes) | Where-Object { $_ } | Select-Object -Unique)
            if (-not (Test-Path "$CleRA\RAUnsolicit")) { New-Item -Path "$CleRA\RAUnsolicit" -Force | Out-Null }
            $existants = (Get-Item "$CleRA\RAUnsolicit").Property
            foreach ($v in $existants) { if ($groupes -notcontains $v) { Remove-ItemProperty "$CleRA\RAUnsolicit" -Name $v } }
            foreach ($g in $groupes) {
                if ($existants -notcontains $g) { New-ItemProperty "$CleRA\RAUnsolicit" -Name $g -Value $g -PropertyType String -Force | Out-Null }
            }
            if (-not $actuel) {
                Set-ItemProperty $CleRA -Name fAllowUnsolicited -Value 1 -Type DWord
                Set-ItemProperty $CleRA -Name fAllowUnsolicitedFullControl -Value 1 -Type DWord
                Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Remote Assistance' -Name fAllowFullControl -Value 1 -Type DWord
                Set-Regles 'RemoteAssistance-' $true
                Write-Journal "Assistance à distance activée (autorisés : $($groupes -join ', '))."
            }
            $Etat | Add-Member -NotePropertyName assistance_par_parcinfo -NotePropertyValue $true -Force
        } elseif ($actuel -and $Etat.assistance_par_parcinfo) {
            Set-ItemProperty $CleRA -Name fAllowUnsolicited -Value 0 -Type DWord
            Set-Regles 'RemoteAssistance-' $false
            $Etat | Add-Member -NotePropertyName assistance_par_parcinfo -NotePropertyValue $false -Force
            Write-Journal 'Assistance à distance désactivée.'
        }
    } catch { $erreurs += "Assistance : $($_.Exception.Message)" }
    # Bureau à distance (RDP)
    try {
        $actif = (Get-Valeur $CleTS 'fDenyTSConnections') -eq 0
        if ($Souhait.rdp -and -not $actif) {
            if (-not (Test-RdpDisponible)) { throw 'édition Famille de Windows : Bureau à distance indisponible.' }
            Set-ItemProperty $CleTS -Name fDenyTSConnections -Value 0 -Type DWord
            Set-ItemProperty "$CleTS\WinStations\RDP-Tcp" -Name UserAuthentication -Value 1 -Type DWord   # NLA
            Set-Regles 'RemoteDesktop-' $true
            $Etat | Add-Member -NotePropertyName rdp_par_parcinfo -NotePropertyValue $true -Force
            Write-Journal 'Bureau à distance activé.'
        } elseif (-not $Souhait.rdp -and $actif -and $Etat.rdp_par_parcinfo) {
            Set-ItemProperty $CleTS -Name fDenyTSConnections -Value 1 -Type DWord
            Set-Regles 'RemoteDesktop-' $false
            $Etat | Add-Member -NotePropertyName rdp_par_parcinfo -NotePropertyValue $false -Force
            Write-Journal 'Bureau à distance désactivé.'
        }
    } catch { $erreurs += "Bureau à distance : $($_.Exception.Message)" }
    $Etat | Add-Member -NotePropertyName erreur_acces -NotePropertyValue ($erreurs -join ' · ') -Force
}

# --------------------------------------------------------------------------- raccourci sur le Bureau public
function Find-Programme([string]$Recherche) {
    $cles = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
            'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
    $entrees = @(Get-ItemProperty $cles -ErrorAction SilentlyContinue |
        Where-Object { $_.DisplayName -and $_.DisplayName -like "$Recherche*" })
    foreach ($e in $entrees) {
        if ($e.DisplayIcon) {
            $c = ($e.DisplayIcon -replace ',\s*-?\d+$', '').Trim('"', ' ')
            if ($c -match '\.exe$' -and (Test-Path $c) -and ($c -notmatch 'unins')) { return $c }
        }
    }
    foreach ($e in $entrees) {
        if ($e.InstallLocation -and (Test-Path $e.InstallLocation)) {
            $exe = @(Get-ChildItem -Path $e.InstallLocation -Filter *.exe -File -ErrorAction SilentlyContinue |
                Where-Object { $_.Name -notmatch 'unins|setup|update|crash|helper' })
            $mot = ($Recherche -split '\s+')[0]
            $choix = $exe | Where-Object { $_.BaseName -like "*$mot*" } | Select-Object -First 1
            if (-not $choix) { $choix = $exe | Select-Object -First 1 }
            if ($choix) { return $choix.FullName }
        }
    }
    return $null
}

function Set-Raccourci($R, [bool]$Supprimer) {
    $nom = ($R.nom -replace '[\\/:*?"<>|]', '_').Trim()
    $lnk = Join-Path ([Environment]::GetFolderPath('CommonDesktopDirectory')) "$nom.lnk"
    if ($Supprimer) {
        if (Test-Path $lnk) { Remove-Item $lnk -Force; return "Raccourci « $nom » retiré du Bureau." }
        return ''
    }
    $cible = if ($R.cible) { [Environment]::ExpandEnvironmentVariables([string]$R.cible) } else { Find-Programme $R.recherche }
    if (-not $cible -or -not (Test-Path $cible)) {
        return "Raccourci non créé : programme introuvable$(if ($cible) { " ($cible)" }). Renseignez « programme du raccourci » dans le paquet."
    }
    $shell = New-Object -ComObject WScript.Shell
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath = $cible
    $s.WorkingDirectory = Split-Path $cible -Parent
    $s.IconLocation = "$cible,0"
    $s.Save()
    return "Raccourci « $nom » créé sur le Bureau ($cible)."
}

# --------------------------------------------------------------------------- mise à jour automatique de l'agent
function Update-Agent($Info) {
    if (-not $Info -or -not $Info.version -or -not $Info.url) { return }
    try { if ([version]$Info.version -le [version]$VERSION) { return } } catch { return }
    New-Item -ItemType Directory -Force -Path $Temp | Out-Null
    $nouveau = Join-Path $Temp 'ParcInfoAgent.nouveau.ps1'
    Invoke-WebRequest -Uri $Info.url -Headers @{ Authorization = "Agent $($Config.jeton)" } -OutFile $nouveau -UseBasicParsing -TimeoutSec 300
    if ((Get-FileHash $nouveau -Algorithm SHA256).Hash -ne ([string]$Info.sha256).ToUpper()) {
        Remove-Item $nouveau -Force
        throw 'empreinte SHA-256 incorrecte : mise à jour refusée.'
    }
    Copy-Item $nouveau $PSCommandPath -Force   # pris en compte au prochain passage
    Remove-Item $nouveau -Force
    Write-Journal "Agent mis à jour : $VERSION → $($Info.version)."
}

# --------------------------------------------------------------------------- exécution des tâches
function Invoke-Programme([string]$Exe, [string]$Arguments, [int]$DelaiMinutes) {
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $Exe; $psi.Arguments = $Arguments; $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true; $psi.CreateNoWindow = $true
    $p = [System.Diagnostics.Process]::Start($psi)
    $sortie = $p.StandardOutput.ReadToEndAsync(); $erreurs = $p.StandardError.ReadToEndAsync()
    if (-not $p.WaitForExit([math]::Max($DelaiMinutes, 1) * 60000)) {
        try { $p.Kill() } catch { }
        return @{ code = -1; sortie = "Délai dépassé ($DelaiMinutes min) : processus arrêté.`n" + $sortie.Result }
    }
    $p.WaitForExit()
    return @{ code = $p.ExitCode; sortie = ($sortie.Result + "`n" + $erreurs.Result).Trim() }
}

function Get-Winget {
    $w = Get-Command winget.exe -ErrorAction SilentlyContinue
    if ($w) { return $w.Source }
    # En SYSTEM, winget n'est pas dans le PATH : on le cherche dans WindowsApps
    $c = Resolve-Path "$env:ProgramFiles\WindowsApps\Microsoft.DesktopAppInstaller_*_x64__8wekyb3d8bbwe\winget.exe" -ErrorAction SilentlyContinue |
        Sort-Object Path | Select-Object -Last 1
    if ($c) { return $c.Path }
    throw 'winget introuvable sur ce poste.'
}

function Get-Choco {
    $c = Get-Command choco.exe -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    $c = Join-Path $env:ProgramData 'chocolatey\bin\choco.exe'
    if (Test-Path $c) { return $c }
    throw 'Chocolatey introuvable sur ce poste.'
}

function Get-Fichier($T) {
    New-Item -ItemType Directory -Force -Path $Temp | Out-Null
    $nom = ($T.nom_fichier -replace '[^\w\.\-]', '_')
    $chemin = Join-Path $Temp $nom
    Invoke-WebRequest -Uri $T.fichier -Headers @{ Authorization = "Agent $($Config.jeton)" } -OutFile $chemin -UseBasicParsing -TimeoutSec 1800
    $h = (Get-FileHash $chemin -Algorithm SHA256).Hash
    if ($h -ne ([string]$T.sha256).ToUpper()) {
        Remove-Item $chemin -Force
        throw "Empreinte SHA-256 du fichier incorrecte (attendu $($T.sha256), obtenu $h) : installation refusée."
    }
    return $chemin
}

function Invoke-Script([string]$Script, [int]$Delai) {
    New-Item -ItemType Directory -Force -Path $Temp | Out-Null
    $f = Join-Path $Temp ("script-{0}.ps1" -f [guid]::NewGuid())
    Set-Content -Path $f -Value $Script -Encoding UTF8
    try { return Invoke-Programme "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$f`"" $Delai }
    finally { Remove-Item $f -Force -ErrorAction SilentlyContinue }
}

function Invoke-Tache($T) {
    $delai = if ($T.delai_minutes) { [int]$T.delai_minutes } else { 30 }
    $desinstaller = $T.type -eq 'DESINSTALLER'
    switch ($T.type) {
        'INVENTAIRE' { $script:InventaireForce = $true; return @{ code = 0; sortie = 'Inventaire envoyé.' } }
        'REDEMARRER' {
            $msg = if ($T.message) { $T.message } else { "Redémarrage demandé par le service informatique dans 5 minutes. Enregistrez votre travail." }
            return Invoke-Programme "$env:SystemRoot\System32\shutdown.exe" "/r /t 300 /c `"$($msg -replace '"', "'")`"" 1
        }
        'MESSAGE' { return Invoke-Programme "$env:SystemRoot\System32\msg.exe" "* /TIME:600 `"$($T.message -replace '"', "'")`"" 1 }
    }
    if ($desinstaller -and $T.commande_desinstallation) {
        return Invoke-Programme "$env:SystemRoot\System32\cmd.exe" "/c $($T.commande_desinstallation)" $delai
    }
    switch ($T.methode) {
        'WINGET' {
            $verbe = if ($desinstaller) { 'uninstall' } else { 'install' }
            $extra = if ($desinstaller) { '' } else { '--scope machine --accept-package-agreements' }
            return Invoke-Programme (Get-Winget) "$verbe --id `"$($T.identifiant)`" --exact --silent --disable-interactivity --accept-source-agreements $extra $($T.arguments)" $delai
        }
        'CHOCOLATEY' {
            $verbe = if ($desinstaller) { 'uninstall' } else { 'install' }
            return Invoke-Programme (Get-Choco) "$verbe `"$($T.identifiant)`" -y --no-progress $($T.arguments)" $delai
        }
        'MSI' {
            $f = Get-Fichier $T
            $journal = "$f.log"
            $act = if ($desinstaller) { '/x' } else { '/i' }
            $r = Invoke-Programme "$env:SystemRoot\System32\msiexec.exe" "$act `"$f`" /qn /norestart /l*v `"$journal`" $($T.arguments)" $delai
            if ($r.code -ne 0 -and (Test-Path $journal)) { $r.sortie += "`n" + ((Get-Content $journal -Tail 40) -join "`n") }
            Remove-Item $f, $journal -Force -ErrorAction SilentlyContinue
            return $r
        }
        'EXE' {
            if ($desinstaller) { throw 'Commande de désinstallation non renseignée pour ce paquet.' }
            $f = Get-Fichier $T
            try { return Invoke-Programme $f $T.arguments $delai } finally { Remove-Item $f -Force -ErrorAction SilentlyContinue }
        }
        'POWERSHELL' { return Invoke-Script $T.script $delai }
        default { throw "Méthode non prise en charge sous Windows : $($T.methode)" }
    }
}

function Send-Resultat($T, $R) {
    $codes = if ($T.codes_succes) { @($T.codes_succes) } else { @(0) }
    $ok = $codes -contains [int]$R.code
    $texte = [string]$R.sortie
    if ($texte.Length -gt 20000) { $texte = $texte.Substring($texte.Length - 20000) }
    Invoke-Api 'POST' "/api/postes/taches/$($T.id)/resultat/" @{ reussie = $ok; code_retour = $R.code; sortie = $texte } | Out-Null
    Write-Journal ("Tâche {0} ({1} {2}) : code {3} → {4}" -f $T.id, $T.type, $T.nom, $R.code, $(if ($ok) { 'réussie' } else { 'échec' }))
}

# --------------------------------------------------------------------------- programme principal
$Config = Read-Json $FichierConfig
if (-not $Config -or -not $Config.jeton) { Write-Journal 'Agent non enregistré (lancer Installer-Agent.ps1).'; exit 1 }
$Etat = Read-Json $FichierEtat
if (-not $Etat) { $Etat = [pscustomobject]@{ services_surveilles = @(); inventaire_requis = $true } }
$script:InventaireForce = $false

try {
    $avecInventaire = [bool]$Etat.inventaire_requis
    $reponse = Invoke-Api 'POST' '/api/postes/rapport/' (Get-Rapport $avecInventaire)
} catch {
    $code = $_.Exception.Response.StatusCode.value__
    if ($code -eq 401) { Write-Journal 'Jeton refusé par le serveur : poste révoqué ou à réenregistrer.' }
    else { Write-Journal "Serveur injoignable : $($_.Exception.Message)" }
    exit 2
}

$Etat | Add-Member -NotePropertyName services_surveilles -NotePropertyValue @($reponse.services_surveilles) -Force
$Etat | Add-Member -NotePropertyName inventaire_requis -NotePropertyValue ([bool]$reponse.inventaire_requis) -Force
Save-Json $Etat $FichierEtat
if ($reponse.statut -ne 'ACTIF') { exit 0 }

foreach ($t in @($reponse.taches)) {
    if (-not $t) { continue }
    try { $r = Invoke-Tache $t }
    catch { $r = @{ code = -1; sortie = "Erreur : $($_.Exception.Message)" } }
    if ($t.raccourci) {
        $codes = if ($t.codes_succes) { @($t.codes_succes) } else { @(0) }
        try {
            $msg = ''
            if ($t.type -eq 'DESINSTALLER') { $msg = Set-Raccourci $t.raccourci $true }
            elseif ($codes -contains [int]$r.code) { $msg = Set-Raccourci $t.raccourci $false }
            if ($msg) { $r.sortie = ([string]$r.sortie + "`n" + $msg).Trim() }
        } catch { $r.sortie = ([string]$r.sortie + "`nRaccourci : $($_.Exception.Message)").Trim() }
    }
    try { Send-Resultat $t $r } catch { Write-Journal "Impossible d'envoyer le résultat de la tâche $($t.id) : $($_.Exception.Message)" }
}

# Accès distant (Assistance / Bureau à distance) : appliqué si besoin, état renvoyé au prochain rapport
try { Set-AccesDistant $reponse.acces_distant } catch { Write-Journal "Accès distant : $($_.Exception.Message)" }
Save-Json $Etat $FichierEtat

# Inventaire demandé (tâche ou après une installation) : envoyé tout de suite plutôt qu'au prochain passage
if (($script:InventaireForce -or $Etat.inventaire_requis) -and -not $avecInventaire) {
    try {
        $reponse = Invoke-Api 'POST' '/api/postes/rapport/' (Get-Rapport $true)
        $Etat.inventaire_requis = [bool]$reponse.inventaire_requis
        Save-Json $Etat $FichierEtat
    } catch { Write-Journal "Échec de l'envoi de l'inventaire : $($_.Exception.Message)" }
}

# Nouvelle version de l'agent disponible sur le serveur : remplacée en fin de passage
try { Update-Agent $reponse.agent } catch { Write-Journal "Mise à jour de l'agent impossible : $($_.Exception.Message)" }
exit 0
