use crate::math::Mat2D;
use crate::platform::d3d_mesh::D3dMeshRenderer;
use windows::core::{Interface, HSTRING};
use windows::Win32::Foundation::HWND;
use windows::Win32::Graphics::Direct2D::Common::{
    D2D1_ALPHA_MODE_PREMULTIPLIED, D2D1_COLOR_F, D2D1_PIXEL_FORMAT, D2D_POINT_2F, D2D_RECT_F,
};
use windows::Win32::Graphics::Direct2D::{
    D2D1CreateFactory, ID2D1Bitmap1, ID2D1Device, ID2D1DeviceContext, ID2D1Factory1,
    ID2D1SolidColorBrush, D2D1_BITMAP_OPTIONS_CANNOT_DRAW, D2D1_BITMAP_OPTIONS_TARGET,
    D2D1_BITMAP_PROPERTIES1, D2D1_DEVICE_CONTEXT_OPTIONS_NONE, D2D1_DRAW_TEXT_OPTIONS_NONE,
    D2D1_FACTORY_TYPE_SINGLE_THREADED, D2D1_ROUNDED_RECT,
};
use windows::Win32::Graphics::Direct3D::{D3D_DRIVER_TYPE_HARDWARE, D3D_DRIVER_TYPE_WARP};
use windows::Win32::Graphics::Direct3D11::{
    D3D11CreateDevice, ID3D11Device, ID3D11DeviceContext, ID3D11RenderTargetView, ID3D11Texture2D,
    D3D11_CREATE_DEVICE_BGRA_SUPPORT, D3D11_SDK_VERSION,
};
use windows::Win32::Graphics::DirectComposition::{
    DCompositionCreateDevice, IDCompositionDevice, IDCompositionTarget, IDCompositionVisual,
};
use windows::Win32::Graphics::DirectWrite::{
    DWriteCreateFactory, IDWriteFactory, IDWriteTextFormat, DWRITE_FACTORY_TYPE_SHARED,
    DWRITE_FONT_STRETCH_NORMAL, DWRITE_FONT_STYLE_NORMAL, DWRITE_FONT_WEIGHT_BOLD,
    DWRITE_FONT_WEIGHT_NORMAL, DWRITE_TEXT_METRICS,
};
use windows::Win32::Graphics::Dxgi::Common::{
    DXGI_ALPHA_MODE_PREMULTIPLIED, DXGI_FORMAT_B8G8R8A8_UNORM, DXGI_SAMPLE_DESC,
};
use windows::Win32::Graphics::Dxgi::{
    IDXGIAdapter, IDXGIDevice, IDXGIFactory2, IDXGISurface, IDXGISwapChain1, DXGI_PRESENT,
    DXGI_SCALING_STRETCH, DXGI_SWAP_CHAIN_DESC1, DXGI_SWAP_CHAIN_FLAG,
    DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL, DXGI_USAGE_RENDER_TARGET_OUTPUT,
};

/// D3D11 + Direct2D + DirectComposition transparent GPU swapchain & DirectWrite text renderer.
pub struct D2dHost {
    pub d3d_device: ID3D11Device,
    pub d3d_ctx: ID3D11DeviceContext,
    pub main_rtv: Option<ID3D11RenderTargetView>,
    pub mesh: Option<D3dMeshRenderer>,
    _d2d_factory: ID2D1Factory1,
    _d2d_device: ID2D1Device,
    pub d2d: ID2D1DeviceContext,
    swap_chain: IDXGISwapChain1,
    target_bmp: Option<ID2D1Bitmap1>,
    _dcomp_device: IDCompositionDevice,
    _dcomp_target: IDCompositionTarget,
    _dcomp_visual: IDCompositionVisual,
    dwrite: IDWriteFactory,
    fmt_head: IDWriteTextFormat,
    fmt_body: IDWriteTextFormat,
    pub brush_pink: ID2D1SolidColorBrush,
    pub brush_blue: ID2D1SolidColorBrush,
    brush_bubble_bg: ID2D1SolidColorBrush,
    brush_bubble_border: ID2D1SolidColorBrush,
    brush_head_txt: ID2D1SolidColorBrush,
    brush_body_txt: ID2D1SolidColorBrush,
}

impl D2dHost {
    pub fn new(hwnd: HWND, width: u32, height: u32, dpi_scale: f32) -> windows::core::Result<Self> {
        unsafe {
            let mut d3d_opt: Option<ID3D11Device> = None;
            let mut ctx_opt: Option<ID3D11DeviceContext> = None;
            let res = D3D11CreateDevice(
                None,
                D3D_DRIVER_TYPE_HARDWARE,
                None,
                D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                None,
                D3D11_SDK_VERSION,
                Some(&mut d3d_opt),
                None,
                Some(&mut ctx_opt),
            );
            if res.is_err() {
                D3D11CreateDevice(
                    None,
                    D3D_DRIVER_TYPE_WARP,
                    None,
                    D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                    None,
                    D3D11_SDK_VERSION,
                    Some(&mut d3d_opt),
                    None,
                    Some(&mut ctx_opt),
                )?;
            }
            let d3d_device = d3d_opt.unwrap();
            let d3d_ctx = ctx_opt.unwrap();
            let dxgi_device: IDXGIDevice = d3d_device.cast()?;
            let dxgi_adapter: IDXGIAdapter = dxgi_device.GetAdapter()?;
            let dxgi_factory: IDXGIFactory2 = dxgi_adapter.GetParent()?;

            let d2d_factory: ID2D1Factory1 =
                D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED, None)?;
            let d2d_device = d2d_factory.CreateDevice(&dxgi_device)?;
            let d2d = d2d_device.CreateDeviceContext(D2D1_DEVICE_CONTEXT_OPTIONS_NONE)?;

            let desc = DXGI_SWAP_CHAIN_DESC1 {
                Width: width.max(1),
                Height: height.max(1),
                Format: DXGI_FORMAT_B8G8R8A8_UNORM,
                Stereo: false.into(),
                SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
                BufferUsage: DXGI_USAGE_RENDER_TARGET_OUTPUT,
                BufferCount: 2,
                Scaling: DXGI_SCALING_STRETCH,
                SwapEffect: DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL,
                AlphaMode: DXGI_ALPHA_MODE_PREMULTIPLIED,
                Flags: 0,
            };
            let swap_chain = dxgi_factory.CreateSwapChainForComposition(&dxgi_device, &desc, None)?;

            let dcomp_device: IDCompositionDevice = DCompositionCreateDevice(&dxgi_device)?;
            let dcomp_target = dcomp_device.CreateTargetForHwnd(hwnd, true)?;
            let dcomp_visual = dcomp_device.CreateVisual()?;
            dcomp_visual.SetContent(&swap_chain)?;
            dcomp_target.SetRoot(&dcomp_visual)?;
            dcomp_device.Commit()?;

            let dwrite: IDWriteFactory = DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED)?;
            let font_family = HSTRING::from("Microsoft YaHei UI");
            let locale = HSTRING::from("zh-CN");
            let fmt_head = dwrite.CreateTextFormat(
                &font_family,
                None,
                DWRITE_FONT_WEIGHT_BOLD,
                DWRITE_FONT_STYLE_NORMAL,
                DWRITE_FONT_STRETCH_NORMAL,
                10.5 * dpi_scale,
                &locale,
            )?;
            let fmt_body = dwrite.CreateTextFormat(
                &font_family,
                None,
                DWRITE_FONT_WEIGHT_NORMAL,
                DWRITE_FONT_STYLE_NORMAL,
                DWRITE_FONT_STRETCH_NORMAL,
                12.0 * dpi_scale,
                &locale,
            )?;

            let mk_brush = |r: f32, g: f32, b: f32, a: f32| {
                d2d.CreateSolidColorBrush(&D2D1_COLOR_F { r, g, b, a }, None)
            };
            let brush_pink = mk_brush(1.0, 0.62, 0.77, 1.0)?;
            let brush_blue = mk_brush(0.56, 0.77, 1.0, 1.0)?;
            let brush_bubble_bg = mk_brush(20.0 / 255.0, 29.0 / 255.0, 58.0 / 255.0, 0.89)?;
            let brush_bubble_border = mk_brush(176.0 / 255.0, 208.0 / 255.0, 1.0, 0.56)?;
            let brush_head_txt = mk_brush(167.0 / 255.0, 201.0 / 255.0, 1.0, 1.0)?;
            let brush_body_txt = mk_brush(244.0 / 255.0, 248.0 / 255.0, 1.0, 1.0)?;

            let mesh = D3dMeshRenderer::new(&d3d_device, width.max(1), height.max(1)).ok();

            let mut host = Self {
                d3d_device,
                d3d_ctx,
                main_rtv: None,
                mesh,
                _d2d_factory: d2d_factory,
                _d2d_device: d2d_device,
                d2d,
                swap_chain,
                target_bmp: None,
                _dcomp_device: dcomp_device,
                _dcomp_target: dcomp_target,
                _dcomp_visual: dcomp_visual,
                dwrite,
                fmt_head,
                fmt_body,
                brush_pink,
                brush_blue,
                brush_bubble_bg,
                brush_bubble_border,
                brush_head_txt,
                brush_body_txt,
            };
            host.bind_backbuffer()?;
            Ok(host)
        }
    }

    fn bind_backbuffer(&mut self) -> windows::core::Result<()> {
        unsafe {
            let tex: ID3D11Texture2D = self.swap_chain.GetBuffer(0)?;
            let mut rtv_opt = None;
            self.d3d_device.CreateRenderTargetView(&tex, None, Some(&mut rtv_opt))?;
            self.main_rtv = rtv_opt;

            let surface: IDXGISurface = tex.cast()?;
            let props = D2D1_BITMAP_PROPERTIES1 {
                pixelFormat: D2D1_PIXEL_FORMAT {
                    format: DXGI_FORMAT_B8G8R8A8_UNORM,
                    alphaMode: D2D1_ALPHA_MODE_PREMULTIPLIED,
                },
                dpiX: 96.0,
                dpiY: 96.0,
                bitmapOptions: D2D1_BITMAP_OPTIONS_TARGET | D2D1_BITMAP_OPTIONS_CANNOT_DRAW,
                ..Default::default()
            };
            let bmp = self.d2d.CreateBitmapFromDxgiSurface(&surface, Some(&props))?;
            self.d2d.SetTarget(&bmp);
            self.target_bmp = Some(bmp);
            Ok(())
        }
    }

    pub fn resize(&mut self, nw: u32, nh: u32) -> windows::core::Result<()> {
        unsafe {
            self.d3d_ctx.OMSetRenderTargets(None, None);
            self.d3d_ctx.PSSetShaderResources(0, Some(&[None, None]));
            self.main_rtv = None;
            if let Some(ref mut m) = self.mesh {
                m.release_masks();
            }
            self.d2d.SetTarget(None);
            self.target_bmp = None;
            self.d3d_ctx.Flush();
            self.swap_chain.ResizeBuffers(
                2,
                nw.max(1),
                nh.max(1),
                DXGI_FORMAT_B8G8R8A8_UNORM,
                DXGI_SWAP_CHAIN_FLAG(0),
            )?;
            self.bind_backbuffer()?;
            if let Some(ref mut m) = self.mesh {
                let _ = m.resize_masks(&self.d3d_device, nw.max(1), nh.max(1));
            }
            Ok(())
        }
    }

    pub fn begin_frame(&self) {
        unsafe {
            self.d2d.BeginDraw();
            self.d2d.Clear(Some(&D2D1_COLOR_F { r: 0.0, g: 0.0, b: 0.0, a: 0.0 }));
        }
    }

    /// Begin Direct2D drawing WITHOUT clearing, so D2D particles & DirectWrite bubbles
    /// composite seamlessly over the D3D11 3D mesh pass on the same backbuffer.
    pub fn begin_d2d_overlay(&self) {
        unsafe {
            self.d2d.BeginDraw();
        }
    }

    pub fn end_and_present(&self) {
        unsafe {
            let _ = self.d2d.EndDraw(None, None);
            let _ = self.swap_chain.Present(1, DXGI_PRESENT(0));
        }
    }

    /// Render a crisp DirectWrite floating speech bubble and return its hit-test rect.
    pub fn draw_speech_bubble(
        &self,
        speaker: &str,
        text: &str,
        win_w: f32,
        dpi_scale: f32,
    ) -> Option<(f32, f32, f32, f32)> {
        let s = dpi_scale;
        let max_bw = (win_w - 14.0 * s).clamp(130.0 * s, 244.0 * s);
        let pad_x = 10.0 * s;
        let pad_top = 22.0 * s;
        let pad_bot = 9.0 * s;
        let text_w = (max_bw - pad_x * 2.0).max(80.0);

        let head_str = format!("✦ {}  ·  点击看记录", speaker);
        let wtext: Vec<u16> = text.encode_utf16().collect();
        let whead: Vec<u16> = head_str.encode_utf16().collect();

        unsafe {
            let body_layout = self.dwrite.CreateTextLayout(&wtext, &self.fmt_body, text_w, 180.0 * s).ok()?;
            let head_layout = self.dwrite.CreateTextLayout(&whead, &self.fmt_head, text_w, 22.0 * s).ok()?;
            let mut metrics = DWRITE_TEXT_METRICS::default();
            let _ = body_layout.GetMetrics(&mut metrics);
            let bh = (metrics.height + pad_top + pad_bot).clamp(44.0 * s, 190.0 * s);
            let bx = ((win_w - max_bw) * 0.5).max(4.0);
            let by = 6.0 * s;

            let id_mat = Mat2D::identity().to_d2d();
            self.d2d.SetTransform(&id_mat);

            let rrect = D2D1_ROUNDED_RECT {
                rect: D2D_RECT_F {
                    left: bx,
                    top: by,
                    right: bx + max_bw,
                    bottom: by + bh,
                },
                radiusX: 12.0 * s,
                radiusY: 12.0 * s,
            };
            self.d2d.FillRoundedRectangle(&rrect, &self.brush_bubble_bg);
            self.d2d.DrawRoundedRectangle(&rrect, &self.brush_bubble_border, 1.1 * s, None);

            self.d2d.DrawTextLayout(
                D2D_POINT_2F { x: bx + pad_x, y: by + 5.0 * s },
                &head_layout,
                &self.brush_head_txt,
                D2D1_DRAW_TEXT_OPTIONS_NONE,
            );
            self.d2d.DrawTextLayout(
                D2D_POINT_2F { x: bx + pad_x, y: by + pad_top },
                &body_layout,
                &self.brush_body_txt,
                D2D1_DRAW_TEXT_OPTIONS_NONE,
            );
            Some((bx, by, max_bw, bh))
        }
    }
}
