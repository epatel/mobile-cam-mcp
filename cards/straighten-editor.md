# straighten-editor

The phone-side perspective editor in `app/static/crop.js` (`window.CropEditor`), used by `app/static/cam.js`.

## What it does

The user drags four corners (TL, TR, BR, BL, stored as 0..1 of the image) onto a
rectangle in the photo, such as a page, screen or whiteboard. "Done" warps that quad
into a straight rectangle (inverse projective map, bilinear sampling, long edge ≤1568)
and returns `{blob, width, height, aspect, method, corners}`. `cam.js` keeps `corners`
so that "Adjust" reopens the editor where the user left it.

## Aspect ratio: the non-obvious part

`estimateAspect(p, W, H)` recovers the true width/height of the photographed rectangle
with Zhang & He's whiteboard method. It solves the focal length from the quad, then
measures the two edge vectors in camera space. It **assumes the principal point is
the image centre**, which is true for an uncropped phone photo and wrong for a cropped
or library image. Results by `method`:

- `perspective`: the normal case. Exact for a real pinhole projection.
- `affine`: the quad is nearly fronto-parallel, so the focal length is irrelevant and
  the plain edge ratio is used.
- `edges`: a fallback (mean of opposite edges) when the geometry is degenerate or the
  focal length is implausible (outside 0.35–6 × long edge). A hand-drawn quad that no
  real camera could produce lands here.

The ratio is clamped to 1:6..6:1. `tests/aspect.test.js` projects known rectangles
(A4, 16:9, square, credit card) through a synthetic camera and requires <1% error. Run
it after any change to the math: `node tests/aspect.test.js`.

## Touch UX decisions (from record-play-request's crop.js)

- Each corner has a knob pushed inward by `KNOB_OFFSET` CSS px, so the finger never
  covers the point being placed. Drag keeps the grab offset, so nothing jumps.
- All sizes are in CSS px and converted with `k()` (canvas px per CSS px). The canvas
  is scaled to fit, so fixed canvas-px sizes would shrink on a phone.
- A loupe magnifies the true corner while dragging, drawn from the full-resolution
  source canvas, on the side away from the finger.
- Images over `SOURCE_MAX` (2400) are downsampled before warping to cap memory. The warp
  is a blocking JS loop; `setTimeout` lets the button show "Working…" first.
