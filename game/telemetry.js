// Game-page client telemetry — ships browser-side logs to Loki via the
// Apache /telemetry/push route (Alloy loki.source.api, label allowlist
// enforced server-side). Canonical copy: v2/infra/game-page/telemetry.js;
// deployed next to the game index.html (/beta, later /game).
//
// Captures: JS errors, unhandled rejections, console.error output (Unity
// WebGL surfaces C# exceptions through console.error), Unity loader phase
// timings + stuck-loading detection, FPS/frame-time buckets, JS+wasm heap
// sizes, device/OS/GPU info, tab-visibility transitions, and — for
// anti-cheat — raw pointer/key input batches (kind=input) with timing
// statistics, a persistent device id, a device fingerprint and the client IP
// (stamped by Apache on /telemetry/whoami). None of this touches SpacetimeDB.
//
// The page wires three loader hooks (see index.html):
//   GameTelemetry.loaderProgress(p)  — createUnityInstance progress callback
//   GameTelemetry.loaderReady()      — .then() after the instance resolves
//   GameTelemetry.loaderFailed(msg)  — .catch()
// Unity-side code may additionally call GameTelemetry.setPlayer(name) and
// GameTelemetry.event(kind, fields) via jslib later.
//
// Design rules: never throw into the page, never retry aggressively, drop
// data before degrading gameplay. All numbers are named constants.

(function () {
  'use strict';

  var ENDPOINT = '/telemetry/push';
  var FLUSH_INTERVAL_MS = 10000;      // periodic queue flush
  var FLUSH_BATCH_SIZE = 20;          // flush early when this many entries queue up
  var FPS_BUCKET_MS = 30000;          // one perf report per bucket
  var LONG_FRAME_MS = 100;            // frames slower than this count as hitches
  var LOAD_STUCK_MS = 120000;         // no loaderReady after this = stuck loading
  var LOAD_PROGRESS_STALL_MS = 45000; // no progress change after this = stalled download
  var MAX_EVENTS_PER_KEY = 10;        // per-session cap for one distinct error message
  var MAX_ERROR_EVENTS = 200;         // per-session cap across all error events
  var MAX_LINE_CHARS = 4000;          // truncate stacks/messages beyond this
  var MAX_CONSECUTIVE_FAILURES = 5;   // disable shipping after this many failed POSTs
  var INPUT_BATCH_MS = 5000;          // one input_batch line per window (only when there was input)
  var INPUT_MAX_SAMPLES = 120;        // raw click samples kept per batch (stats always cover all clicks)
  // Raw samples are the bulk of the input stream, so they only ship for windows that
  // look inhuman: a click rate no hand sustains, or metronome-regular intervals.
  // Ordinary windows carry the stats alone.
  var INPUT_SAMPLES_MIN_CLICKS = 30;          // clicks per window (6/s) before samples are attached
  var INPUT_SAMPLES_REGULAR_MIN_CLICKS = 8;   // ...or this many clicks with
  var INPUT_SAMPLES_REGULAR_MAX_STD_MS = 15;  // interval std-dev at or below this
  var DEVICE_ID_KEY = 'ggf_device_id';
  var WHOAMI_ENDPOINT = '/telemetry/whoami';
  var CLIENT_IP_HEADER = 'X-Client-IP';

  var env = location.pathname.indexOf('/beta') === 0 ? 'beta' : 'prod';
  var session = Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
  var context = { session: session };  // merged into every line (player, build, ...)

  // ── Device identity (anti-cheat) ────────────────────────────────────
  // Browsers expose no hardware id. deviceId is a random id persisted in
  // localStorage (stable per browser profile; gone in private mode or after
  // clearing site data); fp is a hash of stable device traits that survives
  // storage wipes but can collide across identical machines. Both are hints
  // for "same device, many accounts", neither is proof.
  function fnv1a(str) {
    var hash = 0x811c9dc5;
    for (var i = 0; i < str.length; i++) {
      hash ^= str.charCodeAt(i);
      hash = (hash + ((hash << 1) + (hash << 4) + (hash << 7) + (hash << 8) + (hash << 24))) >>> 0;
    }
    return ('0000000' + hash.toString(16)).slice(-8);
  }

  function deviceId() {
    try {
      var id = localStorage.getItem(DEVICE_ID_KEY);
      if (!id) {
        id = Math.random().toString(36).slice(2, 12) + Math.random().toString(36).slice(2, 12);
        localStorage.setItem(DEVICE_ID_KEY, id);
      }
      return id;
    } catch (e) { return 'unavailable'; }
  }

  function fingerprint(gpu) {
    try {
      var traits = [
        navigator.userAgent, (navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || '',
        navigator.language, (navigator.languages || []).join(','),
        (Intl.DateTimeFormat().resolvedOptions() || {}).timeZone || '',
        screen.width + 'x' + screen.height + 'x' + screen.colorDepth + '@' + (window.devicePixelRatio || 1),
        navigator.hardwareConcurrency || 0, navigator.deviceMemory || 0, navigator.maxTouchPoints || 0,
        gpu,
      ];
      return fnv1a(traits.join('|'));
    } catch (e) { return 'unavailable'; }
  }

  context.deviceId = deviceId();

  var queue = [];
  var consecutiveFailures = 0;
  var disabled = false;
  var errorCounts = {};
  var totalErrorEvents = 0;

  function nowNs() {
    return String(Date.now()) + '000000';
  }

  function push(kind, level, fields) {
    if (disabled) return;
    var line = { level: level, msg: fields.msg || kind };
    for (var k in context) line[k] = context[k];
    for (var f in fields) line[f] = fields[f];
    var text;
    try { text = JSON.stringify(line); } catch (e) { return; }
    if (text.length > MAX_LINE_CHARS) text = text.slice(0, MAX_LINE_CHARS);
    queue.push({ ts: nowNs(), kind: kind, text: text });
    if (queue.length >= FLUSH_BATCH_SIZE) flush(false);
  }

  function buildPayload(entries) {
    var byKind = {};
    for (var i = 0; i < entries.length; i++) {
      (byKind[entries[i].kind] = byKind[entries[i].kind] || []).push([entries[i].ts, entries[i].text]);
    }
    var streams = [];
    for (var kind in byKind) {
      streams.push({ stream: { env: env, kind: kind }, values: byKind[kind] });
    }
    return JSON.stringify({ streams: streams });
  }

  function flush(unloading) {
    if (disabled || queue.length === 0) return;
    var entries = queue;
    queue = [];
    var body = buildPayload(entries);
    try {
      if (unloading && navigator.sendBeacon) {
        navigator.sendBeacon(ENDPOINT, new Blob([body], { type: 'application/json' }));
        return;
      }
      fetch(ENDPOINT, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: body,
        keepalive: true,
      }).then(function (res) {
        if (res.ok) { consecutiveFailures = 0; return; }
        onShipFailure();
      }).catch(onShipFailure);
    } catch (e) {
      onShipFailure();
    }
  }

  function onShipFailure() {
    consecutiveFailures++;
    if (consecutiveFailures >= MAX_CONSECUTIVE_FAILURES) disabled = true;
  }

  setInterval(function () { flush(false); }, FLUSH_INTERVAL_MS);
  addEventListener('pagehide', function () {
    flushInput();
    push('session', 'info', { msg: 'session_end', durationMs: Date.now() - sessionStartedAt });
    flush(true);
  });

  // ── Errors ─────────────────────────────────────────────────────────

  function reportError(source, msg, extra) {
    msg = String(msg || 'unknown');
    var key = source + ':' + msg.slice(0, 120);
    errorCounts[key] = (errorCounts[key] || 0) + 1;
    if (errorCounts[key] > MAX_EVENTS_PER_KEY || totalErrorEvents >= MAX_ERROR_EVENTS) return;
    totalErrorEvents++;
    var fields = { msg: msg, source: source, occurrence: errorCounts[key] };
    for (var k in extra) fields[k] = extra[k];
    // Unity aborts / OOM are crashes, not recoverable errors
    var fatal = /Aborted\(|abort\(|Out of memory|allocation failed|RuntimeError: memory/i.test(msg);
    push(fatal ? 'crash' : 'error', 'error', fields);
    if (fatal) flush(false);
  }

  addEventListener('error', function (e) {
    if (e.error && e.error.stack) {
      reportError('window.onerror', e.message, { stack: String(e.error.stack).slice(0, 2000), file: e.filename, line: e.lineno });
    } else {
      reportError('window.onerror', e.message, { file: e.filename, line: e.lineno });
    }
  });

  addEventListener('unhandledrejection', function (e) {
    var reason = e.reason;
    var msg = reason && reason.message ? reason.message : String(reason);
    reportError('unhandledrejection', msg, reason && reason.stack ? { stack: String(reason.stack).slice(0, 2000) } : {});
  });

  // Unity WebGL prints C# exceptions and internal failures via console.error.
  // Once the in-game reporter announces itself (setUnityReporting), it owns
  // Unity error capture — with proper C# stacks — and this hook goes quiet
  // to avoid double-reporting. window.onerror stays active either way.
  var unityReporting = false;
  var origConsoleError = console.error;
  console.error = function () {
    try {
      if (!unityReporting) {
        var parts = [];
        for (var i = 0; i < arguments.length; i++) parts.push(String(arguments[i]));
        reportError('console.error', parts.join(' '));
      }
    } catch (e) { /* never break the console */ }
    return origConsoleError.apply(console, arguments);
  };

  // ── Unity loader ───────────────────────────────────────────────────

  var sessionStartedAt = Date.now();
  var loaderDone = false;
  var lastProgress = 0;
  var lastProgressAt = Date.now();
  var progressMilestones = {};

  var stuckTimer = setTimeout(function () {
    if (!loaderDone) {
      push('loader', 'error', {
        msg: 'load_stuck', lastProgress: lastProgress,
        sinceLastProgressMs: Date.now() - lastProgressAt, elapsedMs: Date.now() - sessionStartedAt,
      });
      flush(false);
    }
  }, LOAD_STUCK_MS);

  var stallCheck = setInterval(function () {
    if (loaderDone) { clearInterval(stallCheck); return; }
    if (Date.now() - lastProgressAt > LOAD_PROGRESS_STALL_MS) {
      push('loader', 'warn', { msg: 'load_progress_stalled', lastProgress: lastProgress, stalledForMs: Date.now() - lastProgressAt });
      lastProgressAt = Date.now(); // report a stall at most once per stall period
    }
  }, LOAD_PROGRESS_STALL_MS);

  window.GameTelemetry = {
    loaderProgress: function (p) {
      try {
        if (p > lastProgress) { lastProgress = p; lastProgressAt = Date.now(); }
        var milestone = p >= 0.9 ? '90' : p >= 0.5 ? '50' : p >= 0.1 ? '10' : null;
        if (milestone && !progressMilestones[milestone]) {
          progressMilestones[milestone] = true;
          push('loader', 'info', { msg: 'load_progress_' + milestone, elapsedMs: Date.now() - sessionStartedAt });
        }
      } catch (e) { /* never break the loader */ }
    },
    loaderReady: function () {
      try {
        loaderDone = true;
        clearTimeout(stuckTimer);
        push('loader', 'info', { msg: 'load_complete', elapsedMs: Date.now() - sessionStartedAt });
        flush(false);
      } catch (e) { /* never break the loader */ }
    },
    loaderFailed: function (message) {
      try {
        loaderDone = true;
        clearTimeout(stuckTimer);
        push('crash', 'error', { msg: 'load_failed', detail: String(message).slice(0, 2000), elapsedMs: Date.now() - sessionStartedAt });
        flush(false);
      } catch (e) { /* never break the loader */ }
    },
    setPlayer: function (name) {
      try { context.player = String(name).slice(0, 64); } catch (e) { /* ignore */ }
    },
    event: function (kind, fields) {
      try { push(String(kind), 'info', fields || {}); } catch (e) { /* ignore */ }
    },
    // Unity jslib bridge: fields arrive as a JSON string built in C#.
    eventJson: function (kind, fieldsJson) {
      try {
        var fields = JSON.parse(fieldsJson);
        kind = String(kind);
        var level = (kind === 'error' || kind === 'crash') ? 'error' : 'info';
        push(kind, level, fields);
      } catch (e) { /* malformed bridge payload — drop */ }
    },
    setUnityReporting: function (active) {
      unityReporting = !!active;
    },
  };

  // ── Device / session info ──────────────────────────────────────────

  function webglRenderer() {
    try {
      var canvas = document.createElement('canvas');
      var gl = canvas.getContext('webgl2') || canvas.getContext('webgl');
      if (!gl) return 'none';
      var dbg = gl.getExtension('WEBGL_debug_renderer_info');
      return dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : 'masked';
    } catch (e) { return 'unknown'; }
  }

  var conn = navigator.connection || {};
  var gpu = webglRenderer();
  context.fp = fingerprint(gpu);
  push('session', 'info', {
    msg: 'session_start',
    userAgent: navigator.userAgent,
    platform: (navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || '',
    mobile: !!(navigator.userAgentData && navigator.userAgentData.mobile),
    language: navigator.language,
    timezone: (Intl.DateTimeFormat().resolvedOptions() || {}).timeZone || '',
    screen: screen.width + 'x' + screen.height + '@' + (window.devicePixelRatio || 1),
    deviceMemoryGb: navigator.deviceMemory || 0,
    cores: navigator.hardwareConcurrency || 0,
    gpu: gpu,
    connectionType: conn.effectiveType || '',
    connectionDownlinkMbit: conn.downlink || 0,
    referrer: document.referrer,
  });

  // The client IP is only known to the server: Apache answers /telemetry/whoami
  // with the socket address in a response header. Stamped into every later line
  // and reported once so a session can be joined to its address even if the
  // page never sends another event.
  fetch(WHOAMI_ENDPOINT, { cache: 'no-store' }).then(function (res) {
    var ip = res.headers.get(CLIENT_IP_HEADER);
    if (!ip) return;
    context.ip = ip.slice(0, 64);
    push('session', 'info', { msg: 'client_ip' });
  }).catch(function () { /* ip stays unknown */ });

  // Build version stamped by the deploy next to the page.
  fetch('Build/version.txt', { cache: 'no-cache' }).then(function (res) {
    return res.ok ? res.text() : '';
  }).then(function (v) {
    if (v) context.build = v.trim().slice(0, 40);
  }).catch(function () { /* version stays unknown */ });

  // ── Input stream (anti-cheat) ──────────────────────────────────────
  // Every pointer press is sampled with its press duration; a batch line
  // carries the samples plus timing statistics over ALL clicks in the window
  // so auto-clicker signatures (constant intervals, sub-human press times,
  // no mouse movement, synthetic events) are visible without replaying the
  // raw stream. Synthetic events (scripts, extensions) have isTrusted=false.

  var inputClicks = [];        // [tRelMs, x, y, pressMs] per pointerdown (capped)
  var inputIntervals = [];     // ms between consecutive pointerdowns (all clicks)
  var inputPressTimes = [];    // ms between pointerdown and pointerup (all clicks)
  var inputClickCount = 0;
  var inputKeyCount = 0;
  var inputMoveCount = 0;
  var inputUntrustedCount = 0;
  var inputPositions = {};
  var lastPointerDownAt = 0;
  var pendingPress = null;     // sample of the pointer currently held

  function onPointerDown(e) {
    try {
      var t = performance.now();
      if (!e.isTrusted) inputUntrustedCount++;
      inputClickCount++;
      if (lastPointerDownAt) inputIntervals.push(Math.round(t - lastPointerDownAt));
      lastPointerDownAt = t;
      var x = Math.round(e.clientX), y = Math.round(e.clientY);
      inputPositions[x + ',' + y] = true;
      pendingPress = [Math.round(t - sessionStartedAtPerf), x, y, 0, e.button];
      if (inputClicks.length < INPUT_MAX_SAMPLES) inputClicks.push(pendingPress);
    } catch (err) { /* never break input */ }
  }

  function onPointerUp(e) {
    try {
      if (!pendingPress) return;
      var pressMs = Math.round(performance.now() - sessionStartedAtPerf - pendingPress[0]);
      pendingPress[3] = pressMs;
      inputPressTimes.push(pressMs);
      pendingPress = null;
    } catch (err) { /* never break input */ }
  }

  function stats(values) {
    if (values.length === 0) return { mean: 0, std: 0, min: 0 };
    var sum = 0, min = Infinity;
    for (var i = 0; i < values.length; i++) { sum += values[i]; if (values[i] < min) min = values[i]; }
    var mean = sum / values.length;
    var variance = 0;
    for (var j = 0; j < values.length; j++) variance += (values[j] - mean) * (values[j] - mean);
    return { mean: Math.round(mean), std: Math.round(Math.sqrt(variance / values.length)), min: min };
  }

  function flushInput() {
    try {
      if (inputClickCount === 0 && inputKeyCount === 0) return;
      var interval = stats(inputIntervals);
      var press = stats(inputPressTimes);
      var uniquePositions = 0;
      for (var key in inputPositions) uniquePositions++;
      var suspicious = inputClickCount >= INPUT_SAMPLES_MIN_CLICKS ||
        (inputClickCount >= INPUT_SAMPLES_REGULAR_MIN_CLICKS && interval.std <= INPUT_SAMPLES_REGULAR_MAX_STD_MS);
      push('input', 'info', {
        msg: 'input_batch',
        windowMs: INPUT_BATCH_MS,
        clicks: inputClickCount,
        keys: inputKeyCount,
        moves: inputMoveCount,
        untrusted: inputUntrustedCount,
        uniquePositions: uniquePositions,
        intervalMeanMs: interval.mean,
        intervalStdMs: interval.std,
        intervalMinMs: interval.min,
        pressMeanMs: press.mean,
        pressMinMs: press.min,
        gameReady: loaderDone,
        samples: suspicious ? inputClicks : [],
      });
    } catch (err) { /* never break input */ } finally {
      inputClicks = []; inputIntervals = []; inputPressTimes = []; inputPositions = {};
      inputClickCount = 0; inputKeyCount = 0; inputMoveCount = 0; inputUntrustedCount = 0;
    }
  }

  var sessionStartedAtPerf = performance.now();
  addEventListener('pointerdown', onPointerDown, true);
  addEventListener('pointerup', onPointerUp, true);
  addEventListener('keydown', function (e) { if (!e.repeat) { inputKeyCount++; if (!e.isTrusted) inputUntrustedCount++; } }, true);
  addEventListener('pointermove', function () { inputMoveCount++; }, true);
  setInterval(flushInput, INPUT_BATCH_MS);

  // ── FPS / memory sampling ──────────────────────────────────────────

  var frames = 0;
  var worstFrameMs = 0;
  var longFrames = 0;
  var bucketStart = performance.now();
  var lastFrameAt = performance.now();

  function onFrame(t) {
    var frameMs = t - lastFrameAt;
    lastFrameAt = t;
    frames++;
    if (frameMs > worstFrameMs) worstFrameMs = frameMs;
    if (frameMs > LONG_FRAME_MS) longFrames++;

    if (t - bucketStart >= FPS_BUCKET_MS) {
      var seconds = (t - bucketStart) / 1000;
      var mem = performance.memory || {};
      var unityHeapBytes = 0;
      try {
        if (window.MyGameInstance && window.MyGameInstance.Module && window.MyGameInstance.Module.HEAP8) {
          unityHeapBytes = window.MyGameInstance.Module.HEAP8.length;
        }
      } catch (e) { /* instance not ready */ }
      push('perf', 'info', {
        msg: 'perf_bucket',
        avgFps: Math.round(frames / seconds * 10) / 10,
        worstFrameMs: Math.round(worstFrameMs),
        longFrames: longFrames,
        jsHeapBytes: mem.usedJSHeapSize || 0,
        unityHeapBytes: unityHeapBytes,
        gameReady: loaderDone,
      });
      frames = 0; worstFrameMs = 0; longFrames = 0;
      bucketStart = t;
    }
    requestAnimationFrame(onFrame);
  }
  requestAnimationFrame(onFrame);

  // ── Tab visibility (correlates with the tab-switch freeze bug) ─────

  var hiddenAt = 0;
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'hidden') {
      hiddenAt = Date.now();
      flush(true);
    } else {
      // rAF was frozen while hidden — reset the frame clock so the first
      // visible frame isn't counted as one giant frame.
      lastFrameAt = performance.now();
      bucketStart = performance.now();
      frames = 0; worstFrameMs = 0; longFrames = 0;
      push('visibility', 'info', { msg: 'tab_visible', hiddenForMs: hiddenAt ? Date.now() - hiddenAt : 0 });
    }
  });
})();
