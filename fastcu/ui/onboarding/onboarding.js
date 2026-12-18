// OpenDive's first-run onboarding: four steps (Welcome, Try it, Where it lives, Add your contacts). The Mac side
// (fastcu/ui/mac_onboarding.py) sends window.onboarding.update(state) once with the keys to show (and later
// {contacts} after Import Contacts), and window.onboarding.event(e) for what happens live: {type: "keys", down},
// and the engine's word / command / result / state events (fastcu/ui/events.py). The page sends
// {cmd: "ready" | "done" | "settings" | "step" | "contacts" | "privacy"}.
(function () {
  "use strict";
  // the menu-bar bird, inline: the app bundle keeps it outside the folder this page may read
  var BIRD = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAACQAAAAkCAYAAADhAJiYAAACy0lEQVR4nO2YTYiNURjHf/djGgojixELG1/RiKhZKrKRfBSxGGVlg5IiC8WspGRrJVnYSzakWMssrJRSRNmITI3GuPd9j8V5ns65Z97zft07M5J/nc5733Oe5/zP8/zPc+69sHhoLOJauVgB7FpqEgAt6Q8CBtiOjVIragE0F5gUQFv6m1hiuVhIQqqZUSFyGBgHEnKiVIVQK89RDqkt0jeBSxXtS6FFuROjm32JjVAKzADr5H3tU6eGp4EDGQvGyDRk8Z9C6Lf0Z2VOO9u0GJqmV+LwNrCswKm+vyI2HaCLjdKjwG9lqPOr4tAAU8BYhFRT2irgi9gk0gzwGbehWmnTnewR53PieBo4HpBqes8PZF5Xem0JsNWbXwta0N7SqwcDXA5IAdzIIWNwWuw7bZM4TaTegrdkfBS4HyHjvzuVsYlK0NBuwkZHtaT6MMBTrGZiZHQjBpjolxC48D4JnPupyCPjjx0NfPZFaH8GCV0sJU7GeOPjgyAELsTPKI5GjMwPYI34mXfs2x5LNQjRwJ2yDjAizWQ5zEGK1eIU8F2e0yIjXbgdkFWMicOslBU11dwZ8RUV9AS2wK2NjDeBncAd3L1UlYzq6z2wHBf1eWgDJ4BjwDfgI/BBnlvYurIZ2ObZaOjLQmXQAM4Ds+I7iRkMAY9L7FKLYZXI+NHUil7qZA3j6ssstvjpDZ3UJGI823OyTmEh1Jt5Dpu2e9ibeAgncP1uUwd6EmeoeJH6IruAE2+XarVG56feZwO8Ft+VSWl+d2DvplBDfgq1JWTryz+Jv4ANdUhBr+iOAC8oH6GHwEWPXAdXfw5l+C+NUDe7gevAc2xpmMam9SvwBrgL7PXm7wPe0ZvK0sLOQ9YvjGFsfVoPrA7G/G+MK2UTn4TUtUEQCheK5T+8ZvznEeAksFE+D/xPBz2RReWg8Hf8UqGBjeBf83fMf/zb+APVxzpsJin36AAAAABJRU5ErkJggg==";
  var S = { step: 0, hold: ["⌃", "⌥"], holdNames: ["control", "option"], listen: "⌃⌥Space", type: "⌃⌥T",
            listenCaps: ["⌃", "⌥", "Space"], listenNames: ["control", "option", ""],
            icon: "../settings/icon-256.png", bird: BIRD, contacts: null };
  var LAST = 3;
  function fresh() { return { down: false, listening: false, words: [], ok: null, failed: false }; }
  var T = fresh();
  var root = document.getElementById("app");

  function send(c) {
    try { window.webkit.messageHandlers.onboarding.postMessage(c); } catch (e) { /* a browser preview */ }
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }
  function holdLabel() { return S.hold.join(""); }

  function dots() {
    return '<div class="dots" aria-hidden="true">' + [0, 1, 2, 3].map(function (i) {
      return '<i' + (i === S.step ? ' class="on"' : "") + "></i>";
    }).join("") + "</div>";
  }
  function foot(left, right) {
    return '<div class="foot"><div>' + left + "</div>" + dots() + '<div class="right">' + right + "</div></div>";
  }

  function tryParts() {
    var hold = S.step === 0, keys = hold ? esc(holdLabel()) : esc(S.listen);
    var on = hold ? T.down : T.listening;
    var title, sub, line, cls;
    if (T.ok) {
      title = hold ? "That's all there is to it" : "And it turned itself off";
      sub = hold ? "Hold " + keys + ", say what you want, and let go."
        : "Press " + keys + " to talk hands-free. It stops listening when you're done.";
      line = '<span class="check">✓</span><div class="said"><bdi>' + esc(T.ok) + "</bdi></div>";
      cls = "ok";
    } else {
      title = hold ? "Hold " + keys + " and say “open Calculator”" : "Now press " + keys + " and say it";
      sub = T.failed ? "That didn't work. Try “open Calculator” again."
        : hold ? "Let go when you're done." : "No need to hold anything. It stops listening by itself.";
      var said = T.words.join(" ");
      line = '<div class="bars"><i></i><i></i><i></i><i></i><i></i></div>' +
        '<div class="said' + (said ? "" : " hint") + '"><bdi>' +
        esc(said || (on || T.listening ? "Listening…" : "Your words show up here")) + "</bdi></div>";
      cls = on || T.listening ? "on" : "idle";
    }
    return { title: title, sub: sub, line: line, cls: cls, on: on };
  }

  function tryIt() {
    var hold = S.step === 0, caps = hold ? S.hold : S.listenCaps, names = hold ? S.holdNames : S.listenNames;
    var keys = caps.map(function (k, i) {
      return '<div class="k"><kbd' + (k.length > 1 ? ' class="wide"' : "") + ">" + esc(k) + "</kbd><span>" +
        esc(names[i] || "") + "</span></div>";
    }).join("");
    return '<section class="step enter">' + (hold ? '<p class="eyebrow">Welcome to OpenDive</p>' : "") +
      '<div class="keys">' + keys + '</div><h1 id="t-title"></h1><p class="sub" id="t-sub"></p>' +
      '<div class="live idle" id="t-live"></div>' +
      (hold ? "" : '<p class="stop"><kbd class="mini">esc</kbd><kbd class="mini">esc</kbd>Press Esc twice to stop anytime</p>') +
      "</section>" +
      foot('<button class="link" data-skip>Skip</button>', '<button class="btn" id="t-next" data-next disabled>Next</button>');
  }

  // Try it changes in place (no re-render: the step's fade-in would replay at every key press and word)
  var shown = {};
  function updateTry() {
    var p = tryParts();
    var set = function (id, key, val, fn) { if (shown[key] !== val) { shown[key] = val; fn(document.getElementById(id), val); } };
    Array.prototype.forEach.call(root.querySelectorAll("kbd"), function (k) { k.classList.toggle("on", p.on); });
    set("t-title", "title", p.title, function (el, v) { el.innerHTML = v; });
    set("t-sub", "sub", p.sub, function (el, v) { el.innerHTML = v; });
    set("t-live", "cls", p.cls, function (el, v) { el.className = "live " + v; });
    // the bars keep animating across word updates: only the words' element is replaced
    var live = document.getElementById("t-live");
    if (shown.lineKind !== p.cls) {
      shown.lineKind = p.cls; shown.line = p.line; live.innerHTML = p.line;
    } else if (shown.line !== p.line) {
      shown.line = p.line;
      var tmp = document.createElement("div"); tmp.innerHTML = p.line;
      var said = live.querySelector(".said"), nsaid = tmp.querySelector(".said");
      if (said && nsaid) said.replaceWith(nsaid); else live.innerHTML = p.line;
    }
    var next = document.getElementById("t-next");
    if (next) { next.disabled = !T.ok; if (T.ok) next.setAttribute("autofocus", ""); }
  }

  function lives() {
    return '<section class="step enter"><div class="menubar" aria-hidden="true"><div class="strip"><svg class="wifi" viewBox="0 0 16 12" fill="currentColor"><path d="M8 11.2a1.3 1.3 0 1 0 0-2.6 1.3 1.3 0 0 0 0 2.6z"/><path d="M8 5.6c1.5 0 2.9.6 3.9 1.6l-1.2 1.2A3.8 3.8 0 0 0 8 7.3c-1 0-2 .4-2.7 1.1L4.1 7.2C5.1 6.2 6.5 5.6 8 5.6z"/><path d="M8 2.2c2.5 0 4.8 1 6.5 2.7l-1.2 1.2A7.5 7.5 0 0 0 8 3.9c-2.1 0-4 .8-5.3 2.2L1.5 4.9C3.2 3.2 5.5 2.2 8 2.2z"/></svg>' +
      '<span class="bird"><img src="' + esc(S.bird) + '" alt=""></span><span>Thu 5:30 PM</span></div>' +
      '<div class="menu"><div>Start Listening<span>' + esc(S.listen) + "</span></div>" +
      "<div>Type a Command…<span>" + esc(S.type) + "</span></div><hr>" +
      "<div>Settings…<span>⌘,</span></div></div></div>" +
      "<h1>OpenDive lives in your menu bar</h1>" +
      '<p class="sub">Click the bird for Settings, or to type a command. Press ' + esc(S.listen) +
      " to talk without holding anything.</p></section>" +
      foot('<button class="link" data-settings>Open Settings</button>', '<button class="btn" data-next autofocus>Next</button>');
  }

  // Add your contacts: Import Contacts adds everyone not in Settings › Memory › People yet. The button sits in
  // the middle of the page (owner 12-18: no pill, the privacy line is plain subtext, Skip bottom right)
  function people() {
    var faces = ["S", "M", "A"].map(function (c) { return "<i>" + c + "</i>"; }).join("");
    return '<section class="step enter"><div class="faces" aria-hidden="true">' + faces + "</div>" +
      "<h1>Add your contacts</h1>" +
      '<p class="sub">OpenDive learns their names, so<br>“text Sam that I\'m running late” just works.</p>' +
      '<p class="fine">Names, numbers and emails are saved on this Mac.</p>' +
      '<button class="btn big" id="p-btn" autofocus></button>' +
      '<div class="pstatus" id="p-live" aria-live="polite"></div></section>' +
      foot("", '<button class="link" id="p-skip" data-done>Skip</button>');
  }
  function updatePeople() {
    var c = S.contacts || {}, live = document.getElementById("p-live"), b = document.getElementById("p-btn");
    if (!live || !b) return;
    var n = c.added, ok = typeof n === "number";
    live.className = "pstatus" + (c.busy ? " on" : ok ? " ok" : c.error ? " err" : "");
    if (c.busy) live.innerHTML = "Reading Contacts…";
    else if (ok) live.innerHTML = '<span class="check">✓</span> ' +
      esc(n ? "Added " + n + " " + (n === 1 ? "person" : "people") : "Everyone's already here");
    else if (c.error) live.innerHTML = esc(c.denied ? "OpenDive can't read Contacts yet." : c.error) +
      (c.denied ? ' <button class="link" data-privacy>Open System Settings</button>' : "");
    else live.innerHTML = "";
    b.disabled = !!c.busy;
    b.textContent = ok ? "Done" : c.busy ? "Importing…" : c.error ? "Try Again" : "Import Contacts";
    b.toggleAttribute("data-done", ok);
    b.toggleAttribute("data-import", !ok);
    document.getElementById("p-skip").style.visibility = ok ? "hidden" : "";
  }

  function render() {
    root.innerHTML = [tryIt, tryIt, lives, people][S.step]();
    shown = {};
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    if (S.step < 2) updateTry();
    if (S.step === LAST) updatePeople();
  }

  function go(n) {
    S.step = Math.max(0, Math.min(LAST, n));
    T = fresh();
    send({ cmd: "step", step: S.step });
    render();
  }

  root.addEventListener("click", function (ev) {
    var t = ev.target.closest("button");
    if (!t || t.disabled) return;
    if (t.hasAttribute("data-next")) go(S.step + 1);
    else if (t.hasAttribute("data-skip")) go(2);
    else if (t.hasAttribute("data-done")) send({ cmd: "done" });
    else if (t.hasAttribute("data-settings")) send({ cmd: "settings" });
    else if (t.hasAttribute("data-import")) send({ cmd: "contacts" });
    else if (t.hasAttribute("data-privacy")) send({ cmd: "privacy" });
  });
  document.addEventListener("mousedown", function () { document.body.classList.remove("kb"); });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Tab") document.body.classList.add("kb");
    if (ev.key === "Escape") send({ cmd: "done" });
    if (ev.key === "Enter") {                    // Return presses the step's button (no focus ring drawn for it)
      var b = root.querySelector("[autofocus]:not(:disabled)");
      if (b) b.click();
    }
  });

  function event(e) {
    if (!e || !e.type) return;
    if (e.type === "keys") T.down = !!e.down;
    else if (e.type === "state") T.listening = e.state === "listening";
    else if (e.type === "command" && e.phase === "start") { T.words = []; T.failed = false; }
    else if (e.type === "word") {
      var i = typeof e.i === "number" ? e.i : T.words.length;
      T.words[i] = e.text;
      T.words = T.words.slice(0, i + 1);
    } else if (e.type === "result") {
      if (e.status === "done") T.ok = e.label || "Done";
      else if (e.status !== "ignored" && e.status !== "none") T.failed = true;
    } else return;
    if (S.step < 2) updateTry();
  }

  window.onboarding = {
    update: function (s) {
      var only = Object.keys(s).length === 1 && "contacts" in s && S.step === LAST && document.getElementById("p-btn");
      for (var k in s) if (Object.prototype.hasOwnProperty.call(s, k)) S[k] = s[k];
      if (only) updatePeople(); else render();     // the import's result changes the step in place
    },
    event: event,
    // previews (fastcu/ui/mac_onboarding.py snapshot): a given look without a live engine
    preview: function (step, t, contacts) {
      S.step = step;
      S.contacts = contacts || null;
      T = fresh();
      for (var k in t || {}) T[k] = t[k];
      render();
    }
  };
  render();
  send({ cmd: "ready" });
})();
