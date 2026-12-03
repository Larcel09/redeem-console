param(
    [string]$cn = '',
    [int]$maxAttempts = 30,
    [double]$interval = 0.5,
    [double]$submitDelay = 0.8,
    [string]$sn = '',
    [string]$model = '',
    [string]$couponMatch = 'Gemini|Google[_\s-]*AI[_\s-]*(Pro|Plus)',
    [int]$maxMissingTarget = 20,
    [double]$maxBackoff = 30.0,
    [int]$maxBackendFail = 10
)
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$logPath = Join-Path $PSScriptRoot 'redeem_loop.log'
$stopFile = Join-Path $PSScriptRoot 'redeem.stop'
$pidFile = Join-Path $PSScriptRoot 'redeem.pid'
$configPath = Join-Path $PSScriptRoot 'daemon_config.json'
$sleepMs = [Math]::Max(100, [int]($interval * 1000))
$maxBackoffMs = if ($maxBackoff -gt 0) { [Math]::Max($sleepMs, [int]($maxBackoff * 1000)) } else { $sleepMs }
$infinite = ($maxAttempts -le 0)
$asusLogDir = Join-Path $env:LOCALAPPDATA 'Packages\B9ECED6F.ASUSPCAssistant_qmba6cd70vzyy\LocalState\log'
$utf8NoBom = New-Object System.Text.UTF8Encoding $false

function Write-Log([string]$msg) {
    $line = '[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $msg
    try {
        if (Test-Path $logPath) {
            if ((Get-Item $logPath).Length -gt 2MB) {
                Remove-Item -Force ($logPath + '.old') -ErrorAction SilentlyContinue
                Move-Item -Force $logPath ($logPath + '.old')
            }
        }
    } catch {}
    for ($w = 0; $w -lt 3; $w++) {
        try {
            [IO.File]::AppendAllText($logPath, $line + [Environment]::NewLine, $utf8NoBom)
            break
        } catch {
            Start-Sleep -Milliseconds 15
        }
    }
    Write-Host $line
}

if (-not ('RedeemWin32' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public static class RedeemWin32 {
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")]
    public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

    [DllImport("user32.dll")]
    public static extern bool IsWindowVisible(IntPtr hWnd);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);

    [DllImport("user32.dll")]
    public static extern IntPtr GetThreadDesktop(uint dwThreadId);

    [DllImport("kernel32.dll")]
    public static extern uint GetCurrentThreadId();

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern bool GetUserObjectInformationW(IntPtr hObj, int nIndex, StringBuilder pvInfo, int nLength, out int lpnLengthNeeded);

    public static IntPtr[] FindTopWindowsForPids(uint[] targetPids) {
        var pidSet = new HashSet<uint>(targetPids ?? new uint[0]);
        var visible = new List<IntPtr>();
        var hidden = new List<IntPtr>();
        EnumWindows((hWnd, lParam) => {
            uint pid;
            GetWindowThreadProcessId(hWnd, out pid);
            if (!pidSet.Contains(pid)) return true;
            if (IsWindowVisible(hWnd)) {
                visible.Add(hWnd);
            } else {
                var sb = new StringBuilder(128);
                if (GetWindowText(hWnd, sb, sb.Capacity) > 0) {
                    hidden.Add(hWnd);
                }
            }
            return true;
        }, IntPtr.Zero);
        visible.AddRange(hidden);
        return visible.ToArray();
    }

    public static string GetCurrentDesktopName() {
        try {
            IntPtr desk = GetThreadDesktop(GetCurrentThreadId());
            var sb = new StringBuilder(256);
            int needed = 0;
            if (GetUserObjectInformationW(desk, 2, sb, sb.Capacity, out needed)) {
                return sb.ToString();
            }
        } catch {}
        return "";
    }
}
'@
}

$script:LastWindowLookupErrors = @()

function Get-MyAsusWindowFromCandidates($handles, [scriptblock]$fromHandle, [scriptblock]$fallbackWindow = $null, $fallbackLookups = $null) {
    $script:LastWindowLookupErrors = @()
    foreach ($h in @($handles)) {
        if ($null -eq $h -or $h -eq [IntPtr]::Zero) { continue }
        try {
            $el = & $fromHandle $h
            if ($el) { return $el }
        } catch {
            $script:LastWindowLookupErrors += ("FromHandle($h): $($_.Exception.Message)")
        }
    }
    $lookups = @()
    if ($fallbackLookups) { $lookups += @($fallbackLookups) }
    if ($fallbackWindow) { $lookups += $fallbackWindow }
    foreach ($fn in $lookups) {
        if (-not $fn) { continue }
        try {
            $el = & $fn
            if ($el) { return $el }
        } catch {
            $script:LastWindowLookupErrors += ("Fallback: $($_.Exception.Message)")
        }
    }
    return $null
}

function Get-MyAsusWindow {
    $procs = @(Get-Process AsusMyASUS -ErrorAction SilentlyContinue)
    if ($procs.Count -eq 0) { return $null }
    $pids = @($procs | ForEach-Object { [uint32]$_.Id })
    $handles = @($procs | ForEach-Object { $_.MainWindowHandle })
    $fromHandle = {
        param($h)
        [System.Windows.Automation.AutomationElement]::FromHandle($h)
    }
    $byPidUia = {
        $root = [System.Windows.Automation.AutomationElement]::RootElement
        if (-not $root) { return $null }
        foreach ($pidVal in $pids) {
            $cond = New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::ProcessIdProperty, [int]$pidVal)
            $found = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $cond)
            if ($found) { return $found }
        }
        return $null
    }
    $byEnumWindows = {
        $hwnds = [RedeemWin32]::FindTopWindowsForPids($pids)
        foreach ($hw in @($hwnds)) {
            if ($null -eq $hw -or $hw -eq [IntPtr]::Zero) { continue }
            try {
                $el = [System.Windows.Automation.AutomationElement]::FromHandle($hw)
                if ($el) { return $el }
            } catch {
                $script:LastWindowLookupErrors += ("EnumWindows($hw): $($_.Exception.Message)")
            }
        }
        return $null
    }
    $byNameUia = {
        $root = [System.Windows.Automation.AutomationElement]::RootElement
        if (-not $root) { return $null }
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::NameProperty, 'MyASUS')
        return $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $cond)
    }
    return Get-MyAsusWindowFromCandidates -handles $handles -fromHandle $fromHandle -fallbackLookups @($byPidUia, $byEnumWindows, $byNameUia)
}

function Get-MyAsusWindowDiagnostics($runningProcs) {
    $procInfo = @($runningProcs | ForEach-Object { "pid=$($_.Id),hwnd=$($_.MainWindowHandle),sess=$($_.SessionId),title='$($_.MainWindowTitle)'" }) -join '; '
    $selfSess = try { [System.Diagnostics.Process]::GetCurrentProcess().SessionId } catch { -1 }
    $desk = try { [RedeemWin32]::GetCurrentDesktopName() } catch { '' }
    $rootCount = -1
    try {
        $root = [System.Windows.Automation.AutomationElement]::RootElement
        if ($root) {
            $rootCount = $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition).Count
        }
    } catch {}
    $errs = if ($script:LastWindowLookupErrors.Count -gt 0) { "; errs=[$($script:LastWindowLookupErrors -join ' | ')]" } else { '' }
    return "worker_sess=$selfSess desktop='$desk' root_windows=$rootCount procs=[$procInfo]$errs"
}

function Find-ById($win, [string]$id) {
    if (-not $win) { return $null }
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $id)
    return $win.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
}

function Find-ByName($win, [string]$name) {
    if (-not $win) { return $null }
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::NameProperty, $name)
    return $win.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
}

function Invoke-El($el) {
    $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
}

function Find-All-ByControlType($win, $controlType) {
    $result = @()
    if (-not $win) { return $result }
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $controlType)
    $all = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
    for ($i = 0; $i -lt $all.Count; $i++) {
        $result += $all.Item($i)
    }
    return $result
}

function Find-TargetCouponItem($win, [string]$pattern) {
    $items = Find-All-ByControlType $win ([System.Windows.Automation.ControlType]::ListItem)
    foreach ($it in $items) {
        $n = $it.Current.Name
        if (-not $n) { continue }
        if ($n -match $pattern -and $n -notmatch 'Premium Care|APCHOLIDAYS|WEP') {
            return $it
        }
    }
    return $null
}

function Get-CouponListNames($win) {
    $names = @()
    $items = Find-All-ByControlType $win ([System.Windows.Automation.ControlType]::ListItem)
    foreach ($it in $items) {
        $n = $it.Current.Name
        if ($n) { $names += $n }
    }
    return ,$names
}

function Select-El($el) {
    if (-not $el) { return $false }
    try {
        $sel = $el.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern)
        $sel.Select()
        return $true
    } catch {}
    try { Invoke-El $el; return $true } catch { return $false }
}

function Get-VisibleNames($win) {
    $names = @()
    if (-not $win) { return $names }
    $all = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.Condition]::TrueCondition)
    for ($i = 0; $i -lt $all.Count; $i++) {
        $n = $all.Item($i).Current.Name
        if ($n) { $names += $n }
    }
    return $names
}

function Sleep-Stoppable([int]$ms) {
    $left = [Math]::Max(0, $ms)
    while ($left -gt 0) {
        if (Test-Path $stopFile) { return $false }
        $step = [Math]::Min(200, $left)
        Start-Sleep -Milliseconds $step
        $left -= $step
    }
    return -not (Test-Path $stopFile)
}

function Classify-AsusApiLines($lines, [datetime]$since) {
    # Note: \u672a\u627e\u5230 JSON matches MyASUS AsusApi_*.log's literal non-JSON error marker.
    $cutoff = $since.AddSeconds(-2)
    $best = ''
    $bestRank = 0
    foreach ($line in $lines) {
        if (-not $line) { continue }
        if ($line -match '^\[(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2})(?:\.\d+)?') {
            try {
                $ts = [datetime]::ParseExact($Matches[1], 'yyyy/MM/dd HH:mm:ss', [System.Globalization.CultureInfo]::InvariantCulture)
                if ($ts -lt $cutoff) { continue }
            } catch {}
        }
        $cand = ''
        $rank = 0
        if ($line -match 'MemberToken.*(\b429\b|Rate limit)') {
            $cand = 'MemberToken 429 rate-limit'; $rank = 50
        } elseif ($line -match 'CommonRedeem.*(\b429\b|Rate limit)') {
            $cand = 'CommonRedeem 429 rate-limit'; $rank = 40
        } elseif ($line -match 'MemberToken\s*:.*(0x83750007|Invalid JSON string)') {
            $cand = 'MemberToken non-JSON/rate-limit (0x83750007)'; $rank = 35
        } elseif ($line -match 'MemberToken\s*:.*(0x83750009|JSON value not found)') {
            $cand = 'MemberToken missing JSON field (0x83750009)'; $rank = 34
        } elseif ($line -match 'MemberToken\s*:.*(An error occurred while sending the request|HttpRequestException|WebException|timed out|timeout|operation was canceled)') {
            $cand = 'MemberToken backend/network error'; $rank = 32
        } elseif ($line -match 'MemberToken\s*:.*(\u672a\u627e\u5230 JSON|JSON not found|GetMemberToken failed|Unknown error|Exception|\berror\b|failed)') {
            $cand = 'MemberToken non-JSON/rate-limit'; $rank = 30
        } elseif ($line -match 'CommonRedeem\s*:.*GetMemberToken failed') {
            $cand = 'CommonRedeem GetMemberToken failed'; $rank = 20
        } elseif ($line -match 'CommonRedeem\s*:.*(0x83750007|Invalid JSON string)') {
            $cand = 'CommonRedeem backend non-JSON (0x83750007)'; $rank = 15
        } elseif ($line -match 'CommonRedeem\s*:.*(0x83750009|JSON value not found)') {
            $cand = 'CommonRedeem missing JSON field (0x83750009)'; $rank = 14
        } elseif ($line -match 'CommonRedeem\s*:.*(An error occurred while sending the request|HttpRequestException|WebException|timed out|timeout|operation was canceled)') {
            $cand = 'CommonRedeem backend/network error'; $rank = 12
        } elseif ($line -match 'CommonRedeem\s*:.*(\u672a\u627e\u5230 JSON|JSON not found|Exception|Unknown error)') {
            $cand = 'CommonRedeem backend non-JSON'; $rank = 10
        }
        if ($rank -gt $bestRank) {
            $best = $cand
            $bestRank = $rank
        }
    }
    return $best
}

function Get-RecentApiHint(
    [datetime]$since,
    [string]$logDir = $asusLogDir,
    [int]$tailLines = 100
) {
    try {
        if ([string]::IsNullOrWhiteSpace($logDir) -or -not (Test-Path -LiteralPath $logDir)) { return '' }
        $alog = Get-ChildItem -LiteralPath $logDir -Filter 'AsusApi_*.log' -File -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if (-not $alog) { return '' }
        $count = [Math]::Max(1, $tailLines)
        $tail = Get-Content -LiteralPath $alog.FullName -Tail $count -Encoding UTF8 -ErrorAction SilentlyContinue
        return Classify-AsusApiLines $tail $since
    } catch {
        return ''
    }
}

function Test-IsBackendFailure([string]$apiHint = '', [string]$result = '') {
    if ($apiHint -and $apiHint -match 'MemberToken|CommonRedeem|429|rate-limit|0x83750007|0x83750009') {
        return $true
    }
    if ($result -and $result -match 'backend|429|Rate limit|0x83750007|0x83750009') {
        return $true
    }
    return $false
}

function Test-IsFatalRedeemError([string]$result = '') {
    if ([string]::IsNullOrWhiteSpace($result)) {
        return $false
    }
    if ($result -match 'Check number error|Invalid check number|already (?:been )?redeemed|has been redeemed|(?:coupon|code|promotion|event)\s+(?:has\s+)?expired|(?:promotion|event)\s+has\s+ended') {
        return $true
    }
    return $false
}

function Get-BackoffMs(
    [int]$sleepMs,
    [int]$maxBackoffMs,
    [int]$consecFail,
    [string]$apiHint = '',
    [double]$jitterRatio = 0.0
) {
    $baseSleep = [Math]::Max(100, $sleepMs)
    $capMs = [Math]::Max($baseSleep, $maxBackoffMs)
    if ($consecFail -le 0 -or $capMs -le $baseSleep) {
        return $baseSleep
    }

    $waitMs = $baseSleep
    $isRateLimit = ($apiHint -and $apiHint -match 'MemberToken|429|rate-limit|0x83750007|0x83750009')
    if ($isRateLimit) {
        $mult = [Math]::Pow(2, [Math]::Min($consecFail, 4))
        $floorBase = [Math]::Max(2500, $baseSleep)
        $waitMs = [Math]::Min($capMs, [int]($floorBase * $mult))
    } elseif ($consecFail -ge 2) {
        $waitMs = [Math]::Min($capMs, [int]($baseSleep * (1 + 0.5 * ($consecFail - 1))))
    }

    if ($jitterRatio -gt 0.0 -and $waitMs -gt $baseSleep) {
        $r = [Math]::Min(0.5, [Math]::Max(0.0, $jitterRatio))
        $factor = (1.0 - $r) + ((Get-Random -Minimum 0.0 -Maximum 1.0) * (2.0 * $r))
        $jittered = [int][Math]::Round($waitMs * $factor)
        $waitMs = [Math]::Min($capMs, [Math]::Max($baseSleep, $jittered))
    }

    return $waitMs
}

function Clear-StaleStopFile([string]$path, [datetime]$processStartUtc) {
    if ([string]::IsNullOrWhiteSpace($path) -or -not (Test-Path -LiteralPath $path)) {
        return $false
    }
    try {
        $item = Get-Item -LiteralPath $path -ErrorAction SilentlyContinue
        if (-not $item) { return $false }
        $startUtc = if ($processStartUtc.Kind -eq [System.DateTimeKind]::Local) {
            $processStartUtc.ToUniversalTime()
        } else {
            $processStartUtc
        }
        $cutoffUtc = $startUtc.AddSeconds(-1)
        if ($item.LastWriteTimeUtc -lt $cutoffUtc) {
            Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
            return (-not (Test-Path -LiteralPath $path))
        }
        return $false
    } catch {
        return $false
    }
}

function Select-ActivationUrl([string]$clipText, [string]$preClipText) {
    if ([string]::IsNullOrWhiteSpace($clipText)) { return $null }
    if ($clipText -eq $preClipText -and $preClipText -match 'https?://[^\s"'']+') {
        return $null
    }
    if ($clipText -match 'https?://[^\s"''<>]+') {
        return $Matches[0]
    }
    return $null
}

function Dismiss-ModalDialog($win) {
    if (-not $win) { return $false }
    foreach ($id in @('OKBtn', 'CancelBtn')) {
        $btn = Find-ById $win $id
        if ($btn) {
            try { Invoke-El $btn; return $true } catch {}
        }
    }
    $cancel = Find-ByName $win 'Cancel'
    if ($cancel) {
        try { Invoke-El $cancel; return $true } catch {}
    }
    return $false
}

function Get-FailureDialogText(
    $initialNames,
    [scriptblock]$refreshNames = $null,
    [string]$selectedName = '',
    [int]$maxRetries = 3,
    [int]$retryDelayMs = 80
) {
    $errPattern = 'Redemption failed|Can''t redeem|backend|Error message|Check number|Please try again|invalid|failed|expired|already|error'
    $ignoreRe = '^(OK|Confirm|Cancel|Close|Submit|Send|Back|Home|Device Settings|System Diagnosis|System Update|My ASUS Devices|Message Center|Recommended|Customer Support|Settings|User Center|User Center Selected|Member exclusive coupons|Redeem NOW!?)$'
    $trimmedSelected = (($selectedName -replace '\s+', ' ').Trim())

    $names = @($initialNames)
    $errHits = @($names | Where-Object { $_ -and $_ -match $errPattern } | ForEach-Object { ($_ -replace '\s+', ' ').Trim() } | Where-Object { $_ } | Select-Object -Unique)

    if ($errHits.Count -eq 0 -and $refreshNames -and $maxRetries -gt 0) {
        for ($r = 0; $r -lt $maxRetries; $r++) {
            if ($r -gt 0 -and $retryDelayMs -gt 0) {
                Start-Sleep -Milliseconds $retryDelayMs
            }
            try {
                $fresh = @(& $refreshNames)
                if ($fresh.Count -gt 0) {
                    $names = $fresh
                }
            } catch {}
            $errHits = @($names | Where-Object { $_ -and $_ -match $errPattern } | ForEach-Object { ($_ -replace '\s+', ' ').Trim() } | Where-Object { $_ } | Select-Object -Unique)
            if ($errHits.Count -gt 0) { break }
        }
    }

    if ($errHits.Count -eq 0) {
        $errHits = @(
            $names |
                ForEach-Object { ($_ -replace '\s+', ' ').Trim() } |
                Where-Object { $_ -and $_ -notmatch $ignoreRe -and (-not $trimmedSelected -or $_ -ne $trimmedSelected) } |
                Select-Object -Unique |
                Select-Object -Last 3
        )
    }

    return (($errHits | Select-Object -First 4) -join ' | ')
}

if ($MyInvocation.InvocationName -ne '.') {
    if ([string]::IsNullOrWhiteSpace($cn)) { Write-Error 'cn is required'; exit 1 }

    $workerMutex = New-Object System.Threading.Mutex($false, 'Local\MyASUS_Redeem_Worker')
    $hasMutex = $false
    try {
        $hasMutex = $workerMutex.WaitOne(0)
    } catch [System.Threading.AbandonedMutexException] {
        $hasMutex = $true
        Write-Log 'recovered abandoned worker mutex Local\MyASUS_Redeem_Worker'
    } catch {
        try { $workerMutex.Dispose() } catch {}
        throw
    }
    if (-not $hasMutex) {
        try { $workerMutex.Dispose() } catch {}
        Write-Log 'another redeem worker is already running (mutex Local\MyASUS_Redeem_Worker held); exiting'
        exit 2
    }

    try {
        $processStartUtc = try {
            [System.Diagnostics.Process]::GetCurrentProcess().StartTime.ToUniversalTime()
        } catch {
            [datetime]::UtcNow
        }
        [IO.File]::WriteAllText($pidFile, "$PID", $utf8NoBom)
        $clearedStop = Clear-StaleStopFile -path $stopFile -processStartUtc $processStartUtc
        Write-Log "=== redeem loop start sn=$sn model=$model cn=$cn interval=${interval}s submit=${submitDelay}s max=$maxAttempts maxBackendFail=$maxBackendFail ==="
        if ($clearedStop) {
            Write-Log 'cleared stale stop flag from previous run'
        } elseif (Test-Path -LiteralPath $stopFile) {
            Write-Log 'preserved fresh stop flag written near worker startup'
        }

        $success = $false
        $missingTarget = 0
        $consecFail = 0
        $consecBackendFail = 0
        try {
            for ($attempt = 1; $infinite -or $attempt -le $maxAttempts; $attempt++) {
                if (Test-Path $stopFile) { Write-Log 'stop flag detected'; break }

                if ($sn -or $model -or $cn) {
                    try {
                        if (Test-Path $configPath) {
                            $cfg = Get-Content $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
                            if ($sn -and $cfg.sn -ne $sn) { Write-Log "config SN changed to $($cfg.sn); stop"; break }
                            if ($model -and $cfg.model -ne $model) { Write-Log "config MODEL changed to $($cfg.model); stop"; break }
                            if ($cn -and $cfg.cn -ne $cn) { Write-Log "config CN changed to $($cfg.cn); stop"; break }
                        }
                    } catch {}
                }

                $win = Get-MyAsusWindow
                if (-not $win) {
                    $running = @(Get-Process AsusMyASUS -ErrorAction SilentlyContinue)
                    if ($running.Count -gt 0) {
                        $diag = Get-MyAsusWindowDiagnostics $running
                        Write-Log "MyASUS is running but its window is not accessible ($diag); open/restore MyASUS window in the same desktop session and retry; stop"
                    } else {
                        Write-Log 'MyASUS not running; stop'
                    }
                    break
                }

                $ok = Find-ById $win 'OKBtn'
                if ($ok) {
                    try { Invoke-El $ok; Write-Log 'dismissed previous dialog' } catch {}
                    Start-Sleep -Milliseconds 200
                    $win = Get-MyAsusWindow
                }

                $target = Find-TargetCouponItem $win $couponMatch
                if (-not $target) {
                    Write-Log 'target coupon missing, navigating to User Center -> coupons'
                    $uc = Find-ByName $win 'User Center'
                    if ($uc) { try { Invoke-El $uc } catch {} }
                    if (-not (Sleep-Stoppable 600)) { Write-Log 'stop flag detected'; break }
                    $win = Get-MyAsusWindow
                    $coupon = Find-ByName $win 'Member exclusive coupons'
                    if ($coupon) { try { Invoke-El $coupon } catch {} }
                    if (-not (Sleep-Stoppable 1800)) { Write-Log 'stop flag detected'; break }
                    $win = Get-MyAsusWindow
                    $target = Find-TargetCouponItem $win $couponMatch
                }
                if (-not $target) {
                    $visible = Get-CouponListNames $win
                    Write-Log ("attempt {0}: target coupon not found (match={1}); visible=[{2}]" -f $attempt, $couponMatch, ($visible -join ' | '))
                    $missingTarget++
                    if ($maxMissingTarget -gt 0 -and $missingTarget -ge $maxMissingTarget) {
                        Write-Log "target coupon missing $missingTarget times; stopping (no Gemini/Google AI coupon)"
                        break
                    }
                    if (-not (Sleep-Stoppable $sleepMs)) { Write-Log 'stop flag detected'; break }
                    continue
                }

                $missingTarget = 0
                $selectedName = ''
                try {
                    if (-not (Select-El $target)) { throw 'selection pattern rejected' }
                    $selectedName = $target.Current.Name
                    Write-Log "attempt ${attempt}: selected coupon $selectedName"
                } catch {
                    Write-Log "attempt ${attempt}: coupon select failed: $($_.Exception.Message)"
                    if (-not (Sleep-Stoppable $sleepMs)) { Write-Log 'stop flag detected'; break }
                    continue
                }
                if (-not (Sleep-Stoppable 600)) { Write-Log 'stop flag detected'; break }
                $win = Get-MyAsusWindow
                $redeem = Find-ById $win 'RedeemItemButton'
                if (-not $redeem) {
                    Write-Log "attempt ${attempt}: detail redeem button missing; wait"
                    if (-not (Sleep-Stoppable $sleepMs)) { Write-Log 'stop flag detected'; break }
                    continue
                }
                $redeemName = $redeem.Current.Name
                if ($redeemName -notmatch 'Redeem') {
                    Write-Log "attempt ${attempt}: detail button is '$redeemName', not Redeem NOW; wait"
                    if (-not (Sleep-Stoppable $sleepMs)) { Write-Log 'stop flag detected'; break }
                    continue
                }

                Write-Log "attempt ${attempt}: click $redeemName"
                try { Invoke-El $redeem } catch {
                    Write-Log "attempt ${attempt}: redeem click failed: $($_.Exception.Message)"
                    if (-not (Sleep-Stoppable $sleepMs)) { Write-Log 'stop flag detected'; break }
                    continue
                }

                $edit = $null
                for ($i = 0; $i -lt 50; $i++) {
                    if (Test-Path $stopFile) { break }
                    $win = Get-MyAsusWindow
                    $edit = Find-ById $win 'CnTF'
                    if ($edit) { break }
                    Start-Sleep -Milliseconds 100
                }
                if (Test-Path $stopFile) { Write-Log 'stop flag detected'; break }
                if (-not $edit) {
                    Write-Log "attempt ${attempt}: CN dialog not found"
                    if (-not (Sleep-Stoppable $sleepMs)) { Write-Log 'stop flag detected'; break }
                    continue
                }

                $readback = $null
                $cnOk = $false
                $submitWaitMs = [Math]::Max(100, [int]($submitDelay * 1000))
                for ($tryCn = 1; $tryCn -le 3; $tryCn++) {
                    try {
                        $vp = $edit.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
                        if ($tryCn -gt 1) {
                            $vp.SetValue('')
                            Start-Sleep -Milliseconds 80
                        }
                        $vp.SetValue($cn)
                        Start-Sleep -Milliseconds $(if ($tryCn -eq 1) { $submitWaitMs } else { 250 })
                        $readback = $vp.Current.Value
                        Write-Log "attempt ${attempt}: CN field readback='$readback' (try=$tryCn)"
                        if ($readback -eq $cn) {
                            $cnOk = $true
                            break
                        }
                    } catch {
                        Write-Log "attempt ${attempt}: set/read CN failed (try=$tryCn): $($_.Exception.Message)"
                    }
                }
                if (-not $cnOk) {
                    Write-Log "attempt ${attempt}: CN readback mismatch ('$readback' != '$cn'); aborting submit"
                    $win = Get-MyAsusWindow
                    if (Dismiss-ModalDialog $win) { Write-Log "attempt ${attempt}: dismissed CN dialog after mismatch" }
                    $consecFail++
                    if (-not (Sleep-Stoppable $sleepMs)) { Write-Log 'stop flag detected'; break }
                    continue
                }

                Start-Sleep -Milliseconds 100
                $send = $null
                for ($w = 0; $w -lt 10; $w++) {
                    $win = Get-MyAsusWindow
                    $send = Find-ById $win 'SubmitBtn'
                    if ($send -and $send.Current.IsEnabled) { break }
                    Start-Sleep -Milliseconds 100
                }
                if (-not $send) {
                    Write-Log "attempt ${attempt}: Send button not found"
                    if (-not (Sleep-Stoppable $sleepMs)) { Write-Log 'stop flag detected'; break }
                    continue
                }
                if (-not $send.Current.IsEnabled) {
                    Write-Log "attempt ${attempt}: Send button disabled (IsEnabled=False); aborting submit"
                    $win = Get-MyAsusWindow
                    if (Dismiss-ModalDialog $win) { Write-Log "attempt ${attempt}: dismissed CN dialog while Send disabled" }
                    $consecFail++
                    if (-not (Sleep-Stoppable $sleepMs)) { Write-Log 'stop flag detected'; break }
                    continue
                }

                $preClip = ''
                try { $preClip = [string](Get-Clipboard -Raw) } catch {}
                try {
                    Write-Log "attempt ${attempt}: send enabled=$($send.Current.IsEnabled)"
                    $submitAt = Get-Date
                    Invoke-El $send
                    Write-Log "attempt ${attempt}: submitted CN=$cn"
                } catch {
                    Write-Log "attempt ${attempt}: Send failed: $($_.Exception.Message)"
                    $win = Get-MyAsusWindow
                    Dismiss-ModalDialog $win | Out-Null
                    $consecFail++
                    if (-not (Sleep-Stoppable $sleepMs)) { Write-Log 'stop flag detected'; break }
                    continue
                }

                $result = 'timeout'
                for ($i = 0; $i -lt 60; $i++) {
                    if (Test-Path $stopFile) { $result = 'stopped'; break }
                    Start-Sleep -Milliseconds 100
                    $win = Get-MyAsusWindow
                    if (-not $win) { $result = 'process-gone'; break }
                    $names = Get-VisibleNames $win
                    $successHits = @($names | Where-Object { $_ -match 'successful|Success!|Success |Redeem code|redeem code|Congratulations|Open Google|Redemption complete' })
                    if ($successHits.Count -gt 0) {
                        $success = $true
                        $result = 'SUCCESS: ' + ($successHits -join ' | ')
                        break
                    }
                    $ok = Find-ById $win 'OKBtn'
                    if ($ok) {
                        $errText = Get-FailureDialogText -initialNames $names -refreshNames {
                            $wNow = Get-MyAsusWindow
                            if ($wNow) { return (Get-VisibleNames $wNow) }
                            return @()
                        } -selectedName $selectedName
                        $result = 'failed: ' + $errText
                        try { Invoke-El $ok; Write-Log "attempt ${attempt}: dismissed failure dialog" } catch {}
                        Start-Sleep -Milliseconds 150
                        break
                    }
                }
                Write-Log "attempt ${attempt}: $result"
                if ($success) {
                    try {
                        $actLink = $null
                        for ($k = 0; $k -lt 12; $k++) {
                            try {
                                $clip = [string](Get-Clipboard -Raw)
                                $actLink = Select-ActivationUrl $clip $preClip
                                if ($actLink) { break }
                            } catch {}
                            Start-Sleep -Milliseconds 300
                        }
                        if ($actLink) {
                            Write-Log "ACTIVATION_LINK=$actLink"
                            $safe = ($sn -replace '[^A-Za-z0-9_-]', '_')
                            if (-not $safe) { $safe = 'unknown' }
                            $linkFile = Join-Path $PSScriptRoot "activation_link_${safe}.txt"
                            [IO.File]::WriteAllText($linkFile, $actLink, $utf8NoBom)
                            Write-Log "saved activation link to $linkFile"
                        } else {
                            Write-Log 'ACTIVATION_LINK not found in clipboard'
                        }
                    } catch {
                        Write-Log "clipboard read failed: $($_.Exception.Message)"
                    }
                    Write-Log '=== SUCCESS detected; dumping UI and stopping ==='
                    $win = Get-MyAsusWindow
                    Get-VisibleNames $win | Where-Object { $_ -match 'Google|Redeem|Code|code|Link|link|Open|Success|success' } | ForEach-Object { Write-Log "  UI: $_" }
                    break
                }
                if ($result -eq 'stopped') { break }
                $waitMs = $sleepMs
                if ($result -like 'failed:*' -or $result -eq 'timeout') {
                    $consecFail++
                    $apiHint = Get-RecentApiHint $submitAt
                    if ($apiHint) {
                        Write-Log "attempt ${attempt}: api_hint=$apiHint"
                    }
                    if (Test-IsFatalRedeemError $result) {
                        Write-Log "stopping: non-retryable redemption error detected ($result); verify CN/SN or coupon status before retrying"
                        break
                    }
                    if (Test-IsBackendFailure $apiHint $result) {
                        $consecBackendFail++
                    } else {
                        $consecBackendFail = 0
                    }
                    if ($maxBackendFail -gt 0 -and $consecBackendFail -ge $maxBackendFail) {
                        Write-Log "stopping: ASUS backend/MemberToken failed $consecBackendFail times consecutively (last_hint='$apiHint'); wait and retry later"
                        break
                    }
                    if ($maxBackoff -gt 0) {
                        $waitMs = Get-BackoffMs -sleepMs $sleepMs -maxBackoffMs $maxBackoffMs -consecFail $consecFail -apiHint $apiHint -jitterRatio 0.15
                        if ($waitMs -gt $sleepMs) {
                            Write-Log ("attempt {0}: backoff {1:N1}s (consec_fail={2})" -f $attempt, ($waitMs / 1000.0), $consecFail)
                        }
                    }
                } else {
                    $consecFail = 0
                    $consecBackendFail = 0
                }
                if (-not (Sleep-Stoppable $waitMs)) { Write-Log 'stop flag detected'; break }
            }
        } catch {
            $errMsg = $_.Exception.Message
            $errType = $_.Exception.GetType().Name
            $lineInfo = ''
            if ($_.InvocationInfo -and $_.InvocationInfo.ScriptLineNumber) {
                $lineInfo = " (line $($_.InvocationInfo.ScriptLineNumber))"
            }
            Write-Log "UNHANDLED ERROR${lineInfo}: ${errType}: ${errMsg}"
        } finally {
            Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
            Write-Log '=== redeem loop end ==='
        }
    } finally {
        try { $workerMutex.ReleaseMutex() } catch {}
        try { $workerMutex.Dispose() } catch {}
    }
}
