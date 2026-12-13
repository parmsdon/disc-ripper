import React, { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";

const POLL_MS = 1500;
const LOG_POLL_MS = 1500;

const ACTION_LABELS = {
  ddrescue: "Run ddrescue",
  retry_bad_sectors: "Retry Bad Sectors",
  make_iso_and_replace: "Make ISO & Replace",
  clear_files: "Clear Rescue Files",
};

const STATUS_RUNNING = new Set(["pending", "running"]);

// Status character → current operation label
const STATUS_CHAR_LABELS = {
  "?": "Copying",
  "*": "Trimming",
  "/": "Scraping",
  "-": "Retrying",
  "+": "Finished",
};
function phaseName(phase, statusChar) {
  const opLabel = STATUS_CHAR_LABELS[statusChar];
  if (phase && opLabel) return `Pass ${phase} — ${opLabel}`;
  if (phase) return `Pass ${phase}`;
  return null;
}

// ddrescue step names for make_iso_and_replace
const ISO_STEPS = ["Decrypting via MakeMKV", "Fingerprint check", "Copying to datastore", "Encode jobs queued"];

function runPillClass(run) {
  if (!run) return "";
  if (STATUS_RUNNING.has(run.status)) return "ripping";
  if (run.status === "done") return "done";
  if (run.status === "failed") return "failed";
  if (run.status === "cancelled" || run.status === "interrupted") return "idle";
  return "";
}

function fmtBytes(bytes, dp = 2) {
  if (bytes == null || bytes === 0) return "0 B";
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(dp)} GB`;
  if (bytes >= 1e6) return `${(bytes / 1e6).toFixed(dp)} MB`;
  if (bytes >= 1e3) return `${(bytes / 1e3).toFixed(dp)} KB`;
  return `${bytes} B`;
}

function fmtBytesShort(bytes) { return fmtBytes(bytes, 1); }

function fmtDuration(ms) {
  if (ms == null || ms < 0) return null;
  const s = Math.floor(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

// Apply a chunk of raw terminal output to state.
// Handles \r, \n, ESC[nA cursor-up, strips other ANSI.
function applyTerminalChunk(state, text) {
  const lines = state.lines.slice();
  let { cursorLine, cursorCol } = state;
  let i = 0;
  while (i < text.length) {
    const ch = text[i];
    if (ch === "\r") { cursorCol = 0; i++; continue; }
    if (ch === "\n") {
      cursorLine++;
      cursorCol = 0;
      if (cursorLine >= lines.length) lines.push("");
      i++;
      continue;
    }
    if (ch === "\x1b") {
      i++;
      if (i < text.length && text[i] === "[") {
        i++;
        // Read parameter bytes (digits and semicolons; semicolons separate params)
        let numStr = "";
        while (i < text.length && (text[i] >= "0" && text[i] <= "9" || text[i] === ";")) {
          numStr += text[i++];
        }
        const cmd = i < text.length ? text[i++] : "";
        if (cmd === "A") {
          const n = numStr ? parseInt(numStr, 10) : 1;
          cursorLine = Math.max(0, cursorLine - n);
        }
        // All other CSI sequences (color, erase, etc.) are silently consumed.
      } else if (i < text.length) {
        i++; // consume the byte after a bare ESC
      }
      continue;
    }
    while (lines.length <= cursorLine) lines.push("");
    const line = lines[cursorLine];
    if (cursorCol >= line.length) {
      lines[cursorLine] = line + " ".repeat(cursorCol - line.length) + ch;
    } else {
      lines[cursorLine] = line.substring(0, cursorCol) + ch + line.substring(cursorCol + 1);
    }
    cursorCol++;
    i++;
  }
  return { lines, cursorLine, cursorCol };
}

// ── Item 4: Drive pills ──────────────────────────────────────────────────────

function DrivePills({ driveHistory, untriedDrives }) {
  if (!driveHistory?.length && !untriedDrives?.length) return null;
  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 14 }}>
      {(driveHistory || []).map((h) => {
        const bad = h.unreadable_bytes;
        // null means no figure was recorded — never show as "clean"
        const badStr = h.run_status === "failed"
          ? "failed"
          : bad == null
            ? "unknown"
            : bad === 0
              ? "clean"
              : `${fmtBytesShort(bad)} bad`;
        const label = `${h.drive_label}${h.run_date ? ` · ${h.run_date}` : ""} · ${badStr}`;
        return (
          <span
            key={h.drive_label}
            className={`status-pill ${h.is_current_drive ? "ripping" : "done"}`}
            style={h.is_current_drive ? { fontWeight: 700, outline: "2px solid currentColor", outlineOffset: 1 } : {}}
            title={h.is_current_drive ? "Current drive" : undefined}
          >
            {label}
          </span>
        );
      })}
      {(untriedDrives || []).map((label) => (
        <span key={label} className="status-pill idle" style={{ opacity: 0.45 }}>
          {label} · untried
        </span>
      ))}
    </div>
  );
}

// ── Disc sector map ──────────────────────────────────────────────────────────

function DiscMap({ rescued, bad, untried, total }) {
  if (!total) return null;
  const pR = rescued / total;
  const pB = bad / total;
  const pU = untried / total;

  // Give tiny non-zero segments a minimum visible fraction (0.4% of bar width)
  // and reduce rescued proportionally so the bar always adds up to 100%.
  const MIN_FRAC = 0.004;
  const effB = bad > 0 ? Math.max(pB, MIN_FRAC) : 0;
  const effU = untried > 0 ? Math.max(pU, MIN_FRAC) : 0;
  const effR = Math.max(0, 1 - effB - effU);

  return (
    <div
      title={`Rescued ${(pR * 100).toFixed(2)}% · Bad ${(pB * 100).toFixed(3)}% · Untried ${(pU * 100).toFixed(2)}%`}
      style={{
        height: 8, borderRadius: 4, overflow: "hidden",
        background: "var(--border)", display: "flex",
        marginTop: 6, marginBottom: 2,
      }}
    >
      {rescued > 0 && <div style={{ flex: effR, background: "#4a9", flexShrink: 0 }} />}
      {bad > 0     && <div style={{ flex: effB, background: "#c44", flexShrink: 0 }} />}
      {untried > 0 && <div style={{ flex: effU, background: "var(--border-strong, #888)", flexShrink: 0 }} />}
    </div>
  );
}

// ── Item 13: Progress panel ──────────────────────────────────────────────────

function ProgressPanel({ run, existingUnreadable, startedAt, readRate }) {
  const {
    mapfile_total_bytes: total,
    mapfile_rescued_bytes: rescued,
    mapfile_bad_bytes: bad,
    mapfile_untried_bytes: untried,
    mapfile_phase: phase,
    mapfile_status_char: statusChar,
    mapfile_updated_at: updatedAt,
    mapfile_rescued_at: rescuedAt,
    output_bytes, ddrescue_unreadable_bytes,
    action, status,
  } = run;

  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!STATUS_RUNNING.has(status)) return;
    const id = setInterval(() => setNow(Date.now()), 5000);
    return () => clearInterval(id);
  }, [status]);

  const isActive = STATUS_RUNNING.has(status);
  const isDone = status === "done";
  const isFailed = status === "failed" || status === "interrupted" || status === "cancelled";

  // ── ddrescue progress ──
  if (action === "ddrescue") {
    const hasMap = total != null && total > 0;
    // Floor rescued % to avoid 100.0% while untried or bad sectors remain.
    const rescuedRaw  = hasMap ? (rescued / total) * 100 : null;
    const rescuedPct  = rescuedRaw != null ? Math.floor(rescuedRaw * 10) / 10 : null;
    const badPct      = hasMap ? (bad / total) * 100 : null;
    const untriedLeft = hasMap ? (untried ?? (total - (rescued ?? 0) - (bad ?? 0))) : null;

    // Elapsed time
    const elapsedMs = startedAt ? now - new Date(startedAt).getTime() : null;

    // Time since rescued bytes last increased
    const staleSecs = rescuedAt ? (now - new Date(rescuedAt).getTime()) / 1000 : null;
    const staleAmber = staleSecs != null && staleSecs > 300;
    const staleRed   = staleSecs != null && staleSecs > 900;
    const staleColor = staleRed ? "#c33" : staleAmber ? "#d97706" : null;

    // Live comparison vs existing rip
    let comparisonEl = null;
    if (hasMap && isDone && ddrescue_unreadable_bytes != null) {
      if (existingUnreadable == null) {
        comparisonEl = <span className="catalogue-dim">No previous rip to compare</span>;
      } else if (existingUnreadable === 0) {
        comparisonEl = <span className="catalogue-dim">Previous rip was already clean</span>;
      } else {
        const diff = existingUnreadable - ddrescue_unreadable_bytes;
        if (diff > 0) {
          comparisonEl = <span style={{ color: "#4a9", fontWeight: 600 }}>✓ {fmtBytesShort(diff)} better than existing rip</span>;
        } else if (diff === 0) {
          comparisonEl = <span className="catalogue-dim">Same as existing rip</span>;
        } else {
          comparisonEl = <span style={{ color: "#c33" }}>Worse than existing rip by {fmtBytesShort(-diff)}</span>;
        }
      }
    } else if (hasMap && (isActive || isFailed) && existingUnreadable != null) {
      // Current unreadable = untried + bad (sectors we know are bad plus those not yet read).
      const currentUnreadable = (untriedLeft ?? 0) + (bad ?? 0);
      if (existingUnreadable == null) {
        comparisonEl = <span className="catalogue-dim">No previous rip to compare</span>;
      } else if (existingUnreadable === 0) {
        comparisonEl = <span className="catalogue-dim">Previous rip was already clean</span>;
      } else {
        const diff = existingUnreadable - currentUnreadable;
        if (diff > 0) {
          comparisonEl = <span style={{ color: "#4a9" }}>Already better: {fmtBytesShort(currentUnreadable)} unread vs {fmtBytesShort(existingUnreadable)} in existing rip</span>;
        } else if (diff === 0) {
          comparisonEl = <span className="catalogue-dim">Same as existing rip ({fmtBytesShort(existingUnreadable)})</span>;
        } else {
          comparisonEl = <span className="catalogue-dim">Existing rip: {fmtBytesShort(existingUnreadable)} lost</span>;
        }
      }
    }

    return (
      <div style={{ border: "1px solid var(--border)", borderRadius: 6, padding: "10px 14px", marginBottom: 12, fontSize: 13 }}>
        {/* Phase + elapsed + read rate */}
        <div style={{ display: "flex", gap: 16, flexWrap: "wrap", marginBottom: 6 }}>
          {isFailed
            ? <span style={{ fontWeight: 600, color: "#c33" }}>Run {status}</span>
            : phaseName(phase, statusChar) && <span style={{ fontWeight: 600 }}>{phaseName(phase, statusChar)}</span>
          }
          {elapsedMs != null && <span className="catalogue-dim">Elapsed: {fmtDuration(elapsedMs)}</span>}
          {readRate != null && isActive && (
            <span className="catalogue-dim">
              {readRate > 0 ? `${fmtBytesShort(readRate)}/s` : "0 B/s"}
            </span>
          )}
          {staleColor && isActive && (
            <span style={{ color: staleColor, fontWeight: staleRed ? 700 : 400 }}>
              {staleRed
                ? `No progress for ${Math.floor(staleSecs / 60)} min — consider Cancel and trying another drive`
                : `No progress for ${Math.floor(staleSecs / 60)} min`}
            </span>
          )}
        </div>

        {/* Bytes row */}
        {hasMap && (
          <div style={{ display: "flex", gap: 16, flexWrap: "wrap", marginBottom: 4 }}>
            <span style={{ color: "#4a9" }}>
              Rescued {rescuedPct != null ? `${rescuedPct.toFixed(1)}%` : ""} ({fmtBytesShort(rescued)} / {fmtBytesShort(total)})
            </span>
            {untriedLeft > 0 && (
              <span className="catalogue-dim">Still to try: {fmtBytesShort(untriedLeft)}</span>
            )}
            {bad > 0 && (
              <span style={{ color: "#c33" }}>Bad: {fmtBytesShort(bad)} ({badPct?.toFixed(2)}%)</span>
            )}
          </div>
        )}

        {/* Disc map */}
        {hasMap && (
          <DiscMap
            rescued={rescued ?? 0}
            bad={bad ?? 0}
            untried={untriedLeft ?? 0}
            total={total}
          />
        )}

        {/* Progress bar — always green for rescued %; disc map above shows bad/untried */}
        {hasMap && (
          <div style={{ height: 6, background: "var(--border)", borderRadius: 3, overflow: "hidden", marginBottom: 4 }}>
            <div style={{ height: "100%", width: `${rescuedPct}%`, background: "#4a9", borderRadius: 3, transition: "width 0.5s" }} />
          </div>
        )}

        {/* Comparison + final summary */}
        {comparisonEl && <div style={{ marginTop: 4 }}>{comparisonEl}</div>}
        {isDone && ddrescue_unreadable_bytes != null && (
          <div style={{ marginTop: 4, fontWeight: 600, color: ddrescue_unreadable_bytes > 0 ? "#c33" : "#4a9" }}>
            {ddrescue_unreadable_bytes > 0
              ? `${fmtBytesShort(ddrescue_unreadable_bytes)} unrecoverable`
              : "Fully recovered — no bad sectors"}
          </div>
        )}
      </div>
    );
  }

  // ── make_iso_and_replace progress ──
  if (action === "make_iso_and_replace") {
    // Parse completed steps from log
    const logText = run.log || "";
    const stepsDone = ISO_STEPS.map((step, i) => {
      // Steps write "Step N/5:" markers in the log
      return logText.includes(`Step ${i + 1}/5:`);
    });
    const lastDone = stepsDone.lastIndexOf(true);
    // % from output_bytes vs mapfile_total_bytes (img file size)
    const pct = (output_bytes && total) ? Math.min(100, (output_bytes / total) * 100) : null;

    return (
      <div style={{ border: "1px solid var(--border)", borderRadius: 6, padding: "10px 14px", marginBottom: 12, fontSize: 13 }}>
        {pct != null && (
          <>
            <div style={{ marginBottom: 4 }}>Decrypting: {pct.toFixed(0)}% ({fmtBytesShort(output_bytes)} / {fmtBytesShort(total)})</div>
            <div style={{ height: 6, background: "var(--border)", borderRadius: 3, overflow: "hidden", marginBottom: 6 }}>
              <div style={{ height: "100%", width: `${pct}%`, background: "#4a9", borderRadius: 3, transition: "width 0.5s" }} />
            </div>
          </>
        )}
        <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
          {ISO_STEPS.slice(0, 4).map((step, i) => (
            <span
              key={step}
              className={`status-pill ${i <= lastDone ? "done" : i === lastDone + 1 && isActive ? "ripping" : "idle"}`}
              style={{ fontSize: 12, opacity: i > lastDone + 1 ? 0.4 : 1 }}
            >
              {i <= lastDone ? `✓ ${step}` : step}
            </span>
          ))}
        </div>
      </div>
    );
  }

  return null;
}

// ── Main component ───────────────────────────────────────────────────────────

// ── In-page confirmation dialog ───────────────────────────────────────────────

function ConfirmDialog({ title, message, confirmLabel = "Confirm", onConfirm, onCancel, destructive = false }) {
  return (
    <div style={{
      position: "fixed", inset: 0, background: "rgba(0,0,0,0.55)", zIndex: 1000,
      display: "flex", alignItems: "center", justifyContent: "center",
    }}>
      <div style={{
        background: "var(--bg, #1a1a1a)", border: "1px solid var(--border)", borderRadius: 8,
        padding: "20px 24px", maxWidth: 440, width: "90%", boxShadow: "0 8px 32px rgba(0,0,0,0.5)",
      }}>
        <div style={{ fontWeight: 700, fontSize: 15, marginBottom: 10 }}>{title}</div>
        <div style={{ fontSize: 13, color: "var(--text-muted, #aaa)", marginBottom: 20, lineHeight: 1.5 }}>
          {message}
        </div>
        <div style={{ display: "flex", gap: 10, justifyContent: "flex-end" }}>
          <button onClick={onCancel} style={{ padding: "6px 16px", cursor: "pointer" }}>Cancel</button>
          <button
            onClick={onConfirm}
            className={destructive ? "ripping-pause" : "ripping-toggle"}
            style={{ padding: "6px 16px" }}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

export default function Rescue() {
  const navigate = useNavigate();
  const [status, setStatus] = useState(null);
  const [error, setError] = useState(null);
  const [logLines, setLogLines] = useState([]);
  const [outputOpen, setOutputOpen] = useState(false);
  const [actionPending, setActionPending] = useState(false);
  const [userScrolledUp, setUserScrolledUp] = useState(false);
  const [readRate, setReadRate] = useState(null); // bytes/sec derived from successive polls
  const [clearConfirmOpen, setClearConfirmOpen] = useState(false);
  const logRef = useRef(null);
  const logOffsetRef = useRef(0);
  const activeRunIdRef = useRef(null);
  const termStateRef = useRef({ lines: [], cursorLine: 0, cursorCol: 0 });
  // Track previous mapfile sample for read-rate computation
  const prevMapfileRef = useRef(null); // { rescued_bytes, ts }

  const fetchStatus = useCallback(() => {
    api.getRescueStatus()
      .then((d) => {
        setStatus(d);
        setError(null);
        const runId = d.current_run?.id ?? null;
        if (runId !== activeRunIdRef.current) {
          activeRunIdRef.current = runId;
          logOffsetRef.current = 0;
          termStateRef.current = { lines: [], cursorLine: 0, cursorCol: 0 };
          setLogLines([]);
          setUserScrolledUp(false);
          prevMapfileRef.current = null;
          setReadRate(null);
          if (runId !== null) setOutputOpen(true);
        }
        // Compute read rate from rescued_bytes change between consecutive polls.
        // Show 0 when rescued_bytes is not increasing (stalled); clear when run ends.
        const run = d.current_run;
        if (run && STATUS_RUNNING.has(run.status) && run.mapfile_rescued_bytes != null) {
          const now = Date.now();
          const prev = prevMapfileRef.current;
          if (prev != null) {
            const dt = (now - prev.ts) / 1000;
            if (dt > 0.5) {
              if (run.mapfile_rescued_bytes > prev.rescued_bytes) {
                setReadRate((run.mapfile_rescued_bytes - prev.rescued_bytes) / dt);
              } else {
                setReadRate(0);
              }
            }
          }
          prevMapfileRef.current = { rescued_bytes: run.mapfile_rescued_bytes, ts: now };
        } else if (!run || !STATUS_RUNNING.has(run?.status)) {
          setReadRate(null);
        }
      })
      .catch((e) => setError(e.message));
  }, []);

  useEffect(() => {
    fetchStatus();
    const id = setInterval(fetchStatus, POLL_MS);
    return () => clearInterval(id);
  }, [fetchStatus]);

  useEffect(() => {
    if (status && !status.enabled) {
      navigate("/drive-status", { replace: true });
    }
  }, [status?.enabled, navigate]);

  // Incremental log polling with terminal emulation and reset detection.
  useEffect(() => {
    let id = null;
    function pollLog() {
      const run = status?.current_run;
      if (!run) return;
      const isActive = STATUS_RUNNING.has(run.status);
      if (!isActive && logOffsetRef.current > 0) return;
      api.getRescueLog(run.id, logOffsetRef.current)
        .then((d) => {
          if (d.reset) {
            // Window scrolled past stored offset — replace content with current window.
            const freshState = applyTerminalChunk({ lines: [], cursorLine: 0, cursorCol: 0 }, d.text);
            termStateRef.current = freshState;
            setLogLines(freshState.lines.slice());
            logOffsetRef.current = d.offset;
          } else if (d.text) {
            termStateRef.current = applyTerminalChunk(termStateRef.current, d.text);
            setLogLines(termStateRef.current.lines.slice());
            logOffsetRef.current = d.offset;
          }
        })
        .catch(() => {});
    }
    if (status?.current_run) {
      pollLog();
      id = setInterval(pollLog, LOG_POLL_MS);
    }
    return () => { if (id) clearInterval(id); };
  }, [status?.current_run?.id, status?.current_run?.status]);

  useEffect(() => {
    if (!userScrolledUp && logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight;
    }
  }, [logLines, userScrolledUp]);

  function handleLogScroll() {
    const el = logRef.current;
    if (!el) return;
    setUserScrolledUp(el.scrollHeight - el.scrollTop - el.clientHeight >= 60);
  }

  function handleStart(action) {
    setActionPending(true);
    api.startRescueRun(action)
      .then(() => {
        termStateRef.current = { lines: [], cursorLine: 0, cursorCol: 0 };
        logOffsetRef.current = 0;
        setLogLines([]);
        setUserScrolledUp(false);
        setOutputOpen(true);
        fetchStatus();
      })
      .catch((e) => setError(e.message))
      .finally(() => setActionPending(false));
  }

  function handleCancel() {
    const runId = status?.current_run?.id;
    if (!runId) return;
    setActionPending(true);
    api.cancelRescueRun(runId)
      .catch((e) => setError(e.message))
      .finally(() => { setActionPending(false); fetchStatus(); });
  }

  function handleClearFiles() {
    setClearConfirmOpen(true);
  }

  function handleClearConfirmed() {
    setClearConfirmOpen(false);
    setActionPending(true);
    api.clearRescueFiles()
      .then(() => fetchStatus())
      .catch((e) => setError(e.message))
      .finally(() => setActionPending(false));
  }

  if (!status) return <div className="catalogue-dim">Loading rescue status…</div>;

  const {
    enabled, disc, current_run, img_exists, rescue_img_bytes, rescue_dir,
    rescue_dir_free_gb: free_gb,
    existing_rip_unreadable_bytes, existing_rip_method,
    drive_history, untried_drives,
  } = status;
  const run = current_run;
  const runActive = run && STATUS_RUNNING.has(run.status);
  const anyBusy = runActive || actionPending;

  return (
    <div style={{ overflowX: "hidden" }}>
      <div className="panel"><h2>Rescue</h2></div>

      {error && (
        <div className="status-pill error" style={{ marginBottom: 12, padding: "6px 12px" }}>{error}</div>
      )}

      {/* Disc info */}
      {disc && (
        <div style={{ border: "1px solid var(--border)", borderRadius: 6, padding: "12px 16px", marginBottom: 14 }}>
          <div style={{ fontWeight: 600, marginBottom: 4 }}>
            {disc.temp_name || `Disc #${disc.id}`}
          </div>
          <div className="catalogue-dim" style={{ fontSize: 13, marginBottom: 4 }}>
            Fingerprint: {disc.disc_fingerprint || "—"} · Quality: {disc.rip_quality || "—"}
            {existing_rip_unreadable_bytes != null && existing_rip_unreadable_bytes > 0 && (
              <span style={{ color: "#c33" }}> · {fmtBytesShort(existing_rip_unreadable_bytes)} lost ({existing_rip_method || "unknown"})</span>
            )}
            {existing_rip_unreadable_bytes === 0 && (
              <span style={{ color: "#4a9" }}> · fully readable</span>
            )}
          </div>
          {disc.error_message && (
            <div style={{ fontSize: 13, color: "var(--error-text, #c33)" }}>Error: {disc.error_message}</div>
          )}
          {rescue_dir && disc.disc_fingerprint && (
            <div className="catalogue-dim" style={{ fontSize: 12, marginTop: 4, fontFamily: "monospace" }}>
              Work folder: {rescue_dir}/{disc.id}-{disc.disc_fingerprint.replace(":", "-")}/
            </div>
          )}
        </div>
      )}

      {/* Item 4: Drive pills */}
      <DrivePills driveHistory={drive_history} untriedDrives={untried_drives} />

      {/* Action buttons */}
      {enabled && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 16 }}>
          <button onClick={() => handleStart("ddrescue")} disabled={anyBusy} className="ripping-toggle">
            {ACTION_LABELS.ddrescue}
          </button>
          <button
            onClick={() => handleStart("retry_bad_sectors")}
            disabled={anyBusy || !img_exists}
            title={!img_exists ? "Run ddrescue first to create the image and mapfile" : undefined}
            className="ripping-toggle"
          >
            {ACTION_LABELS.retry_bad_sectors}
          </button>
          <button
            onClick={() => handleStart("make_iso_and_replace")}
            disabled={anyBusy || !img_exists}
            title={!img_exists ? "Run ddrescue first to create the image" : undefined}
            className="ripping-toggle"
          >
            {ACTION_LABELS.make_iso_and_replace}
          </button>
          <button onClick={handleClearFiles} disabled={anyBusy} className="ripping-pause">
            {ACTION_LABELS.clear_files}
          </button>
        </div>
      )}

      {/* In-page confirmation for Clear Rescue Files */}
      {clearConfirmOpen && (
        <ConfirmDialog
          title="Clear Rescue Files"
          message={
            `Delete the rescue image${rescue_img_bytes != null ? ` (${fmtBytes(rescue_img_bytes)})` : ""}` +
            ` and mapfile` +
            (disc?.temp_name ? ` for ${disc.temp_name}` : "") +
            `? Rescue progress for this disc will be lost.`
          }
          confirmLabel="Delete"
          destructive
          onConfirm={handleClearConfirmed}
          onCancel={() => setClearConfirmOpen(false)}
        />
      )}

      {/* Warnings */}
      {enabled && free_gb != null && free_gb < 10 && (
        <div style={{ border: "1px solid var(--warning-border, #c80)", borderRadius: 6, padding: "8px 12px", marginBottom: 12, fontSize: 13, color: "var(--warning-text, #850)" }}>
          ⚠ Low disk space: {free_gb} GB free in rescue folder.
        </div>
      )}
      {run?.fingerprint_mismatch && (
        <div style={{ border: "2px solid var(--error-border, #c33)", borderRadius: 6, padding: "10px 14px", marginBottom: 12, fontSize: 14, fontWeight: 600, color: "var(--error-text, #c33)" }}>
          ⚠ Fingerprint mismatch — prod import will refuse this ISO
        </div>
      )}

      {/* Run status row */}
      {run && (
        <div style={{ marginBottom: 12, display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <span>
            <strong>{ACTION_LABELS[run.action] || run.action}</strong>
            {" — "}
            <span className={`status-pill ${runPillClass(run)}`}>{run.status}</span>
          </span>
          {runActive && (
            <button onClick={handleCancel} disabled={actionPending} className="ripping-pause">Cancel</button>
          )}
          {run.iso_path && (
            <span className="catalogue-dim" style={{ fontSize: 12, fontFamily: "monospace" }}>ISO: {run.iso_path}</span>
          )}
        </div>
      )}

      {/* Item 13: Progress panel */}
      {run && (run.action === "ddrescue" || run.action === "make_iso_and_replace") && (
        <ProgressPanel
          run={run}
          existingUnreadable={existing_rip_unreadable_bytes}
          startedAt={run.started_at}
          readRate={readRate}
        />
      )}

      {/* Collapsible output pane */}
      {run && (
        <div>
          <button
            onClick={() => setOutputOpen((o) => !o)}
            style={{ background: "none", border: "none", cursor: "pointer", color: "var(--text-muted, #888)", fontSize: 13, padding: "2px 0", marginBottom: outputOpen ? 6 : 0, display: "flex", alignItems: "center", gap: 4 }}
          >
            <span>{outputOpen ? "▾" : "▸"}</span>
            <span>Output {logLines.length > 0 ? `(${logLines.length} lines)` : ""}</span>
          </button>
          {outputOpen && (
            <div
              ref={logRef}
              onScroll={handleLogScroll}
              style={{ background: "#0a0a0a", color: "#f5d76e", fontFamily: "monospace", fontSize: 14, padding: "10px 12px", borderRadius: 6, width: "100%", boxSizing: "border-box", height: "calc(100vh - 340px)", minHeight: 300, overflowY: "auto", overflowX: "hidden", whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
            >
              {logLines.length > 0 ? logLines.join("\n") : <span style={{ color: "#888" }}>No output yet.</span>}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
