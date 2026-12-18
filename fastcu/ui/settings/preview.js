/* A stand-in host for the settings page in a browser (preview.html, the published preview). It keeps a copy of
   the state (window.__initialState, written by scripts/settings_preview.py from the real fastcu.ui.prefs.Prefs)
   and answers the page's commands the way fastcu/ui/prefs.py does, with pretend delays. Nothing is saved. */
(function () {
  "use strict";
  var S = JSON.parse(JSON.stringify(window.__initialState));
  function push() { setTimeout(function () { window.opendive.update(JSON.parse(JSON.stringify(S))); }, 0); }
  function flash(kind, text) { S.flash = { kind: kind, text: text }; }
  function ready() {
    var h = S.handoff, v = S.settings, p = h.provider;
    var ok = !!h.connected[p];
    h.ready = ok;
    h.why = ok ? "" : { anthropic: "no Anthropic API key (add one above)", openai: "no OpenAI API key (add one above)",
      chatgpt: "not signed in to ChatGPT", aws: "no AWS credentials found (aws configure / aws sso login)" }[p];
    if (v["handoff.mode"] !== "online") h.ready = ok;
  }
  var DEF = { anthropic: "claude-sonnet-5-5", chatgpt: "gpt-6-luna", openai: "gpt-6-luna", aws: "us.openai.gpt-6.1-sol" };
  var KEYS = { anthropic: "anthropic-api-key", openai: "openai-api-key", typesafe: "typesafe-api-key" };
  function actions() {
    var a = S.actions, k = S.handoff.keys["typesafe-api-key"] || {};
    a.key = k;
    a.current = a.chosen === "jev" && k.saved ? "jev" : "kinglet";
    if (a.running) a.running.on = a.current === "jev";
  }
  window.__mockHost = function (c) {
    S.flash = null;
    var v = S.settings, h = S.handoff;
    switch (c.cmd) {
      case "ready": break;
      case "pane": S.pane = c.pane; break;
      case "set":
        if (c.key === "speech.model") {
          if (c.value === "parakeet" && !S.speech.parakeet_ready) { flash("error", "Parakeet needs the parakeet-mlx package first."); break; }
          v[c.key] = c.value; S.speech.loading = c.value;
          setTimeout(function () { S.speech.loading = null; S.speech.current = c.value; push(); }, 1600);
        } else {
          v[c.key] = c.value;
          if (c.key === "actions.model") S.actions.chosen = c.value;
        }
        break;
      case "online": v["handoff.mode"] = c.on ? "online" : "local"; break;
      case "goal": v["goal.on"] = !!c.on; if (c.on && v["goal.picker"] === "auto") v["goal.picker"] = "handoff"; break;
      case "provider":
        h.provider = c.provider;
        var ids = (h.models[c.provider] || []).map(function (m) { return m.id; });
        if (ids.indexOf(v["handoff.model"]) < 0) v["handoff.model"] = DEF[c.provider];
        break;
      case "model": v["handoff.model"] = c.model; break;
      case "save_key":
        var name = KEYS[c.provider];
        var val = c.value || "";
        if (!val) { flash("error", "Paste a key first."); break; }
        if (c.provider === "anthropic" && val.indexOf("sk-ant-") !== 0) { flash("error", "Anthropic keys start with sk-ant-."); break; }
        h.keys[name] = { saved: true, masked: ({ anthropic: "sk-ant-…", openai: "sk-…" }[c.provider] || "…") + val.slice(-4), where: "keychain" };
        h.connected[c.provider] = true;
        h.tests[c.provider] = { busy: true, ok: false, message: "Checking…" };
        setTimeout(function () { h.tests[c.provider] = { busy: false, ok: true, message: c.provider === "typesafe" ? "Connected. jev-1.14.0 answered in 180 ms." : "Connected." };
          S.actions.test = h.tests.typesafe; push(); }, 900);
        break;
      case "remove_key":
        h.keys[KEYS[c.provider]] = { saved: false, masked: "", where: "" };
        h.connected[c.provider] = false; delete h.tests[c.provider];
        break;
      case "test":
        h.tests[c.provider] = { busy: true, ok: false, message: "Checking…" };
        setTimeout(function () { h.tests[c.provider] = { busy: false, ok: !!h.connected[c.provider], message: h.connected[c.provider] ? "Connected." : "Not connected." }; push(); }, 900);
        break;
      case "signin":
        h.chatgpt = { signed_in: false, email: "", plan: false, busy: true, message: "Finish signing in in your browser…" };
        setTimeout(function () {
          h.chatgpt = { signed_in: true, email: "you@example.com", plan: true, busy: false, message: "Signed in as you@example.com." };
          h.connected.chatgpt = true; ready(); push();
        }, 2200);
        break;
      case "cancel_signin": h.chatgpt.busy = false; h.chatgpt.message = ""; break;
      case "signout": h.chatgpt = { signed_in: false, email: "", plan: false, busy: false, message: "" }; h.connected.chatgpt = false; break;
      case "person_save":
        var nm = (c.name || "").trim(), ph = (c.phone || "").replace(/[^0-9+]/g, ""), em = (c.email || "").trim();
        if (!nm) { flash("error", "Add a name."); break; }
        if (!ph && !em) { flash("error", "Add a phone number or an email."); break; }
        if (ph && ph.replace("+", "").length < 7) { flash("error", "That doesn't look like a phone number."); break; }
        if (ph.length === 10) ph = "+1" + ph;
        var key = nm.toLowerCase();
        S.people = (S.people || []).filter(function (p) { return p.key !== c.old && p.key !== key; });
        S.people.push({ key: key, name: nm.replace(/\b\w/g, function (x) { return x.toUpperCase(); }), phone: ph,
          phone_shown: /^\+1\d{10}$/.test(ph) ? "(" + ph.slice(2, 5) + ") " + ph.slice(5, 8) + "-" + ph.slice(8) : ph, email: em });
        S.people.sort(function (a, b) { return a.key < b.key ? -1 : 1; });
        flash("info", "Saved " + nm + ".");
        break;
      case "person_remove":
        S.people = (S.people || []).filter(function (p) { return p.key !== c.name; });
        flash("info", "Removed.");
        break;
      case "contacts_load":
        S.contacts = { busy: true, list: [], error: "" };
        setTimeout(function () { S.contacts = { busy: false, error: "", list: (window.__contacts || []) }; push(); }, 700);
        break;
      case "contacts_close": S.contacts = null; break;
      case "contacts_add":
        var ids = (c.people || []).map(function (x) { return x.id; });
        (S.contacts.list || []).forEach(function (r) {
          if (ids.indexOf(r.id) < 0) return;
          var p = (r.phones[0] || "").replace(/[^0-9+]/g, "");
          if (p.length === 10) p = "+1" + p;
          S.people = (S.people || []).filter(function (x) { return x.key !== r.name.toLowerCase(); });
          S.people.push({ key: r.name.toLowerCase(), name: r.name, phone: p, phone_shown: r.phones[0] || "", email: r.emails[0] || "" });
        });
        S.people.sort(function (a, b) { return a.key < b.key ? -1 : 1; });
        flash("info", "Added " + ids.length + (ids.length === 1 ? " person." : " people."));
        S.contacts = null;
        break;
      case "copy": flash("info", "Copied. Paste it in Terminal, then reopen OpenDive."); break;
      case "open": flash("info", "Opens " + c.target + " (on the Mac)."); break;
      case "welcomed": v["ui.welcomed"] = true; S.pane = "general"; flash("info", "On the Mac the window closes here, so you can try the shortcut."); break;
      default: break;
    }
    ready();
    actions();
    push();
  };
})();
