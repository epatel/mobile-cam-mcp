// Phone page.
//
// One photo:      capture -> preview -> Send (upload + finish).
// Several photos: list (checklist of named shots + extras) -> per slot
//                 capture -> preview -> Use (upload) -> list -> Send all.
// Each photo uploads as soon as it is accepted; "Send" finishes the session,
// which is what the agent's get_photo waits for.
(function () {
  "use strict";

  var SEND_MAX = 2048; // long edge for un-straightened uploads
  var sid = location.pathname.split("/").filter(Boolean).pop();
  var api = "../api/";
  var $ = function (id) { return document.getElementById(id); };

  var state = null; // last /api/session response
  var single = false; // one photo, no checklist
  var notes = loadNotes(); // slot -> note text
  var thumbs = {}; // slot -> object URL of the local copy
  var target = null; // slot being captured ("new" for an extra)
  var original = null; // HTMLImageElement of the photo as taken
  var corners = null; // last straighten corners
  var current = null; // { blob, width, height, straightened, method }
  var expiresAt = 0;
  var pollTimer = null;
  var confirmMissing = false;

  // ------------------------------------------------------------------ utils

  function show(name) {
    document.querySelectorAll(".view").forEach(function (v) {
      v.hidden = v.getAttribute("data-view") !== name;
    });
    error("");
    window.scrollTo(0, 0);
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

  var EXPIRED = "This photo request has expired or was already delivered. Ask your agent for a new one.";

  function tick() {
    if (!expiresAt) return;
    var left = Math.max(0, Math.round((expiresAt - Date.now()) / 1000));
    $("timer").textContent = Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
    if (left === 0) gone("Link expired", "Ask your agent for a new photo request.");
  }
  setInterval(tick, 1000);

  function loadNotes() {
    try { return JSON.parse(sessionStorage.getItem("notes:" + sid)) || {}; } catch (_) { return {}; }
  }
  function saveNotes() {
    try { sessionStorage.setItem("notes:" + sid, JSON.stringify(notes)); } catch (_) { /* private mode */ }
  }

  function call(method, path, body, type) {
    var opts = { method: method, cache: "no-store", headers: {} };
    if (body !== undefined) {
      opts.body = body;
      opts.headers["Content-Type"] = type || "application/json";
    }
    return fetch(api + path, opts).then(function (r) {
      return r.json().catch(function () { return { ok: false, error: "server error" }; });
    });
  }

  function slotById(id) {
    return state.slots.filter(function (s) { return s.slot === id; })[0];
  }

  function fail(res) {
    if (res.error === "expired") return gone("Link expired", EXPIRED);
    if (res.error === "already sent") return gone("Already sent", "These photos were already sent to your agent.");
    error("Something went wrong: " + (res.error || "server error"));
  }

  // ------------------------------------------------------------------ load

  function refresh() {
    return call("GET", "session/" + encodeURIComponent(sid)).then(function (s) {
      if (!s.ok) { gone("Link expired", EXPIRED); return null; }
      state = s;
      expiresAt = Date.now() + s.expires_in * 1000;
      tick();
      return s;
    });
  }

  refresh().then(function (s) {
    if (!s) return;
    if (s.done) return showSent();
    single = s.max_photos === 1;
    document.querySelectorAll(".title").forEach(function (h) {
      h.textContent = s.title || (single ? "A photo" : "Photos");
    });
    if (single) show("capture"); else renderList();
  }).catch(function () {
    show("gone");
    error("Could not reach the server.");
  });

  // --------------------------------------------------------------- checklist

  function renderList() {
    var ul = $("slots");
    ul.textContent = "";
    state.slots.forEach(function (s, i) {
      var li = document.createElement("li");
      li.className = "slot" + (s.taken ? " taken" : "");

      var thumb = document.createElement("div");
      thumb.className = "thumb";
      if (s.taken) {
        var img = document.createElement("img");
        img.alt = "";
        img.src = thumbs[s.slot] || api + "photo/" + encodeURIComponent(sid) + "/" + s.slot;
        thumb.appendChild(img);
      } else {
        thumb.textContent = String(i + 1);
      }

      var body = document.createElement("div");
      body.className = "slot-body";
      var label = document.createElement("div");
      label.className = "slot-label";
      label.textContent = s.label;
      body.appendChild(label);
      if (s.taken) {
        var note = document.createElement("input");
        note.className = "note";
        note.type = "text";
        note.maxLength = 300;
        note.placeholder = "Add a note (optional)";
        note.value = notes[s.slot] || "";
        note.addEventListener("input", function () { notes[s.slot] = note.value; saveNotes(); });
        body.appendChild(note);
      } else {
        var links = document.createElement("div");
        links.className = "slot-sub";
        links.appendChild(button("link small", "from library", function () { take(s.slot, "library"); }));
        body.appendChild(links);
      }

      var actions = document.createElement("div");
      actions.className = "slot-actions";
      if (s.taken) {
        actions.appendChild(button("btn ghost small", "Retake", function () { take(s.slot, "camera"); }));
        if (s.extra) actions.appendChild(button("btn ghost small icon", "✕", function () { removeExtra(s.slot); }, "Remove"));
      } else {
        actions.appendChild(button("btn small", "Take", function () { take(s.slot, "camera"); }));
      }

      li.appendChild(thumb);
      li.appendChild(body);
      li.appendChild(actions);
      ul.appendChild(li);
    });

    var extras = state.slots.filter(function (s) { return s.extra; }).length;
    var left = state.extras_allowed - extras;
    $("btn-extra").hidden = state.extras_allowed === 0;
    $("btn-extra").disabled = left <= 0;
    $("btn-extra").textContent = left > 0 ? "+ Add extra photo (" + left + " left)" : "No more extra photos";
    renderSendBar();
    show("list");
  }

  function button(cls, text, onClick, aria) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = cls;
    b.textContent = text;
    if (aria) b.setAttribute("aria-label", aria);
    b.addEventListener("click", onClick);
    return b;
  }

  function missing() {
    return state.slots.filter(function (s) { return !s.extra && !s.taken; });
  }

  function renderSendBar() {
    var taken = state.slots.filter(function (s) { return s.taken; }).length;
    var miss = missing();
    var btn = $("btn-send-all");
    btn.disabled = taken === 0;
    if (confirmMissing && miss.length) {
      btn.textContent = "Send without " + miss.map(function (s) { return s.label; }).join(", ") + "?";
    } else {
      btn.textContent = taken > 1 ? "Send " + taken + " photos" : "Send";
    }
    $("send-meta").textContent = taken === 0
      ? "Take at least one photo."
      : miss.length ? miss.length + " still to take." : "All set.";
  }

  $("btn-extra").onclick = function () { take("new", "camera"); };

  function removeExtra(slot) {
    call("DELETE", "photo/" + encodeURIComponent(sid) + "/" + slot).then(function (res) {
      if (!res.ok) return fail(res);
      delete notes[slot];
      saveNotes();
      return refresh().then(function (s) { if (s) renderList(); });
    });
  }

  $("btn-send-all").onclick = function () {
    if (missing().length && !confirmMissing) {
      confirmMissing = true;
      renderSendBar();
      return;
    }
    finish($("btn-send-all"));
  };

  // ---------------------------------------------------------------- capture

  document.querySelectorAll("[data-take]").forEach(function (b) {
    b.addEventListener("click", function () { take("s0", b.getAttribute("data-take")); });
  });

  function take(slot, source) {
    target = slot;
    $(source === "library" ? "lib-input" : "cam-input").click();
  }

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
      // images become a modest JPEG before upload.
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
    var s = target === "new" ? null : slotById(target);
    $("preview-label").textContent = single ? "" : (s ? s.label : "Extra photo");
    $("preview-label").hidden = single;
    $("btn-straighten").textContent = c.straightened ? "Adjust" : "Straighten";
    $("btn-use").textContent = single ? "Send" : "Use";
    show("preview");
  }

  $("btn-retake").onclick = function () {
    if (single) show("capture"); else renderList();
  };

  $("btn-straighten").onclick = function () {
    if (!original) return;
    window.CropEditor.open(original, corners).then(function (r) {
      if (!r || !r.blob) return;
      corners = r.corners;
      setCurrent({ blob: r.blob, width: r.width, height: r.height, straightened: true, method: r.method });
    });
  };

  $("btn-use").onclick = function () {
    var btn = $("btn-use");
    var label = btn.textContent;
    btn.disabled = true;
    btn.textContent = single ? "Sending…" : "Uploading…";
    call("POST", "upload/" + encodeURIComponent(sid) + "/" + target, current.blob, "image/jpeg")
      .then(function (res) {
        if (!res.ok) return fail(res);
        thumbs[res.slot] = URL.createObjectURL(current.blob);
        if (single) return finish(btn);
        confirmMissing = false;
        return refresh().then(function (s) { if (s) renderList(); });
      })
      .catch(function () { error("Upload failed. Check your connection and try again."); })
      .finally(function () { btn.disabled = false; btn.textContent = label; });
  };

  // ------------------------------------------------------------------ send

  function finish(btn) {
    var label = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Sending…";
    return call("POST", "finish/" + encodeURIComponent(sid), JSON.stringify({ notes: notes }))
      .then(function (res) {
        if (!res.ok) return fail(res);
        showSent();
      })
      .catch(function () { error("Sending failed. Check your connection and try again."); })
      .finally(function () { btn.disabled = false; btn.textContent = label; });
  }

  // Once the agent fetches the photos the session is deleted, so a 404 here
  // means "delivered".
  function showSent() {
    $("sent-title").textContent = "Sent";
    $("sent-text").textContent = "Waiting for your agent to pick " + (single ? "it" : "them") + " up…";
    show("sent");
    clearInterval(pollTimer);
    pollTimer = setInterval(function () {
      call("GET", "session/" + encodeURIComponent(sid)).then(function (s) {
        if (s.ok) return;
        clearInterval(pollTimer);
        $("timer").textContent = "";
        expiresAt = 0;
        try { sessionStorage.removeItem("notes:" + sid); } catch (_) { /* ignore */ }
        $("sent-title").textContent = "Delivered";
        $("sent-text").textContent = "Your agent has the photo" + (single ? "" : "s") +
          " and the server has deleted " + (single ? "it" : "them") + ". You can close this page.";
      }).catch(function () { /* keep trying */ });
    }, 2500);
  }
})();
