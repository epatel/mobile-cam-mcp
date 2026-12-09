// Perspective straighten editor.
//
// window.CropEditor.open(img, corners?) -> Promise<{blob, width, height,
// aspect, corners} | null>
//
// Shows the photo full screen with a four-corner quad. Each corner has a grab
// knob pushed inward from the true corner (so the finger never covers the
// point being placed) and a loupe magnifies the true corner while dragging.
// "Done" warps the quad into a straight rectangle whose aspect ratio is
// recovered from the perspective itself (Zhang & He, "Whiteboard scanning and
// image enhancement", 2007), so a tilted A4 page comes out A4-shaped rather
// than forced square. Adapted from record-play-request's crop.js.
(function () {
  "use strict";

  var OUTPUT_MAX = 1568; // long edge; matches what Claude actually looks at
  var SOURCE_MAX = 2400; // cap on the sampled source (memory)
  var DISPLAY_MAX = 1200; // editor canvas resolution
  var JPEG_QUALITY = 0.9;
  // Touch geometry in CSS px (converted to canvas px at draw time).
  var KNOB_R = 13;
  var KNOB_OFFSET = 44;
  var HIT_R = 34;
  var LOUPE_ZOOM = 3;

  function defaultCorners() {
    // TL, TR, BR, BL in 0..1 image space.
    return [{ x: 0.08, y: 0.08 }, { x: 0.92, y: 0.08 }, { x: 0.92, y: 0.92 }, { x: 0.08, y: 0.92 }];
  }

  // ---------------------------------------------------------------- geometry

  // Projective map from the unit square onto quad p (TL,TR,BR,BL as [x,y]).
  // Heckbert, "Fundamentals of Texture Mapping and Image Warping".
  function squareToQuad(p) {
    var x0 = p[0][0], y0 = p[0][1], x1 = p[1][0], y1 = p[1][1];
    var x2 = p[2][0], y2 = p[2][1], x3 = p[3][0], y3 = p[3][1];
    var dx1 = x1 - x2, dx2 = x3 - x2, dx3 = x0 - x1 + x2 - x3;
    var dy1 = y1 - y2, dy2 = y3 - y2, dy3 = y0 - y1 + y2 - y3;
    if (dx3 === 0 && dy3 === 0) {
      return { a: x1 - x0, b: x2 - x1, c: x0, d: y1 - y0, e: y2 - y1, f: y0, g: 0, h: 0 };
    }
    var den = dx1 * dy2 - dy1 * dx2;
    var g = (dx3 * dy2 - dy3 * dx2) / den;
    var h = (dx1 * dy3 - dy1 * dx3) / den;
    return {
      a: x1 - x0 + g * x1, b: x3 - x0 + h * x3, c: x0,
      d: y1 - y0 + g * y1, e: y3 - y0 + h * y3, f: y0, g: g, h: h,
    };
  }

  function dist(a, b) { return Math.hypot(a[0] - b[0], a[1] - b[1]); }

  // Plain estimate: mean of opposite edge lengths.
  function edgeAspect(p) {
    var w = (dist(p[0], p[1]) + dist(p[3], p[2])) / 2;
    var h = (dist(p[0], p[3]) + dist(p[1], p[2])) / 2;
    return w > 0 && h > 0 ? w / h : 1;
  }

  // True width/height of the photographed rectangle, assuming square pixels
  // and the principal point at the image centre (true for an uncropped phone
  // photo). Falls back to edgeAspect when the geometry is degenerate.
  function estimateAspect(p, W, H) {
    function hp(q) { return [q[0] - W / 2, q[1] - H / 2, 1]; }
    function cross(a, b) { return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]; }
    function dot(a, b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
    var m1 = hp(p[0]), m2 = hp(p[1]), m3 = hp(p[3]), m4 = hp(p[2]); // TL,TR,BL,BR
    var c14 = cross(m1, m4);
    var k2 = dot(c14, m3) / dot(cross(m2, m4), m3);
    var k3 = dot(c14, m2) / dot(cross(m3, m4), m2);
    if (!isFinite(k2) || !isFinite(k3)) return { aspect: edgeAspect(p), method: "edges" };
    var n2 = [k2 * m2[0] - m1[0], k2 * m2[1] - m1[1], k2 * m2[2] - m1[2]];
    var n3 = [k3 * m3[0] - m1[0], k3 * m3[1] - m1[1], k3 * m3[2] - m1[2]];
    var L = Math.max(W, H);
    var xy2 = Math.hypot(n2[0], n2[1]), xy3 = Math.hypot(n3[0], n3[1]);
    var r;
    // Nearly fronto-parallel: the focal length is unobservable but also
    // irrelevant, the quad is (close to) a scaled rectangle.
    if (Math.abs(n2[2]) * L < 0.01 * xy2 || Math.abs(n3[2]) * L < 0.01 * xy3) {
      r = xy2 / xy3;
      return { aspect: clampAspect(r), method: "affine" };
    }
    var f2 = -(n2[0] * n3[0] + n2[1] * n3[1]) / (n2[2] * n3[2]);
    if (!(f2 > 0)) return { aspect: edgeAspect(p), method: "edges" };
    var f = Math.sqrt(f2);
    // Phone cameras sit around f ≈ 0.8–1.2 × long edge; reject nonsense.
    if (f < 0.35 * L || f > 6 * L) return { aspect: edgeAspect(p), method: "edges" };
    r = Math.sqrt((xy2 * xy2 + f2 * n2[2] * n2[2]) / (xy3 * xy3 + f2 * n3[2] * n3[2]));
    return { aspect: clampAspect(r), method: "perspective" };
  }

  function clampAspect(r) { return Math.min(6, Math.max(1 / 6, r)); }

  // ------------------------------------------------------------------ editor

  function open(img, initial) {
    return new Promise(function (resolve) { run(img, initial, resolve); });
  }

  function run(img, initial, done) {
    var natW = img.naturalWidth, natH = img.naturalHeight;

    var ss = Math.min(SOURCE_MAX / natW, SOURCE_MAX / natH, 1);
    var srcW = Math.max(1, Math.round(natW * ss)), srcH = Math.max(1, Math.round(natH * ss));
    var src = document.createElement("canvas");
    src.width = srcW; src.height = srcH;
    src.getContext("2d").drawImage(img, 0, 0, srcW, srcH);

    var ds = Math.min(DISPLAY_MAX / natW, DISPLAY_MAX / natH, 1);
    var dispW = Math.max(1, Math.round(natW * ds)), dispH = Math.max(1, Math.round(natH * ds));

    var corners = (initial || defaultCorners()).map(function (c) { return { x: c.x, y: c.y }; });

    var ui = buildUI(dispW, dispH);
    var canvas = ui.canvas, ctx = canvas.getContext("2d");
    var loupe = ui.loupe, lctx = loupe.getContext("2d");
    var dpr = window.devicePixelRatio || 1;
    loupe.width = loupe.height = Math.round(120 * dpr);

    // canvas px per CSS px
    function k() {
      var r = canvas.getBoundingClientRect();
      return r.width ? dispW / r.width : 1;
    }

    function fit() {
      var sw = ui.stage.clientWidth, sh = ui.stage.clientHeight;
      var s = Math.min(sw / dispW, sh / dispH);
      canvas.style.width = Math.floor(dispW * s) + "px";
      canvas.style.height = Math.floor(dispH * s) + "px";
      render();
    }

    function pts() { return corners.map(function (c) { return { x: c.x * dispW, y: c.y * dispH }; }); }

    function knob(P, i) {
      var cx = (P[0].x + P[1].x + P[2].x + P[3].x) / 4, cy = (P[0].y + P[1].y + P[2].y + P[3].y) / 4;
      var dx = P[i].x - cx, dy = P[i].y - cy, len = Math.hypot(dx, dy) || 1;
      var off = Math.min(KNOB_OFFSET * k(), len * 0.45);
      return { x: P[i].x - (dx / len) * off, y: P[i].y - (dy / len) * off };
    }

    function quadPath(c, P) {
      c.beginPath();
      c.moveTo(P[0].x, P[0].y);
      for (var i = 1; i < 4; i++) c.lineTo(P[i].x, P[i].y);
      c.closePath();
    }

    var drag = -1, grabDX = 0, grabDY = 0;

    function render() {
      var s = k();
      var P = pts();
      ctx.clearRect(0, 0, dispW, dispH);
      ctx.drawImage(img, 0, 0, dispW, dispH);
      ctx.save();
      ctx.beginPath();
      ctx.rect(0, 0, dispW, dispH);
      quadPath(ctx, P);
      ctx.fillStyle = "rgba(0,0,0,0.55)";
      ctx.fill("evenodd");
      ctx.restore();
      quadPath(ctx, P);
      ctx.lineWidth = 2 * s;
      ctx.strokeStyle = "#ff6a3d";
      ctx.stroke();
      for (var i = 0; i < 4; i++) {
        var q = knob(P, i);
        ctx.beginPath();
        ctx.moveTo(P[i].x, P[i].y);
        ctx.lineTo(q.x, q.y);
        ctx.lineWidth = 1.5 * s;
        ctx.strokeStyle = "rgba(255,106,61,0.9)";
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(P[i].x, P[i].y, 4 * s, 0, Math.PI * 2);
        ctx.lineWidth = 2 * s;
        ctx.strokeStyle = "#fff";
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(q.x, q.y, (drag === i ? KNOB_R + 3 : KNOB_R) * s, 0, Math.PI * 2);
        ctx.fillStyle = drag === i ? "#fff" : "#ff6a3d";
        ctx.fill();
      }
      var est = estimateAspect(srcPts(), srcW, srcH);
      ui.info.textContent = "aspect " + fmtAspect(est.aspect);
      renderLoupe(P);
    }

    function renderLoupe(P) {
      if (drag < 0) { loupe.hidden = true; return; }
      loupe.hidden = false;
      // Keep the loupe away from the finger: opposite horizontal side.
      var r = canvas.getBoundingClientRect(), sr = ui.stage.getBoundingClientRect();
      var px = r.left - sr.left + P[drag].x / k();
      loupe.style.left = px < sr.width / 2 ? (sr.width - 128) + "px" : "8px";
      var L = loupe.width, cssPx = L / dpr;
      // Source region: (cssPx / LOUPE_ZOOM) CSS px around the true corner.
      var half = (cssPx / LOUPE_ZOOM / 2) * k() * (srcW / dispW);
      var sx = corners[drag].x * srcW, sy = corners[drag].y * srcH;
      lctx.fillStyle = "#000";
      lctx.fillRect(0, 0, L, L);
      lctx.imageSmoothingEnabled = true;
      lctx.drawImage(src, sx - half, sy - half, half * 2, half * 2, 0, 0, L, L);
      lctx.strokeStyle = "#ff6a3d";
      lctx.lineWidth = 1.5 * dpr;
      lctx.beginPath();
      lctx.moveTo(L / 2, 0); lctx.lineTo(L / 2, L);
      lctx.moveTo(0, L / 2); lctx.lineTo(L, L / 2);
      lctx.stroke();
    }

    function toCanvas(e) {
      var r = canvas.getBoundingClientRect();
      return { x: (e.clientX - r.left) * (dispW / r.width), y: (e.clientY - r.top) * (dispH / r.height) };
    }

    canvas.addEventListener("pointerdown", function (e) {
      var pt = toCanvas(e), P = pts(), best = -1, bestD = Infinity, lim = HIT_R * k();
      for (var i = 0; i < 4; i++) {
        var q = knob(P, i);
        var d = Math.min(Math.hypot(q.x - pt.x, q.y - pt.y), Math.hypot(P[i].x - pt.x, P[i].y - pt.y));
        if (d < bestD) { bestD = d; best = i; }
      }
      if (best < 0 || bestD > lim) return;
      drag = best;
      grabDX = P[best].x - pt.x;
      grabDY = P[best].y - pt.y;
      canvas.setPointerCapture(e.pointerId);
      e.preventDefault();
      render();
    });
    canvas.addEventListener("pointermove", function (e) {
      if (drag < 0) return;
      var pt = toCanvas(e);
      corners[drag] = {
        x: Math.min(1, Math.max(0, (pt.x + grabDX) / dispW)),
        y: Math.min(1, Math.max(0, (pt.y + grabDY) / dispH)),
      };
      render();
    });
    function end(e) {
      if (drag < 0) return;
      drag = -1;
      try { canvas.releasePointerCapture(e.pointerId); } catch (_) { /* ignore */ }
      render();
    }
    canvas.addEventListener("pointerup", end);
    canvas.addEventListener("pointercancel", end);

    function srcPts() { return corners.map(function (c) { return [c.x * srcW, c.y * srcH]; }); }

    function close(result) {
      window.removeEventListener("resize", fit);
      ui.close();
      done(result);
    }

    ui.cancel.onclick = function () { close(null); };
    ui.reset.onclick = function () { corners = defaultCorners(); render(); };
    ui.apply.onclick = function () {
      ui.apply.disabled = true;
      ui.apply.textContent = "Working…";
      // Let the button repaint before the (blocking) warp.
      setTimeout(function () {
        warp().then(function (r) {
          r.corners = corners;
          close(r);
        });
      }, 30);
    };

    function warp() {
      var p = srcPts();
      var est = estimateAspect(p, srcW, srcH);
      var longest = Math.max(dist(p[0], p[1]), dist(p[3], p[2]), dist(p[0], p[3]), dist(p[1], p[2]));
      var long = Math.max(16, Math.min(OUTPUT_MAX, Math.round(longest)));
      var outW = est.aspect >= 1 ? long : Math.round(long * est.aspect);
      var outH = est.aspect >= 1 ? Math.round(long / est.aspect) : long;
      outW = Math.max(1, outW); outH = Math.max(1, outH);

      var sd = src.getContext("2d").getImageData(0, 0, srcW, srcH).data;
      var m = squareToQuad(p);
      var out = document.createElement("canvas");
      out.width = outW; out.height = outH;
      var octx = out.getContext("2d");
      var od = octx.createImageData(outW, outH);
      var o = od.data;
      for (var y = 0; y < outH; y++) {
        var v = (y + 0.5) / outH;
        for (var x = 0; x < outW; x++) {
          var u = (x + 0.5) / outW;
          var den = m.g * u + m.h * v + 1;
          var fx = (m.a * u + m.b * v + m.c) / den - 0.5;
          var fy = (m.d * u + m.e * v + m.f) / den - 0.5;
          var oi = (y * outW + x) * 4;
          if (fx < 0) fx = 0; else if (fx > srcW - 1) fx = srcW - 1;
          if (fy < 0) fy = 0; else if (fy > srcH - 1) fy = srcH - 1;
          var x0 = fx | 0, y0 = fy | 0;
          var x1 = x0 + 1 < srcW ? x0 + 1 : x0, y1 = y0 + 1 < srcH ? y0 + 1 : y0;
          var dx = fx - x0, dy = fy - y0;
          var i00 = (y0 * srcW + x0) * 4, i10 = (y0 * srcW + x1) * 4;
          var i01 = (y1 * srcW + x0) * 4, i11 = (y1 * srcW + x1) * 4;
          var w00 = (1 - dx) * (1 - dy), w10 = dx * (1 - dy), w01 = (1 - dx) * dy, w11 = dx * dy;
          o[oi] = sd[i00] * w00 + sd[i10] * w10 + sd[i01] * w01 + sd[i11] * w11;
          o[oi + 1] = sd[i00 + 1] * w00 + sd[i10 + 1] * w10 + sd[i01 + 1] * w01 + sd[i11 + 1] * w11;
          o[oi + 2] = sd[i00 + 2] * w00 + sd[i10 + 2] * w10 + sd[i01 + 2] * w01 + sd[i11 + 2] * w11;
          o[oi + 3] = 255;
        }
      }
      octx.putImageData(od, 0, 0);
      return new Promise(function (resolve) {
        out.toBlob(function (b) {
          resolve({ blob: b, width: outW, height: outH, aspect: est.aspect, method: est.method });
        }, "image/jpeg", JPEG_QUALITY);
      });
    }

    window.addEventListener("resize", fit);
    requestAnimationFrame(fit);
  }

  function fmtAspect(a) {
    var known = [[1, "1:1"], [4 / 3, "4:3"], [3 / 2, "3:2"], [16 / 9, "16:9"], [Math.SQRT2, "A4"]];
    var r = a >= 1 ? a : 1 / a;
    var text = "1:" + r.toFixed(2);
    for (var i = 0; i < known.length; i++) {
      if (Math.abs(r - known[i][0]) / known[i][0] < 0.03) { text = known[i][1]; break; }
    }
    if (r >= 1.03) text += a >= 1 ? " landscape" : " portrait";
    return text;
  }

  function buildUI(dispW, dispH) {
    var el = document.createElement("div");
    el.className = "crop-overlay";
    el.setAttribute("role", "dialog");
    el.setAttribute("aria-modal", "true");
    el.setAttribute("aria-label", "Straighten photo");
    el.innerHTML =
      '<div class="crop-head"><b>Straighten</b><span class="crop-info"></span></div>' +
      '<div class="crop-stage"><canvas class="crop-canvas" width="' + dispW + '" height="' + dispH + '"></canvas>' +
      '<canvas class="crop-loupe" hidden></canvas></div>' +
      '<div class="crop-actions">' +
      '<button type="button" class="btn ghost crop-cancel">Cancel</button>' +
      '<button type="button" class="btn ghost crop-reset">Reset</button>' +
      '<button type="button" class="btn primary crop-apply">Done</button></div>' +
      '<p class="crop-hint">Drag the orange knobs so the white rings sit on the four corners.</p>';
    document.body.appendChild(el);
    document.body.classList.add("crop-open");
    return {
      stage: el.querySelector(".crop-stage"),
      canvas: el.querySelector(".crop-canvas"),
      loupe: el.querySelector(".crop-loupe"),
      info: el.querySelector(".crop-info"),
      cancel: el.querySelector(".crop-cancel"),
      reset: el.querySelector(".crop-reset"),
      apply: el.querySelector(".crop-apply"),
      close: function () { document.body.classList.remove("crop-open"); el.remove(); },
    };
  }

  window.CropEditor = { open: open, estimateAspect: estimateAspect, squareToQuad: squareToQuad };
})();
