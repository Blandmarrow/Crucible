# scripts\launcher.ps1 - Crucible Windows GUI launcher (WPF, PowerShell 5.1+)
# Shared by both Portable zip and Git installs. Launches manage.ps1 in the
# background with explicit checkbox consent (CRUCIBLE_GUI_MODE=1) and streams
# live output into the collapsible activity log.
# Strictly 7-bit ASCII (Windows PowerShell 5.1 reads UTF-8 without BOM as CP1252).

param(
    [switch]$SelfTest
)

$ErrorActionPreference = "Stop"

# WPF requires STA (Single-Threaded Apartment). Re-launch with -STA if needed.
if ([System.Threading.Thread]::CurrentThread.ApartmentState -ne "STA") {
    $psHost = (Get-Process -Id $PID).Path
    if (-not $psHost) { $psHost = "powershell.exe" }
    $reArgs = @("-STA", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"")
    if ($SelfTest) { $reArgs += "-SelfTest" }
    Start-Process -FilePath $psHost -ArgumentList $reArgs -WindowStyle Hidden
    exit 0
}

Add-Type -AssemblyName PresentationFramework
Add-Type -AssemblyName PresentationCore
Add-Type -AssemblyName WindowsBase
Add-Type -AssemblyName System.Xml

$ROOT = Split-Path -Parent $PSScriptRoot

# Deterministic per-install hash shared by the single-instance mutex and the
# Windows taskbar AppUserModelID so separate installs in different folders stay
# independent and can be pinned on their own.
$normRoot = [System.IO.Path]::GetFullPath($ROOT).TrimEnd("\", "/").ToLowerInvariant()
$sha = [System.Security.Cryptography.SHA256]::Create()
try {
    $hashBytes = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($normRoot))
} finally {
    $sha.Dispose()
}
$script:InstallHash = ([System.BitConverter]::ToString($hashBytes) -replace "-", "").Substring(0, 16)
$script:AppUserModelId = "Blandmarrow.Crucible.Launcher.$($script:InstallHash)"

# Per-install single-instance guard (separate installs in different folders can
# still run side by side). Skipped under -SelfTest so headless checks never
# collide with an open launcher window.
$script:InstanceMutex = $null
$script:OwnsInstanceMutex = $false
if (-not $SelfTest) {
    $mutexName = "Local\CrucibleLauncher_$($script:InstallHash)"
    $createdNew = $false
    $script:InstanceMutex = New-Object System.Threading.Mutex($true, $mutexName, [ref]$createdNew)
    if (-not $createdNew) {
        $script:InstanceMutex.Dispose()
        $script:InstanceMutex = $null
        [System.Windows.MessageBox]::Show(
            "Crucible Launcher is already open for this folder.",
            "Crucible",
            "OK",
            "Information"
        ) | Out-Null
        exit 0
    }
    $script:OwnsInstanceMutex = $true
}

# ---------------------------------------------------------------------------
# Thread-safe C# process runner & background probes
# Pure .NET handlers avoid PowerShell 5.1's Runspace thread-affinity deadlocks
# when Process.OutputDataReceived fires on a ThreadPool thread.
# ---------------------------------------------------------------------------
if (-not ("CrucibleLauncher.ProcessRunner" -as [type])) {
    Add-Type -TypeDefinition @"
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;

namespace CrucibleLauncher {
    public enum LocalPostResult {
        Ok = 0,
        ConnectionClosed = 1,
        Failed = 2
    }

    public class ProcessRunner {
        private Process _proc;
        private readonly object _procLock = new object();
        private long _generation = 0;
        private int _healthPollBusy = 0;
        public readonly ConcurrentQueue<string> Lines = new ConcurrentQueue<string>();
        public volatile bool IsRunning = false;
        public volatile int ExitCode = 0;
        public volatile int ProcessId = 0;
        public volatile string HealthStartTime = "";
        public string ActiveAction = "";

        public void Start(string fileName, string arguments, string workingDir, IDictionary<string, string> envVars) {
            if (IsRunning) throw new InvalidOperationException("A task is already running.");
            var psi = new ProcessStartInfo();
            psi.FileName = fileName;
            psi.Arguments = arguments;
            psi.WorkingDirectory = workingDir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            if (envVars != null) {
                foreach (var kv in envVars) {
                    if (kv.Value == null) {
                        if (psi.EnvironmentVariables.ContainsKey(kv.Key)) psi.EnvironmentVariables.Remove(kv.Key);
                    } else {
                        psi.EnvironmentVariables[kv.Key] = kv.Value;
                    }
                }
            }
            var stdoutEof = new ManualResetEventSlim(false);
            var stderrEof = new ManualResetEventSlim(false);
            var proc = new Process();
            proc.StartInfo = psi;
            proc.OutputDataReceived += (s, e) => {
                if (e.Data != null) Lines.Enqueue(e.Data);
                else { try { stdoutEof.Set(); } catch { } }
            };
            proc.ErrorDataReceived += (s, e) => {
                if (e.Data != null) Lines.Enqueue(e.Data);
                else { try { stderrEof.Set(); } catch { } }
            };
            long gen = Interlocked.Increment(ref _generation);
            lock (_procLock) { _proc = proc; }
            IsRunning = true;
            ExitCode = 0;
            HealthStartTime = "";
            try {
                proc.Start();
                ProcessId = proc.Id;
                proc.BeginOutputReadLine();
                proc.BeginErrorReadLine();
            } catch {
                ProcessId = 0;
                IsRunning = false;
                lock (_procLock) { if (_proc == proc) _proc = null; }
                try { proc.Dispose(); } catch { }
                try { stdoutEof.Dispose(); } catch { }
                try { stderrEof.Dispose(); } catch { }
                throw;
            }
            Task.Run(() => {
                try {
                    // Wait for the OS process itself to exit first (timed WaitForExit
                    // does not block forever on inherited stdout/stderr pipe handles).
                    while (!proc.WaitForExit(250)) { }
                    try { ExitCode = proc.ExitCode; } catch { ExitCode = -1; }
                    // Drain async stdout/stderr EOF with a bounded grace so normal output
                    // is never truncated, while a leaked child handle cannot wedge IsRunning.
                    if (!stdoutEof.Wait(1500)) { try { proc.CancelOutputRead(); } catch { } }
                    if (!stderrEof.Wait(1500)) { try { proc.CancelErrorRead(); } catch { } }
                } catch {
                    ExitCode = -1;
                } finally {
                    if (Interlocked.Read(ref _generation) == gen) {
                        ProcessId = 0;
                    }
                    lock (_procLock) { if (_proc == proc) _proc = null; }
                    try { proc.Dispose(); } catch { }
                    try { stdoutEof.Dispose(); } catch { }
                    try { stderrEof.Dispose(); } catch { }
                    if (Interlocked.Read(ref _generation) == gen) {
                        IsRunning = false;
                    }
                }
            });
        }

        private void KillTreeForGeneration(long expectedGen) {
            if (Interlocked.Read(ref _generation) != expectedGen) return;
            int pid = ProcessId;
            if (pid > 0 && Interlocked.Read(ref _generation) == expectedGen) {
                try {
                    var killer = new ProcessStartInfo("taskkill.exe", "/PID " + pid + " /T /F");
                    killer.UseShellExecute = false;
                    killer.CreateNoWindow = true;
                    using (var p = Process.Start(killer)) {
                        if (p != null) p.WaitForExit(5000);
                    }
                } catch { }
            }
            lock (_procLock) {
                if (Interlocked.Read(ref _generation) != expectedGen) return;
                try {
                    if (_proc != null && !_proc.HasExited) _proc.Kill();
                } catch { }
            }
        }

        public void KillTree() {
            KillTreeForGeneration(Interlocked.Read(ref _generation));
        }

        public void KillTreeAsync() {
            long gen = Interlocked.Read(ref _generation);
            Task.Run(() => KillTreeForGeneration(gen));
        }

        public void StopServerAsync(string shutdownUrl, int requestTimeoutMs, int graceMs) {
            // Pure C# ThreadPool worker: PowerShell 5.1 scriptblocks have no Runspace
            // on Task.Run threads and silently throw PSInvalidOperationException.
            long gen = Interlocked.Read(ref _generation);
            Task.Run(() => {
                var res = ProbeState.PostLocalDetailed(shutdownUrl, requestTimeoutMs);
                if (res == LocalPostResult.Ok || res == LocalPostResult.ConnectionClosed) {
                    // On Windows, POST /api/v1/shutdown kills uvicorn with SIGTERM
                    // (TerminateProcess), which often closes the socket before HTTP 204
                    // flushes. Wait briefly for manage.ps1 to remove .shutdown and exit 0.
                    int waitLimitMs = (res == LocalPostResult.Ok) ? graceMs : Math.Min(graceMs, 5000);
                    int waitedMs = 0;
                    while (IsRunning && Interlocked.Read(ref _generation) == gen && waitedMs < waitLimitMs) {
                        Thread.Sleep(100);
                        waitedMs += 100;
                    }
                } else if (IsRunning && Interlocked.Read(ref _generation) == gen) {
                    Lines.Enqueue("[launcher] Server is not accepting HTTP requests yet; stopping process tree...");
                }
                if (IsRunning && Interlocked.Read(ref _generation) == gen) {
                    if (res != LocalPostResult.Failed) {
                        Lines.Enqueue("[launcher] Graceful shutdown timed out; terminating process tree...");
                    }
                    KillTreeForGeneration(gen);
                }
            });
        }

        public void RequestRestartAsync(string restartUrl, int requestTimeoutMs) {
            Task.Run(() => {
                var res = ProbeState.PostLocalDetailed(restartUrl, requestTimeoutMs);
                if (res == LocalPostResult.Failed) {
                    Lines.Enqueue("[launcher] Restart request failed (server may still be starting).");
                }
            });
        }

        public void PollHealthOnceAsync(string healthUrl, int timeoutMs) {
            if (Interlocked.CompareExchange(ref _healthPollBusy, 1, 0) != 0) return;
            long gen = Interlocked.Read(ref _generation);
            Task.Run(() => {
                try {
                    string st = ProbeState.CheckHealthStartTime(healthUrl, timeoutMs);
                    if (!string.IsNullOrEmpty(st) && Interlocked.Read(ref _generation) == gen) {
                        HealthStartTime = st;
                    }
                } finally {
                    Interlocked.Exchange(ref _healthPollBusy, 0);
                }
            });
        }
    }

    public class ProbeState {
        public volatile bool GpuDone = false;
        public bool HasNvidia = false;
        public bool CudaSupported = false;
        public string GpuName = "";
        public string CudaVersion = "";

        public volatile bool ReleaseDone = false;
        public string LatestTag = "";
        public string ReleaseUrl = "https://github.com/Blandmarrow/Crucible/releases";

        public volatile bool GitDone = false;
        public bool GitChecked = false;
        public int GitBehindCount = 0;
        public string GitBranch = "";

        private readonly object _gitLock = new object();
        private Process _gitActiveProc = null;
        private int _gitGeneration = 0;

        public void StartGpuProbe() {
            Task.Run(() => {
                try {
                    var psi = new ProcessStartInfo("nvidia-smi");
                    psi.UseShellExecute = false;
                    psi.CreateNoWindow = true;
                    psi.RedirectStandardOutput = true;
                    psi.RedirectStandardError = true;
                    using (var p = Process.Start(psi)) {
                        if (p != null) {
                            string outText = p.StandardOutput.ReadToEnd();
                            p.WaitForExit(4000);
                            var m = Regex.Match(outText, @"CUDA (?:UMD )?Version:\s*(\d+)\.(\d+)");
                            if (m.Success) {
                                HasNvidia = true;
                                int maj = int.Parse(m.Groups[1].Value);
                                int min = int.Parse(m.Groups[2].Value);
                                CudaVersion = maj + "." + min;
                                CudaSupported = (maj > 12 || (maj == 12 && min >= 6));
                            }
                        }
                    }
                    if (HasNvidia) {
                        var psi2 = new ProcessStartInfo("nvidia-smi", "--query-gpu=name --format=csv,noheader");
                        psi2.UseShellExecute = false;
                        psi2.CreateNoWindow = true;
                        psi2.RedirectStandardOutput = true;
                        psi2.RedirectStandardError = true;
                        using (var p2 = Process.Start(psi2)) {
                            if (p2 != null) {
                                string name = p2.StandardOutput.ReadLine();
                                p2.WaitForExit(3000);
                                if (!string.IsNullOrWhiteSpace(name)) GpuName = name.Trim();
                            }
                        }
                    }
                } catch { }
                GpuDone = true;
            });
        }

        public void StartReleaseProbe() {
            Task.Run(() => {
                try {
                    ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
                    var req = (HttpWebRequest)WebRequest.Create("https://api.github.com/repos/Blandmarrow/Crucible/releases/latest");
                    req.UserAgent = "Crucible-Launcher";
                    req.Accept = "application/vnd.github+json";
                    req.Timeout = 4000;
                    req.ReadWriteTimeout = 4000;
                    using (var resp = (HttpWebResponse)req.GetResponse())
                    using (var reader = new StreamReader(resp.GetResponseStream(), Encoding.UTF8)) {
                        string body = reader.ReadToEnd();
                        var tagMatch = Regex.Match(body, "\"tag_name\"\\s*:\\s*\"([^\"]+)\"");
                        if (tagMatch.Success) LatestTag = tagMatch.Groups[1].Value.Trim();
                        var urlMatch = Regex.Match(body, "\"html_url\"\\s*:\\s*\"(https://github\\.com/Blandmarrow/Crucible/[^\"]+)\"");
                        if (urlMatch.Success) ReleaseUrl = urlMatch.Groups[1].Value.Trim();
                    }
                } catch { }
                ReleaseDone = true;
            });
        }

        private static void KillProcessTree(Process p) {
            if (p == null) return;
            int pid = 0;
            try {
                if (p.HasExited) return;
                pid = p.Id;
            } catch {
                return;
            }
            if (pid > 0) {
                try {
                    var killer = new ProcessStartInfo("taskkill.exe", "/PID " + pid + " /T /F");
                    killer.UseShellExecute = false;
                    killer.CreateNoWindow = true;
                    using (var kp = Process.Start(killer)) {
                        if (kp != null) kp.WaitForExit(2000);
                    }
                } catch { }
            }
            try {
                if (!p.HasExited) {
                    p.Kill();
                    p.WaitForExit(500);
                }
            } catch { }
        }

        public void CancelGitProbe() {
            Interlocked.Increment(ref _gitGeneration);
            Process p;
            lock (_gitLock) { p = _gitActiveProc; }
            KillProcessTree(p);
        }

        private string RunGitCommand(string rootDir, string args, int timeoutMs, int gen, out int exitCode) {
            exitCode = -1;
            if (Volatile.Read(ref _gitGeneration) != gen) return "";
            var psi = new ProcessStartInfo("git", args);
            psi.WorkingDirectory = rootDir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardInput = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            psi.EnvironmentVariables["GIT_TERMINAL_PROMPT"] = "0";
            psi.EnvironmentVariables["GCM_INTERACTIVE"] = "never";
            psi.EnvironmentVariables["GIT_ASKPASS"] = "";
            psi.EnvironmentVariables["SSH_ASKPASS"] = "";
            psi.EnvironmentVariables["SSH_ASKPASS_REQUIRE"] = "never";

            Process p = null;
            try {
                p = Process.Start(psi);
                if (p == null) return "";
                bool cancelledEarly = false;
                lock (_gitLock) {
                    if (Volatile.Read(ref _gitGeneration) != gen) {
                        cancelledEarly = true;
                    } else {
                        _gitActiveProc = p;
                    }
                }
                if (cancelledEarly) {
                    KillProcessTree(p);
                    return "";
                }
                try { p.StandardInput.Close(); } catch { }
                var outTask = p.StandardOutput.ReadToEndAsync();
                var errTask = p.StandardError.ReadToEndAsync();
                if (!p.WaitForExit(timeoutMs)) {
                    KillProcessTree(p);
                    return "";
                }
                if (Volatile.Read(ref _gitGeneration) != gen) return "";
                try { outTask.Wait(1000); } catch { }
                try { errTask.Wait(1000); } catch { }
                if (Volatile.Read(ref _gitGeneration) != gen) return "";
                exitCode = p.ExitCode;
                return outTask.Status == TaskStatus.RanToCompletion ? (outTask.Result ?? "").Trim() : "";
            } catch {
                exitCode = -1;
                return "";
            } finally {
                if (p != null) {
                    lock (_gitLock) {
                        if (object.ReferenceEquals(_gitActiveProc, p)) {
                            _gitActiveProc = null;
                        }
                    }
                    try { p.Dispose(); } catch { }
                }
            }
        }

        public void StartGitProbe(string rootDir, bool doFetch) {
            CancelGitProbe();
            int gen = Interlocked.Increment(ref _gitGeneration);
            GitDone = false;
            Task.Run(() => {
                bool checkedOk = false;
                int behind = 0;
                string branch = "";
                try {
                    int code;
                    string br = RunGitCommand(rootDir, "rev-parse --abbrev-ref HEAD", 3000, gen, out code);
                    if (code == 0 && !string.IsNullOrEmpty(br) && br != "HEAD") {
                        branch = br;
                        string upstream = RunGitCommand(rootDir, "rev-parse --abbrev-ref --symbolic-full-name @{u}", 3000, gen, out code);
                        if (code == 0 && !string.IsNullOrEmpty(upstream)) {
                            bool fetchOk = true;
                            if (doFetch) {
                                RunGitCommand(rootDir, "-c gc.auto=0 -c maintenance.auto=0 -c core.askPass= fetch --no-tags --quiet", 10000, gen, out code);
                                fetchOk = (code == 0);
                            }
                            if (Volatile.Read(ref _gitGeneration) == gen) {
                                string countText = RunGitCommand(rootDir, "rev-list --count HEAD..@{u}", 3000, gen, out code);
                                int parsed = 0;
                                if (code == 0 && int.TryParse(countText, out parsed) && parsed >= 0) {
                                    behind = parsed;
                                    checkedOk = (fetchOk || !doFetch);
                                }
                            }
                        }
                    }
                } catch { }

                if (Volatile.Read(ref _gitGeneration) == gen) {
                    GitBranch = branch;
                    GitBehindCount = behind;
                    GitChecked = checkedOk;
                    GitDone = true;
                }
            });
        }

        public static LocalPostResult PostLocalDetailed(string url, int timeoutMs) {
            try {
                var req = (HttpWebRequest)WebRequest.Create(url);
                req.Method = "POST";
                req.Proxy = null;
                req.KeepAlive = false;
                req.ContentLength = 0;
                req.Timeout = timeoutMs;
                req.ReadWriteTimeout = timeoutMs;
                using (var resp = (HttpWebResponse)req.GetResponse()) {
                    return ((int)resp.StatusCode >= 200 && (int)resp.StatusCode < 300)
                        ? LocalPostResult.Ok
                        : LocalPostResult.Failed;
                }
            } catch (WebException wex) {
                if (wex.Status == WebExceptionStatus.ReceiveFailure ||
                    wex.Status == WebExceptionStatus.ConnectionClosed ||
                    wex.Status == WebExceptionStatus.KeepAliveFailure) {
                    return LocalPostResult.ConnectionClosed;
                }
                return LocalPostResult.Failed;
            } catch {
                return LocalPostResult.Failed;
            }
        }

        public static bool PostLocal(string url, int timeoutMs) {
            return PostLocalDetailed(url, timeoutMs) == LocalPostResult.Ok;
        }

        public static string CheckHealthStartTime(string healthUrl, int timeoutMs) {
            try {
                var req = (HttpWebRequest)WebRequest.Create(healthUrl);
                req.Method = "GET";
                req.Proxy = null;
                req.KeepAlive = false;
                req.Timeout = timeoutMs;
                req.ReadWriteTimeout = timeoutMs;
                using (var resp = (HttpWebResponse)req.GetResponse()) {
                    if ((int)resp.StatusCode != 200) return null;
                    using (var reader = new StreamReader(resp.GetResponseStream(), Encoding.UTF8)) {
                        string body = reader.ReadToEnd();
                        if (!body.Contains("\"status\"") || !body.Contains("\"ok\"")) return null;
                        var m = Regex.Match(body, "\"start_time\"\\s*:\\s*([0-9.]+)");
                        return m.Success ? m.Groups[1].Value : "ok";
                    }
                }
            } catch {
                return null;
            }
        }
    }

    public static class WindowShellHelper {
        private static readonly Guid IID_IPropertyStore = new Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99");
        private static readonly Guid AppUserModelFmtId = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3");

        public const uint PID_RELAUNCH_COMMAND = 2;
        public const uint PID_RELAUNCH_ICON = 3;
        public const uint PID_RELAUNCH_DISPLAY_NAME = 4;
        public const uint PID_APP_ID = 5;

        private const ushort VT_EMPTY = 0;
        private const ushort VT_LPWSTR = 31;

        private const uint IMAGE_ICON = 1;
        private const uint LR_LOADFROMFILE = 0x00000010;
        private const uint WM_SETICON = 0x0080;
        private const int ICON_SMALL = 0;
        private const int ICON_BIG = 1;
        private const int SM_CXICON = 11;
        private const int SM_CYICON = 12;
        private const int SM_CXSMICON = 49;
        private const int SM_CYSMICON = 50;

        private const int DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19;
        private const int DWMWA_USE_IMMERSIVE_DARK_MODE = 20;
        private const int DWMWA_CAPTION_COLOR = 35;

        [StructLayout(LayoutKind.Sequential, Pack = 4)]
        private struct PropertyKey {
            public Guid fmtid;
            public uint pid;
            public PropertyKey(Guid fmtid, uint pid) {
                this.fmtid = fmtid;
                this.pid = pid;
            }
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct PropVariant {
            public ushort vt;
            public ushort wReserved1;
            public ushort wReserved2;
            public ushort wReserved3;
            public IntPtr val1;
            public IntPtr val2;
        }

        [ComImport]
        [Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")]
        [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        private interface IPropertyStore {
            [PreserveSig] int GetCount(out uint cProps);
            [PreserveSig] int GetAt(uint iProp, out PropertyKey pkey);
            [PreserveSig] int GetValue(ref PropertyKey key, out PropVariant pv);
            [PreserveSig] int SetValue(ref PropertyKey key, ref PropVariant pv);
            [PreserveSig] int Commit();
        }

        [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = true)]
        private static extern int SetCurrentProcessExplicitAppUserModelID(string appID);

        [DllImport("shell32.dll", PreserveSig = true)]
        private static extern int SHGetPropertyStoreForWindow(
            IntPtr hwnd,
            ref Guid iid,
            [MarshalAs(UnmanagedType.Interface)] out IPropertyStore propertyStore);

        [DllImport("ole32.dll", PreserveSig = true)]
        private static extern int PropVariantClear(ref PropVariant pvar);

        [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr LoadImageW(IntPtr hInst, string name, uint type, int cx, int cy, uint fuLoad);

        [DllImport("user32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool DestroyIcon(IntPtr hIcon);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern IntPtr SendMessageW(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern int GetSystemMetrics(int nIndex);

        [DllImport("dwmapi.dll", PreserveSig = true)]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int dwAttribute, ref int pvAttribute, int cbAttribute);

        public static bool SetProcessAppId(string appId) {
            if (string.IsNullOrEmpty(appId)) return false;
            try {
                return SetCurrentProcessExplicitAppUserModelID(appId) == 0;
            } catch {
                return false;
            }
        }

        private static void SetStringProp(IPropertyStore store, uint pid, string value) {
            if (string.IsNullOrEmpty(value)) return;
            var key = new PropertyKey(AppUserModelFmtId, pid);
            var pv = new PropVariant();
            pv.vt = VT_LPWSTR;
            pv.val1 = Marshal.StringToCoTaskMemUni(value);
            try {
                store.SetValue(ref key, ref pv);
            } finally {
                PropVariantClear(ref pv);
            }
        }

        private static void ClearProp(IPropertyStore store, uint pid) {
            var key = new PropertyKey(AppUserModelFmtId, pid);
            var pv = new PropVariant();
            pv.vt = VT_EMPTY;
            store.SetValue(ref key, ref pv);
        }

        public static void EnableDarkTitleBar(IntPtr hwnd, int captionColorBgr) {
            if (hwnd == IntPtr.Zero) return;
            try {
                int dark = 1;
                if (DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ref dark, sizeof(int)) != 0) {
                    DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE_OLD, ref dark, sizeof(int));
                }
                if (captionColorBgr >= 0) {
                    int color = captionColorBgr;
                    DwmSetWindowAttribute(hwnd, DWMWA_CAPTION_COLOR, ref color, sizeof(int));
                }
            } catch { }
        }

        public static IntPtr[] ApplyWindowIdentity(
            IntPtr hwnd,
            string appId,
            string displayName,
            string relaunchCommand,
            string icoPath,
            int captionColorBgr) {
            var icons = new IntPtr[] { IntPtr.Zero, IntPtr.Zero };
            if (hwnd == IntPtr.Zero) return icons;

            bool hasIco = !string.IsNullOrEmpty(icoPath) && File.Exists(icoPath);

            try {
                Guid iid = IID_IPropertyStore;
                IPropertyStore store;
                if (SHGetPropertyStoreForWindow(hwnd, ref iid, out store) == 0 && store != null) {
                    try {
                        SetStringProp(store, PID_APP_ID, appId);
                        if (!string.IsNullOrEmpty(relaunchCommand) && !string.IsNullOrEmpty(displayName)) {
                            SetStringProp(store, PID_RELAUNCH_COMMAND, relaunchCommand);
                            SetStringProp(store, PID_RELAUNCH_DISPLAY_NAME, displayName);
                        }
                        if (hasIco) {
                            SetStringProp(store, PID_RELAUNCH_ICON, icoPath + ",0");
                        }
                        store.Commit();
                    } finally {
                        Marshal.ReleaseComObject(store);
                    }
                }
            } catch { }

            if (hasIco) {
                try {
                    int smW = GetSystemMetrics(SM_CXSMICON);
                    int smH = GetSystemMetrics(SM_CYSMICON);
                    int lgW = GetSystemMetrics(SM_CXICON);
                    int lgH = GetSystemMetrics(SM_CYICON);
                    IntPtr hSmall = LoadImageW(IntPtr.Zero, icoPath, IMAGE_ICON, smW, smH, LR_LOADFROMFILE);
                    IntPtr hBig = LoadImageW(IntPtr.Zero, icoPath, IMAGE_ICON, lgW, lgH, LR_LOADFROMFILE);
                    if (hSmall != IntPtr.Zero) {
                        SendMessageW(hwnd, WM_SETICON, (IntPtr)ICON_SMALL, hSmall);
                        icons[0] = hSmall;
                    }
                    if (hBig != IntPtr.Zero) {
                        SendMessageW(hwnd, WM_SETICON, (IntPtr)ICON_BIG, hBig);
                        icons[1] = hBig;
                    }
                } catch { }
            }

            EnableDarkTitleBar(hwnd, captionColorBgr);
            return icons;
        }

        public static string GetWindowPropertyString(IntPtr hwnd, uint pid) {
            if (hwnd == IntPtr.Zero) return null;
            try {
                Guid iid = IID_IPropertyStore;
                IPropertyStore store;
                if (SHGetPropertyStoreForWindow(hwnd, ref iid, out store) != 0 || store == null) return null;
                try {
                    var key = new PropertyKey(AppUserModelFmtId, pid);
                    PropVariant pv;
                    if (store.GetValue(ref key, out pv) != 0) return null;
                    try {
                        if (pv.vt == VT_LPWSTR && pv.val1 != IntPtr.Zero) {
                            return Marshal.PtrToStringUni(pv.val1);
                        }
                        return null;
                    } finally {
                        PropVariantClear(ref pv);
                    }
                } finally {
                    Marshal.ReleaseComObject(store);
                }
            } catch {
                return null;
            }
        }

        public static void ClearWindowIdentity(IntPtr hwnd, IntPtr[] iconHandles) {
            if (hwnd != IntPtr.Zero) {
                try {
                    Guid iid = IID_IPropertyStore;
                    IPropertyStore store;
                    if (SHGetPropertyStoreForWindow(hwnd, ref iid, out store) == 0 && store != null) {
                        try {
                            ClearProp(store, PID_APP_ID);
                            ClearProp(store, PID_RELAUNCH_DISPLAY_NAME);
                            ClearProp(store, PID_RELAUNCH_ICON);
                            ClearProp(store, PID_RELAUNCH_COMMAND);
                            store.Commit();
                        } finally {
                            Marshal.ReleaseComObject(store);
                        }
                    }
                } catch { }
            }
            if (iconHandles != null) {
                if (hwnd != IntPtr.Zero) {
                    if (iconHandles.Length > 0 && iconHandles[0] != IntPtr.Zero) {
                        try { SendMessageW(hwnd, WM_SETICON, (IntPtr)ICON_SMALL, IntPtr.Zero); } catch { }
                    }
                    if (iconHandles.Length > 1 && iconHandles[1] != IntPtr.Zero) {
                        try { SendMessageW(hwnd, WM_SETICON, (IntPtr)ICON_BIG, IntPtr.Zero); } catch { }
                    }
                }
                for (int i = 0; i < iconHandles.Length; i++) {
                    if (iconHandles[i] != IntPtr.Zero) {
                        try { DestroyIcon(iconHandles[i]); } catch { }
                        iconHandles[i] = IntPtr.Zero;
                    }
                }
            }
        }
    }
}
"@
}

if (-not $SelfTest) {
    [void][CrucibleLauncher.WindowShellHelper]::SetProcessAppId($script:AppUserModelId)
}

# ---------------------------------------------------------------------------
# Local environment helpers (fast, synchronous, no heavy Python imports)
# ---------------------------------------------------------------------------
function Test-IsPortable {
    return ((Test-Path "$ROOT\.portable") -and (Test-Path "$ROOT\python\python.exe"))
}

function Get-LocalVersion {
    $verFile = "$ROOT\backend\version.py"
    if (-not (Test-Path $verFile)) { return "0.0.0" }
    $txt = Get-Content -LiteralPath $verFile -Raw -ErrorAction SilentlyContinue
    if ($txt -match '__version__\s*=\s*"([^"]+)"') { return $Matches[1].Trim() }
    return "0.0.0"
}

function Compare-SemVer {
    param([string]$Left, [string]$Right)
    $lp = ($Left.TrimStart("v", "V") -split "\.") | ForEach-Object { if ($_ -match "^\d+") { [int]$Matches[0] } else { 0 } }
    $rp = ($Right.TrimStart("v", "V") -split "\.") | ForEach-Object { if ($_ -match "^\d+") { [int]$Matches[0] } else { 0 } }
    for ($i = 0; $i -lt 3; $i++) {
        $lv = if ($i -lt $lp.Count) { $lp[$i] } else { 0 }
        $rv = if ($i -lt $rp.Count) { $rp[$i] } else { 0 }
        if ($lv -lt $rv) { return -1 }
        if ($lv -gt $rv) { return 1 }
    }
    return 0
}

$script:StartupNotices = New-Object System.Collections.Generic.List[string]

function Test-RunnablePythonExe {
    param([string]$ExePath)
    if (-not $ExePath) { return $false }
    if ($ExePath -match '(?i)\\WindowsApps\\python[^\\]*\.exe$') { return $false }
    if (-not (Test-Path -LiteralPath $ExePath)) { return $false }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $ok = $false
    try {
        $ver = & $ExePath --version 2>&1
        if ($LASTEXITCODE -eq 0 -and "$ver" -match "Python \d+\.\d+") { $ok = $true }
    } catch {
        $ok = $false
    } finally {
        $ErrorActionPreference = $prevEap
        $global:LASTEXITCODE = 0
    }
    return $ok
}

function Find-BasePythonForRepair {
    if ((Test-IsPortable) -and (Test-Path "$ROOT\python\python.exe")) {
        return "$ROOT\python\python.exe"
    }
    $cfgPath = "$ROOT\venv\pyvenv.cfg"
    $cfgMm = $null
    if (Test-Path -LiteralPath $cfgPath) {
        $cfgExe = $null
        $cfgHome = $null
        foreach ($line in (Get-Content -LiteralPath $cfgPath -ErrorAction SilentlyContinue)) {
            if ($line -match "^\s*executable\s*=\s*(.+)$") { $cfgExe = $Matches[1].Trim() }
            elseif ($line -match "^\s*home\s*=\s*(.+)$") { $cfgHome = $Matches[1].Trim() }
            elseif ($line -match "^\s*version\s*=\s*(\d+\.\d+)") { $cfgMm = $Matches[1].Trim() }
        }
        if ($cfgExe -and (Test-RunnablePythonExe $cfgExe)) { return $cfgExe }
        if ($cfgHome) {
            $homePy = Join-Path $cfgHome "python.exe"
            if (Test-RunnablePythonExe $homePy) { return $homePy }
        }
    }
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $pyTags = @()
        if ($cfgMm) { $pyTags += "-$cfgMm" }
        if ($cfgMm -ne "3.12") { $pyTags += "-3.12" }
        foreach ($tag in $pyTags) {
            $prevEap = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                $pyPath = (& py $tag -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
                $pyCode = $LASTEXITCODE
            } catch {
                $pyPath = $null
                $pyCode = 1
            } finally {
                $ErrorActionPreference = $prevEap
                $global:LASTEXITCODE = 0
            }
            if ($pyCode -eq 0 -and $pyPath) {
                $trimmed = ("$pyPath").Trim()
                if (Test-RunnablePythonExe $trimmed) { return $trimmed }
            }
        }
    }
    foreach ($cmd in @("python", "python3")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found -and $found.Source -and (Test-RunnablePythonExe $found.Source)) {
            return $found.Source
        }
    }
    return $null
}

function Get-AliveUpdateOwnerPid {
    param([string]$StagingDir)
    foreach ($lockName in @("swap.lock", "update.lock")) {
        $lockPath = Join-Path $StagingDir $lockName
        if (-not (Test-Path -LiteralPath $lockPath)) { continue }
        $raw = Get-Content -LiteralPath $lockPath -Raw -ErrorAction SilentlyContinue
        if (-not $raw) { continue }
        $lockObj = $null
        try { $lockObj = $raw | ConvertFrom-Json } catch { continue }
        $ownerPid = 0
        if (-not ($lockObj.pid -and [int]::TryParse("$($lockObj.pid)", [ref]$ownerPid) -and $ownerPid -gt 0)) {
            continue
        }
        if ($ownerPid -eq $PID) { continue }
        $proc = $null
        try {
            $proc = [System.Diagnostics.Process]::GetProcessById($ownerPid)
            if ($proc.HasExited) { continue }
            $expectedFt = [int64]0
            if ($lockObj.start_time_utc -and [int64]::TryParse("$($lockObj.start_time_utc)", [ref]$expectedFt)) {
                $actualFt = $proc.StartTime.ToFileTimeUtc()
                if ($actualFt -eq $expectedFt) { return $ownerPid }
            } else {
                return $ownerPid
            }
        } catch {
            continue
        } finally {
            if ($proc) { try { $proc.Dispose() } catch { } }
        }
    }
    return $null
}

function Restore-InterruptedUpdateOnStartup {
    if ($SelfTest) { return }
    $stagingDir = "$ROOT\.update-staging"
    if (-not (Test-Path -LiteralPath $stagingDir)) { return }

    $alivePid = Get-AliveUpdateOwnerPid -StagingDir $stagingDir
    if ($null -ne $alivePid) {
        $script:StartupNotices.Add("[launcher][warn] A Crucible update is currently in progress (PID $alivePid). Wait for it to finish before starting or updating.")
        return
    }

    $rollbackDir = Join-Path $stagingDir "rollback"
    $statePath = Join-Path $stagingDir "swap-state.json"

    $stateObj = $null
    if (Test-Path -LiteralPath $statePath) {
        try { $stateObj = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json } catch { $stateObj = $null }
    }
    if ($stateObj -and "$($stateObj.status)" -eq "committed") {
        Remove-Item -LiteralPath $stagingDir -Recurse -Force -ErrorAction SilentlyContinue
        return
    }

    $payloadDirs = @("backend", "frontend\dist", "docs", "extras")
    $payloadFiles = @("frontend\public\favicon.svg", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", ".env.example", ".portable")
    $selfFiles = @("manage.ps1", "Crucible.bat")

    $payloadEntries = @()
    foreach ($rel in ($payloadDirs + $payloadFiles)) {
        if (Test-Path -LiteralPath (Join-Path $rollbackDir $rel)) { $payloadEntries += $rel }
    }
    $hasSelfScripts = Test-Path -LiteralPath (Join-Path $rollbackDir "scripts")
    $selfFileEntries = @()
    foreach ($rel in $selfFiles) {
        if (Test-Path -LiteralPath (Join-Path $rollbackDir $rel)) { $selfFileEntries += $rel }
    }
    $createdTargets = @()
    if ($stateObj -and "$($stateObj.phase)" -eq "installing" -and $stateObj.created_targets) {
        foreach ($t in @($stateObj.created_targets)) {
            $ts = [string]$t
            if ($ts -and ($payloadDirs -contains $ts -or $payloadFiles -contains $ts)) { $createdTargets += $ts }
        }
    }

    if ($payloadEntries.Count -eq 0 -and (-not $hasSelfScripts) -and $selfFileEntries.Count -eq 0 -and $createdTargets.Count -eq 0) {
        Remove-Item -LiteralPath $stagingDir -Recurse -Force -ErrorAction SilentlyContinue
        return
    }

    try {
        foreach ($rel in $createdTargets) {
            $dst = Join-Path $ROOT $rel
            if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Recurse -Force }
        }
        foreach ($rel in $payloadEntries) {
            $bak = Join-Path $rollbackDir $rel
            $dst = Join-Path $ROOT $rel
            if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Recurse -Force }
            $dstParent = Split-Path -Parent $dst
            if ($dstParent -and -not (Test-Path -LiteralPath $dstParent)) {
                New-Item -ItemType Directory -Path $dstParent -Force | Out-Null
            }
            Copy-Item -LiteralPath $bak -Destination $dst -Recurse -Force
        }
        if (-not ($stateObj -and "$($stateObj.phase)" -eq "backing_up")) {
            if ($hasSelfScripts) {
                $bakScripts = [System.IO.Path]::GetFullPath((Join-Path $rollbackDir "scripts")).TrimEnd("\", "/")
                $dstScripts = [System.IO.Path]::GetFullPath((Join-Path $ROOT "scripts")).TrimEnd("\", "/")
                if (-not (Test-Path -LiteralPath $dstScripts)) { New-Item -ItemType Directory -Path $dstScripts -Force | Out-Null }
                $expectedRel = New-Object "System.Collections.Generic.HashSet[string]" ([System.StringComparer]::OrdinalIgnoreCase)
                $expectedDirs = New-Object "System.Collections.Generic.HashSet[string]" ([System.StringComparer]::OrdinalIgnoreCase)
                foreach ($dir in (Get-ChildItem -LiteralPath $bakScripts -Recurse -Directory -ErrorAction SilentlyContinue)) {
                    $relDir = $dir.FullName.Substring($bakScripts.Length + 1)
                    [void]$expectedDirs.Add($relDir)
                }
                foreach ($item in (Get-ChildItem -LiteralPath $bakScripts -Recurse -File)) {
                    $rel = $item.FullName.Substring($bakScripts.Length + 1)
                    [void]$expectedRel.Add($rel)
                    $target = Join-Path $dstScripts $rel
                    $parent = Split-Path -Parent $target
                    if ($parent -and -not (Test-Path -LiteralPath $parent)) {
                        New-Item -ItemType Directory -Path $parent -Force | Out-Null
                    }
                    Copy-Item -LiteralPath $item.FullName -Destination $target -Force
                }
                if ($expectedRel.Count -gt 0) {
                    foreach ($existing in (Get-ChildItem -LiteralPath $dstScripts -Recurse -File -ErrorAction SilentlyContinue)) {
                        $rel = $existing.FullName.Substring($dstScripts.Length + 1)
                        if ($rel -match '(^|\\)__pycache__(\\|$)') { continue }
                        if (-not $expectedRel.Contains($rel)) {
                            Remove-Item -LiteralPath $existing.FullName -Force -ErrorAction SilentlyContinue
                        }
                    }
                    $dstDirs = @(Get-ChildItem -LiteralPath $dstScripts -Recurse -Directory -ErrorAction SilentlyContinue | Sort-Object { $_.FullName.Length } -Descending)
                    foreach ($d in $dstDirs) {
                        $relDir = $d.FullName.Substring($dstScripts.Length + 1)
                        if ($relDir -match '(^|\\)__pycache__(\\|$)') { continue }
                        if (-not $expectedDirs.Contains($relDir)) {
                            $remaining = @(Get-ChildItem -LiteralPath $d.FullName -Force -ErrorAction SilentlyContinue)
                            if ($remaining.Count -eq 0) {
                                Remove-Item -LiteralPath $d.FullName -Force -ErrorAction SilentlyContinue
                            }
                        }
                    }
                }
            }
            foreach ($rel in $selfFileEntries) {
                Copy-Item -LiteralPath (Join-Path $rollbackDir $rel) -Destination (Join-Path $ROOT $rel) -Force
            }
        }
        Remove-Item -LiteralPath $stagingDir -Recurse -Force -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath "$ROOT\.update-in-progress") {
            Remove-Item -LiteralPath "$ROOT\.update-in-progress" -Force -ErrorAction SilentlyContinue
        }
        $script:StartupNotices.Add("[launcher] Recovered app files from an interrupted previous update.")
    } catch {
        $script:StartupNotices.Add("[launcher][warn] Could not finish recovering interrupted update: $($_.Exception.Message)")
    }
}

function Test-VenvPresent {
    param([switch]$AllowRepair)
    $repairScript = "$ROOT\scripts\repair_venv.py"
    if ((Test-Path -LiteralPath "$ROOT\venv\pyvenv.cfg") -and (Test-Path -LiteralPath $repairScript)) {
        $basePy = Find-BasePythonForRepair
        if ($basePy) {
            $checkArgs = @($repairScript, "--check", "$ROOT\venv", "--quiet")
            if (Test-IsPortable) { $checkArgs += @("--portable-python", "$ROOT\python") }
            $prevEap = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            $code = -1
            try {
                & $basePy @checkArgs 2>&1 | Out-Null
                $code = $LASTEXITCODE
            } catch {
                $code = -1
            } finally {
                $ErrorActionPreference = $prevEap
                $global:LASTEXITCODE = 0
            }
            if ($code -eq 0) { return $true }
            if ($code -eq 2 -and $AllowRepair -and (-not $SelfTest)) {
                $repairArgs = @($repairScript, "--repair", "$ROOT\venv", "--quiet")
                if (Test-IsPortable) { $repairArgs += @("--portable-python", "$ROOT\python") }
                $prevEap = $ErrorActionPreference
                $ErrorActionPreference = "Continue"
                $repCode = 1
                try {
                    & $basePy @repairArgs 2>&1 | Out-Null
                    $repCode = $LASTEXITCODE
                } catch {
                    $repCode = 1
                } finally {
                    $ErrorActionPreference = $prevEap
                    $global:LASTEXITCODE = 0
                }
                if ($repCode -eq 0) {
                    $script:StartupNotices.Add("[launcher] Detected moved folder - repaired Python environment in place (kept installed packages).")
                    return $true
                }
            }
            if ($code -eq 1 -or $code -eq 2) { return $false }
            # Unexpected exit code: fall through to direct venv python probe.
        }
    }
    if (-not (Test-Path "$ROOT\venv\Scripts\python.exe")) { return $false }
    if (-not (Test-Path "$ROOT\venv\Scripts\Activate.ps1")) { return $false }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $ver = & "$ROOT\venv\Scripts\python.exe" --version 2>&1
    } catch {
        $ver = $null
    } finally {
        $ErrorActionPreference = $prevEap
        $global:LASTEXITCODE = 0
    }
    if ("$ver" -match "Python (\d+)\.(\d+)") {
        $maj = [int]$Matches[1]; $min = [int]$Matches[2]
        return (($maj -gt 3 -or ($maj -eq 3 -and $min -ge 12)) -and ("$ver" -notmatch "(a|b|rc)\d+"))
    }
    return $false
}

function Test-SwapLocked {
    return ($script:SwapInProgress -or (Test-Path -LiteralPath "$ROOT\.update-staging\swap.lock"))
}

function Get-IncompleteUpdateInfo {
    $markerPath = "$ROOT\.update-in-progress"
    if (-not (Test-Path -LiteralPath $markerPath)) { return $null }
    $step = ""
    try {
        $obj = Get-Content -LiteralPath $markerPath -Raw | ConvertFrom-Json
        if ($obj.step) { $step = [string]$obj.step }
    } catch { }
    $friendly = switch ($step) {
        "files"          { "app file update" }
        "python_deps"    { "Python packages" }
        "sam2"           { "SAM 2 install" }
        "sam3"           { "SAM 3 install" }
        "frontend_deps"  { "frontend packages" }
        "frontend_build" { "frontend build" }
        default          { "a previous step" }
    }
    return @{ Step = $step; Friendly = $friendly }
}

function Test-MissingGitPrereqs {
    if (Test-IsPortable) { return @() }
    $missing = @()
    $pyOk = $false
    foreach ($cmd in @("python", "python3", "py")) {
        if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { continue }
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try { $ver = & $cmd --version 2>&1 } catch { $ver = $null } finally { $ErrorActionPreference = $prevEap }
        if ($LASTEXITCODE -eq 0 -and "$ver" -match "Python (\d+)\.(\d+)") {
            $maj = [int]$Matches[1]; $min = [int]$Matches[2]
            if (($maj -gt 3 -or ($maj -eq 3 -and $min -ge 12)) -and ("$ver" -notmatch "(a|b|rc)\d+")) {
                $pyOk = $true; break
            }
        }
    }
    if (-not $pyOk) { $missing += "Python 3.12+" }

    $nodeOk = $false
    if (Get-Command node -ErrorAction SilentlyContinue) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try { $nv = & node --version 2>&1 } catch { $nv = $null } finally { $ErrorActionPreference = $prevEap }
        if ("$nv" -match "^v?(\d+)\.(\d+)") {
            $maj = [int]$Matches[1]; $min = [int]$Matches[2]
            if (($maj -eq 20 -and $min -ge 19) -or ($maj -eq 22 -and $min -ge 12) -or $maj -ge 23) {
                $nodeOk = $true
            }
        }
    }
    if (-not $nodeOk) { $missing += "Node.js 20.19+/22.12+" }
    return $missing
}

function Test-PackageInstalled {
    param([string]$Prefix)
    $sp = "$ROOT\venv\Lib\site-packages"
    if (-not (Test-Path $sp)) { return $false }
    $hit = Get-ChildItem -LiteralPath $sp -Filter "$Prefix*" -ErrorAction SilentlyContinue | Select-Object -First 1
    return ($null -ne $hit)
}

function Clean-EnvValue {
    param([string]$Raw)
    $val = $Raw.Trim()
    if ($val.Length -ge 2 -and ($val[0] -eq "'" -or $val[0] -eq '"')) {
        $q = $val[0]
        $end = $val.IndexOf($q, 1)
        if ($end -ne -1) { return $val.Substring(1, $end - 1).Trim() }
    }
    $val = ($val -split " #", 2)[0]
    $val = ($val -split "`t#", 2)[0]
    return $val.Trim()
}

function Read-EnvOrDotEnvValue {
    param([string]$Key, [string]$DefaultValue)
    $fromEnv = [System.Environment]::GetEnvironmentVariable($Key)
    if ($fromEnv) {
        $cleaned = Clean-EnvValue $fromEnv
        if ($cleaned) { return $cleaned }
    }
    $envPath = "$ROOT\.env"
    if (-not (Test-Path $envPath)) { return $DefaultValue }
    $found = $DefaultValue
    foreach ($line in (Get-Content -LiteralPath $envPath -ErrorAction SilentlyContinue)) {
        $t = $line.Trim()
        if (-not $t -or $t.StartsWith("#") -or ($t.IndexOf("=") -lt 0)) { continue }
        if ($t.StartsWith("export ")) { $t = $t.Substring(7).TrimStart() }
        $idx = $t.IndexOf("=")
        $k = $t.Substring(0, $idx).Trim().ToUpperInvariant()
        if ($k -eq $Key.ToUpperInvariant()) {
            $v = Clean-EnvValue ($t.Substring($idx + 1))
            if ($v) { $found = $v }
        }
    }
    return $found
}

function Get-BindHostInfo {
    # Query scripts\bind_host.py --describe as single source of truth (server-start.md),
    # falling back to env/.env only when no Python interpreter is installed yet.
    $py = "$ROOT\venv\Scripts\python.exe"
    if (-not (Test-Path $py)) { $py = "$ROOT\python\python.exe" }
    if (-not (Test-Path $py)) {
        $cmd = Get-Command python -ErrorAction SilentlyContinue
        $py = if ($cmd) { $cmd.Source } else { $null }
    }
    if ($py -and (Test-Path "$ROOT\scripts\bind_host.py")) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $out = @(& $py "$ROOT\scripts\bind_host.py" --describe 2>$null | Where-Object { $_ -is [string] } | ForEach-Object { $_.Trim() })
            $code = $LASTEXITCODE
        } catch {
            $out = @(); $code = 1
        } finally {
            $ErrorActionPreference = $prevEap
            $global:LASTEXITCODE = 0
        }
        if ($code -eq 0 -and $out.Count -ge 4 -and $out[0] -and $out[1] -and $out[2] -and $out[3]) {
            return @{
                BindHost   = $out[0]
                BrowseHost = $out[1]
                BindMode   = $out[2]
                Port       = [int]$out[3]
            }
        }
    }
    $h = Read-EnvOrDotEnvValue -Key "CRUCIBLE_HOST" -DefaultValue "127.0.0.1"
    $pStr = Read-EnvOrDotEnvValue -Key "CRUCIBLE_PORT" -DefaultValue "8000"
    $parsedPort = 0
    $pNum = if ($pStr -match "^\d+$" -and [int]::TryParse($pStr, [ref]$parsedPort) -and $parsedPort -ge 1 -and $parsedPort -le 65535) { $parsedPort } else { 8000 }
    $isLoop = ($h -eq "127.0.0.1" -or $h -eq "localhost" -or $h -eq "::1")
    $browse = if ($isLoop -or $h -eq "0.0.0.0" -or $h -eq "::") { "localhost" } else { $h }
    return @{
        BindHost   = $h
        BrowseHost = $browse
        BindMode   = if ($isLoop) { "loopback" } else { "lan" }
        Port       = $pNum
    }
}

function Format-HostUrl {
    param([string]$HostName, [int]$Port)
    $h = if ($HostName -match ":" -and -not $HostName.StartsWith("[")) { "[$HostName]" } else { $HostName }
    return "http://${h}:$Port"
}

function Get-LanUrls {
    param([int]$Port, [switch]$UseLanFlag)
    $py = "$ROOT\venv\Scripts\python.exe"
    if (-not (Test-Path $py)) { $py = "$ROOT\python\python.exe" }
    if (-not (Test-Path $py)) { $py = "python" }
    $bindArgs = @("$ROOT\scripts\bind_host.py")
    if ($UseLanFlag) { $bindArgs += "--lan" }
    $bindArgs += @("--urls", "$Port")
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = @(& $py @bindArgs 2>$null | Where-Object { $_ -is [string] -and $_.Trim() -ne "" })
    } catch {
        $out = @()
    } finally {
        $ErrorActionPreference = $prevEap
    }
    return $out
}

# ---------------------------------------------------------------------------
# WPF XAML Layout (Crucible dark palette)
# ---------------------------------------------------------------------------
[xml]$xaml = @"
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Crucible Launcher"
        Width="570"
        SizeToContent="Height"
        MinHeight="380"
        MaxHeight="780"
        ResizeMode="CanMinimize"
        WindowStartupLocation="CenterScreen"
        Background="#07090b"
        Foreground="#e6edec"
        FontFamily="Segoe UI">

    <Window.Resources>
        <SolidColorBrush x:Key="BgBrush" Color="#07090b"/>
        <SolidColorBrush x:Key="S1Brush" Color="#0d1013"/>
        <SolidColorBrush x:Key="S2Brush" Color="#11161a"/>
        <SolidColorBrush x:Key="S3Brush" Color="#161c21"/>
        <SolidColorBrush x:Key="LineBrush" Color="#1d252b"/>
        <SolidColorBrush x:Key="Line2Brush" Color="#28333b"/>
        <SolidColorBrush x:Key="FgBrush" Color="#e6edec"/>
        <SolidColorBrush x:Key="MuteBrush" Color="#9aa6a3"/>
        <SolidColorBrush x:Key="DimBrush" Color="#73827f"/>
        <SolidColorBrush x:Key="AccentBrush" Color="#10b981"/>
        <SolidColorBrush x:Key="Accent2Brush" Color="#34d399"/>
        <SolidColorBrush x:Key="OnAccentBrush" Color="#03130d"/>

        <Style x:Key="PrimaryBtn" TargetType="Button">
            <Setter Property="Background" Value="#10b981"/>
            <Setter Property="Foreground" Value="#03130d"/>
            <Setter Property="FontWeight" Value="SemiBold"/>
            <Setter Property="FontSize" Value="13.5"/>
            <Setter Property="Padding" Value="16,10"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="BorderThickness" Value="0"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="Button">
                        <Border x:Name="Bd" Background="{TemplateBinding Background}" CornerRadius="7" Padding="{TemplateBinding Padding}">
                            <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
                        </Border>
                        <ControlTemplate.Triggers>
                            <Trigger Property="IsMouseOver" Value="True">
                                <Setter TargetName="Bd" Property="Background" Value="#34d399"/>
                            </Trigger>
                            <Trigger Property="IsPressed" Value="True">
                                <Setter TargetName="Bd" Property="Background" Value="#0ea472"/>
                            </Trigger>
                            <Trigger Property="IsEnabled" Value="False">
                                <Setter TargetName="Bd" Property="Opacity" Value="0.45"/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>

        <Style x:Key="SecondaryBtn" TargetType="Button">
            <Setter Property="Background" Value="#11161a"/>
            <Setter Property="Foreground" Value="#e6edec"/>
            <Setter Property="FontWeight" Value="Medium"/>
            <Setter Property="FontSize" Value="12.5"/>
            <Setter Property="Padding" Value="14,8"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="BorderBrush" Value="#28333b"/>
            <Setter Property="BorderThickness" Value="1"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="Button">
                        <Border x:Name="Bd" Background="{TemplateBinding Background}" BorderBrush="{TemplateBinding BorderBrush}" BorderThickness="{TemplateBinding BorderThickness}" CornerRadius="7" Padding="{TemplateBinding Padding}">
                            <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
                        </Border>
                        <ControlTemplate.Triggers>
                            <Trigger Property="IsMouseOver" Value="True">
                                <Setter TargetName="Bd" Property="Background" Value="#161c21"/>
                                <Setter TargetName="Bd" Property="BorderBrush" Value="#10b981"/>
                            </Trigger>
                            <Trigger Property="IsEnabled" Value="False">
                                <Setter TargetName="Bd" Property="Opacity" Value="0.45"/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>

        <Style x:Key="DangerBtn" TargetType="Button">
            <Setter Property="Background" Value="#2a130d"/>
            <Setter Property="Foreground" Value="#f3a696"/>
            <Setter Property="FontWeight" Value="Medium"/>
            <Setter Property="FontSize" Value="12.5"/>
            <Setter Property="Padding" Value="14,8"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="BorderBrush" Value="#7f3b2c"/>
            <Setter Property="BorderThickness" Value="1"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="Button">
                        <Border x:Name="Bd" Background="{TemplateBinding Background}" BorderBrush="{TemplateBinding BorderBrush}" BorderThickness="{TemplateBinding BorderThickness}" CornerRadius="7" Padding="{TemplateBinding Padding}">
                            <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
                        </Border>
                        <ControlTemplate.Triggers>
                            <Trigger Property="IsMouseOver" Value="True">
                                <Setter TargetName="Bd" Property="Background" Value="#3f1c13"/>
                                <Setter TargetName="Bd" Property="BorderBrush" Value="#d6624a"/>
                            </Trigger>
                            <Trigger Property="IsEnabled" Value="False">
                                <Setter TargetName="Bd" Property="Opacity" Value="0.45"/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>

        <Style x:Key="DarkCheckBox" TargetType="CheckBox">
            <Setter Property="Foreground" Value="#e6edec"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="VerticalContentAlignment" Value="Top"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="CheckBox">
                        <StackPanel Orientation="Horizontal" VerticalAlignment="Top">
                            <Border x:Name="Box" Width="16" Height="16" CornerRadius="4" Margin="0,2,0,0"
                                    Background="#07090b" BorderBrush="#28333b" BorderThickness="1.5">
                                <Path x:Name="Mark" Data="M 3,8 L 6.5,11.5 L 13,4.5" Stroke="#03130d" StrokeThickness="2.2"
                                      StrokeStartLineCap="Round" StrokeEndLineCap="Round" Visibility="Collapsed"/>
                            </Border>
                            <ContentPresenter Margin="8,0,0,0" VerticalAlignment="Center"/>
                        </StackPanel>
                        <ControlTemplate.Triggers>
                            <Trigger Property="IsChecked" Value="True">
                                <Setter TargetName="Box" Property="Background" Value="#10b981"/>
                                <Setter TargetName="Box" Property="BorderBrush" Value="#10b981"/>
                                <Setter TargetName="Mark" Property="Visibility" Value="Visible"/>
                            </Trigger>
                            <Trigger Property="IsEnabled" Value="False">
                                <Setter TargetName="Box" Property="Opacity" Value="0.65"/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>
    </Window.Resources>

    <DockPanel LastChildFill="True">

        <!-- Header -->
        <Border DockPanel.Dock="Top" Padding="20,16" BorderBrush="#1d252b" BorderThickness="0,0,0,1" Background="#07090b">
            <DockPanel LastChildFill="False">
                <StackPanel Orientation="Horizontal" DockPanel.Dock="Left" VerticalAlignment="Center">
                    <Image x:Name="HeaderIcon" Width="36" Height="36" Margin="0,0,12,0" RenderOptions.BitmapScalingMode="HighQuality"/>
                    <StackPanel VerticalAlignment="Center">
                        <StackPanel Orientation="Horizontal" VerticalAlignment="Center">
                            <TextBlock Text="Crucible" FontSize="17" FontWeight="SemiBold" Foreground="#e6edec"/>
                            <Border Margin="8,0,0,0" Padding="7,2" CornerRadius="10" Background="#11161a" BorderBrush="#1d252b" BorderThickness="1" VerticalAlignment="Center">
                                <TextBlock x:Name="InstallModeText" Text="Git install" FontSize="11" FontFamily="Consolas" Foreground="#9aa6a3"/>
                            </Border>
                        </StackPanel>
                        <TextBlock Text="Dataset curation &amp; preparation" FontSize="12" Foreground="#73827f" Margin="0,1,0,0"/>
                    </StackPanel>
                </StackPanel>

                <StackPanel Orientation="Horizontal" DockPanel.Dock="Right" VerticalAlignment="Center">
                    <Border Padding="8,4" CornerRadius="6" Background="#0d1013" BorderBrush="#1d252b" BorderThickness="1" VerticalAlignment="Center">
                        <TextBlock x:Name="VersionBadgeText" Text="v0.0.0" FontSize="12" FontFamily="Consolas" Foreground="#9aa6a3"/>
                    </Border>
                    <Button x:Name="HeaderUpdateBadge" Visibility="Collapsed" Margin="8,0,0,0" Cursor="Hand" VerticalAlignment="Center">
                        <Button.Template>
                            <ControlTemplate TargetType="Button">
                                <Border x:Name="UBd" Padding="9,4" CornerRadius="6" Background="#0d2920" BorderBrush="#185c45" BorderThickness="1">
                                    <StackPanel Orientation="Horizontal" VerticalAlignment="Center">
                                        <Ellipse Width="6" Height="6" Fill="#34d399" Margin="0,0,6,0"/>
                                        <TextBlock x:Name="UpdateBadgeLabel" Text="{TemplateBinding Content}" FontSize="12" FontWeight="Medium" Foreground="#34d399"/>
                                    </StackPanel>
                                </Border>
                                <ControlTemplate.Triggers>
                                    <Trigger Property="IsMouseOver" Value="True">
                                        <Setter TargetName="UBd" Property="Background" Value="#123a2d"/>
                                        <Setter TargetName="UBd" Property="BorderBrush" Value="#34d399"/>
                                    </Trigger>
                                </ControlTemplate.Triggers>
                            </ControlTemplate>
                        </Button.Template>
                    </Button>
                </StackPanel>
            </DockPanel>
        </Border>

        <!-- Footer: Collapsible Activity Log -->
        <Border DockPanel.Dock="Bottom" Background="#0a0d10" BorderBrush="#1d252b" BorderThickness="0,1,0,0">
            <StackPanel>
                <Grid Margin="20,8">
                    <Grid.ColumnDefinitions>
                        <ColumnDefinition Width="*"/>
                        <ColumnDefinition Width="Auto"/>
                    </Grid.ColumnDefinitions>
                    <Button x:Name="LogToggleBtn" Grid.Column="0" HorizontalAlignment="Stretch" HorizontalContentAlignment="Left" Cursor="Hand" Background="Transparent" BorderThickness="0">
                        <Button.Template>
                            <ControlTemplate TargetType="Button">
                                <StackPanel Orientation="Horizontal" Background="Transparent">
                                    <TextBlock x:Name="LogArrow" Text="+" FontFamily="Consolas" FontSize="12" Foreground="#9aa6a3" Width="14"/>
                                    <TextBlock Text="Activity log" FontSize="12" Foreground="#9aa6a3"/>
                                    <TextBlock x:Name="LogStatusHint" Text="  (click to inspect output)" FontSize="11.5" FontFamily="Consolas" Foreground="#5e6a68"/>
                                </StackPanel>
                            </ControlTemplate>
                        </Button.Template>
                    </Button>
                    <Button x:Name="CopyLogBtn" Grid.Column="1" Content="Copy log" Visibility="Collapsed" Style="{StaticResource SecondaryBtn}" Padding="8,3" FontSize="11"/>
                </Grid>
                <Border x:Name="LogPanel" Visibility="Collapsed" Margin="20,0,20,14" Background="#050708" BorderBrush="#1d252b" BorderThickness="1" CornerRadius="7" Padding="8">
                    <TextBox x:Name="LogTextBox"
                             Height="145"
                             IsReadOnly="True"
                             AcceptsReturn="True"
                             TextWrapping="Wrap"
                             VerticalScrollBarVisibility="Auto"
                             Background="Transparent"
                             Foreground="#9aa6a3"
                             BorderThickness="0"
                             FontFamily="Consolas"
                             FontSize="11.5"/>
                </Border>
            </StackPanel>
        </Border>

        <!-- Main Body Views -->
        <Grid Margin="20,18">

            <!-- VIEW 1: SETUP / COMPONENTS -->
            <StackPanel x:Name="ViewSetup" Visibility="Collapsed">
                <TextBlock Text="Choose what to install" FontSize="14.5" FontWeight="SemiBold" Foreground="#e6edec"/>
                <TextBlock x:Name="SetupSubtitle" Text="Review what will be downloaded into this folder before installing." FontSize="12" Foreground="#9aa6a3" TextWrapping="Wrap" Margin="0,3,0,12"/>

                <!-- Optional Git Prereqs Row (shown only on Git install when Python or Node missing) -->
                <Border x:Name="SetupPrereqCard" Visibility="Collapsed" Background="#11161a" BorderBrush="#1d252b" BorderThickness="1" CornerRadius="8" Padding="12,10" Margin="0,0,0,8">
                    <Grid>
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width="Auto"/>
                            <ColumnDefinition Width="*"/>
                        </Grid.ColumnDefinitions>
                        <CheckBox x:Name="ChkPrereqs" Style="{StaticResource DarkCheckBox}" IsChecked="True" Grid.Column="0"/>
                        <StackPanel Grid.Column="1" Margin="2,0,0,0">
                            <StackPanel Orientation="Horizontal">
                                <TextBlock x:Name="SetupPrereqTitle" Text="Install missing Python / Node.js" FontSize="13" FontWeight="Medium" Foreground="#e6edec"/>
                                <Border Margin="8,0,0,0" Padding="7,1" CornerRadius="9" Background="#0d2920" BorderBrush="#185c45" BorderThickness="1">
                                    <TextBlock Text="Recommended" FontSize="11" Foreground="#34d399"/>
                                </Border>
                            </StackPanel>
                            <TextBlock Text="Installs via Windows winget (user scope, no admin needed) and builds the frontend." FontSize="11.5" Foreground="#9aa6a3" TextWrapping="Wrap" Margin="0,3,0,0"/>
                        </StackPanel>
                    </Grid>
                </Border>

                <!-- Core (Required, locked) -->
                <Border Background="#0d1013" BorderBrush="#1d252b" BorderThickness="1" CornerRadius="8" Padding="12,10" Margin="0,0,0,8">
                    <Grid>
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width="Auto"/>
                            <ColumnDefinition Width="*"/>
                            <ColumnDefinition Width="Auto"/>
                        </Grid.ColumnDefinitions>
                        <CheckBox Style="{StaticResource DarkCheckBox}" IsChecked="True" IsEnabled="False" Grid.Column="0"/>
                        <StackPanel Grid.Column="1" Margin="2,0,8,0">
                            <StackPanel Orientation="Horizontal">
                                <TextBlock Text="Crucible core packages" FontSize="13" FontWeight="Medium" Foreground="#e6edec"/>
                                <Border Margin="8,0,0,0" Padding="7,1" CornerRadius="9" Background="#161c21" BorderBrush="#28333b" BorderThickness="1">
                                    <TextBlock Text="Required" FontSize="11" Foreground="#e6edec"/>
                                </Border>
                            </StackPanel>
                            <TextBlock Text="Server, database, captioning, quality scoring, upscaling, and image tools (requirements.txt)." FontSize="11.5" Foreground="#9aa6a3" TextWrapping="Wrap" Margin="0,3,0,0"/>
                        </StackPanel>
                        <TextBlock Text="~450 MB" Grid.Column="2" FontSize="11.5" FontFamily="Consolas" Foreground="#73827f" VerticalAlignment="Top"/>
                    </Grid>
                </Border>

                <!-- PyTorch GPU -->
                <Border Background="#11161a" BorderBrush="#1d252b" BorderThickness="1" CornerRadius="8" Padding="12,10" Margin="0,0,0,8">
                    <Grid>
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width="Auto"/>
                            <ColumnDefinition Width="*"/>
                            <ColumnDefinition Width="Auto"/>
                        </Grid.ColumnDefinitions>
                        <CheckBox x:Name="ChkCuda" Style="{StaticResource DarkCheckBox}" IsChecked="True" Grid.Column="0"/>
                        <StackPanel Grid.Column="1" Margin="2,0,8,0">
                            <StackPanel Orientation="Horizontal">
                                <TextBlock Text="PyTorch GPU support (NVIDIA CUDA)" FontSize="13" FontWeight="Medium" Foreground="#e6edec"/>
                                <Border x:Name="CudaBadge" Margin="8,0,0,0" Padding="7,1" CornerRadius="9" Background="#0d2920" BorderBrush="#185c45" BorderThickness="1">
                                    <TextBlock x:Name="CudaBadgeText" Text="Recommended" FontSize="11" Foreground="#34d399"/>
                                </Border>
                            </StackPanel>
                            <TextBlock x:Name="CudaDescText" Text="Checking for NVIDIA GPU..." FontSize="11.5" Foreground="#9aa6a3" TextWrapping="Wrap" Margin="0,3,0,0"/>
                        </StackPanel>
                        <TextBlock x:Name="CudaSizeText" Text="~2.5 GB" Grid.Column="2" FontSize="11.5" FontFamily="Consolas" Foreground="#73827f" VerticalAlignment="Top"/>
                    </Grid>
                </Border>

                <!-- SAM 2 -->
                <Border Background="#11161a" BorderBrush="#1d252b" BorderThickness="1" CornerRadius="8" Padding="12,10" Margin="0,0,0,8">
                    <Grid>
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width="Auto"/>
                            <ColumnDefinition Width="*"/>
                            <ColumnDefinition Width="Auto"/>
                        </Grid.ColumnDefinitions>
                        <CheckBox x:Name="ChkSam2" Style="{StaticResource DarkCheckBox}" IsChecked="True" Grid.Column="0"/>
                        <StackPanel Grid.Column="1" Margin="2,0,8,0">
                            <StackPanel Orientation="Horizontal">
                                <TextBlock Text="SAM 2 - Object masking" FontSize="13" FontWeight="Medium" Foreground="#e6edec"/>
                                <Border Margin="8,0,0,0" Padding="7,1" CornerRadius="9" Background="#0d2920" BorderBrush="#185c45" BorderThickness="1">
                                    <TextBlock Text="Recommended" FontSize="11" Foreground="#34d399"/>
                                </Border>
                            </StackPanel>
                            <TextBlock Text="Enables Grounded SAM 2 subject masks and Crop to Subject." FontSize="11.5" Foreground="#9aa6a3" TextWrapping="Wrap" Margin="0,3,0,0"/>
                        </StackPanel>
                        <TextBlock Text="~50 MB" Grid.Column="2" FontSize="11.5" FontFamily="Consolas" Foreground="#73827f" VerticalAlignment="Top"/>
                    </Grid>
                </Border>

                <!-- SAM 3 -->
                <Border Background="#11161a" BorderBrush="#1d252b" BorderThickness="1" CornerRadius="8" Padding="12,10" Margin="0,0,0,14">
                    <Grid>
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width="Auto"/>
                            <ColumnDefinition Width="*"/>
                            <ColumnDefinition Width="Auto"/>
                        </Grid.ColumnDefinitions>
                        <CheckBox x:Name="ChkSam3" Style="{StaticResource DarkCheckBox}" IsChecked="False" Grid.Column="0"/>
                        <StackPanel Grid.Column="1" Margin="2,0,8,0">
                            <StackPanel Orientation="Horizontal">
                                <TextBlock Text="SAM 3 - Text-prompt masking" FontSize="13" FontWeight="Medium" Foreground="#e6edec"/>
                                <Border Margin="8,0,0,0" Padding="7,1" CornerRadius="9" Background="#11161a" BorderBrush="#1d252b" BorderThickness="1">
                                    <TextBlock Text="Optional" FontSize="11" Foreground="#9aa6a3"/>
                                </Border>
                            </StackPanel>
                            <TextBlock Text="Installs SAM 3 + Triton for Windows. Also needs sam3.safetensors in models\sam3\." FontSize="11.5" Foreground="#9aa6a3" TextWrapping="Wrap" Margin="0,3,0,0"/>
                        </StackPanel>
                        <TextBlock Text="~65 MB" Grid.Column="2" FontSize="11.5" FontFamily="Consolas" Foreground="#73827f" VerticalAlignment="Top"/>
                    </Grid>
                </Border>

                <!-- Setup Footer -->
                <Border BorderBrush="#1d252b" BorderThickness="0,1,0,0" Padding="0,12,0,0">
                    <DockPanel LastChildFill="False">
                        <StackPanel Orientation="Horizontal" DockPanel.Dock="Left" VerticalAlignment="Center">
                            <TextBlock Text="Estimated download: " FontSize="12" Foreground="#9aa6a3"/>
                            <TextBlock x:Name="SetupSizeEstimate" Text="~3.0 GB" FontSize="12" FontFamily="Consolas" FontWeight="SemiBold" Foreground="#e6edec"/>
                        </StackPanel>
                        <StackPanel Orientation="Horizontal" DockPanel.Dock="Right">
                            <Button x:Name="BtnSetupBack" Content="Back" Style="{StaticResource SecondaryBtn}" Margin="0,0,8,0"/>
                            <Button x:Name="BtnDoInstall" Content="Install selected" Style="{StaticResource PrimaryBtn}"/>
                        </StackPanel>
                    </DockPanel>
                </Border>
            </StackPanel>

            <!-- VIEW 2: READY (EVERYDAY) -->
            <StackPanel x:Name="ViewReady" Visibility="Collapsed">
                <Border Background="#0d1013" BorderBrush="#1d252b" BorderThickness="1" CornerRadius="8" Padding="14,12" Margin="0,0,0,14">
                    <DockPanel LastChildFill="False">
                        <StackPanel Orientation="Horizontal" DockPanel.Dock="Left" VerticalAlignment="Center">
                            <Ellipse Width="10" Height="10" Fill="#5e6a68" Margin="0,0,11,0"/>
                            <StackPanel>
                                <TextBlock Text="Ready to start" FontSize="13.5" FontWeight="SemiBold" Foreground="#e6edec"/>
                                <TextBlock x:Name="ReadyUrlText" Text="http://localhost:8000" FontSize="12" FontFamily="Consolas" Foreground="#73827f"/>
                            </StackPanel>
                        </StackPanel>
                        <TextBlock x:Name="ReadyGpuBadge" Text="" DockPanel.Dock="Right" VerticalAlignment="Center" FontSize="12" FontFamily="Consolas" Foreground="#9aa6a3"/>
                    </DockPanel>
                </Border>

                <Border x:Name="IncompleteUpdateBanner" Visibility="Collapsed" Margin="0,0,0,12" Padding="11,9" CornerRadius="7"
                        Background="#2a1f0c" BorderBrush="#6e501b" BorderThickness="1">
                    <TextBlock x:Name="IncompleteUpdateText"
                               Text="A previous update did not finish. Click Resume Update to complete it."
                               FontSize="12" Foreground="#ebd09b" TextWrapping="Wrap"/>
                </Border>

                <Button x:Name="BtnStart" Content="Start Crucible" Style="{StaticResource PrimaryBtn}" Margin="0,0,0,10" Padding="16,12"/>

                <Grid Margin="0,0,0,14">
                    <Grid.ColumnDefinitions>
                        <ColumnDefinition Width="*"/>
                        <ColumnDefinition Width="10"/>
                        <ColumnDefinition Width="*"/>
                    </Grid.ColumnDefinitions>
                    <Button x:Name="BtnOpenUpdate" Grid.Column="0" Style="{StaticResource SecondaryBtn}" Padding="12,9">
                        <StackPanel Orientation="Horizontal" VerticalAlignment="Center">
                            <TextBlock x:Name="BtnOpenUpdateLabel" Text="Update"/>
                            <Ellipse x:Name="ReadyUpdateDot" Width="7" Height="7" Fill="#34d399" Margin="7,0,0,0" Visibility="Collapsed"/>
                        </StackPanel>
                    </Button>
                    <Button x:Name="BtnOpenSetup" Grid.Column="2" Content="Setup / Components" Style="{StaticResource SecondaryBtn}" Padding="12,9"/>
                </Grid>

                <!-- Launch options -->
                <Border Background="#0d1013" BorderBrush="#1d252b" BorderThickness="1" CornerRadius="8" Padding="14,12">
                    <StackPanel>
                        <TextBlock Text="LAUNCH OPTIONS" FontSize="11" FontWeight="SemiBold" Foreground="#73827f" Margin="0,0,0,10"/>
                        <DockPanel LastChildFill="False">
                            <CheckBox x:Name="ChkLan" Style="{StaticResource DarkCheckBox}" DockPanel.Dock="Left" VerticalAlignment="Center">
                                <TextBlock FontSize="12.5" Foreground="#e6edec">
                                    <Run Text="Allow LAN access "/>
                                    <Run Text="(--lan)" FontFamily="Consolas" Foreground="#73827f"/>
                                </TextBlock>
                            </CheckBox>
                            <StackPanel Orientation="Horizontal" DockPanel.Dock="Right" VerticalAlignment="Center">
                                <TextBlock Text="Port" FontSize="12" Foreground="#9aa6a3" VerticalAlignment="Center" Margin="0,0,8,0"/>
                                <TextBox x:Name="PortTextBox" Text="8000" Width="66" MaxLength="5" Padding="6,4"
                                         HorizontalContentAlignment="Center"
                                         Background="#07090b" Foreground="#e6edec" BorderBrush="#28333b" BorderThickness="1"
                                         CaretBrush="#10b981" FontFamily="Consolas" FontSize="12"/>
                            </StackPanel>
                        </DockPanel>
                        <Border x:Name="LanWarningBox" Visibility="Collapsed" Margin="0,10,0,0" Padding="10,8" CornerRadius="6"
                                Background="#2a1f0c" BorderBrush="#6e501b" BorderThickness="1">
                            <TextBlock Text="Crucible has no login screen. Anyone on your local network can open it while LAN access is enabled."
                                       FontSize="11.5" Foreground="#ebd09b" TextWrapping="Wrap"/>
                        </Border>
                    </StackPanel>
                </Border>
            </StackPanel>

            <!-- VIEW 3: RUNNING / BUSY -->
            <StackPanel x:Name="ViewRunning" Visibility="Collapsed">
                <Border x:Name="RunningStatusCard" Background="#0d1013" BorderBrush="#185c45" BorderThickness="1" CornerRadius="8" Padding="14,12" Margin="0,0,0,14">
                    <DockPanel LastChildFill="False">
                        <StackPanel Orientation="Horizontal" DockPanel.Dock="Left" VerticalAlignment="Center">
                            <Ellipse x:Name="RunningDot" Width="10" Height="10" Fill="#10b981" Margin="0,0,11,0"/>
                            <StackPanel>
                                <TextBlock x:Name="RunningTitle" Text="Crucible is running" FontSize="13.5" FontWeight="SemiBold" Foreground="#e6edec"/>
                                <TextBlock x:Name="RunningUrlText" Text="http://localhost:8000" FontSize="12" FontFamily="Consolas" Foreground="#34d399"/>
                                <TextBlock x:Name="RunningLanText" Text="" Visibility="Collapsed" FontSize="11.5" FontFamily="Consolas" Foreground="#9aa6a3" Margin="0,2,0,0"/>
                            </StackPanel>
                        </StackPanel>
                        <Border DockPanel.Dock="Right" Padding="8,3" CornerRadius="10" Background="#0d2920" VerticalAlignment="Center">
                            <TextBlock x:Name="RunningPill" Text="Online" FontSize="11.5" Foreground="#34d399"/>
                        </Border>
                    </DockPanel>
                </Border>

                <Button x:Name="BtnOpenBrowser" Content="Open in browser" Style="{StaticResource PrimaryBtn}" Margin="0,0,0,10" Padding="16,12"/>

                <Grid x:Name="RunningControlsGrid" Margin="0,0,0,12">
                    <Grid.ColumnDefinitions>
                        <ColumnDefinition Width="*"/>
                        <ColumnDefinition Width="10"/>
                        <ColumnDefinition Width="*"/>
                    </Grid.ColumnDefinitions>
                    <Button x:Name="BtnRestart" Grid.Column="0" Content="Restart server" Style="{StaticResource SecondaryBtn}" Padding="12,9"/>
                    <Button x:Name="BtnStop" Grid.Column="2" Content="Stop server" Style="{StaticResource DangerBtn}" Padding="12,9"/>
                </Grid>

                <Button x:Name="BtnCancelTask" Content="Cancel" Visibility="Collapsed" Style="{StaticResource DangerBtn}" Padding="12,9" Margin="0,0,0,12"/>

                <TextBlock x:Name="RunningHintText" Text="Keep this window open while using Crucible. Closing it stops the server cleanly."
                           FontSize="11.5" Foreground="#73827f" TextAlignment="Center" TextWrapping="Wrap"/>
            </StackPanel>

            <!-- VIEW 4: UPDATE -->
            <StackPanel x:Name="ViewUpdate" Visibility="Collapsed">
                <Border Background="#0d1013" BorderBrush="#185c45" BorderThickness="1" CornerRadius="8" Padding="14,12" Margin="0,0,0,12">
                    <StackPanel>
                        <DockPanel LastChildFill="True" Margin="0,0,0,6">
                            <Button x:Name="BtnReleaseNotes" Content="Release notes" DockPanel.Dock="Right" VerticalAlignment="Top" Margin="10,2,0,0" Cursor="Hand" Background="Transparent" BorderThickness="0">
                                <Button.Template>
                                    <ControlTemplate TargetType="Button">
                                        <TextBlock Text="{TemplateBinding Content}" FontSize="12" Foreground="#34d399" TextDecorations="Underline"/>
                                    </ControlTemplate>
                                </Button.Template>
                            </Button>
                            <TextBlock x:Name="UpdateHeaderText" Text="Check for updates" FontSize="13.5" FontWeight="SemiBold" Foreground="#e6edec" TextWrapping="Wrap"/>
                        </DockPanel>
                        <TextBlock x:Name="UpdateHowText" Text="" FontSize="12" Foreground="#9aa6a3" TextWrapping="Wrap"/>
                    </StackPanel>
                </Border>

                <TextBlock Text="AFTER UPDATING APP FILES, ALSO UPDATE:" FontSize="11" FontWeight="SemiBold" Foreground="#73827f" Margin="0,0,0,8"/>

                <Border Background="#11161a" BorderBrush="#1d252b" BorderThickness="1" CornerRadius="8" Padding="12,9" Margin="0,0,0,8">
                    <Grid>
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width="Auto"/>
                            <ColumnDefinition Width="*"/>
                        </Grid.ColumnDefinitions>
                        <CheckBox x:Name="ChkUpdCore" Style="{StaticResource DarkCheckBox}" IsChecked="True" Grid.Column="0"/>
                        <StackPanel Grid.Column="1" Margin="2,0,0,0">
                            <StackPanel Orientation="Horizontal">
                                <TextBlock Text="Core Python packages (requirements.txt)" FontSize="12.5" FontWeight="Medium" Foreground="#e6edec"/>
                                <Border Margin="8,0,0,0" Padding="7,1" CornerRadius="9" Background="#0d2920" BorderBrush="#185c45" BorderThickness="1">
                                    <TextBlock Text="Recommended" FontSize="11" Foreground="#34d399"/>
                                </Border>
                            </StackPanel>
                            <TextBlock Text="Installs any new or updated libraries required by the new version." FontSize="11.5" Foreground="#9aa6a3" TextWrapping="Wrap" Margin="0,2,0,0"/>
                        </StackPanel>
                    </Grid>
                </Border>

                <Border Background="#11161a" BorderBrush="#1d252b" BorderThickness="1" CornerRadius="8" Padding="12,9" Margin="0,0,0,8">
                    <Grid>
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width="Auto"/>
                            <ColumnDefinition Width="*"/>
                        </Grid.ColumnDefinitions>
                        <CheckBox x:Name="ChkUpdSam2" Style="{StaticResource DarkCheckBox}" IsChecked="False" Grid.Column="0"/>
                        <StackPanel Grid.Column="1" Margin="2,0,0,0" Orientation="Horizontal">
                            <TextBlock Text="SAM 2" FontSize="12.5" FontWeight="Medium" Foreground="#e6edec"/>
                            <Border Margin="8,0,0,0" Padding="7,1" CornerRadius="9" Background="#11161a" BorderBrush="#1d252b" BorderThickness="1">
                                <TextBlock x:Name="UpdSam2Status" Text="Not installed" FontSize="11" Foreground="#9aa6a3"/>
                            </Border>
                        </StackPanel>
                    </Grid>
                </Border>

                <Border Background="#11161a" BorderBrush="#1d252b" BorderThickness="1" CornerRadius="8" Padding="12,9" Margin="0,0,0,14">
                    <Grid>
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width="Auto"/>
                            <ColumnDefinition Width="*"/>
                        </Grid.ColumnDefinitions>
                        <CheckBox x:Name="ChkUpdSam3" Style="{StaticResource DarkCheckBox}" IsChecked="False" Grid.Column="0"/>
                        <StackPanel Grid.Column="1" Margin="2,0,0,0" Orientation="Horizontal">
                            <TextBlock Text="SAM 3" FontSize="12.5" FontWeight="Medium" Foreground="#e6edec"/>
                            <Border Margin="8,0,0,0" Padding="7,1" CornerRadius="9" Background="#11161a" BorderBrush="#1d252b" BorderThickness="1">
                                <TextBlock x:Name="UpdSam3Status" Text="Not installed" FontSize="11" Foreground="#9aa6a3"/>
                            </Border>
                        </StackPanel>
                    </Grid>
                </Border>

                <Border BorderBrush="#1d252b" BorderThickness="0,1,0,0" Padding="0,12,0,0">
                    <StackPanel Orientation="Horizontal" HorizontalAlignment="Right">
                        <Button x:Name="BtnUpdateCancel" Content="Cancel" Style="{StaticResource SecondaryBtn}" Margin="0,0,8,0"/>
                        <Button x:Name="BtnDoUpdate" Content="Download &amp; Update" Style="{StaticResource PrimaryBtn}"/>
                    </StackPanel>
                </Border>
            </StackPanel>

        </Grid>
    </DockPanel>
</Window>
"@

$reader = New-Object System.Xml.XmlNodeReader $xaml
$window = [Windows.Markup.XamlReader]::Load($reader)

# Grab named controls
function Get-Ctrl([string]$Name) { return $window.FindName($Name) }

$HeaderIcon       = Get-Ctrl "HeaderIcon"
$InstallModeText  = Get-Ctrl "InstallModeText"
$VersionBadgeText = Get-Ctrl "VersionBadgeText"
$HeaderUpdateBadge = Get-Ctrl "HeaderUpdateBadge"

$LogToggleBtn     = Get-Ctrl "LogToggleBtn"
$CopyLogBtn       = Get-Ctrl "CopyLogBtn"
$LogPanel         = Get-Ctrl "LogPanel"
$LogTextBox       = Get-Ctrl "LogTextBox"

$ViewSetup        = Get-Ctrl "ViewSetup"
$SetupSubtitle    = Get-Ctrl "SetupSubtitle"
$SetupPrereqCard  = Get-Ctrl "SetupPrereqCard"
$SetupPrereqTitle = Get-Ctrl "SetupPrereqTitle"
$ChkPrereqs       = Get-Ctrl "ChkPrereqs"
$ChkCuda          = Get-Ctrl "ChkCuda"
$CudaBadge        = Get-Ctrl "CudaBadge"
$CudaBadgeText    = Get-Ctrl "CudaBadgeText"
$CudaDescText     = Get-Ctrl "CudaDescText"
$CudaSizeText     = Get-Ctrl "CudaSizeText"
$ChkSam2          = Get-Ctrl "ChkSam2"
$ChkSam3          = Get-Ctrl "ChkSam3"
$SetupSizeEstimate = Get-Ctrl "SetupSizeEstimate"
$BtnSetupBack     = Get-Ctrl "BtnSetupBack"
$BtnDoInstall     = Get-Ctrl "BtnDoInstall"

$ViewReady        = Get-Ctrl "ViewReady"
$IncompleteUpdateBanner = Get-Ctrl "IncompleteUpdateBanner"
$IncompleteUpdateText   = Get-Ctrl "IncompleteUpdateText"
$ReadyUrlText     = Get-Ctrl "ReadyUrlText"
$ReadyGpuBadge    = Get-Ctrl "ReadyGpuBadge"
$BtnStart         = Get-Ctrl "BtnStart"
$BtnOpenUpdate    = Get-Ctrl "BtnOpenUpdate"
$BtnOpenUpdateLabel = Get-Ctrl "BtnOpenUpdateLabel"
$ReadyUpdateDot   = Get-Ctrl "ReadyUpdateDot"
$BtnOpenSetup     = Get-Ctrl "BtnOpenSetup"
$ChkLan           = Get-Ctrl "ChkLan"
$PortTextBox      = Get-Ctrl "PortTextBox"
$LanWarningBox    = Get-Ctrl "LanWarningBox"

$ViewRunning      = Get-Ctrl "ViewRunning"
$RunningTitle     = Get-Ctrl "RunningTitle"
$RunningUrlText   = Get-Ctrl "RunningUrlText"
$RunningLanText   = Get-Ctrl "RunningLanText"
$RunningPill      = Get-Ctrl "RunningPill"
$BtnOpenBrowser   = Get-Ctrl "BtnOpenBrowser"
$RunningControlsGrid = Get-Ctrl "RunningControlsGrid"
$BtnRestart       = Get-Ctrl "BtnRestart"
$BtnStop          = Get-Ctrl "BtnStop"
$BtnCancelTask    = Get-Ctrl "BtnCancelTask"
$RunningHintText  = Get-Ctrl "RunningHintText"

$ViewUpdate       = Get-Ctrl "ViewUpdate"
$UpdateHeaderText = Get-Ctrl "UpdateHeaderText"
$BtnReleaseNotes  = Get-Ctrl "BtnReleaseNotes"
$UpdateHowText    = Get-Ctrl "UpdateHowText"
$ChkUpdCore       = Get-Ctrl "ChkUpdCore"
$ChkUpdSam2       = Get-Ctrl "ChkUpdSam2"
$UpdSam2Status    = Get-Ctrl "UpdSam2Status"
$ChkUpdSam3       = Get-Ctrl "ChkUpdSam3"
$UpdSam3Status    = Get-Ctrl "UpdSam3Status"
$BtnUpdateCancel  = Get-Ctrl "BtnUpdateCancel"
$BtnDoUpdate      = Get-Ctrl "BtnDoUpdate"

# Load real Crucible icons without holding open file handles on disk (safe for portable updates).
$iconPngPath = Join-Path $ROOT "docs\images\icons\crucible-icon-256.png"
$iconIcoPath = Join-Path $ROOT "docs\images\icons\crucible.ico"
$fallbackBmp = $null
if (Test-Path -LiteralPath $iconPngPath) {
    try {
        $pngBytes = [System.IO.File]::ReadAllBytes($iconPngPath)
        $pngStream = New-Object System.IO.MemoryStream(, $pngBytes)
        try {
            $bmp = New-Object System.Windows.Media.Imaging.BitmapImage
            $bmp.BeginInit()
            $bmp.StreamSource = $pngStream
            $bmp.CacheOption = [System.Windows.Media.Imaging.BitmapCacheOption]::OnLoad
            $bmp.EndInit()
            $bmp.Freeze()
            $HeaderIcon.Source = $bmp
            $fallbackBmp = $bmp
        } finally {
            $pngStream.Dispose()
        }
    } catch { }
}
if (Test-Path -LiteralPath $iconIcoPath) {
    try {
        $icoBytes = [System.IO.File]::ReadAllBytes($iconIcoPath)
        $icoStream = New-Object System.IO.MemoryStream(, $icoBytes)
        try {
            $icoFrame = [System.Windows.Media.Imaging.BitmapFrame]::Create(
                $icoStream,
                [System.Windows.Media.Imaging.BitmapCreateOptions]::PreservePixelFormat,
                [System.Windows.Media.Imaging.BitmapCacheOption]::OnLoad
            )
            $icoFrame.Freeze()
            $window.Icon = $icoFrame
        } finally {
            $icoStream.Dispose()
        }
    } catch {
        if ($fallbackBmp) { $window.Icon = $fallbackBmp }
    }
} elseif ($fallbackBmp) {
    $window.Icon = $fallbackBmp
}

# Apply Windows taskbar identity, multi-size Win32 icons, and dark title bar once HWND exists.
$script:WindowHwnd = [IntPtr]::Zero
$script:WindowIconHandles = $null
$window.Add_SourceInitialized({
    try {
        $helper = New-Object System.Windows.Interop.WindowInteropHelper($window)
        $script:WindowHwnd = $helper.Handle
        $psHost = (Get-Process -Id $PID).Path
        if (-not $psHost) { $psHost = "powershell.exe" }
        $launcherScriptPath = Join-Path $ROOT "scripts\launcher.ps1"
        $relaunchCmd = "`"$psHost`" -STA -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcherScriptPath`""
        # 0x000b0907 is #07090b in Windows COLORREF (BGR) byte order.
        $script:WindowIconHandles = [CrucibleLauncher.WindowShellHelper]::ApplyWindowIdentity(
            $script:WindowHwnd,
            $script:AppUserModelId,
            "Crucible",
            $relaunchCmd,
            $iconIcoPath,
            0x000b0907
        )
        $hwndSource = [System.Windows.Interop.HwndSource]::FromHwnd($script:WindowHwnd)
        if ($hwndSource) {
            $hwndSource.AddHook({
                param([IntPtr]$h, [int]$msg, [IntPtr]$wParam, [IntPtr]$lParam, [ref]$handled)
                if ($msg -eq 0x0002) {
                    try {
                        [CrucibleLauncher.WindowShellHelper]::ClearWindowIdentity($h, $script:WindowIconHandles)
                        $script:WindowIconHandles = $null
                    } catch { }
                }
                return [IntPtr]::Zero
            })
        }
    } catch { }
})
$window.Add_Closed({
    try {
        [CrucibleLauncher.WindowShellHelper]::ClearWindowIdentity($script:WindowHwnd, $script:WindowIconHandles)
        $script:WindowIconHandles = $null
    } catch { }
})

# ---------------------------------------------------------------------------
# App State
# ---------------------------------------------------------------------------
Restore-InterruptedUpdateOnStartup
$script:IsPortable     = Test-IsPortable
$script:LocalVersion   = Get-LocalVersion
$script:HasVenv        = Test-VenvPresent -AllowRepair
$script:MissingPrereqs = @(Test-MissingGitPrereqs)
$script:BindInfo       = Get-BindHostInfo
$script:BindHost       = $script:BindInfo.BindHost
$script:BrowseHost     = $script:BindInfo.BrowseHost
$script:BindMode       = $script:BindInfo.BindMode
$script:ActivePort     = $script:BindInfo.Port
$script:ActiveBrowseHost = $script:BrowseHost
$script:LogOpen        = $false
$script:CurrentView    = "ready"
$script:WasRunning     = $false
$script:Stopping       = $false
$script:CloseAfterStop = $false
$script:ServerOnline   = $false
$script:LastStartTime  = ""
$script:RestartPrevStartTime = ""
$script:HealthPollTick = 0
$script:SwapInProgress = $false
$script:LastTickError  = ""
$script:GpuApplied     = $false
$script:ReleaseApplied = $false
$script:ReleaseUpdateAvailable = $false
$script:GitApplied     = $false
$script:GitChecked     = $false
$script:GitBehindCount = 0
$script:GitBranch      = ""
$script:UpdateAvailable = $false
$script:LatestTag      = ""
$script:ReleaseUrl     = "https://github.com/Blandmarrow/Crucible/releases"
$script:UserTouchedCuda = $false
$script:UserTouchedUpdate = $false
$script:MaxLogChars    = 160000

$script:Runner = New-Object CrucibleLauncher.ProcessRunner
$script:Probes = New-Object CrucibleLauncher.ProbeState

$InstallModeText.Text  = if ($script:IsPortable) { "Portable" } else { "Git install" }
$VersionBadgeText.Text = "v$($script:LocalVersion)"

# Initialize Port and LAN from bind_host.py / env / .env
$PortTextBox.Text = "$($script:ActivePort)"
if ($script:BindMode -eq "lan") {
    $ChkLan.IsChecked = $true
    $LanWarningBox.Visibility = "Visible"
}

function Append-LogBatch([string[]]$BatchLines) {
    if (-not $BatchLines -or $BatchLines.Count -eq 0) { return }
    $sb = New-Object System.Text.StringBuilder
    if ($LogTextBox.Text.Length -gt 0) { [void]$sb.Append("`r`n") }
    [void]$sb.Append(($BatchLines -join "`r`n"))
    $LogTextBox.AppendText($sb.ToString())
    if ($LogTextBox.Text.Length -gt $script:MaxLogChars) {
        $keepFrom = $LogTextBox.Text.Length - [int]($script:MaxLogChars * 0.75)
        $nl = $LogTextBox.Text.IndexOf("`n", $keepFrom)
        if ($nl -gt 0) {
            $LogTextBox.Text = "[... older log lines trimmed ...]`r`n" + $LogTextBox.Text.Substring($nl + 1)
        }
    }
    $LogTextBox.ScrollToEnd()
}

function Append-Log([string]$Line) {
    Append-LogBatch @($Line)
}

function Set-LogOpen([bool]$Open) {
    $script:LogOpen = $Open
    $LogPanel.Visibility = if ($Open) { "Visible" } else { "Collapsed" }
    $CopyLogBtn.Visibility = if ($Open) { "Visible" } else { "Collapsed" }
    $LogToggleBtn.ApplyTemplate() | Out-Null
    $arrow = $LogToggleBtn.Template.FindName("LogArrow", $LogToggleBtn)
    $hint = $LogToggleBtn.Template.FindName("LogStatusHint", $LogToggleBtn)
    if ($arrow) { $arrow.Text = if ($Open) { "-" } else { "+" } }
    if ($hint) { $hint.Text = if ($Open) { "  (live output)" } else { "  (click to inspect output)" } }
}

function Update-SetupSizeEstimate {
    $mb = 450
    if ($SetupPrereqCard.Visibility -eq "Visible" -and $ChkPrereqs.IsChecked) { $mb += 90 }
    if ($ChkCuda.IsEnabled -and $ChkCuda.IsChecked) { $mb += 2500 } else { $mb += 200 }
    if ($ChkSam2.IsChecked) { $mb += 50 }
    if ($ChkSam3.IsChecked) { $mb += 65 }
    if ($mb -ge 1000) {
        $SetupSizeEstimate.Text = ("~{0:N1} GB" -f ($mb / 1000.0))
    } else {
        $SetupSizeEstimate.Text = "~$mb MB"
    }
}

function Format-CommitCountLabel([int]$Count) {
    if ($Count -eq 1) { return "1 new commit" }
    return "$Count new commits"
}

function Sync-UpdateAvailability {
    $script:ReleaseUpdateAvailable = [bool]($script:LatestTag -and (Compare-SemVer $script:LocalVersion $script:LatestTag) -lt 0)
    $gitBehind = (-not $script:IsPortable) -and ($script:GitBehindCount -gt 0)
    $script:UpdateAvailable = $script:ReleaseUpdateAvailable -or $gitBehind

    if ($script:ReleaseUpdateAvailable) {
        $HeaderUpdateBadge.Content = "$($script:LatestTag) available"
    } elseif ($gitBehind) {
        $HeaderUpdateBadge.Content = Format-CommitCountLabel $script:GitBehindCount
    }

    if ($script:UpdateAvailable -and $script:CurrentView -ne "setup" -and $script:CurrentView -ne "running") {
        $HeaderUpdateBadge.Visibility = "Visible"
    } else {
        $HeaderUpdateBadge.Visibility = "Collapsed"
    }

    if ($script:CurrentView -eq "ready") {
        Refresh-IncompleteUpdateBanner
    } elseif ($script:CurrentView -eq "update") {
        Refresh-UpdateScreen -HeaderOnly:$script:UserTouchedUpdate
    }
}

function Refresh-UpdateScreen {
    param([switch]$HeaderOnly)
    $script:LocalVersion = Get-LocalVersion
    $VersionBadgeText.Text = "v$($script:LocalVersion)"

    $gitBehind = (-not $script:IsPortable) -and ($script:GitBehindCount -gt 0)
    if ($script:ReleaseUpdateAvailable -and $gitBehind) {
        $commitLabel = Format-CommitCountLabel $script:GitBehindCount
        $UpdateHeaderText.Text = "Update available: v$($script:LocalVersion) -> $($script:LatestTag) ($commitLabel)"
    } elseif ($script:ReleaseUpdateAvailable) {
        $UpdateHeaderText.Text = "Update available: v$($script:LocalVersion) -> $($script:LatestTag)"
    } elseif ($gitBehind) {
        $commitLabel = Format-CommitCountLabel $script:GitBehindCount
        $branchSuffix = if ($script:GitBranch) { " on $($script:GitBranch)" } else { "" }
        $UpdateHeaderText.Text = "Update available: $commitLabel$branchSuffix"
    } elseif ((-not $script:IsPortable) -and $script:GitChecked) {
        $branchSuffix = if ($script:GitBranch) { " on $($script:GitBranch)" } else { "" }
        $UpdateHeaderText.Text = "Up to date$branchSuffix (v$($script:LocalVersion))"
    } else {
        $UpdateHeaderText.Text = "Update Crucible (current: v$($script:LocalVersion))"
    }

    if ($script:IsPortable) {
        $UpdateHowText.Text = "Downloads the latest Windows portable package from GitHub Releases, verifies its SHA-256 checksum, and updates app files. Your datasets, database, .env, models, and venv stay untouched."
        $BtnDoUpdate.Content = "Download & Update"
    } else {
        $UpdateHowText.Text = "Runs git pull to fetch the latest changes and rebuilds the frontend. Your datasets, database, .env, and models stay untouched."
        $BtnDoUpdate.Content = "Pull & Update"
    }

    if (-not $HeaderOnly) {
        $script:UserTouchedUpdate = $false
        $hasSam2 = Test-PackageInstalled "sam2"
        $ChkUpdSam2.IsChecked = $hasSam2
        $UpdSam2Status.Text = if ($hasSam2) { "Installed" } else { "Not installed" }

        $hasSam3 = Test-PackageInstalled "sam3"
        $ChkUpdSam3.IsChecked = $hasSam3
        $UpdSam3Status.Text = if ($hasSam3) { "Installed" } else { "Not installed" }
    }
}

function Refresh-SetupScreen {
    $script:HasVenv = Test-VenvPresent
    $script:MissingPrereqs = @(Test-MissingGitPrereqs)

    if ($script:IsPortable) {
        $SetupSubtitle.Text = "Portable Python 3.12 and the pre-built UI are already included. Pick the Python packages to download into this folder."
        $SetupPrereqCard.Visibility = "Collapsed"
    } else {
        $SetupSubtitle.Text = "Review what will be installed into your local venv before anything downloads."
        if ($script:MissingPrereqs.Count -gt 0) {
            $SetupPrereqTitle.Text = "Install missing " + ($script:MissingPrereqs -join " & ")
            $SetupPrereqCard.Visibility = "Visible"
            $ChkPrereqs.IsChecked = $true
        } else {
            $SetupPrereqCard.Visibility = "Collapsed"
        }
    }

    $BtnSetupBack.Visibility = if ($script:HasVenv) { "Visible" } else { "Collapsed" }
    Update-SetupSizeEstimate
}

function Refresh-IncompleteUpdateBanner {
    $inc = Get-IncompleteUpdateInfo
    if ($null -ne $inc) {
        $IncompleteUpdateText.Text = "A previous update stopped during $($inc.Friendly). Click Resume Update to finish updating packages, or click Start Crucible to launch anyway."
        $IncompleteUpdateBanner.Visibility = "Visible"
        $BtnOpenUpdateLabel.Text = "Resume Update"
        $ReadyUpdateDot.Fill = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#f59e0b")
        $ReadyUpdateDot.Visibility = "Visible"
    } else {
        $IncompleteUpdateBanner.Visibility = "Collapsed"
        $BtnOpenUpdateLabel.Text = "Update"
        $ReadyUpdateDot.Fill = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#34d399")
        $ReadyUpdateDot.Visibility = if ($script:UpdateAvailable) { "Visible" } else { "Collapsed" }
    }
}

function Show-View([string]$Name) {
    $script:CurrentView = $Name
    $ViewSetup.Visibility   = if ($Name -eq "setup")   { "Visible" } else { "Collapsed" }
    $ViewReady.Visibility   = if ($Name -eq "ready")   { "Visible" } else { "Collapsed" }
    $ViewRunning.Visibility = if ($Name -eq "running") { "Visible" } else { "Collapsed" }
    $ViewUpdate.Visibility  = if ($Name -eq "update")  { "Visible" } else { "Collapsed" }

    if ($script:UpdateAvailable -and $Name -ne "setup" -and $Name -ne "running") {
        $HeaderUpdateBadge.Visibility = "Visible"
    } else {
        $HeaderUpdateBadge.Visibility = "Collapsed"
    }

    if ($Name -eq "setup") { Refresh-SetupScreen }
    if ($Name -eq "update") { Refresh-UpdateScreen }
    if ($Name -eq "ready") {
        $previewHost = if ($ChkLan.IsChecked) { $script:BrowseHost } else { "localhost" }
        $ReadyUrlText.Text = Format-HostUrl -HostName $previewHost -Port $script:ActivePort
        Refresh-IncompleteUpdateBanner
    }
}

function Get-ValidatedPort {
    $raw = $PortTextBox.Text.Trim()
    $n = 0
    if ($raw -match "^\d+$" -and [int]::TryParse($raw, [ref]$n) -and $n -ge 1 -and $n -le 65535) {
        $script:ActivePort = $n
        return $n
    }
    [System.Windows.MessageBox]::Show("Port must be a whole number from 1 to 65535.", "Invalid Port", "OK", "Warning") | Out-Null
    return $null
}

function Start-ManageTask {
    param(
        [string]$Action,
        [string]$ArgsString,
        [hashtable]$ExtraEnv,
        [string]$Title,
        [string]$Subtitle,
        [string]$Pill,
        [bool]$IsServer = $false,
        [bool]$UseLanFlag = $false
    )
    if ($script:Runner.IsRunning) { return }

    $psHost = (Get-Process -Id $PID).Path
    if (-not $psHost) { $psHost = "powershell.exe" }

    $envDict = New-Object "System.Collections.Generic.Dictionary[string,string]"
    $envDict["CRUCIBLE_GUI_MODE"] = "1"
    $envDict["PYTHONUNBUFFERED"] = "1"
    $envDict["PYTHONIOENCODING"] = "utf-8"
    if ($ExtraEnv) {
        foreach ($k in $ExtraEnv.Keys) {
            $envDict[$k] = [string]$ExtraEnv[$k]
        }
    }

    $LogTextBox.Clear()
    Append-Log "[launcher] Starting: manage.ps1 $ArgsString"
    Set-LogOpen $true

    $RunningTitle.Text = $Title
    $RunningUrlText.Text = $Subtitle
    $RunningPill.Text = $Pill

    if ($IsServer) {
        $BtnOpenBrowser.Visibility = "Visible"
        $RunningControlsGrid.Visibility = "Visible"
        $BtnCancelTask.Visibility = "Collapsed"
        $RunningHintText.Text = "Keep this window open while using Crucible. Closing it stops the server cleanly."
        if ($ChkLan.IsChecked) {
            $lanUrls = @(Get-LanUrls -Port $script:ActivePort -UseLanFlag:$UseLanFlag)
            if ($lanUrls.Count -gt 0) {
                $RunningLanText.Text = "LAN: " + ($lanUrls -join ", ")
                $RunningLanText.Visibility = "Visible"
            } else {
                $RunningLanText.Visibility = "Collapsed"
            }
        } else {
            $RunningLanText.Visibility = "Collapsed"
        }
    } else {
        $BtnOpenBrowser.Visibility = "Collapsed"
        $RunningControlsGrid.Visibility = "Collapsed"
        $BtnCancelTask.Visibility = "Visible"
        $RunningLanText.Visibility = "Collapsed"
        $RunningHintText.Text = "This may take a few minutes depending on download speed. See the activity log below for progress."
    }

    $script:Stopping = $false
    $script:CloseAfterStop = $false
    $script:ServerOnline = $false
    $script:LastStartTime = ""
    $script:RestartPrevStartTime = ""
    $script:HealthPollTick = 0
    $script:SwapInProgress = $false
    $BtnOpenBrowser.IsEnabled = $true
    $BtnStop.IsEnabled = $true
    $BtnRestart.IsEnabled = $true
    $BtnCancelTask.IsEnabled = $true

    $script:Runner.ActiveAction = $Action
    $script:WasRunning = $true
    Show-View "running"

    $fullArgs = "-NoProfile -ExecutionPolicy Bypass -File `"$ROOT\manage.ps1`" $ArgsString"
    try {
        $script:Runner.Start($psHost, $fullArgs, $ROOT, $envDict)
    } catch {
        $script:WasRunning = $false
        Append-Log "[error] Failed to start manage.ps1: $($_.Exception.Message)"
        $nextView = if ($script:HasVenv) { "ready" } else { "setup" }
        Show-View $nextView
    }
}

function Stop-CrucibleServer {
    if (-not $script:Runner.IsRunning -or $script:Stopping) { return }
    $script:Stopping = $true
    Append-Log "[launcher] Requesting graceful shutdown..."
    $RunningTitle.Text = "Stopping Crucible..."
    $RunningPill.Text = "Stopping"
    $BtnStop.IsEnabled = $false
    $BtnRestart.IsEnabled = $false
    $BtnOpenBrowser.IsEnabled = $false
    $apiHost = if ($script:ActiveBrowseHost -eq "localhost") { "127.0.0.1" } else { $script:ActiveBrowseHost }
    $url = (Format-HostUrl -HostName $apiHost -Port $script:ActivePort) + "/api/v1/shutdown"
    $script:Runner.StopServerAsync($url, 3000, 15000)
}

# ---------------------------------------------------------------------------
# Event Wiring
# ---------------------------------------------------------------------------
$LogToggleBtn.Add_Click({ Set-LogOpen (-not $script:LogOpen) })
$CopyLogBtn.Add_Click({
    try {
        [System.Windows.Clipboard]::SetText($LogTextBox.Text)
        $CopyLogBtn.Content = "Copied"
    } catch { }
})

$ChkPrereqs.Add_Checked({ Update-SetupSizeEstimate })
$ChkPrereqs.Add_Unchecked({ Update-SetupSizeEstimate })
$ChkCuda.Add_Click({ $script:UserTouchedCuda = $true; Update-SetupSizeEstimate })
$ChkSam2.Add_Checked({ Update-SetupSizeEstimate })
$ChkSam2.Add_Unchecked({ Update-SetupSizeEstimate })
$ChkSam3.Add_Checked({ Update-SetupSizeEstimate })
$ChkSam3.Add_Unchecked({ Update-SetupSizeEstimate })
$ChkUpdCore.Add_Click({ $script:UserTouchedUpdate = $true })
$ChkUpdSam2.Add_Click({ $script:UserTouchedUpdate = $true })
$ChkUpdSam3.Add_Click({ $script:UserTouchedUpdate = $true })

$ChkLan.Add_Checked({
    $LanWarningBox.Visibility = "Visible"
    $ReadyUrlText.Text = Format-HostUrl -HostName $script:BrowseHost -Port $script:ActivePort
})
$ChkLan.Add_Unchecked({
    $LanWarningBox.Visibility = "Collapsed"
    $ReadyUrlText.Text = Format-HostUrl -HostName "localhost" -Port $script:ActivePort
})
$PortTextBox.Add_TextChanged({
    $raw = $PortTextBox.Text.Trim()
    $n = 0
    if ($raw -match "^\d+$" -and [int]::TryParse($raw, [ref]$n) -and $n -ge 1 -and $n -le 65535) {
        $script:ActivePort = $n
        $previewHost = if ($ChkLan.IsChecked) { $script:BrowseHost } else { "localhost" }
        $ReadyUrlText.Text = Format-HostUrl -HostName $previewHost -Port $script:ActivePort
    }
})

$HeaderUpdateBadge.Add_Click({ Show-View "update" })
$BtnOpenUpdate.Add_Click({ Show-View "update" })
$BtnOpenSetup.Add_Click({ Show-View "setup" })
$BtnSetupBack.Add_Click({ Show-View "ready" })
$BtnUpdateCancel.Add_Click({ Show-View "ready" })

$BtnReleaseNotes.Add_Click({
    if ($script:ReleaseUrl -match "^https://github\.com/Blandmarrow/Crucible/") {
        try { Start-Process $script:ReleaseUrl | Out-Null } catch { }
    }
})

$BtnDoInstall.Add_Click({
    $extra = @{
        "CRUCIBLE_OPT_PREREQS" = if ($ChkPrereqs.IsChecked) { "1" } else { "0" }
        "CRUCIBLE_OPT_CORE"    = "1"
        "CRUCIBLE_OPT_CUDA"    = if ($ChkCuda.IsEnabled -and $ChkCuda.IsChecked) { "1" } else { "0" }
        "CRUCIBLE_OPT_SAM2"    = if ($ChkSam2.IsChecked) { "1" } else { "0" }
        "CRUCIBLE_OPT_SAM3"    = if ($ChkSam3.IsChecked) { "1" } else { "0" }
    }
    Start-ManageTask -Action "setup" -ArgsString "setup" -ExtraEnv $extra `
        -Title "Installing Crucible..." -Subtitle "Setting up Python environment and selected packages" `
        -Pill "Installing" -IsServer $false
})

$BtnStart.Add_Click({
    $port = Get-ValidatedPort
    if ($null -eq $port) { return }
    $extra = @{ "CRUCIBLE_PORT" = "$port" }
    $useLanFlag = $false
    if ($ChkLan.IsChecked) {
        # Respect a custom non-loopback CRUCIBLE_HOST from .env if set; else -Lan -> 0.0.0.0.
        if ($script:BindMode -eq "lan" -and $script:BindHost -ne "0.0.0.0") {
            $argsStr = "start"
            $script:ActiveBrowseHost = $script:BrowseHost
        } else {
            $argsStr = "start -Lan"
            $useLanFlag = $true
            $script:ActiveBrowseHost = "localhost"
        }
    } else {
        # Explicitly override any CRUCIBLE_HOST=0.0.0.0 in .env (PM-031).
        $argsStr = "start"
        $extra["CRUCIBLE_HOST"] = "127.0.0.1"
        $script:ActiveBrowseHost = "localhost"
    }

    $apiHost = if ($script:ActiveBrowseHost -eq "localhost") { "127.0.0.1" } else { $script:ActiveBrowseHost }
    $healthUrl = (Format-HostUrl -HostName $apiHost -Port $port) + "/api/v1/health"
    if ([CrucibleLauncher.ProbeState]::CheckHealthStartTime($healthUrl, 600)) {
        [System.Windows.MessageBox]::Show(
            "Crucible is already running on port $port. Stop the existing server or choose another port.",
            "Port Already In Use",
            "OK",
            "Warning"
        ) | Out-Null
        return
    }

    $script:Stopping = $false
    $BtnStop.IsEnabled = $true
    $BtnRestart.IsEnabled = $true
    $browseUrl = Format-HostUrl -HostName $script:ActiveBrowseHost -Port $port
    Start-ManageTask -Action "start" -ArgsString $argsStr -ExtraEnv $extra `
        -Title "Starting Crucible..." -Subtitle $browseUrl `
        -Pill "Starting" -IsServer $true -UseLanFlag $useLanFlag
})

$BtnOpenBrowser.Add_Click({
    $browseUrl = Format-HostUrl -HostName $script:ActiveBrowseHost -Port $script:ActivePort
    try { Start-Process $browseUrl | Out-Null } catch { }
})

$BtnRestart.Add_Click({
    if (-not $script:Runner.IsRunning -or $script:Stopping) { return }
    $script:RestartPrevStartTime = $script:LastStartTime
    $script:ServerOnline = $false
    $script:Runner.HealthStartTime = ""
    $script:HealthPollTick = 0
    $BtnRestart.IsEnabled = $false
    $RunningTitle.Text = "Restarting Crucible..."
    $RunningPill.Text = "Restarting"
    Append-Log "[launcher] Requesting server restart..."
    $apiHost = if ($script:ActiveBrowseHost -eq "localhost") { "127.0.0.1" } else { $script:ActiveBrowseHost }
    $url = (Format-HostUrl -HostName $apiHost -Port $script:ActivePort) + "/api/v1/restart"
    $script:Runner.RequestRestartAsync($url, 3000)
})

$BtnStop.Add_Click({ Stop-CrucibleServer })

$BtnCancelTask.Add_Click({
    if (-not $script:Runner.IsRunning -or $script:Stopping -or (Test-SwapLocked)) { return }
    $ans = [System.Windows.MessageBox]::Show("Cancel the current operation?", "Crucible", "YesNo", "Question")
    if ($ans -eq "Yes") {
        $script:Stopping = $true
        $BtnCancelTask.IsEnabled = $false
        $RunningTitle.Text = "Cancelling..."
        $RunningPill.Text = "Stopping"
        Append-Log "[launcher] Cancelling task..."
        $script:Runner.KillTreeAsync()
    }
})

$BtnDoUpdate.Add_Click({
    # Cancel any in-flight background git fetch before git pull runs so ref locks never collide.
    $script:Probes.CancelGitProbe()
    $extra = @{
        "CRUCIBLE_OPT_CORE" = if ($ChkUpdCore.IsChecked) { "1" } else { "0" }
        "CRUCIBLE_OPT_CUDA" = "0"
        "CRUCIBLE_OPT_SAM2" = if ($ChkUpdSam2.IsChecked) { "1" } else { "0" }
        "CRUCIBLE_OPT_SAM3" = if ($ChkUpdSam3.IsChecked) { "1" } else { "0" }
        "CRUCIBLE_PORT"     = "$($script:ActivePort)"
    }
    if (-not $ChkLan.IsChecked) {
        $extra["CRUCIBLE_HOST"] = "127.0.0.1"
    }
    Start-ManageTask -Action "update" -ArgsString "update" -ExtraEnv $extra `
        -Title "Updating Crucible..." -Subtitle "Updating app files and selected packages" `
        -Pill "Updating" -IsServer $false
})

$window.Add_Closing({
    param($sender, $e)
    if (-not $script:Runner.IsRunning) { return }

    if (Test-SwapLocked) {
        [System.Windows.MessageBox]::Show(
            "Crucible is replacing app files right now. Please wait a moment for the file swap to finish before closing.",
            "Update In Progress",
            "OK",
            "Warning"
        ) | Out-Null
        $e.Cancel = $true
        return
    }

    if ($script:CloseAfterStop) {
        $forceAns = [System.Windows.MessageBox]::Show("Still stopping Crucible. Force close immediately?", "Crucible", "YesNo", "Warning")
        if ($forceAns -eq "Yes") {
            $script:Runner.KillTree()
            return
        }
        $e.Cancel = $true
        return
    }

    if ($script:Runner.ActiveAction -eq "start") {
        if (-not $script:Stopping) {
            $ans = [System.Windows.MessageBox]::Show("Crucible is currently running. Stop the server and close?", "Crucible", "YesNo", "Question")
            if ($ans -ne "Yes") {
                $e.Cancel = $true
                return
            }
        }
        # Keep the WPF UI thread responsive while the C# worker stops the server;
        # the DispatcherTimer closes the window as soon as IsRunning becomes false.
        $script:CloseAfterStop = $true
        $e.Cancel = $true
        $RunningHintText.Text = "Stopping server and closing..."
        if (-not $script:Stopping) {
            Stop-CrucibleServer
        }
    } else {
        if (-not $script:Stopping) {
            $ans = [System.Windows.MessageBox]::Show("An install or update is still running. Cancel it and close?", "Crucible", "YesNo", "Question")
            if ($ans -ne "Yes") {
                $e.Cancel = $true
                return
            }
        }
        $script:CloseAfterStop = $true
        $e.Cancel = $true
        $BtnCancelTask.IsEnabled = $false
        $RunningTitle.Text = "Cancelling..."
        $RunningPill.Text = "Stopping"
        $RunningHintText.Text = "Cancelling task and closing..."
        if (-not $script:Stopping) {
            $script:Stopping = $true
            Append-Log "[launcher] Cancelling task..."
            $script:Runner.KillTreeAsync()
        }
    }
})

# ---------------------------------------------------------------------------
# UI Poll Timer (120 ms) - drains logs, detects task exit, applies probes
# ---------------------------------------------------------------------------
$timer = New-Object System.Windows.Threading.DispatcherTimer
$timer.Interval = [TimeSpan]::FromMilliseconds(120)
$timer.Add_Tick({
    try {
        # 1. Drain queued stdout/stderr lines in a single UI batch
        $line = $null
        $batch = New-Object System.Collections.Generic.List[string]
        while ($batch.Count -lt 80 -and $script:Runner.Lines.TryDequeue([ref]$line)) {
            $batch.Add($line)
            if ($script:Runner.ActiveAction -eq "start") {
                if ($line -match "Restart request failed") {
                    if (-not $script:Stopping) {
                        $BtnRestart.IsEnabled = $true
                        $script:RestartPrevStartTime = ""
                        if ($script:LastStartTime) {
                            $script:ServerOnline = $true
                            $RunningTitle.Text = "Crucible is running"
                            $RunningPill.Text = "Online"
                        } else {
                            $RunningTitle.Text = "Starting Crucible..."
                            $RunningPill.Text = "Starting"
                        }
                    }
                }
            } elseif ($script:Runner.ActiveAction -eq "update") {
                if ($line -match "Swapping app files") {
                    $script:SwapInProgress = $true
                    $BtnCancelTask.IsEnabled = $false
                    $RunningHintText.Text = "Swapping app files - do not close or cancel until complete."
                } elseif ($line -match "File swap complete|Previous version restored") {
                    $script:SwapInProgress = $false
                    if (-not $script:Stopping) {
                        $BtnCancelTask.IsEnabled = $true
                        $RunningHintText.Text = "This may take a few minutes depending on download speed. See the activity log below for progress."
                    }
                }
            }
        }
        if ($batch.Count -gt 0) {
            Append-LogBatch $batch.ToArray()
            if ($CopyLogBtn.Content -eq "Copied") { $CopyLogBtn.Content = "Copy log" }
        }

        # 1a. Keep Cancel button synced with file-backed swap.lock (closes stdout buffer race)
        if ($script:Runner.IsRunning -and $script:Runner.ActiveAction -eq "update" -and -not $script:Stopping) {
            $lockedNow = Test-SwapLocked
            if ($lockedNow -and $BtnCancelTask.IsEnabled) {
                $BtnCancelTask.IsEnabled = $false
                $RunningHintText.Text = "Swapping app files - do not close or cancel until complete."
            } elseif (-not $lockedNow -and -not $BtnCancelTask.IsEnabled) {
                $BtnCancelTask.IsEnabled = $true
                $RunningHintText.Text = "This may take a few minutes depending on download speed. See the activity log below for progress."
            }
        }

        # 1b. Poll /api/v1/health asynchronously to decide Online (never trust log lines)
        if ($script:Runner.IsRunning -and $script:Runner.ActiveAction -eq "start" -and -not $script:Stopping -and -not $script:ServerOnline) {
            $st = $script:Runner.HealthStartTime
            if ($st) {
                if (-not $script:RestartPrevStartTime -or $st -ne $script:RestartPrevStartTime) {
                    $script:ServerOnline = $true
                    $script:LastStartTime = $st
                    $script:RestartPrevStartTime = ""
                    $RunningTitle.Text = "Crucible is running"
                    $RunningPill.Text = "Online"
                    $BtnRestart.IsEnabled = $true
                } else {
                    # Still seeing the dying pre-restart process; keep polling for the new one.
                    $script:Runner.HealthStartTime = ""
                }
            }
            if (-not $script:ServerOnline) {
                $script:HealthPollTick++
                if (($script:HealthPollTick % 4) -eq 1) {
                    $apiHost = if ($script:ActiveBrowseHost -eq "localhost") { "127.0.0.1" } else { $script:ActiveBrowseHost }
                    $healthUrl = (Format-HostUrl -HostName $apiHost -Port $script:ActivePort) + "/api/v1/health"
                    $script:Runner.PollHealthOnceAsync($healthUrl, 500)
                }
            }
        }

        # 2. Apply async GPU probe result once (without clobbering user's checkbox click)
        if (-not $script:GpuApplied -and $script:Probes.GpuDone) {
            $script:GpuApplied = $true
            if ($script:Probes.HasNvidia -and $script:Probes.CudaSupported) {
                $gpuLabel = if ($script:Probes.GpuName) { "$($script:Probes.GpuName) (CUDA $($script:Probes.CudaVersion))" } else { "NVIDIA GPU (CUDA $($script:Probes.CudaVersion))" }
                $CudaDescText.Text = "Detected: $gpuLabel. Uncheck to use slower CPU-only PyTorch (~200 MB)."
                $ReadyGpuBadge.Text = "CUDA $($script:Probes.CudaVersion)"
                $ChkCuda.IsEnabled = $true
                if (-not $script:UserTouchedCuda) { $ChkCuda.IsChecked = $true }
            } elseif ($script:Probes.HasNvidia) {
                $CudaDescText.Text = "NVIDIA driver reports CUDA $($script:Probes.CudaVersion) (12.6+ required). Update your driver for GPU support; CPU-only will be used."
                $CudaBadgeText.Text = "Driver too old"
                $CudaSizeText.Text = "~200 MB"
                $ReadyGpuBadge.Text = "CPU"
                $ChkCuda.IsChecked = $false
                $ChkCuda.IsEnabled = $false
            } else {
                $CudaDescText.Text = "No NVIDIA GPU detected. CPU-only PyTorch (~200 MB) will be installed via core packages."
                $CudaBadgeText.Text = "CPU only"
                $CudaSizeText.Text = "~200 MB"
                $ReadyGpuBadge.Text = "CPU"
                $ChkCuda.IsChecked = $false
                $ChkCuda.IsEnabled = $false
            }
            Update-SetupSizeEstimate
        }

        # 3. Apply async GitHub release probe result once (preserve user checkboxes)
        if (-not $script:ReleaseApplied -and $script:Probes.ReleaseDone) {
            $script:ReleaseApplied = $true
            if ($script:Probes.LatestTag) {
                $script:LatestTag = $script:Probes.LatestTag
                $script:ReleaseUrl = $script:Probes.ReleaseUrl
            }
            Sync-UpdateAvailability
        }

        # 3b. Apply async Git upstream probe result once (Git installs only)
        if (-not $script:GitApplied -and $script:Probes.GitDone) {
            $script:GitApplied = $true
            $script:GitChecked = [bool]$script:Probes.GitChecked
            $script:GitBehindCount = [int]$script:Probes.GitBehindCount
            $script:GitBranch = "$($script:Probes.GitBranch)"
            Sync-UpdateAvailability
        }

        # 4. Handle child process exit
        if ($script:WasRunning -and -not $script:Runner.IsRunning) {
            # Drain any trailing lines before switching views
            $tail = New-Object System.Collections.Generic.List[string]
            while ($script:Runner.Lines.TryDequeue([ref]$line)) {
                $tail.Add($line)
            }
            if ($tail.Count -gt 0) { Append-LogBatch $tail.ToArray() }
            $script:WasRunning = $false
            $script:Stopping = $false
            $script:ServerOnline = $false
            $script:LastStartTime = ""
            $script:RestartPrevStartTime = ""
            $script:SwapInProgress = $false
            $code = $script:Runner.ExitCode
            $act = $script:Runner.ActiveAction
            $BtnOpenBrowser.IsEnabled = $true
            $BtnStop.IsEnabled = $true
            $BtnRestart.IsEnabled = $true
            $BtnCancelTask.IsEnabled = $true

            if ($script:CloseAfterStop) {
                $script:CloseAfterStop = $false
                $window.Close()
                return
            }

            $script:HasVenv = Test-VenvPresent
            $script:LocalVersion = Get-LocalVersion
            $VersionBadgeText.Text = "v$($script:LocalVersion)"
            if ($act -eq "update" -and (-not $script:IsPortable) -and (Test-Path -LiteralPath "$ROOT\.git")) {
                if ($code -eq 0) {
                    $script:GitBehindCount = 0
                    $script:GitApplied = $false
                    $script:Probes.StartGitProbe($ROOT, $false)
                } elseif ($script:GitChecked) {
                    # Preserve previously verified remote state and re-count locally
                    # in case git pull succeeded before a later package step failed.
                    $script:GitApplied = $false
                    $script:Probes.StartGitProbe($ROOT, $false)
                }
            }
            Sync-UpdateAvailability

            if ($act -eq "setup") {
                if ($code -eq 0 -and $script:HasVenv) {
                    Append-Log "[launcher] Setup complete!"
                    Show-View "ready"
                } else {
                    Append-Log "[launcher] Setup exited with code $code. Check the log above."
                    Show-View "setup"
                }
            } elseif ($act -eq "update") {
                if ($code -eq 0) {
                    Append-Log "[launcher] Update complete! Installed version: v$($script:LocalVersion)"
                } else {
                    Append-Log "[launcher] Update exited with code $code. Check the log above."
                }
                $nextView = if ($script:HasVenv) { "ready" } else { "setup" }
                Show-View $nextView
            } elseif ($act -eq "start") {
                if ($code -eq 0) {
                    Append-Log "[launcher] Server stopped cleanly."
                } else {
                    Append-Log "[launcher] Server exited with code $code."
                }
                $nextView = if ($script:HasVenv) { "ready" } else { "setup" }
                Show-View $nextView
            }
        }
    } catch {
        $errMsg = $_.Exception.Message
        if ($errMsg -ne $script:LastTickError) {
            $script:LastTickError = $errMsg
            try { Append-Log "[launcher][error] Timer tick failed: $errMsg" } catch { }
        }
    }
})

# Kick off initial state & background probes
if ($script:StartupNotices.Count -gt 0) {
    Append-LogBatch $script:StartupNotices.ToArray()
    Set-LogOpen $true
}
if ($script:HasVenv) {
    Show-View "ready"
} else {
    Show-View "setup"
}

if ($SelfTest) {
    # Headless smoke verification: verify XAML loaded, controls bound, and
    # initial view rendered without opening a blocking window.
    Write-Output "SELF_TEST_OK view=$($script:CurrentView) portable=$($script:IsPortable) version=$($script:LocalVersion)"
    exit 0
}

$script:Probes.StartGpuProbe()
$script:Probes.StartReleaseProbe()
if ((-not $script:IsPortable) -and (Test-Path -LiteralPath "$ROOT\.git")) {
    $script:Probes.StartGitProbe($ROOT, $true)
}
$timer.Start()
try {
    $window.ShowDialog() | Out-Null
} finally {
    $timer.Stop()
    try { $script:Probes.CancelGitProbe() } catch { }
    if ($script:InstanceMutex) {
        if ($script:OwnsInstanceMutex) {
            try { $script:InstanceMutex.ReleaseMutex() } catch { }
        }
        $script:InstanceMutex.Dispose()
        $script:InstanceMutex = $null
    }
}
