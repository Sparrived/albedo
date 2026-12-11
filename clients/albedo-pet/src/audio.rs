use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

/// Real-time musical telemetry extracted from Windows system audio (WASAPI loopback).
#[derive(Debug, Clone, Copy, Default)]
pub struct MusicSnapshot {
    /// Smooth 0..1 indicator of whether music/audio is actively playing.
    pub active: f32,
    /// AGC-normalized overall loudness (0..1).
    pub level: f32,
    /// Low-frequency kick/bass energy (< 155 Hz, normalized 0..1).
    pub bass: f32,
    /// Mid-frequency melody/vocal/snare energy (155..1900 Hz, normalized 0..1).
    pub mid: f32,
    /// High-frequency hi-hat/sparkle energy (> 1900 Hz, normalized 0..1).
    pub high: f32,
    /// Monotonically increasing beat counter (incremented once per detected onset).
    pub beat_count: u32,
    /// Strength of the most recent detected beat (0..1).
    pub beat_strength: f32,
    /// Smoothed estimated beat period in seconds (clamped 0.28..1.05s, default 0.50s = 120 BPM).
    pub beat_period: f32,
}

/// Lightweight 3-band IIR filterbank + adaptive auto-gain + onset/BPM detector.
/// Pure Rust, zero FFT/heap allocations, safe to run at 48 kHz on a background thread.
pub struct RhythmDsp {
    sample_rate: f32,
    lp_low_1: f32,
    lp_low_2: f32,
    lp_mid_1: f32,
    lp_mid_2: f32,
    alpha_low: f32,
    alpha_mid: f32,

    agc_env: f32,
    active: f32,
    level_env: f32,
    bass_fast: f32,
    bass_slow: f32,
    mid_fast: f32,
    mid_slow: f32,
    high_fast: f32,

    since_beat: f32,
    beat_count: u32,
    beat_strength: f32,
    beat_period: f32,
}

impl RhythmDsp {
    pub fn new(sample_rate: f32) -> Self {
        let sr = sample_rate.clamp(8_000.0, 384_000.0);
        let alpha_low = 1.0 - (-2.0 * std::f32::consts::PI * 155.0 / sr).exp();
        let alpha_mid = 1.0 - (-2.0 * std::f32::consts::PI * 1900.0 / sr).exp();
        Self {
            sample_rate: sr,
            lp_low_1: 0.0,
            lp_low_2: 0.0,
            lp_mid_1: 0.0,
            lp_mid_2: 0.0,
            alpha_low,
            alpha_mid,
            agc_env: 0.04,
            active: 0.0,
            level_env: 0.0,
            bass_fast: 0.0,
            bass_slow: 0.0,
            mid_fast: 0.0,
            mid_slow: 0.0,
            high_fast: 0.0,
            since_beat: 1.0,
            beat_count: 0,
            beat_strength: 0.0,
            beat_period: 0.50,
        }
    }

    /// Process a chunk of mono samples in [-1, 1] and return the updated snapshot.
    pub fn process_mono(&mut self, samples: &[f32]) -> MusicSnapshot {
        if samples.is_empty() {
            return self.snapshot();
        }
        let n = samples.len() as f32;
        let dt = (n / self.sample_rate).clamp(0.001, 0.10);

        let mut sum_all = 0.0f32;
        let mut sum_low = 0.0f32;
        let mut sum_mid = 0.0f32;
        let mut sum_high = 0.0f32;

        let al = self.alpha_low;
        let am = self.alpha_mid;

        for &raw in samples {
            let x = if raw.is_finite() { raw.clamp(-2.0, 2.0) } else { 0.0 };
            self.lp_low_1 += al * (x - self.lp_low_1);
            self.lp_low_2 += al * (self.lp_low_1 - self.lp_low_2);
            self.lp_mid_1 += am * (x - self.lp_mid_1);
            self.lp_mid_2 += am * (self.lp_mid_1 - self.lp_mid_2);

            let low = self.lp_low_2;
            let mid = self.lp_mid_2 - low;
            let high = x - self.lp_mid_2;

            sum_all += x * x;
            sum_low += low * low;
            sum_mid += mid * mid;
            sum_high += high * high;
        }

        let rms_all = (sum_all / n).sqrt();
        let rms_low = (sum_low / n).sqrt();
        let rms_mid = (sum_mid / n).sqrt();
        let rms_high = (sum_high / n).sqrt();

        self.update_envelopes(dt, rms_all, rms_low, rms_mid, rms_high)
    }

    /// Feed silence (e.g. when WASAPI loopback reports 0 packets or AUDCLNT_BUFFERFLAGS_SILENT).
    pub fn process_silence(&mut self, dt: f32) -> MusicSnapshot {
        self.lp_low_1 *= 0.8;
        self.lp_low_2 *= 0.8;
        self.lp_mid_1 *= 0.8;
        self.lp_mid_2 *= 0.8;
        self.update_envelopes(dt.clamp(0.001, 0.10), 0.0, 0.0, 0.0, 0.0)
    }

    fn update_envelopes(
        &mut self,
        dt: f32,
        rms_all: f32,
        rms_low: f32,
        rms_mid: f32,
        rms_high: f32,
    ) -> MusicSnapshot {
        self.since_beat = (self.since_beat + dt).min(10.0);

        // Noise floor gate so complete silence / electrical hiss never triggers motion
        let has_audio = rms_all > 0.0018;
        if has_audio {
            let att = 1.0 - (-dt / 0.14).exp();
            self.active += (1.0 - self.active) * att;
            // Adaptive AGC tracks musical loudness smoothly across 10%..100% system volume
            let agc_rate = if rms_all > self.agc_env {
                1.0 - (-dt / 0.12).exp()
            } else {
                1.0 - (-dt / 3.2).exp()
            };
            self.agc_env = (self.agc_env + (rms_all - self.agc_env) * agc_rate).max(0.012);
        } else {
            let rel = 1.0 - (-dt / 0.42).exp();
            self.active *= 1.0 - rel;
            if self.active < 0.005 {
                self.active = 0.0;
            }
            self.agc_env = (self.agc_env * (1.0 - dt * 0.25)).max(0.018);
        }

        let norm = (1.0 / (self.agc_env * 1.40).max(0.016)).min(60.0);
        let raw_level = if has_audio { (rms_all * norm * 1.05).clamp(0.0, 1.0) } else { 0.0 };
        let raw_bass = if has_audio { (rms_low * norm * 1.65).clamp(0.0, 1.45) } else { 0.0 };
        let raw_mid = if has_audio { (rms_mid * norm * 1.40).clamp(0.0, 1.35) } else { 0.0 };
        let raw_high = if has_audio { (rms_high * norm * 1.85).clamp(0.0, 1.35) } else { 0.0 };

        let k_fast = 1.0 - (-dt / 0.026).exp();
        let k_slow = 1.0 - (-dt / 0.34).exp();
        let k_lvl = 1.0 - (-dt / 0.060).exp();

        self.level_env += (raw_level - self.level_env) * k_lvl;
        self.bass_fast += (raw_bass - self.bass_fast) * k_fast;
        self.bass_slow += (raw_bass - self.bass_slow) * k_slow;
        self.mid_fast += (raw_mid - self.mid_fast) * k_fast;
        self.mid_slow += (raw_mid - self.mid_slow) * k_slow;
        self.high_fast += (raw_high - self.high_fast) * k_fast;

        // Beat onset detector tuned for both punchy kicks and mastered pop/anime tracks
        let bass_flux = (self.bass_fast - self.bass_slow * 1.13).max(0.0);
        let mid_flux = (self.mid_fast - self.mid_slow * 1.18).max(0.0);
        let onset = bass_flux + mid_flux * 0.42;

        if has_audio && self.active > 0.12 && self.since_beat >= 0.22 && onset > 0.062 {
            if (0.26..=1.05).contains(&self.since_beat) {
                self.beat_period = (self.beat_period * 0.76 + self.since_beat * 0.24).clamp(0.28, 1.05);
            }
            self.beat_count = self.beat_count.wrapping_add(1);
            self.beat_strength = ((onset - 0.035) * 4.2).clamp(0.45, 1.0);
            self.since_beat = 0.0;
        } else {
            self.beat_strength *= (-dt / 0.28).exp();
        }

        self.snapshot()
    }

    pub fn snapshot(&self) -> MusicSnapshot {
        let a = self.active.clamp(0.0, 1.0);
        MusicSnapshot {
            active: a,
            level: (self.level_env * a).clamp(0.0, 1.0),
            bass: (self.bass_fast * a).clamp(0.0, 1.0),
            mid: (self.mid_fast * a).clamp(0.0, 1.0),
            high: (self.high_fast * a).clamp(0.0, 1.0),
            beat_count: self.beat_count,
            beat_strength: (self.beat_strength * a).clamp(0.0, 1.0),
            beat_period: self.beat_period,
        }
    }
}

/// Background Windows WASAPI loopback monitor that never blocks the 60 FPS UI thread.
pub struct MusicRhythmMonitor {
    enabled: Arc<AtomicBool>,
    stop: Arc<AtomicBool>,
    latest: Arc<Mutex<MusicSnapshot>>,
}

impl MusicRhythmMonitor {
    pub fn start(initially_enabled: bool) -> Self {
        let enabled = Arc::new(AtomicBool::new(initially_enabled));
        let stop = Arc::new(AtomicBool::new(false));
        let latest = Arc::new(Mutex::new(MusicSnapshot {
            beat_period: 0.50,
            ..Default::default()
        }));

        #[cfg(target_os = "windows")]
        {
            let en = Arc::clone(&enabled);
            let st = Arc::clone(&stop);
            let lt = Arc::clone(&latest);
            std::thread::spawn(move || win_wasapi::run_loopback_thread(en, st, lt));
        }

        Self { enabled, stop, latest }
    }

    pub fn set_enabled(&self, enabled: bool) {
        self.enabled.store(enabled, Ordering::Release);
        if !enabled {
            if let Ok(mut g) = self.latest.lock() {
                *g = MusicSnapshot {
                    beat_period: 0.50,
                    ..Default::default()
                };
            }
        }
    }

    pub fn snapshot(&self) -> MusicSnapshot {
        if !self.enabled.load(Ordering::Acquire) {
            return MusicSnapshot {
                beat_period: 0.50,
                ..Default::default()
            };
        }
        self.latest.lock().map(|g| *g).unwrap_or_default()
    }
}

impl Drop for MusicRhythmMonitor {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Release);
    }
}

#[cfg(target_os = "windows")]
mod win_wasapi {
    use super::{MusicSnapshot, RhythmDsp};
    use std::ffi::c_void;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::{Arc, Mutex};
    use std::time::Duration;
    use windows::core::GUID;
    use windows::Win32::Media::Audio::{
        eConsole, eMultimedia, eRender, IAudioCaptureClient, IAudioClient, IMMDeviceEnumerator,
        MMDeviceEnumerator, AUDCLNT_BUFFERFLAGS_SILENT, AUDCLNT_SHAREMODE_SHARED,
        AUDCLNT_STREAMFLAGS_LOOPBACK, WAVEFORMATEX, WAVEFORMATEXTENSIBLE,
    };
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CoTaskMemFree, CoUninitialize, CLSCTX_ALL,
        COINIT_MULTITHREADED,
    };

    const WAVE_FORMAT_PCM: u16 = 1;
    const WAVE_FORMAT_IEEE_FLOAT: u16 = 3;
    const WAVE_FORMAT_EXTENSIBLE: u16 = 0xFFFE;

    const KSDATAFORMAT_SUBTYPE_PCM: GUID = GUID::from_u128(0x00000001_0000_0010_8000_00aa00389b71);
    const KSDATAFORMAT_SUBTYPE_IEEE_FLOAT: GUID =
        GUID::from_u128(0x00000003_0000_0010_8000_00aa00389b71);

    #[derive(Clone, Copy)]
    enum SampleFmt {
        F32,
        I16,
        I32,
    }

    struct CoMemGuard(*mut c_void);
    impl Drop for CoMemGuard {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe { CoTaskMemFree(Some(self.0)) };
            }
        }
    }

    pub fn run_loopback_thread(
        enabled: Arc<AtomicBool>,
        stop: Arc<AtomicBool>,
        latest: Arc<Mutex<MusicSnapshot>>,
    ) {
        unsafe {
            let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
        }

        while !stop.load(Ordering::Acquire) {
            if !enabled.load(Ordering::Acquire) {
                std::thread::sleep(Duration::from_millis(80));
                continue;
            }
            if capture_session(&enabled, &stop, &latest).is_err() {
                // Default audio device might be temporarily unavailable or switching (e.g. headphones plugged in)
                if let Ok(mut g) = latest.lock() {
                    g.active = 0.0;
                    g.level = 0.0;
                    g.bass = 0.0;
                    g.mid = 0.0;
                    g.high = 0.0;
                    g.beat_strength = 0.0;
                }
                for _ in 0..15 {
                    if stop.load(Ordering::Acquire) || !enabled.load(Ordering::Acquire) {
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(100));
                }
            }
        }

        unsafe {
            CoUninitialize();
        }
    }

    fn capture_session(
        enabled: &Arc<AtomicBool>,
        stop: &Arc<AtomicBool>,
        latest: &Arc<Mutex<MusicSnapshot>>,
    ) -> windows::core::Result<()> {
        unsafe {
            let enumerator: IMMDeviceEnumerator =
                CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL)?;
            let device = enumerator
                .GetDefaultAudioEndpoint(eRender, eMultimedia)
                .or_else(|_| enumerator.GetDefaultAudioEndpoint(eRender, eConsole))?;
            let audio_client: IAudioClient = device.Activate(CLSCTX_ALL, None)?;
            let pwfx: *mut WAVEFORMATEX = audio_client.GetMixFormat()?;
            if pwfx.is_null() {
                return Ok(());
            }
            let _guard = CoMemGuard(pwfx as *mut c_void);

            let wfx = std::ptr::read_unaligned(pwfx);
            let channels = (wfx.nChannels as usize).max(1);
            let sample_rate = (wfx.nSamplesPerSec as f32).max(8_000.0);
            let bits = wfx.wBitsPerSample;
            let tag = wfx.wFormatTag;

            let fmt = if tag == WAVE_FORMAT_IEEE_FLOAT && bits == 32 {
                SampleFmt::F32
            } else if tag == WAVE_FORMAT_PCM && bits == 16 {
                SampleFmt::I16
            } else if tag == WAVE_FORMAT_PCM && bits == 32 {
                SampleFmt::I32
            } else if tag == WAVE_FORMAT_EXTENSIBLE {
                let ext = std::ptr::read_unaligned(pwfx as *const WAVEFORMATEXTENSIBLE);
                let sub = ext.SubFormat;
                if sub == KSDATAFORMAT_SUBTYPE_IEEE_FLOAT && bits == 32 {
                    SampleFmt::F32
                } else if sub == KSDATAFORMAT_SUBTYPE_PCM && bits == 16 {
                    SampleFmt::I16
                } else if sub == KSDATAFORMAT_SUBTYPE_PCM && bits == 32 {
                    SampleFmt::I32
                } else {
                    SampleFmt::F32
                }
            } else {
                SampleFmt::F32
            };

            // 50 ms shared loopback ring buffer (500_000 * 100ns)
            audio_client.Initialize(
                AUDCLNT_SHAREMODE_SHARED,
                AUDCLNT_STREAMFLAGS_LOOPBACK,
                500_000,
                0,
                pwfx,
                None,
            )?;
            let capture_client: IAudioCaptureClient = audio_client.GetService()?;
            audio_client.Start()?;

            let mut dsp = RhythmDsp::new(sample_rate);
            let mut mono_buf: Vec<f32> = Vec::with_capacity(2048);
            let inv_ch = 1.0 / channels as f32;

            while !stop.load(Ordering::Acquire) && enabled.load(Ordering::Acquire) {
                std::thread::sleep(Duration::from_millis(10));

                let mut got_frames = false;
                loop {
                    let packet_len = capture_client.GetNextPacketSize()?;
                    if packet_len == 0 {
                        break;
                    }
                    let mut data_ptr: *mut u8 = std::ptr::null_mut();
                    let mut num_frames: u32 = 0;
                    let mut flags: u32 = 0;
                    capture_client.GetBuffer(
                        &mut data_ptr,
                        &mut num_frames,
                        &mut flags,
                        None,
                        None,
                    )?;

                    let frames = num_frames as usize;
                    let silent = (flags & AUDCLNT_BUFFERFLAGS_SILENT.0 as u32) != 0 || data_ptr.is_null();

                    let snap = if silent || frames == 0 {
                        dsp.process_silence((frames as f32 / sample_rate).max(0.010))
                    } else {
                        got_frames = true;
                        mono_buf.clear();
                        mono_buf.reserve(frames);
                        match fmt {
                            SampleFmt::F32 => {
                                let total = frames * channels;
                                let slice = std::slice::from_raw_parts(data_ptr as *const f32, total);
                                for chunk in slice.chunks_exact(channels) {
                                    let mut s = 0.0f32;
                                    for &v in chunk {
                                        s += v;
                                    }
                                    mono_buf.push(s * inv_ch);
                                }
                            }
                            SampleFmt::I16 => {
                                let total = frames * channels;
                                let slice = std::slice::from_raw_parts(data_ptr as *const i16, total);
                                for chunk in slice.chunks_exact(channels) {
                                    let mut s = 0.0f32;
                                    for &v in chunk {
                                        s += v as f32 / 32768.0;
                                    }
                                    mono_buf.push(s * inv_ch);
                                }
                            }
                            SampleFmt::I32 => {
                                let total = frames * channels;
                                let slice = std::slice::from_raw_parts(data_ptr as *const i32, total);
                                for chunk in slice.chunks_exact(channels) {
                                    let mut s = 0.0f32;
                                    for &v in chunk {
                                        s += v as f32 / 2_147_483_648.0;
                                    }
                                    mono_buf.push(s * inv_ch);
                                }
                            }
                        }
                        dsp.process_mono(&mono_buf)
                    };

                    capture_client.ReleaseBuffer(num_frames)?;
                    if let Ok(mut g) = latest.lock() {
                        *g = snap;
                    }
                }

                if !got_frames {
                    let snap = dsp.process_silence(0.010);
                    if let Ok(mut g) = latest.lock() {
                        *g = snap;
                    }
                }
            }

            let _ = audio_client.Stop();
            Ok(())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn silence_stays_zero_and_beats_detect_120bpm_kick() {
        let sr = 48_000.0f32;
        let mut dsp = RhythmDsp::new(sr);

        // 1. Complete silence should produce zero activity
        let s0 = dsp.process_silence(0.05);
        assert!(s0.active < 0.01 && s0.level < 0.01 && s0.beat_count == 0);

        // 2. Synthesize 3 seconds of 120 BPM kick pulses (every 0.50s) + light synth pad
        let mut last_snap = s0;
        for b in 0..300 {
            let t0 = b as f32 * 0.01;
            let mut buf = [0.0f32; 480]; // 10 ms per block
            for (i, slot) in buf.iter_mut().enumerate() {
                let t = t0 + i as f32 / sr;
                let beat_t = t % 0.50;
                let kick_env = (-beat_t * 28.0).exp();
                let kick = (2.0 * std::f32::consts::PI * 65.0 * t).sin() * kick_env * 0.45;
                let pad = (2.0 * std::f32::consts::PI * 440.0 * t).sin() * 0.05;
                *slot = kick + pad;
            }
            last_snap = dsp.process_mono(&buf);
        }
        assert!(last_snap.active > 0.85, "expected active music, got {}", last_snap.active);
        assert!(last_snap.beat_count >= 4, "expected >=4 beats in 3s @120bpm, got {}", last_snap.beat_count);
        assert!(
            (last_snap.beat_period - 0.50).abs() < 0.12,
            "expected ~0.50s beat period, got {}",
            last_snap.beat_period
        );

        // 3. After 2.5s of silence, activity decays smoothly back to 0
        for _ in 0..250 {
            last_snap = dsp.process_silence(0.01);
        }
        assert!(last_snap.active < 0.05, "expected smooth decay to idle, got {}", last_snap.active);
    }

    #[cfg(target_os = "windows")]
    #[test]
    #[ignore]
    fn probe_live_wasapi() {
        let mon = MusicRhythmMonitor::start(true);
        for i in 0..20 {
            std::thread::sleep(std::time::Duration::from_millis(120));
            let s = mon.snapshot();
            println!(
                "t={:.2}s act={:.3} lvl={:.3} bass={:.3} mid={:.3} high={:.3} beats={} bstr={:.3} per={:.2}",
                (i + 1) as f32 * 0.12,
                s.active, s.level, s.bass, s.mid, s.high, s.beat_count, s.beat_strength, s.beat_period
            );
        }
    }
}
