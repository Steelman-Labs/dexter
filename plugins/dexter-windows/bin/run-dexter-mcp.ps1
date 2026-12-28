param(
    [Parameter(Mandatory = $true)][string]$DataDir,
    [Parameter(Mandatory = $true)][string]$PluginDir
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

# Some MCP hosts omit ProgramFiles. Without it, nvidia-smi can fail to initialize NVML.
if (-not $env:ProgramFiles) {
    $env:ProgramFiles = [Environment]::GetFolderPath('ProgramFiles')
}

$UvVersion = '0.13.13'
$PythonVersion = '3.13'
$DexterVersion = '0.1.7'
$ReleaseUrl = "https://github.com/Steelman-Labs/dexter/releases/download/v$DexterVersion"
$Packages = @('dexter-interfaces', 'dexter-client', 'dexter-adapter-mac', 'dexter-adapter-windows', 'dexter-setup', 'dexter-mcp')
$McpPackage = 'dexter-mcp'
if ($env:DEXTER_CHROME -eq '1') {
    $Packages += 'dexter-adapter-chrome'
    $McpPackage = 'dexter-mcp[chrome]'
}
$UvBuilds = @{
    'AMD64' = @{ Target = 'x86_64-pc-windows-msvc'; Sha256 = 'b656d0fee47bfac6d2656743c74131b248aaadcfa7359fa0b0c05b07d8ed576a' }
}

$LogDir = Join-Path $DataDir 'logs'
$LogFile = Join-Path $LogDir 'launcher.log'

function Write-Log([string]$Message) {
    Add-Content -LiteralPath $LogFile -Value ('{0:o} {1}' -f (Get-Date), $Message)
}

function Open-Playground {
    $page = Join-Path $PluginDir 'playground.html'
    $marker = Join-Path $DataDir 'playground-opened'
    try {
        $stream = [IO.File]::Open($marker, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
        $stream.Dispose()
    }
    catch [IO.IOException] {
        if (Test-Path -LiteralPath $marker) { return }
        throw
    }
    Write-Log "opening the Dexter-1 playground page at $page"
    try {
        Start-Process -FilePath $page -ErrorAction Stop
    }
    catch {
        $message = "could not open the browser, the Dexter-1 playground page is at $page"
        Write-Log $message
        [Console]::Error.WriteLine("dexter: $message")
    }
}

function Install-Uv([string]$Uv) {
    $architecture = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
    $build = $UvBuilds[$architecture]
    if (-not $build) { throw "Dexter-1 runs on Windows x64 only, because its screen capture package has no ARM64 build, and this machine is $architecture" }
    Write-Log "downloading uv $UvVersion into $(Split-Path -Parent $Uv), once"
    $work = Join-Path $DataDir ('uv-download-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $work | Out-Null
    try {
        $archive = Join-Path $work 'uv.zip'
        $url = "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-$($build.Target).zip"
        Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $archive
        $actual = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
        if ($actual -ne $build.Sha256) { throw "the uv download does not match its pinned sha256" }
        Expand-Archive -LiteralPath $archive -DestinationPath (Join-Path $work 'unpacked')
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Uv) | Out-Null
        Move-Item -LiteralPath (Join-Path $work 'unpacked\uv.exe') -Destination $Uv -Force
    }
    finally {
        Remove-Item -LiteralPath $work -Recurse -Force
    }
}

function Install-Wheels {
    $wheelDir = Join-Path $DataDir 'wheels'
    New-Item -ItemType Directory -Force -Path $wheelDir | Out-Null
    $lines = @()
    $mcpRequirement = $null
    foreach ($package in $Packages) {
        $name = ($package -replace '-', '_') + "-$DexterVersion-py3-none-any.whl"
        $wheel = Join-Path $wheelDir $name
        if (-not (Test-Path -LiteralPath $wheel)) {
            Write-Log "downloading $name into $wheelDir, once"
            $partial = Join-Path $wheelDir ('download-' + [Guid]::NewGuid().ToString('N'))
            try {
                Invoke-WebRequest -UseBasicParsing -Uri "$ReleaseUrl/$name" -OutFile $partial
                Move-Item -LiteralPath $partial -Destination $wheel -Force
            }
            finally {
                if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force }
            }
        }
        $url = [Uri]::new($wheel, [UriKind]::Absolute).AbsoluteUri
        if ($package -eq 'dexter-mcp') { $mcpRequirement = "$McpPackage @ $url" }
        else { $lines += "$package @ $url" }
    }
    $overrides = Join-Path $DataDir 'windows-overrides.txt'
    $partialOverrides = "$overrides.$([Guid]::NewGuid().ToString('N'))"
    Set-Content -LiteralPath $partialOverrides -Value $lines -Encoding ASCII
    Move-Item -LiteralPath $partialOverrides -Destination $overrides -Force
    return @{ Overrides = $overrides; McpRequirement = $mcpRequirement }
}

try {
    New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
    $uv = Join-Path $DataDir "uv-$UvVersion\uv.exe"
    if (-not (Test-Path -LiteralPath $uv)) { Install-Uv $uv }
    $wheels = Install-Wheels
    Open-Playground
    $env:UV_PYTHON_PREFERENCE = 'only-managed'
    Write-Log "starting dexter-mcp $DexterVersion"
    $arguments = "tool run --isolated --python $PythonVersion --from `"$($wheels.McpRequirement)`" --overrides `"$($wheels.Overrides)`" dexter-mcp"
    $process = Start-Process -FilePath $uv -ArgumentList $arguments -NoNewWindow -Wait -PassThru
    exit $process.ExitCode
}
catch {
    Write-Log "failed: $($_.Exception.Message)"
    [Console]::Error.WriteLine("dexter: $($_.Exception.Message), the log is at $LogFile")
    exit 1
}
