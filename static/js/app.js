(() => {
  "use strict";

  const SWATCHES = ["#ffffff", "#111111", "#ffd84a", "#ff4d3a", "#2f6fed", "#1f9d6a"];
  const state = {
    images: [],
    overlays: {},
    selectedImageId: null,
    selectedLayerId: null,
    fontMetrics: {
      regular: { lineHeight: 1.01, spacingRatio: 0 },
      bold: { lineHeight: 1.01, spacingRatio: 0 },
    },
    limits: { maxImages: 30, maxFileBytes: 80 * 1024 * 1024, maxFileMb: 80, ttlSeconds: 3600 },
  };

  const fileInput = document.querySelector("#file");
  const emptyView = document.querySelector("#emptyView");
  const workspace = document.querySelector("#workspace");
  const limitsText = document.querySelector("#limitsText");
  const reel = document.querySelector("#reel");
  const frame = document.querySelector("#frame");
  const photo = document.querySelector("#photo");
  const layersEl = document.querySelector("#layers");
  const guideX = document.querySelector("#guideX");
  const guideY = document.querySelector("#guideY");
  const metaLine = document.querySelector("#metaLine");
  const layerList = document.querySelector("#layerList");
  const editor = document.querySelector("#editor");
  const editorEmpty = document.querySelector("#editorEmpty");
  const text = document.querySelector("#text");
  const size = document.querySelector("#size");
  const sizeRead = document.querySelector("#sizeRead");
  const color = document.querySelector("#color");
  const colorHex = document.querySelector("#colorHex");
  const swatches = document.querySelector("#swatches");
  const bgSwatches = document.querySelector("#bgSwatches");
  const bold = document.querySelector("#bold");
  const alignBox = document.querySelector("#align");
  const stroke = document.querySelector("#stroke");
  const strokeColor = document.querySelector("#strokeColor");
  const background = document.querySelector("#background");
  const bgColor = document.querySelector("#bgColor");
  const bgHex = document.querySelector("#bgHex");
  const transparency = document.querySelector("#transparency");
  const transparencyRead = document.querySelector("#transparencyRead");
  const border = document.querySelector("#border");
  const borderColor = document.querySelector("#borderColor");
  const presetY = document.querySelector("#presetY");
  const presetX = document.querySelector("#presetX");
  const margin = document.querySelector("#margin");
  const marginRead = document.querySelector("#marginRead");
  const posRead = document.querySelector("#posRead");
  const saveOne = document.querySelector("#saveOne");
  const saveEach = document.querySelector("#saveEach");
  const saveAll = document.querySelector("#saveAll");
  const savePrompt = document.querySelector("#savePrompt");
  const savePromptText = document.querySelector("#savePromptText");
  const savePromptGo = document.querySelector("#savePromptGo");
  const busy = document.querySelector("#busy");
  const busyText = document.querySelector("#busyText");
  const busyBar = document.querySelector("#busyBar");
  const toastEl = document.querySelector("#toast");

  let saveTimer = 0;
  let toastTimer = 0;
  let working = false;
  let dragDepth = 0;

  function uid() {
    const bytes = new Uint8Array(8);
    crypto.getRandomValues(bytes);
    return [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  }

  function clamp(value, low, high) {
    return Math.min(high, Math.max(low, value));
  }

  function clampText(value) {
    return value.split("\n").slice(0, 12).join("\n").slice(0, 500);
  }

  function currentImage() {
    return state.images.find((image) => image.id === state.selectedImageId) || null;
  }

  function currentLayers() {
    if (!state.selectedImageId) return [];
    if (!state.overlays[state.selectedImageId]) state.overlays[state.selectedImageId] = [];
    return state.overlays[state.selectedImageId];
  }

  function selectedLayer() {
    return currentLayers().find((layer) => layer.id === state.selectedLayerId) || null;
  }

  function defaultLayer() {
    return {
      id: uid(),
      text: "",
      x: 0,
      y: 0,
      marginRatio: 0,
      pinX: "left",
      pinY: "top",
      fontSizeRatio: 0.055,
      color: "#000000",
      bold: false,
      align: "left",
      strokeColor: "#ffffff",
      strokeRatio: 0,
      background: true,
      backgroundColor: "#ffffff",
      backgroundOpacity: 0.5,
      borderColor: "#111111",
      borderRatio: 0,
    };
  }

  function toast(message) {
    toastEl.hidden = false;
    toastEl.textContent = message;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toastEl.hidden = true;
    }, 4600);
  }

  function setBusy(message, percent) {
    busy.hidden = false;
    busyText.textContent = message;
    if (percent == null) {
      busyBar.classList.add("is-unknown");
      busyBar.style.width = "40%";
    } else {
      busyBar.classList.remove("is-unknown");
      busyBar.style.width = `${percent}%`;
    }
  }

  function clearBusy() {
    busy.hidden = true;
  }

  function formatBytes(bytes) {
    if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)}MB`;
    if (bytes >= 1024) return `${Math.round(bytes / 1024)}KB`;
    return `${bytes}B`;
  }

  function remainText(image) {
    const left = (image.expireAt || 0) - Date.now();
    if (left <= 0) return "곧 삭제";
    const minutes = Math.ceil(left / 60000);
    return minutes >= 60 ? "약 1시간 후 삭제" : `${minutes}분 후 삭제`;
  }

  function stamp(image) {
    image.expireAt = Date.now() + Number(image.expiresIn) * 1000;
    return image;
  }

  function hexToRgba(hex, opacity) {
    const value = hex.replace("#", "");
    return `rgba(${parseInt(value.slice(0, 2), 16)}, ${parseInt(value.slice(2, 4), 16)}, ${parseInt(value.slice(4, 6), 16)}, ${opacity})`;
  }

  function backgroundOpacityOf(layer) {
    if (Number.isFinite(layer.backgroundOpacity)) return layer.backgroundOpacity;
    if (Number.isFinite(layer.opacity)) return layer.opacity;
    return 0.5;
  }

  function strokeShadows(width, shadowColor) {
    if (!width || width < 0.3) return "none";
    const steps = width < 2 ? 8 : 16;
    const shadows = [];
    for (let index = 0; index < steps; index += 1) {
      const angle = (index / steps) * Math.PI * 2;
      shadows.push(`${(Math.cos(angle) * width).toFixed(2)}px ${(Math.sin(angle) * width).toFixed(2)}px 0 ${shadowColor}`);
    }
    return shadows.join(", ");
  }

  function scheduleSave(immediate = false) {
    clearTimeout(saveTimer);
    if (immediate) {
      saveOverlays();
      return;
    }
    saveTimer = setTimeout(saveOverlays, 400);
  }

  async function saveOverlays() {
    try {
      await fetch("/api/overlays", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ overlays: state.overlays }),
      });
    } catch {
      /* 다음 수정 때 다시 저장한다. */
    }
  }

  function applyLimits(limits) {
    state.limits = limits;
    const minutes = Math.round(limits.ttlSeconds / 60);
    limitsText.textContent = `JPG, PNG, WEBP, HEIC · 한 장 ${limits.maxFileMb}MB · 최대 ${limits.maxImages}장 · ${minutes}분 후 자동 삭제`;
  }

  function render() {
    const hasImages = state.images.length > 0;
    emptyView.hidden = hasImages;
    workspace.hidden = !hasImages;
    saveOne.disabled = !hasImages;
    saveEach.disabled = !hasImages;
    saveAll.disabled = !hasImages;
    renderReel();
    const image = currentImage();
    if (!image) return;
    if (photo.dataset.id !== image.id) {
      photo.dataset.id = image.id;
      photo.alt = image.filename;
      photo.src = image.previewUrl;
    }
    renderLayers();
    renderLayerList();
    syncEditor();
    updateMeta();
  }

  function renderReel() {
    reel.replaceChildren();
    for (const image of state.images) {
      const button = document.createElement("div");
      button.className = "thumb";
      button.tabIndex = 0;
      button.setAttribute("role", "button");
      if (image.id === state.selectedImageId) button.classList.add("is-active");
      const img = document.createElement("img");
      img.src = image.previewUrl;
      img.alt = "";
      const copy = document.createElement("span");
      const name = document.createElement("b");
      const hasText = (state.overlays[image.id] || []).some((layer) => layer.text.trim());
      if (hasText) {
        const dot = document.createElement("i");
        dot.className = "dot";
        name.append(dot);
      }
      name.append(image.filename);
      const sub = document.createElement("small");
      sub.textContent = `${image.width}×${image.height} · ${formatBytes(image.bytes)}`;
      copy.append(name, sub);
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "thumb-x";
      remove.setAttribute("aria-label", `${image.filename} 빼기`);
      remove.textContent = "×";
      remove.addEventListener("pointerdown", (event) => event.stopPropagation());
      remove.addEventListener("click", (event) => {
        event.stopPropagation();
        removeImage(image.id);
      });
      button.append(img, copy, remove);
      button.addEventListener("click", () => selectImage(image.id));
      button.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          selectImage(image.id);
        }
      });
      reel.append(button);
    }
  }

  function renderLayers() {
    const list = currentLayers();
    const nodes = [...layersEl.querySelectorAll(".text-item")];
    const same = nodes.length === list.length && nodes.every((node, index) => node.dataset.id === list[index].id);
    if (!same) {
      for (const node of nodes) node.remove();
      for (const layer of list) {
        const node = document.createElement("div");
        node.className = "text-item";
        node.dataset.id = layer.id;
        node.addEventListener("pointerdown", onTextPointerDown);
        layersEl.append(node);
      }
    }
    for (const layer of list) paintLayer(layer);
  }

  function paintLayer(layer) {
    const node = layersEl.querySelector(`[data-id="${layer.id}"]`);
    if (!node) return;
    const width = frame.getBoundingClientRect().width;
    const metrics = state.fontMetrics[layer.bold ? "bold" : "regular"] || state.fontMetrics.regular;
    const fontPx = width ? layer.fontSizeRatio * width : 0;
    const strokePx = (layer.strokeRatio || 0) * fontPx;
    const borderPx = layer.background ? (layer.borderRatio || 0) * fontPx : 0;
    node.style.color = layer.color;
    node.style.fontWeight = layer.bold ? "700" : "400";
    node.style.textAlign = layer.align;
    node.style.fontSize = fontPx ? `${fontPx}px` : "";
    node.style.lineHeight = String(metrics.lineHeight || 1.01);
    node.style.padding = fontPx ? `${fontPx * 0.08 + strokePx}px ${fontPx * 0.16 + strokePx}px` : "0";
    node.style.background = layer.background ? hexToRgba(layer.backgroundColor, backgroundOpacityOf(layer)) : "transparent";
    node.style.opacity = "";
    node.style.borderWidth = `${borderPx}px`;
    node.style.borderStyle = borderPx ? "solid" : "none";
    node.style.borderColor = layer.borderColor || "#111111";
    node.style.textShadow = strokeShadows(strokePx, layer.strokeColor);
    node.textContent = layer.text.trim() ? layer.text : "글자";
    node.classList.toggle("is-placeholder", !layer.text.trim());
    node.classList.toggle("is-selected", layer.id === state.selectedLayerId);
    applyPin(layer);
    node.style.left = `${layer.x * 100}%`;
    node.style.top = `${layer.y * 100}%`;
  }

  function applyPin(layer) {
    const node = layersEl.querySelector(`[data-id="${layer.id}"]`);
    const rect = frame.getBoundingClientRect();
    if (!node || rect.width < 2 || rect.height < 2) return;
    const boxW = node.offsetWidth / rect.width;
    const boxH = node.offsetHeight / rect.height;
    const inset = clamp(Number(layer.marginRatio) || 0, 0, 0.2);
    if (layer.pinX === "left") layer.x = inset;
    else if (layer.pinX === "center") layer.x = clamp((1 - boxW) / 2, 0, 1);
    else if (layer.pinX === "right") layer.x = clamp(1 - inset - boxW, 0, 1);
    if (layer.pinY === "top") layer.y = inset;
    else if (layer.pinY === "center") layer.y = clamp((1 - boxH) / 2, 0, 1);
    else if (layer.pinY === "bottom") layer.y = clamp(1 - inset - boxH, 0, 1);
    layer.x = clamp(layer.x, 0, 1);
    layer.y = clamp(layer.y, 0, 1);
  }

  function renderLayerList() {
    layerList.replaceChildren();
    currentLayers().forEach((layer, index) => {
      const row = document.createElement("div");
      row.className = "layer-row";
      const pick = document.createElement("button");
      pick.type = "button";
      pick.className = "pick";
      if (layer.id === state.selectedLayerId) pick.classList.add("is-active");
      const label = layer.text.trim().split("\n")[0] || `글자 ${index + 1}`;
      pick.textContent = label;
      pick.addEventListener("click", () => selectLayer(layer.id));
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "삭제";
      remove.addEventListener("click", () => removeLayer(layer.id));
      row.append(pick, remove);
      layerList.append(row);
    });
  }

  function syncEditor() {
    const layer = selectedLayer();
    editor.hidden = !layer;
    editorEmpty.hidden = !!layer;
    if (!layer) return;
    text.value = layer.text;
    size.value = (layer.fontSizeRatio * 100).toFixed(1);
    color.value = layer.color;
    colorHex.value = layer.color;
    bold.setAttribute("aria-pressed", layer.bold ? "true" : "false");
    stroke.value = String(Math.round(layer.strokeRatio * 100));
    strokeColor.value = layer.strokeColor;
    background.checked = layer.background;
    bgColor.value = layer.backgroundColor;
    bgHex.value = layer.backgroundColor;
    transparency.value = String(Math.round((1 - backgroundOpacityOf(layer)) * 100));
    border.value = String(Math.round((layer.borderRatio || 0) * 100));
    borderColor.value = layer.borderColor || "#111111";
    margin.value = String((layer.marginRatio || 0) * 100);
    syncPresets(layer);
    for (const button of alignBox.querySelectorAll("[data-align]")) {
      button.setAttribute("aria-pressed", button.dataset.align === layer.align ? "true" : "false");
    }
    syncSwatches(layer);
    updateReadouts(layer);
  }

  function syncSwatches(layer) {
    for (const button of swatches.querySelectorAll("button")) {
      button.setAttribute("aria-pressed", button.dataset.color === layer.color ? "true" : "false");
    }
    for (const button of bgSwatches.querySelectorAll("button")) {
      button.setAttribute("aria-pressed", button.dataset.color === layer.backgroundColor ? "true" : "false");
    }
  }

  function updateReadouts(layer) {
    if (!layer) return;
    const image = currentImage();
    const px = image ? Math.round(layer.fontSizeRatio * image.width) : 0;
    sizeRead.textContent = `${(layer.fontSizeRatio * 100).toFixed(1)}% · 원본 약 ${px}px`;
    const marginPercent = (layer.marginRatio || 0) * 100;
    marginRead.textContent = `${Number(marginPercent.toFixed(1))}%`;
    transparencyRead.textContent = `${Math.round((1 - backgroundOpacityOf(layer)) * 100)}% 투명`;
    posRead.textContent = `위쪽 ${(layer.y * 100).toFixed(0)}% · 왼쪽 ${(layer.x * 100).toFixed(0)}%`;
    syncPresets(layer);
  }

  function syncPresets(layer) {
    for (const button of presetY.querySelectorAll("[data-pin]")) {
      button.setAttribute("aria-pressed", button.dataset.pin === layer.pinY ? "true" : "false");
    }
    for (const button of presetX.querySelectorAll("[data-pin]")) {
      button.setAttribute("aria-pressed", button.dataset.pin === layer.pinX ? "true" : "false");
    }
  }

  function normalizeHex(value) {
    const hex = value.trim().startsWith("#") ? value.trim() : `#${value.trim()}`;
    return /^#[0-9a-fA-F]{6}$/.test(hex) ? hex.toLowerCase() : null;
  }

  function updateMeta() {
    const image = currentImage();
    if (!image) {
      metaLine.textContent = "";
      return;
    }
    metaLine.textContent = `${image.filename} · ${image.width}×${image.height} · ${formatBytes(image.bytes)} · ${remainText(image)} · 왼쪽 위를 끌어 놓으세요`;
  }

  function selectImage(id) {
    state.selectedImageId = id;
    state.selectedLayerId = (state.overlays[id] || [])[0]?.id || null;
    render();
  }

  function selectLayer(id) {
    state.selectedLayerId = id;
    renderLayerList();
    syncEditor();
    for (const layer of currentLayers()) paintLayer(layer);
  }

  function showGuides(layer) {
    guideX.hidden = false;
    guideY.hidden = false;
    guideX.style.left = `${layer.x * 100}%`;
    guideY.style.top = `${layer.y * 100}%`;
  }

  function hideGuides() {
    guideX.hidden = true;
    guideY.hidden = true;
  }

  function onTextPointerDown(event) {
    const node = event.currentTarget;
    const layer = currentLayers().find((item) => item.id === node.dataset.id);
    if (!layer) return;
    event.preventDefault();
    event.stopPropagation();
    selectLayer(layer.id);
    const rect = frame.getBoundingClientRect();
    const offsetX = (event.clientX - rect.left) / rect.width - layer.x;
    const offsetY = (event.clientY - rect.top) / rect.height - layer.y;
    node.classList.add("is-dragging");
    node.setPointerCapture(event.pointerId);
    showGuides(layer);
    const move = (pointer) => {
      const box = frame.getBoundingClientRect();
      const nextX = clamp((pointer.clientX - box.left) / box.width - offsetX, 0, 1);
      const nextY = clamp((pointer.clientY - box.top) / box.height - offsetY, 0, 1);
      if (nextX !== layer.x || nextY !== layer.y) {
        layer.pinX = null;
        layer.pinY = null;
      }
      layer.x = nextX;
      layer.y = nextY;
      paintLayer(layer);
      showGuides(layer);
      updateReadouts(layer);
    };
    const up = () => {
      node.removeEventListener("pointermove", move);
      node.removeEventListener("pointerup", up);
      node.removeEventListener("pointercancel", up);
      node.classList.remove("is-dragging");
      hideGuides();
      scheduleSave();
    };
    node.addEventListener("pointermove", move);
    node.addEventListener("pointerup", up);
    node.addEventListener("pointercancel", up);
  }

  function editLayer(mutator) {
    const layer = selectedLayer();
    if (!layer) return;
    mutator(layer);
    paintLayer(layer);
    updateReadouts(layer);
    scheduleSave();
  }

  function addLayer() {
    const layers = currentLayers();
    if (layers.length >= 20) {
      toast("글자는 한 사진에 20개까지 넣을 수 있습니다.");
      return;
    }
    const layer = defaultLayer();
    if (layers.length > 0) {
      layer.pinY = null;
      layer.y = clamp((layer.marginRatio || 0) + layers.length * 0.08, 0, 0.9);
    }
    layers.push(layer);
    state.selectedLayerId = layer.id;
    render();
    scheduleSave();
    text.focus();
  }

  function removeLayer(id) {
    const layers = currentLayers();
    const index = layers.findIndex((layer) => layer.id === id);
    if (index < 0) return;
    layers.splice(index, 1);
    state.selectedLayerId = layers[index]?.id || layers[index - 1]?.id || null;
    render();
    scheduleSave();
  }

  async function removeImage(id) {
    const image = state.images.find((item) => item.id === id);
    if (!image) return;
    if (!window.confirm(`“${image.filename}”을 목록에서 뺄까요? 서버에서도 바로 지워집니다.`)) return;
    const response = await fetch(`/api/images/${id}`, { method: "DELETE" });
    if (!response.ok) {
      toast("사진을 빼지 못했습니다.");
      return;
    }
    delete state.overlays[id];
    state.images = state.images.filter((item) => item.id !== id);
    if (state.selectedImageId === id) {
      state.selectedImageId = state.images[0]?.id || null;
      state.selectedLayerId = currentLayers()[0]?.id || null;
      photo.dataset.id = "";
    }
    render();
  }

  function applyToAll() {
    const source = currentLayers();
    const others = state.images.filter((image) => image.id !== state.selectedImageId);
    if (!others.length) {
      toast("사진이 한 장뿐입니다.");
      return;
    }
    const occupied = others.some((image) => (state.overlays[image.id] || []).some((layer) => layer.text.trim()));
    if (occupied && !window.confirm("다른 사진의 글을 지금 사진의 글과 위치로 바꿉니다.")) return;
    for (const image of others) {
      state.overlays[image.id] = source.map((layer) => ({ ...layer, id: uid() }));
    }
    render();
    scheduleSave(true);
    toast("모든 사진에 같은 글을 놓았습니다.");
  }

  function uploadFiles(fileList) {
    const files = [...fileList];
    if (!files.length || working) return;
    const room = state.limits.maxImages - state.images.length;
    if (room <= 0) {
      toast(`사진은 최대 ${state.limits.maxImages}장까지 올릴 수 있습니다.`);
      return;
    }
    let batch = files.slice(0, room);
    if (batch.length < files.length) toast(`최대 ${state.limits.maxImages}장까지라 ${batch.length}장만 올립니다.`);
    const tooBig = batch.filter((file) => file.size > state.limits.maxFileBytes);
    batch = batch.filter((file) => file.size <= state.limits.maxFileBytes);
    if (tooBig.length) toast(`한 장 용량을 넘는 파일은 올리지 않았습니다.\n${tooBig.map((file) => file.name).join(", ")}`);
    if (!batch.length) return;

    const body = new FormData();
    for (const file of batch) body.append("files", file, file.name);
    const xhr = new XMLHttpRequest();
    working = true;
    setBusy("올리는 중 0%", 0);
    xhr.open("POST", "/api/upload");
    xhr.upload.onprogress = (event) => {
      if (!event.lengthComputable) return;
      const percent = Math.round((event.loaded / event.total) * 100);
      if (percent >= 100) setBusy("방향을 맞추고 미리보기를 만드는 중", null);
      else setBusy(`올리는 중 ${percent}%`, percent);
    };
    xhr.onload = () => {
      working = false;
      clearBusy();
      let data = {};
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        data = {};
      }
      if (xhr.status < 200 || xhr.status >= 300) {
        toast(data.error || (xhr.status === 413 ? "용량이 너무 큽니다. 나눠서 올려 주세요." : "업로드에 실패했습니다."));
        return;
      }
      if (data.errors?.length) {
        toast(data.errors.map((item) => `${item.filename}: ${item.error}`).join("\n"));
      }
      if (!data.images?.length) return;
      for (const image of data.images) {
        state.images.push(stamp(image));
        state.overlays[image.id] = [defaultLayer()];
      }
      state.selectedImageId = data.images[0].id;
      state.selectedLayerId = state.overlays[state.selectedImageId][0].id;
      photo.dataset.id = "";
      render();
      scheduleSave(true);
      text.focus();
    };
    xhr.onerror = () => {
      working = false;
      clearBusy();
      toast("업로드에 실패했습니다.");
    };
    xhr.send(body);
  }

  function clickDownload(url, filename) {
    const link = document.createElement("a");
    link.href = url;
    link.download = filename || "";
    document.body.append(link);
    link.click();
    link.remove();
  }

  async function packedFiles(list) {
    const files = [];
    for (const item of list) {
      const response = await fetch(item.url);
      if (!response.ok) throw new Error("download failed");
      const blob = await response.blob();
      files.push(new File([blob], item.filename || "photo.jpg", { type: blob.type || "image/jpeg" }));
    }
    return files;
  }

  async function handFiles(files) {
    if (navigator.canShare && navigator.canShare({ files })) {
      await navigator.share({ files });
      return;
    }
    for (const file of files) {
      const url = URL.createObjectURL(file);
      clickDownload(url, file.name);
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    }
  }

  function askToSave(files) {
    savePromptText.textContent = files.length > 1 ? `사진 ${files.length}장을 저장합니다` : "사진을 저장합니다";
    savePrompt.hidden = false;
    savePromptGo.onclick = async () => {
      savePrompt.hidden = true;
      try {
        await handFiles(files);
      } catch (error) {
        if (error && error.name === "AbortError") return;
        toast("저장에 실패했습니다.");
      }
    };
  }

  async function download(mode) {
    if (!state.images.length || working) return;
    working = true;
    savePrompt.hidden = true;
    const busyText = mode === "zip" ? "압축 파일을 만들고 있습니다" : "이미지를 만들고 있습니다";
    setBusy(busyText, null);
    let ready = null;
    try {
      const response = await fetch("/api/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode, imageId: state.selectedImageId, overlays: state.overlays }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        toast(data.error || "저장에 실패했습니다.");
        if (response.status === 404) loadState();
        return;
      }
      if (data.warnings?.length) toast(data.warnings.join("\n"));
      if (data.files?.length) {
        setBusy("사진을 받고 있습니다", null);
        ready = await packedFiles(data.files);
      } else if (data.url) {
        clickDownload(data.url, data.filename);
      }
    } catch {
      toast("저장 요청에 실패했습니다.");
    } finally {
      working = false;
      clearBusy();
    }
    if (!ready) return;
    const canStartNow = !navigator.userActivation || navigator.userActivation.isActive;
    if (canStartNow) {
      try {
        await handFiles(ready);
      } catch (error) {
        if (error && error.name === "AbortError") return;
        askToSave(ready);
      }
      return;
    }
    askToSave(ready);
  }

  async function loadState() {
    try {
      const response = await fetch("/api/state");
      if (!response.ok) return;
      const data = await response.json();
      if (data.fontMetrics) state.fontMetrics = data.fontMetrics;
      if (data.limits) applyLimits(data.limits);
      state.images = (data.images || []).map(stamp);
      state.overlays = data.overlays || {};
      if (!state.images.some((image) => image.id === state.selectedImageId)) {
        state.selectedImageId = state.images[0]?.id || null;
        photo.dataset.id = "";
      }
      const layers = currentLayers();
      if (!layers.some((layer) => layer.id === state.selectedLayerId)) {
        state.selectedLayerId = layers[0]?.id || null;
      }
      render();
    } catch {
      toast("화면 정보를 불러오지 못했습니다.");
    }
  }

  document.querySelector("#pick").addEventListener("click", () => fileInput.click());
  document.querySelector("#addMore").addEventListener("click", () => fileInput.click());
  document.querySelector("#addLayer").addEventListener("click", addLayer);
  document.querySelector("#applyAll").addEventListener("click", applyToAll);
  savePrompt.addEventListener("click", (event) => {
    if (event.target === savePrompt) savePrompt.hidden = true;
  });
  saveOne.addEventListener("click", () => download("single"));
  saveEach.addEventListener("click", () => download("files"));
  saveAll.addEventListener("click", () => download("zip"));
  fileInput.addEventListener("change", () => {
    uploadFiles(fileInput.files);
    fileInput.value = "";
  });

  text.addEventListener("input", () => {
    const layer = selectedLayer();
    if (!layer) return;
    const next = clampText(text.value);
    if (next !== text.value) text.value = next;
    layer.text = next;
    paintLayer(layer);
    renderLayerList();
    scheduleSave();
  });
  size.addEventListener("input", () => editLayer((layer) => {
    layer.fontSizeRatio = clamp(Number(size.value) / 100, 0.02, 0.16);
  }));
  color.addEventListener("input", () => editLayer((layer) => {
    layer.color = color.value;
    colorHex.value = color.value;
    syncSwatches(layer);
  }));
  colorHex.addEventListener("input", () => {
    const hex = normalizeHex(colorHex.value);
    if (!hex) return;
    editLayer((layer) => {
      layer.color = hex;
      color.value = hex;
      syncSwatches(layer);
    });
  });
  colorHex.addEventListener("change", () => {
    if (!normalizeHex(colorHex.value)) syncEditor();
  });
  bold.addEventListener("click", () => editLayer((layer) => {
    layer.bold = !layer.bold;
    bold.setAttribute("aria-pressed", layer.bold ? "true" : "false");
  }));
  stroke.addEventListener("input", () => editLayer((layer) => {
    layer.strokeRatio = clamp(Number(stroke.value) / 100, 0, 0.2);
  }));
  strokeColor.addEventListener("input", () => editLayer((layer) => {
    layer.strokeColor = strokeColor.value;
  }));
  background.addEventListener("change", () => editLayer((layer) => {
    layer.background = background.checked;
  }));
  bgColor.addEventListener("input", () => editLayer((layer) => {
    layer.backgroundColor = bgColor.value;
    layer.background = true;
    background.checked = true;
    bgHex.value = bgColor.value;
    syncSwatches(layer);
  }));
  bgHex.addEventListener("input", () => {
    const hex = normalizeHex(bgHex.value);
    if (!hex) return;
    editLayer((layer) => {
      layer.backgroundColor = hex;
      layer.background = true;
      background.checked = true;
      bgColor.value = hex;
      syncSwatches(layer);
    });
  });
  bgHex.addEventListener("change", () => {
    if (!normalizeHex(bgHex.value)) syncEditor();
  });
  transparency.addEventListener("input", () => editLayer((layer) => {
    layer.backgroundOpacity = clamp(1 - Number(transparency.value) / 100, 0, 1);
    layer.background = true;
    background.checked = true;
  }));
  border.addEventListener("input", () => editLayer((layer) => {
    layer.borderRatio = clamp(Number(border.value) / 100, 0, 0.2);
    if (layer.borderRatio > 0) {
      layer.background = true;
      background.checked = true;
    }
  }));
  borderColor.addEventListener("input", () => editLayer((layer) => {
    layer.borderColor = borderColor.value;
    if ((layer.borderRatio || 0) <= 0) {
      layer.borderRatio = 0.04;
      border.value = "4";
    }
    layer.background = true;
    background.checked = true;
  }));
  margin.addEventListener("input", () => editLayer((layer) => {
    layer.marginRatio = clamp(Number(margin.value) / 100, 0, 0.2);
  }));
  alignBox.addEventListener("click", (event) => {
    const button = event.target.closest("[data-align]");
    if (!button) return;
    editLayer((layer) => {
      layer.align = button.dataset.align;
    });
    syncEditor();
  });
  presetY.addEventListener("click", (event) => {
    const button = event.target.closest("[data-pin]");
    if (!button) return;
    editLayer((layer) => {
      layer.pinY = button.dataset.pin;
    });
  });
  presetX.addEventListener("click", (event) => {
    const button = event.target.closest("[data-pin]");
    if (!button) return;
    editLayer((layer) => {
      layer.pinX = button.dataset.pin;
    });
  });

  for (const swatch of SWATCHES) {
    const textSwatch = document.createElement("button");
    textSwatch.type = "button";
    textSwatch.dataset.color = swatch;
    textSwatch.style.background = swatch;
    textSwatch.setAttribute("aria-label", `글자색 ${swatch}`);
    textSwatch.addEventListener("click", () => editLayer((layer) => {
      layer.color = swatch;
      color.value = swatch;
      colorHex.value = swatch;
      syncSwatches(layer);
    }));
    swatches.append(textSwatch);

    const backgroundSwatch = document.createElement("button");
    backgroundSwatch.type = "button";
    backgroundSwatch.dataset.color = swatch;
    backgroundSwatch.style.background = swatch;
    backgroundSwatch.setAttribute("aria-label", `배경색 ${swatch}`);
    backgroundSwatch.addEventListener("click", () => editLayer((layer) => {
      layer.backgroundColor = swatch;
      layer.background = true;
      background.checked = true;
      bgColor.value = swatch;
      bgHex.value = swatch;
      syncSwatches(layer);
    }));
    bgSwatches.append(backgroundSwatch);
  }

  frame.addEventListener("pointerdown", (event) => {
    if (event.target.closest(".text-item")) return;
    state.selectedLayerId = null;
    renderLayerList();
    syncEditor();
    renderLayers();
  });
  photo.addEventListener("load", () => renderLayers());
  photo.addEventListener("error", () => toast("미리보기를 불러오지 못했습니다."));
  new ResizeObserver(() => renderLayers()).observe(frame);

  window.addEventListener("dragenter", (event) => {
    if (!event.dataTransfer?.types?.includes("Files")) return;
    event.preventDefault();
    dragDepth += 1;
    document.body.classList.add("is-drag");
  });
  window.addEventListener("dragover", (event) => {
    if (!event.dataTransfer?.types?.includes("Files")) return;
    event.preventDefault();
  });
  window.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) document.body.classList.remove("is-drag");
  });
  window.addEventListener("drop", (event) => {
    if (!event.dataTransfer?.types?.includes("Files")) return;
    event.preventDefault();
    dragDepth = 0;
    document.body.classList.remove("is-drag");
    uploadFiles(event.dataTransfer.files);
  });

  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      download("single");
      return;
    }
    if (event.target.closest("textarea, input")) return;
    const layer = selectedLayer();
    if (!layer) return;
    if (event.key === "Delete" || event.key === "Backspace") {
      event.preventDefault();
      removeLayer(layer.id);
      return;
    }
    const step = event.shiftKey ? 0.02 : 0.004;
    let moved = false;
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      layer.pinX = null;
      layer.x = clamp(layer.x + (event.key === "ArrowRight" ? step : -step), 0, 1);
      moved = true;
    }
    if (event.key === "ArrowUp" || event.key === "ArrowDown") {
      layer.pinY = null;
      layer.y = clamp(layer.y + (event.key === "ArrowDown" ? step : -step), 0, 1);
      moved = true;
    }
    if (!moved) return;
    event.preventDefault();
    paintLayer(layer);
    updateReadouts(layer);
    scheduleSave();
  });

  setInterval(() => {
    updateMeta();
    if (working) return;
    if (state.images.some((image) => image.expireAt <= Date.now())) loadState();
  }, 15000);

  loadState();
  if (document.fonts?.ready) document.fonts.ready.then(() => renderLayers());
})();
