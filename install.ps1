# Installs CacheWarmer on Windows, or updates it. Paste this line into PowerShell:
#
#   irm https://raw.githubusercontent.com/alts-agency/cachewarmer/main/install.ps1 | iex
#
# CACHEWARMER_ONE_HOUR, `yes` or `no` in the environment, answers the question about the 1-hour cache beforehand.
#
# For tests, in the environment only: CACHEWARMER_DIR (another folder than ~/.cachewarmer) and CACHEWARMER_NO_START=1 (no
# scheduled task, no start at login, no tray, no variable of the account; each is named as left out), only together;
# CACHEWARMER_ZIP (a local zip in place of the download).
#
# `iex` runs this in the user's own window: all of it stays in one script block, nothing calls `exit`, and what belongs to
# the whole window or process is put back at the end. Plain ASCII, because Windows PowerShell 5.1 misreads anything else.

& {
    Set-StrictMode -Off
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'                # the progress bar makes downloads crawl in 5.1
    $PSNativeCommandUseErrorActionPreference = $false       # exit codes are read here, also where the window has it on

    function Say($line) { Write-Host $line }

    function Test-File($path) {
        # not Test-Path: 5.1 breaks off on a character no path can have, and `~` is no folder to Python
        try { return [IO.File]::Exists([IO.Path]::Combine((Get-Location -PSProvider FileSystem).ProviderPath, $path)) }
        catch { return $false }
    }

    function Find-Programs($name) {
        Get-Command $name -All -CommandType Application -ErrorAction Ignore | ForEach-Object { $_.Source }
    }

    # As `prime_command` in cachewarmer.py. Python starts no prime-agent.cmd by the bare name, so only the .exe counts.
    function Test-Prime($userHome) {
        $named = $env:CACHEWARMER_PRIME
        if (-not $named) {
            return (Test-File "$userHome\.local\share\prime-agent\prime-agent.exe") -or [bool](Find-Programs 'prime-agent.exe')
        }
        if (Test-File $named) { return $true }
        if ($named -notmatch '[\\/:*?"<>|\[\]]' -and $named -notlike '*.py') {
            $program = if ($named -like '*.*') { $named } else { "$named.exe" }
            if (Find-Programs $program) { return $true }
        }
        throw "CACHEWARMER_PRIME is set to $named, and no program is there. Set it to the full path of prime-agent.exe or take it out, then run this line again."
    }

    # PI_CACHE_RETENTION of the account ('User') or the computer ('Machine'). A test has this process's own in their place.
    function Get-Retention($whose) {
        if ($env:CACHEWARMER_NO_START -eq '1') { return $env:PI_CACHE_RETENTION }
        return [Environment]::GetEnvironmentVariable('PI_CACHE_RETENTION', $whose)
    }

    # Whether the user wants the 1-hour cache. It costs money, so only a clear yes is one.
    function Read-OneHour {
        if ($env:CACHEWARMER_ONE_HOUR -in 'yes', 'no') { return $env:CACHEWARMER_ONE_HOUR -eq 'yes' }
        # not as Read-Host's own prompt, which is not shown where the input is a pipe
        Write-Host "Prime keeps a session's cache for 5 minutes. CacheWarmer needs the 1-hour cache. With it, what is new in each message costs 2 times the normal input price to store, instead of 1.25 times; reading it back costs the same tenth as before. Switch it on? [y/N] " -NoNewline
        $answer = $null
        try { $answer = Read-Host } catch { }                                       # a window that cannot ask
        if ($null -eq $answer -or [Console]::IsInputRedirected) { Say '' }          # nobody pressed Enter on the screen
        return "$answer".Trim() -in 'y', 'yes'
    }

    # Writes the note that the install switched the 1-hour cache on, with the value the account had before; $null: no note.
    function Set-Note($note, $before) {
        try {
            if ($null -ne $before) { [IO.File]::WriteAllText($note, $before) }
            elseif (Test-File $note) { [IO.File]::Delete($note) }
        } catch {
            throw "$note cannot be written. Close the program that has it open, see that you may write in that folder, then run this line again."
        }
    }

    # The note comes first, so that the variable is never on without it.
    function Enable-OneHour($note, $before) {
        Set-Note $note "$before"
        if ($env:CACHEWARMER_NO_START -eq '1') { Say 'Left out: the variable PI_CACHE_RETENTION'; return }
        try { [Environment]::SetEnvironmentVariable('PI_CACHE_RETENTION', 'long', 'User') }
        catch {
            Set-Note $note $null
            throw "Windows did not switch the 1-hour cache on ($($_.Exception.GetBaseException().Message.Trim().TrimEnd('.'))). Restart Windows, then run this line again."
        }
        Say 'Sessions already open stay on the 5-minute cache. Restart Windows when it suits you, then every new session is on the 1-hour cache.'
    }

    # The names of the variables that are set, of these names or patterns, as a list for a sentence.
    function Get-Names($patterns) {
        (Get-ChildItem Env: | Where-Object { $name = $_.Name; $patterns | Where-Object { $name -like $_ } } | ForEach-Object { $_.Name }) -join ', '
    }

    # Whether this Python (a program and its switches) runs, is new enough and has these modules. Only running it tells:
    # the Microsoft Store's stand-in python.exe is on PATH of a computer without Python.
    function Test-Python($command, $modules) {
        $ErrorActionPreference = 'Continue'                 # in 5.1 a line on stderr would else be an error
        $exe, $switches = $command
        $switches = @($switches | Where-Object { $_ })
        try {
            & $exe @switches -I -c "import sys, $modules; sys.exit(0 if sys.version_info >= (3, 12) else 1)" 2>$null | Out-Null
        } catch { return $false }
        return $LASTEXITCODE -eq 0
    }

    # The command of a Python that can make CacheWarmer's environment, or nothing.
    function Find-Python {
        $candidates = @(Find-Programs 'py' | ForEach-Object { , @($_, '-3') })
        $candidates += @(Find-Programs 'python' | ForEach-Object { , @($_) })
        # where an install for one account lands: this window's PATH does not have it yet
        $candidates += @(Get-ChildItem -LiteralPath "$env:LOCALAPPDATA\Programs\Python" -Directory -Filter 'Python3*' -ErrorAction Ignore |
            Sort-Object { [int]($_.Name -replace '^Python3(\d*).*$', '0$1') } -Descending |
            ForEach-Object { , @("$($_.FullName)\python.exe") })
        foreach ($candidate in $candidates) {
            if (Test-Python $candidate 'tkinter, venv, ensurepip') { return , $candidate }
        }
    }

    # winget writes straight to the window, so that a question of its own is seen: nothing may take this function's output.
    function Install-Python {
        $ErrorActionPreference = 'Continue'
        $byHand = 'Install Python 3.12 or newer from https://www.python.org/downloads/windows/ and run this line again.'
        if (-not (Find-Programs 'winget')) {
            throw "there is no Python 3.12 or newer with tkinter on this computer, and no winget to install it with. $byHand"
        }
        Say 'No Python 3.12 or newer with tkinter found. Installing Python 3.12 for your account with winget ...'
        winget install -e --id Python.Python.3.12 --scope user --source winget --silent --accept-package-agreements --accept-source-agreements
        if (-not (Find-Python)) { throw "winget did not give a working Python (it ended with $LASTEXITCODE). $byHand" }
    }

    # The folder of the unpacked release.
    function Get-Release($work) {
        if ($env:CACHEWARMER_ZIP) {
            $zip = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($env:CACHEWARMER_ZIP)
            if (-not (Test-File $zip)) { throw "CACHEWARMER_ZIP names $zip, and no file is there. Set it to a zip of CacheWarmer or take it out, then run this line again." }
            Say "Using $zip ..."
        } else {
            Say 'Downloading CacheWarmer from GitHub ...'
            $zip = "$work\cachewarmer.zip"
            try {
                [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
                $release = Invoke-RestMethod -Uri 'https://api.github.com/repos/alts-agency/cachewarmer/releases/latest' -UseBasicParsing
                Invoke-WebRequest -Uri $release.zipball_url -OutFile $zip -UseBasicParsing
            } catch {
                throw "CacheWarmer could not be downloaded from GitHub ($($_.Exception.Message.Trim().TrimEnd('.'))). See that this computer is online and run this line again, or try it later."
            }
        }
        try {
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            [IO.Compression.ZipFile]::ExtractToDirectory($zip, "$work\release")
        } catch {
            throw "$zip could not be unpacked ($($_.Exception.GetBaseException().Message.Trim().TrimEnd('.'))). Run this line again."
        }
        # GitHub puts everything under one folder
        foreach ($folder in @("$work\release") + @(Get-ChildItem -LiteralPath "$work\release" -Directory | ForEach-Object { $_.FullName })) {
            $missing = 'cachewarmer.py', 'tray.pyw', 'install.py', 'requirements.txt' | Where-Object { -not (Test-File "$folder\$_") }
            if (-not $missing) { return $folder }
        }
        throw "$zip is not CacheWarmer: its program files are not in it. Run this line again."
    }

    # Stops the tray that runs from this folder, so that its files can be replaced and the new one comes up. True: one ran.
    # Python must have the folder's tray.pyw as its script: an editor written in Python may have it open. A tray of an
    # environment is two processes, of which one is the system's Python. Another logon's processes tell no command line.
    function Stop-Tray($dir) {
        $script = [regex]::Escape("$dir\tray.pyw")
        $asScript = '^\s*("[^"]*"|[^"]*?\\pythonw?\.exe|\S+)\s+(-[XW]\s*\S+\s+|-[bBdEiIOPqRsSuvx]+\s+)*("(?i:' + $script + ')"|(?i:' + $script + ')(\s|$))'
        try { $found = @(Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction Stop) }
        catch { throw "Windows did not say whether CacheWarmer's icon runs ($($_.Exception.Message.Trim().TrimEnd('.'))). Restart Windows, then run this line again." }
        $found = @($found | Where-Object { $_.CommandLine -and $_.CommandLine.Replace('/', '\') -cmatch $asScript })
        $trays = @($found | ForEach-Object { Get-Process -Id $_.ProcessId -ErrorAction Ignore })
        $waited = [Diagnostics.Stopwatch]::StartNew()
        while ($left = @($trays | Where-Object { -not $_.HasExited })) {
            if ($waited.Elapsed.TotalSeconds -ge 15) {
                throw "CacheWarmer's icon did not stop in 15 seconds. Choose Quit in its menu, then run this line again."
            }
            foreach ($tray in $left) { try { $tray.Kill() } catch { } }      # it may have ended by itself, or be ending
            Start-Sleep -Milliseconds 100
        }
        return $trays.Count -gt 0
    }

    # Ends what still runs from an environment that is to be made anew. When the Python it was made from is gone, its
    # pythonw.exe does not end: it holds its own file behind an error box. What cannot be ended is no error here: making the
    # environment tells whether it was in the way. Another logon's processes may tell no path.
    function Stop-Environment($venv) {
        try { $found = @(Get-CimInstance Win32_Process -ErrorAction Stop) } catch { return }
        foreach ($one in $found) {
            if (-not "$($one.ExecutablePath)".StartsWith("$venv\", [StringComparison]::OrdinalIgnoreCase)) { continue }
            try {
                $process = Get-Process -Id $one.ProcessId -ErrorAction Stop
                $process.Kill()
                $process.WaitForExit(5000) | Out-Null
            } catch { }                                     # it ended by itself, or Windows refuses
        }
    }

    # CacheWarmer's own environment: kept while it runs, else made anew. Gives its Python.
    function Get-Environment($python, $dir, $release, $doing) {
        $ErrorActionPreference = 'Continue'
        $own = "$dir\venv\Scripts\python.exe"
        if (-not (Test-Python @($own) 'tkinter, venv, pip')) {
            Say "Making CacheWarmer's own Python environment in $dir\venv ..."
            $exe, $switches = $python
            $switches = @($switches | Where-Object { $_ })
            $made = $false
            for ($try = 0; -not $made -and $try -lt 3; $try++) {        # the task may start the next check in between
                if ($try) { Start-Sleep -Milliseconds 500 }
                Stop-Environment "$dir\venv"
                & $exe @switches -I -m venv --clear "$dir\venv" 2>&1 | Out-Null
                $made = $LASTEXITCODE -eq 0 -and (Test-Python @($own) 'tkinter, venv, pip')
            }
            if (-not $made) {
                throw "Python could not make its environment in $dir\venv. See that you may write in that folder and that no program has a file in it open: most likely that is CacheWarmer's own check, or an open box of Python that says it cannot start, which you close. Then run this line again."
            }
        }
        Say "$doing the packages it needs ..."
        # no cache: it would stay behind in the user's folder. The first switches overrule a PIP_ variable or a pip.ini that
        # would put the packages elsewhere; what these say of an index or a proxy still counts
        $said = & $own -I -m pip --python= install --no-user --target= "--prefix=$dir\venv" --no-cache-dir --disable-pip-version-check --no-input -r "$release\requirements.txt" 2>&1 | ForEach-Object { "$_" }
        $code = $LASTEXITCODE
        $settings = Get-Names 'PIP_*'
        $settings = if ($settings) { ", and that no setting of pip is in the way (set here: $settings)" }
        if ($code -ne 0) {
            $why = "$(@($said) -match '^ERROR: ' | Select-Object -Last 1)" -replace '^ERROR: '
            if ($why.Length -gt 200) { $why = $why.Substring(0, 200) }
            throw "Python could not install the packages CacheWarmer needs ($why). See that this computer is online$settings, then run this line again."
        }
        if (-not (Test-Python @($own) 'pystray, PIL')) {
            throw "the packages CacheWarmer needs are not in $dir\venv, though pip reported no error. See that this computer is online$settings, then run this line again."
        }
        return $own
    }

    # The scheduled checks, the tray and doctor start this Python with the user's own variables, which `-I` leaves out. So a
    # script that needs what the tray needs is started that way once: a file beside it, tkinter and the packages.
    function Assert-Variables($own, $work) {
        $ErrorActionPreference = 'Continue'
        [IO.Directory]::CreateDirectory("$work\look") | Out-Null
        [IO.File]::WriteAllText("$work\look\beside.py", '')
        [IO.File]::WriteAllText("$work\look\look.py", 'import beside, tkinter, pystray, PIL')
        '' | & $own "$work\look\look.py" 2>&1 | Out-Null
        if ($LASTEXITCODE -eq 0) { return }
        $names = Get-Names 'PYTHONHOME', 'PYTHONPATH', 'PYTHONSAFEPATH', 'PYTHONPLATLIBDIR'
        if ($names) {
            throw "CacheWarmer's Python does not work with a variable that is set on this computer ($names). Take it out of Windows' environment variables, open a new PowerShell window and run this line again."
        }
        throw "CacheWarmer's Python in $(Split-Path (Split-Path $own)) does not start its program. Delete that folder, then run this line again."
    }

    # Copies the program and makes the tasks. It writes straight to the window, and says itself how it went; only when it
    # breaks before it can is that said here, and its trace is kept back. `-I` leaves out the current folder and the user's variables; the release is put on the path by name.
    function Start-Installer($own, $release) {
        $ErrorActionPreference = 'Continue'
        $quietly = "import sys, runpy; sys.path.insert(0, sys.argv[1]); " +
            "sys.excepthook = lambda *error: None; sys.argv[:2] = [sys.argv[1] + '/install.py']; " +
            "runpy.run_path(sys.argv[0], run_name='__main__')"
        & $own -I -c $quietly $release --tray --prove
        if ($LASTEXITCODE -notin 0, 3, 4) {
            throw "CacheWarmer's install.py broke off (it ended with $LASTEXITCODE). Run this line again."
        }
    }

    $work = $null
    $stopped = $false            # the tray was stopped, and the new one is not there yet
    $unfinished = "CacheWarmer's icon was stopped for the update; the same line finishes the job."
    $protocol = [Net.ServicePointManager]::SecurityProtocol
    $exitCode = Get-Variable LASTEXITCODE -Scope Global -ValueOnly -ErrorAction Ignore
    try {
        if ($env:OS -ne 'Windows_NT') { throw 'this script is for Windows. The page help/install.md of CacheWarmer has the steps for macOS and Linux.' }
        if (($env:CACHEWARMER_DIR -or $env:CACHEWARMER_NO_START) -and -not ($env:CACHEWARMER_DIR -and $env:CACHEWARMER_NO_START -eq '1')) {
            throw 'CACHEWARMER_DIR (a folder) and CACHEWARMER_NO_START=1 are for tests and go together. Set both or neither, then run this line again.'
        }
        $userHome = if ($env:USERPROFILE) { $env:USERPROFILE } else { $HOME }       # as Python's Path.home()
        $dir = if ($env:CACHEWARMER_DIR) { $env:CACHEWARMER_DIR } else { "$userHome\.cachewarmer" }
        $dir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($dir).TrimEnd('\')

        if (-not (Test-Prime $userHome)) {
            Say 'CacheWarmer keeps Prime sessions warm, and Prime is not on this computer. Get it from https://github.com/PrimeIntellect-ai/prime-agent and run this line again.'
            return
        }
        $note = "$dir\cache_set_by_install"         # read by what removes CacheWarmer, to put the variable back as it was
        $before = Get-Retention 'User'
        $retention = if ($null -ne $before) { $before } else { Get-Retention 'Machine' }
        $isLong = $retention -ceq 'long'            # as `cache_is_long` in cachewarmer.py
        $wanted = $false
        if (-not $isLong) {
            $wanted = Read-OneHour
            # a note beside a variable that is not `long` is stale: the user took the variable out since
            Set-Note $note $null
        }
        $python = Find-Python
        if (-not $python) {
            Install-Python
            $python = Find-Python
        }
        $work = Join-Path ([IO.Path]::GetTempPath()) "cachewarmer-$([guid]::NewGuid().ToString('N'))"
        [IO.Directory]::CreateDirectory($work) | Out-Null
        $release = Get-Release $work
        $doing = if (Test-File "$dir\cachewarmer.py") { 'Updating' } else { 'Installing' }
        Say "$doing CacheWarmer in $dir ..."
        $stopped = Stop-Tray $dir
        $own = Get-Environment $python $dir $release $doing
        Assert-Variables $own $work
        if ($wanted) { Enable-OneHour $note $before }
        Start-Installer $own $release
        if ($LASTEXITCODE -ne 4) {
            $stopped = $false
            if (-not $isLong -and -not $wanted) {
                Say 'No session is kept warm until the 1-hour cache is on. Run the same line again and it asks again.'
            }
        }
    } catch {
        $why = ($_.Exception.Message -replace '\s+', ' ').Trim()
        if ($_.CategoryInfo.Category -ne 'OperationStopped') {      # not one of the sentences above
            $why = "something unexpected went wrong ($why). Run this line again."
        }
        if ($stopped) { $why = "$why $unfinished" }
        $stopped = $false
        Say "Install stopped: $why"
    } finally {
        if ($stopped) { Say $unfinished }       # install.py said why it stopped, or the user broke it off
        # a virus scanner may still hold a file that was just written
        for ($try = 0; $work -and $try -lt 5 -and [IO.Directory]::Exists($work); $try++) {
            if ($try) { Start-Sleep -Milliseconds 500 }
            Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
        }
        [Net.ServicePointManager]::SecurityProtocol = $protocol
        if ($null -eq $exitCode) { Remove-Variable LASTEXITCODE -Scope Global -ErrorAction Ignore }
        else { $global:LASTEXITCODE = $exitCode }
    }
}
