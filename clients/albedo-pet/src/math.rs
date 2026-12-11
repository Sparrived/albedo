#[cfg(target_os = "windows")]
use windows::Foundation::Numerics::Matrix3x2;

#[inline]
pub fn smoothstep(edge0: f32, edge1: f32, x: f32) -> f32 {
    let t = ((x - edge0) / (edge1 - edge0).max(1e-5)).clamp(0.0, 1.0);
    t * t * (3.0 - 2.0 * t)
}

/// 2D row-vector affine matrix matching Direct2D Matrix3x2 (p' = [x y 1] * M).
#[derive(Debug, Clone, Copy)]
pub struct Mat2D {
    pub m11: f32,
    pub m12: f32,
    pub m21: f32,
    pub m22: f32,
    pub m31: f32,
    pub m32: f32,
}

impl Mat2D {
    pub fn identity() -> Self {
        Self { m11: 1.0, m12: 0.0, m21: 0.0, m22: 1.0, m31: 0.0, m32: 0.0 }
    }

    #[inline]
    pub fn pre_mul(self, lhs: Self) -> Self {
        Self {
            m11: lhs.m11 * self.m11 + lhs.m12 * self.m21,
            m12: lhs.m11 * self.m12 + lhs.m12 * self.m22,
            m21: lhs.m21 * self.m11 + lhs.m22 * self.m21,
            m22: lhs.m21 * self.m12 + lhs.m22 * self.m22,
            m31: lhs.m31 * self.m11 + lhs.m32 * self.m21 + self.m31,
            m32: lhs.m31 * self.m12 + lhs.m32 * self.m22 + self.m32,
        }
    }

    #[inline]
    pub fn pre_translate(self, tx: f32, ty: f32) -> Self {
        self.pre_mul(Self { m11: 1.0, m12: 0.0, m21: 0.0, m22: 1.0, m31: tx, m32: ty })
    }

    #[inline]
    pub fn pre_rotate(self, rad: f32) -> Self {
        let (s, c) = rad.sin_cos();
        self.pre_mul(Self { m11: c, m12: s, m21: -s, m22: c, m31: 0.0, m32: 0.0 })
    }

    #[inline]
    pub fn pre_scale(self, sx: f32, sy: f32) -> Self {
        self.pre_mul(Self { m11: sx, m12: 0.0, m21: 0.0, m22: sy, m31: 0.0, m32: 0.0 })
    }

    #[inline]
    pub fn pre_skew_x(self, kx: f32) -> Self {
        self.pre_mul(Self { m11: 1.0, m12: 0.0, m21: kx, m22: 1.0, m31: 0.0, m32: 0.0 })
    }

    #[cfg(target_os = "windows")]
    #[inline]
    pub fn to_d2d(self) -> Matrix3x2 {
        Matrix3x2 {
            M11: self.m11,
            M12: self.m12,
            M21: self.m21,
            M22: self.m22,
            M31: self.m31,
            M32: self.m32,
        }
    }
}

/// Damped second-order harmonic spring for silky Live2D physics.
#[derive(Debug, Clone, Copy)]
pub struct Spring {
    pub k: f32,
    pub d: f32,
    pub x: f32,
    pub v: f32,
    pub target: f32,
}

impl Spring {
    pub fn new(stiffness: f32, damping: f32, initial: f32) -> Self {
        Self { k: stiffness, d: damping, x: initial, v: 0.0, target: initial }
    }

    pub fn impulse(&mut self, dv: f32) {
        self.v += dv;
    }

    pub fn step(&mut self, dt: f32) -> f32 {
        let force = (self.target - self.x) * self.k - self.v * self.d;
        self.v += force * dt;
        self.x += self.v * dt;
        self.x
    }
}

#[derive(Debug, Clone, Copy)]
pub struct ViewTransform {
    pub origin_x: f32,
    pub origin_y: f32,
    pub scale: f32,
    pub w: f32,
    pub h: f32,
    pub focus_y: f32,
}

impl ViewTransform {
    pub fn client_to_char(&self, client_x: f32, client_y: f32) -> (f32, f32) {
        (
            (client_x - self.origin_x) / self.scale.max(1e-5) + self.w * 0.5,
            (client_y - self.origin_y) / self.scale.max(1e-5) + self.h * self.focus_y,
        )
    }

    pub fn char_to_client(&self, char_x: f32, char_y: f32) -> (f32, f32) {
        (
            (char_x - self.w * 0.5) * self.scale + self.origin_x,
            (char_y - self.h * self.focus_y) * self.scale + self.origin_y,
        )
    }
}
