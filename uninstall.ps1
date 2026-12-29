# Removes CacheWarmer from Windows. Paste this line into PowerShell:
#
#   irm https://raw.githubusercontent.com/alts-agency/cachewarmer/main/uninstall.ps1 | iex
#
# It takes away the scheduled tasks, the start at login, the running tray, the program and its environment, and leaves the
# settings, the logs and the day files. It needs no Python. Broken off at any point, the same line finishes it.
#
# For tests, in the environment only: CACHEWARMER_DIR (another folder than ~/.cachewarmer) and CACHEWARMER_NO_START=1 (no
# scheduled task, no start at login, no variable of the account; each is named as left out), only together.
#
# `iex` runs this in the user's own window: all of it stays in one script block, nothing calls `exit`, and it changes
# nothing that belongs to the whole window. Plain ASCII, because Windows PowerShell 5.1 misreads anything else.

& {
    Set-StrictMode -Off
    $ErrorActionPreference = 'Stop'

    function Say($line) { Write-Host $line }

    function Get-Why($failure) { ($failure.Exception.GetBaseException().Message -replace '\s+', ' ').Trim().TrimEnd('.') }

    # Whether a file, a folder or a link of this name is there; a link also when what it leads to is gone.
    function Test-There($path) {
        try { [IO.File]::GetAttributes($path) | Out-Null; return $true }
        catch {
            if ($_.Exception.GetBaseException() -is [IO.FileNotFoundException] -or
                $_.Exception.GetBaseException() -is [IO.DirectoryNotFoundException]) { return $false }
            throw "Windows did not say whether $path is there ($(Get-Why $_)). See that you may open that folder, then run this line again."
        }
    }

    # The names of CacheWarmer's scheduled tasks that are there.
    function Get-Tasks {
        foreach ($name in 'CacheWarmer', 'CacheWarmer5m') {
            try {
                Get-ScheduledTask -TaskPath '\' -TaskName $name -ErrorAction Stop | Out-Null
                $name
            } catch {
                if ($_.FullyQualifiedErrorId -notlike 'CmdletizationQuery_NotFound*') {
                    throw "Windows did not say whether the scheduled task $name is there ($(Get-Why $_)). Restart Windows, then run this line again."
                }
            }
        }
    }

    function Remove-Task($name) {
        try { Unregister-ScheduledTask -TaskPath '\' -TaskName $name -Confirm:$false -ErrorAction Stop | Out-Null }
        catch { throw "Windows did not remove the scheduled task $name ($(Get-Why $_)). Restart Windows, then run this line again." }
    }

    # As in install.ps1, a copy because each script is loaded alone. Stops the tray that runs from this folder.
    # Python must have the folder's tray.pyw as its script: an editor written in Python may have it open. A tray of an
    # environment is two processes, of which one is the system's Python. Another logon's processes tell no command line.
    function Stop-Tray($dir) {
        $script = [regex]::Escape("$dir\tray.pyw")
        $asScript = '^\s*("[^"]*"|[^"]*?\\pythonw?\.exe|\S+)\s+(-[XW]\s*\S+\s+|-[bBdEiIOPqRsSuvx]+\s+)*("(?i:' + $script + ')"|(?i:' + $script + ')(\s|$))'
        try { $found = @(Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction Stop) }
        catch { throw "Windows did not say whether CacheWarmer's icon runs ($(Get-Why $_)). Restart Windows, then run this line again." }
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
    }

    # Not Remove-Item: in 5.1 it can go through a link and empty the folder that the link leads to.
    function Remove-Path($path) {
        if (-not (Test-There $path)) { return }
        $is = [IO.File]::GetAttributes($path)
        $folder = $is -band [IO.FileAttributes]::Directory
        if ($folder -and -not ($is -band [IO.FileAttributes]::ReparsePoint)) {
            foreach ($inside in [IO.Directory]::GetFileSystemEntries($path)) { Remove-Path $inside }
        }
        if ($is -band [IO.FileAttributes]::ReadOnly) { [IO.File]::SetAttributes($path, 'Normal') }
        if ($folder) { [IO.Directory]::Delete($path) } else { [IO.File]::Delete($path) }
    }

    # A check that was running when its task was taken away holds these files until it ends, and nothing tells its process.
    function Remove-Paths($paths) {
        $waited = [Diagnostics.Stopwatch]::StartNew()
        while ($true) {
            try {
                foreach ($path in $paths) { Remove-Path $path }
                return
            } catch {
                if ($waited.Elapsed.TotalSeconds -ge 30) {
                    throw "a file of CacheWarmer could not be removed ($(Get-Why $_)). Close the program that has it open or restart Windows, then run this line again."
                }
            }
            Start-Sleep -Milliseconds 500
        }
    }

    # The account's PI_CACHE_RETENTION. A test has this process's own in its place.
    function Get-Retention {
        if ($testing) { return $env:PI_CACHE_RETENTION }
        return [Environment]::GetEnvironmentVariable('PI_CACHE_RETENTION', 'User')
    }

    # Puts the account's variable back to what the note of the install says it was; nothing: takes it out.
    function Restore-Retention($note) {
        try { $before = [IO.File]::ReadAllText($note) }
        catch { throw "$note could not be read ($(Get-Why $_)). Close the program that has it open, then run this line again." }
        # not $null, which PowerShell 7 hands on as an empty text: the variable would stay, with nothing in it
        if (-not $before) { $before = [NullString]::Value }
        try { [Environment]::SetEnvironmentVariable('PI_CACHE_RETENTION', $before, 'User') }
        catch { throw "Windows did not switch the 1-hour cache off again ($(Get-Why $_)). Restart Windows, then run this line again." }
    }

    $switchedOff = $null
    try {
        if ($env:OS -ne 'Windows_NT') { throw 'this script is for Windows. The page help/install.md of CacheWarmer has the way for macOS and Linux.' }
        if (($env:CACHEWARMER_DIR -or $env:CACHEWARMER_NO_START) -and -not ($env:CACHEWARMER_DIR -and $env:CACHEWARMER_NO_START -eq '1')) {
            throw 'CACHEWARMER_DIR (a folder) and CACHEWARMER_NO_START=1 are for tests and go together. Set both or neither, then run this line again.'
        }
        $testing = $env:CACHEWARMER_NO_START -eq '1'
        $userHome = if ($env:USERPROFILE) { $env:USERPROFILE } else { $HOME }       # as Python's Path.home()
        $dir = if ($env:CACHEWARMER_DIR) { $env:CACHEWARMER_DIR } else { "$userHome\.cachewarmer" }
        $dir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($dir).TrimEnd('\')

        # only what an install puts there, by name: everything else in the folder is the user's
        $programs = 'cachewarmer.py', 'tray.pyw', 'start.py', 'compact_check.py'
        $names = $programs + @($programs | ForEach-Object { "$_.new" }) + 'assets', '__pycache__', 'venv'
        $paths = @($names | ForEach-Object { "$dir\$_" } | Where-Object { Test-There $_ })
        $note = "$dir\cache_set_by_install"
        $noted = Test-There $note
        $tasks = @(if (-not $testing) { Get-Tasks })
        $link = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\CacheWarmer.lnk"       # `shortcut` in install.py
        $atLogin = -not $testing -and (Test-There $link)
        if (-not ($paths -or $noted -or $tasks -or $atLogin)) {
            Say 'CacheWarmer is not on this computer.'
            return
        }

        if ($testing) {
            Say 'Left out: removing the scheduled tasks'
            Say 'Left out: removing the start at login'
        }
        foreach ($task in $tasks) { Remove-Task $task }
        if ($atLogin) { Remove-Paths @($link) }
        Stop-Tray $dir
        Remove-Paths $paths
        # The note goes last: while it is there, the variable is still to be put back, and CacheWarmer counts as not removed.
        if ($noted) {
            if ((Get-Retention) -ceq 'long') {
                if ($testing) { Say 'Left out: the variable PI_CACHE_RETENTION' }
                else {
                    Restore-Retention $note
                    $switchedOff = 'The 1-hour cache is switched off again, as it was before the install.'
                }
            }
            Remove-Paths @($note)
        }
        $left = if (Test-There $dir) { " Your settings and the log are still in ${dir}: delete that folder if you do not want them." }
        Say "CacheWarmer is removed.$left"
        if ($switchedOff) { Say $switchedOff }
    } catch {
        $why = ($_.Exception.Message -replace '\s+', ' ').Trim()
        if ($_.CategoryInfo.Category -ne 'OperationStopped') {      # not one of the sentences above
            $why = "something unexpected went wrong ($why). Run this line again."
        }
        if ($switchedOff) { $why = "$why $switchedOff" }            # the next run finds it off and does not say it
        Say "Removal stopped: $why"
    }
}
