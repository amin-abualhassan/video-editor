/* Montage kinetic-text presets for HyperFrames (seek-safe: one paused GSAP timeline).
 * Presets: word-pop, slam, stagger, typewriter, outline-fill, word-color.
 * All parameters come from composition variables (see presets.json for defaults).
 * Word timing: `times` = JSON array of word-start seconds (lyrics/beat sync); otherwise even stagger.
 */
(function () {
  function num(v, d) { var n = parseFloat(v); return isFinite(n) ? n : d; }

  function setup(v) {
    var root = document.getElementById("root");
    var box = document.getElementById("tx");
    var text = String(v.text || "").trim();
    if (v.upper === true || v.upper === "true") text = text.toUpperCase();
    box.style.left = num(v.x, 50) + "%";
    box.style.top = num(v.y, 42) + "%";
    box.style.width = num(v.maxWidth, 76) + "%";
    box.style.textAlign = v.align || "center";
    box.style.fontSize = num(v.size, 110) + "px";
    box.style.fontWeight = v.weight || "400";
    box.style.color = v.color || "#ffffff";
    box.style.letterSpacing = num(v.tracking, 0) + "em";
    box.style.lineHeight = String(num(v.lineHeight, 1.02));
    if (v.shadow !== false && v.shadow !== "false") box.style.textShadow = "0 4px 24px rgba(0,0,0,0.45)";
    var words = text.split(/\s+/).filter(Boolean);
    box.innerHTML = "";
    var spans = words.map(function (w, i) {
      var s = document.createElement("span");
      s.className = "w";
      s.id = "w" + i;
      s.textContent = w;
      box.appendChild(s);
      if (i < words.length - 1) box.appendChild(document.createTextNode(" "));
      return s;
    });
    var dur = num(v.dur, 2);
    var times = null;
    try { times = v.times ? JSON.parse(v.times) : null; } catch (e) { times = null; }
    if (!times || times.length !== words.length) {
      var span = Math.min(dur * 0.45, 0.14 * words.length);
      times = words.map(function (_, i) { return 0.05 + (words.length > 1 ? span * i / (words.length - 1) : 0); });
    }
    return { root: root, box: box, spans: spans, words: words, times: times, dur: dur, v: v };
  }

  function exitOut(tl, c, target) {
    var t = Math.max(0.3, c.dur - 0.22);
    tl.to(target, { opacity: 0, y: -18, duration: 0.2, ease: "power2.in" }, t);
  }

  var FX = {
    "word-pop": function (tl, c) {
      c.spans.forEach(function (s, i) {
        tl.fromTo(s, { opacity: 0, scale: 0.55 }, { opacity: 1, scale: 1.1, duration: 0.09, ease: "power2.out" }, c.times[i]);
        tl.to(s, { scale: 1, duration: 0.12, ease: "back.out(3)" }, c.times[i] + 0.09);
      });
      exitOut(tl, c, c.box);
    },
    "slam": function (tl, c) {
      tl.fromTo(c.box, { opacity: 0, scale: 2.4 }, { opacity: 1, scale: 1, duration: 0.14, ease: "power4.in" }, 0.02);
      tl.fromTo(c.box, { x: 0 }, { x: 10, duration: 0.03, yoyo: true, repeat: 5, ease: "none" }, 0.16);
      tl.to(c.box, { x: 0, duration: 0.02 }, 0.34);
      exitOut(tl, c, c.box);
    },
    "stagger": function (tl, c) {
      c.spans.forEach(function (s, i) {
        tl.fromTo(s, { opacity: 0, y: 60, rotation: 4 }, { opacity: 1, y: 0, rotation: 0, duration: 0.35, ease: "power3.out" }, c.times[i]);
      });
      exitOut(tl, c, c.box);
    },
    "typewriter": function (tl, c) {
      var chars = [];
      c.box.innerHTML = "";
      var full = c.words.join(" ");
      for (var i = 0; i < full.length; i++) {
        var ch = document.createElement("span");
        ch.className = "ch";
        ch.textContent = full[i];
        c.box.appendChild(ch);
        chars.push(ch);
      }
      var cur = document.createElement("span");
      cur.className = "cursor";
      cur.textContent = "|";
      c.box.appendChild(cur);
      var span = Math.min(c.dur * 0.55, 0.045 * chars.length);
      chars.forEach(function (ch, i) {
        tl.fromTo(ch, { opacity: 0 }, { opacity: 1, duration: 0.001 }, 0.05 + span * i / Math.max(1, chars.length - 1));
      });
      var blinks = Math.max(1, Math.floor(c.dur / 0.5));
      tl.fromTo(cur, { opacity: 1 }, { opacity: 0, duration: 0.25, repeat: blinks, yoyo: true, ease: "steps(1)" }, 0);
      exitOut(tl, c, c.box);
    },
    "outline-fill": function (tl, c) {
      var stroke = c.v.accent || c.v.color || "#ffffff";
      c.box.style.webkitTextStroke = "3px " + stroke;
      c.box.style.color = "transparent";
      var fill = c.box.cloneNode(true);
      fill.id = "txfill";
      fill.style.webkitTextStroke = "0";
      fill.style.color = c.v.color || "#ffffff";
      c.box.parentNode.appendChild(fill);
      tl.fromTo(c.box, { opacity: 0, scale: 0.96 }, { opacity: 1, scale: 1, duration: 0.25, ease: "power2.out" }, 0.02);
      tl.fromTo(fill, { clipPath: "inset(0% 100% 0% 0%)" }, { clipPath: "inset(0% 0% 0% 0%)", duration: Math.min(0.8, c.dur * 0.4), ease: "power2.inOut" }, 0.3);
      exitOut(tl, c, [c.box, fill]);
    },
    "word-color": function (tl, c) {
      var accent = c.v.accent || "#ffd400";
      tl.fromTo(c.box, { opacity: 0, y: 24 }, { opacity: 1, y: 0, duration: 0.2, ease: "power2.out" }, 0.02);
      c.spans.forEach(function (s, i) {
        var t = c.times[i];
        var next = i + 1 < c.times.length ? c.times[i + 1] : Math.max(t + 0.3, c.dur - 0.3);
        tl.fromTo(s, { color: c.v.color || "#ffffff" }, { color: accent, duration: 0.06 }, t);
        if (i + 1 < c.spans.length) tl.to(s, { color: c.v.color || "#ffffff", duration: 0.1 }, next);
      });
      exitOut(tl, c, c.box);
    }
  };

  window.buildTextFX = function () {
    var v = (window.__hyperframes && window.__hyperframes.getVariables) ? window.__hyperframes.getVariables() : {};
    var preset = v.preset || document.getElementById("root").getAttribute("data-preset") || "word-pop";
    var c = setup(v);
    var tl = gsap.timeline({ paused: true });
    (FX[preset] || FX["word-pop"])(tl, c);
    tl.set({}, {}, c.dur);  // pin the timeline length to dur
    return tl;
  };
})();
