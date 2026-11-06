// ah-ui (6.20): avatar + settings windows, tray, global hotkeys, and supervisor of livekit-server and ah-core.
// ah-core in turn owns llama-server (it rewrites the router presets, so it must be able to restart it).
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::collections::HashMap;
use std::fs::{self, OpenOptions};
use std::os::windows::process::CommandExt;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use serde::Serialize;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{AppHandle, Emitter, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, Shortcut, ShortcutState};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const API: &str = "http://127.0.0.1:8766";
const BACKOFF_S: [u64; 5] = [1, 2, 5, 10, 30]; // SUP-02

#[derive(Clone)]
struct Secrets {
    api_token: String,
    lk_key: String,
    lk_secret: String,
}

#[derive(Serialize)]
struct CoreInfo {
    api: String,
    token: String,
}

struct Proc {
    name: &'static str,
    child: Option<Child>,
    failures: Vec<Instant>,
    given_up: bool,
    misses: u32, // consecutive failed health checks
}

struct Supervisor {
    job: KillOnExit,
    root: PathBuf,
    logs: PathBuf,
    secrets: Secrets,
    procs: Mutex<Vec<Proc>>,
    status: Mutex<String>,
}

fn random_hex(n: usize) -> String {
    let mut b = vec![0u8; n];
    getrandom::fill(&mut b).expect("os rng");
    b.iter().map(|x| format!("{x:02x}")).collect()
}

/// Secrets shared with ah-core, livekit-server and ah-bench: process env first, then `<root>/.env`
/// (git-ignored). Missing ones are generated and appended, same format as ah.config.load_secrets.
fn load_secrets(root: &PathBuf) -> Secrets {
    let path = root.join(".env");
    let text = fs::read_to_string(&path).unwrap_or_default();
    let get = |k: &str| {
        std::env::var(k).ok().filter(|v| !v.is_empty()).or_else(|| {
            text.lines().filter(|l| !l.trim_start().starts_with('#')).find_map(|l| {
                let (key, v) = l.split_once('=')?;
                (key.trim() == k).then(|| v.trim().trim_matches('"').to_string()).filter(|v| !v.is_empty())
            })
        })
    };
    let mut add = String::new();
    let mut take = |k: &str, fresh: String| {
        get(k).unwrap_or_else(|| {
            add.push_str(&format!("{k}={fresh}\n"));
            fresh
        })
    };
    let s = Secrets {
        api_token: take("AH_API_TOKEN", random_hex(32)),
        lk_key: take("LIVEKIT_API_KEY", format!("ah{}", random_hex(6))),
        lk_secret: take("LIVEKIT_API_SECRET", random_hex(32)),
    };
    if !add.is_empty() {
        let sep = if text.is_empty() || text.ends_with('\n') { "" } else { "\n" };
        let _ = fs::write(&path, format!("{text}{sep}{add}"));
    }
    s
}

/// Every child joins one job object that is closed when ah-ui exits, however it exits (tray Quit, Ctrl+C
/// in a dev terminal, crash), so no livekit-server or ah-core is left holding a port with stale keys.
struct KillOnExit(isize);

impl KillOnExit {
    fn new() -> Self {
        use windows_sys::Win32::System::JobObjects::*;
        unsafe {
            let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            SetInformationJobObject(job, JobObjectExtendedLimitInformation, &info as *const _ as *const _,
                std::mem::size_of_val(&info) as u32);
            KillOnExit(job as isize)
        }
    }

    fn adopt(&self, child: &Child) {
        use std::os::windows::io::AsRawHandle;
        unsafe {
            windows_sys::Win32::System::JobObjects::AssignProcessToJobObject(self.0 as _, child.as_raw_handle() as _);
        }
    }
}

/// Default hotkeys (SUP-04); the configured ones live in config/ah.toml [hotkeys] and arrive via ah-core.
const DEFAULT_HOTKEYS: [(&str, &str); 3] = [("mute", "Ctrl+Alt+KeyM"), ("stop", "Ctrl+Alt+Period"), ("ptt", "Ctrl+Alt+Space")];

/// Registers each hotkey on its own so one taken by another app doesn't block the rest.
/// Returns action -> error (None when registered).
fn register_hotkeys(app: &AppHandle, wanted: &HashMap<String, String>) -> HashMap<String, Option<String>> {
    let gs = app.global_shortcut();
    let _ = gs.unregister_all();
    let table = app.state::<Hotkeys>();
    let mut table = table.0.lock().unwrap();
    table.clear();
    let mut out = HashMap::new();
    for (action, accel) in wanted {
        let res = if accel.trim().is_empty() {
            Ok(()) // cleared: no hotkey for this action
        } else {
            accel
                .parse::<Shortcut>()
                .map_err(|e| format!("not a valid shortcut: {e}"))
                .and_then(|sc| match gs.register(sc) {
                    Ok(()) => {
                        table.push((sc, action.clone()));
                        Ok(())
                    }
                    Err(e) => Err(if e.to_string().contains("already registered") {
                        "taken by another app".to_string()
                    } else {
                        e.to_string()
                    }),
                })
        };
        if let Err(e) = &res {
            eprintln!("hotkey {action} = {accel}: {e}");
        }
        out.insert(action.clone(), res.err());
    }
    out
}

/// Active hotkey -> action table, read by the global-shortcut handler.
struct Hotkeys(Mutex<Vec<(Shortcut, String)>>);

/// AH_ROOT; else the installed layout (`app\` beside the exe: its own .venv, .env, config and data, set up by the
/// installer); else the repo two levels above this crate (dev).
fn project_root() -> PathBuf {
    if let Ok(r) = std::env::var("AH_ROOT") {
        return r.into();
    }
    let app = std::env::current_exe().unwrap().with_file_name("app");
    // Release only: `tauri dev` copies the resources beside target\debug\ah-ui.exe too.
    if !cfg!(debug_assertions) && app.join("pyproject.toml").exists() {
        return app;
    }
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..").canonicalize().unwrap()
}

const TASK: &str = "Augmented Human";

/// Start with Windows is a Task Scheduler logon task (deploy\autostart.ps1), not a Run-key entry: it starts 30 s
/// after sign-in and restarts a crashed ah-ui. A dev build never registers itself (it needs the Vite server).
#[tauri::command]
fn autostart_get() -> bool {
    Command::new("schtasks").args(["/Query", "/TN", TASK]).creation_flags(CREATE_NO_WINDOW)
        .output().map(|o| o.status.success()).unwrap_or(false)
}

#[tauri::command]
async fn autostart_set(sup: tauri::State<'_, Arc<Supervisor>>, on: bool) -> Result<bool, String> {
    if cfg!(debug_assertions) {
        return Err("Start with Windows is set from the installed app, not a dev build.".into());
    }
    let out = Command::new("powershell")
        .args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-File"])
        .arg(sup.root.join("deploy").join("autostart.ps1"))
        .arg("-Exe").arg(std::env::current_exe().map_err(|e| e.to_string())?)
        .args(["-State", if on { "on" } else { "off" }])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|e| e.to_string())?;
    if !out.status.success() {
        return Err(String::from_utf8_lossy(&out.stderr).trim().to_string());
    }
    Ok(autostart_get())
}

/// A sidecar shipped beside the exe (installer), else whatever is on PATH (dev).
fn tool(name: &str) -> PathBuf {
    let bundled = std::env::current_exe().unwrap().with_file_name(format!("{name}.exe"));
    if bundled.exists() { bundled } else { PathBuf::from(name) }
}

impl Supervisor {
    fn log_file(&self, name: &str) -> Stdio {
        let f = OpenOptions::new().create(true).append(true).open(self.logs.join(format!("{name}.log")));
        f.map(Stdio::from).unwrap_or(Stdio::null())
    }

    fn spawn(&self, name: &str) -> std::io::Result<Child> {
        let s = &self.secrets;
        let mut cmd = match name {
            "livekit-server" => {
                let bundled = std::env::current_exe()?.with_file_name("livekit-server.exe");
                let exe = if bundled.exists() {
                    bundled
                } else {
                    self.root.join("ui/src-tauri/binaries/livekit-server-x86_64-pc-windows-msvc.exe")
                };
                let mut c = Command::new(exe);
                c.arg("--config").arg(self.root.join("deploy/livekit.yaml"));
                c.env("LIVEKIT_KEYS", format!("{}: {}", s.lk_key, s.lk_secret));
                c
            }
            _ => {
                let mut c = Command::new(self.root.join(".venv/Scripts/python.exe"));
                c.args(["-X", "utf8", "-m", "ah.main"]);
                // The bundled uvx (MCP servers in config\mcp.json) is found before any other.
                let exe_dir = std::env::current_exe()?.with_file_name("");
                c.env("PATH", format!("{};{}", exe_dir.display(), std::env::var("PATH").unwrap_or_default()));
                c.env("PYTHONUTF8", "1")
                    .env("AH_API_TOKEN", &s.api_token)
                    .env("LIVEKIT_API_KEY", &s.lk_key)
                    .env("LIVEKIT_API_SECRET", &s.lk_secret);
                c
            }
        };
        let child = cmd
            .current_dir(&self.root)
            .stdout(self.log_file(name))
            .stderr(self.log_file(name))
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()?;
        self.job.adopt(&child);
        Ok(child)
    }

    fn healthy(&self, name: &str) -> bool {
        let agent = ureq::Agent::config_builder()
            .timeout_global(Some(Duration::from_secs(2)))
            .build()
            .new_agent();
        match name {
            "livekit-server" => agent.get("http://127.0.0.1:7880/").call().is_ok(),
            _ => agent
                .get(&format!("{API}/health"))
                .header("Authorization", &format!("Bearer {}", self.secrets.api_token))
                .call()
                .is_ok(),
        }
    }

    /// One timestamped line in logs\supervisor.log: why something was restarted is otherwise lost.
    fn note(&self, msg: &str) {
        use std::io::Write;
        let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs());
        if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(self.logs.join("supervisor.log")) {
            let _ = writeln!(f, "{secs} {msg}");
        }
        eprintln!("{msg}");
    }

    fn wait_healthy(&self, name: &str, timeout: Duration) -> bool {
        let t0 = Instant::now();
        while t0.elapsed() < timeout {
            if self.healthy(name) {
                return true;
            }
            thread::sleep(Duration::from_millis(200));
        }
        false
    }

    /// First run of an installed copy: ah-core's Python environment from the bundled uv.lock (needs
    /// internet, a few minutes; output in logs\setup.log). A no-op once .venv exists.
    fn bootstrap(&self) {
        if self.root.join(".venv/Scripts/python.exe").exists() {
            return;
        }
        *self.status.lock().unwrap() = "Augmented Human: first run, installing the Python runtime (a few minutes)".into();
        let res = Command::new(tool("uv"))
            .args(["sync", "--frozen", "--no-dev"])
            .current_dir(&self.root)
            .stdout(self.log_file("setup"))
            .stderr(self.log_file("setup"))
            .creation_flags(CREATE_NO_WINDOW)
            .status();
        eprintln!("uv sync: {res:?}");
        *self.status.lock().unwrap() = "Augmented Human".into();
    }

    /// SUP-01: livekit-server, then ah-core (which starts llama-server and loads the primary model).
    /// A service that is already up and answering with our secrets (e.g. ah-core started by hand in a
    /// terminal) is adopted rather than fought over its port; if it goes away, the supervisor starts its own.
    fn start_all(&self) {
        self.note(&format!("start: ah-ui {} from {}", env!("CARGO_PKG_VERSION"), self.root.display()));
        self.bootstrap();
        for name in ["livekit-server", "ah-core"] {
            let up = self.healthy(name);
            if up && name == "livekit-server" {
                // Its keys can't be checked from here; a stray one makes every room join fail with 401.
                *self.status.lock().unwrap() = "Augmented Human: port 7880 is held by another livekit-server; close it".into();
                self.note("livekit-server already running on 7880 (stale from an earlier run?); ours can't start");
            }
            // ah-core's health check carries our token, so answering means it shares our .env: adopt it.
            let child = if up && name == "ah-core" {
                self.note("ah-core already running with our token; adopting it");
                None
            } else {
                match self.spawn(name) {
                    Ok(c) => {
                        self.note(&format!("{name}: started (pid {})", c.id()));
                        Some(c)
                    }
                    Err(e) => {
                        self.note(&format!("{name}: could not start: {e}"));
                        None // the watch loop retries with backoff
                    }
                }
            };
            self.procs.lock().unwrap().push(Proc { name, child, failures: vec![], given_up: false, misses: 0 });
            let t0 = Instant::now();
            // ah-core answers /health within seconds; the model and voices then load behind it.
            if self.wait_healthy(name, Duration::from_secs(60)) {
                self.note(&format!("{name}: healthy after {:.1} s", t0.elapsed().as_secs_f32()));
            } else {
                self.note(&format!("{name}: not healthy after 60 s; the supervisor keeps trying"));
            }
        }
    }

    /// SUP-02: health every 5 s, restart with backoff, give up after 5 failures in 10 minutes.
    fn watch(self: Arc<Self>, app: AppHandle) {
        loop {
            thread::sleep(Duration::from_secs(5));
            let names: Vec<&'static str> = self.procs.lock().unwrap().iter().map(|p| p.name).collect();
            let mut problems = vec![];
            for name in names {
                if self.procs.lock().unwrap().iter().any(|p| p.name == name && p.given_up) {
                    problems.push(format!("{name}: stopped"));
                    continue;
                }
                if self.healthy(name) {
                    if let Some(p) = self.procs.lock().unwrap().iter_mut().find(|p| p.name == name) {
                        p.misses = 0;
                    }
                    continue; // ours or adopted, either way it answers
                }
                // A process that is still running but slow to answer (a busy event loop, a model load) gets
                // nine checks (~1 min) before it is killed: one slow /health used to restart ah-core, which
                // then greeted Felipe again as if it had just booted. Three (~20 s) still restarted it whenever
                // the PC ran out of memory and paged (2026-10-23: commit 52 of 55 GB): a starved process isn't
                // hung, and a restart that reloads every model only adds to the pressure.
                let (exited, misses) = {
                    let mut procs = self.procs.lock().unwrap();
                    let p = procs.iter_mut().find(|p| p.name == name).unwrap();
                    p.misses += 1;
                    let exited = p.child.as_mut().map_or(true, |c| !matches!(c.try_wait(), Ok(None)));
                    (exited, p.misses)
                };
                self.note(&format!("{name}: health check failed ({misses} in a row, exited: {exited})"));
                if !exited && misses < 9 {
                    continue;
                }
                let attempt = {
                    let mut procs = self.procs.lock().unwrap();
                    let p = procs.iter_mut().find(|p| p.name == name).unwrap();
                    p.misses = 0;
                    p.failures.retain(|t| t.elapsed() < Duration::from_secs(600));
                    p.failures.push(Instant::now());
                    if p.failures.len() >= 5 {
                        p.given_up = true;
                        problems.push(format!("{name}: failed 5 times, stopped"));
                        continue;
                    }
                    if let Some(c) = p.child.as_mut() {
                        let _ = c.kill();
                    }
                    p.failures.len() - 1
                };
                problems.push(format!("{name}: restarting"));
                self.note(&format!("{name}: restarting (attempt {})", attempt + 1));
                thread::sleep(Duration::from_secs(BACKOFF_S[attempt.min(BACKOFF_S.len() - 1)]));
                let child = self.spawn(name).ok();
                let mut procs = self.procs.lock().unwrap();
                procs.iter_mut().find(|p| p.name == name).unwrap().child = child;
            }
            let status = if problems.is_empty() { "Augmented Human: running".to_string() } else { format!("Augmented Human: {}", problems.join(", ")) };
            *self.status.lock().unwrap() = status.clone();
            if let Some(tray) = app.tray_by_id("main") {
                let _ = tray.set_tooltip(Some(&status));
            }
        }
    }

    fn restart(&self, name: &str) {
        let mut procs = self.procs.lock().unwrap();
        if let Some(p) = procs.iter_mut().find(|p| p.name == name) {
            p.given_up = false;
            p.failures.clear();
            if let Some(c) = p.child.as_mut() {
                let _ = c.kill(); // the watch loop respawns it
            }
        }
    }

    /// SUP-08 (partial): ah-core first (its job object takes llama-server down), then livekit-server.
    fn stop_all(&self) {
        let mut procs = self.procs.lock().unwrap();
        for p in procs.iter_mut().rev() {
            if let Some(c) = p.child.as_mut() {
                let _ = c.kill();
                let _ = c.wait();
            }
        }
    }
}

/// Settings → Speak → Show in folder: Explorer with the saved WAV selected. Only existing .wav files.
#[tauri::command]
fn reveal(path: String) -> Result<(), String> {
    let p = PathBuf::from(&path);
    if !p.is_file() || p.extension().map_or(true, |e| !e.eq_ignore_ascii_case("wav")) {
        return Err("not a saved WAV".into());
    }
    Command::new("explorer").arg(format!("/select,{}", p.display())).spawn().map(|_| ()).map_err(|e| e.to_string())
}

/// Settings → "Restart now" after saving something that applies only at start; the same as the tray's Restart ah-core.
#[tauri::command]
fn core_restart(sup: tauri::State<Arc<Supervisor>>) {
    sup.restart("ah-core");
}

#[tauri::command]
fn core_info(sup: tauri::State<Arc<Supervisor>>) -> CoreInfo {
    CoreInfo { api: API.into(), token: sup.secrets.api_token.clone() }
}

/// Settings → Hotkeys applies its picks here right after saving them to config/ah.toml.
/// Async on purpose: a sync command runs on the main thread, and registering a global shortcut waits for
/// the main thread, so a sync version deadlocks the window.
#[tauri::command]
async fn apply_hotkeys(app: AppHandle, hotkeys: HashMap<String, String>) -> HashMap<String, Option<String>> {
    register_hotkeys(&app, &hotkeys)
}

/// config/ah.toml as ah-core serves it, or None while it isn't answering.
fn settings(sup: &Supervisor) -> Option<serde_json::Value> {
    ureq::get(&format!("{API}/api/settings"))
        .header("Authorization", &format!("Bearer {}", sup.secrets.api_token))
        .call()
        .ok()
        .and_then(|mut r| r.body_mut().read_to_string().ok())
        .and_then(|b| serde_json::from_str(&b).ok())
}

/// Settings → Appearance → Open at start (the console or not) and Show the avatar at start. A hidden avatar still
/// runs, veiled: it's the one in the voice room, holding the mic; the tray brings it back.
fn open_start_window(app: &AppHandle, sup: &Supervisor) {
    let Some(c) = settings(sup) else { return };
    let console = c["avatar"]["start_window"] != "avatar"; // the app (console and settings) unless asked otherwise
    let show = c["avatar"]["show_at_start"].as_bool().unwrap_or(true);
    if !console && show {
        return;
    }
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        if !show {
            if let Some(w) = handle.get_webview_window("avatar") {
                veil(&handle, &w, true);
            }
        }
        if console {
            open_console(&handle);
        }
    });
}

/// Hotkeys from config/ah.toml via ah-core, falling back to the defaults if ah-core isn't answering.
fn configured_hotkeys(sup: &Supervisor) -> HashMap<String, String> {
    let mut keys: HashMap<String, String> =
        DEFAULT_HOTKEYS.iter().map(|(a, k)| (a.to_string(), k.to_string())).collect();
    if let Some(cfg) = settings(sup) {
        if let Some(obj) = cfg["hotkeys"].as_object() {
            for (a, v) in obj {
                if let Some(s) = v.as_str() {
                    keys.insert(a.clone(), s.to_string());
                }
            }
        }
    }
    keys
}

fn shell_event(app: &AppHandle, action: &str, down: Option<bool>) {
    let _ = app.emit_to("avatar", "shell", serde_json::json!({ "action": action, "down": down }));
}

/// Tray → Show avatar: a bare show() did nothing when the avatar was minimized, behind other windows, on a
/// screen that's off, or closed with Alt+F4. Bring it back from any of those, on top.
fn show_avatar(app: &AppHandle) {
    let w = match app.get_webview_window("avatar") {
        Some(w) => w,
        None => match app.config().app.windows.iter().find(|c| c.label == "avatar")
            .and_then(|c| WebviewWindowBuilder::from_config(app, c).ok()?.build().ok()) {
            Some(w) => w,
            None => return,
        },
    };
    if !matches!(w.current_monitor(), Ok(Some(_))) {
        let _ = w.center(); // saved position is on a monitor that's gone or off
    }
    let _ = w.unminimize();
    let _ = w.show();
    veil(app, &w, false);
    let _ = w.set_focus();
}

/// The console: the persona's sphere with the live trace, approvals, tools, canvas and telemetry around it.
fn open_console(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("console") {
        let _ = w.show();
        let _ = w.set_focus();
        return;
    }
    let _ = WebviewWindowBuilder::new(app, "console", WebviewUrl::App("index.html#console".into()))
        .title("Augmented Human")
        .inner_size(1360.0, 860.0)
        .min_inner_size(380.0, 560.0)
        .build();
}

// Async: on Windows a window built inside a synchronous command deadlocks WebView2, and the new window stays blank
// white (the console's Settings button did). The tray's menu handler isn't a command, so it never hit this.
#[tauri::command]
async fn console_open(app: AppHandle) {
    open_console(&app);
}

#[tauri::command]
async fn settings_open(app: AppHandle) {
    open_settings(&app);
}

/// Tray → Show / hide avatar: veils it when it's up, brings it back (veiled, minimized, hidden or closed) when not.
/// Veiled, not hidden: the avatar window is the one in the voice room, and a hidden WebView2 stopped sending the
/// mic (the console was up, the avatar hidden, and nothing it heard arrived). Veiled is transparent and
/// click-through, and keeps the mic live.
static VEILED: AtomicBool = AtomicBool::new(false);

fn veil(app: &AppHandle, w: &tauri::WebviewWindow, on: bool) {
    VEILED.store(on, Ordering::Relaxed);
    let _ = w.set_ignore_cursor_events(on);
    let _ = app.emit_to("avatar", "shell", serde_json::json!({ "action": "veil", "down": on }));
}

/// The avatar page asks once it listens: a veil set at start can come before its listener, and was lost.
#[tauri::command]
fn avatar_veiled() -> bool {
    VEILED.load(Ordering::Relaxed)
}

fn toggle_avatar(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("avatar") {
        if w.is_visible().unwrap_or(false) && !w.is_minimized().unwrap_or(false) && !VEILED.load(Ordering::Relaxed) {
            veil(app, &w, true);
            return;
        }
    }
    show_avatar(app);
}

/// Settings live in the app window now (console and settings together): show it on its settings.
fn open_settings(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("console") {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
        let _ = w.eval("dispatchEvent(new CustomEvent('ah-open-settings'))");
        return;
    }
    let _ = WebviewWindowBuilder::new(app, "console", WebviewUrl::App("index.html#settings".into()))
        .title("Augmented Human")
        .inner_size(1360.0, 860.0)
        .min_inner_size(380.0, 560.0)
        .build();
}

fn main() {
    let logs = PathBuf::from(std::env::var("LOCALAPPDATA").unwrap_or_else(|_| ".".into()))
        .join("AugmentedHuman")
        .join("logs"); // SUP-07
    let _ = fs::create_dir_all(&logs);
    let root = project_root();
    let sup = Arc::new(Supervisor {
        job: KillOnExit::new(),
        secrets: load_secrets(&root),
        root,
        logs,
        procs: Mutex::new(vec![]),
        status: Mutex::new("Augmented Human: starting".into()),
    });

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| show_avatar(app)))
        // AVT-01: the avatar window remembers where Felipe dragged it, and its size.
        .plugin(tauri_plugin_window_state::Builder::default().build())
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(|app, sc, ev| {
                    let pressed = ev.state() == ShortcutState::Pressed;
                    let action = app.state::<Hotkeys>().0.lock().unwrap().iter()
                        .find(|(s, _)| s == sc).map(|(_, a)| a.clone());
                    match action.as_deref() {
                        Some("ptt") => shell_event(app, "ptt", Some(pressed)), // press and release (SUP-04)
                        Some("mute") if pressed => shell_event(app, "mute_toggle", None),
                        Some("stop") if pressed => shell_event(app, "stop", None),
                        _ => {}
                    }
                })
                .build(),
        )
        .manage(sup.clone())
        .manage(Hotkeys(Mutex::new(vec![])))
        .invoke_handler(tauri::generate_handler![core_info, core_restart, avatar_veiled, apply_hotkeys, autostart_get, autostart_set, reveal, console_open, settings_open])
        .setup({
            let sup = sup.clone();
            move |app| {
            let handle = app.handle().clone();
            let defaults = DEFAULT_HOTKEYS.iter().map(|(a, k)| (a.to_string(), k.to_string())).collect();
            register_hotkeys(&handle, &defaults);
            let menu = Menu::with_items(app, &[
                &MenuItem::with_id(app, "mute", "Mute / unmute", true, None::<&str>)?,
                &MenuItem::with_id(app, "stop", "Stop speaking", true, None::<&str>)?,
                &MenuItem::with_id(app, "new", "New conversation", true, None::<&str>)?,
                &PredefinedMenuItem::separator(app)?,
                &MenuItem::with_id(app, "avatar", "Show / hide avatar", true, None::<&str>)?,
                &MenuItem::with_id(app, "console", "Console", true, None::<&str>)?,
                &MenuItem::with_id(app, "settings", "Settings", true, None::<&str>)?,
                &MenuItem::with_id(app, "logs", "Open logs", true, None::<&str>)?,
                &MenuItem::with_id(app, "restart", "Restart ah-core", true, None::<&str>)?,
                &PredefinedMenuItem::separator(app)?,
                &MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?,
            ])?;
            let sup_menu = sup.clone();
            // Right after sign-in the notification area may not be ready; a missing tray icon must not stop the
            // supervisor below from starting ah-core.
            let tray = TrayIconBuilder::with_id("main")
                .icon(app.default_window_icon().unwrap().clone())
                .tooltip("Augmented Human: starting")
                .menu(&menu)
                .on_menu_event(move |app, ev| match ev.id().as_ref() {
                    "mute" => shell_event(app, "mute_toggle", None),
                    "stop" => shell_event(app, "stop", None),
                    "new" => shell_event(app, "new_conversation", None),
                    "avatar" => toggle_avatar(app),
                    "settings" => open_settings(app),
                    "console" => open_console(app),
                    "logs" => {
                        let _ = Command::new("explorer").arg(&sup_menu.logs).spawn();
                    }
                    "restart" => sup_menu.restart("ah-core"),
                    "quit" => app.exit(0),
                    _ => {}
                })
                .build(app);
            if let Err(e) = tray {
                sup.note(&format!("tray icon: {e}"));
            }

            // Show the avatar at start: off. Read from config/ah.toml now, not from ah-core once it answers: until
            // then (seconds) the avatar sat on screen. ponytail: a line match, not a TOML parse; open_start_window
            // checks again through ah-core.
            let hide = fs::read_to_string(sup.root.join("config").join("ah.toml"))
                .map_or(false, |t| t.lines().any(|l| l.split_whitespace().collect::<String>() == "show_at_start=false"));
            if hide {
                if let Some(w) = app.get_webview_window("avatar") {
                    veil(&handle, &w, true);
                }
            }

            let sup_bg = sup.clone();
            thread::spawn(move || {
                sup_bg.start_all();
                register_hotkeys(&handle, &configured_hotkeys(&sup_bg));
                open_start_window(&handle, &sup_bg);
                sup_bg.watch(handle);
            });
            Ok(())
        }})
        .build(tauri::generate_context!())
        .expect("error while building ah-ui");

    app.run(move |_, ev| match ev {
        // Closing the last window (Alt+F4 on the avatar) leaves the tray running; only Quit exits (code is set).
        RunEvent::ExitRequested { code: None, api, .. } => api.prevent_exit(),
        RunEvent::Exit => sup.stop_all(),
        _ => {}
    });
}
