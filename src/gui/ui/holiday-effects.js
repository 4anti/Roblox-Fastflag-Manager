// The host owns the editor. Decorative canvases never intercept its input.
window.createHolidayEffects = function (scene, ui) {
  const $ = (selector) => scene.querySelector(selector);
  const {
    land,
    weather,
    post,
    mail,
    ice,
    lights,
    quality,
    amount,
    snow,
    wind,
    sound,
    options,
  } = ui;
  const bg = land.getContext("2d"),
    ctx = weather.getContext("2d");
  const flightLayer = document.createElement("canvas");
  flightLayer.id = "holiday-flight";
  flightLayer.setAttribute("aria-hidden", "true");
  land.after(flightLayer);
  const sky = flightLayer.getContext("2d");
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  let W,
    H,
    k,
    active,
    light = false,
    start = Infinity,
    strands = [],
    last = 0,
    slow = 0,
    level = 1,
    seed;
  let mx = -500,
    my = -500,
    speed = 0,
    bulbs = [],
    caps = [],
    flakes = [],
    bits = [],
    ac;
  const rand = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const R = Math.random,
    range = (n) => Array.from({ length: n }, (_, i) => i);
  function dot(c, x, y, r, color) {
    c.fillStyle = color;
    c.beginPath();
    c.arc(x, y, r, 0, 7);
    c.fill();
  }
  function line(c, x, y, X, Y, w, color) {
    c.strokeStyle = color;
    c.lineWidth = w;
    c.beginPath();
    c.moveTo(x, y);
    c.lineTo(X, Y);
    c.stroke();
  }
  function glow(c, x, y, r, color) {
    let g = c.createRadialGradient(x, y, 0, x, y, r);
    g.addColorStop(0, color);
    g.addColorStop(
      1,
      color === "white"
        ? "#ffffff00"
        : color.length === 5
          ? color.slice(0, 4) + "0"
          : color.slice(0, 7) + "00",
    );
    dot(c, x, y, r, g);
  }
  function pine(x, y, h, color) {
    line(bg, x, y, x, y - h, h * 0.023, color);
    for (let i = 0; i < 130; i++) {
      let p = rand(),
        a = rand() * 6.28,
        l = (0.024 + p * 0.26) * h * (0.45 + rand() * 0.55),
        X = x + l * Math.cos(a),
        Y = y - h + p * h * 0.89 + l * 0.32;
      line(bg, x, y - h + p * h * 0.89, X, Y, 1, color);
    }
  }
  let lunarDisc,
    skyWidth,
    skyHeight,
    skyLeft,
    skyTop,
    painted = false,
    crossingStart = Infinity;
  function moon(x, y, r) {
    lunarDisc = { x, y, r };
    bg.save();
    bg.translate(x, y);
    // Diffuse moonlight, with zero opacity and slope at the outer edge.
    const halo = bg.createRadialGradient(0, 0, r * 0.91, 0, 0, r * 4.8);
    for (let i = 0; i <= 64; i++) {
      const f = i / 64;
      const alpha =
        (0.28 * Math.exp(-f * 7) + 0.16 * Math.exp(-f * f * 6)) *
        (1 - f * f) ** 2;
      halo.addColorStop(f, "rgba(169,210,255," + alpha + ")");
    }
    dot(bg, 0, 0, r * 4.8, halo);
    const surface = bg.createRadialGradient(
      -r * 0.32,
      -r * 0.36,
      r * 0.08,
      0,
      0,
      r,
    );
    surface.addColorStop(0, "#fffff7");
    surface.addColorStop(0.68, "#eef7ff");
    surface.addColorStop(0.94, "#cedeef");
    surface.addColorStop(1, "#ffffff");
    dot(bg, 0, 0, r, surface);
    bg.clip();
    // Cluster the darker lunar terrain, then soften the limb with reflected light.
    for (const [cx, cy, size] of [
      [-0.57, -0.15, 0.35],
      [-0.32, -0.43, 0.24],
      [0.28, -0.34, 0.19],
      [0.48, -0.04, 0.23],
      [0.62, 0.26, 0.15],
      [-0.31, 0.15, 0.18],
    ]) {
      for (let i = 0; i < 58; i++) {
        const angle = rand() * Math.PI * 2,
          dist = Math.sqrt(rand()) * size;
        glow(
          bg,
          (cx + Math.cos(angle) * dist) * r,
          (cy + Math.sin(angle) * dist) * r,
          (0.08 + rand() * 0.55) * size * r,
          "#52759a26",
        );
      }
    }
    for (let i = 0; i < 1600; i++)
      dot(
        bg,
        (rand() * 2 - 1) * r,
        (rand() * 2 - 1) * r,
        rand() * r * 0.029,
        rand() > 0.55 ? "#ffffff73" : "#61729612",
      );
    glow(bg, -r * 0.28, -r * 0.37, r * 1.25, "#fffdeca3");
    bg.restore();
  }
  function mountainRange(top, height) {
    // Wind-blown clouds above two ridges, rendered once per layout.
    bg.save();
    bg.translate(0, top);
    if (light)
      for (let i = 0; i < 12; i++) {
        bg.save();
        bg.translate(rand() * W, height * (0.1 + rand() * 0.26));
        bg.scale(1, 0.12 + rand() * 0.09);
        for (let j = 0; j < 10; j++)
          glow(
            bg,
            rand() * 180 - 90,
            rand() * 68 - 34,
            52 + rand() * 76,
            "#ffffff40",
          );
        bg.restore();
      }
    for (let layer = 0; layer < 2; layer++) {
      const ridge = new Path2D();
      const peaks = layer
        ? [
            [0, 0.54],
            [0.22, 0.32],
            [0.34, 0.51],
            [0.41, 0.43],
            [0.54, 0.65],
            [0.7, 0.29],
            [0.77, 0.46],
            [0.84, 0.36],
            [1, 0.58],
          ]
        : [
            [0, 0.45],
            [0.18, 0.23],
            [0.3, 0.46],
            [0.49, 0.27],
            [0.6, 0.42],
            [0.78, 0.17],
            [0.86, 0.33],
            [0.93, 0.22],
            [1, 0.4],
          ];
      if (!light) {
        // Keep a valley under the moon as the window and console change size.
        for (const peak of peaks) {
          const dx = lunarDisc ? (peak[0] * W - lunarDisc.x) / W : 1;
          const space = lunarDisc
            ? (lunarDisc.y - top + 1.75 * lunarDisc.r) / height
            : 0;
          peak[1] +=
            0.108 + Math.max(0, space - 0.24) * Math.exp(-dx * dx * 42);
        }
      }
      const contours = [];
      function divide(x1, y1, x2, y2) {
        const width = x2 - x1;
        if (width < 3) {
          contours.push([x1, y1]);
          return;
        }
        const y =
          (y1 + y2) / 2 +
          (rand() - 0.5) * Math.min(width * 0.27, height * 0.072);
        divide(x1, y1, x1 + width / 2, y);
        divide(x1 + width / 2, y, x2, y2);
      }
      for (let i = 1; i < peaks.length; i++) {
        const [a, b] = peaks[i - 1],
          [x, y] = peaks[i];
        divide(a * W, b * height, x * W, y * height);
      }
      contours.push([W, peaks.at(-1)[1] * height]);
      ridge.moveTo(0, H);
      for (const [x, y] of contours) ridge.lineTo(x, y);
      ridge.lineTo(W, H);
      ridge.closePath();
      const wash = bg.createLinearGradient(0, height * 0.25, 0, height * 0.82);
      if (light) {
        wash.addColorStop(0, layer ? "#b1c9df" : "#d0e2f1");
        wash.addColorStop(1, "#f6fbff");
      } else {
        wash.addColorStop(0, layer ? "#07101e" : "#16283f");
        wash.addColorStop(0.76, layer ? "#122239" : "#304762");
        wash.addColorStop(1, layer ? "#192d46" : "#374e67");
      }
      bg.fillStyle = wash;
      bg.fill(ridge);
      bg.save();
      bg.clip(ridge);
      for (let i = 0; i < contours.length - 1; i++) {
        const [x, y] = contours[i],
          [nx, ny] = contours[i + 1];
        const len =
          height * (0.055 + rand() * 0.11 + 0.03 * Math.sin(x * 0.16));
        const facingRight = !light && x < (lunarDisc?.x ?? W * 0.78);
        const dx =
          (facingRight ? 1 : -1) * len * (0.65 + 0.24 * Math.sin(x * 0.062));
        const lit = facingRight ? ny > y : ny < y;
        bg.fillStyle = light
          ? lit
            ? "#fffef3c9"
            : "#edf6ff70"
          : lit
            ? "#94b9e164"
            : "#5684b13b";
        bg.beginPath();
        bg.moveTo(x, y - 0.5);
        bg.lineTo(nx + 1, ny - 0.5);
        bg.lineTo(x + dx + 2, y + len);
        bg.lineTo(x + dx * 0.27, y + len * 0.49);
        bg.fill();
      }
      bg.restore();
    }
    if (!light) {
      bg.restore();
      return;
    }
    if (k !== 1) {
      for (let i = 0; i < 115; i++) {
        const x = rand() * W;
        const y = height * (0.91 + 0.063 * Math.sin(x / 115));
        pine(x, y, height * (0.11 + rand() * 0.21), "#526e8d45");
      }
    }
    const mist = bg.createLinearGradient(0, height * 0.68, 0, height);
    mist.addColorStop(0, "#f3f9ff00");
    mist.addColorStop(1, "#e0ecf9");
    bg.fillStyle = mist;
    bg.fillRect(0, height * 0.68, W, H);
    bg.restore();
  }
  function backdropBounds() {
    // Keep the sky, moon, mountains, and meteor path anchored to window size so
    // resizing Output or the sidebar glides panels over a stationary backdrop.
    const left = Math.min(250, W * 0.31);
    const top = Math.min(121, H * 0.205);
    return {
      left,
      top,
      width: Math.max(0, W - left - 10),
      height: Math.max(180, H - top - 267),
    };
  }
  function landscape() {
    seed = 9041;
    let g = bg.createLinearGradient(0, 0, 0, H);
    const palette = (
      light
        ? [
            [],
            ["#dde1e4", "#ffffff"],
            ["#f0dcc8", "#fffbeb"],
            ["#8db9df", "#fcfaff"],
            ["#98c5d1", "#f1fffa"],
          ]
        : [
            [],
            ["#050609", "#505960"],
            ["#1f1115", "#885341"],
            ["#02040d", "#1c304f"],
            ["#071d2a", "#78b2bd"],
          ]
    )[k];
    g.addColorStop(0, palette[0]);
    g.addColorStop(0.76, palette[1]);
    bg.fillStyle = g;
    bg.fillRect(0, 0, W, H);
    const { left, top, width, height } = backdropBounds();
    const x = left + width * 0.746;
    const y = top + Math.min(height * 0.5, Math.max(66, height * 0.26));
    lunarDisc = null;
    if (!light) {
      if (k === 2) glow(bg, x, y, H * 0.33, "#ffc57488");
      for (let i = 0; i < 600; i++)
        dot(bg, rand() * W, rand() * H * 0.62, rand(), "#ffffff70");
      if (k !== 2 && height >= 245 && width >= 680) {
        const radius = Math.min(width * 0.074, H * 0.057, height * 0.3);
        moon(x, y, radius * (k === 4 ? 1.22 : 1));
      }
    }
    mountainRange(top, height);
    if (!light && k !== 1) {
      for (let j = 0; j < 3; j++) {
        const color = ["#0b1b2f9c", "#050f20c2", "#020811d6"][j];
        for (let i = 0; i < 100; i++) {
          const x = rand() * W;
          const y =
            top + height * (0.85 + j * 0.108 + 0.044 * Math.sin(x / 126 + j));
          pine(x, y, height * (0.07 + rand() * (0.14 + j * 0.023)), color);
        }
      }
    }
    if (!light) {
      const shade = bg.createLinearGradient(
        0,
        top + height * 0.69,
        0,
        top + height,
      );
      shade.addColorStop(0, "#03091400");
      shade.addColorStop(1, "#030914ab");
      bg.fillStyle = shade;
      bg.fillRect(0, top + height * 0.69, W, H);
    }
    // Distant branches give the transparent console a backdrop at every height.
    if (k !== 1) {
      for (let i = 0; i < 66; i++) {
        const x = rand() * W;
        const h = H * (0.18 + 0.12 * rand() + 0.045 * Math.sin(x / 140));
        pine(x, H + 12, h, light ? "#48618726" : "#030a1666");
      }
    }
    if (k === 2)
      for (let i = 0; i < 44; i++)
        glow(bg, rand() * W, rand() * H, rand() * 38, "#ffbb692b");
    if (!light && k === 4) {
      let r = H * 0.43;
      bg.strokeStyle = "#f0ffff77";
      bg.lineWidth = 5;
      bg.beginPath();
      bg.arc(W * 0.78, H * 0.46, r, 0, 7);
      bg.stroke();
    }
  }
  function layout() {
    if (!active || !scene.clientWidth || !scene.clientHeight) return;
    for (const flake of flakes) {
      flake.x *= scene.clientWidth / W;
      flake.y *= scene.clientHeight / H;
    }
    W = scene.clientWidth;
    H = scene.clientHeight;
    for (const c of [land, weather]) {
      const d = Math.min(devicePixelRatio, level === 0 ? 1 : 1.6);
      if (c.width !== Math.round(W * d)) c.width = Math.round(W * d);
      if (c.height !== Math.round(H * d)) c.height = Math.round(H * d);
      c.getContext("2d").setTransform(d, 0, 0, d, 0, 0);
    }
    landscape();
    flightLayer.hidden = !lunarDisc || reduced;
    if (lunarDisc && !reduced) {
      const { left, top, width, height } = backdropBounds();
      const d = Math.min(devicePixelRatio, level === 0 ? 1 : 1.6);
      skyLeft = left;
      skyTop = top;
      skyWidth = width;
      skyHeight = Math.min(
        height,
        lunarDisc.y - skyTop + Math.ceil(2 * lunarDisc.r),
      );
      flightLayer.width = Math.ceil(skyWidth * d);
      flightLayer.height = Math.ceil(skyHeight * d);
      flightLayer.style.cssText = `left:${skyLeft}px;top:${skyTop}px;width:${skyWidth}px;height:${skyHeight}px`;
      sky.setTransform(d, 0, 0, d, 0, 0);
      painted = false;
    }
    arrangeLights();
    if (!flakes.length)
      flakes = range(320).map((i) => ({
        x: R() * W,
        y: R() * H,
        z: i % 3,
        p: R() * 7,
      }));
    placeSnow();
    if (reduced) resume();
  }
  function placeSnow() {
    const box = scene.getBoundingClientRect();
    const output = $(".console-panel").getBoundingClientRect();
    mail.classList.toggle("docked", output.height < 85);
    const old = new Map(caps.map((c) => [c.id, c]));
    caps = [];
    function bank(selector, offset, width, height, id = selector) {
      const element = $(selector);
      if (!element || element.closest(".sidebar.collapsed")) return;
      const rect = element.getBoundingClientRect();
      if (
        !rect.width ||
        !rect.height ||
        rect.top < box.top ||
        rect.top >= box.bottom
      )
        return;
      const w = Math.min(rect.width - offset, width);
      if (w < 10) return;
      const phase = caps.length * 2.7;
      const top = new Path2D(),
        base = new Path2D();
      const sparkle = [];
      for (let i = 0; i <= w; i++) {
        const f = i / w;
        const depth =
          height *
          Math.sin(Math.PI * f) ** 0.48 *
          (0.76 +
            0.17 * Math.sin(i * 0.082 + phase) +
            0.095 * Math.sin(i * 0.203) +
            0.04 * Math.cos(i * 0.36 + phase));
        top.lineTo(i, -depth);
        base.lineTo(i, -depth);
        if (i % 23 === 8) sparkle.push([i, -depth * 0.77]);
      }
      for (let i = w; i >= 0; i--) {
        const edge = Math.sin((Math.PI * i) / w);
        base.lineTo(
          i,
          edge *
            (1.3 +
              height * 0.34 * Math.max(0, Math.sin(i * 0.16 + phase)) ** 8),
        );
      }
      base.closePath();
      caps.push({
        id,
        x: rect.left - box.left + offset,
        y: rect.top - box.top,
        w,
        height,
        base,
        top,
        sparkle,
        at: old.get(id)?.at ?? -50000,
      });
    }
    const compact = W < 960 || H < 660;
    const hScale = compact ? 0.78 : 1;
    bank(".sidebar-search input", 6, 112, 6 * hScale);
    if (!compact) bank("#config-search", 2, 90, 6);
    bank("#launch-btn", 0, 96, 7 * hScale);
    bank("#inject-btn", 2, 104, 7 * hScale);
    if (!compact) {
      bank("#save-btn", 0, 50, 5);
      if ($(".config-list").scrollTop < 3) bank(".config-item", 6, 116, 7);
      bank(".config-footer", 12, 154, 6);
      bank(".action-bar", 118, 82, 5);
    }
    bank("#add-btn", 0, 60, 5 * hScale);
    // Break the long sill into overlapping patches that can fall independently.
    const width = $(".console-header").clientWidth;
    const count = Math.max(3, Math.round(width / 106));
    const step = width / count;
    for (let i = 0; i < count; i++) {
      const edge = i === 0 || i === count - 1;
      const gap = !edge && i % 4 === 2;
      bank(
        ".console-header",
        Math.max(0, i * step - 11),
        step * (gap ? 0.64 : 1.24),
        (edge ? 10 : 5 + 3 * Math.cos(i * 1.7)) * hScale,
        "output" + i,
      );
    }
  }

  // Recompute the attached snow when the app resizes a pane or replaces its flags.
  // Coalesce expensive landscape redraws while the native window is being dragged.
  let pending = 0,
    settle = 0;
  function placeSoon() {
    if (!active || pending) return;
    pending = requestAnimationFrame(() => {
      pending = 0;
      placeSnow();
      if (reduced) resume();
    });
  }
  function refit() {
    if (!active) return;
    placeSoon();
    clearTimeout(settle);
    settle = setTimeout(layout, 85);
  }
  new ResizeObserver(refit).observe(scene);
  const relight = new ResizeObserver(() => {
    if (active) arrangeLights();
  });
  for (const selector of [".titlebar-brand", ".titlebar-controls"])
    relight.observe($(selector));
  const resnow = new ResizeObserver(placeSoon);
  for (const selector of [
    ".config-list",
    ".console-header",
    ".sidebar",
    ".action-bar",
    ".config-footer",
  ])
    resnow.observe($(selector));
  new MutationObserver(placeSoon).observe($(".config-list"), {
    childList: true,
  });
  $(".config-list").addEventListener("scroll", placeSoon, { passive: true });
  window.addEventListener("resize", refit);
  function arrangeLights() {
    bulbs = [];
    const bounds = scene.getBoundingClientRect();
    const brand = $(".titlebar-brand").getBoundingClientRect();
    const buttons = $(".titlebar-controls").getBoundingClientRect();
    const version = $(".titlebar-version").getBoundingClientRect();
    const spacing = Math.max(27, Math.min(39, W / 40));
    // Pins run all the way out to the frame. Lift the cord above title text and controls.
    strands = [false, true].map((right) => {
      const end = right
        ? bounds.right - version.right - 15
        : version.left - bounds.left - 15;
      const clearance = right
        ? bounds.right - buttons.left + 8
        : brand.right - bounds.left + 9;
      const span = Math.max(1, end - clearance);
      const loops = Math.max(1, Math.round(span / 330));
      const path = new Path2D();
      const px = (x) => (right ? W - x : x);
      path.moveTo(px(-2), 2);
      path.bezierCurveTo(
        px(clearance * 0.3),
        6,
        px(clearance * 0.7),
        -1,
        px(clearance),
        2,
      );
      // Short horizontal sockets above the logo and window buttons on wider windows.
      if (W >= 920) {
        for (let n = 0; n < Math.floor(clearance / spacing); n++) {
          const pos = ((n + 0.5) * clearance) / Math.floor(clearance / spacing);
          const u = pos / clearance,
            v = 1 - u;
          bulbs.push({
            x: px(pos),
            y: 2 * v ** 3 + 18 * v * v * u - 3 * v * u * u + 2 * u ** 3,
            mini: true,
            a: 0,
            v: 0,
            delay: pos * 0.88,
          });
        }
      }
      const width = span / loops;
      for (let i = 0; i < loops; i++) {
        const x = clearance + i * width;
        const depth = Math.min(15, width * 0.12);
        path.quadraticCurveTo(
          px(x + width / 2),
          2 + depth * 2,
          px(x + width),
          2,
        );
        const count = Math.round(width / spacing);
        for (let j = 0; j < count; j++) {
          const u = (j + 0.5) / count;
          const pos = x + width * u;
          bulbs.push({
            x: px(pos),
            y: 2 + depth * 4 * u * (1 - u),
            a: 0,
            v: 0,
            delay: pos * 0.88,
          });
        }
      }
      path.lineTo(px(end + 3), -1);
      return path;
    });
  }
  function lamps(t) {
    ctx.lineCap = "round";
    for (const path of strands) {
      ctx.strokeStyle = "#101b20cc";
      ctx.lineWidth = 1.65;
      ctx.stroke(path);
      ctx.strokeStyle = "#adbcad99";
      ctx.lineWidth = 0.55;
      ctx.stroke(path);
    }
    bulbs.forEach(({ x, y, delay }, i) => {
      const b = bulbs[i];
      const near = Math.max(0, 1 - Math.hypot(mx - x, my - y) / 145);
      b.v = (b.v - b.a * 0.085 + near * speed * 0.003) * 0.89;
      b.a = Math.max(-0.95, Math.min(0.95, b.a + b.v));
      ctx.save();
      ctx.translate(x, y);
      if (b.mini) ctx.scale(0.65, 0.41);
      ctx.rotate(b.a + 0.09 * Math.sin(i * 9 + t * 0.001));
      const tint = ["#ff405b", "#4097ff", "#1ee88c"][i % 3];
      const age = t - start - delay;
      let power = Math.min(1, Math.max(0, age / 140));
      if (
        !reduced &&
        i % 5 === 2 &&
        ((age > 88 && age < 157) || (age > 224 && age < 276))
      )
        power = 0.06;
      if (reduced) power = Number(Number.isFinite(start));
      ctx.globalAlpha = power;
      glow(ctx, 0, 9, 22, tint + "52");
      glow(ctx, 0, 9, 10, tint + "ad");
      ctx.globalAlpha = 1;
      const metal = ctx.createLinearGradient(-2, 0, 2, 0);
      metal.addColorStop(0, "#15201c");
      metal.addColorStop(0.4, "#829087");
      metal.addColorStop(1, "#15201c");
      ctx.fillStyle = metal;
      ctx.fillRect(-2.1, -0.5, 4.2, 5.5);
      ctx.scale(0.53, 1);
      dot(ctx, 0, 9, 5.7, "#273339bb");
      ctx.globalAlpha = 0.18 + 0.82 * power;
      const glass = ctx.createRadialGradient(-1, 8, 0, 0, 9, 6);
      glass.addColorStop(0, "white");
      glass.addColorStop(0.38, tint);
      glass.addColorStop(0.85, tint);
      glass.addColorStop(1, "#ffffffc0");
      dot(ctx, 0, 9, 5.7, glass);
      dot(ctx, -2, 6.8, 1.15, "white");
      ctx.restore();
    });
  }
  function burst(x, y, n, fire = false) {
    for (let i = 0; i < n; i++) {
      let a = R() * 6.28,
        s = R() * (fire ? 5 : 3);
      bits.push({
        x,
        y,
        u: s * Math.cos(a),
        v: s * Math.sin(a) - (fire ? 0 : 2),
        life: 1,
        fire,
        color: fire ? ["#ffd387", "#ffeec0", "#bcefff"][i % 3] : "#f7fcff",
      });
    }
  }
  function drifts(t) {
    for (const b of caps) {
      const progress = Math.min(1, Math.max(0, (t - b.at - 950) / 12500));
      if (!progress) continue;
      ctx.save();
      ctx.translate(b.x, b.y);
      ctx.scale(1, progress * (2 - progress));
      const g = ctx.createLinearGradient(0, -b.height, 0, 3);
      g.addColorStop(0, "#ffffff");
      g.addColorStop(0.56, "#e5f4ff");
      g.addColorStop(0.83, light ? "#98bed9" : "#adcde8");
      g.addColorStop(1, "#6384a5");
      ctx.fillStyle = g;
      ctx.fill(b.base);
      ctx.strokeStyle = "#ffffffed";
      ctx.lineWidth = 0.95;
      ctx.stroke(b.top);
      for (const [x, y] of b.sparkle) {
        dot(ctx, x, y, 0.85, "#fff");
        if (!reduced && level > 0 && Math.sin(t * 0.003 + b.x + x) > 0.96) {
          line(ctx, x - 2, y, x + 2, y, 0.65, "white");
          line(ctx, x, y - 2.4, x, y + 2.4, 0.8, "white");
        }
      }
      ctx.restore();
    }
  }
  function dislodge(x, y) {
    const t = performance.now();
    const b = caps
      .filter(
        (c) =>
          x >= c.x - 2 &&
          x <= c.x + c.w + 2 &&
          y >= c.y - c.height - 3 &&
          y <= c.y + 13 &&
          t - c.at > 1800,
      )
      .sort((a, b) => Math.abs(y - a.y) - Math.abs(y - b.y))[0];
    if (!b) return false;
    const fullness = Math.min(1, (t - b.at - 950) / 9000);
    b.at = t;
    if (reduced) {
      resume();
      setTimeout(resume, 13500);
      return true;
    }
    for (let i = 0; i < b.w * 0.44 * fullness; i++) {
      const px = b.x + R() * b.w;
      const clump = i % 6 === 0;
      bits.push({
        x: px,
        y: b.y - R() * b.height * 0.6,
        u: (px - x) * 0.012 + R() * 1.3 - 0.65,
        v: -R() * (clump ? 1.1 : 2.4),
        life: 1,
        delay: Math.abs(px - x) * 1.55,
        size: clump ? 2.7 + R() * 2.3 : 0.55 + R() * 1.4,
        color: clump ? "#d8efff" : "white",
      });
    }
    return true;
  }
  const sled = new Path2D(`
 M14 -6 Q21 -1 32 -1 L50 -4 Q64 -5 68 -15
 Q68 5 59 10 Q43 14 26 10 Q19 9 14 -6 Z
 M26 1 Q25 -9 34 -13 L29 -13 Q24 -14 25 -20 L22 -22 L26 -25
 Q28 -31 36 -28 Q44 -25 39 -17 Q48 -11 46 1 Z
 M24 -25 Q32 -40 40 -32 L49 -29 Q43 -27 39 -28 L40 -24 Z
 M30 -11 L19 -16 Q14 -17 16 -12 L31 -6 Z
 M45 -1 Q42 -13 53 -17 L49 -22 L61 -21 L58 -17 Q70 -11 60 -3 Z`);
  const runners = new Path2D(
    "M20 10 Q8 4 10 12 Q12 18 27 18 L62 18 Q68 18 71 14 M31 10 L27 18 M53 10 L57 18",
  );
  const deer = new Path2D(`
 M-11 -5 Q-2 -3 6 -6 Q12 -7 14 -3 L19 -6 Q19 -1 14 0
 Q13 8 5 4 Q-2 6 -9 4 Q-15 2 -16 -10 L-23 -10 Q-27 -12 -23 -15
 L-16 -18 L-10 -18 L-6 -21 Q-5 -17 -12 -14 Z`);
  const antlers = new Path2D(
    "M-15 -16 Q-11 -24 -5 -25 L-2 -30 M-11 -22 L-12 -28 M-6 -25 L1 -25 M-16 -16 Q-21 -22 -19 -27 M-19 -22 L-24 -25",
  );
  function flight(ctx, t) {
    const ink = "#03060d";
    ctx.fillStyle = ctx.strokeStyle = ink;
    ctx.lineCap = ctx.lineJoin = "round";
    ctx.save();
    ctx.translate(65, 0);
    ctx.fill(sled);
    ctx.lineWidth = 2.5;
    ctx.stroke(runners);
    dot(ctx, 49, -29, 2.8, ink);
    ctx.restore();
    // A travelling wave along the harness, with a separate beat for each pair of legs.
    const team = range(5).map((i) => {
      const phase = t * 0.0072 - i * 1.17;
      return {
        phase,
        x: -108 + i * 42 + 1.3 * Math.cos(phase),
        y: -4 + 1.4 * i + 3 * Math.sin(phase),
      };
    });
    ctx.lineWidth = 1.65;
    ctx.beginPath();
    let lastX = 83,
      lastY = -14;
    ctx.moveTo(lastX, lastY);
    for (let i = 4; i >= 0; i--) {
      const { x, y } = team[i];
      ctx.quadraticCurveTo(
        (lastX + x - 9) / 2,
        (lastY + y) / 2 + 4,
        x - 9,
        y - 7,
      );
      lastX = x - 9;
      lastY = y - 7;
    }
    ctx.stroke();
    for (const { phase, x, y } of team) {
      ctx.save();
      ctx.translate(x, y);
      ctx.rotate(0.08 * Math.cos(phase));
      ctx.scale(0.84, 0.84);
      ctx.fill(deer);
      ctx.lineWidth = 2;
      ctx.stroke(antlers);
      for (const side of [-1, 1]) {
        for (const leg of [-1, 1]) {
          const beat = phase + (side > 0 ? 0.84 : 0) + (leg > 0 ? 0.48 : 0);
          const reach = Math.cos(beat);
          const kneeX = leg * (11 + 6 * reach);
          const kneeY = 9 + 2 * Math.sin(beat);
          const hoofX = kneeX + leg * 7 * Math.cos(beat - 0.72);
          const hoofY = kneeY + 7 - 3 * reach;
          line(ctx, leg * 9, 1, kneeX, kneeY, 3.4, ink);
          line(ctx, kneeX, kneeY, hoofX, hoofY, 2.3, ink);
        }
      }
      ctx.restore();
    }
  }
  function meteor(t) {
    const age = t - start - 560;
    if (age < 0) return;
    const cycle = Math.floor(age / 18500);
    const phase = (age % 18500) / 1420;
    if (phase >= 1) return;
    const progress = phase * (1.12 - 0.12 * phase);
    const intensity = Math.min(1, phase * 7) * Math.min(1, (1 - phase) * 3.4);
    const width = Math.min(skyWidth * 0.39, 495),
      height = Math.min(skyHeight * 0.58, width * 0.33);
    const left = skyWidth * (cycle % 2 ? 0.17 : 0.23);
    const top = skyHeight * (0.105 + 0.032 * (cycle % 4));
    const trail = Math.min(width * 0.46, width * progress);
    sky.save();
    sky.globalCompositeOperation = "lighter";
    sky.translate(left + width * progress, top + height * progress);
    sky.rotate(Math.atan2(height, width));
    sky.globalAlpha = intensity;
    for (const [h, color] of [
      [5.2, "#689fff27"],
      [2.2, "#82c6ff66"],
      [0.86, "#fff9df"],
    ]) {
      const g = sky.createLinearGradient(-trail, 0, 0, 0);
      g.addColorStop(0, "#6faaff00");
      g.addColorStop(1, color);
      sky.fillStyle = g;
      sky.beginPath();
      sky.moveTo(-trail, 0);
      sky.lineTo(0, -h);
      sky.quadraticCurveTo(h, 0, 0, h);
      sky.closePath();
      sky.fill();
    }
    // Trails follow the velocity vector. Fragments drift sideways as they cool.
    for (let i = 0; i < (level ? 24 : 8); i++) {
      const delay = (i * 0.61803399 + phase * 1.45) % 1;
      const lag = delay * width * 0.42;
      if (lag > trail) continue;
      const dy = (Math.sin(i * 21) * 10 + Math.cos(i * 7) * 4) * delay;
      sky.globalAlpha = intensity * (1 - delay) ** 1.6;
      dot(sky, -lag, dy, 0.55 + (i % 4) * 0.19, i % 3 ? "#b6e2ff" : "#ffda9f");
    }
    sky.globalAlpha = intensity;
    const glint = 1 + 0.17 * Math.sin(phase * 19);
    glow(sky, 0, 0, 16 * glint, "#71bfff91");
    glow(sky, 0, 0, 6 * glint, "#fff0bcd9");
    dot(sky, 0, 0, 1.7 * glint, "#fffdf4");
    sky.restore();
    painted = true;
  }
  function crossing(t) {
    if (!lunarDisc || reduced) return;
    if (painted) sky.clearRect(0, 0, skyWidth + 1, skyHeight + 1);
    painted = false;
    if (!post.hidden) return;
    meteor(t);
    if (t < crossingStart) return;
    const elapsed = (t - crossingStart) % 33000;
    if (elapsed > 8400) return;
    const { x, y, r } = lunarDisc;
    const u = elapsed / 8400;
    const dx = 3.65 - 7.3 * u,
      dy = 0.1 + 0.13 * dx + 0.045 * Math.sin(u * 9);
    const fade = Math.min(1, u * 6, (1 - u) * 6);
    // Project the offset from the light source toward the viewer. Sample the
    // fraction of the sleigh and team blocking the disc to soften entry and exit.
    let overlap = 0;
    for (let i = -5; i <= 5; i++) {
      const distance = Math.hypot(dx + i * 0.29, dy);
      overlap += Math.min(1, Math.max(0, (1.13 - distance) / 0.32)) / 11;
    }
    ctx.save();
    if (overlap > 0) {
      ctx.save();
      const depth = H * 0.46;
      ctx.translate(x + dx * W * 0.52, y + r + depth * 0.88 + dy * H * 0.14);
      ctx.scale(W * 0.58, depth);
      ctx.globalAlpha = overlap * (light ? 0.26 : 0.37);
      glow(ctx, 0, 0, 1, "#020818");
      ctx.restore();
    }
    ctx.restore();
    sky.save();
    painted = true;
    sky.translate(x - skyLeft + dx * r, y - skyTop + dy * r);
    sky.rotate(0.16 + 0.035 * Math.sin(u * 11));
    const size = Math.min(r / 92, 0.8);
    sky.scale(size, size);
    sky.globalAlpha = fade;
    flight(sky, elapsed);
    sky.restore();
  }
  function draw(t) {
    let dt = Math.min(2.5, (t - last) / 16.67);
    last = t;
    ctx.clearRect(0, 0, W, H);
    if (!active) return;
    if (lights.checked) lamps(t);
    crossing(t);
    speed *= 0.88;
    if (snow.checked) drifts(t);
    for (let i = 0; i < amount.value * [0.65, 1.65, 3.2][level]; i++) {
      let b = flakes[i],
        z = b.z;
      b.x +=
        (0.22 * Math.sin(t * 0.0007 + b.p) +
          speed *
            Math.max(0, 1 - Math.hypot(b.x - mx, b.y - my) / 110) *
            0.12) *
        dt;
      b.y += (0.2 + 0.28 * z) * dt;
      if (b.y > H || b.x < 0 || b.x > W) {
        b.x = R() * W;
        b.y = 0;
      }
      if (z === 2 && i % 5 === 2) glow(ctx, b.x, b.y, 6, "#fff9");
      else
        dot(ctx, b.x, b.y, 0.6 + z * 0.55, light ? "#ffffffdd" : "#ffffff99");
    }
    for (let b of bits) {
      if (b.delay > 0) {
        b.delay -= dt * 16.67;
        continue;
      }
      b.x += b.u * dt;
      b.y += b.v * dt;
      b.v += (b.fire ? 0.025 : 0.14) * dt;
      b.life -= 0.019 * dt;
      ctx.globalAlpha = Math.max(0, b.life);
      const r = b.size ?? (b.fire ? 1.8 : 2.3);
      dot(ctx, b.x, b.y, r, b.color);
      if (b.size > 2.5) {
        dot(ctx, b.x + r * 0.68, b.y - r * 0.18, r * 0.72, "#e5f5ff");
        dot(ctx, b.x - r * 0.2, b.y - r * 0.45, r * 0.65, "white");
      }
    }
    bits = bits.filter((b) => b.life > 0);
    ctx.globalAlpha = 1;
  }
  function frame(t) {
    if (!active || document.hidden) return;
    if (reduced || t - last > [40, 26, 14][level]) {
      if (
        quality.value === "Auto" &&
        level &&
        last &&
        t - last > 65 &&
        ++slow > 16
      ) {
        level--;
        slow = 0;
      }
      draw(t);
    }
    if (!reduced) raf = requestAnimationFrame(frame);
  }
  let raf;
  function resume() {
    cancelAnimationFrame(raf);
    last = 0;
    if (active) raf = requestAnimationFrame(frame);
  }
  document.addEventListener("visibilitychange", () => {
    resume();
    audio();
  });
  let brush = null,
    swept = false;
  function brushSnow(e) {
    if (
      !(e.buttons & 1) ||
      !active ||
      !snow.checked ||
      !post.hidden ||
      (e.target instanceof Node &&
        (options.contains(e.target) || mail.contains(e.target)))
    ) {
      brush = null;
      scene.classList.remove("brushing");
      return;
    }
    const box = scene.getBoundingClientRect();
    const x = e.clientX - box.left,
      y = e.clientY - box.top;
    const from = brush ?? {
      x,
      y,
      originX: x,
      originY: y,
      hit: false,
      keepSelection:
        e.target instanceof Element &&
        !!e.target.closest("input, textarea, select, .console-output"),
    };
    const dx = x - from.x,
      dy = y - from.y;
    // Sample the entire stroke, including fast passes between pointer events.
    const steps = Math.max(1, Math.ceil(Math.hypot(dx, dy) / 4));
    for (let i = 1; i <= steps; i++) {
      if (dislodge(from.x + (dx * i) / steps, from.y + (dy * i) / steps))
        from.hit = true;
    }
    if (from.hit && !from.keepSelection) {
      scene.classList.add("brushing");
      getSelection()?.removeAllRanges();
    }
    brush = { ...from, x, y };
    if (from.hit && Math.hypot(x - from.originX, y - from.originY) > 10)
      swept = true;
  }
  function endBrush() {
    brush = null;
    scene.classList.remove("brushing");
  }
  scene.addEventListener(
    "pointerdown",
    (e) => {
      swept = false;
      endBrush();
      brushSnow(e);
    },
    true,
  );
  // Keep brushing when a drag crosses the outer window resize handles (.resizer-edge).
  window.addEventListener("pointermove", (e) => {
    if (brush || (e.target instanceof Node && scene.contains(e.target)))
      brushSnow(e);
  });
  document.documentElement.addEventListener("pointerleave", (e) => {
    if (brush) brushSnow(e);
    endBrush();
  });
  for (const event of ["pointerup", "pointercancel", "blur"])
    window.addEventListener(event, endBrush);
  scene.addEventListener("pointermove", (e) => {
    if (!wind.checked || reduced) return;
    mx = e.clientX - scene.getBoundingClientRect().left;
    my = e.clientY - scene.getBoundingClientRect().top;
    speed = Math.max(-19, Math.min(19, e.movementX));
  });
  scene.addEventListener(
    "click",
    (e) => {
      if (active && swept && e.detail) {
        swept = false;
        e.preventDefault();
        e.stopImmediatePropagation();
        return;
      }
      if (
        !active ||
        post.contains(e.target) ||
        options.contains(e.target) ||
        reduced
      )
        return;
      let x = e.clientX - scene.getBoundingClientRect().left,
        y = e.clientY - scene.getBoundingClientRect().top;
      if (
        lunarDisc &&
        Math.hypot(x - lunarDisc.x, y - lunarDisc.y) < lunarDisc.r
      ) {
        crossingStart = performance.now();
        return;
      }
      const toppled =
        snow.checked && caps.some((c) => performance.now() - c.at < 250);
      if (!toppled && e.target.closest("button")) burst(x, y, 9);
    },
    true,
  );

  function choose() {
    level = quality.selectedIndex
      ? quality.selectedIndex - 1
      : navigator.hardwareConcurrency >= 8 && (navigator.deviceMemory || 8) >= 8
        ? 2
        : navigator.hardwareConcurrency < 5
          ? 0
          : 1;
    slow = 0;
  }
  function audio() {
    if (!sound.checked || !active || document.hidden) {
      ac?.suspend();
      return;
    }
    if (ac) {
      ac.resume();
      return;
    }
    ac = new AudioContext();
    for (let f of [196, 293.66, 392, 493.88]) {
      let o = ac.createOscillator(),
        g = ac.createGain(),
        l = ac.createOscillator(),
        a = ac.createGain();
      o.frequency.value = f;
      l.frequency.value = 0.05 + R() * 0.12;
      g.gain.value = a.gain.value = 0.009;
      l.connect(a).connect(g.gain);
      o.connect(g).connect(ac.destination);
      o.start();
      l.start();
    }
  }
  return {
    set(enabled, style) {
      const entering = enabled && !active;
      active = enabled;
      scene.classList.toggle("frosted-bars", enabled && ice.checked);
      k = style;
      light = document.body.classList.contains("light-theme");
      land.hidden = weather.hidden = !enabled;
      if (entering) {
        start = performance.now() + 360;
        crossingStart = start;
      }
      if (!enabled) {
        flightLayer.hidden = true;
        bits = [];
        caps = [];
        endBrush();
        swept = false;
        clearTimeout(settle);
        for (const canvas of [land, weather]) canvas.width = canvas.height = 0;
      }
      choose();
      layout();
      resume();
      audio();
    },
    fly() {
      crossingStart = performance.now();
    },
    intro() {
      start = performance.now() + 320;
      crossingStart = start;
      if (!reduced)
        land.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 1500 });
    },
    celebrate(count) {
      if (active && !light && !reduced && !document.hidden)
        burst(W * (0.4 + R() * 0.5), H * 0.32, count, true);
    },
  };
};
