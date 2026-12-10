/* mobile-cam admin: sign in, then create, re-date, revoke and remove tokens. */
(function () {
  "use strict";

  var API = "admin/api/";
  var $ = function (id) { return document.getElementById(id); };
  var mcpUrl = "";
  var newToken = "";

  function call(method, path, body) {
    var opts = { method: method, credentials: "same-origin", headers: { "X-Admin": "1" } };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    return fetch(API + path, opts).then(function (r) {
      return r.json().catch(function () { return { ok: false, error: "HTTP " + r.status }; })
        .then(function (data) {
          if (r.status === 401 && path !== "login") { show("login"); throw new Error("Signed out"); }
          if (!data.ok) throw new Error(data.error || "HTTP " + r.status);
          return data;
        });
    });
  }

  function error(msg) {
    $("error").textContent = msg || "";
    $("error").hidden = !msg;
  }

  function show(which) {
    $("login").hidden = which !== "login";
    $("panel").hidden = which !== "panel";
    $("btn-logout").hidden = which !== "panel";
    if (which === "login") $("password").focus();
  }

  function fmt(ts) {
    if (!ts) return "never";
    return new Date(ts * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  }

  function endOfDay(value) {  // "YYYY-MM-DD" -> unix time at 23:59:59 local
    var p = value.split("-");
    return Math.floor(new Date(+p[0], +p[1] - 1, +p[2], 23, 59, 59).getTime() / 1000);
  }

  function isoDate(ts) {
    var d = new Date(ts * 1000);
    var pad = function (n) { return (n < 10 ? "0" : "") + n; };
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
  }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function button(text, cls, onClick) {
    var b = el("button", "btn small " + (cls || ""), text);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }

  // ------------------------------------------------------------------ list

  function load() {
    return call("GET", "tokens").then(function (data) {
      mcpUrl = data.mcp_url;
      $("mcp-url").textContent = mcpUrl;
      render(data.tokens);
      show("panel");
    });
  }

  function render(tokens) {
    var ul = $("tokens");
    ul.textContent = "";
    $("empty").hidden = tokens.length > 0;
    tokens.forEach(function (t) { ul.appendChild(row(t)); });
  }

  function row(t) {
    var li = el("li", "tok " + t.status);
    var body = el("div", "tok-body");
    var name = el("div", "tok-name", t.name);
    name.appendChild(el("span", "badge " + t.status, t.status));
    body.appendChild(name);
    var expiry = t.status === "revoked" ? "revoked " + fmt(t.revoked_at)
      : (t.status === "expired" ? "expired " : "expires ") + fmt(t.expires_at);
    body.appendChild(el("div", "tok-meta",
      t.prefix + "…  ·  created " + fmt(t.created_at) + "  ·  " + expiry +
      "  ·  last used " + (t.last_used_at ? fmt(t.last_used_at) : "—")));
    li.appendChild(body);

    var actions = el("div", "row");
    if (t.status !== "revoked") {
      actions.appendChild(button("Expiry", "ghost", function () { editExpiry(li, t); }));
    }
    if (t.status === "active") {
      actions.appendChild(button("Revoke", "", function () {
        if (!confirm("Revoke \"" + t.name + "\"? Clients using it stop working at once.")) return;
        act(call("POST", "tokens/" + t.id + "/revoke"));
      }));
    } else {
      actions.appendChild(button("Remove", "ghost", function () {
        act(call("DELETE", "tokens/" + t.id));
      }));
    }
    li.appendChild(actions);
    return li;
  }

  function editExpiry(li, t) {
    if (li.querySelector(".edit")) return;
    var box = el("div", "edit");
    var input = el("input");
    input.type = "date";
    input.min = isoDate(Date.now() / 1000);
    input.value = t.expires_at && t.status === "active" ? isoDate(t.expires_at) : "";
    box.appendChild(input);
    box.appendChild(button("Save", "primary", function () {
      if (!input.value) { error("Pick a date, or choose No expiry."); return; }
      act(call("PATCH", "tokens/" + t.id, { expires_at: endOfDay(input.value) }));
    }));
    box.appendChild(button("No expiry", "", function () {
      act(call("PATCH", "tokens/" + t.id, { expires_at: null }));
    }));
    box.appendChild(button("Cancel", "ghost", function () { box.remove(); }));
    li.appendChild(box);
    input.focus();
  }

  function act(promise) {
    error("");
    return promise.then(load).catch(function (e) { error(e.message); });
  }

  // ---------------------------------------------------------------- create

  function chosenExpiry() {
    var v = $("expiry").value;
    if (v === "never") return null;
    if (v === "date") {
      if (!$("expiry-date").value) throw new Error("Pick an expiry date.");
      return endOfDay($("expiry-date").value);
    }
    return Math.floor(Date.now() / 1000) + Number(v) * 86400;
  }

  $("expiry").addEventListener("change", function () {
    var custom = $("expiry").value === "date";
    $("expiry-date").hidden = !custom;
    $("expiry-date").min = isoDate(Date.now() / 1000);
    if (custom) $("expiry-date").focus();
  });

  $("create").addEventListener("submit", function (ev) {
    ev.preventDefault();
    error("");
    var expires;
    try { expires = chosenExpiry(); } catch (e) { error(e.message); return; }
    call("POST", "tokens", { name: $("name").value, expires_at: expires }).then(function (data) {
      newToken = data.token;
      $("new-token-value").textContent = newToken;
      $("new-token").hidden = false;
      $("name").value = "";
      return load();
    }).catch(function (e) { error(e.message); });
  });

  function copy(text, btn) {
    navigator.clipboard.writeText(text).then(function () {
      var old = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(function () { btn.textContent = old; }, 1500);
    }, function () { error("Copy failed: select the text and copy it by hand."); });
  }

  $("btn-copy").addEventListener("click", function () { copy(newToken, this); });
  $("btn-copy-json").addEventListener("click", function () {
    copy(JSON.stringify({ mcpServers: { "mobile-cam": {
      type: "http", url: mcpUrl, headers: { Authorization: "Bearer " + newToken } } } }, null, 2), this);
  });
  $("btn-dismiss").addEventListener("click", function () {
    newToken = "";
    $("new-token-value").textContent = "";
    $("new-token").hidden = true;
  });

  // --------------------------------------------------------------- sign-in

  $("login").addEventListener("submit", function (ev) {
    ev.preventDefault();
    error("");
    call("POST", "login", { password: $("password").value }).then(function () {
      $("password").value = "";
      return load();
    }).catch(function (e) { error(e.message); });
  });

  $("btn-logout").addEventListener("click", function () {
    call("POST", "logout").then(function () { show("login"); }).catch(function (e) { error(e.message); });
  });

  load().catch(function () { show("login"); error(""); });
})();
