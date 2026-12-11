use windows::core::{s, PCSTR};
use windows::Win32::Graphics::Direct3D::Fxc::D3DCompile;
use windows::Win32::Graphics::Direct3D::{ID3DBlob, D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST};
use windows::Win32::Graphics::Direct3D11::{
    ID3D11BlendState, ID3D11Buffer, ID3D11Device, ID3D11DeviceContext, ID3D11InputLayout,
    ID3D11PixelShader, ID3D11RasterizerState, ID3D11RenderTargetView, ID3D11SamplerState,
    ID3D11ShaderResourceView, ID3D11Texture2D, ID3D11VertexShader, D3D11_BIND_CONSTANT_BUFFER,
    D3D11_BIND_INDEX_BUFFER, D3D11_BIND_RENDER_TARGET, D3D11_BIND_SHADER_RESOURCE,
    D3D11_BIND_VERTEX_BUFFER, D3D11_BLEND_DESC, D3D11_BLEND_INV_SRC_ALPHA, D3D11_BLEND_ONE,
    D3D11_BLEND_OP_ADD, D3D11_BUFFER_DESC, D3D11_COLOR_WRITE_ENABLE_ALL,
    D3D11_COMPARISON_NEVER, D3D11_CPU_ACCESS_WRITE, D3D11_CULL_NONE, D3D11_FILL_SOLID,
    D3D11_FILTER_MIN_MAG_MIP_LINEAR, D3D11_INPUT_ELEMENT_DESC, D3D11_INPUT_PER_VERTEX_DATA,
    D3D11_MAPPED_SUBRESOURCE, D3D11_MAP_WRITE_DISCARD, D3D11_RASTERIZER_DESC,
    D3D11_RENDER_TARGET_BLEND_DESC, D3D11_SAMPLER_DESC, D3D11_SUBRESOURCE_DATA,
    D3D11_TEXTURE2D_DESC, D3D11_TEXTURE_ADDRESS_CLAMP, D3D11_USAGE_DEFAULT, D3D11_USAGE_DYNAMIC,
    D3D11_USAGE_IMMUTABLE, D3D11_VIEWPORT,
};
use windows::Win32::Graphics::Dxgi::Common::{
    DXGI_FORMAT_B8G8R8A8_UNORM, DXGI_FORMAT_R16_UINT, DXGI_FORMAT_R32G32_FLOAT,
    DXGI_FORMAT_R32_FLOAT, DXGI_SAMPLE_DESC,
};

const MESH_HLSL: &str = r#"
cbuffer PsParams : register(b0) {
    float2 inv_rt_size;
    float  opacity;
    float  use_mask;
};

Texture2D    tex_sprite : register(t0);
Texture2D    tex_mask   : register(t1);
SamplerState samp_lin   : register(s0);

struct VsIn {
    float2 pos   : POSITION;
    float2 uv    : TEXCOORD0;
    float  shade : TEXCOORD1;
};

struct PsIn {
    float4 pos   : SV_POSITION;
    float2 uv    : TEXCOORD0;
    float  shade : TEXCOORD1;
};

PsIn vs_main(VsIn inp) {
    PsIn o;
    o.pos   = float4(inp.pos, 0.0, 1.0);
    o.uv    = inp.uv;
    o.shade = inp.shade;
    return o;
}

float4 ps_main(PsIn inp) : SV_TARGET {
    float4 c = tex_sprite.Sample(samp_lin, inp.uv);
    float m = (use_mask > 0.5) ? tex_mask.Sample(samp_lin, inp.pos.xy * inv_rt_size).a : 1.0;
    float s = inp.shade;
    // Cool anime cel-shadow tint when s < 1.0, subtle warm highlight lift when s > 1.0 (premultiplied-safe)
    float3 cool_shadow = c.rgb * float3(0.82, 0.83, 0.94);
    float3 rgb = (s < 1.0) ? lerp(cool_shadow, c.rgb, saturate(s)) : min(c.rgb * s, c.aaa);
    return float4(rgb, c.a) * (opacity * m);
}
"#;

#[repr(C)]
#[derive(Debug, Clone, Copy)]
pub struct MeshVert {
    pub x: f32,
    pub y: f32,
    pub u: f32,
    pub v: f32,
    pub shade: f32,
}

#[repr(C)]
#[derive(Debug, Clone, Copy)]
struct PsParams {
    inv_rt_w: f32,
    inv_rt_h: f32,
    opacity: f32,
    use_mask: f32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MaskTarget {
    Main,
    FaceMask,
    MouthMask,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MaskSource {
    None,
    FaceMask,
    MouthMask,
}

struct MaskSurface {
    _tex: ID3D11Texture2D,
    rtv: ID3D11RenderTargetView,
    srv: ID3D11ShaderResourceView,
}

/// Ultra-light GPU D3D11 subdivided triangle-mesh renderer with screen-space alpha-mask clipping.
/// Shares the exact same `ID3D11Device` and `IDXGISwapChain1` backbuffer as `D2dHost`.
pub struct D3dMeshRenderer {
    vs: ID3D11VertexShader,
    ps: ID3D11PixelShader,
    input_layout: ID3D11InputLayout,
    blend_premul: ID3D11BlendState,
    rast_nocull: ID3D11RasterizerState,
    sampler_linear: ID3D11SamplerState,
    cb_ps: ID3D11Buffer,
    vb: ID3D11Buffer,
    ib: ID3D11Buffer,
    vb_cap: usize,
    ib_cap: usize,
    dummy_white_srv: ID3D11ShaderResourceView,
    face_mask: Option<MaskSurface>,
    mouth_mask: Option<MaskSurface>,
    rt_w: u32,
    rt_h: u32,
    pub verts: Vec<MeshVert>,
    pub indices: Vec<u16>,
}

impl D3dMeshRenderer {
    pub fn new(device: &ID3D11Device, width: u32, height: u32) -> windows::core::Result<Self> {
        unsafe {
            let vs_blob = compile_shader(MESH_HLSL, s!("vs_main"), s!("vs_4_0"))?;
            let ps_blob = compile_shader(MESH_HLSL, s!("ps_main"), s!("ps_4_0"))?;

            let vs_bytes = std::slice::from_raw_parts(
                vs_blob.GetBufferPointer() as *const u8,
                vs_blob.GetBufferSize(),
            );
            let ps_bytes = std::slice::from_raw_parts(
                ps_blob.GetBufferPointer() as *const u8,
                ps_blob.GetBufferSize(),
            );

            let mut vs_opt = None;
            device.CreateVertexShader(vs_bytes, None, Some(&mut vs_opt))?;
            let vs = vs_opt.unwrap();

            let mut ps_opt = None;
            device.CreatePixelShader(ps_bytes, None, Some(&mut ps_opt))?;
            let ps = ps_opt.unwrap();

            let layout_desc = [
                D3D11_INPUT_ELEMENT_DESC {
                    SemanticName: s!("POSITION"),
                    SemanticIndex: 0,
                    Format: DXGI_FORMAT_R32G32_FLOAT,
                    InputSlot: 0,
                    AlignedByteOffset: 0,
                    InputSlotClass: D3D11_INPUT_PER_VERTEX_DATA,
                    InstanceDataStepRate: 0,
                },
                D3D11_INPUT_ELEMENT_DESC {
                    SemanticName: s!("TEXCOORD"),
                    SemanticIndex: 0,
                    Format: DXGI_FORMAT_R32G32_FLOAT,
                    InputSlot: 0,
                    AlignedByteOffset: 8,
                    InputSlotClass: D3D11_INPUT_PER_VERTEX_DATA,
                    InstanceDataStepRate: 0,
                },
                D3D11_INPUT_ELEMENT_DESC {
                    SemanticName: s!("TEXCOORD"),
                    SemanticIndex: 1,
                    Format: DXGI_FORMAT_R32_FLOAT,
                    InputSlot: 0,
                    AlignedByteOffset: 16,
                    InputSlotClass: D3D11_INPUT_PER_VERTEX_DATA,
                    InstanceDataStepRate: 0,
                },
            ];
            let mut il_opt = None;
            device.CreateInputLayout(&layout_desc, vs_bytes, Some(&mut il_opt))?;
            let input_layout = il_opt.unwrap();

            let mut blend_desc = D3D11_BLEND_DESC::default();
            blend_desc.RenderTarget[0] = D3D11_RENDER_TARGET_BLEND_DESC {
                BlendEnable: true.into(),
                SrcBlend: D3D11_BLEND_ONE,
                DestBlend: D3D11_BLEND_INV_SRC_ALPHA,
                BlendOp: D3D11_BLEND_OP_ADD,
                SrcBlendAlpha: D3D11_BLEND_ONE,
                DestBlendAlpha: D3D11_BLEND_INV_SRC_ALPHA,
                BlendOpAlpha: D3D11_BLEND_OP_ADD,
                RenderTargetWriteMask: D3D11_COLOR_WRITE_ENABLE_ALL.0 as u8,
            };
            let mut blend_opt = None;
            device.CreateBlendState(&blend_desc, Some(&mut blend_opt))?;
            let blend_premul = blend_opt.unwrap();

            let rast_desc = D3D11_RASTERIZER_DESC {
                FillMode: D3D11_FILL_SOLID,
                CullMode: D3D11_CULL_NONE,
                FrontCounterClockwise: false.into(),
                DepthClipEnable: false.into(),
                ScissorEnable: false.into(),
                MultisampleEnable: false.into(),
                AntialiasedLineEnable: false.into(),
                ..Default::default()
            };
            let mut rast_opt = None;
            device.CreateRasterizerState(&rast_desc, Some(&mut rast_opt))?;
            let rast_nocull = rast_opt.unwrap();

            let samp_desc = D3D11_SAMPLER_DESC {
                Filter: D3D11_FILTER_MIN_MAG_MIP_LINEAR,
                AddressU: D3D11_TEXTURE_ADDRESS_CLAMP,
                AddressV: D3D11_TEXTURE_ADDRESS_CLAMP,
                AddressW: D3D11_TEXTURE_ADDRESS_CLAMP,
                ComparisonFunc: D3D11_COMPARISON_NEVER,
                MaxLOD: f32::MAX,
                ..Default::default()
            };
            let mut samp_opt = None;
            device.CreateSamplerState(&samp_desc, Some(&mut samp_opt))?;
            let sampler_linear = samp_opt.unwrap();

            let cb_desc = D3D11_BUFFER_DESC {
                ByteWidth: std::mem::size_of::<PsParams>() as u32,
                Usage: D3D11_USAGE_DYNAMIC,
                BindFlags: D3D11_BIND_CONSTANT_BUFFER.0 as u32,
                CPUAccessFlags: D3D11_CPU_ACCESS_WRITE.0 as u32,
                ..Default::default()
            };
            let mut cb_opt = None;
            device.CreateBuffer(&cb_desc, None, Some(&mut cb_opt))?;
            let cb_ps = cb_opt.unwrap();

            let vb_cap = 1024usize;
            let ib_cap = 6144usize;
            let vb = create_dynamic_buf(
                device,
                (vb_cap * std::mem::size_of::<MeshVert>()) as u32,
                D3D11_BIND_VERTEX_BUFFER.0 as u32,
            )?;
            let ib = create_dynamic_buf(
                device,
                (ib_cap * std::mem::size_of::<u16>()) as u32,
                D3D11_BIND_INDEX_BUFFER.0 as u32,
            )?;

            let white_px = [255u8, 255, 255, 255];
            let dummy_white_srv = create_bgra_srv(device, 1, 1, &white_px)?;

            let mut renderer = Self {
                vs,
                ps,
                input_layout,
                blend_premul,
                rast_nocull,
                sampler_linear,
                cb_ps,
                vb,
                ib,
                vb_cap,
                ib_cap,
                dummy_white_srv,
                face_mask: None,
                mouth_mask: None,
                rt_w: width.max(1),
                rt_h: height.max(1),
                verts: Vec::with_capacity(512),
                indices: Vec::with_capacity(2048),
            };
            renderer.resize_masks(device, width, height)?;
            Ok(renderer)
        }
    }

    pub fn release_masks(&mut self) {
        self.face_mask = None;
        self.mouth_mask = None;
    }

    pub fn resize_masks(&mut self, device: &ID3D11Device, width: u32, height: u32) -> windows::core::Result<()> {
        self.rt_w = width.max(1);
        self.rt_h = height.max(1);
        self.face_mask = Some(create_mask_surface(device, self.rt_w, self.rt_h)?);
        self.mouth_mask = Some(create_mask_surface(device, self.rt_w, self.rt_h)?);
        Ok(())
    }

    pub fn begin_pass(&self, ctx: &ID3D11DeviceContext, main_rtv: &ID3D11RenderTargetView) {
        let clear = [0.0f32, 0.0, 0.0, 0.0];
        let vp = D3D11_VIEWPORT {
            TopLeftX: 0.0,
            TopLeftY: 0.0,
            Width: self.rt_w as f32,
            Height: self.rt_h as f32,
            MinDepth: 0.0,
            MaxDepth: 1.0,
        };
        unsafe {
            ctx.PSSetShaderResources(0, Some(&[None, None]));
            ctx.ClearRenderTargetView(main_rtv, &clear);
            if let Some(ref fm) = self.face_mask {
                ctx.ClearRenderTargetView(&fm.rtv, &clear);
            }
            if let Some(ref mm) = self.mouth_mask {
                ctx.ClearRenderTargetView(&mm.rtv, &clear);
            }
            ctx.IASetInputLayout(&self.input_layout);
            ctx.IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
            ctx.VSSetShader(&self.vs, None);
            ctx.PSSetShader(&self.ps, None);
            ctx.PSSetSamplers(0, Some(&[Some(self.sampler_linear.clone())]));
            ctx.PSSetConstantBuffers(0, Some(&[Some(self.cb_ps.clone())]));
            ctx.OMSetBlendState(&self.blend_premul, None, 0xFFFF_FFFF);
            ctx.RSSetState(&self.rast_nocull);
            ctx.RSSetViewports(Some(&[vp]));
            ctx.OMSetRenderTargets(Some(&[Some(main_rtv.clone())]), None);
        }
    }

    pub fn clear_mouth_mask(&self, ctx: &ID3D11DeviceContext) {
        if let Some(ref mm) = self.mouth_mask {
            unsafe {
                ctx.PSSetShaderResources(1, Some(&[Some(self.dummy_white_srv.clone())]));
                ctx.ClearRenderTargetView(&mm.rtv, &[0.0, 0.0, 0.0, 0.0]);
            }
        }
    }

    /// Upload current `self.verts` and `self.indices` once, then issue a GPU draw call.
    #[allow(clippy::too_many_arguments)]
    pub fn upload_and_draw(
        &mut self,
        device: &ID3D11Device,
        ctx: &ID3D11DeviceContext,
        main_rtv: &ID3D11RenderTargetView,
        sprite_srv: &ID3D11ShaderResourceView,
        target: MaskTarget,
        mask: MaskSource,
        opacity: f32,
    ) {
        if self.verts.is_empty() || self.indices.is_empty() || opacity <= 0.004 {
            return;
        }
        if self.verts.len() > self.vb_cap {
            let new_cap = (self.verts.len() * 2).max(1024);
            if let Ok(buf) = create_dynamic_buf(
                device,
                (new_cap * std::mem::size_of::<MeshVert>()) as u32,
                D3D11_BIND_VERTEX_BUFFER.0 as u32,
            ) {
                self.vb = buf;
                self.vb_cap = new_cap;
            } else {
                return;
            }
        }
        if self.indices.len() > self.ib_cap {
            let new_cap = (self.indices.len() * 2).max(6144);
            if let Ok(buf) = create_dynamic_buf(
                device,
                (new_cap * std::mem::size_of::<u16>()) as u32,
                D3D11_BIND_INDEX_BUFFER.0 as u32,
            ) {
                self.ib = buf;
                self.ib_cap = new_cap;
            } else {
                return;
            }
        }

        unsafe {
            let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
            if ctx.Map(&self.vb, 0, D3D11_MAP_WRITE_DISCARD, 0, Some(&mut mapped)).is_ok() {
                std::ptr::copy_nonoverlapping(
                    self.verts.as_ptr(),
                    mapped.pData as *mut MeshVert,
                    self.verts.len(),
                );
                ctx.Unmap(&self.vb, 0);
            }
            if ctx.Map(&self.ib, 0, D3D11_MAP_WRITE_DISCARD, 0, Some(&mut mapped)).is_ok() {
                std::ptr::copy_nonoverlapping(
                    self.indices.as_ptr(),
                    mapped.pData as *mut u16,
                    self.indices.len(),
                );
                ctx.Unmap(&self.ib, 0);
            }
            let stride = std::mem::size_of::<MeshVert>() as u32;
            let offset = 0u32;
            ctx.IASetVertexBuffers(0, 1, Some(&Some(self.vb.clone())), Some(&stride), Some(&offset));
            ctx.IASetIndexBuffer(&self.ib, DXGI_FORMAT_R16_UINT, 0);
        }

        self.draw_bound(ctx, main_rtv, sprite_srv, target, mask, opacity);
    }

    /// Re-draw the already-uploaded vertex/index buffer to another target (e.g. `head_base` -> `FaceMask`)
    /// with zero extra CPU->GPU buffer copy!
    pub fn draw_bound(
        &self,
        ctx: &ID3D11DeviceContext,
        main_rtv: &ID3D11RenderTargetView,
        sprite_srv: &ID3D11ShaderResourceView,
        target: MaskTarget,
        mask: MaskSource,
        opacity: f32,
    ) {
        if self.indices.is_empty() || opacity <= 0.004 {
            return;
        }
        let target_rtv = match target {
            MaskTarget::Main => main_rtv,
            MaskTarget::FaceMask => match self.face_mask.as_ref() {
                Some(fm) => &fm.rtv,
                None => return,
            },
            MaskTarget::MouthMask => match self.mouth_mask.as_ref() {
                Some(mm) => &mm.rtv,
                None => return,
            },
        };

        let (mask_srv, use_mask) = match mask {
            MaskSource::None => (&self.dummy_white_srv, 0.0f32),
            MaskSource::FaceMask if target != MaskTarget::FaceMask => match self.face_mask.as_ref() {
                Some(fm) => (&fm.srv, 1.0f32),
                None => (&self.dummy_white_srv, 0.0f32),
            },
            MaskSource::MouthMask if target != MaskTarget::MouthMask => match self.mouth_mask.as_ref() {
                Some(mm) => (&mm.srv, 1.0f32),
                None => (&self.dummy_white_srv, 0.0f32),
            },
            _ => (&self.dummy_white_srv, 0.0f32),
        };

        let params = PsParams {
            inv_rt_w: 1.0 / self.rt_w as f32,
            inv_rt_h: 1.0 / self.rt_h as f32,
            opacity,
            use_mask,
        };

        unsafe {
            // Unbind SRV slot 1 first to avoid any RTV/SRV simultaneous-binding hazard
            ctx.PSSetShaderResources(1, Some(&[None]));
            ctx.OMSetRenderTargets(Some(&[Some(target_rtv.clone())]), None);
            ctx.PSSetShaderResources(0, Some(&[Some(sprite_srv.clone()), Some(mask_srv.clone())]));

            let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
            if ctx.Map(&self.cb_ps, 0, D3D11_MAP_WRITE_DISCARD, 0, Some(&mut mapped)).is_ok() {
                *(mapped.pData as *mut PsParams) = params;
                ctx.Unmap(&self.cb_ps, 0);
            }
            ctx.DrawIndexed(self.indices.len() as u32, 0, 0);
        }
    }

    pub fn end_pass(&self, ctx: &ID3D11DeviceContext) {
        unsafe {
            ctx.PSSetShaderResources(0, Some(&[None, None]));
            ctx.OMSetRenderTargets(None, None);
        }
    }
}

/// Create an immutable premultiplied BGRA8 D3D11 ShaderResourceView for a character sprite.
pub fn create_bgra_srv(
    device: &ID3D11Device,
    width: u32,
    height: u32,
    bgra: &[u8],
) -> windows::core::Result<ID3D11ShaderResourceView> {
    unsafe {
        let desc = D3D11_TEXTURE2D_DESC {
            Width: width.max(1),
            Height: height.max(1),
            MipLevels: 1,
            ArraySize: 1,
            Format: DXGI_FORMAT_B8G8R8A8_UNORM,
            SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
            Usage: D3D11_USAGE_IMMUTABLE,
            BindFlags: D3D11_BIND_SHADER_RESOURCE.0 as u32,
            ..Default::default()
        };
        let init = D3D11_SUBRESOURCE_DATA {
            pSysMem: bgra.as_ptr() as _,
            SysMemPitch: width.max(1) * 4,
            SysMemSlicePitch: 0,
        };
        let mut tex_opt = None;
        device.CreateTexture2D(&desc, Some(&init), Some(&mut tex_opt))?;
        let tex = tex_opt.unwrap();
        let mut srv_opt = None;
        device.CreateShaderResourceView(&tex, None, Some(&mut srv_opt))?;
        Ok(srv_opt.unwrap())
    }
}

/// Create or update a tiny dynamic BGRA8 texture for the animated Jelly Eye.
pub fn update_dynamic_bgra_tex(
    device: &ID3D11Device,
    ctx: &ID3D11DeviceContext,
    slot: &mut Option<(ID3D11Texture2D, ID3D11ShaderResourceView, u32, u32)>,
    width: u32,
    height: u32,
    bgra: &[u8],
) -> bool {
    let pitch = width * 4;
    if slot.as_ref().map(|(_, _, w, h)| (*w, *h)) != Some((width, height)) {
        unsafe {
            let desc = D3D11_TEXTURE2D_DESC {
                Width: width.max(1),
                Height: height.max(1),
                MipLevels: 1,
                ArraySize: 1,
                Format: DXGI_FORMAT_B8G8R8A8_UNORM,
                SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
                Usage: D3D11_USAGE_DYNAMIC,
                BindFlags: D3D11_BIND_SHADER_RESOURCE.0 as u32,
                CPUAccessFlags: D3D11_CPU_ACCESS_WRITE.0 as u32,
                ..Default::default()
            };
            let init = D3D11_SUBRESOURCE_DATA {
                pSysMem: bgra.as_ptr() as _,
                SysMemPitch: pitch,
                SysMemSlicePitch: 0,
            };
            let mut tex_opt = None;
            if device.CreateTexture2D(&desc, Some(&init), Some(&mut tex_opt)).is_err() {
                return false;
            }
            let tex = tex_opt.unwrap();
            let mut srv_opt = None;
            if device.CreateShaderResourceView(&tex, None, Some(&mut srv_opt)).is_err() {
                return false;
            }
            *slot = Some((tex, srv_opt.unwrap(), width, height));
            return true;
        }
    }
    if let Some((ref tex, _, _, _)) = slot {
        unsafe {
            let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
            if ctx.Map(tex, 0, D3D11_MAP_WRITE_DISCARD, 0, Some(&mut mapped)).is_ok() {
                let dst_pitch = mapped.RowPitch as usize;
                let src_pitch = pitch as usize;
                let dst_ptr = mapped.pData as *mut u8;
                if dst_pitch == src_pitch {
                    std::ptr::copy_nonoverlapping(bgra.as_ptr(), dst_ptr, bgra.len());
                } else {
                    for row in 0..height as usize {
                        std::ptr::copy_nonoverlapping(
                            bgra.as_ptr().add(row * src_pitch),
                            dst_ptr.add(row * dst_pitch),
                            src_pitch,
                        );
                    }
                }
                ctx.Unmap(tex, 0);
                return true;
            }
        }
    }
    false
}

fn compile_shader(src: &str, entry: PCSTR, target: PCSTR) -> windows::core::Result<ID3DBlob> {
    unsafe {
        let mut code_opt = None;
        let mut err_opt = None;
        let res = D3DCompile(
            src.as_ptr() as _,
            src.len(),
            None,
            None,
            None,
            entry,
            target,
            0,
            0,
            &mut code_opt,
            Some(&mut err_opt),
        );
        if let Err(e) = res {
            if let Some(err) = err_opt {
                let msg = std::slice::from_raw_parts(
                    err.GetBufferPointer() as *const u8,
                    err.GetBufferSize(),
                );
                eprintln!("HLSL compile error: {}", String::from_utf8_lossy(msg));
            }
            return Err(e);
        }
        Ok(code_opt.unwrap())
    }
}

fn create_dynamic_buf(device: &ID3D11Device, byte_width: u32, bind_flags: u32) -> windows::core::Result<ID3D11Buffer> {
    unsafe {
        let desc = D3D11_BUFFER_DESC {
            ByteWidth: byte_width.max(16),
            Usage: D3D11_USAGE_DYNAMIC,
            BindFlags: bind_flags,
            CPUAccessFlags: D3D11_CPU_ACCESS_WRITE.0 as u32,
            ..Default::default()
        };
        let mut buf_opt = None;
        device.CreateBuffer(&desc, None, Some(&mut buf_opt))?;
        Ok(buf_opt.unwrap())
    }
}

fn create_mask_surface(device: &ID3D11Device, width: u32, height: u32) -> windows::core::Result<MaskSurface> {
    unsafe {
        let desc = D3D11_TEXTURE2D_DESC {
            Width: width.max(1),
            Height: height.max(1),
            MipLevels: 1,
            ArraySize: 1,
            Format: DXGI_FORMAT_B8G8R8A8_UNORM,
            SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
            Usage: D3D11_USAGE_DEFAULT,
            BindFlags: (D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE).0 as u32,
            ..Default::default()
        };
        let mut tex_opt = None;
        device.CreateTexture2D(&desc, None, Some(&mut tex_opt))?;
        let tex = tex_opt.unwrap();
        let mut rtv_opt = None;
        device.CreateRenderTargetView(&tex, None, Some(&mut rtv_opt))?;
        let mut srv_opt = None;
        device.CreateShaderResourceView(&tex, None, Some(&mut srv_opt))?;
        Ok(MaskSurface {
            _tex: tex,
            rtv: rtv_opt.unwrap(),
            srv: srv_opt.unwrap(),
        })
    }
}
