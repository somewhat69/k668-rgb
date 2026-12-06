(() => {
  const PHOTO_W = 650;
  const PHOTO_H = 188;

  const state = {
    full: null,
    activeTab: "lighting",
    lightingView: "hw", // 'hw' or 'live'
    hwSelectedMode: 1,
    hwColorSlot: 0,
    cmCanvas: {},
    selectedMacroId: null,
    draftMacro: null,
    remapLayer: "normal",
    selectedKeyId: null,
    isPainting: false,
    wasRecording: false,
    captureTarget: null, // 'remap' or 'macro_trigger'
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function toast(msg, isError = false) {
    const el = $("#toast");
    el.textContent = msg;
    el.style.borderColor = isError ? "#ef4444" : "#22c55e";
    el.classList.add("show");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.remove("show"), 2600);
  }

  function debounce(fn, wait = 140) {
    let timer = null;
    return (...args) => {
      clearTimeout(timer);
      timer = setTimeout(() => fn(...args), wait);
    };
  }

  async function api(url, method = "GET", body = null) {
    const opts = { method, headers: {} };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    const data = await res.json();
    if (!res.ok || data.error) {
      throw new Error(data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  // ---- Interactive Keyboard Map ----
  function renderKeyboardDeck() {
    const board = $("#kbd-board");
    const layout = state.full?.layout || [];
    if (!board.children.length && layout.length) {
      layout.forEach((k) => {
        const btn = document.createElement("div");
        btn.className = "key-cap";
        btn.dataset.keyId = k.id;
        btn.dataset.matrix = String(k.matrix_idx);
        btn.style.left = `${(k.x / PHOTO_W) * 100}%`;
        btn.style.top = `${(k.y / PHOTO_H) * 100}%`;
        btn.style.width = `${(k.w / PHOTO_W) * 100}%`;
        btn.style.height = `${(k.h / PHOTO_H) * 100}%`;
        btn.innerHTML = `<span class="key-lbl">${escapeHtml(k.label)}</span><span class="key-sub"></span>`;
        btn.addEventListener("mousedown", (e) => {
          e.preventDefault();
          state.isPainting = true;
          handleKeyInteraction(k);
        });
        btn.addEventListener("mouseenter", () => {
          showKeyTooltip(k);
          if (state.isPainting && state.activeTab === "lighting") {
            handleKeyPaintOnly(k);
          }
        });
        btn.addEventListener("mouseleave", () => $("#kbd-tooltip").classList.add("hidden"));
        board.appendChild(btn);
      });
      window.addEventListener("mouseup", () => { state.isPainting = false; });
    }
    refreshKeyCapsVisuals();
  }

  function showKeyTooltip(k) {
    const hk = (state.full?.hardware?.keys || []).find((x) => x.id === k.id);
    if (!hk) return;
    const tip = $("#kbd-tooltip");
    const norm = hk.normal?.label || k.label;
    const fn = hk.fn && hk.fn.code !== 0 ? hk.fn.label : "None (Free — click to add on Fn Layer!)";
    tip.textContent = `${k.label}  ·  Normal Press: ${norm}  ·  Holding Fn + ${k.label}: ${fn}`;
    tip.classList.remove("hidden");
  }

  function refreshKeyCapsVisuals() {
    const hwKeys = state.full?.hardware?.keys || [];
    const byId = Object.fromEntries(hwKeys.map((k) => [k.id, k]));
    const livePreview = state.full?.live?.preview || {};
    const livePaint = state.full?.live?.config?.per_key || {};
    const liveCfg = state.full?.live?.config || {};

    $$(".key-cap").forEach((el) => {
      const kid = el.dataset.keyId;
      const mtx = Number(el.dataset.matrix);
      const hk = byId[kid];
      const sub = el.querySelector(".key-sub");

      const hasFn = hk && hk.fn && hk.fn.code !== 0;
      const isFnMacro = hk && hk.fn && /^F1[3-9]|^F2[0-4]$/.test(hk.fn.label || "");

      el.classList.toggle("selected", kid === state.selectedKeyId);
      el.classList.toggle("has-fn", Boolean(hasFn));
      el.classList.toggle("fn-macro", Boolean(isFnMacro));
      el.classList.toggle("remapped", hk && hk.normal.code !== hk.default_code);

      if (state.activeTab === "remap" && hk) {
        const layerObj = state.remapLayer === "fn" ? hk.fn : hk.normal;
        sub.textContent = layerObj && layerObj.code !== 0 ? layerObj.label : "";
      } else {
        sub.textContent = "";
      }

      let colHex = "";
      if (state.activeTab === "lighting" && state.lightingView === "live") {
        colHex = livePreview[kid] || (liveCfg.effect === "static_paint" ? livePaint[kid] : "") || "";
      } else if (state.activeTab === "lighting" && state.lightingView === "hw") {
        if (state.hwSelectedMode === 21 || Object.keys(state.cmCanvas).length) {
          colHex = state.cmCanvas[mtx] || "";
        } else {
          const pal = state.full?.hardware?.palettes?.[String(state.hwSelectedMode)];
          const ms = state.full?.hardware?.lighting?.modes?.[String(state.hwSelectedMode)];
          if (pal && ms) colHex = ms.rainbow ? "" : (pal[state.hwColorSlot || 0] || "");
        }
      } else if (state.activeTab === "shortcuts" && livePreview[kid]) {
        colHex = livePreview[kid];
      }

      if (colHex && colHex !== "#000000") {
        el.style.background = `linear-gradient(180deg, ${colHex}55, ${colHex}22)`;
        el.style.borderColor = colHex;
      } else {
        el.style.background = "";
        el.style.borderColor = "";
      }
    });
  }

  async function handleKeyInteraction(k) {
    if (state.activeTab === "lighting") {
      if (state.lightingView === "live") {
        await api("/api/live/keypress", "POST", { key_id: k.id }).catch(() => {});
        if (state.full?.live?.config?.effect === "static_paint") {
          const hex = $("#live-paint-brush").value;
          const res = await api("/api/live/paint", "POST", { colors: { [k.id]: hex }, switch_to_paint: true });
          state.full.live = res.live;
          refreshKeyCapsVisuals();
        }
      } else {
        state.cmCanvas[k.matrix_idx] = $("#cm-brush").value;
        refreshKeyCapsVisuals();
      }
    } else if (state.activeTab === "remap") {
      state.selectedKeyId = k.id;
      renderRemapSelected();
      refreshKeyCapsVisuals();
    } else if (state.activeTab === "macros") {
      $("#m-trigger").value = k.id;
      toast(`Macro trigger set to ${k.label}`);
    }
  }

  async function handleKeyPaintOnly(k) {
    if (state.activeTab !== "lighting") return;
    if (state.lightingView === "live" && state.full?.live?.config?.effect === "static_paint") {
      const hex = $("#live-paint-brush").value;
      const res = await api("/api/live/paint", "POST", { colors: { [k.id]: hex }, switch_to_paint: true });
      state.full.live = res.live;
      refreshKeyCapsVisuals();
    } else if (state.lightingView === "hw") {
      state.cmCanvas[k.matrix_idx] = $("#cm-brush").value;
      refreshKeyCapsVisuals();
    }
  }

  // ---- Top Navigation ----
  function switchTab(tabId) {
    $$(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabId));
    $$(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabId}`));
    state.activeTab = tabId;
    const guides = {
      lighting: ["Lighting", "Click any Quick Scene or effect below — updates apply straight away."],
      remap: ["Keys & Fn Layer", "Click any key on the keyboard above to edit its Normal press or add an Fn+Key action (up to 48 Fn keys!)."],
      macros: ["Macros", "Pick a template, click a trigger key on the keyboard above, and save!"],
      shortcuts: ["Shortcut Glow", "Enable Live Stream in Lighting to see keys highlight automatically as you hold Ctrl / Alt / Win."],
      backups: ["Safe Backups", "Your keyboard is backed up automatically before every change."],
    };
    const [badge, msg] = guides[tabId] || ["Tip", ""];
    $("#deck-step-badge").textContent = badge;
    $("#deck-hint").textContent = msg;
    refreshKeyCapsVisuals();
  }
  $$(".tab").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));

  // ---- Lighting Controls ----
  function setLightingView(view) {
    state.lightingView = view;
    $("#light-mode-hw").classList.toggle("active", view === "hw");
    $("#light-mode-live").classList.toggle("active", view === "live");
    $("#light-panel-hw").classList.toggle("hidden", view !== "hw");
    $("#light-panel-live").classList.toggle("hidden", view !== "live");
    refreshKeyCapsVisuals();
  }

  $("#light-mode-hw").addEventListener("click", async () => {
    setLightingView("hw");
    if (state.full?.live?.config?.enabled) {
      await pushLivePatch({ enabled: false });
      toast("Switched back to On-Board Memory");
    }
  });
  $("#light-mode-live").addEventListener("click", async () => {
    setLightingView("live");
    if (!state.full?.live?.config?.enabled) {
      await pushLivePatch({ enabled: true });
      toast("Live Studio stream enabled!");
    }
  });

  // Quick 1-click Scenes
  $$("[data-scene]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const sc = btn.dataset.scene;
      try {
        if (sc === "rainbow") {
          setLightingView("hw");
          await applyHwMode({ hw: 13, speed: 3, brightness: 4, rainbow: true });
        } else if (sc === "crimson") {
          setLightingView("hw");
          await applyHwMode({ hw: 1, brightness: 4, color: 0, rainbow: false });
        } else if (sc === "white") {
          setLightingView("hw");
          await applyHwMode({ hw: 1, brightness: 4, color: 6, rainbow: false });
        } else if (sc === "off") {
          setLightingView("hw");
          await applyHwMode({ hw: 0 });
        } else if (sc === "ripple") {
          setLightingView("live");
          await pushLivePatch({ enabled: true, effect: "ocean", reactive_mode: "ripple", reactive_rainbow: true, brightness: 0.9 });
          renderLiveTab();
        } else if (sc === "gaming") {
          setLightingView("live");
          await pushLivePatch({
            enabled: true, effect: "static_paint", reactive_mode: "highlight",
            per_key: { w: "#ff2e4c", a: "#ff2e4c", s: "#ff2e4c", d: "#ff2e4c", space: "#00d2ff", lshift: "#00d2ff", m1: "#f59e0b", m2: "#f59e0b", m3: "#f59e0b", m4: "#f59e0b" },
          });
          renderLiveTab();
        }
        toast(`Scene '${btn.textContent.trim()}' active!`);
      } catch (e) { toast(e.message, true); }
    });
  });

  async function applyHwMode(override = null) {
    const colors = $$("#hw-palette-row input[type=color]").map((i) => i.value);
    const body = override ? { ...override, pause_live: true } : {
      hw: state.hwSelectedMode,
      speed: Number($("#hw-speed").value),
      brightness: Number($("#hw-bright").value),
      color: state.hwColorSlot,
      rainbow: $("#hw-rainbow").checked,
      palette: colors,
      pause_live: true,
    };
    const res = await api("/api/hw/mode", "POST", body);
    state.full.hardware = res.hardware;
    state.full.live = res.live;
    state.hwSelectedMode = res.hardware.lighting.active_hw;
    renderHwTab();
    renderLiveTab();
    refreshKeyCapsVisuals();
  }
  const applyHwDebounced = debounce(() => applyHwMode().catch((e) => toast(e.message, true)), 160);

  function renderHwTab() {
    const modes = state.full.led_modes || [];
    const lighting = state.full.hardware?.lighting;
    if (lighting && !renderHwTab._init) {
      state.hwSelectedMode = lighting.active_hw;
      state.lightingView = state.full.live?.config?.enabled ? "live" : "hw";
      setLightingView(state.lightingView);
      renderHwTab._init = true;
    }

    const grid = $("#hw-modes-grid");
    grid.innerHTML = "";
    modes.forEach((m) => {
      const btn = document.createElement("button");
      btn.className = "mode-btn" + (m.hw === state.hwSelectedMode ? " active" : "");
      btn.textContent = m.name;
      btn.onclick = () => {
        state.hwSelectedMode = m.hw;
        renderHwTab();
        applyHwDebounced();
      };
      grid.appendChild(btn);
    });

    const ms = lighting?.modes?.[String(state.hwSelectedMode)] || { speed: 2, brightness: 4, color: 0, rainbow: 1 };
    $("#hw-speed").value = ms.speed ?? 2;
    $("#hw-speed-val").textContent = String(ms.speed ?? 2);
    $("#hw-bright").value = ms.brightness ?? 4;
    $("#hw-bright-val").textContent = String(ms.brightness ?? 4);
    $("#hw-rainbow").checked = Boolean(ms.rainbow);
    state.hwColorSlot = ms.color ?? 0;

    const palRow = $("#hw-palette-row");
    palRow.innerHTML = "";
    const pal = state.full.hardware?.palettes?.[String(state.hwSelectedMode)] || [
      "#FF0000", "#00FF00", "#0000FF", "#FFFF00", "#FF00FF", "#00FFFF", "#FFFFFF",
    ];
    pal.forEach((hex, idx) => {
      const card = document.createElement("div");
      card.className = "swatch-card" + (idx === state.hwColorSlot ? " active" : "");
      card.innerHTML = `<span class="muted">Color ${idx + 1}</span><input type="color" value="${hex}" />`;
      card.onclick = (ev) => {
        if (ev.target.tagName !== "INPUT") {
          state.hwColorSlot = idx;
          $("#hw-rainbow").checked = false;
          renderHwPaletteSelectionOnly();
          applyHwDebounced();
        }
      };
      card.querySelector("input").addEventListener("change", () => {
        state.hwColorSlot = idx;
        $("#hw-rainbow").checked = false;
        renderHwPaletteSelectionOnly();
        applyHwDebounced();
      });
      palRow.appendChild(card);
    });
  }

  function renderHwPaletteSelectionOnly() {
    $$("#hw-palette-row .swatch-card").forEach((c, idx) => c.classList.toggle("active", idx === state.hwColorSlot));
  }

  $("#hw-speed").addEventListener("input", (e) => { $("#hw-speed-val").textContent = e.target.value; applyHwDebounced(); });
  $("#hw-bright").addEventListener("input", (e) => { $("#hw-bright-val").textContent = e.target.value; applyHwDebounced(); });
  $("#hw-rainbow").addEventListener("change", applyHwDebounced);
  $("#btn-hw-apply").addEventListener("click", () => applyHwMode().then(() => toast("Lighting saved to keyboard!")).catch((e) => toast(e.message, true)));
  $("#btn-hw-save-palette").addEventListener("click", async () => {
    try {
      const colors = $$("#hw-palette-row input[type=color]").map((i) => i.value);
      const res = await api("/api/hw/palette", "POST", { hw: state.hwSelectedMode, colors });
      state.full.hardware = res.hardware;
      toast("Custom color palette saved!");
    } catch (e) { toast(e.message, true); }
  });

  $("#btn-cm-load").addEventListener("click", () => {
    const slot = $("#cm-slot").value;
    state.cmCanvas = { ...(state.full?.hardware?.custom_presets?.[slot] || {}) };
    refreshKeyCapsVisuals();
    toast(`Loaded Custom Slot ${slot}`);
  });
  $("#btn-cm-clear").addEventListener("click", () => { state.cmCanvas = {}; refreshKeyCapsVisuals(); });
  $("#btn-cm-save").addEventListener("click", async () => {
    try {
      const preset = Number($("#cm-slot").value);
      const res = await api("/api/hw/custom", "POST", { preset, colors: state.cmCanvas, activate: true });
      state.full.hardware = res.hardware;
      state.hwSelectedMode = 21;
      renderHwTab();
      refreshKeyCapsVisuals();
      toast(`Custom Slot ${preset} saved & activated!`);
    } catch (e) { toast(e.message, true); }
  });

  // ---- Live Studio & Shortcut Glow ----
  function renderLiveTab() {
    const cfg = state.full.live.config;
    const effSel = $("#live-effect");
    if (!effSel.options.length) state.full.live_catalog.forEach((e) => effSel.add(new Option(e.name, e.id)));
    const rSel = $("#live-reactive");
    if (!rSel.options.length) state.full.reactive_catalog.forEach((r) => rSel.add(new Option(r.name, r.id)));

    $("#live-enabled").checked = Boolean(cfg.enabled);
    effSel.value = cfg.effect;
    rSel.value = cfg.reactive_mode;
    $("#live-c1").value = cfg.color1;
    $("#live-c2").value = cfg.color2;
    $("#live-speed").value = cfg.speed;
    $("#live-speed-val").textContent = Number(cfg.speed).toFixed(2);
    $("#live-bright").value = cfg.brightness;
    $("#live-bright-val").textContent = `${Math.round(cfg.brightness * 100)}%`;
    $("#live-rdur").value = cfg.reactive_duration;
    $("#live-rdur-val").textContent = `${Number(cfg.reactive_duration).toFixed(2)}s`;
    $("#live-fps").value = cfg.fps;
    $("#live-fps-val").textContent = `${cfg.fps} FPS`;
    $("#live-react-rainbow").checked = Boolean(cfg.reactive_rainbow);
    $("#live-rcolor").value = cfg.reactive_color;

    $("#sc-enabled").checked = Boolean(cfg.shortcut_highlighting);
    $("#sc-dim").value = cfg.shortcut_dim_bg;
    $("#sc-dim-val").textContent = `${Math.round(cfg.shortcut_dim_bg * 100)}%`;

    const rulesBox = $("#sc-rules-list");
    rulesBox.innerHTML = "";
    (cfg.shortcut_rules || []).forEach((rule, idx) => {
      const div = document.createElement("div");
      div.className = "rule-card";
      div.innerHTML = `
        <div class="row-inline space-between wrap-gap">
          <label class="checkbox-lbl"><input type="checkbox" class="r-en" ${rule.enabled ? "checked" : ""} />
            <input type="text" class="r-name" value="${escapeAttr(rule.name)}" style="width:180px;" />
          </label>
          <div class="row-inline">
            <input type="color" class="r-col" value="${escapeAttr(rule.color || "#00E5FF")}" />
            <button class="btn btn-danger btn-sm r-del">Delete</button>
          </div>
        </div>
        <div class="grid-form">
          <label>When Using App (optional)<input type="text" class="r-app" value="${escapeAttr(rule.app_pattern || "")}" placeholder="e.g. code|chrome (blank = all)" /></label>
          <label>When Holding Modifier<input type="text" class="r-mods" value="${escapeAttr((rule.modifiers || []).join(","))}" placeholder="ctrl,shift,alt,win" /></label>
          <label>Keys to Light Up<input type="text" class="r-keys" value="${escapeAttr((rule.keys || []).join(","))}" placeholder="c,v,x,z,f5" /></label>
        </div>`;
      const commit = async () => {
        const updated = [...state.full.live.config.shortcut_rules];
        updated[idx] = {
          id: rule.id || `rule_${idx}`,
          enabled: div.querySelector(".r-en").checked,
          name: div.querySelector(".r-name").value,
          color: div.querySelector(".r-col").value,
          app_pattern: div.querySelector(".r-app").value,
          modifiers: div.querySelector(".r-mods").value.split(",").map((s) => s.trim()).filter(Boolean),
          keys: div.querySelector(".r-keys").value.split(",").map((s) => s.trim().toLowerCase()).filter(Boolean),
        };
        await pushLivePatch({ shortcut_rules: updated });
        toast("Shortcut rule updated");
      };
      div.querySelector(".r-en").onchange = commit;
      div.querySelector(".r-col").onchange = commit;
      [".r-name", ".r-app", ".r-mods", ".r-keys"].forEach((s) => { div.querySelector(s).onchange = commit; });
      div.querySelector(".r-del").onclick = async () => {
        const updated = state.full.live.config.shortcut_rules.filter((_, i) => i !== idx);
        await pushLivePatch({ shortcut_rules: updated });
        renderLiveTab();
      };
      rulesBox.appendChild(div);
    });
  }

  async function pushLivePatch(patch) {
    try {
      const res = await api("/api/live/config", "POST", patch);
      state.full.live = res.live;
      refreshKeyCapsVisuals();
    } catch (e) { toast(e.message, true); }
  }

  $("#live-enabled").addEventListener("change", (e) => pushLivePatch({ enabled: e.target.checked }));
  $("#live-effect").addEventListener("change", (e) => pushLivePatch({ effect: e.target.value }));
  $("#live-reactive").addEventListener("change", (e) => pushLivePatch({ reactive_mode: e.target.value }));
  $("#live-c1").addEventListener("input", (e) => pushLivePatch({ color1: e.target.value }));
  $("#live-c2").addEventListener("input", (e) => pushLivePatch({ color2: e.target.value }));
  $("#live-speed").addEventListener("input", (e) => { $("#live-speed-val").textContent = Number(e.target.value).toFixed(2); pushLivePatch({ speed: Number(e.target.value) }); });
  $("#live-bright").addEventListener("input", (e) => { $("#live-bright-val").textContent = `${Math.round(e.target.value * 100)}%`; pushLivePatch({ brightness: Number(e.target.value) }); });
  $("#live-rdur").addEventListener("input", (e) => { $("#live-rdur-val").textContent = `${Number(e.target.value).toFixed(2)}s`; pushLivePatch({ reactive_duration: Number(e.target.value) }); });
  $("#live-fps").addEventListener("input", (e) => { $("#live-fps-val").textContent = `${e.target.value} FPS`; pushLivePatch({ fps: Number(e.target.value) }); });
  $("#live-react-rainbow").addEventListener("change", (e) => pushLivePatch({ reactive_rainbow: e.target.checked }));
  $("#live-rcolor").addEventListener("input", (e) => pushLivePatch({ reactive_color: e.target.value }));
  $("#sc-enabled").addEventListener("change", (e) => pushLivePatch({ shortcut_highlighting: e.target.checked }));
  $("#sc-dim").addEventListener("input", (e) => { $("#sc-dim-val").textContent = `${Math.round(e.target.value * 100)}%`; pushLivePatch({ shortcut_dim_bg: Number(e.target.value) }); });
  $("#btn-live-test-ripple").addEventListener("click", () => api("/api/live/keypress", "POST", { key_id: "g" }).catch(() => {}));

  async function paintCluster(keys) {
    const col = $("#live-paint-brush").value;
    const colors = Object.fromEntries(keys.map((k) => [k, col]));
    const res = await api("/api/live/paint", "POST", { colors, switch_to_paint: true });
    state.full.live = res.live;
    renderLiveTab();
    refreshKeyCapsVisuals();
  }
  $("#btn-paint-wasd").addEventListener("click", () => paintCluster(["w", "a", "s", "d"]));
  $("#btn-paint-arrows").addEventListener("click", () => paintCluster(["up", "down", "left", "right"]));
  $("#btn-paint-mkeys").addEventListener("click", () => paintCluster(["m1", "m2", "m3", "m4"]));
  $("#btn-paint-clear").addEventListener("click", () => pushLivePatch({ per_key: {} }));
  $("#btn-sc-add-rule").addEventListener("click", async () => {
    const updated = [...(state.full.live.config.shortcut_rules || []), {
      id: `rule_${Date.now()}`, name: "New App / Shortcut Glow", enabled: true,
      app_pattern: "", modifiers: ["ctrl"], color: "#22C55E", keys: ["a", "s", "d"],
    }];
    await pushLivePatch({ shortcut_rules: updated });
    renderLiveTab();
  });

  // ---- Keys & Fn Layer ----
  function renderRemapTab() {
    const fnSlots = state.full.hardware?.fn_slots || { used: 31, total: 48, free: 17 };
    $("#fn-capacity-badge").textContent = `${fnSlots.used} / ${fnSlots.total} hardware slots used (${fnSlots.free} free to add!)`;

    const sel = $("#remap-preset");
    if (!sel.options.length && state.full?.remap_catalog) {
      const cat = state.full.remap_catalog;
      [
        ["Macro Triggers (F13–F24)", cat.f13_f24],
        ["Media & Windows Actions", cat.media],
        ["Mouse Actions", cat.mouse],
        ["Keyboard RGB & Fn Specials", cat.special],
        ["Standard Keys", cat.standard],
      ].forEach(([grpName, items]) => {
        const og = document.createElement("optgroup");
        og.label = grpName;
        items.forEach((it) => og.appendChild(new Option(it.label, it.spec)));
        sel.appendChild(og);
      });
    }
    renderRemapSelected();

    const ovBox = $("#remap-overrides-list");
    ovBox.innerHTML = "";
    const keys = state.full.hardware?.keys || [];
    const items = state.remapLayer === "fn"
      ? keys.filter((k) => k.fn && k.fn.code !== 0)
      : keys.filter((k) => k.normal.code !== k.default_code);

    if (!items.length) {
      ovBox.innerHTML = state.remapLayer === "fn"
        ? `<div class="muted">No Fn actions assigned yet. Click any key above to add one!</div>`
        : `<div class="muted">All Normal keys currently use factory defaults. Click any key above to customize.</div>`;
    } else {
      items.forEach((k) => {
        const label = state.remapLayer === "fn" ? `Fn + ${k.label} → ${k.fn.label}` : `${k.label} → ${k.normal.label}`;
        const row = document.createElement("div");
        row.className = "list-item";
        row.innerHTML = `<span><strong>${escapeHtml(label)}</strong></span><button class="btn btn-ghost btn-sm">Clear</button>`;
        row.onclick = (e) => {
          if (e.target.tagName === "BUTTON") return;
          state.selectedKeyId = k.id;
          renderRemapSelected();
          refreshKeyCapsVisuals();
        };
        row.querySelector("button").onclick = async () => {
          if (state.remapLayer === "fn") {
            const res = await api("/api/hw/fn_clear", "POST", { key_id: k.id });
            state.full.hardware = res.hardware;
          } else {
            const res = await api("/api/hw/keymap", "POST", { layer: "normal", bindings: { [k.id]: k.default_code } });
            state.full.hardware = res.hardware;
          }
          renderRemapTab();
          refreshKeyCapsVisuals();
          toast(`Cleared ${k.label}`);
        };
        ovBox.appendChild(row);
      });
    }
  }

  function renderRemapSelected() {
    const keys = state.full?.hardware?.keys || [];
    const hk = keys.find((k) => k.id === state.selectedKeyId);
    const isFn = state.remapLayer === "fn";
    $("#remap-panel-title").textContent = isFn ? "Edit Fn + Key Action" : "Edit Normal Key Press";
    $("#fn-macro-box").classList.toggle("hidden", !isFn || (hk && hk.id === "fn"));

    if (!hk) {
      $("#remap-key-label").textContent = "Click any key on the keyboard above";
      $("#remap-key-sub").textContent = isFn
        ? "Pick ANY key — free slots from the 48-key hardware Fn layer are allocated automatically!"
        : "Pick any key to assign shortcuts, media controls, F13–F24 macro triggers, or disable it.";
      $("#btn-fn-free-slot").classList.add("hidden");
      return;
    }

    if (isFn) {
      $("#remap-key-label").textContent = `Holding Fn + ${hk.label}`;
      if (hk.id === "fn") {
        $("#remap-key-sub").textContent = "The Fn key itself switches layers and cannot have an Fn-layer action.";
      } else if (hk.fn && hk.fn.code !== 0) {
        $("#remap-key-sub").textContent = `Currently runs: ${hk.fn.label} (Hardware Fn Slot #${hk.indirection_slot})`;
      } else {
        $("#remap-key-sub").textContent = hk.indirection_slot !== null
          ? `Slot #${hk.indirection_slot} ready — choose an action below!`
          : `No Fn action set yet — choosing an action automatically uses 1 free hardware Fn slot!`;
      }
      $("#btn-fn-free-slot").classList.toggle("hidden", hk.indirection_slot === null);
    } else {
      $("#remap-key-label").textContent = `Key: ${hk.label}`;
      $("#remap-key-sub").textContent = `Current: ${hk.normal.label} (Factory default: ${hk.default_code === hk.normal.code ? "Unchanged" : "Overridden"})`;
      $("#btn-fn-free-slot").classList.add("hidden");
    }
  }

  $("#layer-normal").addEventListener("click", () => {
    state.remapLayer = "normal";
    $("#layer-normal").classList.add("active");
    $("#layer-fn").classList.remove("active");
    renderRemapTab();
    refreshKeyCapsVisuals();
  });
  $("#layer-fn").addEventListener("click", () => {
    state.remapLayer = "fn";
    $("#layer-fn").classList.add("active");
    $("#layer-normal").classList.remove("active");
    renderRemapTab();
    refreshKeyCapsVisuals();
  });

  $$("[data-qbind]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!state.selectedKeyId) { toast("Click a key on the keyboard above first!", true); return; }
      $("#remap-custom-spec").value = btn.dataset.qbind;
      $("#btn-remap-apply").click();
    });
  });

  $("#btn-remap-apply").addEventListener("click", async () => {
    if (!state.selectedKeyId) { toast("Click a key on the keyboard above first!", true); return; }
    const spec = $("#remap-custom-spec").value.trim() || $("#remap-preset").value;
    try {
      const res = await api("/api/hw/keymap", "POST", { layer: state.remapLayer, bindings: { [state.selectedKeyId]: spec } });
      state.full.hardware = res.hardware;
      renderRemapTab();
      refreshKeyCapsVisuals();
      toast(`Saved: ${state.remapLayer === "fn" ? "Fn+" : ""}${state.selectedKeyId} → ${spec}`);
    } catch (e) { toast(e.message, true); }
  });

  $("#btn-fn-free-slot").addEventListener("click", async () => {
    if (!state.selectedKeyId) return;
    try {
      const res = await api("/api/hw/fn_clear", "POST", { key_id: state.selectedKeyId });
      state.full.hardware = res.hardware;
      renderRemapTab();
      refreshKeyCapsVisuals();
      toast(`Cleared Fn action and freed slot on ${state.selectedKeyId}!`);
    } catch (e) { toast(e.message, true); }
  });

  $("#btn-fn-make-macro").addEventListener("click", async () => {
    if (!state.selectedKeyId) { toast("Click any key on the keyboard above first!", true); return; }
    try {
      const res = await api("/api/hw/fn_macro", "POST", { key_id: state.selectedKeyId, create_macro: true });
      state.full.hardware = res.hardware;
      state.full.macros = res.macros;
      if (res.macro) {
        loadMacroIntoEditor(res.macro);
        renderMacrosTab();
        switchTab("macros");
      } else {
        renderRemapTab();
      }
      refreshKeyCapsVisuals();
      toast(`Linked Fn+${state.selectedKeyId.toUpperCase()} → Macro (${res.binding.trigger_key.toUpperCase()})!`);
    } catch (e) { toast(e.message, true); }
  });

  $("#btn-remap-reset-key").addEventListener("click", async () => {
    if (!state.selectedKeyId) return;
    const hk = state.full.hardware.keys.find((k) => k.id === state.selectedKeyId);
    if (!hk) return;
    const res = await api("/api/hw/keymap", "POST", { layer: "normal", bindings: { [hk.id]: hk.default_code } });
    state.full.hardware = res.hardware;
    renderRemapTab();
    refreshKeyCapsVisuals();
    toast(`Reset ${hk.label} back to default`);
  });

  // ---- Interactive Key / Shortcut Capture in Browser ----
  function mapBrowserKeyEventToSpec(e) {
    const k = e.key;
    const ignoreOnly = ["Control", "Shift", "Alt", "Meta"];
    if (ignoreOnly.includes(k)) return null;
    const special = {
      " ": "Space", Escape: "Esc", Enter: "Enter", Backspace: "Bksp", Tab: "Tab",
      Delete: "Del", Insert: "Ins", Home: "Home", End: "End", PageUp: "PgUp", PageDown: "PgDn",
      ArrowUp: "Up", ArrowDown: "Down", ArrowLeft: "Left", ArrowRight: "Right",
    };
    let main = special[k] || (k.length === 1 ? k.toUpperCase() : k);
    if (main === "`") main = "grave";
    const mods = [];
    if (e.ctrlKey) mods.push("Ctrl");
    if (e.shiftKey) mods.push("Shift");
    if (e.altKey) mods.push("Alt");
    if (e.metaKey) mods.push("Win");
    return mods.length ? `${mods.join("+")}+${main}` : main;
  }

  window.addEventListener("keydown", (e) => {
    if (!state.captureTarget) return;
    e.preventDefault();
    e.stopPropagation();
    const spec = mapBrowserKeyEventToSpec(e);
    if (!spec) return;
    if (state.captureTarget === "remap") {
      $("#remap-custom-spec").value = spec;
      $("#btn-capture-bind").textContent = "🎯 Press Key / Shortcut...";
      toast(`Captured shortcut: ${spec}`);
    } else if (state.captureTarget === "macro_trigger") {
      const parts = spec.split("+");
      const trigKey = parts[parts.length - 1].toLowerCase();
      const modSet = new Set(parts.slice(0, -1).map((m) => m.toLowerCase()));
      $("#m-trigger").value = trigKey;
      $$(".m-mod").forEach((cb) => { cb.checked = modSet.has(cb.value); });
      $("#btn-capture-trigger").textContent = "🎯 Press Key...";
      toast(`Captured macro trigger: ${spec}`);
    }
    state.captureTarget = null;
  }, true);

  $("#btn-capture-bind").addEventListener("click", () => {
    state.captureTarget = "remap";
    $("#btn-capture-bind").textContent = "Listening... Press any key/combo!";
  });
  $("#btn-capture-trigger").addEventListener("click", () => {
    state.captureTarget = "macro_trigger";
    $("#btn-capture-trigger").textContent = "Listening... Press trigger key!";
  });

  // ---- Macros Panel ----
  function renderMacrosTab() {
    const list = $("#macro-list");
    list.innerHTML = "";
    const macros = state.full.macros || [];
    if (!state.draftMacro && macros.length) loadMacroIntoEditor(macros[0]);

    macros.forEach((m) => {
      const div = document.createElement("div");
      div.className = "list-item" + (state.selectedMacroId === m.id ? " active" : "");
      div.innerHTML = `
        <div>
          <strong>${escapeHtml(m.name)}</strong>
          <div class="muted">${escapeHtml((m.trigger_key || "none").toUpperCase())} · ${escapeHtml(m.play_mode)} · ${m.enabled ? "Active" : "Paused"}</div>
        </div>
        <span class="chip">${m.steps.length} steps</span>`;
      div.onclick = () => { loadMacroIntoEditor(m); renderMacrosTab(); };
      list.appendChild(div);
    });
    renderMacroSteps();
  }

  function loadMacroIntoEditor(m) {
    state.selectedMacroId = m.id;
    state.draftMacro = JSON.parse(JSON.stringify(m));
    $("#m-name").value = m.name || "";
    $("#m-trigger").value = m.trigger_key || "";
    $("#m-playmode").value = m.play_mode || "once";
    $("#m-loops").value = m.loop_count || 1;
    $("#m-loops-wrap").classList.toggle("hidden", (m.play_mode || "once") !== "loop");
    $("#m-appfilter").value = m.app_filter || "";
    $("#m-enabled").checked = Boolean(m.enabled);
    $("#m-suppress").checked = Boolean(m.suppress_trigger);
    const mods = new Set(m.trigger_modifiers || []);
    $$(".m-mod").forEach((cb) => { cb.checked = mods.has(cb.value); });
    renderMacroSteps();
  }

  $("#m-playmode").addEventListener("change", (e) => {
    $("#m-loops-wrap").classList.toggle("hidden", e.target.value !== "loop");
  });

  const STEP_LABELS = {
    key_tap: "⌨️ Key/Combo",
    key_down: "⬇ Hold Key",
    key_up: "⬆ Release Key",
    delay: "⏱ Wait (ms)",
    text: "💬 Type Text",
    mouse_click: "🖱 Click",
    command: "🚀 App / URL",
  };

  function renderMacroSteps() {
    const box = $("#macro-steps");
    box.innerHTML = "";
    const steps = state.draftMacro?.steps || [];
    steps.forEach((s, idx) => {
      const row = document.createElement("div");
      row.className = "step-row";
      let fieldHtml = "";
      if (s.type === "delay") {
        fieldHtml = `<input type="number" class="s-ms" min="0" value="${s.ms}" style="width:90px;" /> ms`;
      } else if (s.type === "text") {
        fieldHtml = `<input type="text" class="s-text" value="${escapeAttr(s.text)}" placeholder="Text to type automatically" style="flex:1; min-width:180px;" />`;
      } else if (s.type === "command") {
        fieldHtml = `<input type="text" class="s-cmd" value="${escapeAttr(s.command)}" placeholder="https://... or notepad.exe" style="flex:1; min-width:180px;" />`;
      } else if (s.type.startsWith("mouse")) {
        fieldHtml = `<select class="s-btn">
          <option value="left" ${s.button==="left"?"selected":""}>Left Button</option>
          <option value="right" ${s.button==="right"?"selected":""}>Right Button</option>
          <option value="middle" ${s.button==="middle"?"selected":""}>Middle Button</option>
        </select>`;
      } else {
        fieldHtml = `<input type="text" class="s-key" value="${escapeAttr(s.key)}" placeholder="e.g. Ctrl+C, enter, a" style="width:160px;" />`;
      }
      row.innerHTML = `
        <span class="step-badge">${STEP_LABELS[s.type] || escapeHtml(s.type)}</span>
        ${fieldHtml}
        <button class="btn btn-ghost btn-sm s-up" title="Move Up">↑</button>
        <button class="btn btn-ghost btn-sm s-down" title="Move Down">↓</button>
        <button class="btn btn-danger btn-sm s-del" title="Remove">✕</button>`;

      const msEl = row.querySelector(".s-ms"); if (msEl) msEl.oninput = () => { s.ms = Number(msEl.value); };
      const txtEl = row.querySelector(".s-text"); if (txtEl) txtEl.oninput = () => { s.text = txtEl.value; };
      const cmdEl = row.querySelector(".s-cmd"); if (cmdEl) cmdEl.oninput = () => { s.command = cmdEl.value; };
      const btnEl = row.querySelector(".s-btn"); if (btnEl) btnEl.onchange = () => { s.button = btnEl.value; };
      const keyEl = row.querySelector(".s-key"); if (keyEl) keyEl.oninput = () => { s.key = keyEl.value; };
      row.querySelector(".s-up").onclick = () => { if (idx > 0) { [steps[idx - 1], steps[idx]] = [steps[idx], steps[idx - 1]]; renderMacroSteps(); } };
      row.querySelector(".s-down").onclick = () => { if (idx < steps.length - 1) { [steps[idx + 1], steps[idx]] = [steps[idx], steps[idx + 1]]; renderMacroSteps(); } };
      row.querySelector(".s-del").onclick = () => { steps.splice(idx, 1); renderMacroSteps(); };
      box.appendChild(row);
    });
  }

  $$("[data-add-step]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (!state.draftMacro) $("#btn-macro-new").click();
      const t = btn.dataset.addStep;
      const defaults = { key_tap: { key: "Ctrl+C" }, key_down: { key: "lshift" }, key_up: { key: "lshift" }, delay: { ms: 50 }, text: { text: "" }, mouse_click: { button: "left" }, command: { command: "https://google.com" } };
      state.draftMacro.steps.push({ type: t, ...defaults[t] });
      renderMacroSteps();
    });
  });

  // 1-Click Friendly Macro Templates
  const TEMPLATES = {
    text: { name: "Quick Text Snippet", play_mode: "once", steps: [{ type: "text", text: "Hello from Redragon K668!" }, { type: "key_tap", key: "enter" }] },
    combo: { name: "Quick Hotkey Combo", play_mode: "once", steps: [{ type: "key_tap", key: "Ctrl+Shift+T" }] },
    clicker: { name: "Rapid Left Clicker (Hold)", play_mode: "while_held", steps: [{ type: "mouse_click", button: "left" }, { type: "delay", ms: 40 }] },
    url: { name: "Launch Website / App", play_mode: "once", steps: [{ type: "command", command: "https://github.com" }] },
  };
  $$("[data-tpl]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tpl = TEMPLATES[btn.dataset.tpl];
      if (!tpl) return;
      loadMacroIntoEditor({
        id: `m_${Date.now().toString(36)}`,
        enabled: true, trigger_key: "f13", trigger_modifiers: [], app_filter: "", loop_count: 1, suppress_trigger: true,
        ...JSON.parse(JSON.stringify(tpl)),
      });
      renderMacrosTab();
      toast(`Loaded template: ${tpl.name}`);
    });
  });

  $$(".trig-quick").forEach((btn) => {
    btn.addEventListener("click", () => { $("#m-trigger").value = btn.dataset.trig; toast(`Trigger set to ${btn.textContent}`); });
  });

  $("#btn-macro-new").addEventListener("click", () => {
    loadMacroIntoEditor({
      id: `m_${Date.now().toString(36)}`, name: "New Macro", enabled: true,
      trigger_key: "f13", trigger_modifiers: [], app_filter: "", play_mode: "once", loop_count: 1, suppress_trigger: true,
      steps: [{ type: "key_tap", key: "Ctrl+C" }],
    });
    renderMacrosTab();
  });

  $("#btn-macro-save").addEventListener("click", async () => {
    try {
      const payload = {
        id: state.draftMacro?.id || "",
        name: $("#m-name").value,
        trigger_key: $("#m-trigger").value,
        trigger_modifiers: $$(".m-mod").filter((c) => c.checked).map((c) => c.value),
        app_filter: $("#m-appfilter").value,
        play_mode: $("#m-playmode").value,
        loop_count: Number($("#m-loops").value),
        enabled: $("#m-enabled").checked,
        suppress_trigger: $("#m-suppress").checked,
        steps: state.draftMacro?.steps || [],
      };
      const res = await api("/api/macros/upsert", "POST", payload);
      state.full.macros = res.macros;
      loadMacroIntoEditor(res.macro);
      renderMacrosTab();
      toast("Macro saved & ready!");
    } catch (e) { toast(e.message, true); }
  });

  $("#btn-macro-delete").addEventListener("click", async () => {
    if (!state.selectedMacroId) return;
    const res = await api("/api/macros/delete", "POST", { id: state.selectedMacroId });
    state.full.macros = res.macros;
    state.draftMacro = null;
    state.selectedMacroId = null;
    renderMacrosTab();
    toast("Macro deleted");
  });

  $("#btn-macro-run").addEventListener("click", async () => {
    if (!state.selectedMacroId) return;
    await api("/api/macros/run", "POST", { id: state.selectedMacroId });
    toast("Running macro!");
  });

  $("#btn-rec-start").addEventListener("click", async () => {
    await api("/api/macros/record", "POST", { action: "start", include_mouse: $("#rec-mouse").checked, stop_key: "esc" });
    $("#btn-rec-start").disabled = true;
    $("#btn-rec-stop").disabled = false;
    $("#rec-status").textContent = "Recording... type now (press Esc when finished).";
  });
  $("#btn-rec-stop").addEventListener("click", async () => {
    const res = await api("/api/macros/record", "POST", { action: "stop" });
    $("#btn-rec-start").disabled = false;
    $("#btn-rec-stop").disabled = true;
    $("#rec-status").textContent = `Added ${res.steps.length} recorded steps.`;
    if (!state.draftMacro) $("#btn-macro-new").click();
    state.draftMacro.steps.push(...res.steps);
    renderMacroSteps();
  });

  async function setMKeys(action) {
    const res = await api("/api/hw/keymap/m_keys", "POST", { action });
    state.full.hardware = res.hardware;
    renderRemapTab();
    refreshKeyCapsVisuals();
    toast(action === "f13_f16" ? "M1–M4 unlocked for Macros (F13–F16)!" : "M1–M4 restored to factory defaults");
  }
  $("#btn-m-f13").addEventListener("click", () => setMKeys("f13_f16").catch((e) => toast(e.message, true)));
  $("#btn-m-factory").addEventListener("click", () => setMKeys("factory").catch((e) => toast(e.message, true)));
  $("#btn-remap-m-f13").addEventListener("click", () => setMKeys("f13_f16").catch((e) => toast(e.message, true)));
  $("#btn-remap-m-factory").addEventListener("click", () => setMKeys("factory").catch((e) => toast(e.message, true)));

  // ---- Profiles & Backups ----
  function renderProfilesTab() {
    const pBox = $("#profiles-list");
    pBox.innerHTML = "";
    (state.full.profiles || []).forEach((p) => {
      const row = document.createElement("div");
      row.className = "list-item";
      row.innerHTML = `<span><strong>${escapeHtml(p.name)}</strong> <span class="muted">${p.created_utc}</span></span>
        <div class="row-inline"><button class="btn btn-primary btn-sm p-apply">Load</button><button class="btn btn-danger btn-sm p-del">Delete</button></div>`;
      row.querySelector(".p-apply").onclick = async () => {
        const res = await api("/api/profiles/apply", "POST", { name: p.name });
        state.full = res.state;
        renderAll();
        toast(`Loaded profile '${p.name}'`);
      };
      row.querySelector(".p-del").onclick = async () => {
        const res = await api("/api/profiles/delete", "POST", { name: p.name });
        state.full.profiles = res.profiles;
        renderProfilesTab();
      };
      pBox.appendChild(row);
    });

    const bBox = $("#backups-list");
    bBox.innerHTML = "";
    (state.full.backups || []).forEach((b) => {
      const row = document.createElement("div");
      row.className = "list-item";
      row.innerHTML = `<span><strong>${escapeHtml(b.tag || "backup")}</strong> <span class="muted">${b.created_utc}</span></span>
        <button class="btn btn-secondary btn-sm">Restore</button>`;
      row.querySelector("button").onclick = async () => {
        const res = await api("/api/hw/restore", "POST", { path: b.path });
        state.full.hardware = res.hardware;
        renderAll();
        toast("Keyboard flash restored cleanly!");
      };
      bBox.appendChild(row);
    });

    $("#diag-box").textContent = JSON.stringify({
      device: state.full.hardware?.device,
      password_hex: state.full.hardware?.password_hex,
      lighting: state.full.hardware?.lighting?.active_name,
      fn_slots: state.full.hardware?.fn_slots,
      direct_stats: state.full.hardware?.direct_stats,
      hooks_running: state.full.hooks_running,
    }, null, 2);
  }

  $("#btn-prof-save").addEventListener("click", async () => {
    try {
      const res = await api("/api/profiles/save", "POST", { name: $("#prof-name").value });
      state.full.profiles = res.profiles;
      $("#prof-name").value = "";
      renderProfilesTab();
      toast("Profile saved!");
    } catch (e) { toast(e.message, true); }
  });
  $("#btn-backup-now").addEventListener("click", async () => {
    const res = await api("/api/hw/backup", "POST", { tag: "manual" });
    state.full.backups = res.backups;
    renderProfilesTab();
    toast("Backup snapshot saved!");
  });

  // ---- Header Status & Polling ----
  $("#btn-panic").addEventListener("click", () => {
    api("/api/macros/stop", "POST", {}).then(() => toast("Stopped all active macros")).catch(() => {});
  });
  $("#btn-reconnect").addEventListener("click", () => loadFullState(true));

  function updateStatusPills(previewData) {
    const connected = previewData ? previewData.connected : state.full.connected;
    const live = previewData ? previewData.live : state.full.live;
    const connEl = $("#pill-conn");
    connEl.textContent = connected ? "● K668 Connected" : "○ Disconnected";
    connEl.className = "pill " + (connected ? "pill-ok" : "pill-warn");

    const mods = (live?.active_modifiers || []).join("+");
    const app = live?.active_app || "—";
    $("#pill-app").textContent = mods ? `[${mods.toUpperCase()}] ${app}` : `App: ${app}`;
  }

  function renderAll() {
    if (!state.full) return;
    renderKeyboardDeck();
    renderHwTab();
    renderLiveTab();
    renderRemapTab();
    renderMacrosTab();
    renderProfilesTab();
    updateStatusPills(null);
  }

  async function loadFullState(refresh = false) {
    try {
      state.full = await api(`/api/state${refresh ? "?refresh=1" : ""}`);
      renderAll();
    } catch (e) {
      toast(`Failed to load driver: ${e.message}`, true);
    }
  }

  setInterval(async () => {
    if (!state.full) return;
    try {
      const p = await api("/api/live/preview");
      state.full.live = p.live;
      updateStatusPills(p);
      if (state.activeTab === "lighting" || state.activeTab === "shortcuts") refreshKeyCapsVisuals();
      if (p.macro_logs?.length) {
        $("#macro-log").textContent = p.macro_logs.map((l) => `[${l.ts}] ${l.msg}`).join("\n");
      }
      if (state.activeTab === "macros") {
        if (p.recording?.recording) {
          state.wasRecording = true;
          $("#btn-rec-start").disabled = true;
          $("#btn-rec-stop").disabled = false;
          $("#rec-status").textContent = `Recording... (${p.recording.steps.length} keys captured — press Esc to stop)`;
        } else if (state.wasRecording && p.recording) {
          state.wasRecording = false;
          $("#btn-rec-start").disabled = false;
          $("#btn-rec-stop").disabled = true;
          $("#rec-status").textContent = `Captured ${p.recording.steps.length} steps!`;
          if (!state.draftMacro) $("#btn-macro-new").click();
          state.draftMacro.steps.push(...p.recording.steps);
          renderMacroSteps();
        }
      }
    } catch { /* ignore transient poll errors */ }
  }, 350);

  function escapeHtml(s) {
    return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }
  function escapeAttr(s) {
    return escapeHtml(s).replace(/"/g, "&quot;");
  }

  loadFullState(false);
})();
