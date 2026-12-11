use crate::audio::MusicRhythmMonitor;
use crate::config::AppConfig;
use crate::engine::PetEngine;
use crate::hub::PetHub;
use crate::manifest::CharacterManifest;
use crate::platform::d2d_host::D2dHost;
use crate::ws_client;
use serde_json::{json, Value};
use std::cell::RefCell;
use std::ffi::OsStr;
use std::os::windows::ffi::OsStrExt;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::sync::mpsc;
use windows::core::PCWSTR;
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, RECT, WPARAM};
use windows::Win32::Graphics::Gdi::{
    CreateBitmap, CreateFontW, DeleteObject, GetDC, GetDeviceCaps, ReleaseDC, CLEARTYPE_QUALITY,
    CLIP_DEFAULT_PRECIS, DEFAULT_CHARSET, DEFAULT_PITCH, FF_DONTCARE, FW_NORMAL, HFONT, LOGPIXELSX,
    OUT_DEFAULT_PRECIS,
};
use windows::Win32::Media::{timeBeginPeriod, timeEndPeriod};
use windows::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_APARTMENTTHREADED};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::HiDpi::{
    SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetAsyncKeyState, ReleaseCapture, SetFocus, VK_ESCAPE, VK_LBUTTON, VK_RETURN,
};
use windows::Win32::UI::Shell::{
    Shell_NotifyIconW, NIF_ICON, NIF_MESSAGE, NIF_TIP, NIM_ADD, NIM_DELETE, NOTIFYICONDATAW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    AppendMenuW, CallWindowProcW, CreateIconIndirect, CreatePopupMenu, CreateWindowExW,
    DefWindowProcW, DestroyIcon, DestroyMenu, DestroyWindow, DispatchMessageW, GetCursorPos,
    GetMessageW, GetSystemMetrics, GetWindowLongW, GetWindowRect, GetWindowTextLengthW,
    GetWindowTextW, LoadCursorW, MoveWindow, PostMessageW, PostQuitMessage, RegisterClassExW,
    SendMessageW, SetForegroundWindow, SetWindowLongPtrW, SetWindowLongW, SetWindowPos,
    SetWindowTextW, ShowWindow, SystemParametersInfoW, TrackPopupMenu, TranslateMessage,
    CS_DBLCLKS, ES_AUTOHSCROLL, ES_AUTOVSCROLL, ES_MULTILINE, ES_READONLY, GWL_EXSTYLE,
    GWLP_WNDPROC, HICON, HTCAPTION, HWND_NOTOPMOST, HWND_TOPMOST, ICONINFO, IDC_ARROW, MF_CHECKED,
    MF_SEPARATOR, MF_STRING, MSG, SM_CXSCREEN, SM_CYSCREEN, SPI_GETWORKAREA, SWP_FRAMECHANGED,
    SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER, SW_HIDE, SW_SHOW,
    SYSTEM_PARAMETERS_INFO_UPDATE_FLAGS, TPM_BOTTOMALIGN, TPM_LEFTALIGN, WINDOW_EX_STYLE,
    WINDOW_STYLE, WM_APP, WM_CLOSE, WM_COMMAND, WM_DESTROY, WM_KEYDOWN, WM_LBUTTONDBLCLK,
    WM_LBUTTONDOWN, WM_MOUSEWHEEL, WM_NCLBUTTONDOWN, WM_RBUTTONUP, WM_SETFONT, WNDCLASSEXW,
    WNDPROC, WS_BORDER, WS_CAPTION, WS_CHILD, WS_EX_NOREDIRECTIONBITMAP, WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_POPUP, WS_SYSMENU, WS_TABSTOP, WS_VISIBLE, WS_VSCROLL,
};

const WM_TRAY: u32 = WM_APP + 1;
const WM_TICK: u32 = WM_APP + 2;

const CMD_CHAT: usize = 1001;
const CMD_HIST: usize = 1002;
const CMD_CYCLE_MOOD: usize = 1004;
const CMD_PET: usize = 1005;
const CMD_DND: usize = 1006;
const CMD_OBS_MODE: usize = 1007;
const CMD_HIDE_BUBBLE: usize = 1008;
const CMD_RESET_SIZE: usize = 1009;
const CMD_TOP: usize = 1010;
const CMD_QUIT: usize = 1011;
const CMD_PERSPECTIVE_9AXIS: usize = 1012;
const CMD_MUSIC_RHYTHM: usize = 1013;
const CMD_PRESET_BASE: usize = 1200;

const IDC_CHAT_HIST: usize = 2001;
const IDC_CHAT_INPUT: usize = 2002;
const IDC_CHAT_SEND: usize = 2003;

static FRAME_PENDING: AtomicBool = AtomicBool::new(false);
static PACER_STOP: AtomicBool = AtomicBool::new(false);

fn wide(s: &str) -> Vec<u16> {
    OsStr::new(s).encode_wide().chain(std::iter::once(0)).collect()
}

struct MenuSnapshot {
    hwnd: HWND,
    char_name: String,
    dnd: bool,
    always_on_top: bool,
    obs_window_mode: bool,
    hide_bubble: bool,
    perspective_9axis: bool,
    music_rhythm: bool,
    active_preset: String,
    presets: Vec<(String, String)>,
}

struct AppState {
    hwnd: HWND,
    chat_hwnd: HWND,
    hist_edit: HWND,
    input_edit: HWND,
    send_btn: HWND,
    tray_icon: HICON,
    font_ui: HFONT,

    hub: Arc<PetHub>,
    gpu: D2dHost,
    engine: PetEngine,
    music: MusicRhythmMonitor,

    win_w: u32,
    win_h: u32,
    default_w: u32,
    aspect_ratio: f32,
    dpi_scale: f32,
    always_on_top: bool,
    obs_window_mode: bool,
    hide_bubble: bool,
    perspective_9axis: bool,
    perspective_strength: f32,
    music_rhythm: bool,
    music_sensitivity: f32,
    passthrough: bool,
    chat_show_history: bool,

    last_frame: Instant,
    last_ear_hover: Instant,
    last_hover_ear: u8,
    pet_rub_accum: f32,
    last_rub_pos: Option<(i32, i32)>,

    bubble_text: String,
    bubble_until: Option<Instant>,
    bubble_rect: Option<(f32, f32, f32, f32)>,
}

thread_local! {
    static APP: RefCell<Option<AppState>> = const { RefCell::new(None) };
    static ORIG_EDIT_PROC: RefCell<WNDPROC> = const { RefCell::new(None) };
}

pub fn run() {
    let dpi_scale = unsafe {
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        timeBeginPeriod(1);
        let sdc = GetDC(HWND::default());
        let dpi = if !sdc.is_invalid() {
            let d = GetDeviceCaps(sdc, LOGPIXELSX);
            ReleaseDC(HWND::default(), sdc);
            d
        } else {
            96
        };
        (dpi as f32 / 96.0).clamp(1.0, 3.0)
    };

    let cfg = AppConfig::load_or_create();
    let char_dir = cfg.resolve_character_dir();
    let assets_fallback = AppConfig::resolve_assets_fallback(&char_dir);
    let manifest = match CharacterManifest::load_from_dir(&char_dir) {
        Ok(m) => m,
        Err(err) => {
            eprintln!("{}", err);
            unsafe {
                timeEndPeriod(1);
                CoUninitialize();
            }
            return;
        }
    };

    let aspect_ratio = manifest.aspect_ratio();
    let default_w = ((cfg.width as f32 * dpi_scale).round() as u32).clamp(160, 1400);
    let default_h = ((default_w as f32 * aspect_ratio).round() as u32).clamp(240, 2400);
    let init_top = cfg.always_on_top;
    let init_obs = cfg.obs_window_mode;
    let init_hide_bubble = cfg.hide_bubble;
    let init_persp = cfg.perspective_9axis;
    let init_persp_strength = cfg.perspective_strength;
    let init_music = cfg.music_rhythm;
    let init_music_sens = cfg.music_sensitivity;
    let char_name = manifest.meta.name.clone();

    let (ws_out_tx, ws_out_rx) = mpsc::unbounded_channel::<Value>();
    let hub = PetHub::new(cfg, &manifest, ws_out_tx);
    let music = MusicRhythmMonitor::start(init_music);

    // Ultra-light 1-worker Tokio runtime solely for outbound Albedo pet-mcp WebSocket
    let hub_ws = Arc::clone(&hub);
    std::thread::spawn(move || {
        let rt = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(1)
            .enable_all()
            .build()
            .expect("tokio runtime");
        rt.block_on(async move {
            ws_client::run_ws_client(hub_ws, ws_out_rx).await;
        });
    });

    let mut engine = PetEngine::new(manifest, &char_dir, assets_fallback.as_deref());

    unsafe {
        let hinst = GetModuleHandleW(PCWSTR::null()).unwrap_or_default();

        let cls_pet = wide("AlbedoDCompPetWnd");
        let wc_pet = WNDCLASSEXW {
            cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
            style: CS_DBLCLKS,
            lpfnWndProc: Some(pet_wnd_proc),
            hInstance: hinst.into(),
            hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
            lpszClassName: PCWSTR(cls_pet.as_ptr()),
            ..Default::default()
        };
        RegisterClassExW(&wc_pet);

        let cls_chat = wide("AlbedoDCompChatWnd");
        let wc_chat = WNDCLASSEXW {
            cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
            lpfnWndProc: Some(chat_wnd_proc),
            hInstance: hinst.into(),
            hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
            hbrBackground: windows::Win32::Graphics::Gdi::HBRUSH(6isize as _),
            lpszClassName: PCWSTR(cls_chat.as_ptr()),
            ..Default::default()
        };
        RegisterClassExW(&wc_chat);

        let mut work = RECT::default();
        let (wx, wy) = if SystemParametersInfoW(
            SPI_GETWORKAREA,
            0,
            Some(&mut work as *mut _ as _),
            SYSTEM_PARAMETERS_INFO_UPDATE_FLAGS(0),
        )
        .is_ok()
        {
            (
                (work.right - default_w as i32 - (24.0 * dpi_scale) as i32).max(work.left),
                (work.bottom - default_h as i32 - (12.0 * dpi_scale) as i32).max(work.top),
            )
        } else {
            let sw = GetSystemMetrics(SM_CXSCREEN);
            let sh = GetSystemMetrics(SM_CYSCREEN);
            ((sw - default_w as i32 - 24).max(0), (sh - default_h as i32 - 56).max(0))
        };

        // Window title is clean and discoverable in OBS Window Capture (WGC)!
        let title = wide(&format!("Albedo Pet - {}", char_name));
        let mut ex_style = WS_EX_NOREDIRECTIONBITMAP;
        if !init_obs {
            ex_style |= WS_EX_TOOLWINDOW;
        }
        if init_top {
            ex_style |= WS_EX_TOPMOST;
        }
        let Ok(hwnd) = CreateWindowExW(
            ex_style,
            PCWSTR(cls_pet.as_ptr()),
            PCWSTR(title.as_ptr()),
            WS_POPUP | WS_VISIBLE,
            wx,
            wy,
            default_w as i32,
            default_h as i32,
            None,
            None,
            hinst,
            None,
        ) else {
            timeEndPeriod(1);
            CoUninitialize();
            return;
        };

        let gpu = match D2dHost::new(hwnd, default_w, default_h, dpi_scale) {
            Ok(g) => g,
            Err(err) => {
                eprintln!("Direct2D/DirectComposition init failed: {:?}", err);
                let _ = DestroyWindow(hwnd);
                timeEndPeriod(1);
                CoUninitialize();
                return;
            }
        };

        engine.sync_gpu_sprites(&gpu.d2d, &gpu.d3d_device, true);

        let font_name = wide("Microsoft YaHei UI");
        let fu_sz = -((14.0 * dpi_scale).round() as i32);
        let font_ui = CreateFontW(
            fu_sz, 0, 0, 0, FW_NORMAL.0 as i32, 0, 0, 0,
            DEFAULT_CHARSET.0 as u32, OUT_DEFAULT_PRECIS.0 as u32, CLIP_DEFAULT_PRECIS.0 as u32,
            CLEARTYPE_QUALITY.0 as u32, (DEFAULT_PITCH.0 | FF_DONTCARE.0) as u32,
            PCWSTR(font_name.as_ptr()),
        );

        let chat_title = wide(&format!("和 {} 聊天", char_name));
        let chat_hwnd = CreateWindowExW(
            WS_EX_TOOLWINDOW | WS_EX_TOPMOST,
            PCWSTR(cls_chat.as_ptr()),
            PCWSTR(chat_title.as_ptr()),
            WS_POPUP | WS_CAPTION | WS_SYSMENU,
            wx,
            wy,
            (286.0 * dpi_scale) as i32,
            (84.0 * dpi_scale) as i32,
            hwnd,
            None,
            hinst,
            None,
        )
        .unwrap_or_default();

        let edit_cls = wide("EDIT");
        let btn_cls = wide("BUTTON");
        let empty_w = wide("");
        let send_w = wide("发送");

        let hist_edit = CreateWindowExW(
            WINDOW_EX_STYLE(0),
            PCWSTR(edit_cls.as_ptr()),
            PCWSTR(empty_w.as_ptr()),
            WS_CHILD | WS_BORDER | WS_VSCROLL | WINDOW_STYLE((ES_MULTILINE | ES_READONLY | ES_AUTOVSCROLL) as u32),
            8, 8, 250, 180,
            chat_hwnd,
            windows::Win32::UI::WindowsAndMessaging::HMENU(IDC_CHAT_HIST as _),
            hinst,
            None,
        )
        .unwrap_or_default();

        let input_edit = CreateWindowExW(
            WINDOW_EX_STYLE(0),
            PCWSTR(edit_cls.as_ptr()),
            PCWSTR(empty_w.as_ptr()),
            WS_CHILD | WS_VISIBLE | WS_BORDER | WS_TABSTOP | WINDOW_STYLE(ES_AUTOHSCROLL as u32),
            8, 10, 198, 26,
            chat_hwnd,
            windows::Win32::UI::WindowsAndMessaging::HMENU(IDC_CHAT_INPUT as _),
            hinst,
            None,
        )
        .unwrap_or_default();

        let send_btn = CreateWindowExW(
            WINDOW_EX_STYLE(0),
            PCWSTR(btn_cls.as_ptr()),
            PCWSTR(send_w.as_ptr()),
            WS_CHILD | WS_VISIBLE | WS_TABSTOP,
            212, 10, 48, 26,
            chat_hwnd,
            windows::Win32::UI::WindowsAndMessaging::HMENU(IDC_CHAT_SEND as _),
            hinst,
            None,
        )
        .unwrap_or_default();

        SendMessageW(hist_edit, WM_SETFONT, WPARAM(font_ui.0 as usize), LPARAM(1));
        SendMessageW(input_edit, WM_SETFONT, WPARAM(font_ui.0 as usize), LPARAM(1));
        SendMessageW(send_btn, WM_SETFONT, WPARAM(font_ui.0 as usize), LPARAM(1));

        let prev_proc = SetWindowLongPtrW(input_edit, GWLP_WNDPROC, input_edit_proc as *const () as isize);
        ORIG_EDIT_PROC.with(|p| {
            *p.borrow_mut() = std::mem::transmute::<isize, WNDPROC>(prev_proc);
        });

        let tray_icon = create_pet_tray_icon();
        let mut nid = NOTIFYICONDATAW {
            cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: hwnd,
            uID: 1,
            uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP,
            uCallbackMessage: WM_TRAY,
            hIcon: tray_icon,
            ..Default::default()
        };
        let tip = wide(&format!("Albedo Pet - {} (右键菜单)", char_name));
        for (i, &c) in tip.iter().take(127).enumerate() {
            nid.szTip[i] = c;
        }
        let _ = Shell_NotifyIconW(NIM_ADD, &nid);

        APP.with(|cell| {
            *cell.borrow_mut() = Some(AppState {
                hwnd,
                chat_hwnd,
                hist_edit,
                input_edit,
                send_btn,
                tray_icon,
                font_ui,
                hub,
                gpu,
                engine,
                music,
                win_w: default_w,
                win_h: default_h,
                default_w,
                aspect_ratio,
                dpi_scale,
                always_on_top: init_top,
                obs_window_mode: init_obs,
                hide_bubble: init_hide_bubble,
                perspective_9axis: init_persp,
                perspective_strength: init_persp_strength,
                music_rhythm: init_music,
                music_sensitivity: init_music_sens,
                passthrough: false,
                chat_show_history: false,
                last_frame: Instant::now(),
                last_ear_hover: Instant::now() - Duration::from_secs(5),
                last_hover_ear: 0,
                pet_rub_accum: 0.0,
                last_rub_pos: None,
                bubble_text: String::new(),
                bubble_until: None,
                bubble_rect: None,
            });
        });

        APP.with(|cell| {
            if let Ok(mut guard) = cell.try_borrow_mut() {
                if let Some(app) = guard.as_mut() {
                    app.tick_and_present();
                }
            }
        });

        PACER_STOP.store(false, Ordering::Release);
        let hwnd_raw = hwnd.0 as usize;
        std::thread::spawn(move || {
            let target = Duration::from_micros(16_667);
            let mut next = Instant::now() + target;
            while !PACER_STOP.load(Ordering::Acquire) {
                let now = Instant::now();
                if now < next {
                    std::thread::sleep(next - now);
                }
                next += target;
                let after = Instant::now();
                if after > next + Duration::from_millis(50) {
                    next = after + target;
                }
                if !FRAME_PENDING.swap(true, Ordering::AcqRel) {
                    let _ = PostMessageW(HWND(hwnd_raw as _), WM_TICK, WPARAM(0), LPARAM(0));
                }
            }
        });

        let mut msg = MSG::default();
        while GetMessageW(&mut msg, HWND::default(), 0, 0).as_bool() {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }

        PACER_STOP.store(true, Ordering::Release);
        APP.with(|cell| {
            if let Some(app) = cell.borrow_mut().take() {
                let nid_del = NOTIFYICONDATAW {
                    cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
                    hWnd: app.hwnd,
                    uID: 1,
                    ..Default::default()
                };
                let _ = Shell_NotifyIconW(NIM_DELETE, &nid_del);
                if !app.tray_icon.is_invalid() { let _ = DestroyIcon(app.tray_icon); }
                if !app.font_ui.is_invalid() { let _ = DeleteObject(app.font_ui); }
            }
        });
        timeEndPeriod(1);
        CoUninitialize();
    }
}

impl AppState {
    fn char_name(&self) -> &str {
        self.engine.manifest.meta.name.as_str()
    }

    fn show_bubble(&mut self, text: impl Into<String>, dur_sec: f32) {
        self.bubble_text = text.into();
        self.bubble_until = Some(Instant::now() + Duration::from_secs_f32(dur_sec.clamp(2.5, 60.0)));
    }

    fn set_passthrough(&mut self, next: bool) {
        if self.passthrough == next {
            return;
        }
        self.passthrough = next;
        unsafe {
            let cur = GetWindowLongW(self.hwnd, GWL_EXSTYLE);
            let updated = if next {
                cur | (WS_EX_TRANSPARENT.0 as i32)
            } else {
                cur & !(WS_EX_TRANSPARENT.0 as i32)
            };
            SetWindowLongW(self.hwnd, GWL_EXSTYLE, updated);
        }
    }

    fn apply_obs_window_mode(&mut self, enabled: bool) {
        self.obs_window_mode = enabled;
        self.hub.save_ui_prefs(self.always_on_top, self.obs_window_mode, self.hide_bubble, self.perspective_9axis, self.music_rhythm);
        unsafe {
            let cur = GetWindowLongW(self.hwnd, GWL_EXSTYLE);
            let updated = if enabled {
                cur & !(WS_EX_TOOLWINDOW.0 as i32)
            } else {
                cur | (WS_EX_TOOLWINDOW.0 as i32)
            };
            let _ = ShowWindow(self.hwnd, SW_HIDE);
            SetWindowLongW(self.hwnd, GWL_EXSTYLE, updated);
            let _ = SetWindowPos(
                self.hwnd,
                HWND::default(),
                0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_FRAMECHANGED | SWP_NOACTIVATE,
            );
            let _ = ShowWindow(self.hwnd, SW_SHOW);
        }
    }

    fn process_hub_events(&mut self) {
        for ev in self.hub.drain_ui_events() {
            let mtype = ev.get("type").and_then(|v| v.as_str()).unwrap_or("");
            match mtype {
                "state" => {
                    if let Some(st) = ev.get("state") {
                        let old_skin = (self.engine.state.hair.clone(), self.engine.state.outfit.clone());
                        let (trig_pet, trig_ear, trig_blink) = self.engine.state.apply_json(&self.engine.manifest, st);
                        if (self.engine.state.hair.as_str(), self.engine.state.outfit.as_str())
                            != (old_skin.0.as_str(), old_skin.1.as_str())
                        {
                            self.engine.sync_gpu_sprites(&self.gpu.d2d, &self.gpu.d3d_device, true);
                        }
                        if trig_pet { self.engine.trigger_pet(); }
                        if trig_ear { self.engine.trigger_ear_boing("both", 1.1); }
                        if trig_blink { self.engine.trigger_jelly_blink(); }
                    }
                }
                "say" => {
                    let text = ev.get("text").and_then(|v| v.as_str()).unwrap_or("").trim();
                    if !text.is_empty() {
                        let mood = ev.get("mood").and_then(|v| v.as_str());
                        let ear_bounce = ev.get("ear_bounce").and_then(|v| v.as_bool()).unwrap_or(true);
                        let jelly_blink = ev.get("jelly_blink").and_then(|v| v.as_bool()).unwrap_or(false);
                        let sparkle = ev.get("sparkle").and_then(|v| v.as_bool()).unwrap_or(false);
                        let dur = ev
                            .get("duration_sec")
                            .and_then(|v| v.as_f64())
                            .map(|v| v as f32)
                            .unwrap_or_else(|| (4.5 + text.chars().count() as f32 * 0.14).clamp(6.0, 18.0));
                        self.engine.trigger_remote_say(text, mood, ear_bounce, jelly_blink, sparkle, dur);
                        self.show_bubble(text.to_string(), dur);
                        self.refresh_history_box();
                    }
                }
                "emote" => {
                    if let Some(m) = ev.get("mood").and_then(|v| v.as_str()) {
                        self.engine.state.mood = m.into();
                    }
                    if ev.get("ear_bounce").and_then(|v| v.as_bool()).unwrap_or(false) {
                        self.engine.trigger_ear_boing("both", 1.0);
                    }
                    if ev.get("jelly_blink").and_then(|v| v.as_bool()).unwrap_or(false) {
                        self.engine.trigger_jelly_blink();
                    }
                    if ev.get("sparkle").and_then(|v| v.as_bool()).unwrap_or(false) {
                        self.engine.pet_timer = self.engine.pet_timer.max(1.3);
                        let (px, py) = self
                            .engine
                            .manifest
                            .meta
                            .hitboxes
                            .head
                            .map(|h| h.effect_pos())
                            .unwrap_or((self.engine.manifest.canvas.width * 0.5, self.engine.manifest.canvas.height * 0.10));
                        self.engine.spawn_particles(8, px, py);
                    }
                }
                "history" | "chat_ack" => {
                    self.refresh_history_box();
                }
                "system_notice" => {
                    if let Some(txt) = ev.get("text").and_then(|v| v.as_str()) {
                        self.show_bubble(txt.to_string(), 6.0);
                    }
                }
                _ => {}
            }
        }
    }

    fn update_global_cursor_and_hit_test(&mut self) {
        unsafe {
            let mut pt = POINT::default();
            if GetCursorPos(&mut pt).is_err() {
                return;
            }
            let sw = GetSystemMetrics(SM_CXSCREEN).max(1) as f32;
            let sh = GetSystemMetrics(SM_CYSCREEN).max(1) as f32;
            let mut wr = RECT::default();
            if GetWindowRect(self.hwnd, &mut wr).is_ok() {
                let (rx, ry) = self.engine.eye_anchor_rel(self.win_w as f32, self.win_h as f32);
                let eye_x = wr.left as f32 + self.win_w as f32 * rx;
                let eye_y = wr.top as f32 + self.win_h as f32 * ry;
                let span_x = (sw * 0.26).max(320.0);
                let span_y = (sh * 0.26).max(240.0);
                let nx = ((pt.x as f32 - eye_x) / span_x).tanh();
                let ny = ((pt.y as f32 - eye_y) / span_y).tanh();
                if (nx - self.engine.gaze_nx).abs() > 0.002 || (ny - self.engine.gaze_ny).abs() > 0.002 {
                    self.engine.set_gaze(nx, ny);
                }

                let lx = pt.x - wr.left;
                let ly = pt.y - wr.top;
                let inside = lx >= 0 && ly >= 0 && lx < self.win_w as i32 && ly < self.win_h as i32;

                let lxf = lx as f32;
                let lyf = ly as f32;
                let over_bubble = self
                    .bubble_rect
                    .map(|(bx, by, bw, bh)| lxf >= bx && lxf <= bx + bw && lyf >= by && lyf <= by + bh)
                    .unwrap_or(false);
                let over_char = inside && self.engine.is_opaque_at_client(lxf, lyf);
                let lbtn_down = (GetAsyncKeyState(VK_LBUTTON.0 as i32) as u16 & 0x8000) != 0;
                let want_interactive = over_bubble || over_char || (lbtn_down && !self.passthrough);
                self.set_passthrough(!want_interactive);

                if inside && over_char {
                    let (cx, cy) = self.engine.last_view.client_to_char(lxf, lyf);
                    let hb = &self.engine.manifest.meta.hitboxes;
                    let ear_l = hb.ear_l;
                    let ear_r = hb.ear_r;
                    let head_box = hb.head;

                    let cur_ear = if ear_l.map(|b| b.contains(cx, cy)).unwrap_or(false) {
                        1
                    } else if ear_r.map(|b| b.contains(cx, cy)).unwrap_or(false) {
                        2
                    } else {
                        0
                    };
                    if cur_ear != 0 && cur_ear != self.last_hover_ear && self.last_ear_hover.elapsed() > Duration::from_millis(750) {
                        self.last_ear_hover = Instant::now();
                        let side = if cur_ear == 1 { "L" } else { "R" };
                        let (px, py) = if cur_ear == 1 {
                            ear_l.unwrap().effect_pos()
                        } else {
                            ear_r.unwrap().effect_pos()
                        };
                        self.engine.trigger_ear_boing(side, 0.55);
                        self.engine.spawn_particles(2, px, py);
                    }
                    self.last_hover_ear = cur_ear;

                    if head_box.map(|b| b.contains(cx, cy)).unwrap_or(false) {
                        if let Some((px, py)) = self.last_rub_pos {
                            let d = ((lx - px) as f32).hypot((ly - py) as f32);
                            if d < 90.0 {
                                self.pet_rub_accum += d;
                            }
                            if self.pet_rub_accum > 210.0 && self.engine.pet_timer <= 0.3 {
                                self.pet_rub_accum = 0.0;
                                self.engine.trigger_pet();
                                self.hub.send_interact_local("pet_head");
                            }
                        }
                    } else {
                        self.pet_rub_accum *= 0.9;
                    }
                    self.last_rub_pos = Some((lx, ly));
                } else {
                    self.last_hover_ear = 0;
                    self.last_rub_pos = None;
                }
            }
        }
    }

    fn resize_window(&mut self, nw: u32) {
        let min_w = (160.0 * self.dpi_scale).round() as u32;
        let max_w = (1080.0 * self.dpi_scale).round() as u32;
        let nw = nw.clamp(min_w, max_w);
        let nh = ((nw as f32) * self.aspect_ratio).round() as u32;
        if nw == self.win_w && nh == self.win_h {
            return;
        }
        unsafe {
            let mut wr = RECT::default();
            if GetWindowRect(self.hwnd, &mut wr).is_ok() {
                let old_cx = (wr.left + wr.right) / 2;
                let old_bot = wr.bottom;
                let nx = old_cx - (nw as i32) / 2;
                let ny = old_bot - nh as i32;
                let _ = MoveWindow(self.hwnd, nx, ny, nw as i32, nh as i32, false);
            }
        }
        if self.gpu.resize(nw, nh).is_ok() {
            self.win_w = nw;
            self.win_h = nh;
        }
    }

    fn tick_and_present(&mut self) {
        let now = Instant::now();
        let dt = (now - self.last_frame).as_secs_f32();
        self.last_frame = now;

        self.process_hub_events();
        self.update_global_cursor_and_hit_test();
        self.engine.set_music(self.music.snapshot(), self.music_sensitivity);

        let use_3d = self.perspective_9axis
            && self.engine.manifest.rig_3d.enabled
            && self.gpu.mesh.is_some();

        if use_3d {
            if let Some((clamped_dt, base_scale)) = self.engine.step_and_render_3d(
                &mut self.gpu,
                self.win_w as f32,
                self.win_h as f32,
                dt,
                self.perspective_strength,
            ) {
                self.gpu.begin_d2d_overlay();
                self.engine.render_particles_d2d(
                    &self.gpu.d2d,
                    &self.gpu.brush_pink,
                    &self.gpu.brush_blue,
                    clamped_dt,
                    base_scale,
                );
            } else {
                self.gpu.begin_frame();
                self.engine.step_and_render_d2d(
                    &self.gpu.d2d,
                    &self.gpu.brush_pink,
                    &self.gpu.brush_blue,
                    self.win_w as f32,
                    self.win_h as f32,
                    dt,
                );
            }
        } else {
            self.gpu.begin_frame();
            self.engine.step_and_render_d2d(
                &self.gpu.d2d,
                &self.gpu.brush_pink,
                &self.gpu.brush_blue,
                self.win_w as f32,
                self.win_h as f32,
                dt,
            );
        }

        self.bubble_rect = None;
        let show_bubble = !self.hide_bubble
            && !self.bubble_text.is_empty()
            && self.bubble_until.map(|u| now < u).unwrap_or(false);
        if show_bubble {
            self.bubble_rect = self.gpu.draw_speech_bubble(
                self.char_name(),
                &self.bubble_text,
                self.win_w as f32,
                self.dpi_scale,
            );
        }
        self.gpu.end_and_present();
    }

    fn refresh_history_box(&self) {
        let items = self.hub.snapshot_history();
        let user_lbl = self.hub.user_display_name();
        let pet_lbl = self.char_name();
        let mut buf = String::new();
        for item in &items {
            let role = item.get("role").and_then(|v| v.as_str()).unwrap_or("assistant");
            let text = item.get("text").and_then(|v| v.as_str()).unwrap_or("");
            if !text.is_empty() {
                if !buf.is_empty() {
                    buf.push_str("\r\n\r\n");
                }
                buf.push_str(if role == "user" { &user_lbl } else { pet_lbl });
                buf.push_str("：");
                buf.push_str(text);
            }
        }
        if buf.is_empty() {
            if self.hub.ws_connected.load(Ordering::Relaxed) {
                buf.push_str(&format!("已连接 Albedo 服务器，发句话叫醒{}吧~", pet_lbl));
            } else {
                buf.push_str("当前为单机模式（可在 config.toml 配置 Albedo 服务器地址）。");
            }
        }
        let wbuf = wide(&buf);
        unsafe {
            let _ = SetWindowTextW(self.hist_edit, PCWSTR(wbuf.as_ptr()));
            let len = GetWindowTextLengthW(self.hist_edit);
            SendMessageW(self.hist_edit, 0x00B1, WPARAM(len as usize), LPARAM(len as isize));
            SendMessageW(self.hist_edit, 0x00B7, WPARAM(0), LPARAM(0));
        }
    }

    fn show_chat_popup(&mut self, show_history: bool) {
        self.chat_show_history = show_history;
        self.refresh_history_box();
        let s = self.dpi_scale;
        let cw = (286.0 * s).round() as i32;
        let ch = ((if show_history { 286.0 } else { 80.0 }) * s).round() as i32;
        let pad = (8.0 * s).round() as i32;
        let btn_w = (52.0 * s).round() as i32;
        let inp_h = (26.0 * s).round() as i32;
        let hist_h = (198.0 * s).round() as i32;
        let inp_y_hist = (214.0 * s).round() as i32;
        let inp_y_quick = (10.0 * s).round() as i32;
        let status = if self.hub.ws_connected.load(Ordering::Relaxed) {
            "已连 Albedo"
        } else {
            "未连服务器"
        };
        let title = wide(&format!("和 {} 聊天（{}）", self.char_name(), status));
        unsafe {
            let mut wr = RECT::default();
            let (cx, cy) = if GetWindowRect(self.hwnd, &mut wr).is_ok() {
                let sw = GetSystemMetrics(SM_CXSCREEN);
                let x = (wr.left - cw - pad).max(16).min((sw - cw - 16).max(16));
                let y = (wr.bottom - ch).max(24);
                (x, y)
            } else {
                (200, 200)
            };
            let _ = MoveWindow(self.chat_hwnd, cx, cy, cw, ch, true);
            let client_w = cw - (24.0 * s).round() as i32;
            if show_history {
                let _ = ShowWindow(self.hist_edit, SW_SHOW);
                let _ = MoveWindow(self.hist_edit, pad, pad, client_w - pad, hist_h, true);
                let _ = MoveWindow(self.input_edit, pad, inp_y_hist, client_w - btn_w - pad * 2, inp_h, true);
                let _ = MoveWindow(self.send_btn, client_w - btn_w, inp_y_hist, btn_w, inp_h, true);
            } else {
                let _ = ShowWindow(self.hist_edit, SW_HIDE);
                let _ = MoveWindow(self.input_edit, pad, inp_y_quick, client_w - btn_w - pad * 2, inp_h, true);
                let _ = MoveWindow(self.send_btn, client_w - btn_w, inp_y_quick, btn_w, inp_h, true);
            }
            let _ = SetWindowTextW(self.chat_hwnd, PCWSTR(title.as_ptr()));
            let _ = ShowWindow(self.chat_hwnd, SW_SHOW);
            let _ = SetForegroundWindow(self.chat_hwnd);
            let _ = SetFocus(self.input_edit);
        }
    }

    fn submit_chat_input(&mut self) {
        let text = unsafe {
            let len = GetWindowTextLengthW(self.input_edit);
            if len <= 0 {
                return;
            }
            let mut buf = vec![0u16; (len + 1) as usize];
            GetWindowTextW(self.input_edit, &mut buf);
            let empty = wide("");
            let _ = SetWindowTextW(self.input_edit, PCWSTR(empty.as_ptr()));
            String::from_utf16_lossy(&buf[..len as usize])
        };
        let trimmed = text.trim();
        if trimmed.is_empty() {
            return;
        }
        self.engine.trigger_ear_boing("both", 0.45);
        match self.hub.send_user_chat_local(trimmed) {
            Ok(()) => {
                self.refresh_history_box();
                let thinking = format!("{}正在想怎么回你...", self.char_name());
                self.show_bubble(thinking, 12.0);
                if !self.chat_show_history {
                    unsafe { let _ = ShowWindow(self.chat_hwnd, SW_HIDE); }
                }
            }
            Err(err) => {
                self.refresh_history_box();
                self.show_bubble(err, 6.0);
            }
        }
    }

    fn menu_snapshot(&self) -> MenuSnapshot {
        MenuSnapshot {
            hwnd: self.hwnd,
            char_name: self.char_name().to_string(),
            dnd: self.hub.dnd.load(Ordering::Relaxed),
            always_on_top: self.always_on_top,
            obs_window_mode: self.obs_window_mode,
            hide_bubble: self.hide_bubble,
            perspective_9axis: self.perspective_9axis,
            music_rhythm: self.music_rhythm,
            active_preset: self.engine.state.preset.clone(),
            presets: self
                .engine
                .manifest
                .meta
                .presets
                .iter()
                .map(|p| (p.id.clone(), p.label.clone()))
                .collect(),
        }
    }

    fn apply_preset_by_index(&mut self, idx: usize) {
        let Some(p) = self.engine.manifest.meta.presets.get(idx).cloned() else { return; };
        self.engine.state.apply_preset(&self.engine.manifest, &p.id);
        self.hub.apply_local_state_patch(json!({
            "preset": self.engine.state.preset,
            "hair": self.engine.state.hair,
            "outfit": self.engine.state.outfit,
            "acc": self.engine.state.acc,
            "ears": self.engine.state.ears,
            "tail": self.engine.state.tail,
        }));
        self.engine.sync_gpu_sprites(&self.gpu.d2d, &self.gpu.d3d_device, true);
        self.engine.trigger_ear_boing("both", 0.75);
    }

    fn handle_command(&mut self, cmd: usize) {
        if cmd >= CMD_PRESET_BASE && cmd < CMD_PRESET_BASE + 64 {
            self.apply_preset_by_index(cmd - CMD_PRESET_BASE);
            return;
        }
        match cmd {
            CMD_CHAT => self.show_chat_popup(false),
            CMD_HIST => self.show_chat_popup(true),
            CMD_CYCLE_MOOD => {
                let (mood_id, _) = self.engine.cycle_mood();
                self.hub.apply_local_state_patch(json!({"mood": mood_id}));
            }
            CMD_PET => {
                self.engine.trigger_pet();
                self.hub.send_interact_local("pet_head");
            }
            CMD_DND => {
                let d = self.hub.toggle_dnd();
                self.show_bubble(if d { "已开启勿扰模式~" } else { "已关闭勿扰模式~" }, 3.0);
            }
            CMD_OBS_MODE => {
                let next = !self.obs_window_mode;
                self.apply_obs_window_mode(next);
                self.show_bubble(
                    if next {
                        "已开启 OBS 窗口采集可见（OBS 选 Windows 10 采集即可透明捕获）"
                    } else {
                        "已切回纯托盘模式（隐藏任务栏图标）"
                    },
                    4.0,
                );
            }
            CMD_PERSPECTIVE_9AXIS => {
                self.perspective_9axis = !self.perspective_9axis;
                self.hub.save_ui_prefs(
                    self.always_on_top,
                    self.obs_window_mode,
                    self.hide_bubble,
                    self.perspective_9axis,
                    self.music_rhythm,
                );
                self.show_bubble(
                    if self.perspective_9axis {
                        "已开启九轴 3D 透视网格渲染~"
                    } else {
                        "已切换回经典 2D 渲染模式~"
                    },
                    3.0,
                );
            }
            CMD_MUSIC_RHYTHM => {
                self.music_rhythm = !self.music_rhythm;
                self.music.set_enabled(self.music_rhythm);
                self.hub.save_ui_prefs(
                    self.always_on_top,
                    self.obs_window_mode,
                    self.hide_bubble,
                    self.perspective_9axis,
                    self.music_rhythm,
                );
                self.show_bubble(
                    if self.music_rhythm {
                        "已开启音乐律动，放首歌试试吧♪"
                    } else {
                        "已关闭音乐律动~"
                    },
                    3.0,
                );
            }
            CMD_HIDE_BUBBLE => {
                self.hide_bubble = !self.hide_bubble;
                self.hub.save_ui_prefs(self.always_on_top, self.obs_window_mode, self.hide_bubble, self.perspective_9axis, self.music_rhythm);
            }
            CMD_RESET_SIZE => {
                self.resize_window(self.default_w);
            }
            CMD_TOP => {
                self.always_on_top = !self.always_on_top;
                self.hub.save_ui_prefs(self.always_on_top, self.obs_window_mode, self.hide_bubble, self.perspective_9axis, self.music_rhythm);
                unsafe {
                    let _ = SetWindowPos(
                        self.hwnd,
                        if self.always_on_top { HWND_TOPMOST } else { HWND_NOTOPMOST },
                        0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                    );
                }
            }
            _ => {}
        }
    }
}

/// Runs modal TrackPopupMenu OUTSIDE any `APP` RefCell borrow so WM_TICK / WM_COMMAND
/// dispatched inside the modal loop never collide with an active RefCell borrow.
fn show_context_menu_popup(snap: &MenuSnapshot) {
    unsafe {
        let Ok(menu) = CreatePopupMenu() else { return; };
        let add = |flags, id: usize, label: &str| {
            let w = wide(label);
            let _ = AppendMenuW(menu, flags, id, PCWSTR(w.as_ptr()));
        };

        add(MF_STRING, CMD_CHAT, &format!("和 {} 聊天 (Enter)", snap.char_name));
        add(MF_STRING, CMD_HIST, "查看桌面聊天记录");
        let _ = AppendMenuW(menu, MF_SEPARATOR, 0, PCWSTR::null());

        if snap.presets.len() > 1 {
            for (idx, (pid, label)) in snap.presets.iter().take(64).enumerate() {
                let fl = if *pid == snap.active_preset { MF_STRING | MF_CHECKED } else { MF_STRING };
                add(fl, CMD_PRESET_BASE + idx, &format!("装扮：{}", label));
            }
            let _ = AppendMenuW(menu, MF_SEPARATOR, 0, PCWSTR::null());
        }

        add(MF_STRING, CMD_CYCLE_MOOD, "切换表情 (1~4)");
        add(MF_STRING, CMD_PET, "摸摸头 (P)");
        add(if snap.dnd { MF_STRING | MF_CHECKED } else { MF_STRING }, CMD_DND, "勿扰模式（暂停主动搭话）");
        let _ = AppendMenuW(menu, MF_SEPARATOR, 0, PCWSTR::null());

        add(if snap.perspective_9axis { MF_STRING | MF_CHECKED } else { MF_STRING }, CMD_PERSPECTIVE_9AXIS, "九轴 3D 透视 (V)");
        add(if snap.music_rhythm { MF_STRING | MF_CHECKED } else { MF_STRING }, CMD_MUSIC_RHYTHM, "音乐律动 (M)");
        add(if snap.obs_window_mode { MF_STRING | MF_CHECKED } else { MF_STRING }, CMD_OBS_MODE, "OBS 窗口采集可见");
        add(if snap.hide_bubble { MF_STRING | MF_CHECKED } else { MF_STRING }, CMD_HIDE_BUBBLE, "直播纯净模式（隐藏气泡）");
        add(MF_STRING, CMD_RESET_SIZE, "恢复默认大小");
        add(if snap.always_on_top { MF_STRING | MF_CHECKED } else { MF_STRING }, CMD_TOP, "窗口置顶");
        let _ = AppendMenuW(menu, MF_SEPARATOR, 0, PCWSTR::null());
        add(MF_STRING, CMD_QUIT, &format!("退出 {} 桌宠", snap.char_name));

        let mut pt = POINT::default();
        let _ = GetCursorPos(&mut pt);
        let _ = SetForegroundWindow(snap.hwnd);
        let _ = TrackPopupMenu(menu, TPM_LEFTALIGN | TPM_BOTTOMALIGN, pt.x, pt.y, 0, snap.hwnd, None);
        let _ = DestroyMenu(menu);
    }
}

unsafe extern "system" fn pet_wnd_proc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    match msg {
        WM_TICK => {
            FRAME_PENDING.store(false, Ordering::Release);
            APP.with(|cell| {
                if let Ok(mut guard) = cell.try_borrow_mut() {
                    if let Some(app) = guard.as_mut() {
                        app.tick_and_present();
                    }
                }
            });
            LRESULT(0)
        }
        WM_LBUTTONDOWN => {
            let lx = (lparam.0 & 0xFFFF) as i16 as f32;
            let ly = ((lparam.0 >> 16) & 0xFFFF) as i16 as f32;
            let mut open_bubble = false;
            APP.with(|cell| {
                if let Ok(mut guard) = cell.try_borrow_mut() {
                    if let Some(app) = guard.as_mut() {
                        if let Some((bx, by, bw, bh)) = app.bubble_rect {
                            if lx >= bx && lx <= bx + bw && ly >= by && ly <= by + bh {
                                app.bubble_until = None;
                                app.show_chat_popup(true);
                                open_bubble = true;
                                return;
                            }
                        }
                        let (cx, cy) = app.engine.last_view.client_to_char(lx, ly);
                        let ear_l = app.engine.manifest.meta.hitboxes.ear_l;
                        let ear_r = app.engine.manifest.meta.hitboxes.ear_r;
                        if let Some(b) = ear_l {
                            if b.contains(cx, cy) {
                                let (px, py) = b.effect_pos();
                                app.engine.trigger_ear_boing("L", 1.0);
                                app.engine.spawn_particles(3, px, py);
                                app.hub.send_interact_local("poke_ear_L");
                            }
                        }
                        if let Some(b) = ear_r {
                            if b.contains(cx, cy) {
                                let (px, py) = b.effect_pos();
                                app.engine.trigger_ear_boing("R", 1.0);
                                app.engine.spawn_particles(3, px, py);
                                app.hub.send_interact_local("poke_ear_R");
                            }
                        }
                    }
                }
            });
            if !open_bubble {
                let _ = ReleaseCapture();
                SendMessageW(hwnd, WM_NCLBUTTONDOWN, WPARAM(HTCAPTION as usize), LPARAM(0));
            }
            LRESULT(0)
        }
        WM_LBUTTONDBLCLK => {
            APP.with(|cell| {
                if let Ok(mut guard) = cell.try_borrow_mut() {
                    if let Some(app) = guard.as_mut() {
                        app.engine.trigger_pet();
                        app.hub.send_interact_local("pet_head");
                    }
                }
            });
            LRESULT(0)
        }
        WM_RBUTTONUP => {
            let snap = APP.with(|cell| {
                cell.try_borrow().ok().and_then(|g| g.as_ref().map(|a| a.menu_snapshot()))
            });
            if let Some(s) = snap {
                show_context_menu_popup(&s);
            }
            LRESULT(0)
        }
        WM_MOUSEWHEEL => {
            let delta = ((wparam.0 >> 16) & 0xFFFF) as i16;
            let factor = if delta > 0 { 1.07_f32 } else { 0.93_f32 };
            APP.with(|cell| {
                if let Ok(mut guard) = cell.try_borrow_mut() {
                    if let Some(app) = guard.as_mut() {
                        let nw = ((app.win_w as f32) * factor).round().max(160.0) as u32;
                        app.resize_window(nw);
                    }
                }
            });
            LRESULT(0)
        }
        WM_KEYDOWN => {
            let vk = wparam.0 as u16;
            APP.with(|cell| {
                if let Ok(mut guard) = cell.try_borrow_mut() {
                    if let Some(app) = guard.as_mut() {
                        if vk == VK_RETURN.0 || vk == b'T' as u16 {
                            app.show_chat_popup(false);
                        } else if (b'1' as u16..=b'9' as u16).contains(&vk) {
                            let idx = (vk - b'1' as u16) as usize;
                            if let Some(m) = app.engine.manifest.meta.moods.get(idx).cloned() {
                                app.engine.state.mood = m.id.clone();
                                app.hub.apply_local_state_patch(json!({"mood": m.id}));
                            }
                        } else if vk == b'P' as u16 {
                            app.engine.trigger_pet();
                            app.hub.send_interact_local("pet_head");
                        } else if vk == b'E' as u16 {
                            app.engine.trigger_ear_boing("both", 1.2);
                        } else if vk == b'B' as u16 {
                            app.engine.trigger_jelly_blink();
                        } else if vk == b'S' as u16 {
                            if app.engine.cycle_preset().is_some() {
                                app.hub.apply_local_state_patch(json!({
                                    "preset": app.engine.state.preset,
                                    "hair": app.engine.state.hair,
                                    "outfit": app.engine.state.outfit,
                                }));
                                app.engine.sync_gpu_sprites(&app.gpu.d2d, &app.gpu.d3d_device, true);
                                app.engine.trigger_ear_boing("both", 0.75);
                            }
                        } else if vk == b'V' as u16 {
                            app.handle_command(CMD_PERSPECTIVE_9AXIS);
                        } else if vk == b'M' as u16 {
                            app.handle_command(CMD_MUSIC_RHYTHM);
                        }
                    }
                }
            });
            LRESULT(0)
        }
        WM_COMMAND => {
            let cmd = wparam.0 & 0xFFFF;
            if cmd == CMD_QUIT {
                let _ = DestroyWindow(hwnd);
                return LRESULT(0);
            }
            APP.with(|cell| {
                if let Ok(mut guard) = cell.try_borrow_mut() {
                    if let Some(app) = guard.as_mut() {
                        app.handle_command(cmd);
                    }
                }
            });
            LRESULT(0)
        }
        WM_TRAY => {
            let ev = (lparam.0 & 0xFFFF) as u32;
            if ev == WM_RBUTTONUP || ev == WM_LBUTTONDBLCLK {
                let snap = APP.with(|cell| {
                    cell.try_borrow().ok().and_then(|g| g.as_ref().map(|a| a.menu_snapshot()))
                });
                if let Some(s) = snap {
                    show_context_menu_popup(&s);
                }
            }
            LRESULT(0)
        }
        WM_DESTROY => {
            PostQuitMessage(0);
            LRESULT(0)
        }
        _ => DefWindowProcW(hwnd, msg, wparam, lparam),
    }
}

unsafe extern "system" fn chat_wnd_proc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    match msg {
        WM_COMMAND => {
            let id = wparam.0 & 0xFFFF;
            if id == IDC_CHAT_SEND {
                APP.with(|cell| {
                    if let Ok(mut guard) = cell.try_borrow_mut() {
                        if let Some(app) = guard.as_mut() {
                            app.submit_chat_input();
                        }
                    }
                });
            }
            LRESULT(0)
        }
        WM_CLOSE => {
            let _ = ShowWindow(hwnd, SW_HIDE);
            LRESULT(0)
        }
        _ => DefWindowProcW(hwnd, msg, wparam, lparam),
    }
}

unsafe extern "system" fn input_edit_proc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    if msg == WM_KEYDOWN {
        let vk = wparam.0 as u16;
        if vk == VK_RETURN.0 {
            APP.with(|cell| {
                if let Ok(mut guard) = cell.try_borrow_mut() {
                    if let Some(app) = guard.as_mut() {
                        app.submit_chat_input();
                    }
                }
            });
            return LRESULT(0);
        }
        if vk == VK_ESCAPE.0 {
            let chat_h = APP.with(|cell| {
                cell.try_borrow().ok().and_then(|g| g.as_ref().map(|a| a.chat_hwnd))
            });
            if let Some(ch) = chat_h {
                let _ = ShowWindow(ch, SW_HIDE);
            }
            return LRESULT(0);
        }
    }
    let orig = ORIG_EDIT_PROC.with(|p| *p.borrow());
    CallWindowProcW(orig, hwnd, msg, wparam, lparam)
}

fn create_pet_tray_icon() -> HICON {
    let mut bgra = vec![0u8; 16 * 16 * 4];
    for y in 0..16i32 {
        for x in 0..16i32 {
            let dx = x as f32 - 7.5;
            let dy = y as f32 - 8.5;
            let head = dx * dx + dy * dy <= 34.0;
            let ear_l = (2..=6).contains(&x) && (1..=6).contains(&y) && (y - 1) >= (x - 2);
            let ear_r = (9..=13).contains(&x) && (1..=6).contains(&y) && (y - 1) >= (13 - x);
            if head || ear_l || ear_r {
                let i = ((y * 16 + x) * 4) as usize;
                let eye = (y == 8 || y == 9) && (x == 5 || x == 10);
                if eye {
                    bgra[i] = 175;
                    bgra[i + 1] = 88;
                    bgra[i + 2] = 42;
                    bgra[i + 3] = 255;
                } else {
                    bgra[i] = 255;
                    bgra[i + 1] = 210;
                    bgra[i + 2] = 178;
                    bgra[i + 3] = 255;
                }
            }
        }
    }
    unsafe {
        let color = CreateBitmap(16, 16, 1, 32, Some(bgra.as_ptr() as _));
        let mask_bits = vec![0u8; 32];
        let mask = CreateBitmap(16, 16, 1, 1, Some(mask_bits.as_ptr() as _));
        let info = ICONINFO {
            fIcon: true.into(),
            xHotspot: 0,
            yHotspot: 0,
            hbmMask: mask,
            hbmColor: color,
        };
        let icon = CreateIconIndirect(&info).unwrap_or_default();
        let _ = DeleteObject(color);
        let _ = DeleteObject(mask);
        icon
    }
}
