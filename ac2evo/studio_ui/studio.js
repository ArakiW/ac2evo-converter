/* ac2evo Studio — Interactive Desktop Workbench Client */
(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  const state = {
    view: "cars",
    env: null,
    catalog: { audio_banks: [], tyres: [] },
    ac1Cars: [],
    selectedCarPaths: new Set(),
    externalCars: [],
    ac1Tracks: [],
    selectedTracks: new Map(), // path -> { path, layout_id, name, id }
    externalTracks: [],
    installedMods: [],
    libFilter: "all",
    activeTuneModId: null,
    activeTuneData: null,
    activeLivModId: null,
    activeLivData: null,
    activeMatPath: null,
    pendingLiveryB64: null,
    pendingLiveryName: "",
    pollingJobId: null,
    thumbBust: Date.now(),
    srSource: "evo",
    srActiveId: null,
    srActiveSource: null,
    srManifest: null,
    srEngine: null,
    primarySelectedAc1Car: null,
  };

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  function toast(msg, kind = "info") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    $("#toast-rack").appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  /* ==================== NAVIGATION ==================== */
  function switchView(name) {
    state.view = name;
    if (document.activeElement && document.activeElement.classList && document.activeElement.classList.contains("rail-btn")) {
      document.activeElement.blur();
    }
    $$(".rail-btn").forEach((b) => b.classList.toggle("is-active", b.dataset.view === name));
    $$(".view-pane").forEach((p) => p.classList.toggle("is-active", p.id === `view-${name}`));
    if (name !== "showroom" && state.srEngine) {
      state.srEngine.stop();
    }
    if (name === "library") refreshInstalledMods();
    if (name === "showroom") {
      ensureShowroomEngine();
      renderShowroomList();
      if (state.srEngine) {
        state.srEngine.resize();
        state.srEngine.start();
      }
      if (!state.srActiveId) {
        const firstCar = state.installedMods.find((m) => m.kind === "car" && m.enabled);
        if (firstCar) loadShowroomCar("evo", firstCar.id);
        else if (state.ac1Cars.length) {
          state.srSource = "ac1";
          $$(".sr-src-btn").forEach((x) => x.classList.toggle("is-active", x.dataset.srSource === "ac1"));
          renderShowroomList();
          loadShowroomCar("ac1", state.ac1Cars[0].id);
        }
      }
    }
    if (name === "tuning") {
      renderTuneCarList();
      if (state.activeTuneData) {
        drawDynoCanvas();
      } else {
        const firstCar = state.installedMods.find((m) => m.kind === "car" && m.enabled);
        if (firstCar) loadCarForTuning(firstCar.id);
      }
    }
    if (name === "livery") {
      renderLivCarList();
      if (state.activeLivData) {
        drawPbrSwatch();
      } else {
        const firstCar = state.installedMods.find((m) => m.kind === "car" && m.enabled);
        if (firstCar) loadCarForLivery(firstCar.id);
      }
    }
    if (name === "tracks" && state.lastTrackSpline) {
      drawTrackMapCanvas(state.lastTrackSpline);
    }
  }

  $$(".rail-btn").forEach((btn) => btn.addEventListener("click", () => switchView(btn.dataset.view)));

  /* ==================== ENV & CATALOG BOOTSTRAP ==================== */
  async function boot() {
    try {
      const [env, cat] = await Promise.all([api("/api/env"), api("/api/catalog")]);
      state.env = env;
      state.catalog = cat;
      renderEnvProbes(env);
      populateCatalogSelects(cat);
      await Promise.all([loadAc1Cars(), loadAc1Tracks(), refreshInstalledMods()]);

      // Pre-queue any CLI-dropped initial sources
      if (env.initial_sources && env.initial_sources.length) {
        env.initial_sources.forEach((p) => {
          state.externalCars.push({ id: p.split(/[\\/]/).pop(), path: p, name: p.split(/[\\/]/).pop(), brand: "外部来源", skins: [], has_native_sfx: false });
          state.selectedCarPaths.add(p);
        });
        renderAc1CarList();
        updateCarSelectionUI();
      }
    } catch (err) {
      toast(`初始化失败: ${err.message}`, "err");
    }
  }

  function renderEnvProbes(env) {
    $("#version-badge").textContent = `v${env.version || "0.12.0"}`;
    const setProbe = (id, ok) => {
      const el = $(id);
      el.classList.toggle("ok", !!ok);
      el.classList.toggle("err", !ok);
    };
    setProbe("#probe-ac1", env.ac1_ok);
    setProbe("#probe-evo", env.evo_ok);
    setProbe("#probe-sdk", env.sdk_ok);
    setProbe("#probe-mods", env.mods_ok);
    $("#probe-mods-cnt").textContent = env.installed_mods_count ?? "--";
    $("#probe-running").classList.toggle("hidden", !env.ace_running);
    $("#cnt-ac1-cars").textContent = env.ac1_cars_count ?? 0;
    $("#cnt-ac1-tracks").textContent = env.ac1_tracks_count ?? 0;
    $("#cnt-installed-mods").textContent = env.installed_mods_count ?? 0;
  }

  function populateCatalogSelects(cat) {
    const carAud = $("#opt-car-audio");
    const tuneAud = $("#in-audio-swap");
    cat.audio_banks.forEach((b) => {
      const lbl = `${b.label} (${b.redline} RPM)`;
      const o1 = document.createElement("option");
      o1.value = `override:${b.car_id}`;
      o1.textContent = lbl;
      carAud.appendChild(o1);

      const o2 = document.createElement("option");
      o2.value = b.car_id;
      o2.textContent = lbl;
      tuneAud.appendChild(o2);
    });

    const tf = $("#in-tyre-front");
    const tr = $("#in-tyre-rear");
    tf.innerHTML = "";
    tr.innerHTML = "";
    cat.tyres.forEach((t) => {
      const label = `[${t.category}] ${t.name} (${t.width_mm}mm / ${t.rim_in}")`;
      for (const sel of [tf, tr]) {
        const o = document.createElement("option");
        o.value = t.path;
        o.textContent = label;
        sel.appendChild(o);
      }
    });
  }

  /* ==================== VIEW 1: AC1 CAR CONVERTER ==================== */
  async function loadAc1Cars() {
    const data = await api("/api/ac1/cars");
    state.ac1Cars = data.cars || [];
    $("#cnt-ac1-cars").textContent = state.ac1Cars.length;
    if (state.selectedCarPaths.size === 0 && state.ac1Cars.length > 0) {
      const def = state.ac1Cars.find((c) => c.id === "ks_pagani_huayra_bc") || state.ac1Cars[0];
      state.selectedCarPaths.add(def.path);
      renderAc1CarList();
      updateCarSelectionUI(def);
    } else {
      renderAc1CarList();
    }
  }

  function getFilteredAc1Cars() {
    const q = ($("#car-search").value || "").trim().toLowerCase();
    const combined = [...state.externalCars, ...state.ac1Cars];
    if (!q) return combined;
    return combined.filter(
      (c) => c.id.toLowerCase().includes(q) || c.name.toLowerCase().includes(q) || (c.brand || "").toLowerCase().includes(q)
    );
  }

  function renderAc1CarList() {
    const list = $("#car-list");
    const items = getFilteredAc1Cars();
    list.innerHTML = "";
    const frag = document.createDocumentFragment();
    items.forEach((car) => {
      const row = document.createElement("div");
      row.className = "asset-row" + (state.selectedCarPaths.has(car.path) ? " is-selected" : "");
      row.dataset.path = car.path;
      row.innerHTML = `
        <div class="asset-row-top">
          <span class="asset-row-title">${escapeHtml(car.name)}</span>
          ${car.has_native_sfx ? '<span class="micro-badge sfx">SFX</span>' : ""}
        </div>
        <div class="asset-row-sub">
          <span>${escapeHtml(car.id)}</span>
          <span>${car.skins ? car.skins.length : 0} 涂装</span>
        </div>
      `;
      row.addEventListener("click", (e) => {
        if (e.ctrlKey || e.metaKey) {
          if (state.selectedCarPaths.has(car.path)) state.selectedCarPaths.delete(car.path);
          else state.selectedCarPaths.add(car.path);
        } else {
          state.selectedCarPaths.clear();
          state.selectedCarPaths.add(car.path);
        }
        renderAc1CarList();
        updateCarSelectionUI(car);
      });
      frag.appendChild(row);
    });
    list.appendChild(frag);
    $("#car-sel-summary").textContent = `已选 ${state.selectedCarPaths.size} 辆 / 共 ${items.length} 辆`;
  }

  function updateCarSelectionUI(primaryCar = null) {
    const count = state.selectedCarPaths.size;
    $("#btn-convert-cars").disabled = count === 0;
    const skinSel = $("#opt-car-skin");

    if (count === 0) {
      state.primarySelectedAc1Car = null;
      $("#car-preview-img").classList.add("hidden");
      $("#car-preview-empty").classList.remove("hidden");
      $("#car-detail-name").textContent = "未选择车辆";
      $("#car-detail-tags").textContent = "";
      $("#btn-car-preview-3d").classList.add("hidden");
      skinSel.innerHTML = '<option value="">自动默认涂装</option>';
      return;
    }

    const firstPath = Array.from(state.selectedCarPaths)[0];
    const car = primaryCar || [...state.externalCars, ...state.ac1Cars].find((c) => c.path === firstPath);
    if (!car) return;
    state.primarySelectedAc1Car = car;

    $("#car-detail-name").textContent = count > 1 ? `已批量选中 ${count} 辆车（首辆：${car.name}）` : car.name;
    $("#car-detail-tags").textContent = `${car.brand || car.id}${car.has_native_sfx ? " · AC1 原生声浪" : ""}`;
    $("#btn-car-preview-3d").classList.toggle("hidden", !car.path || car.path.toLowerCase().endsWith(".zip"));

    skinSel.innerHTML = '<option value="">自动默认涂装</option>';
    (car.skins || []).forEach((s) => {
      const o = document.createElement("option");
      o.value = s;
      o.textContent = s;
      skinSel.appendChild(o);
    });
    skinSel.disabled = count > 1;

    loadCarPreview(car.id, "");
  }

  function loadCarPreview(carId, skin) {
    const img = $("#car-preview-img");
    const empty = $("#car-preview-empty");
    const url = `/api/ac1/car-preview/${encodeURIComponent(carId)}?skin=${encodeURIComponent(skin || "")}`;
    img.onload = () => {
      img.classList.remove("hidden");
      empty.classList.add("hidden");
    };
    img.onerror = () => {
      img.classList.add("hidden");
      empty.classList.remove("hidden");
    };
    img.src = url;
  }

  $("#car-search").addEventListener("input", renderAc1CarList);
  $("#opt-car-skin").addEventListener("change", () => {
    const firstPath = Array.from(state.selectedCarPaths)[0];
    const car = state.ac1Cars.find((c) => c.path === firstPath);
    if (car) loadCarPreview(car.id, $("#opt-car-skin").value);
  });
  $("#btn-car-select-all").addEventListener("click", () => {
    getFilteredAc1Cars().forEach((c) => state.selectedCarPaths.add(c.path));
    renderAc1CarList();
    updateCarSelectionUI();
  });
  $("#btn-car-clear").addEventListener("click", () => {
    state.selectedCarPaths.clear();
    renderAc1CarList();
    updateCarSelectionUI();
  });

  $("#btn-car-pick-folder").addEventListener("click", async () => {
    const res = await api("/api/pick-dialog", { method: "POST", body: JSON.stringify({ mode: "folder" }) });
    if (res.path) {
      const name = res.path.split(/[\\/]/).pop();
      state.externalCars.unshift({ id: name, path: res.path, name, brand: "手动目录", skins: [], has_native_sfx: false });
      state.selectedCarPaths.clear();
      state.selectedCarPaths.add(res.path);
      renderAc1CarList();
      updateCarSelectionUI();
    }
  });
  $("#btn-car-pick-zip").addEventListener("click", async () => {
    const res = await api("/api/pick-dialog", { method: "POST", body: JSON.stringify({ mode: "zip" }) });
    if (res.path) {
      const name = res.path.split(/[\\/]/).pop();
      state.externalCars.unshift({ id: name, path: res.path, name, brand: "ZIP 压缩包", skins: [], has_native_sfx: false });
      state.selectedCarPaths.clear();
      state.selectedCarPaths.add(res.path);
      renderAc1CarList();
      updateCarSelectionUI();
    }
  });

  $("#btn-convert-cars").addEventListener("click", async () => {
    const sources = Array.from(state.selectedCarPaths);
    if (!sources.length) return;
    const audVal = $("#opt-car-audio").value;
    let audio_mode = "native";
    let audio_override_car_id = null;
    if (audVal === "official") audio_mode = "official";
    else if (audVal.startsWith("override:")) {
      audio_mode = "official";
      audio_override_car_id = audVal.slice("override:".length);
    }
    try {
      const res = await api("/api/convert/cars", {
        method: "POST",
        body: JSON.stringify({
          sources,
          skin_name: $("#opt-car-skin").value || null,
          audio_mode,
          audio_override_car_id,
          max_texture_size: Number($("#opt-car-tex").value || 1024),
          tyre_mesh_mode: $("#opt-car-tyre").value || "auto",
          export_sdk_workspace: $("#opt-car-sdk").checked,
        }),
      });
      startJobPolling(res.job_id, "cars");
      toast(`已启动 ${sources.length} 辆车辆转换任务`, "ok");
    } catch (err) {
      toast(`启动转换失败: ${err.message}`, "err");
    }
  });

  /* ==================== VIEW 2: AC1 TRACK CONVERTER ==================== */
  async function loadAc1Tracks() {
    const data = await api("/api/ac1/tracks");
    state.ac1Tracks = data.tracks || [];
    $("#cnt-ac1-tracks").textContent = state.ac1Tracks.length;
    if (state.selectedTracks.size === 0 && state.ac1Tracks.length > 0) {
      const def = state.ac1Tracks.find((t) => t.id === "magione") || state.ac1Tracks[0];
      state.selectedTracks.set(def.path, { path: def.path, layout_id: "", name: def.name, id: def.id });
      renderAc1TrackList();
      updateTrackSelectionUI(def);
    } else {
      renderAc1TrackList();
    }
  }

  function renderAc1TrackList() {
    const q = ($("#track-search").value || "").trim().toLowerCase();
    const list = $("#track-list");
    const combined = [...state.externalTracks, ...state.ac1Tracks];
    const items = q
      ? combined.filter((t) => t.id.toLowerCase().includes(q) || t.name.toLowerCase().includes(q) || (t.country || "").toLowerCase().includes(q))
      : combined;
    list.innerHTML = "";
    const frag = document.createDocumentFragment();
    items.slice(0, 500).forEach((tr) => {
      const row = document.createElement("div");
      row.className = "asset-row" + (state.selectedTracks.has(tr.path) ? " is-selected" : "");
      row.innerHTML = `
        <div class="asset-row-top">
          <span class="asset-row-title">${escapeHtml(tr.name)}</span>
          ${tr.layouts && tr.layouts.length > 1 ? `<span class="micro-badge track">${tr.layouts.length} 布局</span>` : ""}
        </div>
        <div class="asset-row-sub">
          <span>${escapeHtml(tr.country || tr.id)}</span>
          <span>${tr.length_m ? tr.length_m + " m" : "--"} · ${tr.pitboxes} pit</span>
        </div>
      `;
      row.addEventListener("click", (e) => {
        if (e.ctrlKey || e.metaKey) {
          if (state.selectedTracks.has(tr.path)) state.selectedTracks.delete(tr.path);
          else state.selectedTracks.set(tr.path, { path: tr.path, layout_id: "", name: tr.name, id: tr.id });
        } else {
          state.selectedTracks.clear();
          state.selectedTracks.set(tr.path, { path: tr.path, layout_id: "", name: tr.name, id: tr.id });
        }
        renderAc1TrackList();
        updateTrackSelectionUI(tr);
      });
      frag.appendChild(row);
    });
    list.appendChild(frag);
    $("#track-sel-summary").textContent = `已选 ${state.selectedTracks.size} 条 / 共 ${items.length} 条`;
  }

  async function updateTrackSelectionUI(tr) {
    const cnt = state.selectedTracks.size;
    $("#btn-convert-tracks").disabled = cnt === 0;
    const lySel = $("#opt-track-layout");
    lySel.innerHTML = "";
    if (!tr || cnt === 0) {
      lySel.innerHTML = '<option value="">默认主布局</option>';
      return;
    }
    const layouts = tr.layouts && tr.layouts.length ? tr.layouts : [{ id: "", name: tr.name }];
    layouts.forEach((ly) => {
      const o = document.createElement("option");
      o.value = ly.id;
      o.textContent = ly.id ? `${ly.name} (${ly.id})` : `${ly.name} (默认)`;
      lySel.appendChild(o);
    });
    $("#track-map-title").textContent = `${tr.name}${tr.country ? " · " + tr.country : ""}`;
    $("#track-map-stats").textContent = `${tr.length_m || "--"} m · ${tr.pitboxes || 16} 维修区`;
    await loadAndDrawTrackSpline(tr.id, lySel.value);
  }

  async function loadAndDrawTrackSpline(trackId, layoutId) {
    try {
      const sp = await api(`/api/ac1/track-spline/${encodeURIComponent(trackId)}?layout=${encodeURIComponent(layoutId || "")}`);
      state.lastTrackSpline = sp;
      if (sp.has_spline && sp.length_m) {
        $("#track-map-stats").textContent = `${Math.round(sp.length_m)} m · ${sp.raw_points} AI 点 · ${sp.is_closed ? "闭合赛道" : "A-B 赛段"}`;
      }
      drawTrackMapCanvas(sp);
    } catch {
      drawTrackMapCanvas({ has_spline: false, points: [], pit: [] });
    }
  }

  function drawTrackMapCanvas(sp) {
    const canvas = $("#track-map-canvas");
    const ctx = canvas.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(320, Math.floor(rect.width || 640));
    const h = Math.max(200, Math.floor(rect.height || 245));
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // Calibrated MoTeC graticule background
    ctx.fillStyle = "#15191E";
    ctx.fillRect(0, 0, w, h);
    ctx.strokeStyle = "#222A35";
    ctx.lineWidth = 1;
    for (let x = 32; x < w; x += 36) {
      ctx.beginPath(); ctx.moveTo(x + 0.5, 0); ctx.lineTo(x + 0.5, h); ctx.stroke();
    }
    for (let y = 28; y < h; y += 36) {
      ctx.beginPath(); ctx.moveTo(0, y + 0.5); ctx.lineTo(w, y + 0.5); ctx.stroke();
    }

    if (!sp || !sp.has_spline || !sp.points || sp.points.length < 3) {
      ctx.fillStyle = "#7C899A";
      ctx.font = "12px 'Cascadia Mono', Consolas, monospace";
      ctx.textAlign = "center";
      ctx.fillText("无 fast_lane.ai 样条数据（转换时将自动生成默认赛道中心线）", w / 2, h / 2);
      return;
    }

    const pts = sp.points;
    let minX = Infinity, maxX = -Infinity, minZ = Infinity, maxZ = -Infinity;
    for (const p of pts) {
      if (p[0] < minX) minX = p[0];
      if (p[0] > maxX) maxX = p[0];
      if (p[1] < minZ) minZ = p[1];
      if (p[1] > maxZ) maxZ = p[1];
    }
    const pad = 28;
    const spanX = Math.max(maxX - minX, 1);
    const spanZ = Math.max(maxZ - minZ, 1);
    const scale = Math.min((w - pad * 2) / spanX, (h - pad * 2) / spanZ);
    const ox = (w - spanX * scale) * 0.5;
    const oy = (h - spanZ * scale) * 0.5;
    const mapP = (x, z) => [ox + (x - minX) * scale, oy + (z - minZ) * scale];

    // Pitlane (ice-cyan)
    if (sp.pit && sp.pit.length >= 2) {
      ctx.strokeStyle = "#38BDF8";
      ctx.lineWidth = 2;
      ctx.beginPath();
      sp.pit.forEach((p, idx) => {
        const [px, py] = mapP(p[0], p[1]);
        if (idx === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
      });
      ctx.stroke();
    }

    // Ideal line (phosphor-amber)
    ctx.strokeStyle = "#F5A623";
    ctx.lineWidth = 2.6;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.beginPath();
    pts.forEach((p, idx) => {
      const [px, py] = mapP(p[0], p[1]);
      if (idx === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
    });
    if (sp.is_closed) ctx.closePath();
    ctx.stroke();

    // Start/Finish marker (signal green)
    const [sx, sy] = mapP(pts[0][0], pts[0][1]);
    ctx.fillStyle = "#22C55E";
    ctx.beginPath();
    ctx.arc(sx, sy, 5, 0, Math.PI * 2);
    ctx.fill();
  }

  $("#track-search").addEventListener("input", renderAc1TrackList);
  $("#opt-track-layout").addEventListener("change", () => {
    const first = Array.from(state.selectedTracks.values())[0];
    if (first) {
      first.layout_id = $("#opt-track-layout").value;
      loadAndDrawTrackSpline(first.id, first.layout_id);
    }
  });
  $("#btn-track-clear").addEventListener("click", () => {
    state.selectedTracks.clear();
    renderAc1TrackList();
    updateTrackSelectionUI(null);
  });
  $("#btn-track-pick-folder").addEventListener("click", async () => {
    const res = await api("/api/pick-dialog", { method: "POST", body: JSON.stringify({ mode: "folder" }) });
    if (res.path) {
      const name = res.path.split(/[\\/]/).pop();
      const tr = { id: name, path: res.path, name, country: "外部目录", length_m: 0, pitboxes: 16, layouts: [{ id: "", name }] };
      state.externalTracks.unshift(tr);
      state.selectedTracks.clear();
      state.selectedTracks.set(tr.path, { path: tr.path, layout_id: "", name, id: name });
      renderAc1TrackList();
      updateTrackSelectionUI(tr);
    }
  });
  $("#btn-track-pick-zip").addEventListener("click", async () => {
    const res = await api("/api/pick-dialog", { method: "POST", body: JSON.stringify({ mode: "zip" }) });
    if (res.path) {
      const name = res.path.split(/[\\/]/).pop();
      const tr = { id: name, path: res.path, name, country: "ZIP 压缩包", length_m: 0, pitboxes: 16, layouts: [{ id: "", name }] };
      state.externalTracks.unshift(tr);
      state.selectedTracks.clear();
      state.selectedTracks.set(tr.path, { path: tr.path, layout_id: "", name, id: name });
      renderAc1TrackList();
      updateTrackSelectionUI(tr);
    }
  });
  $("#btn-convert-tracks").addEventListener("click", async () => {
    const items = Array.from(state.selectedTracks.values());
    if (!items.length) return;
    try {
      const res = await api("/api/convert/tracks", {
        method: "POST",
        body: JSON.stringify({
          items,
          max_texture_size: Number($("#opt-track-tex").value || 1024),
          spatial_cell_m: Number($("#opt-track-cell").value || 250),
          update_track_registry: $("#opt-track-registry").checked,
          export_sdk_workspace: $("#opt-track-sdk").checked,
        }),
      });
      startJobPolling(res.job_id, "tracks");
      toast(`已启动 ${items.length} 条赛道转换任务`, "ok");
    } catch (err) {
      toast(`赛道转换失败: ${err.message}`, "err");
    }
  });

  /* ==================== VIEW 3: MOD LIBRARY MANAGER ==================== */
  async function refreshInstalledMods() {
    const data = await api("/api/mods");
    state.installedMods = data.mods || [];
    $("#cnt-installed-mods").textContent = state.installedMods.length;
    $("#probe-mods-cnt").textContent = state.installedMods.length;
    renderModLibrary();
    renderTuneCarList();
    renderLivCarList();
  }

  function renderModLibrary() {
    const grid = $("#lib-grid");
    const q = ($("#lib-search").value || "").trim().toLowerCase();
    const list = state.installedMods.filter((m) => {
      if (state.libFilter === "car" && m.kind !== "car") return false;
      if (state.libFilter === "track" && m.kind !== "track") return false;
      if (state.libFilter === "disabled" && m.enabled) return false;
      if (q && !(m.id.toLowerCase().includes(q) || m.display_name.toLowerCase().includes(q) || (m.brand || "").toLowerCase().includes(q))) {
        return false;
      }
      return true;
    });

    grid.innerHTML = "";
    if (!list.length) {
      grid.innerHTML = `<div class="muted" style="padding:24px;">当前筛选下暂无 Mod。可在左侧转换车辆/赛道，或直接拖入 .kspkg / .zip 文件。</div>`;
      return;
    }

    const frag = document.createDocumentFragment();
    list.forEach((m) => {
      const card = document.createElement("article");
      card.className = "mod-item" + (m.enabled ? "" : " is-disabled");
      const badgeHtml = (m.badges || [])
        .map((b) => {
          const cls = b.includes("SFX") ? "sfx" : b.includes("LIGHT") ? "lights" : b.includes("LCD") ? "lcd" : b.includes("TRACK") ? "track" : "";
          return `<span class="micro-badge ${cls}">${escapeHtml(b)}</span>`;
        })
        .join("");

      card.innerHTML = `
        <div class="mod-thumb-wrap">
          <img class="mod-thumb" src="/api/mods/thumb/${encodeURIComponent(m.id)}?t=${state.thumbBust}" loading="lazy" alt="${escapeHtml(m.display_name)}" onerror="this.style.display='none';this.nextElementSibling.style.display='flex';">
          <div class="mod-thumb-fallback" style="display:none;">${escapeHtml(m.id)}</div>
        </div>
        <div class="mod-body">
          <div class="mod-title-row">
            <div class="mod-name">${escapeHtml(m.display_name)}</div>
            <span class="mod-size num">${m.size_mb} MB</span>
          </div>
          <div class="mono-dim">${escapeHtml(m.brand)} · ${escapeHtml(m.subtitle)}</div>
          <div class="mod-badges">
            ${!m.enabled ? '<span class="micro-badge off">已停用</span>' : ""}
            ${m.has_backup ? '<span class="micro-badge">含原厂备份</span>' : ""}
            ${badgeHtml}
          </div>
          <div class="mod-actions">
            <button class="btn btn-xs act-toggle" type="button">${m.enabled ? "停用" : "启用"}</button>
            ${m.kind === "car" && m.enabled ? '<button class="btn btn-xs act-showroom" type="button">3D 展厅</button><button class="btn btn-xs act-tune" type="button">动力调校</button><button class="btn btn-xs act-livery" type="button">涂装材质</button>' : ""}
            ${m.has_backup && m.enabled ? '<button class="btn btn-xs act-restore" type="button">还原备份</button>' : ""}
            <button class="btn btn-xs btn-danger act-del" type="button">删除</button>
          </div>
        </div>
      `;

      card.querySelector(".act-toggle").addEventListener("click", async () => {
        try {
          await api("/api/mods/toggle", { method: "POST", body: JSON.stringify({ id: m.id, enable: !m.enabled }) });
          toast(`${m.display_name} 已${m.enabled ? "停用" : "启用"}`, "ok");
          refreshInstalledMods();
        } catch (err) { toast(err.message, "err"); }
      });

      const srBtn = card.querySelector(".act-showroom");
      if (srBtn) {
        srBtn.addEventListener("click", () => openInShowroom("evo", m.id));
      }
      const tuneBtn = card.querySelector(".act-tune");
      if (tuneBtn) {
        tuneBtn.addEventListener("click", () => {
          switchView("tuning");
          loadCarForTuning(m.id);
        });
      }
      const livBtn = card.querySelector(".act-livery");
      if (livBtn) {
        livBtn.addEventListener("click", () => {
          switchView("livery");
          loadCarForLivery(m.id);
        });
      }
      const restBtn = card.querySelector(".act-restore");
      if (restBtn) {
        restBtn.addEventListener("click", async () => {
          try {
            await api("/api/mods/restore", { method: "POST", body: JSON.stringify({ id: m.id }) });
            state.thumbBust = Date.now();
            toast(`已还原 ${m.display_name} 的原厂备份`, "ok");
            refreshInstalledMods();
          } catch (err) { toast(err.message, "err"); }
        });
      }
      card.querySelector(".act-del").addEventListener("click", async () => {
        if (!confirm(`确定永久删除 ${m.display_name} (${m.id}.kspkg) 吗？`)) return;
        try {
          await api("/api/mods/delete", { method: "POST", body: JSON.stringify({ id: m.id }) });
          toast(`已删除 ${m.display_name}`, "ok");
          refreshInstalledMods();
        } catch (err) { toast(err.message, "err"); }
      });
      frag.appendChild(card);
    });
    grid.appendChild(frag);
  }

  $$("#view-library .seg-btn").forEach((b) =>
    b.addEventListener("click", () => {
      state.libFilter = b.dataset.libFilter;
      $$("#view-library .seg-btn").forEach((x) => x.classList.toggle("is-active", x === b));
      renderModLibrary();
    })
  );
  $("#lib-search").addEventListener("input", renderModLibrary);
  $("#btn-lib-refresh").addEventListener("click", refreshInstalledMods);

  /* ==================== VIEW 4: WORKSHOP TUNING & LIVE DYNO ==================== */
  function renderTuneCarList() {
    const list = $("#tune-car-list");
    const q = ($("#tune-search").value || "").trim().toLowerCase();
    const cars = state.installedMods.filter(
      (m) => m.kind === "car" && m.enabled && (!q || m.id.toLowerCase().includes(q) || m.display_name.toLowerCase().includes(q))
    );
    list.innerHTML = "";
    cars.forEach((m) => {
      const row = document.createElement("div");
      row.className = "asset-row" + (state.activeTuneModId === m.id ? " is-selected" : "");
      row.innerHTML = `
        <div class="asset-row-top">
          <span class="asset-row-title">${escapeHtml(m.display_name)}</span>
          <span class="micro-badge">${m.size_mb}MB</span>
        </div>
        <div class="asset-row-sub"><span>${escapeHtml(m.id)}</span><span>${m.brand}</span></div>
      `;
      row.addEventListener("click", () => loadCarForTuning(m.id));
      list.appendChild(row);
    });
  }

  async function loadCarForTuning(modId) {
    state.activeTuneModId = modId;
    renderTuneCarList();
    try {
      const data = await api(`/api/workshop/${encodeURIComponent(modId)}`);
      state.activeTuneData = data;
      const p = data.physics;
      $("#tune-car-title").textContent = `${data.display_name} (${data.brand || modId})`;
      $("#tune-car-sub").textContent = `${p.traction_type} · ${p.gears.length - 2} 速 · 当前声浪: ${data.audio.is_native ? "AC1 原生声浪" : data.audio.event_int || "官方"}`;

      $("#in-power-mult").value = "1.00";
      $("#val-power-mult").textContent = "1.00×";
      $("#in-redline").value = p.redline_rpm;
      $("#val-redline").textContent = `${p.redline_rpm} RPM`;
      $("#in-boost").value = p.turbo_boost_bar.toFixed(2);
      $("#val-boost").textContent = `${p.turbo_boost_bar.toFixed(2)} bar`;
      $("#in-traction").value = p.traction_type;
      $("#in-final-drive").value = p.final_drive;
      $("#in-mass").value = p.total_mass_kg;
      $("#in-brake-tq").value = p.brake_torque_nm;
      $("#in-brake-bias").value = p.brake_front_bias;
      $("#in-ffb").value = p.ffb_mult;
      $("#in-spring-f").value = p.front_spring_rate;
      $("#in-spring-r").value = p.rear_spring_rate;
      $("#in-camber-f").value = p.front_camber_deg;
      $("#in-camber-r").value = p.rear_camber_deg;
      $("#in-df-mult").value = "1.00";
      $("#val-df-mult").textContent = "1.00×";
      $("#in-drag-mult").value = "1.00";
      $("#val-drag-mult").textContent = "1.00×";
      $("#in-tyre-front").value = p.front_tyre || "";
      $("#in-tyre-rear").value = p.rear_tyre || "";
      $("#in-audio-swap").value = "";

      $("#btn-tune-showroom").disabled = false;
      $("#btn-tune-save").disabled = false;
      $("#btn-tune-clone").disabled = false;
      $("#btn-tune-restore").disabled = !data.has_backup;
      drawDynoCanvas();
    } catch (err) {
      toast(`读取车辆物理失败: ${err.message}`, "err");
    }
  }

  function drawDynoCanvas() {
    const canvas = $("#dyno-canvas");
    const ctx = canvas.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(400, Math.floor(rect.width || 860));
    const h = Math.max(190, Math.floor(rect.height || 235));
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    ctx.fillStyle = "#15191E";
    ctx.fillRect(0, 0, w, h);

    // Calibrated oscilloscope graticule
    const padL = 52, padR = 52, padT = 18, padB = 28;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;

    ctx.strokeStyle = "#222A35";
    ctx.lineWidth = 1;
    for (let i = 0; i <= 8; i++) {
      const gx = padL + (plotW * i) / 8;
      ctx.beginPath(); ctx.moveTo(gx + 0.5, padT); ctx.lineTo(gx + 0.5, padT + plotH); ctx.stroke();
    }
    for (let i = 0; i <= 4; i++) {
      const gy = padT + (plotH * i) / 4;
      ctx.beginPath(); ctx.moveTo(padL, gy + 0.5); ctx.lineTo(padL + plotW, gy + 0.5); ctx.stroke();
    }

    const data = state.activeTuneData;
    if (!data || !data.dyno || data.dyno.length < 2) {
      ctx.fillStyle = "#7C899A";
      ctx.font = "12px 'Cascadia Mono', Consolas, monospace";
      ctx.textAlign = "center";
      ctx.fillText("选择左侧已安装车辆后显示实时马力与扭矩曲线", w / 2, h / 2);
      return;
    }

    const baseBoost = Math.max(0, data.physics.turbo_boost_bar || 0);
    const curBoost = Math.max(0, Number($("#in-boost").value || 0));
    const pwrMult = Number($("#in-power-mult").value || 1.0);
    const curRedline = Number($("#in-redline").value || data.physics.redline_rpm);
    const curMass = Math.max(450, Number($("#in-mass").value || data.physics.total_mass_kg));
    const effScale = pwrMult * ((1 + curBoost) / (1 + baseBoost));

    const basePts = data.dyno;
    const livePts = basePts.map((pt) => {
      const tq = pt.torque_nm * effScale;
      return { rpm: pt.rpm, torque_nm: tq, power_hp: (pt.rpm * tq) / 7127.0 };
    });
    if (curRedline > livePts[livePts.length - 1].rpm + 100) {
      const last = livePts[livePts.length - 1];
      const extTq = last.torque_nm * 0.92;
      livePts.push({ rpm: curRedline, torque_nm: extTq, power_hp: (curRedline * extTq) / 7127.0 });
    }

    const maxRpm = Math.max(curRedline, basePts[basePts.length - 1].rpm, 6000) * 1.04;
    const peakHp = Math.max(...livePts.map((p) => p.power_hp));
    const peakTq = Math.max(...livePts.map((p) => p.torque_nm));
    const maxY = Math.max(peakHp, peakTq, ...basePts.map((p) => Math.max(p.power_hp, p.torque_nm)), 200) * 1.15;

    $("#dyno-peak-hp").textContent = `${peakHp.toFixed(1)} HP`;
    $("#dyno-peak-tq").textContent = `${peakTq.toFixed(1)} Nm`;
    $("#dyno-pwr-ratio").textContent = `${((peakHp / curMass) * 1000).toFixed(0)} HP/t`;
    $("#dyno-redline-val").textContent = `${curRedline} RPM`;

    const toX = (rpm) => padL + (rpm / maxRpm) * plotW;
    const toY = (val) => padT + plotH - (val / maxY) * plotH;

    // Axis ticks
    ctx.fillStyle = "#7C899A";
    ctx.font = "11px 'Cascadia Mono', Consolas, monospace";
    ctx.textAlign = "right";
    for (let i = 0; i <= 4; i++) {
      const v = Math.round((maxY * (4 - i)) / 4);
      ctx.fillText(String(v), padL - 7, padT + (plotH * i) / 4 + 4);
    }
    ctx.textAlign = "center";
    for (let i = 0; i <= 4; i++) {
      const r = Math.round((maxRpm * i) / 4 / 100) * 100;
      ctx.fillText(`${r}`, padL + (plotW * i) / 4, h - 8);
    }

    // Stock HP dashed baseline
    ctx.save();
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = "#5B6778";
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    basePts.forEach((p, idx) => {
      const x = toX(p.rpm), y = toY(p.power_hp);
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.restore();

    // Redline vertical cursor
    const rx = toX(curRedline);
    ctx.strokeStyle = "rgba(239, 68, 68, 0.55)";
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(rx, padT); ctx.lineTo(rx, padT + plotH); ctx.stroke();

    // Live Torque curve (ice-cyan)
    ctx.strokeStyle = "#38BDF8";
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    livePts.forEach((p, idx) => {
      const x = toX(p.rpm), y = toY(p.torque_nm);
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // Live HP curve (phosphor-amber)
    ctx.strokeStyle = "#F5A623";
    ctx.lineWidth = 2.6;
    ctx.beginPath();
    livePts.forEach((p, idx) => {
      const x = toX(p.rpm), y = toY(p.power_hp);
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
  }

  $("#tune-search").addEventListener("input", renderTuneCarList);
  $("#btn-tune-refresh").addEventListener("click", refreshInstalledMods);
  ["#in-power-mult", "#in-redline", "#in-boost", "#in-mass"].forEach((id) => {
    $(id).addEventListener("input", () => {
      $("#val-power-mult").textContent = `${Number($("#in-power-mult").value).toFixed(2)}×`;
      $("#val-redline").textContent = `${$("#in-redline").value} RPM`;
      $("#val-boost").textContent = `${Number($("#in-boost").value).toFixed(2)} bar`;
      drawDynoCanvas();
    });
  });
  $("#in-df-mult").addEventListener("input", () => { $("#val-df-mult").textContent = `${Number($("#in-df-mult").value).toFixed(2)}×`; });
  $("#in-drag-mult").addEventListener("input", () => { $("#val-drag-mult").textContent = `${Number($("#in-drag-mult").value).toFixed(2)}×`; });

  $("#btn-tune-save").addEventListener("click", async () => {
    if (!state.activeTuneModId) return;
    const btn = $("#btn-tune-save");
    btn.disabled = true;
    btn.textContent = "正在写入 .kspkg ...";
    try {
      const patch = {
        power_mult: Number($("#in-power-mult").value),
        redline_rpm: Number($("#in-redline").value),
        turbo_boost_bar: Number($("#in-boost").value),
        traction_type: $("#in-traction").value,
        final_drive: Number($("#in-final-drive").value),
        total_mass_kg: Number($("#in-mass").value),
        brake_torque_nm: Number($("#in-brake-tq").value),
        brake_front_bias: Number($("#in-brake-bias").value),
        ffb_mult: Number($("#in-ffb").value),
        front_spring_rate: Number($("#in-spring-f").value),
        rear_spring_rate: Number($("#in-spring-r").value),
        front_camber_deg: Number($("#in-camber-f").value),
        rear_camber_deg: Number($("#in-camber-r").value),
        downforce_mult: Number($("#in-df-mult").value),
        drag_mult: Number($("#in-drag-mult").value),
        front_tyre: $("#in-tyre-front").value || null,
        rear_tyre: $("#in-tyre-rear").value || null,
        audio_override_car_id: $("#in-audio-swap").value || null,
      };
      const updated = await api(`/api/workshop/${encodeURIComponent(state.activeTuneModId)}/tune`, {
        method: "POST",
        body: JSON.stringify(patch),
      });
      state.activeTuneData = updated;
      $("#in-power-mult").value = "1.00";
      $("#val-power-mult").textContent = "1.00×";
      $("#in-df-mult").value = "1.00";
      $("#val-df-mult").textContent = "1.00×";
      $("#in-drag-mult").value = "1.00";
      $("#val-drag-mult").textContent = "1.00×";
      $("#btn-tune-restore").disabled = !updated.has_backup;
      drawDynoCanvas();
      toast(`调校已写入 ${state.activeTuneModId}.kspkg（已自动保留原厂备份）`, "ok");
    } catch (err) {
      toast(`保存调校失败: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "写入 .kspkg 保存调校";
    }
  });

  $("#btn-tune-restore").addEventListener("click", async () => {
    if (!state.activeTuneModId) return;
    try {
      await api("/api/mods/restore", { method: "POST", body: JSON.stringify({ id: state.activeTuneModId }) });
      toast("已恢复原厂备份", "ok");
      await loadCarForTuning(state.activeTuneModId);
    } catch (err) { toast(err.message, "err"); }
  });

  $("#btn-tune-clone").addEventListener("click", () => {
    if (!state.activeTuneData) return;
    $("#clone-new-id").value = `${state.activeTuneModId}_custom`;
    $("#clone-new-name").value = `${state.activeTuneData.display_name} Custom`;
    $("#clone-dialog").showModal();
  });

  $("#clone-form").addEventListener("submit", async (e) => {
    if (e.submitter && e.submitter.value === "cancel") return;
    e.preventDefault();
    try {
      const res = await api("/api/mods/clone", {
        method: "POST",
        body: JSON.stringify({
          src_id: state.activeTuneModId,
          new_id: $("#clone-new-id").value.trim(),
          display_name: $("#clone-new-name").value.trim(),
        }),
      });
      $("#clone-dialog").close();
      toast(`已创建独立变体 ${res.display_name} (${res.new_id})`, "ok");
      await refreshInstalledMods();
      await loadCarForTuning(res.new_id);
    } catch (err) { toast(`克隆失败: ${err.message}`, "err"); }
  });

  /* ==================== VIEW 5: LIVERY & PBR MATERIAL LAB ==================== */
  function renderLivCarList() {
    const list = $("#liv-car-list");
    const q = ($("#liv-car-search").value || "").trim().toLowerCase();
    const cars = state.installedMods.filter(
      (m) => m.kind === "car" && m.enabled && (!q || m.id.toLowerCase().includes(q) || m.display_name.toLowerCase().includes(q))
    );
    list.innerHTML = "";
    cars.forEach((m) => {
      const row = document.createElement("div");
      row.className = "asset-row" + (state.activeLivModId === m.id ? " is-selected" : "");
      row.innerHTML = `
        <div class="asset-row-top"><span class="asset-row-title">${escapeHtml(m.display_name)}</span></div>
        <div class="asset-row-sub"><span>${escapeHtml(m.id)}</span><span>${m.size_mb} MB</span></div>
      `;
      row.addEventListener("click", () => loadCarForLivery(m.id));
      list.appendChild(row);
    });
  }

  async function loadCarForLivery(modId) {
    state.activeLivModId = modId;
    state.activeMatPath = null;
    state.pendingLiveryB64 = null;
    $("#livery-drop-label").textContent = "点击选择或将涂装图片拖到此处（自动编码为 64KB 分块 .texturemips）";
    renderLivCarList();
    try {
      const data = await api(`/api/workshop/${encodeURIComponent(modId)}`);
      state.activeLivData = data;
      $("#liv-car-title").textContent = `${data.display_name} · 涂装与材质`;
      $("#liv-car-sub").textContent = `共 ${data.materials.length} 个 AC EVO PBR 材质`;
      $("#btn-liv-showroom").disabled = false;
      $("#btn-liv-restore").disabled = !data.has_backup;
      const thumb = $("#liv-car-thumb");
      thumb.src = `/api/mods/thumb/${encodeURIComponent(modId)}?t=${Date.now()}`;
      thumb.classList.remove("hidden");
      renderMatList();
      if (data.materials.length) selectMaterial(data.materials[0]);
    } catch (err) { toast(err.message, "err"); }
  }

  function renderMatList() {
    const list = $("#liv-mat-list");
    const q = ($("#liv-mat-search").value || "").trim().toLowerCase();
    const mats = (state.activeLivData?.materials || []).filter(
      (m) => !q || m.name.toLowerCase().includes(q) || m.type.toLowerCase().includes(q)
    );
    list.innerHTML = "";
    mats.forEach((m) => {
      const row = document.createElement("div");
      row.className = "asset-row" + (state.activeMatPath === m.path ? " is-selected" : "");
      row.innerHTML = `
        <div class="asset-row-top">
          <span class="asset-row-title">${escapeHtml(m.name)}</span>
          <span class="micro-badge">${escapeHtml(m.type.replace("UberVehicle", "UV").replace("Material", ""))}</span>
        </div>
        <div class="asset-row-sub"><span>R:${m.roughness} M:${m.metalness}</span><span>CC:${m.clearcoat}</span></div>
      `;
      row.addEventListener("click", () => selectMaterial(m));
      list.appendChild(row);
    });
  }

  function rgbToHex(c) {
    const to2 = (v) => Math.max(0, Math.min(255, Math.round(v * 255))).toString(16).padStart(2, "0");
    return `#${to2(c[0])}${to2(c[1])}${to2(c[2])}`.toUpperCase();
  }
  function hexToRgba(hex) {
    const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim());
    if (!m) return [1, 1, 1, 1];
    const n = parseInt(m[1], 16);
    return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255, 1.0];
  }

  function selectMaterial(mat) {
    state.activeMatPath = mat.path;
    renderMatList();
    $("#liv-active-mat-name").textContent = mat.name;
    $("#liv-active-mat-type").textContent = mat.type;
    $("#liv-active-mat-tex").textContent = mat.albedo_texture ? mat.albedo_texture.split("\\").pop() : "纯色无贴图";
    const hex = rgbToHex(mat.color || [1, 1, 1]);
    $("#in-mat-color").value = hex;
    $("#in-mat-hex").value = hex;
    $("#in-mat-rough").value = mat.roughness;
    $("#val-mat-rough").textContent = Number(mat.roughness).toFixed(2);
    $("#in-mat-metal").value = mat.metalness;
    $("#val-mat-metal").textContent = Number(mat.metalness).toFixed(2);
    $("#in-mat-cc").value = mat.clearcoat;
    $("#val-mat-cc").textContent = Number(mat.clearcoat).toFixed(2);
    $("#in-mat-ccr").value = mat.clearcoat_roughness;
    $("#val-mat-ccr").textContent = Number(mat.clearcoat_roughness).toFixed(2);
    $("#btn-liv-apply").disabled = false;
    drawPbrSwatch();
  }

  function drawPbrSwatch() {
    const canvas = $("#pbr-swatch-canvas");
    const ctx = canvas.getContext("2d");
    const w = canvas.width, h = canvas.height;
    ctx.fillStyle = "#111418";
    ctx.fillRect(0, 0, w, h);

    const [r, g, b] = hexToRgba($("#in-mat-hex").value);
    const rough = Number($("#in-mat-rough").value || 0.2);
    const metal = Number($("#in-mat-metal").value || 0.5);
    const cc = Number($("#in-mat-cc").value || 0.8);
    const ccr = Number($("#in-mat-ccr").value || 0.06);

    const cx = w * 0.5, cy = h * 0.5, rad = 46;
    const baseGrad = ctx.createRadialGradient(cx - 16, cy - 16, 4, cx, cy, rad);
    const hiBoost = 1.0 + (1.0 - rough) * (0.45 + metal * 0.4);
    const cHi = `rgb(${Math.min(255, Math.round(r * 255 * hiBoost))},${Math.min(255, Math.round(g * 255 * hiBoost))},${Math.min(255, Math.round(b * 255 * hiBoost))})`;
    const cMid = `rgb(${Math.round(r * 255)},${Math.round(g * 255)},${Math.round(b * 255)})`;
    const cDark = `rgb(${Math.round(r * 75 * (1 - metal * 0.4))},${Math.round(g * 75 * (1 - metal * 0.4))},${Math.round(b * 75 * (1 - metal * 0.4))})`;
    baseGrad.addColorStop(0, cHi);
    baseGrad.addColorStop(0.58, cMid);
    baseGrad.addColorStop(1, cDark);

    ctx.beginPath();
    ctx.arc(cx, cy, rad, 0, Math.PI * 2);
    ctx.fillStyle = baseGrad;
    ctx.fill();

    // Clearcoat specular highlight
    if (cc > 0.05) {
      const specRad = 8 + ccr * 36;
      const specGrad = ctx.createRadialGradient(cx - 18, cy - 18, 1, cx - 18, cy - 18, specRad);
      specGrad.addColorStop(0, `rgba(255,255,255,${(cc * (1 - ccr * 0.85) * 0.85).toFixed(2)})`);
      specGrad.addColorStop(1, "rgba(255,255,255,0)");
      ctx.beginPath();
      ctx.arc(cx, cy, rad, 0, Math.PI * 2);
      ctx.fillStyle = specGrad;
      ctx.fill();
    }
  }

  $("#liv-car-search").addEventListener("input", renderLivCarList);
  $("#liv-mat-search").addEventListener("input", renderMatList);
  $("#btn-liv-refresh").addEventListener("click", refreshInstalledMods);
  $("#in-mat-color").addEventListener("input", () => { $("#in-mat-hex").value = $("#in-mat-color").value.toUpperCase(); drawPbrSwatch(); });
  $("#in-mat-hex").addEventListener("input", () => {
    if (/^#[0-9A-Fa-f]{6}$/.test($("#in-mat-hex").value)) {
      $("#in-mat-color").value = $("#in-mat-hex").value;
      drawPbrSwatch();
    }
  });
  $$(".chip-swatch").forEach((ch) => ch.addEventListener("click", () => {
    $("#in-mat-color").value = ch.dataset.hex;
    $("#in-mat-hex").value = ch.dataset.hex;
    drawPbrSwatch();
  }));
  [["#in-mat-rough", "#val-mat-rough"], ["#in-mat-metal", "#val-mat-metal"], ["#in-mat-cc", "#val-mat-cc"], ["#in-mat-ccr", "#val-mat-ccr"]].forEach(([i, o]) => {
    $(i).addEventListener("input", () => { $(o).textContent = Number($(i).value).toFixed(2); drawPbrSwatch(); });
  });

  function loadLiveryFile(file) {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      state.pendingLiveryB64 = reader.result;
      state.pendingLiveryName = file.name;
      $("#livery-drop-label").textContent = `已加载贴图：${file.name} (${(file.size / 1024).toFixed(0)} KB) — 点击右上角应用`;
    };
    reader.readAsDataURL(file);
  }
  const livDrop = $("#livery-file-drop");
  livDrop.addEventListener("click", () => $("#in-livery-file").click());
  $("#in-livery-file").addEventListener("change", (e) => loadLiveryFile(e.target.files[0]));
  livDrop.addEventListener("dragover", (e) => { e.preventDefault(); livDrop.classList.add("is-over"); });
  livDrop.addEventListener("dragleave", () => livDrop.classList.remove("is-over"));
  livDrop.addEventListener("drop", (e) => {
    e.preventDefault();
    e.stopPropagation();
    livDrop.classList.remove("is-over");
    if (e.dataTransfer.files[0]) loadLiveryFile(e.dataTransfer.files[0]);
  });

  $("#btn-liv-apply").addEventListener("click", async () => {
    if (!state.activeLivModId || !state.activeMatPath) return;
    const btn = $("#btn-liv-apply");
    btn.disabled = true;
    btn.textContent = "正在写入 .kspkg ...";
    try {
      const updated = await api(`/api/workshop/${encodeURIComponent(state.activeLivModId)}/material`, {
        method: "POST",
        body: JSON.stringify({
          material_path: state.activeMatPath,
          color_rgba: hexToRgba($("#in-mat-hex").value),
          roughness: Number($("#in-mat-rough").value),
          metalness: Number($("#in-mat-metal").value),
          clearcoat: Number($("#in-mat-cc").value),
          clearcoat_roughness: Number($("#in-mat-ccr").value),
          livery_base64: state.pendingLiveryB64,
          livery_filename: state.pendingLiveryName,
          update_thumbnail: $("#in-livery-update-thumb").checked,
        }),
      });
      state.activeLivData = updated;
      state.pendingLiveryB64 = null;
      state.thumbBust = Date.now();
      $("#liv-car-thumb").src = `/api/mods/thumb/${encodeURIComponent(state.activeLivModId)}?t=${state.thumbBust}`;
      $("#btn-liv-restore").disabled = !updated.has_backup;
      renderMatList();
      toast("材质与涂装已成功写入 .kspkg", "ok");
    } catch (err) {
      toast(`材质保存失败: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "应用材质与涂装到 .kspkg";
    }
  });

  $("#btn-liv-restore").addEventListener("click", async () => {
    if (!state.activeLivModId) return;
    try {
      await api("/api/mods/restore", { method: "POST", body: JSON.stringify({ id: state.activeLivModId }) });
      state.thumbBust = Date.now();
      toast("已还原原厂材质备份", "ok");
      await loadCarForLivery(state.activeLivModId);
    } catch (err) { toast(err.message, "err"); }
  });

  /* ==================== JOB POLLING ==================== */
  function startJobPolling(jobId, kind) {
    state.pollingJobId = jobId;
    $("#rail-job-status").classList.remove("hidden");
    const poll = async () => {
      try {
        const data = await api("/api/jobs");
        const job = (data.jobs || []).find((j) => j.id === jobId);
        if (!job) return;
        $("#rail-job-title").textContent = job.current || job.title;
        $("#rail-job-pct").textContent = `${job.progress}%`;
        $("#rail-job-bar").style.transform = `scaleX(${Math.max(0, Math.min(1, job.progress / 100))})`;

        if (kind === "cars") {
          $("#car-job-progress").style.transform = `scaleX(${Math.max(0, Math.min(1, job.progress / 100))})`;
          $("#car-job-pill").textContent = `${job.done}/${job.total} · ${job.progress}%`;
          const log = $("#car-log-box");
          log.textContent = job.logs.join("\n");
          log.scrollTop = log.scrollHeight;
        } else {
          $("#track-job-progress").style.transform = `scaleX(${Math.max(0, Math.min(1, job.progress / 100))})`;
          $("#track-job-pill").textContent = `${job.done}/${job.total} · ${job.progress}%`;
          const log = $("#track-log-box");
          log.textContent = job.logs.join("\n");
          log.scrollTop = log.scrollHeight;
        }

        if (job.status === "running") {
          setTimeout(poll, 700);
        } else {
          toast(`任务完成：成功 ${job.succeeded} / 失败 ${job.failed}`, job.failed ? "err" : "ok");
          state.thumbBust = Date.now();
          refreshInstalledMods();
        }
      } catch {
        setTimeout(poll, 1500);
      }
    };
    poll();
  }

  /* ==================== GLOBAL DRAG-AND-DROP ==================== */
  let dragDepth = 0;
  window.addEventListener("dragenter", (e) => {
    if (e.target && e.target.closest && e.target.closest("#livery-file-drop")) return;
    e.preventDefault();
    dragDepth++;
    $("#global-drop-overlay").classList.remove("hidden");
  });
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) $("#global-drop-overlay").classList.add("hidden");
  });
  window.addEventListener("drop", async (e) => {
    e.preventDefault();
    dragDepth = 0;
    $("#global-drop-overlay").classList.add("hidden");
    const files = Array.from(e.dataTransfer.files || []);
    if (!files.length) return;
    for (const file of files) {
      const b64 = await new Promise((resolve) => {
        const rd = new FileReader();
        rd.onload = () => resolve(rd.result);
        rd.readAsDataURL(file);
      });
      try {
        const res = await api("/api/drop-upload", {
          method: "POST",
          body: JSON.stringify({ filename: file.name, data_base64: b64 }),
        });
        if (res.installed && res.installed.length) {
          toast(`已直接安装到 mods 目录: ${res.installed.join(", ")}`, "ok");
          await refreshInstalledMods();
          switchView("library");
        } else if (res.saved_path) {
          if (res.detected_kind === "track") {
            const tr = { id: file.name, path: res.saved_path, name: file.name, country: "拖入 ZIP", length_m: 0, pitboxes: 16, layouts: [{ id: "", name: file.name }] };
            state.externalTracks.unshift(tr);
            state.selectedTracks.clear();
            state.selectedTracks.set(tr.path, { path: tr.path, layout_id: "", name: file.name, id: file.name });
            renderAc1TrackList();
            updateTrackSelectionUI(tr);
            switchView("tracks");
            toast(`识别为 AC1 赛道包 ${file.name}，可直接点击转换`, "ok");
          } else {
            state.externalCars.unshift({ id: file.name, path: res.saved_path, name: file.name, brand: "拖入 ZIP", skins: [], has_native_sfx: false });
            state.selectedCarPaths.clear();
            state.selectedCarPaths.add(res.saved_path);
            renderAc1CarList();
            updateCarSelectionUI();
            switchView("cars");
            toast(`识别为 AC1 车辆包 ${file.name}，可直接点击转换`, "ok");
          }
        }
      } catch (err) {
        toast(`处理拖放文件 ${file.name} 失败: ${err.message}`, "err");
      }
    }
  });

  /* ==================== VIEW 3B: REAL-TIME 3D SHOWROOM ==================== */
  function ensureShowroomEngine() {
    if (state.srEngine || typeof window.Ac2EvoShowroom3D !== "function") return;
    try {
      state.srEngine = new window.Ac2EvoShowroom3D($("#showroom-canvas"), {
        onFps: (fps) => {
          const el = $("#sr-fps-pill");
          if (el) el.textContent = `${fps} FPS`;
        },
      });
    } catch (err) {
      $("#sr-status-overlay").classList.remove("hidden");
      $("#sr-status-text").textContent = `3D 展厅初始化失败：${err.message}`;
    }
  }

  function renderShowroomList() {
    const list = $("#sr-car-list");
    if (!list) return;
    const q = ($("#sr-search").value || "").trim().toLowerCase();
    const isEvo = state.srSource === "evo";
    const items = isEvo
      ? state.installedMods
          .filter((m) => m.kind === "car" && m.enabled)
          .map((m) => ({ id: m.id, name: m.display_name, brand: m.brand || "EVO Mod", sub: `${m.size_mb} MB` }))
      : state.ac1Cars.map((c) => ({ id: c.id, name: c.name, brand: c.brand || "AC1", sub: c.has_native_sfx ? "SFX" : "KN5" }));

    const filtered = items.filter((it) => !q || it.id.toLowerCase().includes(q) || it.name.toLowerCase().includes(q) || it.brand.toLowerCase().includes(q));
    list.innerHTML = "";
    const frag = document.createDocumentFragment();
    filtered.forEach((it) => {
      const row = document.createElement("div");
      const active = state.srActiveSource === state.srSource && state.srActiveId === it.id;
      row.className = "asset-row" + (active ? " is-selected" : "");
      row.innerHTML = `
        <div class="asset-row-top">
          <span class="asset-row-title">${escapeHtml(it.name)}</span>
          <span class="micro-badge">${escapeHtml(it.sub)}</span>
        </div>
        <div class="asset-row-sub"><span>${escapeHtml(it.id)}</span><span>${escapeHtml(it.brand)}</span></div>
      `;
      row.addEventListener("click", () => loadShowroomCar(state.srSource, it.id));
      frag.appendChild(row);
    });
    list.appendChild(frag);
    $("#sr-list-count").textContent = `${filtered.length} 辆可预览`;
  }

  function openInShowroom(source, itemId, force = false) {
    state.srSource = source === "ac1" ? "ac1" : "evo";
    $$(".sr-src-btn").forEach((x) => x.classList.toggle("is-active", x.dataset.srSource === state.srSource));
    switchView("showroom");
    loadShowroomCar(state.srSource, itemId, force);
  }

  async function loadShowroomCar(source, itemId, force = false) {
    ensureShowroomEngine();
    if (!state.srEngine) return;
    state.srActiveSource = source;
    state.srActiveId = itemId;
    renderShowroomList();

    const ov = $("#sr-status-overlay");
    const st = $("#sr-status-text");
    ov.classList.remove("hidden");
    st.textContent = `正在解析 3D 模型与 PBR 材质 (${itemId})...`;

    try {
      const q = `source=${encodeURIComponent(source)}&id=${encodeURIComponent(itemId)}`;
      const manifest = await api(`/api/showroom/manifest?${q}${force ? "&force=1" : ""}`);
      st.textContent = `正在传输几何缓冲 (${(manifest.stats.bin_bytes / (1024 * 1024)).toFixed(1)} MB · ${manifest.stats.tris.toLocaleString()} 三角面)...`;
      const binRes = await fetch(`/api/showroom/mesh.bin?${q}`);
      if (!binRes.ok) throw new Error(`模型缓冲读取失败 (HTTP ${binRes.status})`);
      const buf = await binRes.arrayBuffer();

      state.srManifest = manifest;
      const bust = Date.now();
      state.srEngine.loadScene(manifest, buf, (idx) => `/api/showroom/tex?${q}&idx=${idx}&t=${bust}`);
      ov.classList.add("hidden");

      // Update Pit-Wall Telemetry HUD
      $("#sr-hud-top").classList.remove("hidden");
      $("#sr-car-title").textContent = manifest.display_name;
      const pill = $("#sr-source-pill");
      pill.textContent = source === "evo" ? "AC EVO .KSPKG" : "AC1 .KN5 原车";
      pill.className = "micro-badge " + (source === "evo" ? "sfx" : "lcd");
      const m = manifest.stats;
      const b = manifest.bounds;
      $("#sr-car-telemetry").textContent =
        `${m.tris.toLocaleString()} tris · ${m.verts.toLocaleString()} verts · ${m.materials} mats · ${m.textures} tex · 轴距 ${b.wheelbase_m.toFixed(2)}m · 轮距 ${b.track_m.toFixed(2)}m`;

      // Context action buttons
      $("#sr-btn-jump-tune").disabled = source !== "evo";
      $("#sr-btn-jump-livery").disabled = source !== "evo";
      $("#sr-btn-jump-tune").classList.toggle("hidden", source !== "evo");
      $("#sr-btn-jump-livery").classList.toggle("hidden", source !== "evo");
      $("#sr-btn-jump-convert").classList.toggle("hidden", source !== "ac1");

      // Sync camera pill active state
      $$(".sr-pill").forEach((p) => p.classList.toggle("is-active", p.dataset.srCam === "hero"));

      // Render interactive material highlight chips
      const chipBox = $("#sr-mat-chips");
      chipBox.innerHTML = "";
      manifest.materials.forEach((mat, idx) => {
        const ch = document.createElement("button");
        ch.type = "button";
        ch.className = "sr-mat-chip";
        const c = mat.color || [0.6, 0.6, 0.6];
        const rgb = `rgb(${Math.round(c[0] * 255)},${Math.round(c[1] * 255)},${Math.round(c[2] * 255)})`;
        const tag = mat.light_role ? " ★" : mat.alpha_mode === "blend" ? " ◇" : "";
        ch.innerHTML = `<i class="sr-mat-dot" style="background:${rgb};"></i><span>${escapeHtml(mat.name)}${tag}</span>`;
        ch.addEventListener("mouseenter", () => { if (state.srEngine) state.srEngine.highlightMatIdx = idx; });
        ch.addEventListener("mouseleave", () => {
          if (state.srEngine && !ch.classList.contains("is-active")) state.srEngine.highlightMatIdx = -1;
        });
        ch.addEventListener("click", () => {
          const wasActive = ch.classList.contains("is-active");
          $$(".sr-mat-chip").forEach((x) => x.classList.remove("is-active"));
          if (wasActive) {
            state.srEngine.highlightMatIdx = -1;
          } else {
            ch.classList.add("is-active");
            state.srEngine.highlightMatIdx = idx;
          }
        });
        chipBox.appendChild(ch);
      });
    } catch (err) {
      ov.classList.remove("hidden");
      st.textContent = `无法加载 3D 模型：${err.message}`;
      toast(`3D 展厅加载失败: ${err.message}`, "err");
    }
  }

  $$(".sr-src-btn").forEach((b) =>
    b.addEventListener("click", () => {
      state.srSource = b.dataset.srSource;
      $$(".sr-src-btn").forEach((x) => x.classList.toggle("is-active", x === b));
      renderShowroomList();
    })
  );
  $("#sr-search").addEventListener("input", renderShowroomList);
  $("#btn-sr-reload").addEventListener("click", () => {
    if (state.srActiveSource && state.srActiveId) {
      loadShowroomCar(state.srActiveSource, state.srActiveId, true);
    }
  });
  $$(".sr-pill").forEach((btn) =>
    btn.addEventListener("click", () => {
      if (!state.srEngine) return;
      $$(".sr-pill").forEach((x) => x.classList.toggle("is-active", x === btn));
      state.srEngine.autoSpin = false;
      $("#sr-btn-spin").classList.remove("is-active");
      state.srEngine.setCameraPreset(btn.dataset.srCam);
    })
  );
  $("#sr-btn-spin").addEventListener("click", (e) => {
    if (!state.srEngine) return;
    state.srEngine.autoSpin = !state.srEngine.autoSpin;
    e.currentTarget.classList.toggle("is-active", state.srEngine.autoSpin);
  });
  $("#sr-btn-wheel").addEventListener("click", (e) => {
    if (!state.srEngine) return;
    state.srEngine.wheelSpin = !state.srEngine.wheelSpin;
    e.currentTarget.classList.toggle("is-active", state.srEngine.wheelSpin);
  });
  $("#sr-btn-lights").addEventListener("click", (e) => {
    if (!state.srEngine) return;
    state.srEngine.lightsOn = !state.srEngine.lightsOn;
    e.currentTarget.classList.toggle("is-active", state.srEngine.lightsOn);
  });
  $("#sr-btn-wire").addEventListener("click", (e) => {
    if (!state.srEngine) return;
    state.srEngine.wireframe = !state.srEngine.wireframe;
    e.currentTarget.classList.toggle("is-active", state.srEngine.wireframe);
  });
  $("#sr-btn-interior").addEventListener("click", (e) => {
    if (!state.srEngine) return;
    state.srEngine.showInterior = !state.srEngine.showInterior;
    e.currentTarget.classList.toggle("is-active", state.srEngine.showInterior);
  });
  $("#sr-steer-range").addEventListener("input", (e) => {
    const deg = Number(e.target.value || 0);
    $("#sr-steer-val").textContent = `${deg > 0 ? "+" : ""}${deg}°`;
    if (state.srEngine) state.srEngine.steerDeg = deg;
  });
  $("#sr-env-select").addEventListener("change", (e) => {
    if (state.srEngine) state.srEngine.envMode = Number(e.target.value || 0);
  });
  $("#sr-btn-jump-tune").addEventListener("click", () => {
    if (state.srActiveSource === "evo" && state.srActiveId) {
      switchView("tuning");
      loadCarForTuning(state.srActiveId);
    }
  });
  $("#sr-btn-jump-livery").addEventListener("click", () => {
    if (state.srActiveSource === "evo" && state.srActiveId) {
      switchView("livery");
      loadCarForLivery(state.srActiveId);
    }
  });
  $("#sr-btn-jump-convert").addEventListener("click", () => {
    if (state.srActiveSource === "ac1" && state.srActiveId) {
      const car = state.ac1Cars.find((c) => c.id === state.srActiveId);
      if (car) {
        state.selectedCarPaths.clear();
        state.selectedCarPaths.add(car.path);
        renderAc1CarList();
        updateCarSelectionUI(car);
        switchView("cars");
      }
    }
  });
  $("#btn-car-preview-3d").addEventListener("click", () => {
    const c = state.primarySelectedAc1Car;
    if (c && c.path) openInShowroom("ac1", c.id || c.path);
  });
  $("#btn-tune-showroom").addEventListener("click", () => {
    if (state.activeTuneModId) openInShowroom("evo", state.activeTuneModId);
  });
  $("#btn-liv-showroom").addEventListener("click", () => {
    if (state.activeLivModId) openInShowroom("evo", state.activeLivModId, true);
  });

  /* ==================== TOPBAR OS ACTIONS ==================== */
  $("#btn-open-mods").addEventListener("click", () => api("/api/actions/open-mods", { method: "POST" }).catch((e) => toast(e.message, "err")));
  $("#btn-open-sdk").addEventListener("click", () => api("/api/actions/open-sdk", { method: "POST" }).then(() => toast("正在启动官方 SDK Editor", "ok")).catch((e) => toast(e.message, "err")));
  $("#btn-launch-evo").addEventListener("click", () => api("/api/actions/launch-evo", { method: "POST" }).then(() => toast("正在启动 Assetto Corsa EVO", "ok")).catch((e) => toast(e.message, "err")));

  function escapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  window.addEventListener("resize", () => {
    if (state.view === "tuning" && state.activeTuneData) drawDynoCanvas();
    if (state.view === "tracks" && state.lastTrackSpline) drawTrackMapCanvas(state.lastTrackSpline);
  });

  // Keep backend alive across Edge multi-process handoffs & cleanly notify on window close
  setInterval(() => {
    fetch("/api/ping", { method: "POST", keepalive: true }).catch(() => {});
  }, 2500);
  window.addEventListener("pagehide", () => {
    try { navigator.sendBeacon("/api/bye", "{}"); } catch (_) {}
  });

  boot();
})();
