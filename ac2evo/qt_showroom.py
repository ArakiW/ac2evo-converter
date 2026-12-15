"""Pure Native OpenGL 3.3 Core PBR Automotive Showroom Widget (PySide6 QOpenGLWidget + PyOpenGL).

Zero browser / zero WebView2 / zero HTTP server — renders directly on GPU via OpenGL 3.3 Core
using zero-copy geometry extracted from AC EVO `.kspkg` mods or local AC1 `.kn5` cars.
"""
from __future__ import annotations

import ctypes
import io
import math
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from OpenGL import GL
from PIL import Image
from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from .sdk_bridge import AceEnvironment
from .showroom import ShowroomScene, _gpu_tex_to_pil_rgba, decode_showroom_texture_gpu

# ---------------------------------------------------------------------------
# OpenGL 3.3 Core Shaders (GGX PBR + Clearcoat + Studio Softbox + Fresnel Glass)
# ---------------------------------------------------------------------------

_VS_CAR = """#version 330 core
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNormal;
layout(location = 2) in vec2 aUv;

uniform mat4 uModel;
uniform mat3 uNormalMat;
uniform mat4 uViewProj;

out vec3 vWorldPos;
out vec3 vNormal;
out vec2 vUv;

void main() {
    vec4 wp = uModel * vec4(aPos, 1.0);
    vWorldPos = wp.xyz;
    vNormal = normalize(uNormalMat * aNormal);
    vUv = aUv;
    gl_Position = uViewProj * wp;
}
"""

_FS_CAR = """#version 330 core
in vec3 vWorldPos;
in vec3 vNormal;
in vec2 vUv;

uniform vec3 uCamPos;
uniform vec4 uColor;
uniform float uRoughness;
uniform float uMetalness;
uniform float uClearcoat;
uniform vec2 uUvScale;
uniform int uAlphaMode;
uniform int uHasTex;
uniform sampler2D uTex;
uniform float uLightsOn;
uniform vec3 uLightColor;
uniform float uLightRole;
uniform int uEnvMode;
uniform float uHighlight;

out vec4 fragColor;

const float PI = 3.14159265359;

vec3 srgbToLin(vec3 c) { return pow(max(c, vec3(0.0)), vec3(2.2)); }

vec3 sampleStudioEnv(vec3 R, float rough) {
    float y = clamp(R.y, -1.0, 1.0);
    vec3 skyTop, skyHor, floorCol, stripCol;
    if (uEnvMode == 1) {
        skyTop = vec3(0.14, 0.16, 0.19);
        skyHor = vec3(0.24, 0.21, 0.18);
        floorCol = vec3(0.06, 0.065, 0.075);
        stripCol = vec3(2.4, 2.05, 1.55);
    } else if (uEnvMode == 2) {
        skyTop = vec3(0.28, 0.42, 0.62);
        skyHor = vec3(0.68, 0.74, 0.80);
        floorCol = vec3(0.11, 0.12, 0.13);
        stripCol = vec3(2.6, 2.55, 2.45);
    } else {
        skyTop = vec3(0.13, 0.16, 0.20);
        skyHor = vec3(0.25, 0.28, 0.33);
        floorCol = vec3(0.055, 0.062, 0.074);
        stripCol = vec3(2.55, 2.62, 2.75);
    }

    vec3 env = y >= 0.0
        ? mix(skyHor, skyTop, pow(y, 0.55))
        : mix(skyHor * 0.42, floorCol, pow(-y, 0.42));

    float sharpness = mix(22.0, 2.2, rough * rough);
    float strip1 = exp(-pow((R.y - 0.82) * 3.6, 2.0) * sharpness * 0.14)
                 * exp(-pow((abs(R.x) - 0.30) * 3.4, 2.0) * sharpness * 0.16);
    float strip2 = exp(-pow((R.y - 0.42) * 4.5, 2.0) * sharpness * 0.14)
                 * smoothstep(-0.3, 0.85, R.z);
    float rimRib = exp(-pow((R.y - 0.14) * 7.5, 2.0) * sharpness * 0.12)
                 * smoothstep(0.1, 0.9, abs(R.x));

    env += stripCol * (strip1 * 1.15 + strip2 * 0.52) + vec3(0.85, 0.92, 1.0) * rimRib * 0.32;
    return env;
}

float distGGX(float NdotH, float rough) {
    float a = max(0.04, rough * rough);
    float a2 = a * a;
    float d = NdotH * NdotH * (a2 - 1.0) + 1.0;
    return a2 / max(PI * d * d, 0.0001);
}

float geomSmith(float NdotV, float NdotL, float rough) {
    float r = rough + 1.0;
    float k = (r * r) / 8.0;
    float gv = NdotV / (NdotV * (1.0 - k) + k);
    float gl = NdotL / (NdotL * (1.0 - k) + k);
    return gv * gl;
}

vec3 fresnelSchlick(float cosT, vec3 F0) {
    return F0 + (1.0 - F0) * pow(clamp(1.0 - cosT, 0.0, 1.0), 5.0);
}

vec3 evalLight(vec3 L, vec3 lCol, vec3 N, vec3 V, vec3 albedo, float rough, float metal, vec3 F0) {
    vec3 H = normalize(V + L);
    float NdotL = max(dot(N, L), 0.0);
    if (NdotL <= 0.0) return vec3(0.0);
    float NdotV = max(dot(N, V), 0.001);
    float NdotH = max(dot(N, H), 0.0);
    float HdotV = max(dot(H, V), 0.0);

    float D = distGGX(NdotH, rough);
    float G = geomSmith(NdotV, NdotL, rough);
    vec3 F = fresnelSchlick(HdotV, F0);
    vec3 spec = (D * G * F) / max(4.0 * NdotV * NdotL, 0.001);
    vec3 kD = (vec3(1.0) - F) * (1.0 - metal);
    vec3 outCol = (kD * albedo / PI + spec) * lCol * NdotL;

    if (uClearcoat > 0.02) {
        float Dc = distGGX(NdotH, 0.065);
        float Fc = 0.04 + 0.96 * pow(1.0 - HdotV, 5.0);
        outCol += vec3(Dc * Fc * 0.25 * uClearcoat) * lCol * NdotL;
    }
    return outCol;
}

vec3 acesToneMap(vec3 x) {
    return clamp((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14), 0.0, 1.0);
}

void main() {
    vec3 N = normalize(vNormal);
    if (!gl_FrontFacing) N = -N;
    vec3 V = normalize(uCamPos - vWorldPos);

    vec4 tex = vec4(1.0);
    if (uHasTex == 1) {
        tex = texture(uTex, vUv * uUvScale);
        tex.rgb = srgbToLin(tex.rgb);
    }

    float alpha = uColor.a * tex.a;
    if (uAlphaMode == 1 && alpha < 0.36) discard;

    vec3 albedo = srgbToLin(uColor.rgb) * tex.rgb;
    float rough = clamp(uRoughness, 0.04, 0.98);
    float metal = clamp(uMetalness, 0.0, 1.0);
    vec3 F0 = mix(vec3(0.04), albedo, metal);

    vec3 kCol = (uEnvMode == 1) ? vec3(2.35, 2.05, 1.65) : (uEnvMode == 2 ? vec3(2.85, 2.78, 2.62) : vec3(2.45, 2.50, 2.60));
    vec3 fCol = (uEnvMode == 1) ? vec3(0.85, 0.96, 1.15) : (uEnvMode == 2 ? vec3(1.05, 1.22, 1.45) : vec3(0.95, 1.05, 1.22));
    vec3 rCol = (uEnvMode == 1) ? vec3(1.55, 1.15, 0.65) : vec3(1.25, 1.35, 1.50);

    vec3 Lo = vec3(0.0);
    Lo += evalLight(normalize(vec3(0.42, 0.84, 0.55)), kCol, N, V, albedo, rough, metal, F0);
    Lo += evalLight(normalize(vec3(-0.75, 0.45, 0.35)), fCol, N, V, albedo, rough, metal, F0);
    Lo += evalLight(normalize(vec3(-0.28, 0.52, -0.82)), rCol, N, V, albedo, rough, metal, F0);

    vec3 R = reflect(-V, N);
    float NdotV = max(dot(N, V), 0.001);
    vec3 Fenv = F0 + (max(vec3(1.0 - rough), F0) - F0) * pow(1.0 - NdotV, 5.0);
    vec3 envSpec = sampleStudioEnv(R, rough);
    vec3 envDiff = sampleStudioEnv(N, 0.95) * 0.42;

    float ao = clamp(0.45 + 0.55 * smoothstep(-0.05, 0.72, vWorldPos.y), 0.35, 1.0);
    vec3 ambient = ((1.0 - Fenv) * (1.0 - metal) * albedo * envDiff + Fenv * envSpec * (1.0 - rough * 0.45)) * ao;

    if (uClearcoat > 0.02) {
        float Fc = 0.04 + 0.96 * pow(1.0 - NdotV, 5.0);
        ambient += sampleStudioEnv(R, 0.05) * Fc * uClearcoat * 0.55;
    }

    vec3 col = ambient + Lo;

    if (uLightsOn > 0.5 && uLightRole > 0.5) {
        float boost = (uLightRole > 2.5) ? 3.4 : 2.9;
        col += srgbToLin(uLightColor) * boost;
    }

    if (uHighlight > 0.5) {
        float rim = pow(1.0 - NdotV, 2.2);
        col += vec3(0.96, 0.65, 0.14) * (0.28 + 0.65 * rim);
    }

    if (uAlphaMode == 2) {
        // Physically balanced crystal-clear automotive cabin glass: low straight-on tint so cockpit interior
        // stays crisp & readable, with realistic Fresnel studio softbox reflection at grazing angles.
        float fr = 0.03 + 0.97 * pow(1.0 - NdotV, 4.4);
        vec3 glassRefl = sampleStudioEnv(R, 0.05) * fr * 0.56;
        col = albedo * 0.22 + glassRefl + Lo * 0.14;
        alpha = clamp(uColor.a * tex.a + fr * 0.28, 0.05, 0.68);
    } else if (uAlphaMode == 3) {
        // Textured / colored light lens covers, fluted headlight glass & transparent decals:
        // preserve full PBR color/specular + realistic clearcoat Fresnel reflection without milky zero-alpha fog!
        float baseA = uColor.a * tex.a;
        if (baseA < 0.015 && uClearcoat < 0.25) discard;
        float fr = 0.04 + 0.96 * pow(1.0 - NdotV, 4.2);
        vec3 lensRefl = sampleStudioEnv(R, 0.06) * fr * (0.48 * max(uClearcoat, 0.35));
        col = col + lensRefl;
        alpha = clamp(baseA + fr * 0.24 * max(uClearcoat, 0.0), 0.02, 0.94);
    }

    col = acesToneMap(col);
    col = pow(col, vec3(1.0 / 2.2));
    fragColor = vec4(col, (uAlphaMode == 2 || uAlphaMode == 3) ? alpha : 1.0);
}
"""

_VS_WIRE = """#version 330 core
layout(location = 0) in vec3 aPos;
uniform mat4 uModel;
uniform mat4 uViewProj;
void main() {
    gl_Position = uViewProj * uModel * vec4(aPos, 1.0);
    gl_Position.z -= 0.00035 * gl_Position.w;
}
"""

_FS_WIRE = """#version 330 core
uniform vec4 uWireColor;
out vec4 fragColor;
void main() { fragColor = uWireColor; }
"""

_VS_FLOOR = """#version 330 core
layout(location = 0) in vec2 aXZ;
uniform float uFloorY;
uniform mat4 uViewProj;
out vec2 vXZ;
void main() {
    vXZ = aXZ;
    gl_Position = uViewProj * vec4(aXZ.x, uFloorY, aXZ.y, 1.0);
}
"""

_FS_FLOOR = """#version 330 core
in vec2 vXZ;
uniform vec2 uCarHalf;
uniform vec2 uCarCenter;
uniform float uLightsOn;
uniform int uEnvMode;
out vec4 fragColor;

void main() {
    vec2 p = vXZ - uCarCenter;
    float r = length(p);
    float fade = 1.0 - smoothstep(4.2, 10.5, r);
    if (fade <= 0.002) discard;

    vec3 baseFloor = (uEnvMode == 2) ? vec3(0.125, 0.140, 0.160) : vec3(0.088, 0.100, 0.118);

    float ringDist = abs(fract(r + 0.5) - 0.5);
    float ringLine = 1.0 - smoothstep(0.006, 0.018, ringDist);
    float majorRing = (abs(r - 3.0) < 0.025) ? 1.0 : 0.0;

    vec2 g = abs(fract(p * 2.0 + 0.5) - 0.5) / 2.0;
    float gridLine = 1.0 - smoothstep(0.003, 0.011, min(g.x, g.y));

    float noseAxis = (p.y > uCarHalf.y + 0.18 && p.y < uCarHalf.y + 1.35)
        ? (1.0 - smoothstep(0.008, 0.022, abs(p.x)))
        : 0.0;

    vec3 col = baseFloor;
    col = mix(col, vec3(0.165, 0.195, 0.238), gridLine * 0.35);
    col = mix(col, vec3(0.24, 0.29, 0.36), ringLine * 0.65);
    col = mix(col, vec3(0.96, 0.65, 0.14), (majorRing * 0.42 + noseAxis * 0.85));

    vec2 dBox = max(abs(p) - (uCarHalf * 0.92), vec2(0.0));
    float boxDist = length(dBox);
    float shadow = 1.0 - smoothstep(0.0, 0.68, boxDist);
    col *= (1.0 - shadow * 0.82);

    if (uLightsOn > 0.5) {
        vec2 fp = vec2(p.x, p.y - (uCarHalf.y + 1.55));
        float frontPool = exp(-(fp.x * fp.x * 0.72 + fp.y * fp.y * 0.22)) * smoothstep(uCarHalf.y - 0.1, uCarHalf.y + 0.6, p.y);
        vec2 rp = vec2(p.x, p.y + (uCarHalf.y + 0.72));
        float rearPool = exp(-(rp.x * rp.x * 1.15 + rp.y * rp.y * 0.85)) * smoothstep(-(uCarHalf.y - 0.1), -(uCarHalf.y + 0.35), p.y);
        col += vec3(0.32, 0.30, 0.24) * frontPool * 0.75 + vec3(0.36, 0.03, 0.02) * rearPool * 0.68;
    }

    vec3 bg = (uEnvMode == 2) ? vec3(0.115, 0.132, 0.155) : vec3(0.074, 0.086, 0.102);
    col = mix(bg, col, fade);
    fragColor = vec4(col, 1.0);
}
"""


# ---------------------------------------------------------------------------
# Column-major Float32 Matrix Helpers (matches OpenGL GL_FALSE convention)
# ---------------------------------------------------------------------------

def _mat4_identity() -> np.ndarray:
    return np.eye(4, dtype=np.float32)


def _mat4_perspective(fov_rad: float, aspect: float, near: float, far: float) -> np.ndarray:
    f = 1.0 / math.tan(fov_rad * 0.5)
    nf = 1.0 / (near - far)
    # Row-major array transposed when passed with GL_TRUE, OR store directly column-major!
    # We use row-major math in NumPy and pass transpose=GL_TRUE to glUniformMatrix4fv for clarity.
    m = np.zeros((4, 4), dtype=np.float32)
    m[0, 0] = f / max(aspect, 1e-4)
    m[1, 1] = f
    m[2, 2] = (far + near) * nf
    m[2, 3] = 2.0 * far * near * nf
    m[3, 2] = -1.0
    return m


def _mat4_look_at(eye: np.ndarray, target: np.ndarray, up: np.ndarray) -> np.ndarray:
    z = eye - target
    z = z / max(float(np.linalg.norm(z)), 1e-6)
    x = np.cross(up, z)
    x = x / max(float(np.linalg.norm(x)), 1e-6)
    y = np.cross(z, x)
    m = np.eye(4, dtype=np.float32)
    m[0, 0:3] = x
    m[1, 0:3] = y
    m[2, 0:3] = z
    m[0, 3] = -float(np.dot(x, eye))
    m[1, 3] = -float(np.dot(y, eye))
    m[2, 3] = -float(np.dot(z, eye))
    return m


def _rot3_rodrigues(axis: Tuple[float, float, float], angle_rad: float) -> np.ndarray:
    if abs(angle_rad) < 1e-8:
        return np.eye(3, dtype=np.float64)
    u = np.asarray(axis, dtype=np.float64)
    n = float(np.linalg.norm(u))
    if n < 1e-8:
        return np.eye(3, dtype=np.float64)
    u = u / n
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    t = 1.0 - c
    ux, uy, uz = float(u[0]), float(u[1]), float(u[2])
    return np.array(
        [
            [t * ux * ux + c, t * ux * uy - s * uz, t * ux * uz + s * uy],
            [t * ux * uy + s * uz, t * uy * uy + c, t * uy * uz - s * ux],
            [t * ux * uz - s * uy, t * uy * uz + s * ux, t * uz * uz + c],
        ],
        dtype=np.float64,
    )


def _rot3_vec_to_vec(v0: np.ndarray, v1: np.ndarray) -> np.ndarray:
    a = np.asarray(v0, dtype=np.float64)
    na = float(np.linalg.norm(a))
    b = np.asarray(v1, dtype=np.float64)
    nb = float(np.linalg.norm(b))
    if na < 1e-8 or nb < 1e-8:
        return np.eye(3, dtype=np.float64)
    a = a / na
    b = b / nb
    dot = float(np.clip(np.dot(a, b), -1.0, 1.0))
    if dot > 0.999999:
        return np.eye(3, dtype=np.float64)
    ax = np.cross(a, b)
    if float(np.linalg.norm(ax)) < 1e-7:
        ref = np.array([0.0, 1.0, 0.0]) if abs(a[1]) < 0.9 else np.array([1.0, 0.0, 0.0])
        ax = np.cross(a, ref)
    return _rot3_rodrigues((float(ax[0]), float(ax[1]), float(ax[2])), math.acos(dot))


def _mat4_wheel(
    pivot: Tuple[float, float, float],
    steer_rad: float,
    spin_rad: float,
    steer_pivot: Optional[Tuple[float, float, float]] = None,
    steer_axis: Optional[Tuple[float, float, float]] = None,
) -> np.ndarray:
    cx, sx = math.cos(spin_rad), math.sin(spin_rad)
    sp = steer_pivot if steer_pivot is not None else pivot
    sa = steer_axis if steer_axis is not None else (0.0, 1.0, 0.0)
    # Row-major 3D kingpin kinematics: T(steer_pivot) @ R_rodrigues(steer_axis, steer) @ T(pivot - steer_pivot) @ Rx(spin)
    r_kp = _rot3_rodrigues(sa, steer_rad)
    r_sp = np.array([[1.0, 0.0, 0.0], [0.0, cx, -sx], [0.0, sx, cx]], dtype=np.float64)
    r_tot = r_kp @ r_sp
    off = np.array([pivot[0] - sp[0], pivot[1] - sp[1], pivot[2] - sp[2]], dtype=np.float64)
    t = np.asarray(sp, dtype=np.float64) + r_kp @ off
    m = np.eye(4, dtype=np.float32)
    m[:3, :3] = r_tot.astype(np.float32)
    m[:3, 3] = t.astype(np.float32)
    return m


def _mat4_susp_link(link: Dict[str, Any], steer_rad: float) -> np.ndarray:
    """Solve real-time 2-point suspension linkage kinematics (steering tie-rod/track-rod or pushrod/pull-rod).

    Keeps the outer balljoint 0.0 mm locked to the steering upright `p_out(theta)` and the inner
    end 0.0 mm anchored inside the chassis rack boot / rocker `p_in0`, using pure axial telescopic
    extension strictly along the rod axis (preserving exact cross-section diameter with zero distortion).
    Link mesh vertices are packed relative to `pivot = p_out`.
    """
    sp = np.asarray(link["steer_pivot"], dtype=np.float64)
    sa = tuple(link.get("steer_axis") or (0.0, 1.0, 0.0))
    p_out0 = np.asarray(link["p_out"], dtype=np.float64)
    p_in0 = np.asarray(link["p_in"], dtype=np.float64)

    r_kp = _rot3_rodrigues(sa, steer_rad)
    p_out = sp + r_kp @ (p_out0 - sp)
    v0 = p_out0 - p_in0
    l0 = float(np.linalg.norm(v0))
    if l0 < 1e-4:
        m = np.eye(4, dtype=np.float32)
        m[:3, 3] = p_out.astype(np.float32)
        return m

    v1 = p_out - p_in0
    l1 = float(np.linalg.norm(v1))
    if l1 < 1e-4:
        m = np.eye(4, dtype=np.float32)
        m[:3, 3] = p_out.astype(np.float32)
        return m
    r_link = _rot3_vec_to_vec(v0, v1)
    d1 = v1 / l1
    s_ax = max(0.80, min(1.22, l1 / l0))
    # Pure axial telescopic slide along d1 (outer = p_out(theta), inner = p_in0, cross-section = 1.0x rigid!)
    s_mat = np.eye(3, dtype=np.float64) + (s_ax - 1.0) * np.outer(d1, d1)
    m = np.eye(4, dtype=np.float32)
    m[:3, :3] = (s_mat @ r_link).astype(np.float32)
    m[:3, 3] = p_out.astype(np.float32)
    return m


def _compile_shader_program(vs_src: str, fs_src: str) -> int:
    vs = GL.glCreateShader(GL.GL_VERTEX_SHADER)
    GL.glShaderSource(vs, vs_src)
    GL.glCompileShader(vs)
    if not GL.glGetShaderiv(vs, GL.GL_COMPILE_STATUS):
        err = GL.glGetShaderInfoLog(vs).decode("utf-8", errors="replace")
        raise RuntimeError(f"OpenGL VS compile error: {err}")

    fs = GL.glCreateShader(GL.GL_FRAGMENT_SHADER)
    GL.glShaderSource(fs, fs_src)
    GL.glCompileShader(fs)
    if not GL.glGetShaderiv(fs, GL.GL_COMPILE_STATUS):
        err = GL.glGetShaderInfoLog(fs).decode("utf-8", errors="replace")
        raise RuntimeError(f"OpenGL FS compile error: {err}")

    prog = GL.glCreateProgram()
    GL.glAttachShader(prog, vs)
    GL.glAttachShader(prog, fs)
    GL.glLinkProgram(prog)
    if not GL.glGetProgramiv(prog, GL.GL_LINK_STATUS):
        err = GL.glGetProgramInfoLog(prog).decode("utf-8", errors="replace")
        raise RuntimeError(f"OpenGL program link error: {err}")
    GL.glDeleteShader(vs)
    GL.glDeleteShader(fs)
    return int(prog)


_GL_COMPRESSED_FORMATS: Dict[str, int] = {
    "BC1": 0x83F1,  # GL_COMPRESSED_RGBA_S3TC_DXT1_EXT
    "BC3": 0x83F3,  # GL_COMPRESSED_RGBA_S3TC_DXT5_EXT
    "BC4": 0x8DBB,  # GL_COMPRESSED_RED_RGTC1
    "BC5": 0x8DBD,  # GL_COMPRESSED_RG_RGTC2
    "BC7": 0x8E8C,  # GL_COMPRESSED_RGBA_BPTC_UNORM
}


def _mat4_popup(popup_anim: Dict[str, Any], t: float) -> np.ndarray:
    """Evaluate smooth interpolated pop-up headlight OpenGL model matrix (row-major col-vector)."""
    t_clamped = max(0.0, min(1.0, float(t)))
    if t_clamped <= 1e-4:
        return _mat4_identity()
    frames = popup_anim.get("frames") or []
    if not frames:
        return _mat4_identity()
    bind_inv = popup_anim["_bind_inv_np"]
    f_arr = popup_anim["_frames_np"]
    n = len(f_arr)
    if n == 1:
        f_mat = f_arr[0]
    else:
        pos_f = t_clamped * (n - 1)
        i0 = int(math.floor(pos_f))
        i1 = min(n - 1, i0 + 1)
        frac = pos_f - i0
        if i0 == i1 or frac <= 1e-4:
            f_mat = f_arr[i0]
        else:
            f_mat = (1.0 - frac) * f_arr[i0] + frac * f_arr[i1]
            # Orthonormalize interpolated 3x3 rotation so lid never shrinks mid-swing
            try:
                u, _, vt = np.linalg.svd(f_mat[:3, :3].astype(np.float64))
                r = u @ vt
                if float(np.linalg.det(r)) < 0.0:
                    u[:, -1] *= -1.0
                    r = u @ vt
                f_mat = f_mat.copy()
                f_mat[:3, :3] = r.astype(np.float32)
            except np.linalg.LinAlgError:
                pass
    # Row-vector skinning: p_world = p_bind @ (bind_inv @ f_mat); transpose for OpenGL column-vector uModel!
    m_row = bind_inv @ f_mat
    return np.ascontiguousarray(m_row.T, dtype=np.float32)


class _TextureDecodeWorker(QThread):
    """Decodes ShowroomScene textures off the UI thread (reuses open KsPkgReaders; zero PNG overhead!)."""

    texture_ready = Signal(int, int, int, int, str, bytes)  # (token, tex_idx, w, h, fmt_tag, raw_bytes)

    def __init__(self, token: int, scene: ShowroomScene, env: AceEnvironment, needed_indices: List[int]) -> None:
        super().__init__()
        self._token = token
        self._scene = scene
        self._env = env
        self._indices = needed_indices
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        kr_pool: Dict[str, Any] = {}
        for idx in self._indices:
            if self._cancelled:
                return
            gpu_tex = decode_showroom_texture_gpu(self._scene, idx, self._env, kr_pool=kr_pool, max_dim=1024)
            if not gpu_tex or self._cancelled:
                continue
            w, h, fmt_tag, raw = gpu_tex
            if not self._cancelled:
                self.texture_ready.emit(self._token, idx, w, h, fmt_tag, raw)


class CarShowroomGLWidget(QOpenGLWidget):
    """Hardware-accelerated OpenGL 3.3 Core PBR automotive turntable widget."""

    fps_updated = Signal(int)
    spin_changed = Signal(bool)

    _ROLE_MAP = {"": 0.0, "head": 1.0, "drl": 1.5, "blink": 2.0, "rear": 3.0, "brake": 4.0}

    def __init__(self, env: AceEnvironment, parent=None) -> None:
        super().__init__(parent)
        self._env = env
        self.setMinimumSize(420, 320)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

        self._gl_ready = False
        self._prog_car = 0
        self._prog_wire = 0
        self._prog_floor = 0
        self._loc_car: Dict[str, int] = {}
        self._loc_wire: Dict[str, int] = {}
        self._loc_floor: Dict[str, int] = {}
        self._floor_vao = 0
        self._floor_vbo = 0

        self._scene: Optional[ShowroomScene] = None
        self._pending_scene: Optional[ShowroomScene] = None
        self._gpu_meshes: List[Dict[str, Any]] = []
        self._gpu_textures: Dict[int, int] = {}
        self._load_token = 0
        self._tex_worker: Optional[_TextureDecodeWorker] = None

        # Camera spherical orbit state (smoothly damped)
        self._yaw = 0.62
        self._pitch = 0.22
        self._dist = 5.2
        self._target = np.array([0.0, 0.58, 0.0], dtype=np.float32)
        self._t_yaw = 0.62
        self._t_pitch = 0.22
        self._t_dist = 5.2
        self._t_target = np.array([0.0, 0.58, 0.0], dtype=np.float32)

        # Interactive engineering controls
        self.auto_spin = True
        self.wheel_spin = False
        self._wheel_spin_angle = 0.0
        self.steer_deg = 0.0
        self.lights_on = True
        self._popup_t = 1.0  # 0.0=closed, 1.0=open (smoothly tracks self.lights_on!)
        self.wireframe = False
        self.show_interior = True
        self.env_mode = 0  # 0=Dark Studio, 1=Pit-Wall Warm, 2=Daylight
        self.highlight_mat_idx = -1
        self._has_s3tc = False
        self._has_bptc = False

        self._dragging = False
        self._pan_mode = False
        self._last_pos = None

        self._last_t = time.perf_counter()
        self._fps_frames = 0
        self._fps_stamp = self._last_t

        self._timer = QTimer(self)
        self._timer.setInterval(16)  # ~60 FPS
        self._timer.timeout.connect(self._tick)

    def start_rendering(self) -> None:
        self._last_t = time.perf_counter()
        if not self._timer.isActive():
            self._timer.start()

    def stop_rendering(self) -> None:
        if self._timer.isActive():
            self._timer.stop()

    def _collect_uniforms(self, prog: int, names: List[str]) -> Dict[str, int]:
        return {n: int(GL.glGetUniformLocation(prog, n)) for n in names}

    def initializeGL(self) -> None:
        self._prog_car = _compile_shader_program(_VS_CAR, _FS_CAR)
        self._prog_wire = _compile_shader_program(_VS_WIRE, _FS_WIRE)
        self._prog_floor = _compile_shader_program(_VS_FLOOR, _FS_FLOOR)

        self._loc_car = self._collect_uniforms(
            self._prog_car,
            [
                "uModel", "uNormalMat", "uViewProj", "uCamPos", "uColor",
                "uRoughness", "uMetalness", "uClearcoat", "uUvScale", "uAlphaMode",
                "uHasTex", "uTex", "uLightsOn", "uLightColor", "uLightRole",
                "uEnvMode", "uHighlight",
            ],
        )
        # Detect GPU hardware BC1/BC3 (S3TC) and BC7 (BPTC) support once
        try:
            n_ext = int(GL.glGetIntegerv(GL.GL_NUM_EXTENSIONS))
            exts = {GL.glGetStringi(GL.GL_EXTENSIONS, i).decode("ascii", "ignore") for i in range(n_ext)}
            self._has_s3tc = ("GL_EXT_texture_compression_s3tc" in exts) or ("GL_ARB_texture_compression_s3tc" in exts)
            self._has_bptc = ("GL_ARB_texture_compression_bptc" in exts) or ("GL_EXT_texture_compression_bptc" in exts)
        except Exception:
            self._has_s3tc = True
            self._has_bptc = True
        self._loc_wire = self._collect_uniforms(self._prog_wire, ["uModel", "uViewProj", "uWireColor"])
        self._loc_floor = self._collect_uniforms(
            self._prog_floor, ["uFloorY", "uViewProj", "uCarHalf", "uCarCenter", "uLightsOn", "uEnvMode"]
        )

        # Turntable floor quad
        s = 14.0
        verts = np.array([-s, -s, s, -s, s, s, -s, -s, s, s, -s, s], dtype=np.float32)
        self._floor_vao = int(GL.glGenVertexArrays(1))
        self._floor_vbo = int(GL.glGenBuffers(1))
        GL.glBindVertexArray(self._floor_vao)
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, self._floor_vbo)
        GL.glBufferData(GL.GL_ARRAY_BUFFER, verts.nbytes, verts, GL.GL_STATIC_DRAW)
        GL.glEnableVertexAttribArray(0)
        GL.glVertexAttribPointer(0, 2, GL.GL_FLOAT, GL.GL_FALSE, 0, ctypes.c_void_p(0))
        GL.glBindVertexArray(0)

        self._gl_ready = True
        if self._pending_scene is not None:
            sc = self._pending_scene
            self._pending_scene = None
            self._upload_scene_to_gpu(sc)

    def _clear_gpu_scene(self) -> None:
        if not self._gl_ready:
            self._gpu_meshes.clear()
            self._gpu_textures.clear()
            return
        for m in self._gpu_meshes:
            try:
                GL.glDeleteVertexArrays(1, [m["vao"]])
                GL.glDeleteBuffers(2, [m["vbo"], m["ibo"]])
            except Exception:
                pass
        self._gpu_meshes.clear()
        if self._gpu_textures:
            try:
                GL.glDeleteTextures(list(self._gpu_textures.values()))
            except Exception:
                pass
            self._gpu_textures.clear()

    def load_scene(self, scene: ShowroomScene) -> None:
        """Upload a ShowroomScene to GPU and stream its textures on a background thread."""
        if self._tex_worker is not None:
            self._tex_worker.cancel()
            self._tex_worker.wait(200)
            self._tex_worker = None

        self._load_token += 1
        self._scene = scene
        self.highlight_mat_idx = -1
        self.set_camera_preset("hero", instant=True)

        if not self._gl_ready:
            self._pending_scene = scene
            return

        self.makeCurrent()
        self._upload_scene_to_gpu(scene)
        self.doneCurrent()
        self.start_rendering()
        self.update()

    def _upload_scene_to_gpu(self, scene: ShowroomScene) -> None:
        self._clear_gpu_scene()
        blob = scene.mesh_blob
        for md in scene.manifest["meshes"]:
            v_off = int(md["v_off"])
            v_cnt = int(md["v_count"])
            i_off = int(md["i_off"])
            i_cnt = int(md["i_count"])
            v_bytes = memoryview(blob)[v_off : v_off + v_cnt * 32]
            i_bytes = memoryview(blob)[i_off : i_off + i_cnt * 4]
            v_arr = np.frombuffer(v_bytes, dtype=np.float32)
            i_arr = np.frombuffer(i_bytes, dtype=np.uint32)

            vao = int(GL.glGenVertexArrays(1))
            vbo = int(GL.glGenBuffers(1))
            ibo = int(GL.glGenBuffers(1))
            GL.glBindVertexArray(vao)
            GL.glBindBuffer(GL.GL_ARRAY_BUFFER, vbo)
            GL.glBufferData(GL.GL_ARRAY_BUFFER, v_arr.nbytes, v_arr, GL.GL_STATIC_DRAW)
            GL.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, ibo)
            GL.glBufferData(GL.GL_ELEMENT_ARRAY_BUFFER, i_arr.nbytes, i_arr, GL.GL_STATIC_DRAW)

            # Stride = 8 * 4 = 32 bytes: pos(3), normal(3), uv(2)
            GL.glEnableVertexAttribArray(0)
            GL.glVertexAttribPointer(0, 3, GL.GL_FLOAT, GL.GL_FALSE, 32, ctypes.c_void_p(0))
            GL.glEnableVertexAttribArray(1)
            GL.glVertexAttribPointer(1, 3, GL.GL_FLOAT, GL.GL_FALSE, 32, ctypes.c_void_p(12))
            GL.glEnableVertexAttribArray(2)
            GL.glVertexAttribPointer(2, 2, GL.GL_FLOAT, GL.GL_FALSE, 32, ctypes.c_void_p(24))
            GL.glBindVertexArray(0)

            popup_anim = md.get("popup_anim")
            if popup_anim is not None:
                popup_anim = dict(popup_anim)
                popup_anim["_bind_inv_np"] = np.asarray(popup_anim["bind_inv"], dtype=np.float32).reshape(4, 4)
                popup_anim["_frames_np"] = np.asarray(popup_anim["frames"], dtype=np.float32).reshape(-1, 4, 4)

            self._gpu_meshes.append(
                {
                    "id": md["id"],
                    "part": md["part"],
                    "pivot": tuple(md["pivot"]),
                    "steer_pivot": tuple(md.get("steer_pivot") or md["pivot"]),
                    "steer_axis": tuple(md.get("steer_axis") or (0.0, 1.0, 0.0)),
                    "susp_link": md.get("susp_link"),
                    "vao": vao,
                    "vbo": vbo,
                    "ibo": ibo,
                    "batches": md["batches"],
                    "popup_anim": popup_anim,
                }
            )

        # Decode textures off the UI thread
        needed = sorted({m["tex_idx"] for m in scene.manifest["materials"] if m.get("tex_idx") is not None})
        if needed:
            worker = _TextureDecodeWorker(self._load_token, scene, self._env, needed)
            worker.texture_ready.connect(self._on_texture_decoded)
            self._tex_worker = worker
            worker.start()

    def _on_texture_decoded(self, token: int, tex_idx: int, w: int, h: int, fmt_tag: str, raw_bytes: bytes) -> None:
        if token != self._load_token or not self._gl_ready:
            return
        self.makeCurrent()
        tex = int(GL.glGenTextures(1))
        GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
        GL.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, 1)

        uploaded = False
        can_comp = (
            (fmt_tag in ("BC1", "BC3") and self._has_s3tc)
            or (fmt_tag in ("BC4", "BC5"))
            or (fmt_tag == "BC7" and self._has_bptc)
        )
        if fmt_tag in _GL_COMPRESSED_FORMATS and can_comp:
            try:
                GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_BASE_LEVEL, 0)
                GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAX_LEVEL, 0)
                GL.glCompressedTexImage2D(
                    GL.GL_TEXTURE_2D, 0, _GL_COMPRESSED_FORMATS[fmt_tag], w, h, 0, len(raw_bytes), raw_bytes
                )
                GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR)
                GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR)
                uploaded = True
            except Exception:
                uploaded = False

        if not uploaded:
            if fmt_tag == "BGRA":
                GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, w, h, 0, GL.GL_BGRA, GL.GL_UNSIGNED_BYTE, raw_bytes)
            elif fmt_tag == "RGBA":
                GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, w, h, 0, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, raw_bytes)
            else:
                im = _gpu_tex_to_pil_rgba(w, h, fmt_tag, raw_bytes)
                if im is not None:
                    rgba = im.tobytes("raw", "RGBA", 0, 1)
                    GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, im.width, im.height, 0, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, rgba)
                else:
                    GL.glDeleteTextures([tex])
                    GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
                    self.doneCurrent()
                    return
            GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR_MIPMAP_LINEAR)
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR)

        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S, GL.GL_REPEAT)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T, GL.GL_REPEAT)
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        self._gpu_textures[tex_idx] = tex
        self.doneCurrent()
        self.update()

    def load_all_textures_sync(self) -> None:
        """Blocking helper for headless/automated visual verification snapshots (fast shared-reader path)."""
        if self._scene is None or not self._gl_ready:
            return
        needed = sorted({m["tex_idx"] for m in self._scene.manifest["materials"] if m.get("tex_idx") is not None})
        kr_pool: Dict[str, Any] = {}
        for idx in needed:
            if idx in self._gpu_textures:
                continue
            gpu_tex = decode_showroom_texture_gpu(self._scene, idx, self._env, kr_pool=kr_pool, max_dim=1024)
            if not gpu_tex:
                continue
            w, h, fmt_tag, raw = gpu_tex
            self._on_texture_decoded(self._load_token, idx, w, h, fmt_tag, raw)

    def set_popup_instant(self, open_state: bool) -> None:
        self.lights_on = bool(open_state)
        self._popup_t = 1.0 if open_state else 0.0
        self.update()

    def set_camera_preset(self, preset: str, instant: bool = False) -> None:
        b = (
            self._scene.manifest["bounds"]
            if self._scene
            else {"center": [0, 0.6, 0], "radius": 2.35, "min": [-0.9, 0, -2.2], "max": [0.9, 1.25, 2.2]}
        )
        r = float(b["radius"])
        c = np.array([b["center"][0], max(0.45, b["center"][1] * 0.92), b["center"][2]], dtype=np.float32)

        yaw, pitch, dist = 0.62, 0.22, r * 2.18
        tgt = c.copy()
        if preset == "side":
            yaw, pitch, dist = math.pi * 0.5, 0.08, r * 2.25
        elif preset == "front":
            yaw, pitch, dist = 0.0, 0.10, r * 2.05
        elif preset == "rear":
            yaw, pitch, dist = math.pi, 0.14, r * 2.10
        elif preset == "top":
            yaw, pitch, dist = 0.01, 1.38, r * 2.45
        elif preset == "cockpit":
            yaw, pitch, dist = 0.22, 0.14, max(1.25, r * 0.62)
            tgt = np.array(
                [c[0] + 0.22, b["min"][1] + (b["max"][1] - b["min"][1]) * 0.68, c[2] - 0.08],
                dtype=np.float32,
            )

        self._t_yaw = yaw
        self._t_pitch = pitch
        self._t_dist = dist
        self._t_target = tgt
        if instant:
            self._yaw = yaw
            self._pitch = pitch
            self._dist = dist
            self._target = tgt.copy()
        self.update()

    def _tick(self) -> None:
        now = time.perf_counter()
        dt = min(0.05, max(0.001, now - self._last_t))
        self._last_t = now

        self._fps_frames += 1
        if now - self._fps_stamp >= 0.5:
            fps = int(round(self._fps_frames / max(now - self._fps_stamp, 1e-4)))
            self._fps_frames = 0
            self._fps_stamp = now
            self.fps_updated.emit(fps)

        if self.auto_spin:
            self._t_yaw += dt * 0.24
        if self.wheel_spin:
            self._wheel_spin_angle += dt * 5.6

        # Smooth pop-up headlight open/close swing (~0.42s) synced to lights_on
        target_popup = 1.0 if self.lights_on else 0.0
        if abs(self._popup_t - target_popup) > 1e-4:
            step = dt * 2.4
            if self._popup_t < target_popup:
                self._popup_t = min(1.0, self._popup_t + step)
            else:
                self._popup_t = max(0.0, self._popup_t - step)

        k = 1.0 - math.exp(-dt * 9.5)
        self._yaw += (self._t_yaw - self._yaw) * k
        self._pitch += (self._t_pitch - self._pitch) * k
        self._dist += (self._t_dist - self._dist) * k
        self._target += (self._t_target - self._target) * k
        self.update()

    def _model_for(self, gm: Dict[str, Any]) -> np.ndarray:
        part = gm["part"]
        if gm.get("susp_link") is not None:
            return _mat4_susp_link(gm["susp_link"], math.radians(self.steer_deg))
        if part.startswith("wheel_") or part.startswith("disc_"):
            is_front = part.endswith("_lf") or part.endswith("_rf")
            steer = math.radians(self.steer_deg) if is_front else 0.0
            sp = gm.get("steer_pivot") if is_front else None
            sa = gm.get("steer_axis") if is_front else None
            return _mat4_wheel(gm["pivot"], steer, self._wheel_spin_angle, steer_pivot=sp, steer_axis=sa)
        if part.startswith("caliper_"):
            is_front = part.endswith("_lf") or part.endswith("_rf")
            steer = math.radians(self.steer_deg) if is_front else 0.0
            sp = gm.get("steer_pivot") if is_front else None
            sa = gm.get("steer_axis") if is_front else None
            return _mat4_wheel(gm["pivot"], steer, 0.0, steer_pivot=sp, steer_axis=sa)
        if gm.get("popup_anim") is not None:
            # Smoothstep ease-in-out on _popup_t
            t = self._popup_t
            te = t * t * (3.0 - 2.0 * t)
            return _mat4_popup(gm["popup_anim"], te)
        return _mat4_identity()

    def paintGL(self) -> None:
        if not self._gl_ready:
            return
        dpr = self.devicePixelRatioF()
        w = max(2, int(round(self.width() * dpr)))
        h = max(2, int(round(self.height() * dpr)))
        GL.glViewport(0, 0, w, h)

        if self.env_mode == 2:
            GL.glClearColor(0.115, 0.132, 0.155, 1.0)
        else:
            GL.glClearColor(0.074, 0.086, 0.102, 1.0)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
        GL.glEnable(GL.GL_DEPTH_TEST)
        GL.glDepthFunc(GL.GL_LEQUAL)
        GL.glEnable(GL.GL_MULTISAMPLE)
        GL.glDisable(GL.GL_CULL_FACE)
        GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_FILL)

        cp = math.cos(self._pitch)
        sp = math.sin(self._pitch)
        eye = np.array(
            [
                self._target[0] + self._dist * cp * math.sin(self._yaw),
                self._target[1] + self._dist * sp,
                self._target[2] + self._dist * cp * math.cos(self._yaw),
            ],
            dtype=np.float32,
        )
        proj = _mat4_perspective(math.radians(38.0), w / max(1.0, float(h)), 0.06, 120.0)
        view = _mat4_look_at(eye, self._target, np.array([0.0, 1.0, 0.0], dtype=np.float32))
        view_proj = np.ascontiguousarray(proj @ view, dtype=np.float32)

        # 1. Pit-Wall Calibrated Turntable Floor
        b = (
            self._scene.manifest["bounds"]
            if self._scene
            else {"floor_y": 0.0, "min": [-0.9, 0.0, -2.2], "max": [0.9, 1.25, 2.2], "center": [0.0, 0.6, 0.0]}
        )
        GL.glUseProgram(self._prog_floor)
        GL.glUniform1f(self._loc_floor["uFloorY"], float(b["floor_y"]) - 0.004)
        GL.glUniformMatrix4fv(self._loc_floor["uViewProj"], 1, GL.GL_TRUE, view_proj)
        GL.glUniform2f(self._loc_floor["uCarHalf"], (b["max"][0] - b["min"][0]) * 0.5, (b["max"][2] - b["min"][2]) * 0.5)
        GL.glUniform2f(self._loc_floor["uCarCenter"], float(b["center"][0]), float(b["center"][2]))
        GL.glUniform1f(self._loc_floor["uLightsOn"], 1.0 if self.lights_on else 0.0)
        GL.glUniform1i(self._loc_floor["uEnvMode"], int(self.env_mode))
        GL.glDisable(GL.GL_BLEND)
        GL.glDepthMask(GL.GL_TRUE)
        GL.glBindVertexArray(self._floor_vao)
        GL.glDrawArrays(GL.GL_TRIANGLES, 0, 6)
        GL.glBindVertexArray(0)

        if not self._scene or not self._gpu_meshes:
            return

        # 2. Car PBR Render: Pass 0 = Opaque & Mask, Pass 1 = Transparent Fresnel Glass
        mats = self._scene.manifest["materials"]
        GL.glUseProgram(self._prog_car)
        GL.glUniformMatrix4fv(self._loc_car["uViewProj"], 1, GL.GL_TRUE, view_proj)
        GL.glUniform3f(self._loc_car["uCamPos"], float(eye[0]), float(eye[1]), float(eye[2]))
        GL.glUniform1f(self._loc_car["uLightsOn"], 1.0 if self.lights_on else 0.0)
        GL.glUniform1i(self._loc_car["uEnvMode"], int(self.env_mode))
        GL.glUniform1i(self._loc_car["uTex"], 0)

        for p_idx in (0, 1):
            if p_idx == 0:
                GL.glDisable(GL.GL_BLEND)
                GL.glDepthMask(GL.GL_TRUE)
            else:
                GL.glEnable(GL.GL_BLEND)
                GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
                GL.glDepthMask(GL.GL_FALSE)

            for gm in self._gpu_meshes:
                if not self.show_interior and gm["part"] == "interior":
                    continue
                model = np.ascontiguousarray(self._model_for(gm), dtype=np.float32)
                nmat = np.ascontiguousarray(model[:3, :3], dtype=np.float32)
                GL.glUniformMatrix4fv(self._loc_car["uModel"], 1, GL.GL_TRUE, model)
                GL.glUniformMatrix3fv(self._loc_car["uNormalMat"], 1, GL.GL_TRUE, nmat)
                GL.glBindVertexArray(gm["vao"])

                for bt in gm["batches"]:
                    mat_idx = bt["mat_idx"]
                    mat = mats[mat_idx]
                    amode = mat["alpha_mode"]
                    is_blend = amode in ("blend", "blend_pbr")
                    if (p_idx == 0 and is_blend) or (p_idx == 1 and not is_blend):
                        continue

                    c = mat["color"]
                    lc = mat.get("light_color") or [0.0, 0.0, 0.0]
                    uvs = mat.get("uv_scale") or [1.0, 1.0]
                    GL.glUniform4f(self._loc_car["uColor"], float(c[0]), float(c[1]), float(c[2]), float(c[3]))
                    GL.glUniform1f(self._loc_car["uRoughness"], float(mat["roughness"]))
                    GL.glUniform1f(self._loc_car["uMetalness"], float(mat["metalness"]))
                    GL.glUniform1f(self._loc_car["uClearcoat"], float(mat["clearcoat"]))
                    GL.glUniform2f(self._loc_car["uUvScale"], float(uvs[0]), float(uvs[1]))
                    GL.glUniform1i(
                        self._loc_car["uAlphaMode"],
                        3 if amode == "blend_pbr" else (2 if amode == "blend" else (1 if amode == "mask" else 0)),
                    )
                    GL.glUniform1f(self._loc_car["uLightRole"], self._ROLE_MAP.get(mat.get("light_role", ""), 0.0))
                    GL.glUniform3f(self._loc_car["uLightColor"], float(lc[0]), float(lc[1]), float(lc[2]))
                    GL.glUniform1f(self._loc_car["uHighlight"], 1.0 if mat_idx == self.highlight_mat_idx else 0.0)

                    t_idx = mat.get("tex_idx")
                    tex = self._gpu_textures.get(t_idx) if t_idx is not None else None
                    if tex:
                        GL.glActiveTexture(GL.GL_TEXTURE0)
                        GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
                        GL.glUniform1i(self._loc_car["uHasTex"], 1)
                    else:
                        GL.glUniform1i(self._loc_car["uHasTex"], 0)

                    GL.glDrawElements(
                        GL.GL_TRIANGLES,
                        int(bt["count"]),
                        GL.GL_UNSIGNED_INT,
                        ctypes.c_void_p(int(bt["start"]) * 4),
                    )

        # 3. Native Hardware Engineering Wireframe Overlay
        if self.wireframe:
            GL.glUseProgram(self._prog_wire)
            GL.glUniformMatrix4fv(self._loc_wire["uViewProj"], 1, GL.GL_TRUE, view_proj)
            GL.glUniform4f(self._loc_wire["uWireColor"], 0.22, 0.74, 0.97, 0.36)
            GL.glEnable(GL.GL_BLEND)
            GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
            GL.glDepthMask(GL.GL_FALSE)
            GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_LINE)
            for gm in self._gpu_meshes:
                if not self.show_interior and gm["part"] == "interior":
                    continue
                model = np.ascontiguousarray(self._model_for(gm), dtype=np.float32)
                GL.glUniformMatrix4fv(self._loc_wire["uModel"], 1, GL.GL_TRUE, model)
                GL.glBindVertexArray(gm["vao"])
                for bt in gm["batches"]:
                    GL.glDrawElements(
                        GL.GL_TRIANGLES,
                        int(bt["count"]),
                        GL.GL_UNSIGNED_INT,
                        ctypes.c_void_p(int(bt["start"]) * 4),
                    )
            GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_FILL)

        GL.glBindVertexArray(0)
        GL.glDepthMask(GL.GL_TRUE)
        GL.glDisable(GL.GL_BLEND)

    # ---------------- Mouse Orbit / Pan / Zoom ----------------
    def mousePressEvent(self, event) -> None:
        self._dragging = True
        self._pan_mode = (
            event.button() == Qt.MouseButton.RightButton
            or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        )
        self._last_pos = event.position()
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        if not self._pan_mode and self.auto_spin:
            self.auto_spin = False
            self.spin_changed.emit(False)

    def mouseMoveEvent(self, event) -> None:
        if not self._dragging or self._last_pos is None:
            return
        pos = event.position()
        dx = float(pos.x() - self._last_pos.x())
        dy = float(pos.y() - self._last_pos.y())
        self._last_pos = pos
        if self._pan_mode:
            pan_scale = self._t_dist * 0.0014
            rx = math.cos(self._t_yaw)
            rz = -math.sin(self._t_yaw)
            self._t_target[0] -= dx * rx * pan_scale
            self._t_target[2] -= dx * rz * pan_scale
            self._t_target[1] = max(0.05, min(3.5, float(self._t_target[1]) + dy * pan_scale))
        else:
            self._t_yaw -= dx * 0.0075
            self._t_pitch = max(-0.08, min(1.42, self._t_pitch + dy * 0.0065))
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = False
        self._last_pos = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def mouseDoubleClickEvent(self, event) -> None:
        self.set_camera_preset("hero")

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        factor = math.exp(-delta * 0.0011)
        r = float(self._scene.manifest["bounds"]["radius"]) if self._scene else 2.4
        min_d = max(1.2, r * 0.55)
        max_d = max(14.0, r * 5.2)
        self._t_dist = max(min_d, min(max_d, self._t_dist * factor))
        self.update()

    def closeEvent(self, event) -> None:
        self.stop_rendering()
        if self._tex_worker is not None:
            self._tex_worker.cancel()
            self._tex_worker.wait(200)
        if self._gl_ready:
            self.makeCurrent()
            self._clear_gpu_scene()
            self.doneCurrent()
        super().closeEvent(event)
