import React, { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";
import ConfirmDialog from "../components/ConfirmDialog";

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
  if (statusChar === '+') return 'Finished';
  const opLabel = STATUS_CHAR_LABELS[statusChar];
  // '/' (scraping) and '-' (retrying) only occur in pass 2 of the standard
  // 2-pass workflow (-n then -d); the ddrescue mapfile resets the internal
  // pass counter to 1 each invocation, so infer pass 2 from the status char.
  if (statusChar === '/' || statusChar === '-') {
    return opLabel ? `Pass 2 — ${opLabel}` : 'Pass 2';
  }
  if (phase && opLabel) return `Pass ${phase} — ${opLabel}`;
  if (opLabel) return opLabel;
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

// ── Drive pills ──────────────────────────────────────────────────────────────

// Extract trailing drive number for sort (e.g. "Drive 2" → 2, "Drive 10" → 10).
function _driveNum(label) {
  const m = (label || "").match(/(\d+)\s*$/);
  return m ? parseInt(m[1], 10) : Infinity;
}

function DrivePills({ driveHistory, untriedDrives, currentDriveLabel }) {
  const historyLabels = new Set((driveHistory || []).map((h) => h.drive_label));
  // Show a "current" pill only when the current drive has no history entry yet.
  const showCurrentPill = currentDriveLabel && !historyLabels.has(currentDriveLabel);
  if (!driveHistory?.length && !untriedDrives?.length && !showCurrentPill) return null;

  // Build a flat list of all pills, sort by drive number.
  const pills = [];
  if (showCurrentPill) {
    pills.push({ key: `cur-${currentDriveLabel}`, sortKey: _driveNum(currentDriveLabel), render: () => (
      <span
        className="status-pill ripping"
        style={{ fontWeight: 700, outline: "2px solid currentColor", outlineOffset: 1 }}
        title="Current drive"
      >
        {currentDriveLabel} · current
      </span>
    )});
  }
  for (const h of driveHistory || []) {
    const bad = h.unreadable_bytes;
    const badStr = h.is_running
      ? "running"
      : h.run_status === "failed"
        ? "failed"
        : bad == null
          ? "unknown"
          : bad === 0
            ? "clean"
            : `${fmtBytesShort(bad)} bad`;
    const recovStr = (h.recovered_this_run != null && h.recovered_this_run > 0)
      ? `+${fmtBytesShort(h.recovered_this_run)}`
      : null;
    const label = `${h.drive_label}${h.run_date ? ` · ${h.run_date}` : ""}${recovStr ? ` · ${recovStr}` : ""} · ${badStr}`;
    pills.push({ key: h.drive_label, sortKey: _driveNum(h.drive_label), render: () => (
      <span
        className={`status-pill ${h.is_current_drive ? "ripping" : "done"}`}
        style={h.is_current_drive ? { fontWeight: 700, outline: "2px solid currentColor", outlineOffset: 1 } : {}}
        title={h.is_current_drive ? "Current drive" : undefined}
      >
        {label}
      </span>
    )});
  }
  for (const lbl of untriedDrives || []) {
    pills.push({ key: `un-${lbl}`, sortKey: _driveNum(lbl), render: () => (
      <span className="status-pill idle" style={{ opacity: 0.45 }}>{lbl} · untried</span>
    )});
  }
  pills.sort((a, b) => a.sortKey - b.sortKey);

  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 14, marginLeft: 16, paddingTop: 3 }}>
      {pills.map((p) => <React.Fragment key={p.key}>{p.render()}</React.Fragment>)}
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
    completed_at: completedAt,
    output_bytes, ddrescue_unreadable_bytes,
    rescued_bytes_start: rescuedStart,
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

    // Elapsed time — freeze at completed_at once the run ends
    const elapsedMs = startedAt
      ? (isActive
          ? now - new Date(startedAt).getTime()
          : completedAt
            ? new Date(completedAt).getTime() - new Date(startedAt).getTime()
            : null)
      : null;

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
        {hasMap && (() => {
          const rescuedThisRun = (rescued != null && rescuedStart != null)
            ? rescued - rescuedStart : null;
          return (
            <div style={{ display: "flex", gap: 16, flexWrap: "wrap", marginBottom: 4 }}>
              <span style={{ color: "#4a9" }}>
                Rescued {rescuedPct != null ? `${rescuedPct.toFixed(1)}%` : ""} ({fmtBytesShort(rescued)} / {fmtBytesShort(total)})
              </span>
              {rescuedThisRun != null && rescuedThisRun > 0 && (
                <span style={{ color: "#4a9", fontWeight: 600 }}>+{fmtBytesShort(rescuedThisRun)} this run</span>
              )}
              {untriedLeft > 0 && (
                <span className="catalogue-dim">Still to try: {fmtBytesShort(untriedLeft)}</span>
              )}
              {bad > 0 && (
                <span style={{ color: "#c33" }}>Bad: {fmtBytesShort(bad)} ({badPct?.toFixed(2)}%)</span>
              )}
            </div>
          );
        })()}

        {/* Disc map */}
        {hasMap && (
          <DiscMap
            rescued={rescued ?? 0}
            bad={bad ?? 0}
            untried={untriedLeft ?? 0}
            total={total}
          />
        )}

        {/* Comparison + final summary */}
        {comparisonEl && <div style={{ marginTop: 4 }}>{comparisonEl}</div>}
        {isDone && ddrescue_unreadable_bytes != null && (
          <div style={{ marginTop: 4, fontWeight: 600, color: ddrescue_unreadable_bytes > 0 ? "#c33" : "#4a9" }}>
            {ddrescue_unreadable_bytes > 0
              ? `${fmtBytesShort(ddrescue_unreadable_bytes)} unread so far (try another drive)`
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
          <div style={{ marginBottom: 6 }}>Decrypting: {pct.toFixed(0)}% ({fmtBytesShort(output_bytes)} / {fmtBytesShort(total)})</div>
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

// ConfirmDialog is imported from ../components/ConfirmDialog

export default function Rescue() {
  const navigate = useNavigate();
  const [status, setStatus] = useState(null);
  const [error, setError] = useState(null);
  const [logLines, setLogLines] = useState([]);
  const [actionPending, setActionPending] = useState(false);
  const [userScrolledUp, setUserScrolledUp] = useState(false);
  const [readRate, setReadRate] = useState(null); // bytes/sec derived from successive polls
  const [clearConfirmOpen, setClearConfirmOpen] = useState(false);
  const [orphanClearId, setOrphanClearId] = useState(null); // rf.id of orphan being confirmed
  const [clearingOrphanIds, setClearingOrphanIds] = useState(new Set());
  const clearingOrphanIdsRef = useRef(new Set());
  const logRef = useRef(null);
  const logOffsetRef = useRef(0); // 0 = not fetched yet; 1 = fetched (stops polling when done)
  const activeRunIdRef = useRef(null);
  const lastLogTextRef = useRef(""); // dedup: skip setLogLines when text unchanged
  // Track previous mapfile sample for read-rate computation (mapfile_updated_at based)
  const prevMapfileRef = useRef(null); // { rescued_bytes, updated_at_ms }

  const fetchStatus = useCallback(() => {
    api.getRescueStatus()
      .then((d) => {
        setStatus(d);
        setError(null);
        const runId = d.current_run?.id ?? null;
        if (runId !== activeRunIdRef.current) {
          activeRunIdRef.current = runId;
          logOffsetRef.current = 0;
          lastLogTextRef.current = "";
          setLogLines([]);
          setUserScrolledUp(false);
          prevMapfileRef.current = null;
          setReadRate(null);
        }
        // Compute read rate from observed changes in rescued_bytes.
        // mapfile_updated_at changes every ~2 s (each DB poll) even when
        // ddrescue hasn't written the mapfile yet, so using it as a timer
        // gives a ~5× overestimate. Instead we track the client-side timestamp
        // of when rescued_bytes last changed, and divide the byte delta by that
        // real elapsed interval (~10 s when ddrescue is running normally).
        const run = d.current_run;
        if (run && STATUS_RUNNING.has(run.status) && run.mapfile_rescued_bytes != null) {
          const bytes = run.mapfile_rescued_bytes;
          const prev = prevMapfileRef.current;
          if (!prev) {
            prevMapfileRef.current = { rescued_bytes: bytes, observed_at_ms: Date.now() };
          } else if (bytes !== prev.rescued_bytes) {
            const dtMs = Date.now() - prev.observed_at_ms;
            const dBytes = bytes - prev.rescued_bytes;
            // Skip rate on first non-zero jump (prev=0): startup lag causes a
            // multi-second backlog to land in one poll interval, inflating the rate.
            if (dtMs > 0 && dBytes > 0 && prev.rescued_bytes > 0) {
              setReadRate(dBytes / (dtMs / 1000));
            } else if (dtMs > 0 && prev.rescued_bytes > 0) {
              setReadRate(0);
            }
            prevMapfileRef.current = { rescued_bytes: bytes, observed_at_ms: Date.now() };
          } else {
            // bytes unchanged — if stalled for >20s (2× mapfile-interval) show 0.
            // Keep observed_at_ms unchanged so dtMs accumulates correctly when
            // bytes eventually do change.
            const stalledMs = Date.now() - prev.observed_at_ms;
            if (stalledMs > 20_000) {
              setReadRate(0);
            }
          }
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

  // Log polling — server returns the full VT100-rendered log on every request.
  useEffect(() => {
    let id = null;
    function pollLog() {
      const run = status?.current_run;
      if (!run) return;
      const isActive = STATUS_RUNNING.has(run.status);
      if (!isActive && logOffsetRef.current > 0) return;
      api.getRescueLog(run.id, 0)
        .then((d) => {
          const newText = (d.text || "").trimEnd();
          if (newText !== lastLogTextRef.current) {
            lastLogTextRef.current = newText;
            setLogLines(newText ? newText.split("\n") : []);
          }
          logOffsetRef.current = 1; // mark as fetched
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
        logOffsetRef.current = 0;
        lastLogTextRef.current = "";
        setLogLines([]);
        setUserScrolledUp(false);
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

  function handleOrphanClearConfirmed() {
    const rfId = orphanClearId;
    setOrphanClearId(null);
    // Mark clearing immediately so the button updates before the API round-trip.
    const withId = new Set(clearingOrphanIdsRef.current);
    withId.add(rfId);
    clearingOrphanIdsRef.current = withId;
    setClearingOrphanIds(withId);
    setActionPending(true);
    api.rescueClearOrphan(rfId)
      .then(() => fetchStatus())
      .catch((e) => {
        setError(e.message);
        const without = new Set(clearingOrphanIdsRef.current);
        without.delete(rfId);
        clearingOrphanIdsRef.current = without;
        setClearingOrphanIds(without);
      })
      .finally(() => setActionPending(false));
  }

  // When status updates, remove orphan IDs that have disappeared from the list.
  useEffect(() => {
    const clearing = clearingOrphanIdsRef.current;
    if (clearing.size === 0) return;
    const currentIds = new Set((status?.orphans || []).map((o) => o.id));
    const done = [...clearing].filter((id) => !currentIds.has(id));
    if (done.length === 0) return;
    const next = new Set(clearing);
    done.forEach((id) => next.delete(id));
    clearingOrphanIdsRef.current = next;
    setClearingOrphanIds(next);
  }, [status]);

  if (!status) return <div className="catalogue-dim">Loading rescue status…</div>;

  const {
    enabled, disc, current_run, img_exists, rescue_img_bytes, rescue_dir,
    rescue_dir_free_gb: free_gb,
    existing_rip_unreadable_bytes, existing_rip_method,
    drive_history, untried_drives, current_drive_label,
    rescue_unreadable_bytes,
    orphans = [],
  } = status;
  const run = current_run;
  const runActive = run && STATUS_RUNNING.has(run.status);
  const anyBusy = runActive || actionPending;

  // Make ISO & Replace: enabled when image exists AND rescue beats existing rip
  // (or no existing rip / unknown quality).
  const noUsableRip = disc && (disc.status === "error" || disc.status === "cancelled");
  const makeIsoQualityOk = noUsableRip
    || rescue_unreadable_bytes == null
    || existing_rip_unreadable_bytes == null
    || rescue_unreadable_bytes < existing_rip_unreadable_bytes;

  // Retry Bad Sectors: enabled when image exists and mapfile still has bad/untried bytes.
  const hasBadOrUntried = (run?.mapfile_bad_bytes ?? 0) > 0 || (run?.mapfile_untried_bytes ?? 0) > 0;

  // Tooltip for buttons disabled because the rescue image is absent.
  // When a completed ddrescue run exists the image should be there but isn't
  // (moved/deleted); report its expected path rather than "Run ddrescue first".
  const hasCompletedRun = rescue_unreadable_bytes != null;
  const expectedImgPath = disc && rescue_dir && disc.disc_fingerprint
    ? `${rescue_dir}/${disc.id}-${disc.disc_fingerprint.replace(/:/g, "-")}/${disc.id}.img`
    : null;
  const imgMissingReason = !img_exists
    ? (hasCompletedRun && expectedImgPath
        ? `Image file not found at ${expectedImgPath}`
        : "Run ddrescue first to create the image")
    : null;

  return (
    <div>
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

      {/* Drive pills */}
      <DrivePills driveHistory={drive_history} untriedDrives={untried_drives} currentDriveLabel={current_drive_label} />

      {/* Action buttons */}
      {enabled && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 16, marginLeft: 16 }}>
          <button onClick={() => handleStart("ddrescue")} disabled={anyBusy} className="ripping-toggle">
            {ACTION_LABELS.ddrescue}
          </button>
          <button
            onClick={() => handleStart("retry_bad_sectors")}
            disabled={anyBusy || !img_exists || !hasBadOrUntried}
            title={!img_exists ? imgMissingReason : !hasBadOrUntried ? "No bad or untried sectors remain" : undefined}
            className="ripping-toggle"
          >
            {ACTION_LABELS.retry_bad_sectors}
          </button>
          <button
            onClick={() => handleStart("make_iso_and_replace")}
            disabled={anyBusy || !img_exists || !makeIsoQualityOk}
            title={
              !img_exists
                ? imgMissingReason
                : !makeIsoQualityOk
                  ? `Rescue (${fmtBytesShort(rescue_unreadable_bytes)} bad) is not better than existing rip (${fmtBytesShort(existing_rip_unreadable_bytes)} lost) — cannot replace`
                  : undefined
            }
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

      {/* Run section: heading, progress panel, output pane — indented to match disc details */}
      {run && (
        <div style={{ marginLeft: 16, marginRight: 16 }}>
          {/* Run status row */}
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
              <span className="catalogue-dim" style={{ fontSize: 12, fontFamily: "monospace" }}>
                {run.action === "make_iso_and_replace" ? "ISO" : "Image"}: {run.iso_path}
              </span>
            )}
          </div>

          {/* Progress panel */}
          {(run.action === "ddrescue" || run.action === "make_iso_and_replace") && (
            <ProgressPanel
              run={run}
              existingUnreadable={existing_rip_unreadable_bytes}
              startedAt={run.started_at}
              readRate={readRate}
            />
          )}

          {/* Output pane — always visible */}
          <div
            ref={logRef}
            onScroll={handleLogScroll}
            style={{ background: "#0a0a0a", color: "#f5d76e", fontFamily: "monospace", fontSize: 14, padding: "10px 12px", borderRadius: 6, width: "100%", boxSizing: "border-box", height: "calc(100vh - 390px)", minHeight: 220, overflowY: "auto", overflowX: "hidden", whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
          >
            {logLines.length > 0 ? logLines.join("\n") : <span>No output yet.</span>}
          </div>
        </div>
      )}

      {/* Orphaned rescue folders */}
      {orphans.length > 0 && (
        <div style={{ marginTop: 24, marginLeft: 16, marginRight: 16 }}>
          <div style={{ fontWeight: 600, fontSize: 14, marginBottom: 8 }}>Orphaned rescue folders</div>
          <div style={{ fontSize: 13, color: "var(--text-muted, #aaa)", marginBottom: 10 }}>
            These folders have no matching disc record. Use "Clear" to delete them.
          </div>
          {orphans.map((o) => (
            <div key={o.id} style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 6, fontFamily: "monospace", fontSize: 13 }}>
              <span style={{ flex: 1 }}>{o.folder}</span>
              {o.total_bytes != null && (
                <span style={{ color: "var(--text-muted, #aaa)" }}>{fmtBytes(o.total_bytes)}</span>
              )}
              <button
                className="catalogue-delete-btn"
                onClick={() => setOrphanClearId(o.id)}
                disabled={anyBusy || clearingOrphanIds.has(o.id)}
                title={clearingOrphanIds.has(o.id) ? "Clearing…" : "Clear this orphaned folder"}
              >
                {clearingOrphanIds.has(o.id) ? "Clearing…" : "Clear"}
              </button>
            </div>
          ))}
        </div>
      )}

      {/* Orphan clear confirmation */}
      {orphanClearId !== null && (
        <ConfirmDialog
          title="Clear orphaned folder"
          message={(() => {
            const o = orphans.find((x) => x.id === orphanClearId);
            return `Delete folder ${o?.folder ?? ""}${o?.total_bytes != null ? ` (${fmtBytes(o.total_bytes)})` : ""}? This cannot be undone.`;
          })()}
          confirmLabel="Delete"
          destructive
          onConfirm={handleOrphanClearConfirmed}
          onCancel={() => setOrphanClearId(null)}
        />
      )}
    </div>
  );
}
