// ah-ui (6.20): avatar + settings windows, tray, global hotkeys, and supervisor of livekit-server and ah-core.
// ah-core in turn owns llama-server (it rewrites the router presets, so it must be able to restart it).
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::collections::HashMap;
use std::fs::{self, OpenOptions};
use std::os::windows::process::CommandExt;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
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

/// AH_ROOT; else the installed layout (`app\` beside the exe, from the installer's resources); else the
/// repo two levels above this crate (dev).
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
        self.bootstrap();
        for name in ["livekit-server", "ah-core"] {
            let up = self.healthy(name);
            if up && name == "livekit-server" {
                // Its keys can't be checked from here; a stray one makes every room join fail with 401.
                *self.status.lock().unwrap() = "Augmented Human: port 7880 is held by another livekit-server; close it".into();
                eprintln!("livekit-server already running on 7880 (stale from an earlier run?); ours can't start");
            }
            // ah-core's health check carries our token, so answering means it shares our .env: adopt it.
            let child = if up && name == "ah-core" {
                eprintln!("ah-core already running with our token; adopting it");
                None
            } else {
                self.spawn(name).map_err(|e| eprintln!("spawn {name}: {e}")).ok()
            };
            self.procs.lock().unwrap().push(Proc { name, child, failures: vec![], given_up: false });
            if !self.wait_healthy(name, Duration::from_secs(20)) {
                eprintln!("{name} not healthy yet; the supervisor will keep trying");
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
                    continue; // ours or adopted, either way it answers
                }
                let attempt = {
                    let mut procs = self.procs.lock().unwrap();
                    let p = procs.iter_mut().find(|p| p.name == name).unwrap();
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

/// Hotkeys from config/ah.toml via ah-core, falling back to the defaults if ah-core isn't answering.
fn configured_hotkeys(sup: &Supervisor) -> HashMap<String, String> {
    let mut keys: HashMap<String, String> =
        DEFAULT_HOTKEYS.iter().map(|(a, k)| (a.to_string(), k.to_string())).collect();
    let body = ureq::get(&format!("{API}/api/settings"))
        .header("Authorization", &format!("Bearer {}", sup.secrets.api_token))
        .call()
        .ok()
        .and_then(|mut r| r.body_mut().read_to_string().ok());
    if let Some(cfg) = body.and_then(|b| serde_json::from_str::<serde_json::Value>(&b).ok()) {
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

fn open_settings(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("settings") {
        let _ = w.show();
        let _ = w.set_focus();
        return;
    }
    let _ = WebviewWindowBuilder::new(app, "settings", WebviewUrl::App("index.html#settings".into()))
        .title("Augmented Human — Settings")
        .inner_size(1000.0, 700.0)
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
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(w) = app.get_webview_window("avatar") {
                let _ = w.show();
            }
        }))
        .plugin(tauri_plugin_autostart::init(tauri_plugin_autostart::MacosLauncher::LaunchAgent, None))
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
        .invoke_handler(tauri::generate_handler![core_info, apply_hotkeys])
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
                &MenuItem::with_id(app, "avatar", "Show avatar", true, None::<&str>)?,
                &MenuItem::with_id(app, "settings", "Settings", true, None::<&str>)?,
                &MenuItem::with_id(app, "logs", "Open logs", true, None::<&str>)?,
                &MenuItem::with_id(app, "restart", "Restart ah-core", true, None::<&str>)?,
                &PredefinedMenuItem::separator(app)?,
                &MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?,
            ])?;
            let sup_menu = sup.clone();
            TrayIconBuilder::with_id("main")
                .icon(app.default_window_icon().unwrap().clone())
                .tooltip("Augmented Human: starting")
                .menu(&menu)
                .on_menu_event(move |app, ev| match ev.id().as_ref() {
                    "mute" => shell_event(app, "mute_toggle", None),
                    "stop" => shell_event(app, "stop", None),
                    "new" => shell_event(app, "new_conversation", None),
                    "avatar" => {
                        if let Some(w) = app.get_webview_window("avatar") {
                            let _ = w.show();
                        }
                    }
                    "settings" => open_settings(app),
                    "logs" => {
                        let _ = Command::new("explorer").arg(&sup_menu.logs).spawn();
                    }
                    "restart" => sup_menu.restart("ah-core"),
                    "quit" => app.exit(0),
                    _ => {}
                })
                .build(app)?;

            let sup_bg = sup.clone();
            thread::spawn(move || {
                sup_bg.start_all();
                register_hotkeys(&handle, &configured_hotkeys(&sup_bg));
                sup_bg.watch(handle);
            });
            Ok(())
        }})
        .build(tauri::generate_context!())
        .expect("error while building ah-ui");

    app.run(move |_, ev| {
        if let RunEvent::Exit = ev {
            sup.stop_all();
        }
    });
}
