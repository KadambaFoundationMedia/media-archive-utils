/* The waveform editor for the Kirtan splitter review (SPEC.md section 8).
 *
 * Alpine component `cutEditor`: a waveform (wavesurfer.js, regions plugin) with the kirtan and
 * the class as two coloured, labelled regions that meet at the cut. Drag the meeting edge, nudge
 * it, or type the time: all three change the same value, which the form submits as `split_at`.
 * The peaks and a browser-playable copy of the audio come from the server
 * (/files/<id>/waveform/peaks and /audio); the cut itself is always made on the real file.
 */
(function () {
  const AUDITION_S = 3;

  function formatTime(t) {
    // hh:mm:ss.mmm, the same as the server's format_time
    const ms = Math.round(t * 1000);
    const h = Math.floor(ms / 3600000);
    const m = Math.floor((ms % 3600000) / 60000);
    const s = (ms % 60000) / 1000;
    const two = (n) => (n < 10 ? "0" : "") + n;
    return two(h) + ":" + two(m) + ":" + (s < 10 ? "0" : "") + s.toFixed(3);
  }

  function parseTime(text) {
    // the same rules as the server (mam/helpers/timecode.py): "28:13.048", "00:28:13.048",
    // "00:28:13:048" or "90.5" -> seconds; null for anything else
    let cleaned = String(text || "").trim().replace(/,/g, ".");
    const colonMs = cleaned.match(/^(\d+(?::\d{1,2}){1,2}):(\d{3})$/);
    if (colonMs) cleaned = colonMs[1] + "." + colonMs[2];
    if (!/^\d+(?::\d{1,2}){0,2}(?:\.\d+)?$/.test(cleaned)) return null;
    const parts = cleaned.split(":").map(Number);
    if (parts.slice(1).some((p) => p >= 60)) return null;
    return parts.reduce((total, p) => total * 60 + p, 0);
  }

  function copyText(text) {
    // the clipboard API where the browser allows it, else the old copy command
    const fallback = () => {
      const area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      const done = document.execCommand("copy");
      area.remove();
      return done ? Promise.resolve() : Promise.reject(new Error("copy refused"));
    };
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).catch(fallback);
    }
    return fallback();
  }

  function rgba(hex, alpha) {
    const n = parseInt(hex.slice(1), 16);
    return "rgba(" + (n >> 16) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + alpha + ")";
  }

  function label(text, color) {
    const el = document.createElement("span");
    el.textContent = text;
    el.className = "cut-region-label";
    el.style.background = color;
    return el;
  }

  function decodePeaks(base64) {
    const bin = atob(base64);
    const out = new Float32Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i) / 255;
    return out;
  }

  // one waveform, the same on every page: wavesurfer.js with the regions and hover plugins
  // zoom is a percentage: 100 shows the whole recording across the container
  const ZOOM_MIN = 100;
  const ZOOM_MAX = 5000;
  function fitPx(container, duration) {
    return Math.max(0.01, (container.clientWidth || 800) / Math.max(1, duration));
  }
  function pxFor(container, duration, level) {
    return (fitPx(container, duration) * level) / 100;
  }
  function levelFor(container, duration, px) {
    return Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, Math.round((px / fitPx(container, duration)) * 100)));
  }
  function nudgeLevel(level, direction) {
    const next = direction > 0 ? Number(level) * 1.1 : Number(level) / 1.1;
    return Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, Math.round(next)));
  }

  function createWave(container, fileId, data, zoom) {
    const style = getComputedStyle(document.documentElement);
    const dark = document.documentElement.getAttribute("data-bs-theme") === "dark";
    const regions = WaveSurfer.Regions.create();
    // the time under the mouse, so a place in the waveform can be read off before clicking it
    const plugins = [regions];
    if (WaveSurfer.Hover) {
      plugins.push(
        WaveSurfer.Hover.create({
          lineColor: dark ? "#D0BCFF" : "#6750A4",
          lineWidth: 1,
          labelBackground: dark ? "#36343B" : "#E6E0E9",
          labelColor: dark ? "#E6E0E9" : "#1D1B20",
          labelSize: "12px",
          formatTimeCallback: formatTime,
        })
      );
    }
    const ws = WaveSurfer.create({
      container: container,
      url: "/files/" + fileId + "/waveform/audio",
      peaks: [decodePeaks(data.peaks)],
      duration: data.duration,
      height: 150,
      normalize: true,
      minPxPerSec: pxFor(container, data.duration, zoom),
      waveColor: dark ? "#938F99" : "#79747E",
      progressColor: dark ? "#D0BCFF" : "#6750A4",
      cursorColor: dark ? "#F2B8B5" : "#B3261E",
      cursorWidth: 2,
      autoScroll: true,
      autoCenter: false,
      dragToSeek: false,
      plugins,
    });
    return { ws, regions };
  }

  async function loadPeaks(fileId) {
    const response = await fetch("/files/" + fileId + "/waveform/peaks");
    if (!response.ok) throw new Error((await response.text()) || response.statusText);
    return response.json();
  }

  // shared with the class trimmer's editor (trimmer.js)
  window.mamWave = { pxFor, levelFor, nudgeLevel, ZOOM_MIN, ZOOM_MAX, formatTime, parseTime, copyText, rgba, createWave, loadPeaks };

  document.addEventListener("alpine:init", () => {
    Alpine.data("cutEditor", (cfg) => ({
      cut: cfg.cut,
      cutText: cfg.cut == null ? "" : formatTime(cfg.cut),
      kirtanStart: cfg.kirtanStart || 0,
      duration: 0,
      status: "loading", // loading | ready | error
      error: "",
      playing: false,
      now: 0,
      copied: false,
      cutProblem: "",
      zoomLevel: 100,
      mantra: cfg.mantra,
      review: !!cfg.review, // a Kirtan splitter review: the cut can be set; else the player only plays
      _ws: null,
      _regions: null,
      _kirtan: null,
      _class: null,
      _busy: false,
      _stopAt: null,

      formatTime,

      async init() {
        try {
          const data = await loadPeaks(cfg.fileId);
          this.duration = data.duration;
          this._build(data);
        } catch (err) {
          this.status = "error";
          this.error = String(err.message || err).slice(0, 300);
        }
      },

      _build(data) {
        const { ws, regions } = createWave(this.$refs.wave, cfg.fileId, data, this.zoomLevel);
        this._ws = ws;
        this._regions = regions;
        ws.on("timeupdate", (t) => {
          this.now = t;
          if (this._stopAt !== null && t >= this._stopAt) {
            this._stopAt = null;
            ws.pause();
          }
        });
        ws.on("interaction", (t) => (this.now = t));
        ws.on("seeking", (t) => (this.now = t));
        ws.on("play", () => (this.playing = true));
        ws.on("pause", () => (this.playing = false));
        ws.on("error", (err) => {
          this.status = "error";
          this.error = String(err && err.message ? err.message : err);
        });
        regions.on("region-update", (region) => this._moved(region));
        regions.on("region-updated", (region) => this._moved(region));
        ws.once("decode", () => {
          this.status = "ready";
          if (this.cut != null) this._drawRegions();
        });
        // some browsers only fire 'ready' once the audio can play
        ws.once("ready", () => {
          if (this.status === "loading") {
            this.status = "ready";
            if (this.cut != null) this._drawRegions();
          }
        });
      },

      _drawRegions() {
        if (this._kirtan) return;
        const colors = cfg.colors;
        const mantraName = () => this.mantra || "Kirtan";
        this._kirtan = this._regions.addRegion({
          id: "kirtan",
          start: this.kirtanStart,
          end: this.cut,
          color: rgba(colors.kirtan, 0.28),
          content: label(mantraName(), colors.kirtan),
          drag: false,
          resize: true,
        });
        this._class = this._regions.addRegion({
          id: "class",
          start: this.cut,
          end: this.duration,
          color: rgba(colors.class, 0.22),
          content: label("Class", colors.class),
          drag: false,
          resize: true,
        });
      },

      // The two regions always meet at the cut: only the shared edge may move.
      _moved(region) {
        if (this._busy || !this._kirtan || !this._class) return;
        let t = region.id === "kirtan" ? region.end : region.start;
        this.setCut(t, { fromRegion: true });
      },

      setCut(seconds, opts) {
        if (seconds == null || isNaN(seconds)) return;
        const lo = this.kirtanStart + 1;
        const hi = (this.duration || seconds) - 1;
        const t = Math.min(Math.max(seconds, lo), Math.max(lo, hi));
        this.cut = Math.round(t * 1000) / 1000;
        this.cutText = formatTime(this.cut);
        if (this._regions && !this._kirtan) this._drawRegions();
        if (this._kirtan && this._class) {
          this._busy = true;
          this._kirtan.setOptions({ start: this.kirtanStart, end: this.cut });
          this._class.setOptions({ start: this.cut, end: this.duration });
          this._busy = false;
        }
      },

      typed() {
        const t = parseTime(this.cutText);
        if (t === null) {
          this.cutProblem = "'" + this.cutText + "' is not a time. Use hh:mm:ss.mmm.";
          this.cutText = this.cut == null ? "" : formatTime(this.cut);
          return;
        }
        this.cutProblem = "";
        this.setCut(t);
        this.audition();
      },

      nudge(delta) {
        if (this.cut == null) return;
        this.setCut(this.cut + delta);
        this.audition();
      },

      // the playhead's time, in the form the time fields take
      copyTime() {
        if (!this._ws) return;
        this.now = this._ws.getCurrentTime();
        copyText(formatTime(this.now)).then(() => {
          this.copied = true;
          clearTimeout(this._copiedTimer);
          this._copiedTimer = setTimeout(() => (this.copied = false), 1500);
        }).catch(() => window.prompt("Copy the time:", formatTime(this.now)));
      },

      cutHere() {
        if (this._ws) this.setCut(this._ws.getCurrentTime());
      },

      // ±3 s around the cut: the kirtan's last seconds, then the class's first
      audition() {
        if (this.cut == null || !this._ws) return;
        this._playBetween(this.cut - AUDITION_S, this.cut + AUDITION_S);
      },

      beforeCut() {
        if (this.cut != null) this._playBetween(this.cut - AUDITION_S, this.cut);
      },

      fromCut() {
        if (this.cut != null) this._playBetween(this.cut, null);
      },

      _playBetween(from, to) {
        this._stopAt = to;
        this._ws.setTime(Math.max(0, from));
        this._ws.play();
      },

      toggle() {
        if (this._ws) {
          this._stopAt = null;
          this._ws.playPause();
        }
      },

      zoom() {
        if (this._ws) this._ws.zoom(pxFor(this.$refs.wave, this.duration, Number(this.zoomLevel)));
      },

      zoomStep(direction) {
        this.zoomLevel = nudgeLevel(this.zoomLevel, direction);
        this.zoom();
      },

      zoomToCut() {
        if (!this._ws) return;
        if (this.cut == null) return;
        this.zoomLevel = levelFor(this.$refs.wave, this.duration, 40);
        this._ws.zoom(40);
        // the waveform is drawn again after a zoom: scroll once it has its new width
        setTimeout(() => this._ws && this._ws.setScrollTime(Math.max(0, this.cut - 15)), 150);
      },

      seekKey(event) {
        // space plays and pauses, unless the person is typing
        const tag = (event.target.tagName || "").toLowerCase();
        if (event.code === "Space" && !["input", "textarea", "select", "button"].includes(tag)) {
          event.preventDefault();
          this.toggle();
        }
      },

      mantraChanged(name) {
        this.mantra = name;
        const content = this._kirtan && this._kirtan.content;
        if (content) content.textContent = name;
      },
    }));
  });
})();
