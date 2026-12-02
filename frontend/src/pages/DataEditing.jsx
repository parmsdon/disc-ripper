import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import CdIdentifyPanel from "./CdIdentifyPanel.jsx";
import DvdIdentifyPanel from "./DvdIdentifyPanel.jsx";

const POLL_INTERVAL_MS = 30000;

function formatRippedAt(isoStr) {
  if (!isoStr) return null;
  const d = new Date(isoStr);
  const date = d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
  const time = d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  return `${date} ${time}`;
}

function MbStatusBadge({ disc }) {
  if (disc.type !== "cd" || !disc.mb_lookup_status) return null;

  if (disc.mb_lookup_status === "pending") {
    return <span className="mb-queue-status pending">Looking up…</span>;
  }
  if (disc.mb_lookup_status === "found") {
    const n = disc.candidate_count;
    return (
      <span className="mb-queue-status found">
        {n} match{n !== 1 ? "es" : ""}
      </span>
    );
  }
  if (disc.mb_lookup_status === "not_found") {
    return <span className="mb-queue-status not-found">No matches</span>;
  }
  return null;
}

function MbPopover({ candidates, onSelect, onClose, locked = false }) {
  useEffect(() => {
    function onKey(e) { if (e.key === "Escape") onClose(); }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  const hasUnknownDisc = candidates.some(
    (c) => c.medium_count > 1 && c.medium_position == null
  );

  return (
    <div className="mb-popover-backdrop" onClick={onClose}>
      <div className="mb-popover" onClick={(e) => e.stopPropagation()}>
        <div className="mb-popover-header">
          <span>CD matches</span>
          <button className="mb-popover-close" onClick={onClose}>×</button>
        </div>
        {locked && (
          <div className="mb-popover-locked-note">Name confirmed — read only</div>
        )}
        <div className="mb-popover-list">
          {candidates.length === 0 ? (
            <div className="empty-state">No matches found</div>
          ) : (
            candidates.map((c) => {
              const unknownDisc = c.medium_count > 1 && c.medium_position == null;
              return (
                <button
                  key={c.id}
                  type="button"
                  disabled={locked}
                  className={`mb-popover-item${unknownDisc ? " mb-popover-item--unknown-disc" : ""}`}
                  onClick={locked ? undefined : () => {
                    let title = c.title;
                    if (c.medium_count > 1) {
                      const suffix = c.medium_title || `Disc ${c.medium_position ?? "?"} of ${c.medium_count}`;
                      title = `${title} (${suffix})`;
                    }
                    onSelect(title);
                    onClose();
                  }}
                >
                  <span className="mb-popover-title">
                    {c.title}
                    {c.medium_count > 1 && (
                      <span className="mb-popover-disc">
                        {" "}({c.medium_title || `Disc ${c.medium_position ?? "?"} of ${c.medium_count}`})
                      </span>
                    )}
                    {c.source === "discogs" && (
                      <span className="candidate-source-badge candidate-source-badge--discogs">Discogs</span>
                    )}
                    {c.source === "musicbrainz" && (
                      <span className="candidate-source-badge candidate-source-badge--mb">MB</span>
                    )}
                  </span>
                  <span className="mb-popover-meta">
                    {[c.artist, c.year, c.track_count != null ? `${c.track_count} tracks` : null]
                      .filter(Boolean).join(" · ")}
                  </span>
                </button>
              );
            })
          )}
        </div>
        {hasUnknownDisc && (
          <div className="mb-popover-unknown-disc-warning">
            ⚠ Disc number unknown — please edit the ? in the working title before saving
          </div>
        )}
      </div>
    </div>
  );
}

function QueueEntry({ disc, onIdentify, onRefresh }) {
  const rippedAt = formatRippedAt(disc.ripped_at);
  const [nameValue, setNameValue] = useState(disc.temp_name || disc.volume_label || "");
  const [nameSaving, setNameSaving] = useState(false);
  const [localConfirmed, setLocalConfirmed] = useState(false);
  const [candidates, setCandidates] = useState(null);
  const [mbPopoverOpen, setMbPopoverOpen] = useState(false);

  // Sync when this entry re-renders after a save.
  useEffect(() => {
    setNameValue(disc.temp_name || disc.volume_label || "");
  }, [disc.id, disc.temp_name]);

  useEffect(() => { setLocalConfirmed(false); }, [disc.id, disc.name_confirmed]);

  useEffect(() => { setCandidates(null); setMbPopoverOpen(false); }, [disc.id]);

  async function handleOpenMbPopover() {
    const results = await api.getDiscCandidates(disc.id).catch(() => []);
    setCandidates(results);
    setMbPopoverOpen(true);
  }

  async function handleSelectFromPopover(title) {
    setNameValue(title);
    setMbPopoverOpen(false);
    try {
      await api.saveTempName(disc.id, title.trim() || null);
      setLocalConfirmed(true);
      onRefresh();
    } catch (e) {
      console.error("Auto-save from popover failed:", e);
    }
  }

  const needsName = !disc.name_confirmed && !localConfirmed;
  const needsCatalog = (disc.type === "dvd" && !disc.catalog_id) ||
                       (disc.type === "cd"  && !disc.album_title);
  const isCompleted = ["ripped", "encoding", "done"].includes(disc.status);
  const savedName = disc.temp_name || "";
  const isUnchanged = nameValue.trim() === savedName.trim();
  const hasNameValue = !!nameValue.trim();
  const effectivelyConfirmed = disc.name_confirmed || localConfirmed;
  const isLocked = isCompleted && effectivelyConfirmed && isUnchanged;

  async function handleConfirmName() {
    if (!nameValue.trim()) return;
    setNameSaving(true);
    try {
      await api.saveTempName(disc.id, nameValue.trim());
      setLocalConfirmed(true);
      onRefresh();
    } catch (e) {
      console.error("Save name failed:", e);
    } finally {
      setNameSaving(false);
    }
  }

  function handleNameChange(newValue) {
    setNameValue(newValue);
    if (newValue.trim() !== savedName.trim()) {
      setLocalConfirmed(false);
      if (disc.name_confirmed) {
        api.unconfirmName(disc.id).catch(() => {});
      }
    }
  }

  let nameBtnLabel, nameBtnClass, nameBtnDisabled;
  if (disc.type === "cd") {
    nameBtnLabel = nameSaving ? "Saving…" : "Save";
    if (isLocked) {
      nameBtnClass = "confirm-btn confirmed"; nameBtnDisabled = true;
    } else if (isUnchanged || !hasNameValue || localConfirmed) {
      nameBtnClass = "confirm-btn"; nameBtnDisabled = true;
    } else {
      nameBtnClass = "confirm-btn prominent"; nameBtnDisabled = nameSaving;
    }
  } else if (nameSaving) {
    nameBtnLabel = "Saving…"; nameBtnClass = "confirm-btn prominent"; nameBtnDisabled = false;
  } else if (isUnchanged && effectivelyConfirmed) {
    nameBtnLabel = "Confirm"; nameBtnClass = "confirm-btn confirmed"; nameBtnDisabled = true;
  } else if (isUnchanged) {
    nameBtnLabel = "Confirm"; nameBtnClass = "confirm-btn prominent"; nameBtnDisabled = !hasNameValue;
  } else {
    nameBtnLabel = "Save"; nameBtnClass = "confirm-btn prominent"; nameBtnDisabled = !hasNameValue;
  }

  const isFailed = disc.status === "error" || disc.status === "protected";
  const displayTitle = disc.temp_name || disc.volume_label || `disc_${disc.id}`;

  return (
    <div className="queue-entry">
      <span className={`queue-entry-type-badge ${disc.type}`}>
        {disc.type.toUpperCase()}
      </span>
      <div className="queue-entry-info">
        <div className="queue-entry-title">{displayTitle}</div>
        {rippedAt && (
          <div className="queue-entry-date">Ripped: {rippedAt}</div>
        )}
      </div>
      <div className="queue-entry-badges">
        {isFailed && (
          <span className="status-pill failed" style={{ fontSize: "11px", padding: "1px 7px" }}>Failed</span>
        )}
        <MbStatusBadge disc={disc} />
        {disc.rip_quality === "dirty" && (
          <span className="dirty-rip-badge">⚠ dirty</span>
        )}
        {needsName && (
          <span className="name-not-confirmed-badge">Name not confirmed</span>
        )}
      </div>
      {(needsName && !isLocked) && (
        <div className="queue-entry-name-row">
          <input
            type="text"
            className="queue-entry-name-input"
            placeholder="Working title…"
            value={nameValue}
            readOnly={isLocked}
            onChange={(e) => handleNameChange(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && !nameBtnDisabled && handleConfirmName()}
          />
          {disc.type === "cd" && disc.mb_lookup_status === "pending" && (
            <button type="button" className="mb-status-btn" disabled title="Looking up in MusicBrainz…">
              ···
            </button>
          )}
          {disc.type === "cd" && disc.mb_lookup_status === "found" && (
            <button
              type="button"
              className="mb-status-btn"
              onClick={handleOpenMbPopover}
              title="MusicBrainz matches available"
            >
              ♫
            </button>
          )}
          <button
            className={nameBtnClass}
            onClick={handleConfirmName}
            disabled={nameBtnDisabled}
          >
            {nameBtnLabel}
          </button>
        </div>
      )}
      {isLocked && disc.type === "cd" && disc.mb_lookup_status === "found" && (
        <button
          type="button"
          className="mb-status-btn"
          onClick={handleOpenMbPopover}
          title="MusicBrainz matches — read only"
        >
          ♫
        </button>
      )}
      {mbPopoverOpen && candidates && (
        <MbPopover
          candidates={candidates}
          onSelect={handleSelectFromPopover}
          onClose={() => setMbPopoverOpen(false)}
          locked={isLocked}
        />
      )}
      {effectivelyConfirmed && needsCatalog && (
        <button onClick={() => onIdentify(disc)}>Identify</button>
      )}
    </div>
  );
}


export default function DataEditing() {
  const [queue, setQueue] = useState(null);
  const [error, setError] = useState(null);
  const [selectedDisc, setSelectedDisc] = useState(null);

  const fetchQueue = useCallback(() => {
    api.getIdentificationQueue()
      .then((data) => { setQueue(data); setError(null); })
      .catch((e) => setError(e.message));
  }, []);

  useEffect(() => {
    fetchQueue();
    const interval = setInterval(fetchQueue, POLL_INTERVAL_MS);
    return () => clearInterval(interval);
  }, [fetchQueue]);

  if (error) {
    return (
      <div className="panel">
        <h2>Identification</h2>
        <div className="empty-state">Error loading queue: {error}</div>
      </div>
    );
  }

  if (queue === null) {
    return (
      <div className="panel">
        <h2>Identification</h2>
        <div className="empty-state">Loading…</div>
      </div>
    );
  }

  const dvdCount = queue.filter((d) => d.type === "dvd").length;
  const cdCount = queue.filter((d) => d.type === "cd").length;
  const parts = [];
  if (dvdCount > 0) parts.push(`${dvdCount} DVD${dvdCount !== 1 ? "s" : ""}`);
  if (cdCount > 0) parts.push(`${cdCount} CD${cdCount !== 1 ? "s" : ""}`);
  const summary = `${queue.length} disc${queue.length !== 1 ? "s" : ""} awaiting identification` +
    (parts.length ? ` (${parts.join(", ")})` : "");

  return (
    <div>
      <div className="panel">
        <h2>Identification Queue</h2>
        {queue.length === 0 ? (
          <div className="empty-state">✓ No discs awaiting identification</div>
        ) : (
          <>
            <div className="queue-summary">{summary}</div>
            <div className="identification-queue">
              {queue.map((disc) => (
                <QueueEntry key={disc.id} disc={disc} onIdentify={setSelectedDisc} onRefresh={fetchQueue} />
              ))}
            </div>
          </>
        )}
      </div>

      {selectedDisc && selectedDisc.type === "dvd" && (
        <DvdIdentifyPanel
          disc={selectedDisc}
          onConfirm={() => { setSelectedDisc(null); fetchQueue(); }}
          onSkip={() => setSelectedDisc(null)}
        />
      )}
      {selectedDisc && selectedDisc.type === "cd" && (
        <CdIdentifyPanel
          disc={selectedDisc}
          onConfirm={() => { setSelectedDisc(null); fetchQueue(); }}
          onSkip={() => setSelectedDisc(null)}
        />
      )}
    </div>
  );
}
