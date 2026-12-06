/* The waveform editor for the Class trimmer review (SPEC.md section 8).
 *
 * Alpine component `trimEditor`: every proposed section is a region on the waveform, kept ones in
 * the recording's category color, trimmed ones hatched in the error color. The sections follow
 * each other without holes, so there is one value per boundary: dragging an edge, nudging it,
 * "at the playhead" and typing in the table all change that value. A section can be split at the
 * playhead (to trim something in the middle) and a boundary removed (two sections become one).
 * The table is the form: Approve and trim submits what it shows. It works without the waveform.
 */
(function () {
  const AUDITION_S = 3;
  const MIN_S = 0.05; // a section is never shorter than this
  const TRIM_COLOR = "#B3261E";
  const ms = (t) => Math.round(t * 1000) / 1000;

  function textColor(hex) {
    const n = parseInt(hex.slice(1), 16);
    const luminance = (0.299 * (n >> 16) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255)) / 255;
    return luminance > 0.55 ? "#1f2328" : "#ffffff";
  }

  document.addEventListener("alpine:init", () => {
    const { formatTime, parseTime, copyText, rgba, createWave, loadPeaks } = window.mamWave;

    Alpine.data("trimEditor", (cfg) => {
      // the wavesurfer objects stay outside Alpine's reactive data
      let ws = null;
      let regions = null;
      const drawn = new Map(); // row key -> {region, button}
      let busy = false;
      let stopAt = null;
      let nextKey = 0;
      let copiedTimer = null;
      const draftKey = "mam-trim-" + cfg.reviewId;

      const row = (s) => ({
        key: nextKey++,
        label: s.label,
        start: ms(s.start),
        end: ms(s.end),
        startText: formatTime(s.start),
        endText: formatTime(s.end),
        startProblem: "",
        endProblem: "",
        keep: !!s.keep,
      });

      // the passages of the speaker analysis; `was` is what the tool proposed
      const passage = (t, index) => {
        const was = { on: !!t.applied && t.gain_db > 0, gain: t.gain_db || 0 };
        const mine = (cfg.gains || {})[index];
        const on = mine ? !!mine[0] : was.on;
        const gain = mine ? Number(mine[1]) : was.gain;
        return {
          index, start: t.start, end: t.end, label: t.label, level: t.level, below: t.below,
          text: t.text || "", note: t.applied ? "" : t.note || "", was, on, gain,
          gainText: String(gain), problem: "",
        };
      };

      return {
        rows: [],
        passages: [],
        showAll: false,
        listening: null,
        sel: null, // the selected boundary: between rows sel-1 and sel
        duration: cfg.duration,
        status: "loading", // loading | ready | error
        error: "",
        playing: false,
        skipping: false, // preview: play only what is kept
        now: 0,
        copied: false,
        message: "",
        note: "",
        cutMuch: false,
        zoomLevel: 100,
        formatTime,
        labels: (name) => cfg.labels[name] || name,

        async init() {
          let sections = cfg.sections;
          // after a refused approval the page is loaded again: keep what the person had set
          const draft = cfg.restore ? sessionStorage.getItem(draftKey) : null;
          if (draft) {
            const saved = JSON.parse(draft);
            sections = saved.sections;
            this.note = saved.note || "";
            this.cutMuch = !!saved.cutMuch;
          } else {
            sessionStorage.removeItem(draftKey);
          }
          this.rows = sections.map(row);
          this.passages = (cfg.passages || []).map(passage);
          if (draft) {
            const chosen = JSON.parse(draft).gains || {};
            for (const [index, [on, gain]] of Object.entries(chosen)) {
              const g = this.passages[index];
              if (g) Object.assign(g, { on, gain, gainText: String(gain) });
            }
          }
          this.sel = this.rows.length > 1 ? 1 : null;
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
          const wave = createWave(this.$refs.wave, cfg.fileId, data, this.zoomLevel);
          ws = wave.ws;
          regions = wave.regions;
          ws.on("timeupdate", (t) => this._tick(t));
          ws.on("interaction", (t) => (this.now = t));
          ws.on("seeking", (t) => (this.now = t));
          ws.on("play", () => (this.playing = true));
          ws.on("pause", () => (this.playing = false));
          ws.on("error", (err) => {
            this.status = "error";
            this.error = String(err && err.message ? err.message : err);
          });
          regions.on("region-update", (region) => this._dragged(region));
          regions.on("region-updated", (region) => this._dragged(region));
          const ready = () => {
            if (this.status !== "loading") return;
            this.status = "ready";
            this._redraw();
          };
          ws.once("decode", ready);
          // some browsers only fire 'ready' once the audio can play
          ws.once("ready", ready);
        },

        // ------------------------------------------------------------ regions
        _redraw() {
          if (!regions || this.status !== "ready") return;
          busy = true;
          regions.clearRegions();
          drawn.clear();
          this.rows.forEach((r) => {
            const button = document.createElement("button");
            button.type = "button";
            // inline styles: the waveform lives in a shadow root, app.css does not reach it
            button.style.cssText =
              "margin:4px 4px;padding:1px 8px;border:0;border-radius:10px;font:600 12px sans-serif;" +
              "white-space:nowrap;cursor:pointer;pointer-events:auto";
            button.addEventListener("pointerdown", (e) => e.stopPropagation());
            button.addEventListener("click", (e) => {
              e.stopPropagation();
              this.toggleKeep(this.rows.findIndex((x) => x.key === r.key));
            });
            const region = regions.addRegion({
              id: "row-" + r.key,
              start: r.start,
              end: r.end,
              content: button,
              drag: false,
              resize: true,
              minLength: MIN_S,
            });
            if (region.element) region.element.style.overflow = "hidden";
            drawn.set(r.key, { region, button });
            this._paint(r);
          });
          busy = false;
        },

        _paint(r) {
          const item = drawn.get(r.key);
          if (!item) return;
          const color = r.keep ? cfg.colors.keep : TRIM_COLOR;
          const name = cfg.labels[r.label] || r.label;
          item.button.textContent = (r.keep ? "KEEP " : "✂ TRIM ") + name;
          item.button.title = name + (r.keep ? ": kept. Click to trim it." : ": trimmed. Click to keep it.");
          item.button.setAttribute("aria-pressed", r.keep ? "true" : "false");
          item.button.style.background = color;
          item.button.style.color = textColor(color);
          const element = item.region.element;
          if (!element) return;
          element.style.backgroundColor = rgba(color, r.keep ? 0.24 : 0.12);
          element.style.backgroundImage = r.keep
            ? "none"
            : "repeating-linear-gradient(45deg," + rgba(color, 0.3) + " 0 6px,transparent 6px 12px)";
        },

        _place(r) {
          const item = drawn.get(r.key);
          if (!item) return;
          busy = true;
          item.region.setOptions({ start: r.start, end: r.end });
          busy = false;
        },

        // an edge was dragged: move the boundary it stands for; the neighbor follows
        _dragged(region) {
          if (busy) return;
          const i = this.rows.findIndex((r) => "row-" + r.key === region.id);
          if (i < 0) return;
          const r = this.rows[i];
          if (Math.abs(region.end - r.end) > 0.0005 && i + 1 < this.rows.length) {
            this.setBoundary(i + 1, region.end);
          } else if (Math.abs(region.start - r.start) > 0.0005 && i > 0) {
            this.setBoundary(i, region.start);
          } else {
            this._place(r); // the first start and the last end stay where they are
          }
        },

        // ------------------------------------------------------------ boundaries
        boundary(i) {
          return i == null || !this.rows[i] ? null : this.rows[i].start;
        },

        // move boundary i (between rows i-1 and i), never past the neighboring boundaries
        setBoundary(i, seconds) {
          if (i == null || i < 1 || i >= this.rows.length || seconds == null || isNaN(seconds)) return;
          const left = this.rows[i - 1];
          const right = this.rows[i];
          const t = ms(Math.min(Math.max(seconds, left.start + MIN_S), right.end - MIN_S));
          left.end = right.start = t;
          left.endText = right.startText = formatTime(t);
          left.endProblem = right.startProblem = "";
          this.sel = i;
          this.message = "";
          this._place(left);
          this._place(right);
        },

        // a time typed in the table: taken only when it is a time that fits between its
        // neighbors; otherwise the text stays, marked, and approving is held back
        typed(i, side) {
          const r = this.rows[i];
          const b = side === "start" ? i : i + 1;
          if (b < 1 || b >= this.rows.length) return;
          const text = r[side + "Text"];
          const t = parseTime(text);
          const lo = this.rows[b - 1].start;
          const hi = this.rows[b].end;
          if (t === null) {
            r[side + "Problem"] = "'" + text + "' is not a time. Use hh:mm:ss.mmm, e.g. 00:28:13.048.";
          } else if (t < lo + MIN_S || t > hi - MIN_S) {
            r[side + "Problem"] =
              "'" + text + "' does not fit: this boundary lies between " + formatTime(lo) + " and " +
              formatTime(hi) + ". Move the other boundary first, or split a section.";
          } else {
            this.setBoundary(b, t);
          }
        },

        get problem() {
          for (const r of this.rows) {
            if (r.startProblem) return r.startProblem;
            if (r.endProblem) return r.endProblem;
          }
          for (const g of this.passages) {
            if (g.problem) return g.problem;
          }
          return this.message;
        },

        // ------------------------------------------------------------ audience passages
        get shownPassages() {
          // by default only what could be raised: another voice that is quieter
          return this.passages.filter(
            (g) => this.showAll || this.differs(g) || (g.label !== "speaker" && g.was.gain > 0)
          );
        },

        get raisedCount() {
          return this.passages.filter((g) => g.on && g.gain > 0).length;
        },

        differs(g) {
          return g.on !== g.was.on || Math.abs(g.gain - g.was.gain) > 0.001;
        },

        // only what the person changed is sent
        get changedGains() {
          const out = {};
          for (const g of this.passages) if (this.differs(g)) out[g.index] = [g.on, g.gain];
          return Object.keys(out).length ? JSON.stringify(out) : "";
        },

        voiceName: (label) => ({ speaker: "Speaker", audience: "Audience", unsure: "Unsure" })[label] || label,
        voiceClass: (label) =>
          ({ speaker: "text-bg-secondary", audience: "text-bg-primary", unsure: "text-bg-warning" })[label] || "text-bg-secondary",
        lufs: (v) => (v == null ? "" : v.toFixed(1) + " LUFS"),
        against(below) {
          if (below == null) return "";
          if (Math.abs(below) < 0.05) return "as loud as the speaker";
          return Math.abs(below).toFixed(1) + (below > 0 ? " LU under" : " LU over");
        },

        typedGain(g) {
          const value = Number(String(g.gainText).trim().replace(",", "."));
          if (String(g.gainText).trim() === "" || !Number.isFinite(value) || value < 0 || value > 20) {
            g.problem = "'" + g.gainText + "' is not a gain. Use 0 to 20 dB.";
            return;
          }
          g.problem = "";
          if (value !== g.gain) {
            g.gain = value;
            g.on = value > 0;
          }
        },

        setRaise(g, on) {
          // switched on without a gain: propose what brings it to the speaker
          if (on && g.gain <= 0) {
            g.gain = Math.min(Math.max(Math.round((g.below || 0) * 2) / 2, 0), 12);
            g.gainText = String(g.gain);
            if (g.gain <= 0) g.problem = "This passage is not quieter than the speaker: type a gain.";
          } else {
            g.problem = "";
          }
          g.on = on;
        },

        listen(g) {
          if (!ws) return;
          if (this.listening === g.index && ws.isPlaying()) {
            stopAt = null;
            ws.pause();
            return;
          }
          this._play(g.start, g.end);
          this.listening = g.index;
        },

        get cutSeconds() {
          const kept = this.rows.reduce((total, r) => total + (r.keep ? r.end - r.start : 0), 0);
          return Math.max(0, this.duration - kept);
        },

        select(i) {
          if (i >= 1 && i < this.rows.length) this.sel = i;
        },

        step(delta) {
          if (this.rows.length < 2) return;
          this.sel = Math.min(Math.max((this.sel || 1) + delta, 1), this.rows.length - 1);
          this.zoomToBoundary();
        },

        nudge(delta) {
          if (this.sel == null) return;
          this.setBoundary(this.sel, this.boundary(this.sel) + delta);
          this.around();
        },

        atPlayhead() {
          if (ws && this.sel != null) this.setBoundary(this.sel, ws.getCurrentTime());
        },

        // two sections where there was one, meeting at the playhead
        split() {
          if (!ws) return;
          const t = ms(ws.getCurrentTime());
          const i = this.rows.findIndex((r) => t >= r.start + MIN_S && t <= r.end - MIN_S);
          if (i < 0) {
            this.message = "The playhead is on a boundary: move it inside a section to split it.";
            return;
          }
          const r = this.rows[i];
          const rest = row({ label: r.label, start: t, end: r.end, keep: r.keep });
          rest.endProblem = r.endProblem;
          rest.endText = r.endText;
          r.end = t;
          r.endText = formatTime(t);
          r.endProblem = "";
          this.rows.splice(i + 1, 0, rest);
          this.sel = i + 1;
          this.message = "";
          this._redraw();
        },

        // remove boundary i: the section after it becomes part of the one before it
        merge(i) {
          if (i == null || i < 1 || i >= this.rows.length) return;
          const left = this.rows[i - 1];
          const right = this.rows[i];
          left.end = right.end;
          left.endText = right.endText;
          left.endProblem = right.endProblem;
          this.rows.splice(i, 1);
          this.sel = this.rows.length > 1 ? Math.min(i, this.rows.length - 1) : null;
          this.message = "";
          this._redraw();
        },

        toggleKeep(i) {
          if (this.rows[i]) this.setKeep(i, !this.rows[i].keep);
        },

        setKeep(i, keep) {
          this.rows[i].keep = keep;
          this._paint(this.rows[i]);
        },

        // ------------------------------------------------------------ playing
        _tick(t) {
          this.now = t;
          if (stopAt !== null && t >= stopAt) {
            stopAt = null;
            ws.pause();
            return;
          }
          if (!this.skipping || !ws.isPlaying()) return;
          const here = this.rows.find((r) => t >= r.start && t < r.end);
          if (!here || here.keep) return;
          const next = this.rows.find((r) => r.keep && r.start >= here.end - 0.001);
          if (next) {
            ws.setTime(next.start);
          } else {
            this.skipping = false;
            ws.pause();
          }
        },

        _play(from, to) {
          if (!ws) return;
          this.listening = null;
          this.skipping = false;
          stopAt = to;
          ws.setTime(Math.max(0, from));
          ws.play();
        },

        before() {
          const b = this.boundary(this.sel);
          if (b != null) this._play(b - AUDITION_S, b);
        },

        around() {
          const b = this.boundary(this.sel);
          if (b != null) this._play(b - AUDITION_S, b + AUDITION_S);
        },

        after() {
          const b = this.boundary(this.sel);
          if (b != null) this._play(b, b + AUDITION_S);
        },

        previewKept() {
          if (!ws) return;
          if (this.skipping && ws.isPlaying()) {
            this.skipping = false;
            ws.pause();
            return;
          }
          stopAt = null;
          this.skipping = true;
          ws.play();
        },

        toggle() {
          if (!ws) return;
          stopAt = null;
          ws.playPause();
        },

        seekKey(event) {
          // space plays and pauses, unless the person is typing or on a button
          const tag = (event.target.tagName || "").toLowerCase();
          if (event.code === "Space" && !["input", "textarea", "select", "button"].includes(tag)) {
            event.preventDefault();
            this.toggle();
          }
        },

        copyTime() {
          if (!ws) return;
          this.now = ws.getCurrentTime();
          const text = formatTime(this.now);
          copyText(text)
            .then(() => {
              this.copied = true;
              clearTimeout(copiedTimer);
              copiedTimer = setTimeout(() => (this.copied = false), 1500);
            })
            .catch(() => window.prompt("Copy the time:", text));
        },

        zoom() {
          if (ws) ws.zoom(mamWave.pxFor(this.$refs.wave, this.duration, Number(this.zoomLevel)));
        },

        zoomStep(direction) {
          this.zoomLevel = mamWave.nudgeLevel(this.zoomLevel, direction);
          this.zoom();
        },

        zoomToBoundary() {
          const b = this.boundary(this.sel);
          if (!ws || b == null || this.status !== "ready") return;
          this.zoomLevel = mamWave.levelFor(this.$refs.wave, this.duration, 40);
          ws.zoom(40);
          // the waveform is drawn again after a zoom: scroll once it has its new width
          setTimeout(() => ws.setScrollTime(Math.max(0, b - 15)), 150);
        },

        // ------------------------------------------------------------ the form
        submit(event) {
          const action = event.submitter && event.submitter.value;
          if (action !== "trim") return;
          if (this.rows.some((r) => r.startProblem || r.endProblem) || this.passages.some((g) => g.problem)) {
            event.preventDefault();
            this.$refs.problem.scrollIntoView({ block: "center" });
            return;
          }
          sessionStorage.setItem(
            draftKey,
            JSON.stringify({
              sections: this.rows, note: this.note, cutMuch: this.cutMuch,
              gains: JSON.parse(this.changedGains || "{}"),
            })
          );
        },
      };
    });
  });
})();
