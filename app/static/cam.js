// Phone page: capture -> preview -> (straighten) -> send.
(function () {
  "use strict";

  var SEND_MAX = 2048; // long edge for un-straightened uploads
  var sid = location.pathname.split("/").filter(Boolean).pop();
  var api = "../api/";

  var $ = function (id) { return document.getElementById(id); };
  var original = null; // HTMLImageElement of the photo as taken
  var corners = null; // last straighten corners (to reopen the editor)
  var current = null; // { blob, width, height, straightened }
  var expiresAt = 0;
  var pollTimer = null;

  function show(name) {
    document.querySelectorAll(".view").forEach(function (v) {
      v.hidden = v.getAttribute("data-view") !== name;
    });
    error("");
  }

  function error(msg) {
    $("error").textContent = msg;
    $("error").hidden = !msg;
  }

  function gone(title, text) {
    $("gone-title").textContent = title;
    $("gone-text").textContent = text;
    $("timer").textContent = "";
    expiresAt = 0;
    show("gone");
  }

  function tick() {
    if (!expiresAt) return;
    var left = Math.max(0, Math.round((expiresAt - Date.now()) / 1000));
    $("timer").textContent = Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
    if (left === 0) gone("Link expired", "Ask your agent for a new photo request.");
  }
  setInterval(tick, 1000);

  function loadSession() {
    return fetch(api + "session/" + encodeURIComponent(sid), { cache: "no-store" }).then(function (r) {
      return r.ok ? r.json() : null;
    });
  }

  loadSession().then(function (s) {
    if (!s) return gone("Link expired", "This photo request has expired or was already delivered. Ask your agent for a new one.");
    expiresAt = Date.now() + s.expires_in * 1000;
    tick();
    if (s.prompt) $("prompt").textContent = s.prompt;
    show("capture");
  }).catch(function () {
    show("capture");
    error("Could not reach the server.");
  });

  // ---------------------------------------------------------------- capture

  function onFile(e) {
    var file = e.target.files && e.target.files[0];
    e.target.value = "";
    if (!file) return;
    var url = URL.createObjectURL(file);
    var img = new Image();
    img.onload = function () {
      original = img;
      corners = null;
      // Draw through a canvas so EXIF rotation is baked in and HEIC/huge
      // images are converted to a modest JPEG before upload.
      var s = Math.min(SEND_MAX / img.naturalWidth, SEND_MAX / img.naturalHeight, 1);
      var c = document.createElement("canvas");
      c.width = Math.round(img.naturalWidth * s);
      c.height = Math.round(img.naturalHeight * s);
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      c.toBlob(function (b) {
        setCurrent({ blob: b, width: c.width, height: c.height, straightened: false });
      }, "image/jpeg", 0.9);
    };
    img.onerror = function () {
      URL.revokeObjectURL(url);
      error("That file could not be read as an image.");
    };
    img.src = url;
  }
  $("cam-input").addEventListener("change", onFile);
  $("lib-input").addEventListener("change", onFile);

  // ---------------------------------------------------------------- preview

  var previewUrl = null;
  function setCurrent(c) {
    current = c;
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = URL.createObjectURL(c.blob);
    $("preview-img").src = previewUrl;
    $("preview-meta").textContent =
      c.width + "×" + c.height + " · " + Math.round(c.blob.size / 1024) + " KB" +
      (c.straightened ? " · straightened (" + c.method + ")" : "");
    $("btn-straighten").textContent = c.straightened ? "Adjust" : "Straighten";
    show("preview");
  }

  $("btn-retake").onclick = function () { show("capture"); };

  $("btn-straighten").onclick = function () {
    if (!original) return;
    window.CropEditor.open(original, corners).then(function (r) {
      if (!r || !r.blob) return;
      corners = r.corners;
      setCurrent({ blob: r.blob, width: r.width, height: r.height, straightened: true, method: r.method });
    });
  };

  $("btn-send").onclick = function () {
    var btn = $("btn-send");
    btn.disabled = true;
    btn.textContent = "Sending…";
    fetch(api + "upload/" + encodeURIComponent(sid), {
      method: "POST",
      headers: { "Content-Type": "image/jpeg" },
      body: current.blob,
    })
      .then(function (r) { return r.json().catch(function () { return { ok: false }; }); })
      .then(function (res) {
        if (res.ok) {
          $("sent-title").textContent = "Sent";
          $("sent-text").textContent = "Waiting for your agent to pick it up…";
          $("btn-again").hidden = false;
          show("sent");
          startPolling();
        } else if (res.error === "expired") {
          gone("Link expired", "Ask your agent for a new photo request.");
        } else {
          error("Upload failed: " + (res.error || "server error"));
        }
      })
      .catch(function () { error("Upload failed. Check your connection and try again."); })
      .finally(function () { btn.disabled = false; btn.textContent = "Send"; });
  };

  // ------------------------------------------------------------------- sent

  // Once the agent fetches the photo the session is deleted, so a 404 here
  // means "delivered".
  function startPolling() {
    clearInterval(pollTimer);
    pollTimer = setInterval(function () {
      loadSession().then(function (s) {
        if (s) return;
        clearInterval(pollTimer);
        $("timer").textContent = "";
        expiresAt = 0;
        $("sent-title").textContent = "Delivered";
        $("sent-text").textContent = "Your agent has the photo and it has been deleted from the server. You can close this page.";
        $("btn-again").hidden = true;
      }).catch(function () { /* keep trying */ });
    }, 2500);
  }

  $("btn-again").onclick = function () {
    clearInterval(pollTimer);
    show("capture");
  };
})();
