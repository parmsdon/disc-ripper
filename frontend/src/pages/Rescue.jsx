import React, { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";
import ConfirmDialog from "../components/ConfirmDialog";
import RescueStorageBar from "../components/RescueStorageBar";

const POLL_MS = 1500;
const LOG_POLL_MS = 1500;

const ACTION_LABELS = {
  ddrescue: "Run ddrescue",
  make_iso_and_replace: "Make ISO & Replace",
  clear_files: "Clear Rescue Files",
};

const STATUS_RUNNING = new Set(["pending", "running"]);

// Step names for make_iso_and_replace pills (match "Step N/5: Done." log markers)
const ISO_STEPS = ["Decrypt & build ISO", "Quality check", "Copy to datastore", "Encode jobs queued"];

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

function _driveNum(label) {
  const m = (label || "").match(/(\d+)\s*$/);
  return m ? parseInt(m[1], 10) : Infinity;
}

function DrivePills({ driveHistory, untriedDrives, currentDriveLabel }) {
  const historyLabels = new Set((driveHistory || []).map((h) => h.drive_label));
  const showCurrentPill = currentDriveLabel && !historyLabels.has(currentDriveLabel);
  if (!driveHistory?.length && !untriedDrives?.length && !showCurrentPill) return null;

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
            : `${fmtBytesShort(bad)} unread`;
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
    <div style={{ display: "flex", flexWrap: "wrap", columnGap: 8, rowGap: 6, marginBottom: 14, marginLeft: 16, paddingTop: 3 }}>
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
      {rescued > 0 && <div style={{ flex: effR, background: "var(--good)", flexShrink: 0 }} />}
      {bad > 0     && <div style={{ flex: effB, background: "var(--error)", flexShrink: 0 }} />}
      {untried > 0 && <div style={{ flex: effU, background: "var(--border-strong, #888)", flexShrink: 0 }} />}
    </div>
  );
}

// ── Unified rescue image panel ───────────────────────────────────────────────

function RescueImagePanel({
  // Line 1: unread bytes in the rescue image
  unreadable,
  mainTitleUnreadable,
  // Line 2 + bar: mapfile data
  mapTotal, mapRescued, mapBad, mapUntried,
  // Line 3: shown when ddrescueRun is non-null (active or last-action ddrescue)
  ddrescueRun,
  readRate,
  // Line 4: shown when showComparison && referenceUnreadable != null
  showComparison,
  referenceUnreadable,
  referenceMainTitle,
}) {
  const [now, setNow] = useState(() => Date.now());
  const isActive = ddrescueRun != null && STATUS_RUNNING.has(ddrescueRun.status);

  useEffect(() => {
    if (!isActive) return;
    const id = setInterval(() => setNow(Date.now()), 5000);
    return () => clearInterval(id);
  }, [isActive]);

  const hasMap = mapTotal != null && mapTotal > 0;
  const untriedLeft = hasMap
    ? (mapUntried ?? (mapTotal - (mapRescued ?? 0) - (mapBad ?? 0)))
    : null;

  // Line 1: use live mapfile unread during active ddrescue; stored figure otherwise.
  const shownUnread = unreadable ?? (hasMap ? (untriedLeft ?? 0) + (mapBad ?? 0) : null);
  if (shownUnread == null && !hasMap) return null;

  const rescuedPct = hasMap && mapRescued != null
    ? Math.floor((mapRescued / mapTotal) * 1000) / 10
    : null;
  const badPct = hasMap && mapBad != null ? (mapBad / mapTotal) * 100 : null;

  // Line 3: elapsed / remaining / recovered-this-run
  let elapsedEl = null;
  if (ddrescueRun) {
    const {
      started_at: startedAt, completed_at: completedAt, status: drStatus,
      rescued_bytes_start: rescuedStart, mapfile_rescued_bytes: drRescued,
      mapfile_rescued_at: rescuedAt,
    } = ddrescueRun;
    const drActive = STATUS_RUNNING.has(drStatus);
    const elapsedMs = startedAt
      ? (drActive
          ? now - new Date(startedAt).getTime()
          : completedAt
            ? new Date(completedAt).getTime() - new Date(startedAt).getTime()
            : null)
      : null;
    const remainingMs = (drActive && readRate > 0 && untriedLeft != null && untriedLeft > 0)
      ? (untriedLeft / readRate) * 1000
      : null;
    const rescuedThisRun = (drRescued != null && rescuedStart != null)
      ? drRescued - rescuedStart : null;

    const staleSecs = rescuedAt ? (now - new Date(rescuedAt).getTime()) / 1000 : null;
    const staleAmber = drActive && staleSecs != null && staleSecs > 300;
    const staleRed   = drActive && staleSecs != null && staleSecs > 900;
    const staleColor = staleRed ? "var(--error)" : staleAmber ? "var(--warn)" : null;

    if (elapsedMs != null) {
      elapsedEl = (
        <div style={{ display: "flex", gap: 16, flexWrap: "wrap", marginTop: 6 }} className="catalogue-dim">
          <span>Elapsed: {fmtDuration(elapsedMs)}</span>
          <span>Remaining: {remainingMs != null ? `~${fmtDuration(remainingMs)}` : "—"}</span>
          {rescuedThisRun != null && rescuedThisRun > 0 && (
            <span style={{ color: "var(--good)" }}>+{fmtBytesShort(rescuedThisRun)} this run</span>
          )}
          {staleColor && (
            <span style={{ color: staleColor, fontWeight: staleRed ? 700 : 400 }}>
              {staleRed
                ? `No progress for ${Math.floor(staleSecs / 60)} min — consider Cancel and trying another drive`
                : `No progress for ${Math.floor(staleSecs / 60)} min`}
            </span>
          )}
        </div>
      );
    }
  }

  // Line 4: comparison against installed rip (only when rescue not yet installed)
  let comparisonEl = null;
  if (showComparison && referenceUnreadable != null && shownUnread != null) {
    if (referenceUnreadable === 0) {
      comparisonEl = <span className="catalogue-dim">Installed rip was already clean</span>;
    } else {
      const useMT = mainTitleUnreadable != null && referenceMainTitle != null;
      const cmpNew = useMT ? mainTitleUnreadable : shownUnread;
      const cmpOld = useMT ? referenceMainTitle : referenceUnreadable;
      const note = useMT ? " in main title" : "";
      if (cmpNew < cmpOld) {
        comparisonEl = (
          <span style={{ color: "var(--good)" }}>
            Already better: {fmtBytesShort(cmpNew)} vs {fmtBytesShort(cmpOld)}{note} (installed rip)
          </span>
        );
      } else if (cmpNew === cmpOld) {
        comparisonEl = (
          <span className="catalogue-dim">Same as installed rip ({fmtBytesShort(cmpOld)}{note})</span>
        );
      } else {
        comparisonEl = (
          <span className="catalogue-dim">
            Not better yet: {fmtBytesShort(cmpNew)} vs {fmtBytesShort(cmpOld)}{note} (installed rip)
          </span>
        );
      }
    }
  }

  return (
    <div style={{ border: "1px solid var(--border)", borderRadius: 6, padding: "10px 14px", marginBottom: 12, fontSize: 13 }}>
      {/* Line 1 */}
      {shownUnread != null && (
        <div style={{ fontWeight: 600, color: shownUnread > 0 ? "var(--error)" : "var(--good)", marginBottom: hasMap ? 4 : 0 }}>
          {shownUnread > 0 ? (
            <>
              {`Rescue image: ${fmtBytesShort(shownUnread)} unread`}
              {mainTitleUnreadable != null ? (
                mainTitleUnreadable > 0
                  ? <span style={{ fontWeight: 400, color: "var(--error)" }}> · {fmtBytesShort(mainTitleUnreadable)} in main title</span>
                  : <span style={{ fontWeight: 400, color: "var(--good)" }}> · main title intact</span>
              ) : isActive ? (
                <span style={{ fontWeight: 400, color: "var(--text)" }}> · main title: pending</span>
              ) : null}
            </>
          ) : "Rescue image: fully recovered — no bad sectors"}
        </div>
      )}

      {/* Line 2 */}
      {hasMap && (
        <div style={{ display: "flex", gap: 16, flexWrap: "wrap", marginBottom: 4 }}>
          {mapRescued != null && (
            <span style={{ color: "var(--good)" }}>
              Rescued {rescuedPct != null ? `${rescuedPct.toFixed(1)}%` : ""} ({fmtBytesShort(mapRescued)} / {fmtBytesShort(mapTotal)})
            </span>
          )}
          {untriedLeft > 0 && <span className="catalogue-dim">Still to try: {fmtBytesShort(untriedLeft)}</span>}
          {mapBad > 0 && <span style={{ color: "var(--error)" }}>Bad: {fmtBytesShort(mapBad)} ({badPct?.toFixed(2)}%)</span>}
        </div>
      )}

      {/* Bar */}
      {hasMap && <DiscMap rescued={mapRescued ?? 0} bad={mapBad ?? 0} untried={untriedLeft ?? 0} total={mapTotal} />}

      {/* Line 3 */}
      {elapsedEl}

      {/* Line 4 */}
      {comparisonEl && <div style={{ marginTop: 4 }}>{comparisonEl}</div>}
    </div>
  );
}

// ── Make ISO step list ───────────────────────────────────────────────────────

function MakeIsoSteps({ run }) {
  if (!run || run.action !== "make_iso_and_replace") return null;
  const isActive = STATUS_RUNNING.has(run.status);
  const logText = run.log || "";
  const stepsDone = ISO_STEPS.map((_, i) => logText.includes(`Step ${i + 1}/5: Done.`));
  const lastDone = stepsDone.lastIndexOf(true);
  const pct = (run.output_bytes && run.mapfile_total_bytes)
    ? Math.min(100, (run.output_bytes / run.mapfile_total_bytes) * 100)
    : null;

  return (
    <div style={{ border: "1px solid var(--border)", borderRadius: 6, padding: "10px 14px", marginBottom: 12, fontSize: 13 }}>
      {pct != null && (
        <div style={{ marginBottom: 6 }}>Decrypting: {pct.toFixed(0)}% ({fmtBytesShort(run.output_bytes)} / {fmtBytesShort(run.mapfile_total_bytes)})</div>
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

// ── Main component ───────────────────────────────────────────────────────────

export default function Rescue() {
  const navigate = useNavigate();
  const [status, setStatus] = useState(null);
  const [error, setError] = useState(null);
  const [logLines, setLogLines] = useState([]);
  const [actionPending, setActionPending] = useState(false);
  const [userScrolledUp, setUserScrolledUp] = useState(false);
  const [readRate, setReadRate] = useState(null);
  const [clearConfirmOpen, setClearConfirmOpen] = useState(false);
  const logRef = useRef(null);
  const logOffsetRef = useRef(0);
  const activeRunIdRef = useRef(null);
  const lastLogTextRef = useRef("");
  const prevMapfileRef = useRef(null);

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
        const run = d.current_run;
        if (run && STATUS_RUNNING.has(run.status) && run.mapfile_rescued_bytes != null) {
          const bytes = run.mapfile_rescued_bytes;
          const prev = prevMapfileRef.current;
          if (!prev) {
            prevMapfileRef.current = { rescued_bytes: bytes, observed_at_ms: Date.now() };
          } else if (bytes !== prev.rescued_bytes) {
            const dtMs = Date.now() - prev.observed_at_ms;
            const dBytes = bytes - prev.rescued_bytes;
            if (dtMs > 0 && dBytes > 0 && prev.rescued_bytes > 0) {
              setReadRate(dBytes / (dtMs / 1000));
            } else if (dtMs > 0 && prev.rescued_bytes > 0) {
              setReadRate(0);
            }
            prevMapfileRef.current = { rescued_bytes: bytes, observed_at_ms: Date.now() };
          } else {
            const stalledMs = Date.now() - prev.observed_at_ms;
            if (stalledMs > 20_000) setReadRate(0);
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
          logOffsetRef.current = 1;
        })
        .catch(() => {});
    }
    let delayedId = null;
    if (status?.current_run) {
      if (!STATUS_RUNNING.has(status.current_run.status)) {
        logOffsetRef.current = 0;
        delayedId = setTimeout(() => {
          logOffsetRef.current = 0;
          pollLog();
        }, LOG_POLL_MS);
      }
      pollLog();
      id = setInterval(pollLog, LOG_POLL_MS);
    }
    return () => { if (id) clearInterval(id); if (delayedId) clearTimeout(delayedId); };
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

  if (!status) return <div className="catalogue-dim">Loading rescue status…</div>;

  const {
    enabled, disc, current_run, img_exists, rescue_img_bytes, rescue_dir,
    rescue_dir_free_gb: free_gb,
    rescue_dir_total_bytes, rescue_dir_free_bytes,
    rescue_files_total_bytes, rescue_files_disc_count,
    rescue_disc_total_bytes,
    existing_rip_unreadable_bytes, existing_main_title_unreadable_bytes, existing_rip_method,
    installed_rescue_unreadable_bytes, installed_rescue_main_title_unreadable_bytes,
    drive_history, untried_drives, current_drive_label,
    rescue_unreadable_bytes, rescue_main_title_unreadable_bytes, rescue_latest_ddrescue,
    disc_iso_missing, has_rescue_files,
  } = status;
  const run = current_run;
  const runActive = run && STATUS_RUNNING.has(run.status);
  const anyBusy = runActive || actionPending;

  // Show the rescue panel when there is rescue history OR an active/recent run.
  const hasRescueData = rescue_latest_ddrescue != null || rescue_unreadable_bytes != null;
  const hasInstalledRescue = disc?.rip_quality === "rescued" && installed_rescue_unreadable_bytes != null;
  const showRescueSummary = hasRescueData || hasInstalledRescue;
  const showPanel = showRescueSummary || (run != null);

  // For rescued discs with cleared files: summary pulls from installed rescue figures.
  const summaryUnreadable = hasRescueData
    ? rescue_unreadable_bytes
    : (hasInstalledRescue ? installed_rescue_unreadable_bytes : null);
  const summaryMainTitle = hasRescueData
    ? rescue_main_title_unreadable_bytes
    : (hasInstalledRescue ? installed_rescue_main_title_unreadable_bytes : null);

  // Panel mapfile source: current ddrescue run (active or last), else latest ddrescue run.
  const ddrescueRun = (run?.action === "ddrescue") ? run : null;
  const mapfileSource = ddrescueRun ?? rescue_latest_ddrescue;
  const mapTotal   = mapfileSource?.mapfile_total_bytes ?? null;
  const mapRescued = mapfileSource?.mapfile_rescued_bytes ?? null;
  const mapBad     = mapfileSource?.mapfile_bad_bytes ?? null;
  const mapUntried = mapfileSource?.mapfile_untried_bytes ?? null;

  // Line 1 unread: live mapfile during active ddrescue; stored aggregate otherwise.
  const panelUnreadable = (ddrescueRun && runActive)
    ? ((mapUntried ?? 0) + (mapBad ?? 0))
    : summaryUnreadable;
  const panelMainTitle = (ddrescueRun && runActive)
    ? ddrescueRun.main_title_unreadable_bytes
    : summaryMainTitle;

  // Line 4: compare rescue vs installed rip — only when rescue not yet installed.
  const showComparison = disc?.rip_quality !== "rescued";

  // Make ISO button logic
  const noUsableRip = disc && (disc.status === "error" || disc.status === "cancelled");
  const referenceUnreadable = (disc?.rip_quality === "rescued" && installed_rescue_unreadable_bytes != null)
    ? installed_rescue_unreadable_bytes
    : existing_rip_unreadable_bytes;
  const makeIsoQualityOk = noUsableRip
    || rescue_unreadable_bytes == null
    || referenceUnreadable == null
    || rescue_unreadable_bytes < referenceUnreadable;
  const makeIsoEnabled = img_exists && (makeIsoQualityOk || disc_iso_missing);
  const clearEnabled = Boolean(has_rescue_files);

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
          {/* Fingerprint on its own line */}
          <div className="catalogue-dim" style={{ fontSize: 14, marginBottom: 2 }}>
            Fingerprint: {disc.disc_fingerprint || "—"}
          </div>
          {/* Installed rip quality line */}
          <div className="catalogue-dim" style={{ fontSize: 14, marginBottom: 4 }}>
            {`Installed rip: ${disc.rip_quality || "—"}`}
            {disc.rip_quality === "rescued" ? (
              installed_rescue_unreadable_bytes != null ? (
                <>
                  <span style={{ color: installed_rescue_unreadable_bytes > 0 ? "var(--error)" : "var(--good)" }}>
                    {installed_rescue_unreadable_bytes > 0
                      ? ` · ${fmtBytesShort(installed_rescue_unreadable_bytes)} lost (ddrescue)`
                      : " · fully rescued"}
                  </span>
                  {installed_rescue_unreadable_bytes > 0 && installed_rescue_main_title_unreadable_bytes != null && (
                    installed_rescue_main_title_unreadable_bytes > 0
                      ? <span style={{ color: "var(--error)" }}> · {fmtBytesShort(installed_rescue_main_title_unreadable_bytes)} in main title</span>
                      : <span style={{ color: "var(--good)" }}> · main title intact</span>
                  )}
                </>
              ) : null
            ) : (
              <>
                {existing_rip_unreadable_bytes != null && existing_rip_unreadable_bytes > 0 && (
                  <>
                    <span style={{ color: "var(--error)" }}> · {fmtBytesShort(existing_rip_unreadable_bytes)} lost ({existing_rip_method || "unknown"})</span>
                    {existing_main_title_unreadable_bytes != null && (
                      existing_main_title_unreadable_bytes > 0
                        ? <span style={{ color: "var(--error)" }}> · {fmtBytesShort(existing_main_title_unreadable_bytes)} in main title</span>
                        : <span style={{ color: "var(--good)" }}> · main title intact</span>
                    )}
                  </>
                )}
                {existing_rip_unreadable_bytes === 0 && (
                  <span style={{ color: "var(--good)" }}> · fully readable</span>
                )}
              </>
            )}
          </div>
          {disc.error_message && (
            <div style={{ fontSize: 13, color: "var(--error)" }}>Error: {disc.error_message}</div>
          )}
          {rescue_dir && disc.disc_fingerprint && (
            <div className="catalogue-dim" style={{ fontSize: 12, marginTop: 4, fontFamily: "monospace" }}>
              Work folder: {rescue_dir}/{disc.id}-{disc.disc_fingerprint.replace(":", "-")}/
            </div>
          )}
        </div>
      )}

      {/* Storage bar */}
      {rescue_dir_total_bytes != null && (
        <div style={{ marginBottom: 6, marginLeft: 16 }}>
          <RescueStorageBar
            totalBytes={rescue_dir_total_bytes}
            freeBytes={rescue_dir_free_bytes}
            filesTotalBytes={rescue_files_total_bytes}
            filesDiscCount={rescue_files_disc_count}
          />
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
            onClick={() => handleStart("make_iso_and_replace")}
            disabled={anyBusy || !makeIsoEnabled}
            title={
              !img_exists
                ? imgMissingReason
                : (!makeIsoQualityOk && !disc_iso_missing)
                  ? (rescue_unreadable_bytes === referenceUnreadable
                      ? `Installed ISO already matches this image (${fmtBytesShort(referenceUnreadable)} unread)`
                      : `Rescue (${fmtBytesShort(rescue_unreadable_bytes)} bad) is not better than installed ISO (${fmtBytesShort(referenceUnreadable)} lost) — cannot replace`)
                  : undefined
            }
            className="ripping-toggle"
          >
            {ACTION_LABELS.make_iso_and_replace}
          </button>
          <button
            onClick={handleClearFiles}
            disabled={anyBusy || !clearEnabled}
            title={!clearEnabled ? "No rescue files on disk for this disc" : undefined}
            className="ripping-pause"
          >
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

      {/* Low-space warning */}
      {enabled && rescue_dir_free_bytes != null && rescue_disc_total_bytes != null &&
        rescue_dir_free_bytes < rescue_disc_total_bytes + 1_073_741_824 && (
        <div style={{ border: "1px solid var(--warn)", borderRadius: 6, padding: "8px 12px", marginBottom: 12, fontSize: 13, color: "var(--warn)" }}>
          ⚠ Low rescue disk space: {fmtBytesShort(rescue_dir_free_bytes)} free, disc needs ~{fmtBytesShort(rescue_disc_total_bytes + 1_073_741_824)}.
        </div>
      )}

      {/* Run header + panel + log */}
      {run && (
        <div style={{ marginLeft: 16, marginRight: 16 }}>
          <div style={{ marginBottom: 12, display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <span className="identify-section-label" style={{ marginBottom: 0 }}>
              {ACTION_LABELS[run.action] || run.action}
            </span>
            <span className={`status-pill ${runPillClass(run)}`}>{run.status}</span>
            {runActive && (
              <button onClick={handleCancel} disabled={actionPending} className="ripping-pause">Cancel</button>
            )}
            {run.iso_path && (
              <span className="catalogue-dim" style={{ fontSize: 12, fontFamily: "monospace" }}>
                {run.action === "make_iso_and_replace" ? "ISO" : "Image"}: {run.iso_path}
              </span>
            )}
          </div>

          {showPanel && (
            <RescueImagePanel
              unreadable={panelUnreadable}
              mainTitleUnreadable={panelMainTitle}
              mapTotal={mapTotal}
              mapRescued={mapRescued}
              mapBad={mapBad}
              mapUntried={mapUntried}
              ddrescueRun={ddrescueRun}
              readRate={readRate}
              showComparison={showComparison}
              referenceUnreadable={existing_rip_unreadable_bytes}
              referenceMainTitle={existing_main_title_unreadable_bytes}
            />
          )}

          <MakeIsoSteps run={run} />

          <div
            ref={logRef}
            onScroll={handleLogScroll}
            style={{ background: "#0a0a0a", color: "#f5d76e", fontFamily: "monospace", fontSize: 14, padding: "10px 12px", borderRadius: 6, width: "100%", boxSizing: "border-box", height: "calc(100vh - 390px)", minHeight: 220, overflowY: "auto", overflowX: "hidden", whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
          >
            {logLines.length > 0 ? logLines.join("\n") : <span>No output yet.</span>}
          </div>
        </div>
      )}

      {/* No-run summary */}
      {!run && showPanel && (
        <div style={{ marginLeft: 16, marginRight: 16 }}>
          <RescueImagePanel
            unreadable={panelUnreadable}
            mainTitleUnreadable={panelMainTitle}
            mapTotal={mapTotal}
            mapRescued={mapRescued}
            mapBad={mapBad}
            mapUntried={mapUntried}
            ddrescueRun={ddrescueRun}
            readRate={readRate}
            showComparison={showComparison}
            referenceUnreadable={existing_rip_unreadable_bytes}
            referenceMainTitle={existing_main_title_unreadable_bytes}
          />
        </div>
      )}

    </div>
  );
}
