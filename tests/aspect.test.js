// node tests/aspect.test.js
// Projects known rectangles through a synthetic pinhole camera at various
// poses and checks that CropEditor.estimateAspect recovers their aspect.
"use strict";
const fs = require("fs");
const path = require("path");
const assert = require("assert");

global.window = {};
eval(fs.readFileSync(path.join(__dirname, "../app/static/crop.js"), "utf8"));
const { estimateAspect } = window.CropEditor;

const W = 4032, H = 3024, F = 3100; // typical phone main camera

function rot(ax, ay, az) {
  const [cx, sx, cy, sy, cz, sz] = [Math.cos(ax), Math.sin(ax), Math.cos(ay), Math.sin(ay), Math.cos(az), Math.sin(az)];
  const Rx = [[1, 0, 0], [0, cx, -sx], [0, sx, cx]];
  const Ry = [[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]];
  const Rz = [[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]];
  const mul = (A, B) => A.map((r) => B[0].map((_, j) => r.reduce((s, v, k) => s + v * B[k][j], 0)));
  return mul(Rz, mul(Ry, Rx));
}

function project(w, h, R, t) {
  // TL, TR, BR, BL in the rectangle's plane
  return [[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]].map(([x, y]) => {
    const X = R[0][0] * x + R[0][1] * y + t[0];
    const Y = R[1][0] * x + R[1][1] * y + t[1];
    const Z = R[2][0] * x + R[2][1] * y + t[2];
    return [W / 2 + (F * X) / Z, H / 2 + (F * Y) / Z];
  });
}

const cases = [
  { w: 210, h: 297, a: [0.5, 0.1, 0.05], t: [0, 0, 600] }, // A4 portrait, strong tilt
  { w: 297, h: 210, a: [-0.4, 0.35, -0.2], t: [40, -30, 700] }, // A4 landscape
  { w: 160, h: 90, a: [0.2, -0.5, 0.1], t: [-50, 20, 500] }, // 16:9 screen
  { w: 100, h: 100, a: [0.6, 0.3, 0.7], t: [0, 0, 450] }, // square cover
  { w: 300, h: 200, a: [0, 0, 0.1], t: [0, 0, 800] }, // fronto-parallel (affine path)
  { w: 85.6, h: 54, a: [0.3, 0.3, 0], t: [10, 10, 200] }, // credit card
];

let ok = 0;
for (const c of cases) {
  const p = project(c.w, c.h, rot(...c.a), c.t);
  const naive = ((Math.hypot(p[0][0] - p[1][0], p[0][1] - p[1][1]) + Math.hypot(p[3][0] - p[2][0], p[3][1] - p[2][1])) / 2) /
    ((Math.hypot(p[0][0] - p[3][0], p[0][1] - p[3][1]) + Math.hypot(p[1][0] - p[2][0], p[1][1] - p[2][1])) / 2);
  const est = estimateAspect(p, W, H);
  const truth = c.w / c.h;
  const err = Math.abs(est.aspect - truth) / truth;
  console.log(`truth ${truth.toFixed(3)}  est ${est.aspect.toFixed(3)} (${est.method})  naive ${naive.toFixed(3)}  err ${(err * 100).toFixed(2)}%`);
  assert(err < 0.01, "aspect off by more than 1%");
  ok++;
}
console.log(`${ok}/${cases.length} ok`);
