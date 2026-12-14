"use strict";

/* ============================================================================
   ac2evo Studio — Zero-Dependency WebGL2 PBR Automotive Showroom Renderer
   Pit-Wall Telemetry Console aesthetic · Offline-ready · Real-time 60 FPS
   ============================================================================ */

(function (global) {
  function mat4Identity() {
    const m = new Float32Array(16);
    m[0] = m[5] = m[10] = m[15] = 1;
    return m;
  }

  function mat4Multiply(a, b) {
    const out = new Float32Array(16);
    for (let c = 0; c < 4; c++) {
      const b0 = b[c * 4], b1 = b[c * 4 + 1], b2 = b[c * 4 + 2], b3 = b[c * 4 + 3];
      out[c * 4]     = a[0] * b0 + a[4] * b1 + a[8]  * b2 + a[12] * b3;
      out[c * 4 + 1] = a[1] * b0 + a[5] * b1 + a[9]  * b2 + a[13] * b3;
      out[c * 4 + 2] = a[2] * b0 + a[6] * b1 + a[10] * b2 + a[14] * b3;
      out[c * 4 + 3] = a[3] * b0 + a[7] * b1 + a[11] * b2 + a[15] * b3;
    }
    return out;
  }

  function mat4Perspective(fovRad, aspect, near, far) {
    const f = 1.0 / Math.tan(fovRad * 0.5);
    const nf = 1.0 / (near - far);
    const out = new Float32Array(16);
    out[0] = f / aspect;
    out[5] = f;
    out[10] = (far + near) * nf;
    out[11] = -1;
    out[14] = 2 * far * near * nf;
    return out;
  }

  function mat4LookAt(eye, target, up) {
    let zx = eye[0] - target[0], zy = eye[1] - target[1], zz = eye[2] - target[2];
    let len = Math.hypot(zx, zy, zz) || 1;
    zx /= len; zy /= len; zz /= len;

    let xx = up[1] * zz - up[2] * zy;
    let xy = up[2] * zx - up[0] * zz;
    let xz = up[0] * zy - up[1] * zx;
    len = Math.hypot(xx, xy, xz) || 1;
    xx /= len; xy /= len; xz /= len;

    const yx = zy * xz - zz * xy;
    const yy = zz * xx - zx * xz;
    const yz = zx * xy - zy * xx;

    const out = new Float32Array(16);
    out[0] = xx; out[1] = yx; out[2] = zx; out[3] = 0;
    out[4] = xy; out[5] = yy; out[6] = zy; out[7] = 0;
    out[8] = xz; out[9] = yz; out[10] = zz; out[11] = 0;
    out[12] = -(xx * eye[0] + xy * eye[1] + xz * eye[2]);
    out[13] = -(yx * eye[0] + yy * eye[1] + yz * eye[2]);
    out[14] = -(zx * eye[0] + zy * eye[1] + zz * eye[2]);
    out[15] = 1;
    return out;
  }

  function mat4WheelTransform(pivot, steerRad, spinRad) {
    const cy = Math.cos(steerRad), sy = Math.sin(steerRad);
    const cx = Math.cos(spinRad), sx = Math.sin(spinRad);
    // Column-major: T(pivot) * Ry(steer) * Rx(spin)
    const m = new Float32Array(16);
    m[0] = cy;       m[1] = 0;    m[2] = -sy;      m[3] = 0;
    m[4] = sy * sx;  m[5] = cx;   m[6] = cy * sx;  m[7] = 0;
    m[8] = sy * cx;  m[9] = -sx;  m[10] = cy * cx; m[11] = 0;
    m[12] = pivot[0]; m[13] = pivot[1]; m[14] = pivot[2]; m[15] = 1;
    return m;
  }

  function mat3FromMat4(m) {
    return new Float32Array([
      m[0], m[1], m[2],
      m[4], m[5], m[6],
      m[8], m[9], m[10],
    ]);
  }

  const VS_CAR = `#version 300 es
  precision highp float;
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
  }`;

  const FS_CAR = `#version 300 es
  precision highp float;

  in vec3 vWorldPos;
  in vec3 vNormal;
  in vec2 vUv;

  uniform vec3 uCamPos;
  uniform vec4 uColor;
  uniform float uRoughness;
  uniform float uMetalness;
  uniform float uClearcoat;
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
    // Base studio cyclorama palette per environment rig
    vec3 skyTop, skyHor, floorCol, stripCol;
    if (uEnvMode == 1) {
      // Pit-Wall warm tungsten garage
      skyTop = vec3(0.14, 0.16, 0.19);
      skyHor = vec3(0.24, 0.21, 0.18);
      floorCol = vec3(0.06, 0.065, 0.075);
      stripCol = vec3(2.4, 2.05, 1.55);
    } else if (uEnvMode == 2) {
      // Crisp midday paddock daylight
      skyTop = vec3(0.28, 0.42, 0.62);
      skyHor = vec3(0.68, 0.74, 0.80);
      floorCol = vec3(0.11, 0.12, 0.13);
      stripCol = vec3(2.6, 2.55, 2.45);
    } else {
      // Anodized dark automotive photo studio (default)
      skyTop = vec3(0.13, 0.16, 0.20);
      skyHor = vec3(0.25, 0.28, 0.33);
      floorCol = vec3(0.055, 0.062, 0.074);
      stripCol = vec3(2.55, 2.62, 2.75);
    }

    vec3 env = y >= 0.0
      ? mix(skyHor, skyTop, pow(y, 0.55))
      : mix(skyHor * 0.42, floorCol, pow(-y, 0.42));

    // Twin overhead softbox light strips + lateral accent rib (classic car showroom specular)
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
      tex = texture(uTex, vUv);
      tex.rgb = srgbToLin(tex.rgb);
    }

    float alpha = uColor.a * tex.a;
    if (uAlphaMode == 1 && alpha < 0.36) discard;

    vec3 albedo = srgbToLin(uColor.rgb) * tex.rgb;
    float rough = clamp(uRoughness, 0.04, 0.98);
    float metal = clamp(uMetalness, 0.0, 1.0);
    vec3 F0 = mix(vec3(0.04), albedo, metal);

    // 3-point studio lighting rig
    vec3 kCol = (uEnvMode == 1) ? vec3(2.35, 2.05, 1.65) : (uEnvMode == 2 ? vec3(2.85, 2.78, 2.62) : vec3(2.45, 2.50, 2.60));
    vec3 fCol = (uEnvMode == 1) ? vec3(0.85, 0.96, 1.15) : (uEnvMode == 2 ? vec3(1.05, 1.22, 1.45) : vec3(0.95, 1.05, 1.22));
    vec3 rCol = (uEnvMode == 1) ? vec3(1.55, 1.15, 0.65) : vec3(1.25, 1.35, 1.50);

    vec3 Lo = vec3(0.0);
    Lo += evalLight(normalize(vec3(0.42, 0.84, 0.55)), kCol, N, V, albedo, rough, metal, F0);
    Lo += evalLight(normalize(vec3(-0.75, 0.45, 0.35)), fCol, N, V, albedo, rough, metal, F0);
    Lo += evalLight(normalize(vec3(-0.28, 0.52, -0.82)), rCol, N, V, albedo, rough, metal, F0);

    // Procedural IBL reflection & ambient diffuse
    vec3 R = reflect(-V, N);
    float NdotV = max(dot(N, V), 0.001);
    vec3 Fenv = F0 + (max(vec3(1.0 - rough), F0) - F0) * pow(1.0 - NdotV, 5.0);
    vec3 envSpec = sampleStudioEnv(R, rough);
    vec3 envDiff = sampleStudioEnv(N, 0.95) * 0.42;

    // Gentle vertical ambient occlusion under lower sills/undercarriage
    float ao = clamp(0.45 + 0.55 * smoothstep(-0.05, 0.72, vWorldPos.y), 0.35, 1.0);
    vec3 ambient = ((1.0 - Fenv) * (1.0 - metal) * albedo * envDiff + Fenv * envSpec * (1.0 - rough * 0.45)) * ao;

    if (uClearcoat > 0.02) {
      float Fc = 0.04 + 0.96 * pow(1.0 - NdotV, 5.0);
      ambient += sampleStudioEnv(R, 0.05) * Fc * uClearcoat * 0.55;
    }

    vec3 col = ambient + Lo;

    // Live VehicleLight emissive glow when headlights / taillights switched ON
    if (uLightsOn > 0.5 && uLightRole > 0.5) {
      float boost = (uLightRole > 2.5) ? 3.4 : 2.9;
      col += srgbToLin(uLightColor) * boost;
    }

    // Subtle amber highlight if user selected this material in inspector
    if (uHighlight > 0.5) {
      float rim = pow(1.0 - NdotV, 2.2);
      col += vec3(0.96, 0.65, 0.14) * (0.28 + 0.65 * rim);
    }

    // Automotive Fresnel glass boost
    if (uAlphaMode == 2) {
      float fr = pow(1.0 - NdotV, 3.6);
      alpha = clamp(alpha + fr * 0.62, 0.16, 0.92);
      col += sampleStudioEnv(R, 0.04) * (0.22 + 0.75 * fr);
    }

    col = acesToneMap(col);
    col = pow(col, vec3(1.0 / 2.2));
    fragColor = vec4(col, uAlphaMode == 2 ? alpha : 1.0);
  }`;

  const VS_WIRE = `#version 300 es
  precision highp float;
  layout(location = 0) in vec3 aPos;
  uniform mat4 uModel;
  uniform mat4 uViewProj;
  void main() {
    gl_Position = uViewProj * uModel * vec4(aPos, 1.0);
    gl_Position.z -= 0.00035 * gl_Position.w;
  }`;

  const FS_WIRE = `#version 300 es
  precision highp float;
  uniform vec4 uWireColor;
  out vec4 fragColor;
  void main() { fragColor = uWireColor; }`;

  const VS_FLOOR = `#version 300 es
  precision highp float;
  layout(location = 0) in vec2 aXZ;
  uniform float uFloorY;
  uniform mat4 uViewProj;
  out vec2 vXZ;
  void main() {
    vXZ = aXZ;
    gl_Position = uViewProj * vec4(aXZ.x, uFloorY, aXZ.y, 1.0);
  }`;

  const FS_FLOOR = `#version 300 es
  precision highp float;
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

    // Calibrated Pit-Wall concentric distance rings every 1.0m
    float ringDist = abs(fract(r + 0.5) - 0.5);
    float ringLine = 1.0 - smoothstep(0.006, 0.018, ringDist);
    float majorRing = (abs(r - 3.0) < 0.025) ? 1.0 : 0.0;

    // Fine 0.5m Cartesian telemetry grid
    vec2 g = abs(fract(p * 2.0 + 0.5) - 0.5) / 2.0;
    float gridLine = 1.0 - smoothstep(0.003, 0.011, min(g.x, g.y));

    // Nose centerline tick (+Z forward indicator in subtle amber)
    float noseAxis = (p.y > uCarHalf.y + 0.18 && p.y < uCarHalf.y + 1.35)
      ? (1.0 - smoothstep(0.008, 0.022, abs(p.x)))
      : 0.0;

    vec3 col = baseFloor;
    col = mix(col, vec3(0.165, 0.195, 0.238), gridLine * 0.35);
    col = mix(col, vec3(0.24, 0.29, 0.36), ringLine * 0.65);
    col = mix(col, vec3(0.96, 0.65, 0.14), (majorRing * 0.42 + noseAxis * 0.85));

    // Soft analytical rectangular contact shadow under car chassis
    vec2 dBox = max(abs(p) - (uCarHalf * 0.92), vec2(0.0));
    float boxDist = length(dBox);
    float shadow = 1.0 - smoothstep(0.0, 0.68, boxDist);
    col *= (1.0 - shadow * 0.82);

    // Subtle warm headlight beam pool & crimson taillight floor spill when lights ON
    if (uLightsOn > 0.5) {
      vec2 fp = vec2(p.x, p.y - (uCarHalf.y + 1.55));
      float frontPool = exp(- (fp.x * fp.x * 0.72 + fp.y * fp.y * 0.22)) * smoothstep(uCarHalf.y - 0.1, uCarHalf.y + 0.6, p.y);
      vec2 rp = vec2(p.x, p.y + (uCarHalf.y + 0.72));
      float rearPool = exp(- (rp.x * rp.x * 1.15 + rp.y * rp.y * 0.85)) * smoothstep(-(uCarHalf.y - 0.1), -(uCarHalf.y + 0.35), p.y);
      col += vec3(0.32, 0.30, 0.24) * frontPool * 0.75 + vec3(0.36, 0.03, 0.02) * rearPool * 0.68;
    }

    vec3 bg = (uEnvMode == 2) ? vec3(0.115, 0.132, 0.155) : vec3(0.074, 0.086, 0.102);
    col = mix(bg, col, fade);
    fragColor = vec4(col, 1.0);
  }`;

  function compileProgram(gl, vsSrc, fsSrc) {
    const vs = gl.createShader(gl.VERTEX_SHADER);
    gl.shaderSource(vs, vsSrc);
    gl.compileShader(vs);
    if (!gl.getShaderParameter(vs, gl.COMPILE_STATUS)) {
      throw new Error("VS error: " + gl.getShaderInfoLog(vs));
    }
    const fs = gl.createShader(gl.FRAGMENT_SHADER);
    gl.shaderSource(fs, fsSrc);
    gl.compileShader(fs);
    if (!gl.getShaderParameter(fs, gl.COMPILE_STATUS)) {
      throw new Error("FS error: " + gl.getShaderInfoLog(fs));
    }
    const prog = gl.createProgram();
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      throw new Error("Program link error: " + gl.getProgramInfoLog(prog));
    }
    gl.deleteShader(vs);
    gl.deleteShader(fs);
    return prog;
  }

  class Showroom3D {
    constructor(canvas, opts = {}) {
      this.canvas = canvas;
      this.onFps = opts.onFps || null;
      this.gl = canvas.getContext("webgl2", {
        antialias: true,
        alpha: false,
        powerPreference: "high-performance",
        preserveDrawingBuffer: true,
      });
      if (!this.gl) {
        throw new Error("当前浏览器环境不支持 WebGL2");
      }

      const gl = this.gl;
      this.progCar = compileProgram(gl, VS_CAR, FS_CAR);
      this.progWire = compileProgram(gl, VS_WIRE, FS_WIRE);
      this.progFloor = compileProgram(gl, VS_FLOOR, FS_FLOOR);

      this.locCar = this._collectUniforms(this.progCar, [
        "uModel", "uNormalMat", "uViewProj", "uCamPos", "uColor",
        "uRoughness", "uMetalness", "uClearcoat", "uAlphaMode",
        "uHasTex", "uTex", "uLightsOn", "uLightColor", "uLightRole",
        "uEnvMode", "uHighlight",
      ]);
      this.locWire = this._collectUniforms(this.progWire, ["uModel", "uViewProj", "uWireColor"]);
      this.locFloor = this._collectUniforms(this.progFloor, ["uFloorY", "uViewProj", "uCarHalf", "uCarCenter", "uLightsOn", "uEnvMode"]);

      this._initFloorGeometry();

      // Scene resources
      this.manifest = null;
      this.gpuMeshes = [];
      this.gpuTextures = new Map();
      this.loadToken = 0;

      // Camera spherical orbit state (smooth damped)
      this.cam = {
        yaw: 0.68, pitch: 0.24, dist: 5.2, target: [0, 0.58, 0],
        tYaw: 0.68, tPitch: 0.24, tDist: 5.2, tTarget: [0, 0.58, 0],
      };

      // Interactive rig flags
      this.autoSpin = true;
      this.wheelSpin = false;
      this.wheelSpinAngle = 0;
      this.steerDeg = 0;
      this.lightsOn = true;
      this.wireframe = false;
      this.showInterior = true;
      this.envMode = 0; // 0=studio, 1=pitwall, 2=daylight
      this.highlightMatIdx = -1;

      this._running = false;
      this._rafId = 0;
      this._lastT = performance.now();
      this._fpsFrames = 0;
      this._fpsStamp = this._lastT;

      this._bindPointerControls();
      this._ro = new ResizeObserver(() => this.resize());
      this._ro.observe(canvas);
      this.resize();
    }

    _collectUniforms(prog, names) {
      const gl = this.gl;
      const out = {};
      for (const n of names) out[n] = gl.getUniformLocation(prog, n);
      return out;
    }

    _initFloorGeometry() {
      const gl = this.gl;
      const s = 14.0;
      const verts = new Float32Array([-s, -s, s, -s, s, s, -s, -s, s, s, -s, s]);
      this.floorVao = gl.createVertexArray();
      this.floorVbo = gl.createBuffer();
      gl.bindVertexArray(this.floorVao);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.floorVbo);
      gl.bufferData(gl.ARRAY_BUFFER, verts, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      gl.bindVertexArray(null);
    }

    _bindPointerControls() {
      const c = this.canvas;
      let dragging = false;
      let panMode = false;
      let lastX = 0, lastY = 0;

      c.addEventListener("contextmenu", (e) => e.preventDefault());
      c.addEventListener("pointerdown", (e) => {
        dragging = true;
        panMode = e.button === 2 || e.shiftKey;
        lastX = e.clientX;
        lastY = e.clientY;
        c.setPointerCapture(e.pointerId);
        if (!panMode) this.autoSpin = false;
        const spinBtn = document.getElementById("sr-btn-spin");
        if (spinBtn && !panMode) spinBtn.classList.remove("is-active");
      });
      c.addEventListener("pointermove", (e) => {
        if (!dragging) return;
        const dx = e.clientX - lastX;
        const dy = e.clientY - lastY;
        lastX = e.clientX;
        lastY = e.clientY;
        if (panMode) {
          const panScale = this.cam.tDist * 0.0014;
          const rx = Math.cos(this.cam.tYaw);
          const rz = -Math.sin(this.cam.tYaw);
          this.cam.tTarget[0] -= dx * rx * panScale;
          this.cam.tTarget[2] -= dx * rz * panScale;
          this.cam.tTarget[1] = Math.max(0.05, Math.min(3.5, this.cam.tTarget[1] + dy * panScale));
        } else {
          this.cam.tYaw -= dx * 0.0075;
          this.cam.tPitch = Math.max(-0.08, Math.min(1.42, this.cam.tPitch + dy * 0.0065));
        }
      });
      const endDrag = (e) => {
        if (!dragging) return;
        dragging = false;
        try { c.releasePointerCapture(e.pointerId); } catch (_) {}
      };
      c.addEventListener("pointerup", endDrag);
      c.addEventListener("pointercancel", endDrag);

      c.addEventListener("wheel", (e) => {
        e.preventDefault();
        const factor = Math.exp(e.deltaY * 0.0011);
        const minD = this.manifest ? Math.max(1.2, this.manifest.bounds.radius * 0.55) : 1.5;
        const maxD = this.manifest ? Math.max(14.0, this.manifest.bounds.radius * 5.2) : 16.0;
        this.cam.tDist = Math.max(minD, Math.min(maxD, this.cam.tDist * factor));
      }, { passive: false });

      c.addEventListener("dblclick", () => this.setCameraPreset("hero"));
    }

    resize() {
      const rect = this.canvas.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const w = Math.max(2, Math.round(rect.width * dpr));
      const h = Math.max(2, Math.round(rect.height * dpr));
      if (this.canvas.width !== w || this.canvas.height !== h) {
        this.canvas.width = w;
        this.canvas.height = h;
      }
    }

    clearScene() {
      const gl = this.gl;
      for (const m of this.gpuMeshes) {
        gl.deleteVertexArray(m.vao);
        gl.deleteBuffer(m.vbo);
        gl.deleteBuffer(m.ibo);
        if (m.wireIbo) gl.deleteBuffer(m.wireIbo);
      }
      this.gpuMeshes = [];
      for (const tex of this.gpuTextures.values()) gl.deleteTexture(tex);
      this.gpuTextures.clear();
      this.manifest = null;
      this.highlightMatIdx = -1;
    }

    loadScene(manifest, arrayBuffer, texUrlBuilder) {
      const token = ++this.loadToken;
      this.clearScene();
      const gl = this.gl;
      this.manifest = manifest;

      for (const md of manifest.meshes) {
        const vView = new Float32Array(arrayBuffer, md.v_off, md.v_count * 8);
        const iView = new Uint32Array(arrayBuffer, md.i_off, md.i_count);

        const vao = gl.createVertexArray();
        const vbo = gl.createBuffer();
        const ibo = gl.createBuffer();

        gl.bindVertexArray(vao);
        gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
        gl.bufferData(gl.ARRAY_BUFFER, vView, gl.STATIC_DRAW);
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ibo);
        gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, iView, gl.STATIC_DRAW);

        // Stride = 8 * 4 = 32 bytes: pos(3), normal(3), uv(2)
        gl.enableVertexAttribArray(0);
        gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 32, 0);
        gl.enableVertexAttribArray(1);
        gl.vertexAttribPointer(1, 3, gl.FLOAT, false, 32, 12);
        gl.enableVertexAttribArray(2);
        gl.vertexAttribPointer(2, 2, gl.FLOAT, false, 32, 24);
        gl.bindVertexArray(null);

        this.gpuMeshes.push({
          id: md.id,
          part: md.part,
          pivot: md.pivot,
          vao, vbo, ibo,
          rawIndices: iView,
          wireIbo: null,
          wireCount: 0,
          batches: md.batches,
        });
      }

      this.setCameraPreset("hero", true);

      // Stream textures asynchronously so geometry appears instantly (< 60ms)
      const neededTex = new Set();
      for (const mat of manifest.materials) {
        if (mat.tex_idx !== null && mat.tex_idx !== undefined) neededTex.add(mat.tex_idx);
      }
      for (const idx of neededTex) {
        const img = new Image();
        img.crossOrigin = "anonymous";
        img.onload = () => {
          if (this.loadToken !== token) return;
          const tex = gl.createTexture();
          gl.bindTexture(gl.TEXTURE_2D, tex);
          gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
          gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
          gl.generateMipmap(gl.TEXTURE_2D);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.REPEAT);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.REPEAT);
          gl.bindTexture(gl.TEXTURE_2D, null);
          this.gpuTextures.set(idx, tex);
        };
        img.src = texUrlBuilder(idx);
      }

      this.start();
    }

    setCameraPreset(preset, instant = false) {
      const b = this.manifest ? this.manifest.bounds : { center: [0, 0.6, 0], radius: 2.35, min: [-0.9, 0, -2.2], max: [0.9, 1.25, 2.2] };
      const r = b.radius;
      const c = [b.center[0], Math.max(0.45, b.center[1] * 0.92), b.center[2]];

      let yaw = 0.62, pitch = 0.22, dist = r * 2.18, tgt = c.slice();
      if (preset === "side") {
        yaw = Math.PI * 0.5; pitch = 0.08; dist = r * 2.25;
      } else if (preset === "front") {
        yaw = 0.0; pitch = 0.10; dist = r * 2.05;
      } else if (preset === "rear") {
        yaw = Math.PI; pitch = 0.14; dist = r * 2.10;
      } else if (preset === "top") {
        yaw = 0.01; pitch = 1.38; dist = r * 2.45;
      } else if (preset === "cockpit") {
        yaw = 0.22; pitch = 0.14; dist = Math.max(1.25, r * 0.62);
        tgt = [c[0] + 0.22, b.min[1] + (b.max[1] - b.min[1]) * 0.68, c[2] - 0.08];
      }

      this.cam.tYaw = yaw;
      this.cam.tPitch = pitch;
      this.cam.tDist = dist;
      this.cam.tTarget = tgt;
      if (instant) {
        this.cam.yaw = yaw;
        this.cam.pitch = pitch;
        this.cam.dist = dist;
        this.cam.target = tgt.slice();
      }
    }

    _ensureWireIbo(gm) {
      if (gm.wireIbo) return;
      const gl = this.gl;
      const tri = gm.rawIndices;
      const nTris = Math.floor(tri.length / 3);
      const edges = new Uint32Array(nTris * 6);
      for (let i = 0; i < nTris; i++) {
        const a = tri[i * 3], b = tri[i * 3 + 1], c = tri[i * 3 + 2];
        const o = i * 6;
        edges[o] = a; edges[o + 1] = b;
        edges[o + 2] = b; edges[o + 3] = c;
        edges[o + 4] = c; edges[o + 5] = a;
      }
      gm.wireIbo = gl.createBuffer();
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gm.wireIbo);
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, edges, gl.STATIC_DRAW);
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, null);
      gm.wireCount = edges.length;
    }

    start() {
      if (this._running) return;
      this._running = true;
      this._lastT = performance.now();
      const tick = (now) => {
        if (!this._running) return;
        this._rafId = requestAnimationFrame(tick);
        this._frame(now);
      };
      this._rafId = requestAnimationFrame(tick);
    }

    stop() {
      this._running = false;
      if (this._rafId) cancelAnimationFrame(this._rafId);
      this._rafId = 0;
    }

    _modelMatrixFor(gm) {
      if (!gm.part.startsWith("wheel_")) return mat4Identity();
      const isFront = gm.part === "wheel_lf" || gm.part === "wheel_rf";
      const steer = isFront ? (this.steerDeg * Math.PI / 180) : 0;
      return mat4WheelTransform(gm.pivot, steer, this.wheelSpinAngle);
    }

    _frame(now) {
      const dt = Math.min(0.05, Math.max(0.001, (now - this._lastT) * 0.001));
      this._lastT = now;

      this._fpsFrames++;
      if (now - this._fpsStamp >= 500) {
        const fps = Math.round((this._fpsFrames * 1000) / (now - this._fpsStamp));
        this._fpsFrames = 0;
        this._fpsStamp = now;
        if (this.onFps) this.onFps(fps);
      }

      if (this.autoSpin) this.cam.tYaw += dt * 0.24;
      if (this.wheelSpin) this.wheelSpinAngle += dt * 4.8;

      // Smooth exponential camera damping
      const k = 1 - Math.exp(-dt * 9.5);
      this.cam.yaw += (this.cam.tYaw - this.cam.yaw) * k;
      this.cam.pitch += (this.cam.tPitch - this.cam.pitch) * k;
      this.cam.dist += (this.cam.tDist - this.cam.dist) * k;
      for (let i = 0; i < 3; i++) {
        this.cam.target[i] += (this.cam.tTarget[i] - this.cam.target[i]) * k;
      }

      this.resize();
      const gl = this.gl;
      const w = this.canvas.width, h = this.canvas.height;
      gl.viewport(0, 0, w, h);

      if (this.envMode === 2) gl.clearColor(0.115, 0.132, 0.155, 1.0);
      else gl.clearColor(0.074, 0.086, 0.102, 1.0);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      gl.disable(gl.CULL_FACE);

      const cp = Math.cos(this.cam.pitch), sp = Math.sin(this.cam.pitch);
      const eye = [
        this.cam.target[0] + this.cam.dist * cp * Math.sin(this.cam.yaw),
        this.cam.target[1] + this.cam.dist * sp,
        this.cam.target[2] + this.cam.dist * cp * Math.cos(this.cam.yaw),
      ];
      const proj = mat4Perspective(38 * Math.PI / 180, w / Math.max(1, h), 0.06, 120.0);
      const view = mat4LookAt(eye, this.cam.target, [0, 1, 0]);
      const viewProj = mat4Multiply(proj, view);

      // 1. Draw calibrated Pit-Wall turntable floor
      const b = this.manifest ? this.manifest.bounds : { floor_y: 0, min: [-0.9, 0, -2.2], max: [0.9, 1.25, 2.2], center: [0, 0.6, 0] };
      gl.useProgram(this.progFloor);
      gl.uniform1f(this.locFloor.uFloorY, b.floor_y - 0.004);
      gl.uniformMatrix4fv(this.locFloor.uViewProj, false, viewProj);
      gl.uniform2f(this.locFloor.uCarHalf, (b.max[0] - b.min[0]) * 0.5, (b.max[2] - b.min[2]) * 0.5);
      gl.uniform2f(this.locFloor.uCarCenter, b.center[0], b.center[2]);
      gl.uniform1f(this.locFloor.uLightsOn, this.lightsOn ? 1.0 : 0.0);
      gl.uniform1i(this.locFloor.uEnvMode, this.envMode);
      gl.disable(gl.BLEND);
      gl.depthMask(true);
      gl.bindVertexArray(this.floorVao);
      gl.drawArrays(gl.TRIANGLES, 0, 6);
      gl.bindVertexArray(null);

      if (!this.manifest || !this.gpuMeshes.length) return;

      // 2. Render car meshes: Pass 0 = Opaque + Mask, Pass 1 = Transparent Glass
      const mats = this.manifest.materials;
      gl.useProgram(this.progCar);
      gl.uniformMatrix4fv(this.locCar.uViewProj, false, viewProj);
      gl.uniform3fv(this.locCar.uCamPos, eye);
      gl.uniform1f(this.locCar.uLightsOn, this.lightsOn ? 1.0 : 0.0);
      gl.uniform1i(this.locCar.uEnvMode, this.envMode);
      gl.uniform1i(this.locCar.uTex, 0);

      const roleToNum = { "": 0, "head": 1, "drl": 1.5, "blink": 2, "rear": 3, "brake": 4 };

      for (let pass = 0; pass < 2; pass++) {
        if (pass === 0) {
          gl.disable(gl.BLEND);
          gl.depthMask(true);
        } else {
          gl.enable(gl.BLEND);
          gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
          gl.depthMask(false);
        }

        for (const gm of this.gpuMeshes) {
          if (!this.showInterior && gm.part === "interior") continue;
          const model = this._modelMatrixFor(gm);
          const nmat = mat3FromMat4(model);
          gl.uniformMatrix4fv(this.locCar.uModel, false, model);
          gl.uniformMatrix3fv(this.locCar.uNormalMat, false, nmat);
          gl.bindVertexArray(gm.vao);
          gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gm.ibo);

          for (const bt of gm.batches) {
            const mat = mats[bt.mat_idx];
            const isBlend = mat.alpha_mode === "blend";
            if ((pass === 0 && isBlend) || (pass === 1 && !isBlend)) continue;

            gl.uniform4fv(this.locCar.uColor, mat.color);
            gl.uniform1f(this.locCar.uRoughness, mat.roughness);
            gl.uniform1f(this.locCar.uMetalness, mat.metalness);
            gl.uniform1f(this.locCar.uClearcoat, mat.clearcoat);
            gl.uniform1i(this.locCar.uAlphaMode, isBlend ? 2 : (mat.alpha_mode === "mask" ? 1 : 0));
            gl.uniform1f(this.locCar.uLightRole, roleToNum[mat.light_role || ""] || 0);
            gl.uniform3fv(this.locCar.uLightColor, mat.light_color || [0, 0, 0]);
            gl.uniform1f(this.locCar.uHighlight, bt.mat_idx === this.highlightMatIdx ? 1.0 : 0.0);

            const tex = (mat.tex_idx !== null && mat.tex_idx !== undefined) ? this.gpuTextures.get(mat.tex_idx) : null;
            if (tex) {
              gl.activeTexture(gl.TEXTURE0);
              gl.bindTexture(gl.TEXTURE_2D, tex);
              gl.uniform1i(this.locCar.uHasTex, 1);
            } else {
              gl.uniform1i(this.locCar.uHasTex, 0);
            }

            gl.drawElements(gl.TRIANGLES, bt.count, gl.UNSIGNED_INT, bt.start * 4);
          }
        }
      }

      // 3. Optional Engineering Wireframe Overlay
      if (this.wireframe) {
        gl.useProgram(this.progWire);
        gl.uniformMatrix4fv(this.locWire.uViewProj, false, viewProj);
        gl.uniform4f(this.locWire.uWireColor, 0.22, 0.74, 0.97, 0.36);
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
        gl.depthMask(false);
        for (const gm of this.gpuMeshes) {
          if (!this.showInterior && gm.part === "interior") continue;
          this._ensureWireIbo(gm);
          gl.uniformMatrix4fv(this.locWire.uModel, false, this._modelMatrixFor(gm));
          gl.bindVertexArray(gm.vao);
          gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gm.wireIbo);
          gl.drawElements(gl.LINES, gm.wireCount, gl.UNSIGNED_INT, 0);
        }
      }

      gl.bindVertexArray(null);
      gl.depthMask(true);
      gl.disable(gl.BLEND);
    }
  }

  global.Ac2EvoShowroom3D = Showroom3D;
})(window);
