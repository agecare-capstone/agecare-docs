# Despliegue de AgeCare Core API en Azure (Chile Central).
# Lee nombres y credenciales de .env.azure (no versionado). Idempotente: se puede volver a ejecutar.
#   powershell -File infra\deploy.ps1 -Step db|storage|image|app|all
param([string]$Step = "all")

$ErrorActionPreference = "Continue"
$az = "C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd"
$root = Split-Path -Parent $PSScriptRoot
$cfg = @{}
Get-Content (Join-Path $root ".env.azure") | Where-Object { $_ -match "^[A-Z_]+=" } | ForEach-Object {
    $k, $v = $_ -split "=", 2; $cfg[$k] = $v
}
$rg = $cfg.AZ_RESOURCE_GROUP; $loc = $cfg.AZ_LOCATION

function Run([string[]]$cmdArgs) {
    & $az @cmdArgs --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw "az $($cmdArgs[0..2] -join ' ') falló" }
}

if ($Step -in "db", "all") {
    $rgExists = & $az group exists -n $rg
    if ($rgExists -ne "true") { Run @("group", "create", "-n", $rg, "-l", $loc, "-o", "none") }
    $exists = & $az postgres flexible-server show -g $rg -n $cfg.PG_SERVER --query name -o tsv 2>$null
    if (-not $exists) {
        Run @("postgres", "flexible-server", "create", "-g", $rg, "-n", $cfg.PG_SERVER, "-l", $loc,
            "--tier", "Burstable", "--sku-name", "Standard_B1ms", "--storage-size", "32", "--version", "16",
            "--admin-user", $cfg.PG_ADMIN_USER, "--admin-password", $cfg.PG_ADMIN_PASSWORD,
            "--public-access", "None", "--backup-retention", "7", "--yes", "-o", "none")
    }
    # Red pública habilitada pero cerrada por firewall: solo servicios de Azure y la IP de quien despliega.
    Run @("postgres", "flexible-server", "update", "-g", $rg, "-n", $cfg.PG_SERVER, "--public-access", "Enabled", "-o", "none")
    # Acceso desde servicios de Azure (App Service) y desde la IP de quien despliega (migraciones / datos demo).
    Run @("postgres", "flexible-server", "firewall-rule", "create", "-g", $rg, "--server-name", $cfg.PG_SERVER,
        "--name", "AllowAzureServices", "--start-ip-address", "0.0.0.0", "--end-ip-address", "0.0.0.0", "-o", "none")
    $ip = (Invoke-RestMethod -Uri "https://api.ipify.org" -TimeoutSec 15)
    Run @("postgres", "flexible-server", "firewall-rule", "create", "-g", $rg, "--server-name", $cfg.PG_SERVER,
        "--name", "Deployer", "--start-ip-address", $ip, "--end-ip-address", $ip, "-o", "none")
    $db = & $az postgres flexible-server db show -g $rg -s $cfg.PG_SERVER -n agecare --query name -o tsv 2>$null
    if (-not $db) { Run @("postgres", "flexible-server", "db", "create", "-g", $rg, "-s", $cfg.PG_SERVER, "-n", "agecare", "-o", "none") }
    Write-Host "Base de datos lista: $($cfg.PG_SERVER).postgres.database.azure.com"
}

if ($Step -in "storage", "all") {
    $exists = & $az storage account show -g $rg -n $cfg.STORAGE_ACCOUNT --query name -o tsv 2>$null
    if (-not $exists) {
        Run @("storage", "account", "create", "-g", $rg, "-n", $cfg.STORAGE_ACCOUNT, "-l", $loc, "--sku", "Standard_LRS",
            "--kind", "StorageV2", "--min-tls-version", "TLS1_2", "--allow-blob-public-access", "false", "-o", "none")
    }
    $conn = & $az storage account show-connection-string -g $rg -n $cfg.STORAGE_ACCOUNT --query connectionString -o tsv
    Run @("storage", "container", "create", "-n", "agecare", "--connection-string", $conn, "-o", "none")
    # Documentos del expediente médico: contenedor privado aparte (DAC05-213). Se leen y suben
    # solo con URLs SAS de 15 minutos que firma la API.
    Run @("storage", "container", "create", "-n", "medical-documents", "--public-access", "off", "--connection-string", $conn, "-o", "none")
    # Fotos de observaciones de la cuidadora: contenedor privado aparte (DAC05-208).
    Run @("storage", "container", "create", "-n", "care-observations", "--public-access", "off", "--connection-string", $conn, "-o", "none")
    # Ciclo de vida: los archivos pasan a almacenamiento Cool (más barato) cuando dejan de usarse.
    Run @("storage", "account", "management-policy", "create", "-g", $rg, "--account-name", $cfg.STORAGE_ACCOUNT,
        "--policy", "@$(Join-Path $PSScriptRoot 'storage-lifecycle.json')", "-o", "none")
    # La versión web sube archivos directo al blob con la URL SAS: el navegador necesita CORS.
    # Sin la URL firmada no se puede leer ni escribir nada, así que el origen abierto es seguro.
    & $az storage cors clear --services b --connection-string $conn
    Run @("storage", "cors", "add", "--services", "b", "--methods", "GET", "PUT", "HEAD", "OPTIONS",
          "--origins", "*", "--allowed-headers", "*", "--exposed-headers", "*", "--max-age", "3600",
          "--connection-string", $conn)
    Write-Host "Blob Storage listo: $($cfg.STORAGE_ACCOUNT)"
}

if ($Step -in "webapp", "all") {
    # Azure App Service (Linux, Python 3.12). Azure for Students no permite ACR Tasks, así que se
    # despliega el código y App Service instala las dependencias (Oryx).
    $plan = "agecare-plan"; $site = "agecare-api-$($cfg.AZ_SUFFIX)"
    $planExists = & $az appservice plan show -g $rg -n $plan --query name -o tsv 2>$null
    if (-not $planExists) { Run @("appservice", "plan", "create", "-g", $rg, "-n", $plan, "-l", $loc, "--is-linux", "--sku", "B1", "-o", "none") }
    $siteExists = & $az webapp show -g $rg -n $site --query name -o tsv 2>$null
    if (-not $siteExists) { Run @("webapp", "create", "-g", $rg, "-p", $plan, "-n", $site, "--runtime", "PYTHON:3.12", "-o", "none") }
    $fqdn = "$site.azurewebsites.net"
    # Los secretos no van en texto plano: se leen de Key Vault (paso "keyvault", DAC05-193).
    Run @("webapp", "config", "appsettings", "set", "-g", $rg, "-n", $site, "-o", "none", "--settings",
        "SCM_DO_BUILD_DURING_DEPLOYMENT=true", "WEBSITES_PORT=8000", "APP_ENV=demo", "DATABASE_SSL=true",
        "AZURE_STORAGE_CONTAINER=agecare",
        "PUBLIC_BASE_URL=https://$fqdn", "DEMO_PERMISSIVE_ROLES=true", "BACKGROUND_JOBS_ENABLED=true")
    Run @("webapp", "config", "set", "-g", $rg, "-n", $site, "--startup-file", "sh startup.sh",
        "--web-sockets-enabled", "true", "--always-on", "true", "--http20-enabled", "true", "-o", "none")
    Run @("webapp", "update", "-g", $rg, "-n", $site, "--https-only", "true", "-o", "none")
    $zip = Join-Path $env:TEMP "agecare-api.zip"
    & (Join-Path $root ".venv\Scripts\python.exe") (Join-Path $PSScriptRoot "make_zip.py") $zip
    Run @("webapp", "deploy", "-g", $rg, "-n", $site, "--src-path", $zip, "--type", "zip", "--track-status", "false", "-o", "none")
    Set-Content -Path (Join-Path $root ".api-url") -Value "https://$fqdn"
    Write-Host "API publicada: https://$fqdn"
}

if ($Step -in "keyvault", "all") {
    # DAC05-193: los secretos de la API viven en Azure Key Vault. App Service los lee con su
    # identidad administrada mediante referencias @Microsoft.KeyVault(...) en la configuración,
    # así que el código sigue leyendo variables de entorno y nunca hay secretos en el repositorio.
    $site = "agecare-api-$($cfg.AZ_SUFFIX)"; $kv = "agecare-kv-$($cfg.AZ_SUFFIX)"
    & $az provider register -n Microsoft.KeyVault --wait --only-show-errors
    $kvExists = & $az keyvault show -g $rg -n $kv --query name -o tsv 2>$null
    if (-not $kvExists) {
        # Políticas de acceso (no RBAC): quedan activas al instante, sin esperar la propagación de roles.
        Run @("keyvault", "create", "-g", $rg, "-n", $kv, "-l", $loc, "--enable-rbac-authorization", "false",
            "--retention-days", "7", "-o", "none")
    }
    $me = & $az ad signed-in-user show --query id -o tsv
    Run @("keyvault", "set-policy", "-n", $kv, "--object-id", $me, "--secret-permissions", "get", "list", "set", "delete", "-o", "none")
    $identity = & $az webapp identity assign -g $rg -n $site --query principalId -o tsv --only-show-errors
    Run @("keyvault", "set-policy", "-n", $kv, "--object-id", $identity, "--secret-permissions", "get", "list", "-o", "none")

    $conn = & $az storage account show-connection-string -g $rg -n $cfg.STORAGE_ACCOUNT --query connectionString -o tsv
    $dbUrl = "postgresql+asyncpg://$($cfg.PG_ADMIN_USER):$($cfg.PG_ADMIN_PASSWORD)@$($cfg.PG_SERVER).postgres.database.azure.com:5432/agecare"
    $values = [ordered]@{ "database-url" = $dbUrl; "jwt-secret" = $cfg.JWT_SECRET; "storage-connection-string" = $conn }
    $fcmFile = Join-Path $PSScriptRoot "firebase-service-account.json"
    if (Test-Path $fcmFile) { $values["fcm-service-account-json"] = (Get-Content $fcmFile -Raw) }
    # Cada valor pasa por un archivo temporal: así no queda en la línea de comandos ni se rompe con & o %.
    foreach ($name in $values.Keys) {
        $tmp = New-TemporaryFile
        try {
            [IO.File]::WriteAllText($tmp.FullName, $values[$name])
            Run @("keyvault", "secret", "set", "--vault-name", $kv, "-n", $name, "--file", $tmp.FullName, "--encoding", "utf-8", "-o", "none")
        } finally { Remove-Item $tmp -Force }
    }

    $refs = [ordered]@{
        "DATABASE_URL" = "database-url"; "JWT_SECRET" = "jwt-secret";
        "AZURE_STORAGE_CONNECTION_STRING" = "storage-connection-string"
    }
    if ($values.Contains("fcm-service-account-json")) { $refs["FCM_SERVICE_ACCOUNT_JSON"] = "fcm-service-account-json" }
    # Las referencias llevan paréntesis y punto y coma, que az.cmd no acepta como argumentos:
    # se pasan en un archivo JSON (--settings @archivo).
    $json = @($refs.Keys | ForEach-Object {
        @{ name = $_; value = "@Microsoft.KeyVault(VaultName=$kv;SecretName=$($refs[$_]))"; slotSetting = $false }
    }) | ConvertTo-Json
    $tmp = New-TemporaryFile
    try {
        [IO.File]::WriteAllText($tmp.FullName, $json)
        Run @("webapp", "config", "appsettings", "set", "-g", $rg, "-n", $site, "-o", "none", "--settings", "@$($tmp.FullName)")
    } finally { Remove-Item $tmp -Force }
    Write-Host "Secretos en Key Vault: $kv ($($values.Keys -join ', '))"
}

if ($Step -in "image") {
    $exists = & $az acr show -g $rg -n $cfg.ACR_NAME --query name -o tsv 2>$null
    if (-not $exists) { Run @("acr", "create", "-g", $rg, "-n", $cfg.ACR_NAME, "-l", $loc, "--sku", "Basic", "--admin-enabled", "true", "-o", "none") }
    $tag = "agecare-api:" + (Get-Date -Format "yyyyMMdd-HHmmss")
    Run @("acr", "build", "-r", $cfg.ACR_NAME, "-t", $tag, "-t", "agecare-api:latest", $root, "--no-logs")
    Set-Content -Path (Join-Path $root ".last-image") -Value $tag
    Write-Host "Imagen construida: $($cfg.ACR_NAME).azurecr.io/$tag"
}

if ($Step -in "app") {
    $envName = "agecare-env"; $app = "agecare-api"
    $envExists = & $az containerapp env show -g $rg -n $envName --query name -o tsv 2>$null
    if (-not $envExists) { Run @("containerapp", "env", "create", "-g", $rg, "-n", $envName, "-l", $loc, "-o", "none") }
    $registry = "$($cfg.ACR_NAME).azurecr.io"
    $acrPass = & $az acr credential show -n $cfg.ACR_NAME --query "passwords[0].value" -o tsv
    $tag = (Get-Content (Join-Path $root ".last-image")).Trim()
    $conn = & $az storage account show-connection-string -g $rg -n $cfg.STORAGE_ACCOUNT --query connectionString -o tsv
    $dbUrl = "postgresql+asyncpg://$($cfg.PG_ADMIN_USER):$($cfg.PG_ADMIN_PASSWORD)@$($cfg.PG_SERVER).postgres.database.azure.com:5432/agecare"
    $secrets = @("database-url=$dbUrl", "jwt-secret=$($cfg.JWT_SECRET)", "storage-conn=$conn")
    $appExists = & $az containerapp show -g $rg -n $app --query name -o tsv 2>$null
    if (-not $appExists) {
        Run (@("containerapp", "create", "-g", $rg, "-n", $app, "--environment", $envName,
            "--image", "$registry/$tag", "--registry-server", $registry, "--registry-username", $cfg.ACR_NAME,
            "--registry-password", $acrPass, "--target-port", "8000", "--ingress", "external",
            "--min-replicas", "1", "--max-replicas", "2", "--cpu", "0.5", "--memory", "1.0Gi",
            "--secrets") + $secrets + @("-o", "none"))
    } else {
        Run (@("containerapp", "secret", "set", "-g", $rg, "-n", $app, "--secrets") + $secrets + @("-o", "none"))
    }
    $fqdn = & $az containerapp show -g $rg -n $app --query properties.configuration.ingress.fqdn -o tsv
    $envVars = @(
        "APP_ENV=demo", "DATABASE_URL=secretref:database-url", "DATABASE_SSL=true", "JWT_SECRET=secretref:jwt-secret",
        "AZURE_STORAGE_CONNECTION_STRING=secretref:storage-conn", "AZURE_STORAGE_CONTAINER=agecare",
        "PUBLIC_BASE_URL=https://$fqdn", "DEMO_PERMISSIVE_ROLES=true", "BACKGROUND_JOBS_ENABLED=true"
    )
    Run (@("containerapp", "update", "-g", $rg, "-n", $app, "--image", "$registry/$tag", "--set-env-vars") + $envVars + @("-o", "none"))
    Set-Content -Path (Join-Path $root ".api-url") -Value "https://$fqdn"
    Write-Host "API publicada: https://$fqdn"
}
