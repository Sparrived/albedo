#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod audio;
mod config;
mod engine;
mod hub;
mod manifest;
mod math;
mod platform;
mod ws_client;

#[cfg(not(target_os = "windows"))]
fn main() {
    eprintln!("albedo-pet Direct2D/DirectComposition build targets Windows x86_64.");
}

#[cfg(target_os = "windows")]
fn main() {
    platform::win_ui::run();
}
