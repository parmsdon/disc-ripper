import React, { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";

const POLL_MS = 1500;
const LOG_POLL_MS = 1500;

const ACTION_LABELS = {
  makemkv_direct: "Action 1 — MakeMKV Direct",
  ddrescue: "Action 2 — ddrescue",
  makemkv_from_image: "Action 3 — MakeMKV from Image",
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

function processCarriageReturns(text) {
  return text
    .split("\n")
    .map((line) => {
      const parts = line.split("\r");
      return parts[parts.length - 1];
    })
    .join("\n");
}

export default function Rescue() {
  const navigate = useNavigate();
  const [status, setStatus] = useState(null);
  const [error, setError] = useState(null);
  const [logText, setLogText] = useState("");
  const [actionPending, setActionPending] = useState(false);
  const [userScrolledUp, setUserScrolledUp] = useState(false);
  const logRef = useRef(null);
  const logOffsetRef = useRef(0);
  const activeRunIdRef = useRef(null);

  const fetchStatus = useCallback(() => {
    api
      .getRescueStatus()
      .then((d) => {
        setStatus(d);
        setError(null);
        // Reset log state when run changes.
        const runId = d.current_run?.id ?? null;
        if (runId !== activeRunIdRef.current) {
          activeRunIdRef.current = runId;
          logOffsetRef.current = 0;
          setLogText("");
          setUserScrolledUp(false);
        }
      })
      .catch((e) => setError(e.message));
  }, []);

  useEffect(() => {
    fetchStatus();
    const id = setInterval(fetchStatus, POLL_MS);
    return () => clearInterval(id);
  }, [fetchStatus]);

  // Navigate away when the tab becomes disabled (no active run).
  useEffect(() => {
    if (status && !status.enabled) {
      navigate("/drive-status", { replace: true });
    }
  }, [status?.enabled, navigate]);

  // Incremental log polling.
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
            const processed = processCarriageReturns(d.text);
            setLogText((prev) => prev + processed);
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

  // Auto-scroll: follow new output unless the user has scrolled up.
  useEffect(() => {
    if (!userScrolledUp && logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight;
    }
  }, [logText, userScrolledUp]);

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
        setLogText("");
        logOffsetRef.current = 0;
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

  const { enabled, disc, current_run, img_exists, rescue_dir, free_gb } = status;
  const run = current_run;
  const runActive = run && STATUS_RUNNING.has(run.status);
  const anyBusy = runActive || actionPending;

  return (
    <div style={{ overflowX: "hidden" }}>
      {/* Standard tab header — same component and style as DRIVE HEALTH, LOG, etc. */}
      <div className="panel">
        <h2>Rescue</h2>
      </div>

      {error && (
        <div className="status-pill error" style={{ marginBottom: 12, padding: "6px 12px" }}>
          {error}
        </div>
      )}

      {disc && (
        <div
          style={{
            border: "1px solid var(--border)",
            borderRadius: 6,
            padding: "12px 16px",
            marginBottom: 16,
          }}
        >
          <div style={{ fontWeight: 600, marginBottom: 4 }}>
            {disc.temp_name || `Disc #${disc.id}`}
          </div>
          <div className="catalogue-dim" style={{ fontSize: 13, marginBottom: 4 }}>
            Fingerprint: {disc.disc_fingerprint || "—"} · Quality:{" "}
            {disc.rip_quality || "—"}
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

      {/* Action buttons — same style as Stop/Pause Ripping on Drive Status */}
      {enabled && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 16 }}>
          {["makemkv_direct", "ddrescue", "makemkv_from_image"].map((action) => {
            const isFromImage = action === "makemkv_from_image";
            const disabled = anyBusy || (isFromImage && !img_exists);
            const title = isFromImage && !img_exists
              ? "Run ddrescue first to create the image"
              : disabled
              ? "Action in progress"
              : undefined;
            return (
              <button
                key={action}
                onClick={() => handleStart(action)}
                disabled={disabled}
                title={title}
                className="ripping-toggle"
              >
                {ACTION_LABELS[action]}
              </button>
            );
          })}
          <button
            onClick={handleClearFiles}
            disabled={anyBusy}
            className="ripping-pause"
          >
            Clear Rescue Files
          </button>
        </div>
      )}

      {/* Free space warning */}
      {enabled && free_gb !== null && free_gb < 10 && (
        <div
          style={{
            border: "1px solid var(--warning-border, #c80)",
            borderRadius: 6,
            padding: "8px 12px",
            marginBottom: 12,
            fontSize: 13,
            color: "var(--warning-text, #850)",
          }}
        >
          ⚠ Low disk space: {free_gb} GB free in rescue folder.
        </div>
      )}

      {/* Fingerprint mismatch warning */}
      {run?.fingerprint_mismatch && (
        <div
          style={{
            border: "2px solid var(--error-border, #c33)",
            borderRadius: 6,
            padding: "10px 14px",
            marginBottom: 12,
            fontSize: 14,
            fontWeight: 600,
            color: "var(--error-text, #c33)",
          }}
        >
          ⚠ Fingerprint mismatch — prod import will refuse this ISO
        </div>
      )}

      {/* Current run status */}
      {run && (
        <div style={{ marginBottom: 12, display: "flex", alignItems: "center", gap: 12 }}>
          <span>
            <strong>{ACTION_LABELS[run.action] || run.action}</strong>
            {" — "}
            <span className={`status-pill ${runPillClass(run)}`}>
              {run.status}
            </span>
          </span>
          {run.output_bytes != null && (
            <span className="catalogue-dim" style={{ fontSize: 13 }}>
              {formatBytes(run.output_bytes)}
            </span>
          )}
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

      {/* Live output pane — full content width, fills remaining viewport height */}
      {run && (
        <div
          ref={logRef}
          onScroll={handleLogScroll}
          style={{
            background: "#0a0a0a",
            color: "#f5d76e",
            fontFamily: "monospace",
            fontSize: 12,
            padding: "10px 12px",
            borderRadius: 6,
            width: "100%",
            boxSizing: "border-box",
            height: "calc(100vh - 320px)",
            minHeight: 400,
            overflowY: "auto",
            overflowX: "hidden",
            whiteSpace: "pre-wrap",
            overflowWrap: "anywhere",
          }}
        >
          {logText || (
            <span style={{ color: "#f5d76e" }}>No output yet.</span>
          )}
        </div>
      )}
    </div>
  );
}
