import React, { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";

const POLL_MS = 1500;
const LOG_POLL_MS = 1500;

const ACTION_LABELS = {
  ddrescue: "1. Run ddrescue",
  make_iso_and_replace: "2. Make ISO & Replace",
  clear_files: "Clear Rescue Files",
};

const STATUS_RUNNING = new Set(["pending", "running"]);

function runPillClass(run) {
  if (!run) return "";
  if (STATUS_RUNNING.has(run.status)) return "ripping";
  if (run.status === "done") return "done";
  if (run.status === "failed") return "failed";
  if (run.status === "cancelled" || run.status === "interrupted") return "idle";
  return "";
}

function formatBytes(bytes) {
  if (bytes == null) return null;
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(2)} GB`;
  if (bytes >= 1e6) return `${(bytes / 1e6).toFixed(0)} MB`;
  return `${(bytes / 1e3).toFixed(0)} KB`;
}

function formatPct(num, denom) {
  if (!denom) return null;
  return `${((num / denom) * 100).toFixed(1)}%`;
}

// Terminal emulator: applies a chunk of raw output text to the state.
// Handles \r (carriage return), \n (newline), ESC[nA (cursor up N), strips all other ANSI.
function applyTerminalChunk(state, text) {
  const lines = state.lines.slice(); // shallow copy
  let { cursorLine, cursorCol } = state;
  let i = 0;

  while (i < text.length) {
    const ch = text[i];

    if (ch === "\r") {
      cursorCol = 0;
      i++;
      continue;
    }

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
        let numStr = "";
        while (i < text.length && text[i] >= "0" && text[i] <= "9") {
          numStr += text[i++];
        }
        const n = numStr ? parseInt(numStr, 10) : 1;
        const cmd = i < text.length ? text[i++] : "";
        if (cmd === "A") {
          cursorLine = Math.max(0, cursorLine - n);
        }
        // all other CSI sequences dropped
      }
      // bare ESC dropped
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

function ProgressPanel({ run }) {
  const { mapfile_total_bytes: total, mapfile_rescued_bytes: rescued,
          mapfile_bad_bytes: bad, mapfile_phase: phase,
          mapfile_updated_at: updatedAt, output_bytes, ddrescue_unreadable_bytes } = run;

  const hasProg = total != null && total > 0;
  const rescuedPct = hasProg ? (rescued / total) * 100 : null;
  const badPct = hasProg && bad ? (bad / total) * 100 : null;

  return (
    <div style={{
      border: "1px solid var(--border)",
      borderRadius: 6,
      padding: "10px 14px",
      marginBottom: 12,
      fontSize: 13,
    }}>
      <div style={{ display: "flex", alignItems: "center", gap: 16, flexWrap: "wrap" }}>
        {phase != null && (
          <span style={{ fontWeight: 600 }}>Pass {phase}</span>
        )}
        {hasProg && (
          <>
            <span style={{ color: "#6bbf6b" }}>
              Rescued: {formatBytes(rescued)} / {formatBytes(total)}
              {rescuedPct != null && ` (${rescuedPct.toFixed(1)}%)`}
            </span>
            {bad > 0 && (
              <span style={{ color: "#c33" }}>
                Bad: {formatBytes(bad)}
                {badPct != null && ` (${badPct.toFixed(2)}%)`}
              </span>
            )}
            <div style={{
              flexBasis: "100%",
              height: 6,
              background: "var(--border)",
              borderRadius: 3,
              overflow: "hidden",
              marginTop: 4,
            }}>
              <div style={{
                height: "100%",
                width: `${rescuedPct}%`,
                background: bad > 0 ? "#c33" : "#6bbf6b",
                borderRadius: 3,
                transition: "width 0.5s",
              }} />
            </div>
          </>
        )}
        {!hasProg && output_bytes != null && (
          <span className="catalogue-dim">{formatBytes(output_bytes)} written</span>
        )}
        {ddrescue_unreadable_bytes != null && run.status === "done" && (
          <span style={{ color: ddrescue_unreadable_bytes > 0 ? "#c33" : "#6bbf6b", fontWeight: 600 }}>
            {ddrescue_unreadable_bytes > 0
              ? `${formatBytes(ddrescue_unreadable_bytes)} unrecoverable`
              : "Fully recovered"}
          </span>
        )}
        {updatedAt && hasProg && (
          <span className="catalogue-dim" style={{ marginLeft: "auto", fontSize: 12 }}>
            updated {new Date(updatedAt).toLocaleTimeString()}
          </span>
        )}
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
  const logRef = useRef(null);
  const logOffsetRef = useRef(0);
  const activeRunIdRef = useRef(null);
  const termStateRef = useRef({ lines: [], cursorLine: 0, cursorCol: 0 });

  const fetchStatus = useCallback(() => {
    api
      .getRescueStatus()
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
          // Auto-open output when a run becomes active.
          if (runId !== null) setOutputOpen(true);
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

  // Incremental log polling with terminal emulation.
  useEffect(() => {
    let id = null;
    function pollLog() {
      const run = status?.current_run;
      if (!run) return;
      const isActive = STATUS_RUNNING.has(run.status);
      if (!isActive && logOffsetRef.current > 0) return;
      api
        .getRescueLog(run.id, logOffsetRef.current)
        .then((d) => {
          if (d.text) {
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
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
    setUserScrolledUp(!atBottom);
  }

  function handleStart(action) {
    setActionPending(true);
    api
      .startRescueRun(action)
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
    api
      .cancelRescueRun(runId)
      .catch((e) => setError(e.message))
      .finally(() => { setActionPending(false); fetchStatus(); });
  }

  function handleClearFiles() {
    if (!window.confirm("Delete all rescue files for this disc?")) return;
    setActionPending(true);
    api
      .clearRescueFiles()
      .then(() => fetchStatus())
      .catch((e) => setError(e.message))
      .finally(() => setActionPending(false));
  }

  if (!status) {
    return <div className="catalogue-dim">Loading rescue status…</div>;
  }

  const { enabled, disc, current_run, img_exists, rescue_dir,
          rescue_dir_free_gb: free_gb,
          existing_rip_unreadable_bytes, existing_rip_method } = status;
  const run = current_run;
  const runActive = run && STATUS_RUNNING.has(run.status);
  const anyBusy = runActive || actionPending;

  return (
    <div style={{ overflowX: "hidden" }}>
      <div className="panel">
        <h2>Rescue</h2>
      </div>

      {error && (
        <div className="status-pill error" style={{ marginBottom: 12, padding: "6px 12px" }}>
          {error}
        </div>
      )}

      {/* Disc info panel */}
      {disc && (
        <div style={{
          border: "1px solid var(--border)",
          borderRadius: 6,
          padding: "12px 16px",
          marginBottom: 16,
        }}>
          <div style={{ fontWeight: 600, marginBottom: 4 }}>
            {disc.temp_name || `Disc #${disc.id}`}
          </div>
          <div className="catalogue-dim" style={{ fontSize: 13, marginBottom: 4 }}>
            Fingerprint: {disc.disc_fingerprint || "—"} · Quality:{" "}
            {disc.rip_quality || "—"}
            {existing_rip_unreadable_bytes != null && existing_rip_unreadable_bytes > 0 && (
              <span style={{ color: "#c33" }}>
                {" "}· {formatBytes(existing_rip_unreadable_bytes)} lost ({existing_rip_method || "unknown"})
              </span>
            )}
            {existing_rip_unreadable_bytes === 0 && (
              <span style={{ color: "#6bbf6b" }}> · fully readable</span>
            )}
          </div>
          {disc.error_message && (
            <div style={{ fontSize: 13, color: "var(--error-text, #c33)" }}>
              Error: {disc.error_message}
            </div>
          )}
          {rescue_dir && disc.disc_fingerprint && (
            <div className="catalogue-dim" style={{ fontSize: 12, marginTop: 4, fontFamily: "monospace" }}>
              Work folder: {rescue_dir}/{disc.id}-{disc.disc_fingerprint.replace(":", "-")}/
            </div>
          )}
        </div>
      )}

      {/* Action buttons */}
      {enabled && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 16 }}>
          <button
            onClick={() => handleStart("ddrescue")}
            disabled={anyBusy}
            title={anyBusy ? "Action in progress" : undefined}
            className="ripping-toggle"
          >
            {ACTION_LABELS.ddrescue}
          </button>
          <button
            onClick={() => handleStart("make_iso_and_replace")}
            disabled={anyBusy || !img_exists}
            title={!img_exists ? "Run ddrescue first to create the image" : anyBusy ? "Action in progress" : undefined}
            className="ripping-toggle"
          >
            {ACTION_LABELS.make_iso_and_replace}
          </button>
          <button
            onClick={handleClearFiles}
            disabled={anyBusy}
            className="ripping-pause"
          >
            {ACTION_LABELS.clear_files}
          </button>
        </div>
      )}

      {/* Free space warning */}
      {enabled && free_gb !== null && free_gb < 10 && (
        <div style={{
          border: "1px solid var(--warning-border, #c80)",
          borderRadius: 6,
          padding: "8px 12px",
          marginBottom: 12,
          fontSize: 13,
          color: "var(--warning-text, #850)",
        }}>
          ⚠ Low disk space: {free_gb} GB free in rescue folder.
        </div>
      )}

      {/* Fingerprint mismatch warning */}
      {run?.fingerprint_mismatch && (
        <div style={{
          border: "2px solid var(--error-border, #c33)",
          borderRadius: 6,
          padding: "10px 14px",
          marginBottom: 12,
          fontSize: 14,
          fontWeight: 600,
          color: "var(--error-text, #c33)",
        }}>
          ⚠ Fingerprint mismatch — prod import will refuse this ISO
        </div>
      )}

      {/* Current run status row */}
      {run && (
        <div style={{ marginBottom: 12, display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <span>
            <strong>{ACTION_LABELS[run.action] || run.action}</strong>
            {" — "}
            <span className={`status-pill ${runPillClass(run)}`}>
              {run.status}
            </span>
          </span>
          {runActive && (
            <button onClick={handleCancel} disabled={actionPending} className="ripping-pause">
              Cancel
            </button>
          )}
          {run.iso_path && (
            <span className="catalogue-dim" style={{ fontSize: 12, fontFamily: "monospace" }}>
              ISO: {run.iso_path}
            </span>
          )}
        </div>
      )}

      {/* ddrescue progress panel */}
      {run && run.action === "ddrescue" && (
        <ProgressPanel run={run} />
      )}

      {/* Collapsible output pane */}
      {run && (
        <div>
          <button
            onClick={() => setOutputOpen((o) => !o)}
            style={{
              background: "none",
              border: "none",
              cursor: "pointer",
              color: "var(--text-muted, #888)",
              fontSize: 13,
              padding: "2px 0",
              marginBottom: outputOpen ? 6 : 0,
              display: "flex",
              alignItems: "center",
              gap: 4,
            }}
          >
            <span>{outputOpen ? "▾" : "▸"}</span>
            <span>Output {logLines.length > 0 ? `(${logLines.length} lines)` : ""}</span>
          </button>
          {outputOpen && (
            <div
              ref={logRef}
              onScroll={handleLogScroll}
              style={{
                background: "#0a0a0a",
                color: "#f5d76e",
                fontFamily: "monospace",
                fontSize: 14,
                padding: "10px 12px",
                borderRadius: 6,
                width: "100%",
                boxSizing: "border-box",
                height: "calc(100vh - 340px)",
                minHeight: 300,
                overflowY: "auto",
                overflowX: "hidden",
                whiteSpace: "pre-wrap",
                overflowWrap: "anywhere",
              }}
            >
              {logLines.length > 0
                ? logLines.join("\n")
                : <span style={{ color: "#888" }}>No output yet.</span>
              }
            </div>
          )}
        </div>
      )}
    </div>
  );
}
